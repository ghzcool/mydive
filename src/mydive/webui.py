"""Local web UI server: LLM-created pages with event feedback APIs."""

from __future__ import annotations

import json
import re
import threading
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

DEFAULT_WEBUI_PORT = 39300
_PAGE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

_JS_SHIM = """
<script>
(function () {
  const pageId = __PAGE_ID__;
  async function send(type, payload) {
    const data = Object.assign({type: type, page_id: pageId}, payload || {});
    try {
      await fetch('/api/pages/' + encodeURIComponent(pageId) + '/event', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify(data)
      });
    } catch (e) {}
    return data;
  }
  window.mydive = {pageId: pageId, send: send};
  document.addEventListener('click', function (ev) {
    const el = ev.target && ev.target.closest
      ? ev.target.closest('button, a, [data-mydive-event], input[type=button], input[type=submit]')
      : null;
    if (!el) return;
    const id = el.id || el.getAttribute('data-mydive-id') || el.getAttribute('name')
      || (el.textContent || '').trim().slice(0, 80);
    const value = el.hasAttribute('data-value')
      ? el.getAttribute('data-value')
      : (el.value !== undefined && el.tagName !== 'BUTTON' ? el.value : (el.textContent || '').trim());
    send('click', {
      id: id,
      value: value,
      tag: el.tagName.toLowerCase(),
      text: (el.textContent || '').trim().slice(0, 200),
      href: el.getAttribute('href') || '',
      client_x: Math.round(ev.clientX || 0),
      client_y: Math.round(ev.clientY || 0)
    });
  });
  document.addEventListener('change', function (ev) {
    const el = ev.target;
    if (!el || !el.tagName) return;
    if (['INPUT', 'SELECT', 'TEXTAREA'].indexOf(el.tagName) < 0) return;
    const type = (el.type === 'checkbox' || el.type === 'radio') ? 'toggle' : 'change';
    send(type, {
      id: el.id || el.name || '',
      name: el.name || '',
      value: (el.type === 'checkbox' || el.type === 'radio') ? !!el.checked : el.value,
      tag: el.tagName.toLowerCase()
    });
  });
  document.addEventListener('submit', function (ev) {
    const form = ev.target;
    if (!form || form.tagName !== 'FORM') return;
    ev.preventDefault();
    const fd = {};
    try { new FormData(form).forEach(function (v, k) { fd[k] = v; }); } catch (e) {}
    send('submit', {id: form.id || form.name || '', value: fd, tag: 'form'});
  });
})();
</script>
"""


def inject_page_script(html_text: str, page_id: str) -> str:
    """Inject the event-reporting JS shim before </body> (or append it)."""
    shim = _JS_SHIM.replace("__PAGE_ID__", json.dumps(page_id))
    source = str(html_text or "")
    match = re.search(r"</body\s*>", source, re.IGNORECASE)
    if match:
        return source[: match.start()] + shim + source[match.start() :]
    return source + shim


def _now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


class WebUIServer:
    """Threaded localhost HTTP server serving LLM-created pages and click/input events."""

    def __init__(self, root: str | Path, port: int = DEFAULT_WEBUI_PORT, host: str = "127.0.0.1"):
        self.root = Path(root).expanduser()
        self.data_dir = self.root / ".mydive" / "webui"
        self.pages_dir = self.data_dir / "pages"
        self.meta_path = self.data_dir / "pages.json"
        self.host = host
        self.requested_port = int(port or 0)
        self.port = 0
        self._lock = threading.RLock()
        self._events: list[dict[str, Any]] = []
        self._events_cond = threading.Condition(self._lock)
        self._pages: dict[str, dict[str, Any]] = {}
        self._httpd: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._load_pages()

    # --- storage -------------------------------------------------------
    def _load_pages(self) -> None:
        if not self.meta_path.is_file():
            return
        try:
            data = json.loads(self.meta_path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            return
        pages = data.get("pages", {}) if isinstance(data, dict) else {}
        if not isinstance(pages, dict):
            return
        for pid, entry in pages.items():
            if not isinstance(entry, dict) or not self._page_path(str(pid)).is_file():
                continue
            self._pages[str(pid)] = {
                "id": str(pid),
                "title": str(entry.get("title") or pid),
                "created_at": str(entry.get("created_at") or _now_iso()),
                "updated_at": str(entry.get("updated_at") or _now_iso()),
            }

    def _save_pages(self) -> None:
        with self._lock:
            payload = {
                "version": 1,
                "saved_at": _now_iso(),
                "pages": {pid: dict(info) for pid, info in self._pages.items()},
            }
        try:
            self.meta_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.meta_path.with_name(self.meta_path.name + ".tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(self.meta_path)
        except Exception:  # noqa: BLE001
            pass

    def _page_path(self, page_id: str) -> Path:
        return self.pages_dir / f"{page_id}.html"

    def _normalize_page_id(self, value: Any) -> str:
        text = str(value or "").strip()
        if not text:
            raise ValueError("page id must not be empty")
        if not _PAGE_ID_RE.match(text):
            raise ValueError("page id must contain only letters, digits, '_' and '-' (max 64 chars)")
        return text

    def _next_page_id(self) -> str:
        index = 1
        with self._lock:
            while f"page-{index}" in self._pages:
                index += 1
        return f"page-{index}"

    def _page_info(self, page_id: str) -> dict[str, Any]:
        with self._lock:
            info = self._pages.get(page_id)
            if info is None:
                raise ValueError(f"web page '{page_id}' not found")
            entry = dict(info)
        entry["url"] = self.url_for(page_id)
        entry["path"] = str(self._page_path(page_id))
        return entry

    # --- pages API -----------------------------------------------------
    def save_page(
        self,
        *,
        html: str | None = None,
        title: str = "",
        page_id: str | None = None,
        require_new: bool = False,
    ) -> dict[str, Any]:
        with self._lock:
            if page_id is not None and str(page_id).strip():
                pid = self._normalize_page_id(page_id)
            else:
                if require_new:
                    pid = self._next_page_id()
                else:
                    pid = self._next_page_id()
            exists = pid in self._pages
            if require_new and exists:
                raise ValueError(f"web page '{pid}' already exists")
            if html is None:
                if not exists:
                    raise ValueError("html is required for a new page")
                html_text = self._page_path(pid).read_text(encoding="utf-8")
            else:
                html_text = str(html)
            self.pages_dir.mkdir(parents=True, exist_ok=True)
            self._page_path(pid).write_text(html_text, encoding="utf-8")
            now = _now_iso()
            created = self._pages.get(pid, {}).get("created_at", now)
            display_title = " ".join(str(title or "").split()).strip() or self._pages.get(pid, {}).get("title") or pid
            self._pages[pid] = {
                "id": pid,
                "title": display_title,
                "created_at": created,
                "updated_at": now,
            }
        self._save_pages()
        return self._page_info(pid)

    def update_page(self, page_id: str, *, html: str | None = None, title: str | None = None) -> dict[str, Any]:
        pid = self._normalize_page_id(page_id)
        with self._lock:
            if pid not in self._pages:
                raise ValueError(f"web page '{pid}' not found")
        if html is None and title is None:
            raise ValueError("update requires html and/or title")
        return self.save_page(html=html, title=title or "", page_id=pid)

    def delete_page(self, page_id: str) -> dict[str, Any]:
        pid = self._normalize_page_id(page_id)
        with self._lock:
            if pid not in self._pages:
                raise ValueError(f"web page '{pid}' not found")
            self._pages.pop(pid, None)
        try:
            path = self._page_path(pid)
            if path.is_file():
                path.unlink()
        except Exception:  # noqa: BLE001
            pass
        self._save_pages()
        return {"deleted": pid}

    def list_pages(self) -> list[dict[str, Any]]:
        with self._lock:
            ids = sorted(self._pages)
        return [self._page_info(pid) for pid in ids]

    def get_page(self, page_id: str) -> dict[str, Any]:
        pid = self._normalize_page_id(page_id)
        info = self._page_info(pid)
        path = self._page_path(pid)
        try:
            info["html"] = path.read_text(encoding="utf-8") if path.is_file() else ""
        except Exception:  # noqa: BLE001
            info["html"] = ""
        return info

    def render_page_html(self, page_id: str) -> str | None:
        pid = self._normalize_page_id(page_id)
        with self._lock:
            if pid not in self._pages:
                return None
        path = self._page_path(pid)
        if not path.is_file():
            return None
        try:
            html_text = path.read_text(encoding="utf-8")
        except Exception:  # noqa: BLE001
            return None
        return inject_page_script(html_text, pid)

    # --- events API ----------------------------------------------------
    def add_event(self, page_id: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        pid = self._normalize_page_id(page_id)
        event: dict[str, Any] = {
            "page_id": pid,
            "type": str((payload or {}).get("type") or "event"),
            "id": str((payload or {}).get("id") or ""),
            "value": (payload or {}).get("value"),
            "timestamp": _now_iso(),
        }
        for key, value in (payload or {}).items():
            if key not in event:
                event[key] = value
        with self._events_cond:
            self._events.append(event)
            if len(self._events) > 2000:
                self._events = self._events[-2000:]
            self._events_cond.notify_all()
        return event

    def drain_events(self, page_id: str | None = None, limit: int | None = None) -> list[dict[str, Any]]:
        wanted = str(page_id or "").strip() or None
        with self._lock:
            if wanted:
                selected = [e for e in self._events if e.get("page_id") == wanted]
                self._events = [e for e in self._events if e.get("page_id") != wanted]
            else:
                selected = list(self._events)
                self._events = []
            if limit is not None and int(limit) > 0:
                # Keep extra events for later calls instead of dropping them.
                cut = int(limit)
                if len(selected) > cut:
                    leftover = selected[cut:]
                    self._events = leftover + self._events
                    selected = selected[:cut]
        return selected

    def wait_events(
        self,
        page_id: str | None = None,
        timeout_s: float = 30.0,
        *,
        limit: int | None = None,
    ) -> list[dict[str, Any]]:
        wanted = str(page_id or "").strip() or None
        deadline = time.monotonic() + max(0.0, min(300.0, float(timeout_s or 0.0)))
        with self._events_cond:
            while True:
                matching = [
                    e for e in self._events if wanted is None or e.get("page_id") == wanted
                ]
                if matching:
                    break
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return []
                self._events_cond.wait(timeout=min(remaining, 0.5))
        return self.drain_events(wanted, limit=limit)

    def pending_event_count(self) -> int:
        with self._lock:
            return len(self._events)

    # --- HTTP server lifecycle ----------------------------------------
    def start(self) -> "WebUIServer":
        if self._httpd is not None:
            return self
        webui = self

        class Handler(BaseHTTPRequestHandler):
            server_version = "MyDiveWebUI/1.0"

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                pass

            def _send(self, status: int, body: bytes, content_type: str) -> None:
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Access-Control-Allow-Headers", "Content-Type")
                self.send_header("Access-Control-Allow-Methods", "GET, POST, PUT, DELETE, OPTIONS")
                self.end_headers()
                if self.command != "HEAD":
                    try:
                        self.wfile.write(body)
                    except Exception:  # noqa: BLE001
                        pass

            def _json(self, status: int, payload: Any) -> None:
                self._send(
                    status,
                    json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                    "application/json; charset=utf-8",
                )

            def _read_json(self) -> dict[str, Any]:
                try:
                    length = int(self.headers.get("Content-Length", "0") or 0)
                except ValueError:
                    length = 0
                raw = self.rfile.read(length) if length > 0 else b""
                if not raw:
                    return {}
                try:
                    data = json.loads(raw.decode("utf-8"))
                except Exception as exc:  # noqa: BLE001
                    raise ValueError(f"invalid JSON body: {exc}") from exc
                if not isinstance(data, dict):
                    raise ValueError("JSON body must be an object")
                return data

            def do_OPTIONS(self) -> None:  # noqa: N802
                self._send(204, b"", "text/plain")

            def do_HEAD(self) -> None:  # noqa: N802
                self.do_GET()

            def do_GET(self) -> None:  # noqa: N802
                parsed = urlsplit(self.path)
                path = parsed.path
                query = parse_qs(parsed.query)
                try:
                    if path == "/health":
                        self._json(200, webui.status())
                        return
                    if path == "/":
                        pages = webui.list_pages()
                        links = "".join(
                            f'<li><a href="/p/{p["id"]}">{p["title"]}</a> — <code>{p["url"]}</code></li>'
                            for p in pages
                        ) or "<li>Страниц пока нет.</li>"
                        body = (
                            "<!doctype html><html lang='ru'><head><meta charset='utf-8'>"
                            "<title>MyDive Web UI</title>"
                            "<style>body{font-family:Segoe UI,Arial,sans-serif;max-width:860px;margin:40px auto;padding:0 20px;line-height:1.6}"
                            "h1{color:#1f4e79}code{background:#eef2f7;padding:2px 5px;border-radius:4px}</style>"
                            f"</head><body><h1>MyDive — локальные веб-страницы</h1><ul>{links}</ul>"
                            "<p>API: <code>GET /api/pages</code>, <code>POST /api/pages</code>, "
                            "<code>GET /api/events</code>, <code>POST /api/pages/&lt;id&gt;/event</code>.</p>"
                            "</body></html>"
                        )
                        self._send(200, body.encode("utf-8"), "text/html; charset=utf-8")
                        return
                    if path.startswith("/p/"):
                        pid = unquote(path[3:].strip("/"))
                        html_text = webui.render_page_html(pid)
                        if html_text is None:
                            self._send(404, b"<h1>404 - page not found</h1>", "text/html; charset=utf-8")
                            return
                        self._send(200, html_text.encode("utf-8"), "text/html; charset=utf-8")
                        return
                    if path == "/api/pages":
                        self._json(200, {"pages": webui.list_pages()})
                        return
                    if path.startswith("/api/pages/"):
                        pid = unquote(path[len("/api/pages/") :].strip("/"))
                        self._json(200, webui.get_page(pid))
                        return
                    if path == "/api/events":
                        page_id = (query.get("page_id") or [""])[0]
                        clear = (query.get("clear") or ["1"])[0].lower() not in {"0", "false", "no"}
                        limit_raw = (query.get("limit") or [""])[0]
                        limit = int(limit_raw) if limit_raw.isdigit() else None
                        events = webui.drain_events(page_id or None, limit=limit) if clear else [
                            e for e in webui._events if not page_id or e.get("page_id") == page_id
                        ]
                        self._json(200, {"events": events, "count": len(events)})
                        return
                    if path == "/api/events/wait":
                        page_id = (query.get("page_id") or [""])[0]
                        try:
                            timeout = float((query.get("timeout") or ["30"])[0])
                        except ValueError:
                            timeout = 30.0
                        events = webui.wait_events(page_id or None, timeout_s=timeout)
                        self._json(200, {"events": events, "count": len(events)})
                        return
                    self._json(404, {"error": "not found"})
                except ValueError as exc:
                    self._json(400, {"error": str(exc)})
                except Exception as exc:  # noqa: BLE001
                    self._json(500, {"error": f"{type(exc).__name__}: {exc}"})

            def do_POST(self) -> None:  # noqa: N802
                parsed = urlsplit(self.path)
                path = parsed.path
                try:
                    if path == "/api/pages":
                        body = self._read_json()
                        page = webui.save_page(
                            html=str(body.get("html") or ""),
                            title=str(body.get("title") or ""),
                            page_id=body.get("id"),
                        )
                        self._json(201, page)
                        return
                    if path.startswith("/api/pages/") and path.endswith("/event"):
                        middle = path[len("/api/pages/") : -len("/event")].strip("/")
                        pid = unquote(middle)
                        body = self._read_json()
                        event = webui.add_event(pid, body)
                        self._json(200, {"ok": True, "event": event})
                        return
                    self._json(404, {"error": "not found"})
                except ValueError as exc:
                    self._json(400, {"error": str(exc)})
                except Exception as exc:  # noqa: BLE001
                    self._json(500, {"error": f"{type(exc).__name__}: {exc}"})

            def do_PUT(self) -> None:  # noqa: N802
                parsed = urlsplit(self.path)
                path = parsed.path
                try:
                    if path.startswith("/api/pages/"):
                        pid = unquote(path[len("/api/pages/") :].strip("/"))
                        body = self._read_json()
                        page = webui.update_page(
                            pid,
                            html=body.get("html") if "html" in body else None,
                            title=body.get("title") if "title" in body else None,
                        )
                        self._json(200, page)
                        return
                    self._json(404, {"error": "not found"})
                except ValueError as exc:
                    self._json(400, {"error": str(exc)})

            def do_DELETE(self) -> None:  # noqa: N802
                parsed = urlsplit(self.path)
                path = parsed.path
                try:
                    if path.startswith("/api/pages/"):
                        pid = unquote(path[len("/api/pages/") :].strip("/"))
                        self._json(200, webui.delete_page(pid))
                        return
                    self._json(404, {"error": "not found"})
                except ValueError as exc:
                    self._json(400, {"error": str(exc)})

        port = self.requested_port
        httpd: ThreadingHTTPServer | None = None
        try:
            httpd = ThreadingHTTPServer((self.host, port), Handler)
        except OSError:
            if port == 0:
                raise
            # Port is busy: fall back to an ephemeral port.
            httpd = ThreadingHTTPServer((self.host, 0), Handler)
        httpd.daemon_threads = True
        self._httpd = httpd
        self.port = int(httpd.server_address[1])
        self._thread = threading.Thread(
            target=httpd.serve_forever,
            kwargs={"poll_interval": 0.2},
            daemon=True,
            name="mydive-webui-server",
        )
        self._thread.start()
        return self

    def stop(self) -> None:
        httpd = self._httpd
        self._httpd = None
        thread = self._thread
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
        if thread is not None and thread.is_alive():
            thread.join(timeout=1.5)

    @property
    def base_url(self) -> str:
        return f"http://{self.host}:{self.port}"

    def url_for(self, page_id: str) -> str:
        return f"{self.base_url}/p/{page_id}"

    def status(self) -> dict[str, Any]:
        pages = self.list_pages()
        return {
            "running": bool(self._httpd is not None),
            "host": self.host,
            "port": self.port,
            "url": self.base_url if self._httpd is not None else "",
            "pages": len(pages),
            "pending_events": self.pending_event_count(),
        }


_SERVERS_LOCK = threading.Lock()
_SERVERS: dict[str, WebUIServer] = {}


def get_webui_server(root: str | Path, port: int = DEFAULT_WEBUI_PORT) -> WebUIServer:
    """Return a started shared WebUIServer for the given data root."""
    resolved = str(Path(root).expanduser().resolve())
    with _SERVERS_LOCK:
        server = _SERVERS.get(resolved)
        if server is not None and server._httpd is not None:
            return server
        if server is None:
            server = WebUIServer(resolved, port=port)
        else:
            server.requested_port = int(port or 0)
        server.start()
        _SERVERS[resolved] = server
        return server


def stop_webui_server(root: str | Path) -> None:
    resolved = str(Path(root).expanduser().resolve())
    with _SERVERS_LOCK:
        server = _SERVERS.pop(resolved, None)
    if server is not None:
        server.stop()


def stop_all_webui_servers() -> None:
    with _SERVERS_LOCK:
        servers = list(_SERVERS.values())
        _SERVERS.clear()
    for server in servers:
        server.stop()
