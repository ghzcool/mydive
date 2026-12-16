"""Local HTTP bridge connecting MyDive to the user's Chrome browser extension."""

from __future__ import annotations

import json
import os
import queue
import shutil
import subprocess
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

DEFAULT_BRIDGE_PORT = 39217
BRIDGE_PORT_ATTEMPTS = 4
CONNECTED_TIMEOUT_S = 6.0


class BrowserBridgeNotConnected(RuntimeError):
    """Raised when the Chrome extension is not installed/connected."""


class BrowserBridgeTimeout(RuntimeError):
    """Raised when the extension does not answer a command in time."""


def _make_handler(owner: "BrowserBridgeServer"):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - stdlib signature
            return

        def _send(self, code: int, payload: dict[str, Any]) -> None:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.end_headers()
            self.wfile.write(data)

        def do_OPTIONS(self) -> None:  # noqa: N802
            self.send_response(204)
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            query = parse_qs(parsed.query)
            if parsed.path == "/ping":
                self._send(200, {"ok": True, "app": "MyDive", "version": 1})
                return
            if parsed.path == "/poll":
                client = (query.get("client") or [""])[0]
                owner._touch(client)
                command = owner._next_command()
                self._send(200, {"ok": True, "command": command})
                return
            if parsed.path == "/status":
                self._send(200, {"ok": True, **owner.status()})
                return
            self._send(404, {"ok": False, "error": "not found"})

        def do_POST(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            if parsed.path != "/result":
                self._send(404, {"ok": False, "error": "not found"})
                return
            try:
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(min(length, 8_000_000)) if length > 0 else b"{}"
                payload = json.loads(raw.decode("utf-8"))
            except Exception as exc:  # noqa: BLE001
                self._send(400, {"ok": False, "error": f"invalid result: {exc}"})
                return
            owner._touch("")
            owner._resolve(payload if isinstance(payload, dict) else {})
            self._send(200, {"ok": True})

    return Handler


class BrowserBridgeServer:
    """Threaded localhost server that queues commands for the Chrome extension."""

    def __init__(self, host: str = "127.0.0.1", port: int = DEFAULT_BRIDGE_PORT, port_attempts: int = BRIDGE_PORT_ATTEMPTS):
        self.host = host
        self._commands: "queue.Queue[dict[str, Any]]" = queue.Queue()
        self._pending: dict[str, dict[str, Any]] = {}
        self._lock = threading.Lock()
        self._last_seen = 0.0
        self._client_id = ""
        self._connected_event = threading.Event()
        self._httpd: ThreadingHTTPServer | None = None
        self.port = int(port)
        last_exc: Exception | None = None
        attempts = max(1, int(port_attempts))
        for candidate in range(int(port), int(port) + attempts):
            try:
                self._httpd = ThreadingHTTPServer((host, candidate), _make_handler(self))
                self.port = int(self._httpd.server_address[1])
                break
            except OSError as exc:
                last_exc = exc
        if self._httpd is None:
            raise RuntimeError(f"Could not bind MyDive browser bridge on ports {port}..{int(port) + attempts - 1}: {last_exc}")
        self._httpd.daemon_threads = True
        self._thread = threading.Thread(
            target=self._httpd.serve_forever,
            daemon=True,
            name=f"mydive-browser-bridge-{self.port}",
        )
        self._thread.start()

    def stop(self) -> None:
        httpd = self._httpd
        self._httpd = None
        if httpd is not None:
            try:
                httpd.shutdown()
                httpd.server_close()
            except Exception:  # noqa: BLE001
                pass

    # --- extension side -------------------------------------------------
    def _touch(self, client_id: str) -> None:
        with self._lock:
            self._last_seen = time.time()
            if client_id:
                self._client_id = str(client_id)
            self._connected_event.set()
            now = self._last_seen
        # Drop pending commands whose extension went away? handled per command timeout.

    def _next_command(self) -> dict[str, Any] | None:
        try:
            return self._commands.get_nowait()
        except queue.Empty:
            return None

    def _resolve(self, payload: dict[str, Any]) -> None:
        command_id = str(payload.get("id") or "")
        if not command_id:
            return
        with self._lock:
            item = self._pending.get(command_id)
            if item is None:
                return
            item["ok"] = bool(payload.get("ok", False))
            item["result"] = payload.get("result")
            item["error"] = str(payload.get("error") or "")
            item["event"].set()

    # --- Python side ----------------------------------------------------
    def is_connected(self) -> bool:
        with self._lock:
            return (time.time() - self._last_seen) < CONNECTED_TIMEOUT_S

    def wait_connected(self, timeout: float = 1.5) -> bool:
        if self.is_connected():
            return True
        self._connected_event.wait(timeout)
        return self.is_connected()

    def status(self) -> dict[str, Any]:
        with self._lock:
            return {
                "port": self.port,
                "connected": (time.time() - self._last_seen) < CONNECTED_TIMEOUT_S,
                "client_id": self._client_id,
                "pending": len(self._pending),
            }

    def run_command(self, action: str, params: dict[str, Any] | None = None, timeout: float = 30.0) -> Any:
        if not self.is_connected():
            raise BrowserBridgeNotConnected("Chrome extension MyDive Browser Bridge is not connected")
        command_id = uuid.uuid4().hex
        item: dict[str, Any] = {"event": threading.Event(), "ok": False, "result": None, "error": ""}
        with self._lock:
            self._pending[command_id] = item
        self._commands.put({"id": command_id, "action": str(action), "params": dict(params or {})})
        if not item["event"].wait(timeout):
            with self._lock:
                self._pending.pop(command_id, None)
            raise BrowserBridgeTimeout(f"Browser extension did not answer '{action}' within {timeout:.0f}s")
        with self._lock:
            self._pending.pop(command_id, None)
        if not item["ok"]:
            raise RuntimeError(item["error"] or f"Browser extension command '{action}' failed")
        return item["result"]


_BRIDGES_LOCK = threading.Lock()
_BRIDGES: dict[int, BrowserBridgeServer] = {}


def get_bridge_server(port: int = DEFAULT_BRIDGE_PORT) -> BrowserBridgeServer:
    """Return (starting if needed) the process-wide browser bridge server."""
    key = int(port)
    with _BRIDGES_LOCK:
        server = _BRIDGES.get(key)
        if server is not None:
            return server
        server = BrowserBridgeServer(port=key)
        _BRIDGES[key] = server
        return server


def start_browser_bridge(port: int = DEFAULT_BRIDGE_PORT) -> BrowserBridgeServer:
    return get_bridge_server(port)


def extension_source_dir() -> Path:
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        bundled = Path(getattr(sys, "_MEIPASS")) / "chrome-extension"
        if bundled.is_dir():
            return bundled
    repo_candidate = Path(__file__).resolve().parents[3] / "chrome-extension"
    if repo_candidate.is_dir():
        return repo_candidate
    cwd_candidate = Path.cwd() / "chrome-extension"
    if cwd_candidate.is_dir():
        return cwd_candidate
    return repo_candidate


def ensure_extension_dir(destination_root: str | Path) -> Path:
    """Copy the bundled extension into a stable user-visible folder and return that path."""
    source = extension_source_dir()
    dest = Path(destination_root).expanduser() / "chrome-extension"
    if not source.is_dir():
        return source
    try:
        if source.resolve() == dest.resolve():
            return dest
    except OSError:
        pass
    try:
        dest.mkdir(parents=True, exist_ok=True)
        for item in source.rglob("*"):
            if not item.is_file():
                continue
            rel = item.relative_to(source)
            target = dest / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            data = item.read_bytes()
            if not target.is_file() or target.read_bytes() != data:
                target.write_bytes(data)
        return dest
    except Exception:  # noqa: BLE001 - fallback to bundled folder
        return source


def extension_missing_message(extension_dir: str | Path, opened: bool = False) -> str:
    path = str(extension_dir)
    opened_text = (
        " Папка расширения и страница chrome://extensions уже открыты (если браузер доступен)."
        if opened
        else ""
    )
    return (
        "Расширение MyDive Browser Bridge для Chrome не установлено или не подключено. "
        "Предложи пользователю установить и связать его: откройте chrome://extensions, включите «Режим разработчика», "
        "нажмите «Загрузить распакованное» и выберите папку: "
        f"{path}. После загрузки расширение автоматически подключится к MyDive (localhost bridge).{opened_text} "
        "После подключения повторите задачу в браузере пользователя."
    )


def open_extension_install_helper(extension_dir: str | Path) -> None:
    """Open the extension folder in Explorer and try to open chrome://extensions."""
    path = Path(extension_dir)
    try:
        if path.is_dir():
            os.startfile(str(path))  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001
        pass
    candidates = [
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        os.path.join(os.environ.get("LOCALAPPDATA", ""), r"Google\Chrome\Application\chrome.exe"),
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    ]
    for exe in candidates:
        if exe and os.path.isfile(exe):
            try:
                subprocess.Popen([exe, "chrome://extensions"], close_fds=True)
                return
            except Exception:  # noqa: BLE001
                continue
