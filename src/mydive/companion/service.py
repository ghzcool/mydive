"""Desktop companion service: identity, encrypted RPC, tunnel and state hub."""

from __future__ import annotations

import io
import json
import os
import socket
import threading
import time
import wave
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from ..config import Config
from .crypto import AuthError, b64u_decode, b64u_encode, generate_key
from .hub import CompanionHub
from .pairing import (
    PAIRING_VERSION,
    build_pairing_uri,
    parse_pairing_uri,
    validate_public_url,
)
from .server import CompanionServer
from .tunnel import TunnelManager

MAX_COMMAND_CHARS = 8000
MAX_AUDIO_BYTES = 4 * 1024 * 1024
MAX_AUDIO_SECONDS = 60.0
DEFAULT_COMPANION_PORT = 39400


def _now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


class CompanionService:
    """Owns the local encrypted server, optional public tunnel and pairing identity."""

    def __init__(
        self,
        cfg: Config,
        *,
        callbacks: dict[str, Callable[..., Any]] | None = None,
        on_log: Callable[[str], None] | None = None,
        on_change: Callable[[], None] | None = None,
        tunnel_factory: Callable[..., TunnelManager] = TunnelManager,
        server_factory: Callable[..., CompanionServer] = CompanionServer,
    ):
        self.cfg = cfg
        self.callbacks = dict(callbacks or {})
        self.on_log = on_log or self.callbacks.get("log")
        self.on_change = on_change
        self._tunnel_factory = tunnel_factory
        self._server_factory = server_factory
        self._lock = threading.RLock()
        self._closed = False
        self._started = False

        self.enabled = bool(cfg.get("companion.enabled", True))
        self.host = str(cfg.get("companion.host", "127.0.0.1") or "127.0.0.1").strip()
        self.port_requested = self._read_port(cfg)
        self.public_url_config = str(cfg.get("companion.public_url", "") or "").strip().rstrip("/")
        self.tunnel_mode = str(cfg.get("companion.tunnel", "cloudflare") or "cloudflare").strip().lower()
        self.cloudflared_path = str(cfg.get("companion.cloudflared_path", "") or "").strip()
        configured_name = str(cfg.get("companion.name", "") or "").strip()
        self.name = configured_name or socket.gethostname() or "MyDive"
        self.max_events = int(cfg.get("companion.max_events", 150) or 150)
        self.identity_path = cfg.resolve_path(str(cfg.get("companion.path", ".mydive/companion.json") or ".mydive/companion.json"))

        self._desktop_id = ""
        self._secret = b""
        self.key_version = 1
        self.created_at = ""
        self._load_or_create_identity()
        self.hub = CompanionHub(max_events=self.max_events)
        self.server: CompanionServer | None = None
        self.tunnel: TunnelManager | None = None
        self._tunnel_status: dict[str, Any] = {
            "status": "idle",
            "public_url": "",
            "error": "",
            "progress": 0,
        }
        self._last_seen_at = 0.0
        self._last_client = ""
        self._config_error = ""

    # --- identity ---------------------------------------------------------
    @staticmethod
    def _read_port(cfg: Config) -> int:
        raw = cfg.get("companion.port", DEFAULT_COMPANION_PORT)
        if raw is None or raw == "":
            return DEFAULT_COMPANION_PORT
        try:
            return int(raw)
        except (TypeError, ValueError):
            return DEFAULT_COMPANION_PORT

    def _build_identity(self) -> dict[str, Any]:
        return {
            "version": 1,
            "desktop_id": "d" + os.urandom(7).hex(),
            "secret": b64u_encode(generate_key()),
            "key_version": 1,
            "created_at": _now_iso(),
        }

    def _load_or_create_identity(self) -> None:
        data: dict[str, Any] | None = None
        if self.identity_path.is_file():
            try:
                loaded = json.loads(self.identity_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    data = loaded
            except Exception:  # noqa: BLE001
                data = None
        created = False
        if not data:
            data = self._build_identity()
            created = True
        desktop_id = str(data.get("desktop_id") or "").strip()
        try:
            secret = b64u_decode(str(data.get("secret") or ""))
        except AuthError:
            secret = b""
        if len(secret) != 32 or not desktop_id:
            data = self._build_identity()
            desktop_id = str(data["desktop_id"])
            secret = b64u_decode(str(data["secret"]))
            created = True
        try:
            key_version = max(1, int(data.get("key_version") or 1))
        except (TypeError, ValueError):
            key_version = 1
        self._desktop_id = desktop_id
        self._secret = secret
        self.key_version = key_version
        self.created_at = str(data.get("created_at") or _now_iso())
        if created:
            self._save_identity()
        elif "key_version" not in data:
            data["key_version"] = key_version
            self._save_identity()

    def _save_identity(self) -> None:
        payload = {
            "version": 1,
            "desktop_id": self._desktop_id,
            "secret": b64u_encode(self._secret),
            "key_version": int(self.key_version),
            "created_at": self.created_at,
        }
        try:
            self.identity_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.identity_path.with_name(self.identity_path.name + ".tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(self.identity_path)
        except OSError as exc:
            self._log(f"[companion] could not save identity: {exc}")

    @property
    def desktop_id(self) -> str:
        with self._lock:
            return self._desktop_id

    def secret(self) -> bytes:
        with self._lock:
            return bytes(self._secret)

    def rotate_key(self) -> str:
        with self._lock:
            self._secret = generate_key()
            self.key_version += 1
            self._save_identity()
            if self.server is not None:
                self.server.clear_replay_cache()
        self._log(f"[companion] pairing key rotated (version {self.key_version})")
        self._notify_change()
        return self.pairing_uri()

    # --- logging/notifications -------------------------------------------
    def _log(self, message: str) -> None:
        callback = self.on_log or self.callbacks.get("log")
        if callback is not None:
            try:
                callback(message)
            except Exception:  # noqa: BLE001
                pass

    def _notify_change(self) -> None:
        if self.on_change is not None:
            try:
                self.on_change()
            except Exception:  # noqa: BLE001
                pass

    # --- lifecycle --------------------------------------------------------
    def start(self) -> str:
        with self._lock:
            if self._closed or self._started:
                return self.status().get("local_url", "")
            if not self.enabled:
                return ""
            self._started = True
            self._config_error = ""
            server = self._server_factory(
                host=self.host,
                port=self.port_requested,
                get_secret=self.secret,
                rpc_handler=self._handle_rpc,
                on_log=self._log,
            )
            self.server = server
            try:
                local_url = server.start()
            except Exception as exc:  # noqa: BLE001
                self._config_error = f"server: {type(exc).__name__}: {exc}"
                self._log(f"[companion] server failed to start: {self._config_error}")
                self.server = None
                self._started = False
                return ""
            self._log(f"[companion] enabled (desktop id {self._desktop_id}, local {local_url})")
            if self.public_url_config:
                try:
                    validate_public_url(self.public_url_config, mode="public")
                    self._tunnel_status = {
                        "status": "configured",
                        "public_url": self.public_url_config,
                        "error": "",
                        "progress": 100,
                    }
                except ValueError as exc:
                    self._config_error = f"public_url: {exc}"
                    self._tunnel_status = {
                        "status": "error",
                        "public_url": "",
                        "error": str(exc),
                        "progress": 0,
                    }
                    self._log(f"[companion] invalid public_url: {exc}")
            elif self.tunnel_mode in {"cloudflare", "auto", "quick"}:
                tunnel_local_url = self._local_url_for_tunnel(local_url)
                tunnel = self._tunnel_factory(
                    self.cfg.root,
                    local_url=tunnel_local_url,
                    cloudflared_path=self.cloudflared_path,
                    on_log=self._log,
                    on_change=self._on_tunnel_change,
                )
                self.tunnel = tunnel
                self._tunnel_status = dict(tunnel.status_dict())
                tunnel.start_async()
            else:
                self._config_error = "remote tunnel is disabled; set companion.public_url or companion.tunnel = 'cloudflare'"
                self._tunnel_status = {
                    "status": "disabled",
                    "public_url": "",
                    "error": self._config_error,
                    "progress": 0,
                }
            self._notify_change()
            return local_url

    def _local_url_for_tunnel(self, local_url: str) -> str:
        try:
            parsed = local_url.split("://", 1)[1]
            port = parsed.rsplit(":", 1)[1]
        except Exception:  # noqa: BLE001
            port = str(self.server.port if self.server is not None else self.port_requested)
        return f"http://127.0.0.1:{port}"

    def _on_tunnel_change(self) -> None:
        tunnel = self.tunnel
        if tunnel is not None:
            status = tunnel.status_dict()
            old = self._tunnel_status
            self._tunnel_status = status
            if status.get("status") == "ready" and old.get("status") != "ready":
                self._log("[companion] remote access ready; scan a fresh QR code from the tray menu")
        self._notify_change()

    def retry_tunnel(self) -> dict[str, Any]:
        """Restart the quick tunnel if no fixed public URL is configured."""
        with self._lock:
            tunnel = self.tunnel
            server = self.server
            started = self._started and not self._closed
        if self.public_url_config or not started or tunnel is None or server is None:
            return self.status()
        try:
            tunnel.stop()
        except Exception:  # noqa: BLE001
            pass
        tunnel.set_local_url(self._local_url_for_tunnel(server.base_url))
        tunnel.start_async()
        return self.status()

    def stop(self) -> None:
        with self._lock:
            self._closed = True
            self._started = False
            server = self.server
            tunnel = self.tunnel
            self.server = None
            self.tunnel = None
        if tunnel is not None:
            try:
                tunnel.stop()
            except Exception:  # noqa: BLE001
                pass
        if server is not None:
            try:
                server.stop()
            except Exception:  # noqa: BLE001
                pass
        self._notify_change()

    def reload(self, cfg: Config) -> str:
        self.stop()
        with self._lock:
            self._closed = False
        self.cfg = cfg
        self.callbacks = dict(self.callbacks)
        self.enabled = bool(cfg.get("companion.enabled", True))
        self.host = str(cfg.get("companion.host", "127.0.0.1") or "127.0.0.1").strip()
        self.port_requested = self._read_port(cfg)
        self.public_url_config = str(cfg.get("companion.public_url", "") or "").strip().rstrip("/")
        self.tunnel_mode = str(cfg.get("companion.tunnel", "cloudflare") or "cloudflare").strip().lower()
        self.cloudflared_path = str(cfg.get("companion.cloudflared_path", "") or "").strip()
        configured_name = str(cfg.get("companion.name", "") or "").strip()
        self.name = configured_name or socket.gethostname() or "MyDive"
        self.identity_path = cfg.resolve_path(str(cfg.get("companion.path", ".mydive/companion.json") or ".mydive/companion.json"))
        self._load_or_create_identity()
        return self.start()

    # --- pairing/status ---------------------------------------------------
    def _selected_public_url(self) -> tuple[str, str]:
        if self.public_url_config:
            try:
                validate_public_url(self.public_url_config, mode="public")
                return self.public_url_config, "public"
            except ValueError as exc:
                self._config_error = f"public_url: {exc}"
                return "", "public"
        if self._tunnel_status.get("status") == "ready" and self._tunnel_status.get("public_url"):
            return str(self._tunnel_status["public_url"]).rstrip("/"), "cloudflare"
        return "", "cloudflare"

    def pairing_uri(self) -> str:
        if not self.enabled or not self._started:
            return ""
        url, mode = self._selected_public_url()
        if not url:
            return ""
        try:
            return build_pairing_uri(
                self._desktop_id,
                self.name,
                url,
                self.secret(),
                mode=mode,
            )
        except Exception:  # noqa: BLE001
            return ""

    def pairing_payload(self) -> dict[str, Any]:
        uri = self.pairing_uri()
        if not uri:
            return {}
        try:
            payload = parse_pairing_uri(uri)
        except Exception:  # noqa: BLE001
            return {}
        return {
            "uri": uri,
            "desktop_id": payload.desktop_id,
            "name": payload.name,
            "url": payload.url,
            "mode": payload.mode,
            "key_version": self.key_version,
            "version": PAIRING_VERSION,
        }

    def status(self) -> dict[str, Any]:
        with self._lock:
            local_url = self.server.base_url if self.server is not None and self.server.running else ""
            tunnel_status = dict(self._tunnel_status)
        if self.tunnel is not None:
            tunnel_status = self.tunnel.status_dict()
        url, mode = self._selected_public_url()
        uri = self.pairing_uri() if url else ""
        last_seen = self._last_seen_at
        return {
            "enabled": bool(self.enabled),
            "running": bool(local_url),
            "desktop_id": self.desktop_id,
            "name": self.name,
            "local_url": local_url,
            "public_url": url,
            "pairing_mode": mode if url else self.tunnel_mode,
            "pairing_uri": uri,
            "key_version": self.key_version,
            "tunnel": tunnel_status,
            "error": self._config_error or str(tunnel_status.get("error") or ""),
            "phone_connected": bool(last_seen and time.time() - last_seen < 45.0),
            "last_seen_at": last_seen,
            "last_seen_iso": datetime.fromtimestamp(last_seen).isoformat(timespec="seconds") if last_seen else "",
            "last_client": self._last_client,
        }

    # --- event publishing (called from DesktopController callbacks) ------
    def publish_state(self, state: str, detail: str = "", label: str = "") -> None:
        self.hub.set_state(state, detail, label)

    def publish_context(self, used_tokens: int, limit_tokens: int, ratio: float) -> None:
        self.hub.set_context(used_tokens, limit_tokens, ratio)

    def publish_progress(self, info: dict[str, Any] | None) -> None:
        if not isinstance(info, dict):
            self.hub.set_progress(None, None)
            return
        used = info.get("used")
        total = info.get("total", info.get("max_steps"))
        self.hub.set_progress(
            int(used) if used is not None else None,
            int(total) if total is not None else None,
            tool=str(info.get("tool") or ""),
            phase=str(info.get("phase") or ""),
        )

    def publish_wait_progress(self, value: Any) -> None:
        if value is None:
            self.hub.set_wait_progress(None)
            return
        try:
            self.hub.set_wait_progress(float(value))
        except (TypeError, ValueError):
            pass

    def publish_transcript(self, text: str) -> None:
        self.hub.set_transcript(text)

    def publish_answer(self, text: str) -> None:
        self.hub.set_answer(text)

    def publish_notification(self, text: str) -> None:
        self.hub.publish("notification", {"text": str(text or "")})

    def publish_error(self, text: str) -> None:
        self.hub.publish("error", {"text": str(text or "")})

    def publish_compacted(self, message: str) -> None:
        self.hub.publish("compacted", {"message": str(message or "")})

    def publish_context_action(self, message: str) -> None:
        self.hub.publish("context_action", {"message": str(message or "")})

    def publish_children(self, sessions: list[dict[str, Any]]) -> None:
        self.hub.set_children(sessions)

    def publish_speech_event(self, event: dict[str, Any]) -> None:
        if not isinstance(event, dict):
            return
        action = str(event.get("action") or "").strip().lower()
        utterance_id = str(event.get("utterance_id") or "")
        owner = str(event.get("owner") or "")
        text = str(event.get("text") or "")
        if action == "chunk":
            wav = event.get("wav")
            if not isinstance(wav, (bytes, bytearray)) or not wav:
                return
            self.hub.publish(
                "audio",
                {
                    "utterance_id": utterance_id,
                    "owner": owner,
                    "chunk_index": int(event.get("chunk_index") or 0),
                    "chunk_count": int(event.get("chunk_count") or 0),
                    "mime": "audio/wav",
                    "data": b64u_encode(bytes(wav)),
                },
            )
            return
        if action in {"start", "end", "stop"}:
            payload: dict[str, Any] = {
                "action": action,
                "utterance_id": utterance_id,
                "owner": owner,
            }
            if action == "start" and text:
                payload["text"] = text[:500]
            self.hub.publish("speech", payload)

    # --- RPC --------------------------------------------------------------
    def _invoke(self, name: str, *args: Any) -> Any:
        callback = self.callbacks.get(name)
        if callback is None:
            raise RuntimeError(f"desktop callback '{name}' is not available")
        return callback(*args)

    def _handle_rpc(self, payload: dict[str, Any], client_ip: str) -> dict[str, Any]:
        self._last_seen_at = time.time()
        self._last_client = str(client_ip or "")
        op = str(payload.get("op") or "ping").strip().lower()
        try:
            if op == "ping":
                return {
                    "ok": True,
                    "pong": int(time.time()),
                    "seq": self.hub.current_seq(),
                    "desktop_name": self.name,
                }
            if op == "hello":
                return {
                    "ok": True,
                    "protocol": 1,
                    "desktop_id": self.desktop_id,
                    "desktop_name": self.name,
                    "seq": self.hub.current_seq(),
                    "server_time": int(time.time()),
                }
            if op == "snapshot":
                return {"ok": True, "snapshot": self.hub.snapshot()}
            if op == "events":
                since = payload.get("since", 0)
                timeout_s = payload.get("timeout_s", 25.0)
                try:
                    since_n = max(0, int(since or 0))
                except (TypeError, ValueError):
                    since_n = 0
                try:
                    timeout_f = float(timeout_s if timeout_s is not None else 25.0)
                except (TypeError, ValueError):
                    timeout_f = 25.0
                result = self.hub.wait_events(since_n, timeout_f)
                response = {"ok": True}
                response.update(result)
                return response
            if op == "command":
                text = " ".join(str(payload.get("text") or "").split()).strip()
                if not text:
                    return {"ok": False, "error": "empty_command"}
                if len(text) > MAX_COMMAND_CHARS:
                    return {"ok": False, "error": "command_too_long"}
                accepted = bool(self._invoke("command", text))
                return {"ok": True, "accepted": accepted}
            if op == "voice":
                audio_b64 = str(payload.get("audio") or payload.get("wav") or "").strip()
                if not audio_b64:
                    return {"ok": False, "error": "empty_audio"}
                try:
                    wav = b64u_decode(audio_b64)
                except AuthError:
                    return {"ok": False, "error": "invalid_audio_encoding"}
                if not wav or len(wav) > MAX_AUDIO_BYTES:
                    return {"ok": False, "error": "audio_too_large"}
                try:
                    with wave.open(io.BytesIO(wav), "rb") as wf:
                        channels = wf.getnchannels()
                        width = wf.getsampwidth()
                        rate = wf.getframerate()
                        frames = wf.getnframes()
                except Exception:  # noqa: BLE001
                    return {"ok": False, "error": "invalid_wav"}
                if channels != 1 or width != 2 or rate not in {8000, 16000, 22050, 44100, 48000}:
                    return {"ok": False, "error": "unsupported_audio_format"}
                duration = float(frames) / float(rate or 1)
                if duration <= 0 or duration > MAX_AUDIO_SECONDS:
                    return {"ok": False, "error": "audio_duration_out_of_range"}
                try:
                    transcript = str(self._invoke("voice", wav) or "").strip()
                except Exception as exc:  # noqa: BLE001
                    return {
                        "ok": False,
                        "error": "transcription_failed",
                        "message": f"{type(exc).__name__}: {exc}",
                    }
                if not transcript:
                    return {"ok": True, "transcript": "", "accepted": False}
                text = " ".join(transcript.split()).strip()
                if len(text) > MAX_COMMAND_CHARS:
                    text = text[:MAX_COMMAND_CHARS].strip()
                accepted = bool(self._invoke("command", text))
                return {"ok": True, "transcript": text, "accepted": accepted}
            if op in {"cancel", "stop"}:
                result = self._invoke("cancel")
                return {"ok": True, "cancelled": bool(result)}
            if op == "pause":
                self._invoke("pause")
                return {"ok": True, "paused": True}
            if op == "resume":
                self._invoke("resume")
                return {"ok": True, "paused": False}
            if op in {"toggle_pause", "pause_toggle"}:
                result = self._invoke("toggle_pause")
                return {"ok": True, "paused": bool(result)}
            if op == "clear_context":
                result = self._invoke("clear_context")
                return {"ok": True, "accepted": bool(result)}
            if op == "compact_context":
                result = self._invoke("compact_context")
                return {"ok": True, "accepted": bool(result)}
            return {"ok": False, "error": "unsupported_op"}
        except Exception as exc:  # noqa: BLE001
            self._log(f"[companion] rpc {op} failed: {type(exc).__name__}: {exc}")
            return {
                "ok": False,
                "error": "action_failed",
                "message": f"{type(exc).__name__}: {exc}",
            }


__all__ = [
    "CompanionService",
    "DEFAULT_COMPANION_PORT",
    "MAX_AUDIO_BYTES",
    "MAX_AUDIO_SECONDS",
    "MAX_COMMAND_CHARS",
]
