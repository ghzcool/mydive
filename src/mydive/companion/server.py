"""Local encrypted HTTP JSON-RPC server for the Android companion."""

from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable

from .crypto import (
    AuthError,
    PROTOCOL_VERSION,
    ReplayGuard,
    b64u_encode,
    open_envelope,
    seal_envelope,
)

MAX_BODY_BYTES = 12 * 1024 * 1024
_SERVER_NAME = "mydive-companion"


class _CompanionHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 64


class CompanionServer:
    """Serves ``GET /health`` and encrypted ``POST /api/v1/rpc`` on loopback."""

    def __init__(
        self,
        *,
        host: str = "127.0.0.1",
        port: int = 39400,
        get_secret: Callable[[], bytes],
        rpc_handler: Callable[[dict[str, Any], str], dict[str, Any]],
        on_log: Callable[[str], None] | None = None,
    ):
        self.host = str(host or "127.0.0.1")
        self.requested_port = int(port or 0)
        self.get_secret = get_secret
        self.rpc_handler = rpc_handler
        self.on_log = on_log
        self.replay_guard = ReplayGuard(ttl_s=900.0, max_items=8192)
        self._server: _CompanionHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._lock = threading.RLock()
        self._fail_lock = threading.Lock()
        self._consecutive_failures = 0
        self.port = 0
        self.host_bound = ""

    @property
    def running(self) -> bool:
        thread = self._thread
        return bool(self._server is not None and thread is not None and thread.is_alive())

    @property
    def base_url(self) -> str:
        host = self.host_bound or self.host
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        return f"http://{host}:{self.port}"

    def _log(self, message: str) -> None:
        if self.on_log is not None:
            try:
                self.on_log(message)
            except Exception:  # noqa: BLE001
                pass

    def start(self) -> str:
        with self._lock:
            if self.running:
                return self.base_url
            server_ref = self

            class Handler(BaseHTTPRequestHandler):
                # One request per connection keeps tunnel/proxy behavior predictable and
                # avoids half-closed keep-alive races on loopback/proxy paths.
                protocol_version = "HTTP/1.0"
                disable_nagle_algorithm = True

                def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                    return

                def _send_json(self, status: int, payload: dict[str, Any]) -> None:
                    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
                    self.send_response(int(status))
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("X-Content-Type-Options", "nosniff")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    try:
                        self.wfile.write(body)
                    except OSError:
                        pass

                def do_GET(self) -> None:  # noqa: N802
                    path = self.path.split("?", 1)[0]
                    if path == "/health":
                        self._send_json(
                            200,
                            {
                                "ok": True,
                                "service": _SERVER_NAME,
                                "protocol": PROTOCOL_VERSION,
                                # Unauthenticated server time (epoch seconds) lets the
                                # phone synchronize envelope timestamps when its clock
                                # differs from the computer clock.
                                "time": int(time.time()),
                            },
                        )
                        return
                    self._send_json(404, {"ok": False, "error": "not_found"})

                def do_POST(self) -> None:  # noqa: N802
                    path = self.path.split("?", 1)[0]
                    if path != "/api/v1/rpc":
                        self._send_json(404, {"ok": False, "error": "not_found"})
                        return
                    try:
                        length = int(self.headers.get("Content-Length", "0") or "0")
                    except ValueError:
                        length = 0
                    if length <= 0 or length > MAX_BODY_BYTES:
                        self._send_json(413, {"ok": False, "error": "payload_too_large"})
                        return
                    try:
                        raw = self.rfile.read(length)
                        envelope = json.loads(raw.decode("utf-8"))
                    except Exception:  # noqa: BLE001
                        self._send_json(400, {"ok": False, "error": "bad_request"})
                        return
                    try:
                        secret = server_ref.get_secret()
                        payload = open_envelope(secret, envelope, direction="request")
                        nonce = str(envelope.get("nonce") or "")
                        if not server_ref.replay_guard.accept(nonce):
                            raise AuthError("replayed envelope")
                        with server_ref._fail_lock:
                            server_ref._consecutive_failures = 0
                    except AuthError as exc:
                        server_ref._log(f"[companion] rpc unauthorized: {exc}")
                        with server_ref._fail_lock:
                            server_ref._consecutive_failures = min(
                                10, server_ref._consecutive_failures + 1
                            )
                            delay = min(0.5, 0.02 * server_ref._consecutive_failures)
                        time.sleep(delay)
                        self._send_json(
                            401,
                            {
                                "ok": False,
                                "error": "unauthorized",
                                "reason": str(exc),
                            },
                        )
                        return
                    except Exception as exc:  # noqa: BLE001
                        server_ref._log(f"[companion] rpc open failed: {type(exc).__name__}: {exc}")
                        self._send_json(500, {"ok": False, "error": "server_error"})
                        return
                    try:
                        response = server_ref.rpc_handler(payload, self.client_address[0])
                        if not isinstance(response, dict):
                            response = {"ok": True, "result": response}
                    except Exception as exc:  # noqa: BLE001 - tools must not leak internals
                        server_ref._log(
                            f"[companion] rpc handler error: {type(exc).__name__}: {exc}"
                        )
                        response = {
                            "ok": False,
                            "error": "internal_error",
                            "message": f"{type(exc).__name__}: {exc}",
                        }
                    try:
                        sealed = seal_envelope(
                            server_ref.get_secret(), response, direction="response"
                        )
                    except Exception as exc:  # noqa: BLE001
                        server_ref._log(
                            f"[companion] rpc seal failed: {type(exc).__name__}: {exc}"
                        )
                        self._send_json(500, {"ok": False, "error": "server_error"})
                        return
                    self._send_json(200, sealed)

            try:
                httpd = _CompanionHTTPServer((self.host, self.requested_port), Handler)
            except OSError:
                if self.requested_port == 0:
                    raise
                httpd = _CompanionHTTPServer((self.host, 0), Handler)
            self._server = httpd
            self.port = int(httpd.server_address[1])
            self.host_bound = str(httpd.server_address[0])
            thread = threading.Thread(
                target=httpd.serve_forever,
                kwargs={"poll_interval": 0.25},
                daemon=True,
                name="mydive-companion-http",
            )
            self._thread = thread
            thread.start()
            self._log(f"[companion] encrypted server listening on {self.base_url}")
            return self.base_url

    def stop(self) -> None:
        with self._lock:
            httpd = self._server
            thread = self._thread
            self._server = None
            self._thread = None
        if httpd is not None:
            try:
                httpd.shutdown()
            except Exception:  # noqa: BLE001
                pass
            try:
                httpd.server_close()
            except Exception:  # noqa: BLE001
                pass
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=2.0)

    def clear_replay_cache(self) -> None:
        self.replay_guard.clear()


__all__ = ["CompanionServer", "MAX_BODY_BYTES", "b64u_encode"]
