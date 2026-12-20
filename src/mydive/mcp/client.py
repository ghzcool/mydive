"""Model Context Protocol client (JSON-RPC over stdio and streamable HTTP)."""

from __future__ import annotations

import json
import os
import re
import subprocess
import threading
import time
from collections import deque
from itertools import count
from pathlib import Path
from typing import Any, Callable

import httpx

from .. import __version__
from ..proc import hidden_process_kwargs

DEFAULT_PROTOCOL_VERSION = "2024-11-05"
CLIENT_NAME = "MyDive"
_MAX_CURSOR_PAGES = 20
_ENV_PATTERN = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")


class MCPError(RuntimeError):
    """Raised when an MCP server returns an error or cannot be reached."""


class MCPTimeoutError(TimeoutError):
    """Raised when an MCP request exceeds its timeout."""


def _expand_env_value(value: Any) -> str:
    text = str(value if value is not None else "")
    for pattern in (
        _ENV_PATTERN,
        re.compile(r"%([A-Za-z_][A-Za-z0-9_]*)%"),
    ):
        text = pattern.sub(lambda m: os.environ.get(m.group(1), ""), text)
    return text


def _terminate_process_tree(proc: subprocess.Popen[bytes]) -> None:
    """Stop a stdio server and all child processes it started."""
    try:
        import psutil

        parent = psutil.Process(proc.pid)
        children = parent.children(recursive=True)
        for child in children:
            try:
                child.terminate()
            except Exception:  # noqa: BLE001
                pass
        try:
            parent.terminate()
        except Exception:  # noqa: BLE001
            pass
        gone, alive = psutil.wait_procs([parent, *children], timeout=1.5)
        for item in alive:
            try:
                item.kill()
            except Exception:  # noqa: BLE001
                pass
    except Exception:  # noqa: BLE001
        try:
            proc.kill()
        except Exception:  # noqa: BLE001
            pass
    try:
        proc.wait(timeout=1.0)
    except Exception:  # noqa: BLE001
        pass
    for stream in (proc.stdin, proc.stdout, proc.stderr):
        try:
            if stream is not None:
                stream.close()
        except Exception:  # noqa: BLE001
            pass


def _parse_sse_messages(text: str) -> list[dict[str, Any]]:
    """Extract JSON-RPC messages from a text/event-stream body."""
    messages: list[dict[str, Any]] = []
    data_lines: list[str] = []

    def flush() -> None:
        if not data_lines:
            return
        payload = "\n".join(data_lines).strip()
        data_lines.clear()
        if not payload:
            return
        try:
            parsed = json.loads(payload)
        except Exception:  # noqa: BLE001 - ignore malformed/comment events
            return
        if isinstance(parsed, dict):
            messages.append(parsed)
        elif isinstance(parsed, list):
            messages.extend(item for item in parsed if isinstance(item, dict))

    for raw in str(text or "").splitlines():
        if raw == "":
            flush()
            continue
        if raw.startswith(":"):
            continue
        if raw.startswith("data:"):
            data_lines.append(raw[5:].lstrip(" "))
        # event/id/retry fields are not needed for the response payload.
    flush()
    return messages


class MCPClient:
    """Synchronous MCP client supporting stdio and streamable HTTP transports."""

    def __init__(
        self,
        server: dict[str, Any],
        *,
        protocol_version: str = DEFAULT_PROTOCOL_VERSION,
        http_client_factory: Callable[..., httpx.Client] | None = None,
        on_log: Callable[[str], None] | None = None,
    ):
        self.server = dict(server or {})
        self.server_id = str(self.server.get("id") or self.server.get("name") or "mcp")
        self.transport = str(self.server.get("transport") or "stdio").strip().lower()
        self.protocol_version = str(protocol_version or DEFAULT_PROTOCOL_VERSION)
        self.timeout_s = max(1.0, float(self.server.get("timeout_s") or 60.0))
        self.startup_timeout_s = max(1.0, float(self.server.get("startup_timeout_s") or 30.0))
        self._http_client_factory = http_client_factory
        self._on_log = on_log

        self.server_info: dict[str, Any] = {}
        self.server_capabilities: dict[str, Any] = {}
        self.negotiated_version = ""
        self.session_id = ""
        self._connected = False
        self._closed = False

        self._process: subprocess.Popen[bytes] | None = None
        self._reader_thread: threading.Thread | None = None
        self._stderr_thread: threading.Thread | None = None
        self._stderr_tail: deque[str] = deque(maxlen=40)
        self._responses: dict[str, dict[str, Any]] = {}
        self._response_cond = threading.Condition()
        self._write_lock = threading.RLock()
        self._id_counter = count(1)
        self._http: httpx.Client | None = None
        self._http_lock = threading.Lock()

    @property
    def connected(self) -> bool:
        if not self._connected:
            return False
        if self.transport == "stdio":
            proc = self._process
            return bool(proc is not None and proc.poll() is None)
        return self._http is not None

    def info(self) -> dict[str, Any]:
        return {
            "server_id": self.server_id,
            "transport": self.transport,
            "connected": self.connected,
            "protocol_version": self.negotiated_version or self.protocol_version,
            "server_info": dict(self.server_info),
            "capabilities": dict(self.server_capabilities),
        }

    def _log(self, message: str) -> None:
        if self._on_log is not None:
            try:
                self._on_log(message)
            except Exception:  # noqa: BLE001
                pass

    def _stderr_text(self) -> str:
        text = " | ".join(line for line in self._stderr_tail if line)
        return text[-1200:] if text else ""

    # --- stdio transport ------------------------------------------------
    def _start_stdio(self) -> None:
        command = str(self.server.get("command") or "").strip()
        if not command:
            raise MCPError("stdio MCP server requires a command")
        args = self.server.get("args") or []
        if isinstance(args, str):
            import shlex

            args = shlex.split(args)
        argv = [command, *[str(item) for item in args]]
        env = dict(os.environ)
        extra_env = self.server.get("env") or {}
        if isinstance(extra_env, dict):
            for key, value in extra_env.items():
                env[str(key)] = _expand_env_value(value)
        cwd = str(self.server.get("cwd") or "").strip()
        if not cwd:
            cwd = None
        self._log(f"[mcp] starting stdio server {self.server_id}: {command}")
        try:
            proc = subprocess.Popen(
                argv,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                cwd=cwd,
                env=env,
                bufsize=0,
                **hidden_process_kwargs(),
            )
        except Exception as exc:  # noqa: BLE001
            raise MCPError(f"failed to start stdio MCP server '{self.server_id}': {exc}") from exc
        self._process = proc
        self._reader_thread = threading.Thread(
            target=self._stdio_reader_loop,
            args=(proc,),
            daemon=True,
            name=f"mydive-mcp-reader-{self.server_id}",
        )
        self._reader_thread.start()
        self._stderr_thread = threading.Thread(
            target=self._stdio_stderr_loop,
            args=(proc,),
            daemon=True,
            name=f"mydive-mcp-stderr-{self.server_id}",
        )
        self._stderr_thread.start()

    def _stdio_reader_loop(self, proc: subprocess.Popen[bytes]) -> None:
        stream = proc.stdout
        if stream is None:
            return
        try:
            while True:
                raw = stream.readline()
                if not raw:
                    break
                line = raw.decode("utf-8-sig", errors="replace").strip()
                if not line:
                    continue
                try:
                    message = json.loads(line)
                except Exception:  # noqa: BLE001 - ignore non-protocol output
                    continue
                if not isinstance(message, dict):
                    continue
                self._handle_incoming(message, proc)
        except Exception as exc:  # noqa: BLE001
            self._log(f"[mcp] stdio reader stopped: {exc}")
        finally:
            with self._response_cond:
                self._response_cond.notify_all()

    def _stdio_stderr_loop(self, proc: subprocess.Popen[bytes]) -> None:
        stream = proc.stderr
        if stream is None:
            return
        try:
            while True:
                raw = stream.readline()
                if not raw:
                    break
                line = raw.decode("utf-8-sig", errors="replace").rstrip()
                if line:
                    self._stderr_tail.append(line)
        except Exception:  # noqa: BLE001
            pass

    def _handle_incoming(
        self,
        message: dict[str, Any],
        proc: subprocess.Popen[bytes] | None = None,
    ) -> None:
        if "method" in message and "id" in message:
            # Server-initiated request (sampling/roots/etc.): decline politely so it
            # does not hang waiting for a response we cannot provide.
            reply = {
                "jsonrpc": "2.0",
                "id": message.get("id"),
                "error": {"code": -32601, "message": "Client does not support this request"},
            }
            if proc is not None:
                try:
                    self._write_stdio(reply)
                except Exception:  # noqa: BLE001
                    pass
            return
        if "method" in message:
            # Notification (logging/progress/etc.) — no response is expected.
            return
        if "id" in message and ("result" in message or "error" in message):
            rid = str(message.get("id"))
            with self._response_cond:
                self._responses[rid] = message
                self._response_cond.notify_all()

    def _write_stdio(self, payload: dict[str, Any]) -> None:
        proc = self._process
        if proc is None or proc.stdin is None or proc.poll() is not None:
            raise MCPError(
                f"MCP server '{self.server_id}' is not running"
                + (f": {self._stderr_text()}" if self._stderr_text() else "")
            )
        data = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
        with self._write_lock:
            proc.stdin.write(data)
            proc.stdin.flush()

    # --- HTTP transport -------------------------------------------------
    def _start_http(self) -> None:
        url = str(self.server.get("url") or "").strip()
        if not url:
            raise MCPError("http MCP server requires a url")
        headers = {
            "Accept": "application/json, text/event-stream",
            "User-Agent": f"MyDive/{__version__} MCP client",
        }
        extra = self.server.get("headers") or {}
        if isinstance(extra, dict):
            for key, value in extra.items():
                headers[str(key)] = _expand_env_value(value)
        kwargs: dict[str, Any] = {
            "timeout": httpx.Timeout(connect=10.0, read=self.timeout_s, write=30.0, pool=10.0),
            "follow_redirects": True,
            "headers": headers,
        }
        if self._http_client_factory is not None:
            self._http = self._http_client_factory(**kwargs)
        else:
            self._http = httpx.Client(**kwargs)
        self._http_url = url
        self._log(f"[mcp] using streamable HTTP server {self.server_id}")

    def _http_headers(self) -> dict[str, str]:
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": self.negotiated_version or self.protocol_version,
        }
        if self.session_id:
            headers["Mcp-Session-Id"] = self.session_id
        return headers

    def _http_send(self, payload: dict[str, Any], *, timeout: float | None = None) -> dict[str, Any] | None:
        if self._http is None:
            raise MCPError(f"HTTP MCP server '{self.server_id}' is not connected")
        wait = self.timeout_s if timeout is None else max(1.0, float(timeout))
        try:
            response = self._http.post(
                self._http_url,
                json=payload,
                headers=self._http_headers(),
                timeout=wait,
            )
        except Exception as exc:  # noqa: BLE001
            raise MCPError(f"HTTP request to MCP server '{self.server_id}' failed: {exc}") from exc
        sid = response.headers.get("mcp-session-id") or response.headers.get("Mcp-Session-Id")
        if sid:
            self.session_id = str(sid)
        status = int(response.status_code)
        if status >= 400:
            detail = ""
            try:
                detail = response.text[:500]
            except Exception:  # noqa: BLE001
                pass
            raise MCPError(f"HTTP {status} from MCP server '{self.server_id}': {detail}")
        if status == 202 or not response.content:
            return None
        content_type = str(response.headers.get("content-type") or "").lower()
        if "text/event-stream" in content_type:
            messages = _parse_sse_messages(response.text)
            requested_id = payload.get("id")
            for message in messages:
                if requested_id is not None and str(message.get("id")) == str(requested_id):
                    return message
                self._handle_incoming(message)
            return None
        try:
            data = response.json()
        except Exception as exc:  # noqa: BLE001
            raise MCPError(
                f"invalid JSON from MCP server '{self.server_id}': {exc}"
            ) from exc
        if isinstance(data, dict):
            if "method" in data and "id" in data:
                self._handle_incoming(data)
                return None
            return data
        if isinstance(data, list):
            for item in data:
                if isinstance(item, dict) and str(item.get("id")) == str(payload.get("id")):
                    return item
            return None
        return None

    # --- JSON-RPC -------------------------------------------------------
    def _request_http(self, method: str, params: dict[str, Any] | None, timeout: float) -> Any:
        rid = next(self._id_counter)
        payload = {"jsonrpc": "2.0", "id": rid, "method": method, "params": params or {}}
        with self._http_lock:
            message = self._http_send(payload, timeout=timeout)
        if message is None:
            raise MCPError(f"empty response to MCP request '{method}' from '{self.server_id}'")
        if "error" in message:
            error = message.get("error") or {}
            raise MCPError(
                f"MCP {method} failed on '{self.server_id}': "
                f"{error.get('message') or error} (code {error.get('code')})"
            )
        return message.get("result")

    def _request_stdio(self, method: str, params: dict[str, Any] | None, timeout: float) -> Any:
        rid = next(self._id_counter)
        payload = {"jsonrpc": "2.0", "id": rid, "method": method, "params": params or {}}
        key = str(rid)
        with self._write_lock:
            self._write_stdio(payload)
        deadline = time.monotonic() + timeout
        with self._response_cond:
            while key not in self._responses:
                proc = self._process
                if proc is None or proc.poll() is not None:
                    raise MCPError(
                        f"MCP server '{self.server_id}' exited"
                        + (f": {self._stderr_text()}" if self._stderr_text() else "")
                    )
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise MCPTimeoutError(
                        f"MCP request '{method}' to '{self.server_id}' timed out after {timeout:.0f}s"
                    )
                self._response_cond.wait(timeout=min(remaining, 0.25))
            message = self._responses.pop(key)
        if "error" in message:
            error = message.get("error") or {}
            raise MCPError(
                f"MCP {method} failed on '{self.server_id}': "
                f"{error.get('message') or error} (code {error.get('code')})"
            )
        return message.get("result")

    def request(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        timeout: float | None = None,
    ) -> Any:
        if not self.connected and not (self._process is not None or self._http is not None):
            raise MCPError(f"MCP server '{self.server_id}' is not connected")
        wait = self.timeout_s if timeout is None else max(1.0, float(timeout))
        if self.transport == "http":
            return self._request_http(method, params, wait)
        return self._request_stdio(method, params, wait)

    def notify(self, method: str, params: dict[str, Any] | None = None) -> None:
        payload = {"jsonrpc": "2.0", "method": method, "params": params or {}}
        if self.transport == "http":
            with self._http_lock:
                self._http_send(payload, timeout=min(self.timeout_s, 15.0))
            return
        with self._write_lock:
            self._write_stdio(payload)

    def connect(self) -> dict[str, Any]:
        if self.connected:
            return self.info()
        if self._closed:
            raise MCPError(f"MCP client '{self.server_id}' is closed")
        if self.transport == "stdio":
            self._start_stdio()
        elif self.transport == "http":
            self._start_http()
        else:
            raise MCPError(
                f"unsupported MCP transport '{self.transport}' (use stdio or http)"
            )
        try:
            result = self.request(
                "initialize",
                {
                    "protocolVersion": self.protocol_version,
                    "capabilities": {},
                    "clientInfo": {"name": CLIENT_NAME, "version": __version__},
                },
                timeout=self.startup_timeout_s,
            )
            if not isinstance(result, dict):
                raise MCPError(f"invalid initialize response from MCP server '{self.server_id}'")
            self.server_info = dict(result.get("serverInfo") or {})
            self.server_capabilities = dict(result.get("capabilities") or {})
            self.negotiated_version = str(result.get("protocolVersion") or self.protocol_version)
            self.notify("notifications/initialized", {})
            self._connected = True
            return self.info()
        except Exception:
            self.close()
            raise

    # --- MCP methods ----------------------------------------------------
    def list_tools(self) -> list[dict[str, Any]]:
        tools: list[dict[str, Any]] = []
        cursor: str | None = None
        for _ in range(_MAX_CURSOR_PAGES):
            params: dict[str, Any] = {}
            if cursor:
                params["cursor"] = cursor
            result = self.request("tools/list", params) or {}
            if isinstance(result, dict):
                tools.extend(item for item in (result.get("tools") or []) if isinstance(item, dict))
                cursor = result.get("nextCursor")
            else:
                cursor = None
            if not cursor:
                break
        return tools

    def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        result = self.request(
            "tools/call",
            {"name": str(name), "arguments": dict(arguments or {})},
        )
        return result if isinstance(result, dict) else {"content": result}

    def list_resources(self) -> list[dict[str, Any]]:
        resources: list[dict[str, Any]] = []
        cursor: str | None = None
        for _ in range(_MAX_CURSOR_PAGES):
            params: dict[str, Any] = {}
            if cursor:
                params["cursor"] = cursor
            result = self.request("resources/list", params) or {}
            if isinstance(result, dict):
                resources.extend(
                    item for item in (result.get("resources") or []) if isinstance(item, dict)
                )
                cursor = result.get("nextCursor")
            else:
                cursor = None
            if not cursor:
                break
        return resources

    def read_resource(self, uri: str) -> dict[str, Any]:
        result = self.request("resources/read", {"uri": str(uri)})
        return result if isinstance(result, dict) else {"contents": result}

    def list_prompts(self) -> list[dict[str, Any]]:
        prompts: list[dict[str, Any]] = []
        cursor: str | None = None
        for _ in range(_MAX_CURSOR_PAGES):
            params: dict[str, Any] = {}
            if cursor:
                params["cursor"] = cursor
            result = self.request("prompts/list", params) or {}
            if isinstance(result, dict):
                prompts.extend(
                    item for item in (result.get("prompts") or []) if isinstance(item, dict)
                )
                cursor = result.get("nextCursor")
            else:
                cursor = None
            if not cursor:
                break
        return prompts

    def get_prompt(self, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        result = self.request(
            "prompts/get",
            {"name": str(name), "arguments": dict(arguments or {})},
        )
        return result if isinstance(result, dict) else {"messages": result}

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._connected = False
        proc = self._process
        self._process = None
        if proc is not None:
            _terminate_process_tree(proc)
        for thread in (self._reader_thread, self._stderr_thread):
            if thread is not None and thread.is_alive() and thread is not threading.current_thread():
                try:
                    thread.join(timeout=1.0)
                except Exception:  # noqa: BLE001
                    pass
        self._reader_thread = None
        self._stderr_thread = None
        http = self._http
        self._http = None
        if http is not None:
            try:
                if self.session_id and getattr(self, "_http_url", ""):
                    try:
                        http.delete(
                            self._http_url,
                            headers=self._http_headers(),
                            timeout=3.0,
                        )
                    except Exception:  # noqa: BLE001
                        pass
                http.close()
            except Exception:  # noqa: BLE001
                pass
        with self._response_cond:
            self._responses.clear()
            self._response_cond.notify_all()
