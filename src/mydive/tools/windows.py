"""Window management and application/URL opening tool."""

from __future__ import annotations

import os
import re
import webbrowser
from typing import Any
from urllib.parse import urlparse

from .base import Tool, ToolResult


class WindowsTool(Tool):
    name = "windows"
    description = (
        "List, focus, minimize, maximize, restore or close top-level windows, and open "
        "a URL in the default browser or an application/path. Prefer opening URLs directly "
        "instead of clicking through the UI."
    )
    parameters = {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": ["list", "focus", "minimize", "maximize", "restore", "close", "open"],
                "description": "Window action to perform.",
            },
            "title": {
                "type": "string",
                "description": "Case-insensitive window title substring (for window actions).",
            },
            "target": {
                "type": "string",
                "description": "URL, application name or filesystem path for action='open'.",
            },
        },
        "required": ["action"],
    }

    @staticmethod
    def _gw():
        import pygetwindow as gw

        return gw

    @staticmethod
    def _find(title: str | None):
        gw = WindowsTool._gw()
        if not title:
            active = gw.getActiveWindow()
            if active is None:
                raise RuntimeError("No active window found")
            return active
        needle = title.lower()
        windows = [
            w
            for w in gw.getAllWindows()
            if (w.title or "").strip() and needle in w.title.lower()
        ]
        if not windows:
            raise RuntimeError(f"No window title contains '{title}'")
        # Prefer visible windows, otherwise the first match.
        visible = [w for w in windows if getattr(w, "visible", True)]
        return (visible or windows)[0]

    def run(self, action: str, **kwargs: Any) -> ToolResult:
        action = str(action).lower()
        title = kwargs.get("title")

        if action == "list":
            gw = self._gw()
            try:
                active_title = gw.getActiveWindowTitle() or ""
            except Exception:  # noqa: BLE001
                active_title = ""
            titles = [t.strip() for t in gw.getAllTitles() if t and t.strip()]
            lines = [f"Active window: {active_title or '(unknown)'}", "Windows:"]
            lines.extend(f"- {t}" for t in titles)
            return ToolResult(text="\n".join(lines))

        if action == "open":
            target = kwargs.get("target")
            if not target:
                raise ValueError("'target' is required for action='open'")
            target = str(target).strip()
            looks_like_url = bool(re.match(r"^(https?://|www\.)", target, re.IGNORECASE))
            if not looks_like_url and " " not in target and "." in target and not os.path.exists(target):
                if target.startswith(("localhost", "127.0.0.1")):
                    looks_like_url = False
                else:
                    # e.g. "youtube.com" -> treat as URL; "file.txt" without URL scheme
                    # is left to the OS if it exists. Domain-like targets open a browser.
                    if re.fullmatch(r"[A-Za-z0-9.-]+\.[A-Za-z]{2,}(/.*)?", target):
                        looks_like_url = True
            if looks_like_url:
                url = target if "://" in target else "https://" + target
                webbrowser.open(url)
                return ToolResult(text=f"Opened URL in the default browser: {url}")
            path = os.path.expandvars(os.path.expanduser(target))
            os.startfile(path)  # type: ignore[attr-defined]  # Windows only
            return ToolResult(text=f"Opened application/path: {path}")

        window = self._find(str(title) if title else None)
        label = (window.title or "").strip() or "(untitled)"
        if action == "focus":
            if getattr(window, "isMinimized", False):
                window.restore()
            window.activate()
            return ToolResult(text=f"Focused window: {label}")
        if action == "minimize":
            window.minimize()
            return ToolResult(text=f"Minimized window: {label}")
        if action == "maximize":
            window.maximize()
            return ToolResult(text=f"Maximized window: {label}")
        if action == "restore":
            window.restore()
            return ToolResult(text=f"Restored window: {label}")
        if action == "close":
            window.close()
            return ToolResult(text=f"Closed window: {label}")
        raise ValueError(f"Unsupported windows action: {action}")
