"""Tests for Android companion pairing, E2E encryption, RPC server and speech streaming."""

from __future__ import annotations

import io
import json
import threading
import time
import wave
from pathlib import Path
from urllib.parse import urlsplit
from typing import Any

import http.client
import pytest

from mydive.companion.crypto import (
    AuthError,
    ReplayGuard,
    b64u_decode,
    b64u_encode,
    generate_key,
    open_envelope,
    seal_envelope,
)
from mydive.companion.hub import CompanionHub
from mydive.companion.pairing import (
    build_pairing_uri,
    parse_pairing_uri,
    qr_png_bytes,
)
from mydive.companion.service import CompanionService
from mydive.companion.tunnel import TunnelManager
from mydive.config import Config


def _wav_bytes(seconds: float = 0.1, rate: int = 16000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(b"\x00\x00" * int(rate * seconds))
    return buf.getvalue()


def _config(tmp_path: Path, **companion: Any) -> Config:
    section = {
        "enabled": True,
        "host": "127.0.0.1",
        "port": 0,
        "public_url": "https://companion.example.test",
        "tunnel": "none",
        "name": "Test PC",
        "path": ".mydive/companion.json",
    }
    section.update(companion)
    return Config(
        {
            "companion": section,
            "sync": {"on_startup": False, "on_change": False},
            "images": {"enabled": False},
        },
        tmp_path,
    )


def _http_json(
    base_url: str,
    path: str,
    body: dict[str, Any] | None = None,
    *,
    timeout: float = 10.0,
) -> tuple[int, dict[str, Any]]:
    parsed = urlsplit(base_url)
    conn = http.client.HTTPConnection(parsed.hostname or "127.0.0.1", parsed.port or 80, timeout=timeout)
    try:
        headers: dict[str, str] = {}
        data: bytes | None = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        conn.request("POST" if body is not None else "GET", path, body=data, headers=headers)
        response = conn.getresponse()
        raw = response.read()
        return response.status, json.loads(raw.decode("utf-8"))
    finally:
        conn.close()


def _rpc(base_url: str, secret: bytes, payload: dict[str, Any], *, timeout: float = 10.0) -> dict[str, Any]:
    envelope = seal_envelope(secret, payload, direction="request")
    status, body = _http_json(base_url, "/api/v1/rpc", envelope, timeout=timeout)
    assert status == 200, body
    return open_envelope(secret, body, direction="response")


# --- crypto ----------------------------------------------------------------


def test_e2e_envelopes_authenticate_encrypt_and_reject_tampering():
    secret = generate_key()
    envelope = seal_envelope(secret, {"op": "ping", "text": "секрет"}, direction="request")
    assert "секрет" not in json.dumps(envelope, ensure_ascii=False)
    assert open_envelope(secret, envelope, direction="request") == {"op": "ping", "text": "секрет"}

    # Wrong key, wrong direction, changed ciphertext and changed AAD all fail authentication.
    with pytest.raises(AuthError):
        open_envelope(generate_key(), envelope, direction="request")
    with pytest.raises(AuthError):
        open_envelope(secret, envelope, direction="response")
    tampered = dict(envelope)
    raw = bytearray(b64u_decode(tampered["data"]))
    raw[0] ^= 1
    tampered["data"] = b64u_encode(bytes(raw))
    with pytest.raises(AuthError):
        open_envelope(secret, tampered, direction="request")
    tampered_ts = dict(envelope)
    tampered_ts["ts"] = int(envelope["ts"]) + 1
    with pytest.raises(AuthError):
        open_envelope(secret, tampered_ts, direction="request")

    expired = seal_envelope(secret, {"op": "ping"}, direction="request", now=1000)
    with pytest.raises(AuthError, match="timestamp"):
        open_envelope(secret, expired, direction="request", now=2000)
    # Direction-specific keys produce different ciphertexts and AAD domains.
    request = seal_envelope(secret, {"x": 1}, direction="request")
    response = seal_envelope(secret, {"x": 1}, direction="response")
    assert open_envelope(secret, response, direction="response") == {"x": 1}
    assert request["data"] != response["data"]
    with pytest.raises(AuthError):
        open_envelope(secret, {"v": 1, "ts": int(time.time()), "nonce": "!!!!", "data": "x"})
    with pytest.raises(AuthError):
        open_envelope(secret, {"v": 2, "ts": int(time.time()), "nonce": "AAAAAAAAAAAAAAAA", "data": "AA"})


def test_replay_guard_rejects_duplicates_and_expires_old_nonces():
    guard = ReplayGuard(ttl_s=60.0, max_items=16)
    assert guard.accept("n1", now=100.0) is True
    assert guard.accept("n1", now=101.0) is False
    # Capacity bound evicts old entries, and expired nonces are pruned.
    for index in range(20):
        assert guard.accept(f"x{index}", now=100.0 + index) is True
    assert len(guard._items) <= guard.max_items
    assert guard.accept("x19", now=120.0) is False  # recent duplicate rejected
    assert guard.accept("x0", now=121.0) is True  # oldest entry was evicted
    assert guard.accept("x19", now=200.0) is True  # expired entries are pruned


# --- pairing ---------------------------------------------------------------


def test_pairing_uri_roundtrip_validation_and_qr():
    secret = generate_key()
    uri = build_pairing_uri(
        "d1234567890abc",
        "Мой компьютер",
        "https://alpha-beta.trycloudflare.com",
        secret,
        mode="cloudflare",
    )
    assert uri.startswith("mydive://pair?v=1&")
    parsed = parse_pairing_uri(uri)
    assert parsed.desktop_id == "d1234567890abc"
    assert parsed.name == "Мой компьютер"
    assert parsed.url == "https://alpha-beta.trycloudflare.com"
    assert parsed.key == secret and parsed.mode == "cloudflare"

    for bad_url in ("http://example.com", "https://user:pass@example.com", "ftp://x", "https://x/#frag"):
        with pytest.raises(ValueError):
            build_pairing_uri("d1234567890abc", "PC", bad_url, secret)
    with pytest.raises(ValueError):
        build_pairing_uri("bad id!", "PC", "https://example.com", secret)
    with pytest.raises(ValueError):
        parse_pairing_uri("https://example.com/pair?v=1")
    with pytest.raises(ValueError):
        parse_pairing_uri(uri.replace("v=1", "v=2"))
    with pytest.raises(ValueError):
        parse_pairing_uri(uri.replace("key=", "key=AAAA"))
    # Loopback HTTP is only allowed in explicit local development mode.
    local = build_pairing_uri("d1234567890abc", "PC", "http://127.0.0.1:39400", secret, mode="local")
    assert parse_pairing_uri(local).url == "http://127.0.0.1:39400"

    png = qr_png_bytes(uri)
    assert png.startswith(b"\x89PNG\r\n\x1a\n") and len(png) > 100


# --- hub -------------------------------------------------------------------


def test_hub_snapshot_dedup_long_poll_and_reset():
    hub = CompanionHub(max_events=5)
    hub.set_state("thinking", "", "Думаю")
    hub.set_state("thinking", "", "Думаю")  # duplicate update emits nothing
    seq = hub.current_seq()
    assert seq == 1
    hub.set_context(100, 1000, 0.1)
    hub.set_progress(2, 200, tool="browser", phase="tool")
    hub.set_wait_progress(0.5)
    hub.set_transcript("сделай чай")
    hub.set_answer("Готово")
    hub.set_children([{"id": "child-1"}])
    snap = hub.snapshot()
    assert snap["state"] == "thinking" and snap["label"] == "Думаю"
    assert snap["context"]["percent"] == 10
    assert snap["actions"]["used"] == 2 and snap["actions"]["tool"] == "browser"
    assert snap["wait_progress"] == 0.5
    assert snap["transcript"] == "сделай чай" and snap["answer"] == "Готово"
    assert snap["children"] == [{"id": "child-1"}]
    assert snap["seq"] == hub.current_seq()

    # Long-poll waits for a new event and returns only events after `since`.
    start_seq = hub.current_seq()
    result_holder: dict[str, Any] = {}

    def poll() -> None:
        result_holder["result"] = hub.wait_events(start_seq, timeout_s=2.0)

    thread = threading.Thread(target=poll, daemon=True)
    thread.start()
    time.sleep(0.1)
    hub.publish("notification", {"text": "готово"})
    thread.join(timeout=2.0)
    result = result_holder["result"]
    assert not result["reset"]
    assert [e["type"] for e in result["events"]] == ["notification"]
    assert result["events"][0]["seq"] == start_seq + 1
    assert result["next"] == start_seq + 1

    # A client whose cursor fell out of the bounded ring gets a full reset + snapshot.
    for index in range(8):
        hub.publish("context_action", {"message": str(index)})
    stale = hub.wait_events(1, timeout_s=0.1)
    assert stale["reset"] is True and stale["snapshot"]["state"] == "thinking"
    empty = hub.wait_events(hub.current_seq(), timeout_s=0.05)
    assert empty == {"reset": False, "events": [], "next": hub.current_seq()}


# --- service / server ------------------------------------------------------


class _Callbacks:
    def __init__(self) -> None:
        self.commands: list[str] = []
        self.voice_calls: list[int] = []
        self.actions: list[str] = []

    def as_dict(self) -> dict[str, Any]:
        def command(text: str) -> bool:
            self.commands.append(text)
            return True

        def voice(wav: bytes) -> str:
            self.voice_calls.append(len(wav))
            return "компьютер, сделай чай"

        def cancel() -> bool:
            self.actions.append("cancel")
            return True

        return {
            "command": command,
            "voice": voice,
            "cancel": cancel,
            "pause": lambda: self.actions.append("pause"),
            "resume": lambda: self.actions.append("resume"),
            "toggle_pause": lambda: self.actions.append("toggle_pause") or True,
            "clear_context": lambda: self.actions.append("clear") or True,
            "compact_context": lambda: self.actions.append("compact") or True,
            "log": lambda message: None,
        }


def _start_service(tmp_path: Path, **companion: Any) -> tuple[CompanionService, _Callbacks]:
    callbacks = _Callbacks()
    service = CompanionService(_config(tmp_path, **companion), callbacks=callbacks.as_dict())
    service.start()
    return service, callbacks


def test_companion_service_identity_pairing_rpc_events_and_replay(tmp_path: Path):
    service, callbacks = _start_service(tmp_path)
    try:
        status = service.status()
        assert status["running"] is True and status["enabled"] is True
        assert status["public_url"] == "https://companion.example.test"
        assert status["pairing_uri"].startswith("mydive://pair?v=1&")
        assert status["desktop_id"].startswith("d")
        payload = parse_pairing_uri(status["pairing_uri"])
        assert payload.desktop_id == status["desktop_id"]
        secret = service.secret()
        assert payload.key == secret
        assert (tmp_path / ".mydive" / "companion.json").is_file()
        base_url = status["local_url"]
        assert base_url.startswith("http://127.0.0.1:")

        health_status, health_body = _http_json(base_url, "/health")
        assert health_status == 200
        assert health_body["ok"] is True
        assert health_body["service"] == "mydive-companion" and health_body["protocol"] == 1
        assert isinstance(health_body["time"], int) and abs(health_body["time"] - int(time.time())) <= 5

        # Unauthenticated / tampered / replayed requests are refused.
        bad = seal_envelope(generate_key(), {"op": "snapshot"}, direction="request")
        bad_status, bad_body = _http_json(base_url, "/api/v1/rpc", bad)
        assert bad_status == 401
        assert bad_body["error"] == "unauthorized" and bad_body.get("reason")
        assert _http_json(base_url, "/api/v1/rpc", {"v": 1})[0] == 401
        envelope = seal_envelope(secret, {"op": "ping"}, direction="request")
        first_status, first_body = _http_json(base_url, "/api/v1/rpc", envelope)
        assert first_status == 200
        assert open_envelope(secret, first_body, direction="response")["ok"] is True
        assert _http_json(base_url, "/api/v1/rpc", envelope)[0] == 401

        hello = _rpc(base_url, secret, {"op": "hello"})
        assert hello["desktop_id"] == status["desktop_id"] and hello["desktop_name"] == "Test PC"
        ping = _rpc(base_url, secret, {"op": "ping"})
        assert ping["desktop_name"] == "Test PC" and "pong" in ping

        # Publish state/indicator updates and fetch an authenticated snapshot.
        service.publish_state("acting", "browser", "Действую: Браузер")
        service.publish_context(500, 1000, 0.5)
        service.publish_progress({"used": 2, "total": 200, "tool": "browser", "phase": "tool"})
        service.publish_wait_progress(0.25)
        service.publish_transcript("открой сайт")
        service.publish_answer("Открываю")
        service.publish_notification("уведомление")
        service.publish_children([{"id": "child-1", "name": "research"}])
        audio_since = service.hub.current_seq()
        service.publish_speech_event(
            {"action": "start", "utterance_id": "u1", "owner": "voice_answer", "text": "Открываю"}
        )
        service.publish_speech_event(
            {
                "action": "chunk",
                "utterance_id": "u1",
                "owner": "voice_answer",
                "text": "Открываю",
                "chunk_index": 0,
                "chunk_count": 1,
                "wav": _wav_bytes(0.05),
            }
        )
        snap = _rpc(base_url, secret, {"op": "snapshot"})["snapshot"]
        assert snap["state"] == "acting" and snap["detail"] == "browser"
        assert snap["label"] == "Действую: Браузер"
        assert snap["context"]["used_tokens"] == 500 and snap["context"]["percent"] == 50
        assert snap["actions"]["used"] == 2 and snap["actions"]["tool"] == "browser"
        assert snap["wait_progress"] == 0.25
        assert snap["transcript"] == "открой сайт" and snap["answer"] == "Открываю"
        assert snap["children"] == [{"id": "child-1", "name": "research"}]

        # Queued audio/speech events are encrypted in the stream and decode to a WAV chunk.
        audio_events = _rpc(
            base_url, secret, {"op": "events", "since": audio_since, "timeout_s": 0.1}
        )["events"]
        types = [event["type"] for event in audio_events]
        assert "speech" in types and "audio" in types
        audio = next(event for event in audio_events if event["type"] == "audio")
        assert audio["data"]["utterance_id"] == "u1" and audio["data"]["mime"] == "audio/wav"
        assert b64u_decode(audio["data"]["data"]).startswith(b"RIFF")

        # Long-poll waits and returns newly published state changes after the snapshot.
        since = snap["seq"]
        result_box: dict[str, Any] = {}

        def poll() -> None:
            result_box["value"] = _rpc(
                base_url, secret, {"op": "events", "since": since, "timeout_s": 2.0}, timeout=5.0
            )

        thread = threading.Thread(target=poll, daemon=True)
        thread.start()
        time.sleep(0.1)
        service.publish_state("speaking", "", "Говорю")
        thread.join(timeout=3.0)
        events = result_box["value"]["events"]
        assert [event["type"] for event in events] == ["state"]
        assert events[0]["data"]["state"] == "speaking"

        # Phone text command and recorded voice command.
        assert _rpc(base_url, secret, {"op": "command", "text": "  сделай чай  "}) == {
            "ok": True,
            "accepted": True,
        }
        assert callbacks.commands[-1] == "сделай чай"
        assert _rpc(base_url, secret, {"op": "command", "text": "  "})["ok"] is False
        assert _rpc(base_url, secret, {"op": "command", "text": "x" * 9000})["error"] == "command_too_long"
        voice = _rpc(
            base_url,
            secret,
            {"op": "voice", "audio": b64u_encode(_wav_bytes(0.1))},
        )
        assert voice["ok"] is True and voice["accepted"] is True
        assert voice["transcript"] == "компьютер, сделай чай"
        assert callbacks.commands[-1] == "компьютер, сделай чай"
        assert callbacks.voice_calls and callbacks.voice_calls[-1] > 44
        assert _rpc(base_url, secret, {"op": "voice", "audio": "%%%%"})["error"] == "invalid_audio_encoding"
        assert _rpc(base_url, secret, {"op": "voice", "audio": b64u_encode(b"not a wav")})["error"] == "invalid_wav"

        # Controls and action errors.
        assert _rpc(base_url, secret, {"op": "cancel"}) == {"ok": True, "cancelled": True}
        assert _rpc(base_url, secret, {"op": "pause"})["paused"] is True
        assert _rpc(base_url, secret, {"op": "resume"})["paused"] is False
        assert _rpc(base_url, secret, {"op": "toggle_pause"})["paused"] is True
        assert _rpc(base_url, secret, {"op": "clear_context"})["accepted"] is True
        assert _rpc(base_url, secret, {"op": "compact_context"})["accepted"] is True
        assert callbacks.actions == ["cancel", "pause", "resume", "toggle_pause", "clear", "compact"]
        assert _rpc(base_url, secret, {"op": "unknown"})["error"] == "unsupported_op"
        service.publish_error("сбой")
        service.publish_compacted("сжато")
        service.publish_context_action("очищено")
    finally:
        service.stop()
    assert not service.status()["running"]


def test_companion_key_rotation_rejects_old_phone_and_pairing_updates(tmp_path: Path):
    service, _callbacks = _start_service(tmp_path)
    try:
        old_secret = service.secret()
        old_uri = service.pairing_uri()
        base_url = service.status()["local_url"]
        new_uri = service.rotate_key()
        new_secret = service.secret()
        assert new_secret != old_secret and service.key_version == 2
        assert new_uri != old_uri
        assert parse_pairing_uri(new_uri).key == new_secret

        old_env = seal_envelope(old_secret, {"op": "snapshot"}, direction="request")
        assert _http_json(base_url, "/api/v1/rpc", old_env)[0] == 401
        assert _rpc(base_url, new_secret, {"op": "snapshot"})["ok"] is True
    finally:
        service.stop()


def test_companion_role_rejects_bad_public_url_and_disabled_service(tmp_path: Path):
    service = CompanionService(_config(tmp_path, public_url="http://insecure.example.test"))
    service.start()
    try:
        status = service.status()
        assert status["running"] is True
        assert status["public_url"] == "" and status["pairing_uri"] == ""
        assert "HTTPS" in status["error"]
    finally:
        service.stop()

    disabled = CompanionService(_config(tmp_path / "off", enabled=False))
    assert disabled.start() == ""
    status = disabled.status()
    assert status["enabled"] is False and status["running"] is False and status["pairing_uri"] == ""
    disabled.stop()


def test_companion_reload_applies_new_port_and_config(tmp_path: Path):
    service, _ = _start_service(tmp_path)
    try:
        old_url = service.status()["local_url"]
        service.reload(_config(tmp_path, name="Renamed PC"))
        status = service.status()
        assert status["name"] == "Renamed PC" and status["running"] is True
        assert status["pairing_uri"]
        assert old_url
    finally:
        service.stop()


# --- tunnel ----------------------------------------------------------------


def test_tunnel_parses_trycloudflare_url_and_resolves_executable(tmp_path: Path):
    changes: list[bool] = []
    tunnel = TunnelManager(tmp_path, local_url="http://127.0.0.1:39400", on_change=lambda: changes.append(True))
    bin_path = tmp_path / ".mydive" / "bin" / "cloudflared.exe"
    bin_path.parent.mkdir(parents=True)
    bin_path.write_bytes(b"MZ" + b"0" * 100)
    assert tunnel.resolve_executable() == bin_path

    class FakeProcess:
        def __init__(self):
            self.stdout = iter(
                [
                    "INF starting tunnel\n",
                    "INF |  https://alpha-beta-123.trycloudflare.com  |\n",
                ]
            )

        def wait(self, timeout=None):
            return 0

    process = FakeProcess()
    tunnel._stop_event.set()
    tunnel._process = process
    tunnel._read_tunnel_output(process)
    assert tunnel.public_url == "https://alpha-beta-123.trycloudflare.com"
    assert tunnel.status == "ready" and changes


# --- speech event hook and remote transcription ----------------------------


class _SpeechTTS:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def synthesize(self, text: str, voice: str | None = None) -> bytes:
        self.calls.append(text)
        return _wav_bytes(0.05)


class _SpeechPlayer:
    def __init__(self) -> None:
        self.played: list[int] = []

    def begin(self) -> None:
        return None

    def play_wav_bytes(self, wav: bytes, blocking: bool = True) -> None:
        self.played.append(len(wav))

    def stop(self) -> None:
        return None


class _FakeWake:
    aliases = ["компьютер"]


class _FakeSTT:
    def __init__(self) -> None:
        self.calls: list[tuple[int, str | None]] = []

    def transcribe(self, clip, language=None) -> str:
        self.calls.append((len(clip.pcm), language))
        return "компьютер, сделай чай"


def test_voice_assistant_streams_speech_events_and_transcribes_remote_audio():
    from mydive.runtime.voice import VoiceAssistant

    events: list[dict[str, Any]] = []
    player = _SpeechPlayer()
    tts = _SpeechTTS()
    stt = _FakeSTT()
    assistant = VoiceAssistant(
        mic=None,
        wake=_FakeWake(),
        stt=stt,
        tts=tts,
        player=player,
        agent=None,
        chunked_speech=False,
        on_speech_event=events.append,
    )
    assert assistant.transcribe_remote_audio(_wav_bytes(0.1)) == "сделай чай"
    assert stt.calls and stt.calls[-1][0] > 0
    with pytest.raises(ValueError):
        assistant.transcribe_remote_audio(_wav_bytes(61.0))

    events.clear()
    assert assistant._speak("Привет, Павел") is True
    actions = [event["action"] for event in events]
    assert actions == ["start", "chunk", "end"]
    assert events[0]["text"] == "Привет, Павел" and events[0]["utterance_id"]
    assert events[1]["utterance_id"] == events[0]["utterance_id"]
    assert events[1]["wav"].startswith(b"RIFF") and events[1]["text"] == "Привет, Павел"
    assert player.played and len(player.played) == 1
    # Desktop playback stop is forwarded so the paired phone stops its audio too.
    events.clear()
    assistant._stop_playback()
    assert [event["action"] for event in events] == ["stop"]


def test_companion_pair_dialog_shows_qr_and_rotates_key(monkeypatch, tmp_path: Path):
    import os

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication, QMessageBox

    app = QApplication.instance() or QApplication([])
    from mydive.companion.pairing import build_pairing_uri, generate_key
    from mydive.desktop.companion_ui import CompanionPairDialog

    key = generate_key()
    uri = build_pairing_uri(
        "d1234567890abc",
        "Test PC",
        "https://companion.example.test",
        key,
        mode="public",
    )

    class FakeService:
        def __init__(self):
            self.rotated = 0
            self.retried = 0
            self.current_uri = uri

        def pairing_uri(self):
            return self.current_uri

        def status(self):
            return {
                "enabled": True,
                "running": True,
                "desktop_id": "d1234567890abc",
                "name": "Test PC",
                "public_url": "https://companion.example.test",
                "pairing_uri": self.current_uri,
                "key_version": 1 + self.rotated,
                "tunnel": {"status": "ready"},
                "error": "",
                "phone_connected": False,
                "last_seen_at": 0,
                "last_seen_iso": "",
            }

        def rotate_key(self):
            self.rotated += 1
            self.current_uri = build_pairing_uri(
                "d1234567890abc",
                "Test PC",
                "https://companion.example.test",
                generate_key(),
                mode="public",
            )
            return self.current_uri

        def retry_tunnel(self):
            self.retried += 1
            return self.status()

    service = FakeService()
    dialog = CompanionPairDialog(service)
    try:
        dialog.refresh()
        assert dialog.uri_edit.toPlainText() == uri
        assert dialog.qr_label.pixmap() is not None and not dialog.qr_label.pixmap().isNull()
        assert "Test PC" in dialog.info_label.text()
        dialog._copy_uri()
        assert QApplication.clipboard().text() == uri

        monkeypatch.setattr(QMessageBox, "question", lambda *args, **kwargs: QMessageBox.StandardButton.Yes)
        old_uri = service.current_uri
        dialog._rotate_key()
        assert service.rotated == 1 and service.current_uri != old_uri
        dialog.refresh()
        assert dialog.uri_edit.toPlainText() == service.current_uri
    finally:
        dialog.close()
        app.processEvents()


def test_open_companion_dialog_does_not_pass_controller_as_qdialog_parent(monkeypatch):
    from types import SimpleNamespace

    from mydive.desktop import app as app_module

    seen: list[Any] = []

    class FakeDialog:
        def __init__(self, service, parent=None):
            seen.append(parent)
            if parent is not None:
                raise TypeError("DesktopController is not a QWidget")

        def setWindowIcon(self, icon):
            return None

        def exec(self):
            return 0

    monkeypatch.setattr(app_module, "CompanionPairDialog", FakeDialog)
    controller = SimpleNamespace(
        _companion_dialog=None,
        companion=object(),
        indicator=SimpleNamespace(state=lambda: "waiting_wake"),
        _icon=lambda state: None,
        activity=SimpleNamespace(add=lambda line: None),
    )
    app_module.DesktopController.open_companion_dialog(controller)
    assert seen == [None]
    assert controller._companion_dialog is None


def test_assistant_service_forwards_speech_callback_only_when_set(tmp_path: Path):
    from mydive.desktop.service import AssistantService

    seen: list[bool] = []

    def factory(cfg, **kwargs):
        seen.append("on_speech_event" in kwargs)

        class FakeAssistant:
            def enqueue_text_command(self, text):
                return None

            def run_once(self):
                time.sleep(0.05)

            def close(self):
                return None

        return FakeAssistant()

    service = AssistantService(Config({}, tmp_path), assistant_factory=factory)
    service.start()
    time.sleep(0.1)
    service.stop(timeout=2.0)
    assert seen == [False]

    seen.clear()
    service2 = AssistantService(
        Config({}, tmp_path),
        assistant_factory=factory,
        on_speech_event=lambda event: None,
    )
    service2.start()
    time.sleep(0.1)
    service2.stop(timeout=2.0)
    assert seen == [True]
