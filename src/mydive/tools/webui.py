"""Agent tool for local interactive web pages (WebUIServer) with event feedback."""

from __future__ import annotations

import json
import webbrowser
from pathlib import Path
from typing import Any

from ..webui import DEFAULT_WEBUI_PORT, get_webui_server
from .base import Tool, ToolResult


class WebUITool(Tool):
    name = "webui"
    description = (
        "Create and serve local interactive web pages with MyDive's built-in local web server, show them "
        "to the user in a website overlay block (kind='web') or their normal browser, and receive "
        "feedback from clicks/forms/inputs. Use this when you want buttons, choices, forms, counters, "
        "simple calculators/dashboards or an interactive page for the user. Pages are plain HTML/CSS/JS; "
        "a small script is injected automatically: clicks on buttons/links/[data-mydive-event], input "
        "changes and form submits are POSTed as events to the server. In page JavaScript you can also call "
        "window.mydive.send(type, payload) for custom events. Workflow: action='show' with html (creates "
        "a page and opens it by default in the website overlay; target='browser' opens the system browser) "
        "or action='create' then action='show' id=...; then call action='wait_events' (page_id, timeout_s) "
        "to wait for the user to press a button, or action='events' to read queued events. Each event "
        "includes page_id, type ('click'/'change'/'toggle'/'submit'/'custom'), id, value, text, "
        "client_x/client_y, timestamp. Buttons can set id=\"...\" and data-value=\"...\" for clear values. "
        "Use action='update' to change a page live, 'delete' to remove it, 'list'/'get' to inspect pages, "
        "and 'status' for the server URL. The server listens only on 127.0.0.1; APIs are also available "
        "over HTTP: GET /health, GET /api/pages, POST /api/pages, PUT /api/pages/<id>, DELETE "
        "/api/pages/<id>, GET /api/events?page_id=..., GET /api/events/wait?page_id=...&timeout=..., "
        "POST /api/pages/<id>/event."
    )
    parameters = {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": [
                    "create",
                    "update",
                    "delete",
                    "list",
                    "get",
                    "show",
                    "events",
                    "wait_events",
                    "clear_events",
                    "status",
                ],
                "description": "Operation.",
            },
            "id": {
                "type": "string",
                "description": "Page id (letters/digits/_/-) for update/get/show/delete or optional custom id on create.",
            },
            "page_id": {
                "type": "string",
                "description": "Alias for id, or filter for events/wait_events.",
            },
            "title": {
                "type": "string",
                "description": "Human-friendly page title.",
            },
            "html": {
                "type": "string",
                "description": "Page HTML. Buttons/inputs are auto-wired to send events; use id/data-value attributes or window.mydive.send(type, payload).",
            },
            "target": {
                "type": "string",
                "enum": ["overlay", "browser"],
                "description": "Where action='show' displays the page: website overlay block (default) or the system browser.",
            },
            "block_id": {
                "type": "string",
                "description": "Optional overlay block id for action='show' target='overlay'.",
            },
            "group": {
                "type": "string",
                "description": "Optional overlay group for the website block.",
            },
            "x": {"type": "integer", "description": "Overlay block x in screen pixels."},
            "y": {"type": "integer", "description": "Overlay block y in screen pixels."},
            "width": {"type": "integer", "description": "Overlay block width in screen pixels."},
            "height": {"type": "integer", "description": "Overlay block height in screen pixels."},
            "header": {"type": "boolean", "description": "Show overlay block title strip (default true)."},
            "zoom": {"type": "number", "description": "Overlay website zoom factor 0.25-3.0."},
            "timeout_s": {
                "type": "number",
                "description": "Wait timeout in seconds for action='wait_events' (default 30, max 300).",
            },
            "limit": {
                "type": "integer",
                "description": "Maximum number of events to return.",
            },
            "clear": {
                "type": "boolean",
                "description": "Whether to remove returned events from the queue (default true).",
            },
        },
        "required": ["action"],
    }

    def __init__(self, options: dict[str, Any] | None = None):
        super().__init__(options)
        self._server = self.options.get("_webui_server")
        self._overlay = self.options.get("_overlay")
        self._root = Path(str(self.options.get("_root", "."))).expanduser()
        self._cfg = self.options.get("_cfg")

    def _get_server(self):
        if self._server is not None:
            return self._server
        port = DEFAULT_WEBUI_PORT
        if self._cfg is not None:
            try:
                port = int(self._cfg.get("tools.webui.port", DEFAULT_WEBUI_PORT) or DEFAULT_WEBUI_PORT)
            except (TypeError, ValueError):
                port = DEFAULT_WEBUI_PORT
        self._server = get_webui_server(self._root, port=port)
        return self._server

    def _page_ref(self, kwargs: dict[str, Any]) -> str:
        return str(kwargs.get("id") or kwargs.get("page_id") or "").strip()

    def run(self, action: str = "status", **kwargs: Any) -> ToolResult:
        op = str(action or "status").strip().lower()
        server = self._get_server()
        if op == "create":
            html = kwargs.get("html")
            if html is None:
                raise ValueError("html is required for action='create'")
            page = server.save_page(
                html=str(html),
                title=str(kwargs.get("title") or ""),
                page_id=kwargs.get("id") or kwargs.get("page_id"),
            )
            return ToolResult(text=json.dumps(page, ensure_ascii=False))
        if op == "update":
            pid = self._page_ref(kwargs)
            if not pid:
                raise ValueError("id is required for action='update'")
            page = server.update_page(
                pid,
                html=str(kwargs["html"]) if kwargs.get("html") is not None else None,
                title=str(kwargs["title"]) if kwargs.get("title") is not None else None,
            )
            return ToolResult(text=json.dumps(page, ensure_ascii=False))
        if op == "delete":
            pid = self._page_ref(kwargs)
            if not pid:
                raise ValueError("id is required for action='delete'")
            return ToolResult(text=json.dumps(server.delete_page(pid), ensure_ascii=False))
        if op == "list":
            pages = server.list_pages()
            return ToolResult(text=json.dumps({"pages": pages}, ensure_ascii=False, indent=2))
        if op == "get":
            pid = self._page_ref(kwargs)
            if not pid:
                raise ValueError("id is required for action='get'")
            return ToolResult(text=json.dumps(server.get_page(pid), ensure_ascii=False, indent=2))
        if op == "status":
            return ToolResult(text=json.dumps(server.status(), ensure_ascii=False))
        if op in {"events", "wait_events"}:
            pid = self._page_ref(kwargs) or None
            limit = kwargs.get("limit")
            limit_int = int(limit) if limit is not None and str(limit).strip() else None
            clear = bool(kwargs.get("clear", True))
            if op == "wait_events":
                timeout = float(kwargs.get("timeout_s", 30) or 30)
                events = server.wait_events(pid, timeout_s=timeout, limit=limit_int)
                if not clear and events:
                    # Wait drained them; re-add for non-destructive read.
                    for event in reversed(events):
                        server.add_event(str(event.get("page_id") or pid or ""), event)
            else:
                if clear:
                    events = server.drain_events(pid, limit=limit_int)
                else:
                    with server._lock:
                        events = [
                            dict(e)
                            for e in server._events
                            if not pid or e.get("page_id") == pid
                        ]
                    if limit_int is not None and limit_int > 0:
                        events = events[:limit_int]
            return ToolResult(
                text=json.dumps({"events": events, "count": len(events), "timed_out": len(events) == 0}, ensure_ascii=False, indent=2)
            )
        if op == "clear_events":
            pid = self._page_ref(kwargs) or None
            cleared = server.drain_events(pid)
            return ToolResult(text=json.dumps({"cleared": len(cleared), "events": cleared}, ensure_ascii=False))
        if op == "show":
            html = kwargs.get("html")
            pid = self._page_ref(kwargs)
            if html is not None:
                page = server.save_page(
                    html=str(html),
                    title=str(kwargs.get("title") or ""),
                    page_id=pid or None,
                )
            else:
                if not pid:
                    raise ValueError("id is required for action='show' unless html is provided")
                try:
                    page = server.get_page(pid)
                except ValueError:
                    if kwargs.get("title") is None:
                        raise
                    page = server.save_page(html="<!doctype html><html><body></body></html>", title=str(kwargs.get("title") or ""), page_id=pid)
            target = str(kwargs.get("target") or "overlay").strip().lower()
            result: dict[str, Any] = {"page": {k: v for k, v in page.items() if k != "html"}}
            if target == "browser":
                opened = False
                try:
                    opened = bool(webbrowser.open(page["url"]))
                except Exception:  # noqa: BLE001
                    opened = False
                result["shown_in"] = "browser"
                result["opened"] = opened
                return ToolResult(text=json.dumps(result, ensure_ascii=False))
            overlay = self._overlay
            if overlay is None:
                try:
                    opened = bool(webbrowser.open(page["url"]))
                except Exception:  # noqa: BLE001
                    opened = False
                result["shown_in"] = "browser"
                result["opened"] = opened
                result["note"] = "overlay is not available in this runtime; opened in the default browser"
                return ToolResult(text=json.dumps(result, ensure_ascii=False))
            args: dict[str, Any] = {
                "kind": "web",
                "block_id": kwargs.get("block_id") or kwargs.get("block") or ("webui-" + page["id"])[:64],
                "url": page["url"],
                "title": kwargs.get("title") or page.get("title") or page["id"],
            }
            for key in ("x", "y", "width", "height", "group", "header", "zoom"):
                if key in kwargs and kwargs[key] is not None:
                    args[key] = kwargs[key]
            info = overlay.show(**args)
            result["shown_in"] = "overlay"
            result["block"] = {k: v for k, v in info.items() if k != "html"}
            return ToolResult(text=json.dumps(result, ensure_ascii=False))
        raise ValueError(f"Unsupported webui action: {action}")
