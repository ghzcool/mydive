"""Window management and application/URL opening tool."""

from __future__ import annotations

import json
import os
import re
import webbrowser
from typing import Any
from urllib.parse import urlparse

from .base import Tool, ToolResult


class WindowsTool(Tool):
    name = "windows"
    description = (
        "List, focus, minimize, maximize, restore, close, inspect geometry or move/resize top-level windows, "
        "and open a URL in the default browser or an application/path. Actions 'geometry' (get x/y/width/height), "
        "'move' (x,y), 'resize' (width,height) and 'set_geometry'/'move_resize' (any of x,y,width,height) use "
        "physical screen pixels and a case-insensitive window title substring. Batch action 'batch'/'batch_set_geometry' "
        "takes items=[{title,x?,y?,width?,height?}, ...] to move/resize several windows in one call and returns all "
        "resulting geometries. Prefer opening URLs directly instead of clicking through the UI; use screenshot_batch "
        "(targets with window title) to capture several windows/areas by title."
    )
    parameters = {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": [
                    "list",
                    "focus",
                    "minimize",
                    "maximize",
                    "restore",
                    "close",
                    "open",
                    "geometry",
                    "move",
                    "resize",
                    "set_geometry",
                    "move_resize",
                    "batch",
                    "batch_set_geometry",
                ],
                "description": "Window action to perform.",
            },
            "items": {
                "type": "array",
                "description": "For batch/batch_set_geometry: list of {title, x?, y?, width?, height?} objects to move/resize several windows in one call.",
                "items": {"type": "object"},
            },
            "stop_on_error": {
                "type": "boolean",
                "description": "For batch window operations: stop on the first failed item (default false).",
            },
            "title": {
                "type": "string",
                "description": "Case-insensitive window title substring (for window actions).",
            },
            "filter": {
                "type": "string",
                "description": "Optional case-insensitive title filter for action='list'.",
            },
            "target": {
                "type": "string",
                "description": "URL, application name or filesystem path for action='open'.",
            },
            "x": {"type": "integer", "description": "Target window left X in screen pixels (move/set_geometry)."},
            "y": {"type": "integer", "description": "Target window top Y in screen pixels (move/set_geometry)."},
            "width": {"type": "integer", "description": "Target window width in pixels (resize/set_geometry)."},
            "height": {"type": "integer", "description": "Target window height in pixels (resize/set_geometry)."},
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
            filter_text = str(kwargs.get("filter") or kwargs.get("query") or "").strip()
            if filter_text:
                needle = filter_text.lower()
                titles = [t for t in titles if needle in t.lower()]
            lines = [f"Active window: {active_title or '(unknown)'}", "Windows:"]
            lines.extend(f"- {t}" for t in titles)
            if filter_text:
                lines.append(f"(filtered by: {filter_text}; showing {len(titles)} window(s))")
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

        if action in {"batch", "batch_set_geometry"}:
            raw_items = kwargs.get("items")
            if raw_items is None:
                raw_items = kwargs.get("windows", kwargs.get("titles"))
            if not isinstance(raw_items, list) or not raw_items:
                raise ValueError("items (non-empty list) is required for batch window geometry action")
            if len(raw_items) > 50:
                raise ValueError("too many windows in batch (max 50)")
            stop_on_error = bool(kwargs.get("stop_on_error", False))
            results: list[dict[str, Any]] = []
            errors = 0
            for index, item in enumerate(raw_items, start=1):
                if not isinstance(item, dict):
                    errors += 1
                    results.append({"index": index, "error": "item must be an object"})
                    if stop_on_error:
                        break
                    continue
                item_title = str(item.get("title") or item.get("window") or "").strip()
                try:
                    if not item_title:
                        raise ValueError("title is required")
                    target_window = self._find(item_title)
                    values = {
                        key: _int_value(item.get(key), key)
                        for key in ("x", "y", "width", "height")
                        if item.get(key) is not None
                    }
                    if not values:
                        raise ValueError("provide at least one of x, y, width, height")
                    info = _set_window_geometry_for(target_window, **values)
                    info["index"] = index
                    results.append(info)
                except Exception as exc:  # noqa: BLE001
                    errors += 1
                    results.append({"index": index, "title": item_title, "error": f"{type(exc).__name__}: {exc}"})
                    if stop_on_error:
                        break
            return ToolResult(
                text=json.dumps({"count": len(results), "errors": errors, "results": results}, ensure_ascii=False),
                is_error=bool(errors and not any("error" not in r for r in results)),
            )
        window = self._find(str(title) if title else None)
        label = (window.title or "").strip() or "(untitled)"
        if action == "geometry":
            x, y, width, height = _window_rect(window)
            return ToolResult(
                text=json.dumps(
                    {"window": label, "x": x, "y": y, "width": width, "height": height},
                    ensure_ascii=False,
                )
            )
        if action == "move":
            if kwargs.get("x") is None or kwargs.get("y") is None:
                raise ValueError("x and y are required for action='move'")
            info = _set_window_geometry_for(
                window,
                x=_int_value(kwargs.get("x"), "x"),
                y=_int_value(kwargs.get("y"), "y"),
            )
            return ToolResult(text=json.dumps(info, ensure_ascii=False))
        if action == "resize":
            if kwargs.get("width") is None or kwargs.get("height") is None:
                raise ValueError("width and height are required for action='resize'")
            info = _set_window_geometry_for(
                window,
                width=_int_value(kwargs.get("width"), "width"),
                height=_int_value(kwargs.get("height"), "height"),
            )
            return ToolResult(text=json.dumps(info, ensure_ascii=False))
        if action in {"set_geometry", "move_resize", "bounds"}:
            values = {
                key: _int_value(kwargs.get(key), key)
                for key in ("x", "y", "width", "height")
                if kwargs.get(key) is not None
            }
            if not values:
                raise ValueError("provide at least one of x, y, width, height")
            info = _set_window_geometry_for(window, **values)
            return ToolResult(text=json.dumps(info, ensure_ascii=False))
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


def find_window_by_title(title: str):
    """Find a visible top-level window whose title contains the given substring."""
    import pygetwindow as gw

    needle = str(title or "").strip().lower()
    if not needle:
        raise ValueError("window title must not be empty")
    windows = [
        w for w in gw.getAllWindows() if (getattr(w, "title", "") or "").strip() and needle in str(w.title).lower()
    ]
    if not windows:
        raise RuntimeError(f"No window title contains '{title}'")
    visible = [w for w in windows if getattr(w, "visible", True)]
    return (visible or windows)[0]


def _int_value(value: Any, name: str) -> int:
    try:
        return int(round(float(value)))
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be an integer") from exc


def _window_rect(window: Any) -> tuple[int, int, int, int]:
    hwnd = getattr(window, "_hWnd", None)
    if hwnd and os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes

            rect = wintypes.RECT()
            if ctypes.windll.user32.GetWindowRect(int(hwnd), ctypes.byref(rect)):
                width = int(rect.right - rect.left)
                height = int(rect.bottom - rect.top)
                if width > 0 and height > 0:
                    return int(rect.left), int(rect.top), width, height
        except Exception:  # noqa: BLE001
            pass
    left = int(getattr(window, "left", 0))
    top = int(getattr(window, "top", 0))
    width = int(getattr(window, "width", 0))
    height = int(getattr(window, "height", 0))
    if width <= 0 or height <= 0:
        title = str(getattr(window, "title", "") or "").strip()
        raise RuntimeError(f"window '{title}' has no valid rectangle")
    return left, top, width, height


def get_window_rect(title: str) -> tuple[int, int, int, int]:
    """Return physical screen rectangle (left, top, width, height) for a window title substring."""
    return _window_rect(find_window_by_title(title))


def _set_window_geometry_for(
    window: Any,
    *,
    x: int | None = None,
    y: int | None = None,
    width: int | None = None,
    height: int | None = None,
) -> dict[str, Any]:
    left, top, current_width, current_height = _window_rect(window)
    target_x = left if x is None else int(x)
    target_y = top if y is None else int(y)
    target_w = current_width if width is None else int(width)
    target_h = current_height if height is None else int(height)
    if target_w <= 0 or target_h <= 0:
        raise ValueError("window width and height must be positive")
    label = str(getattr(window, "title", "") or "").strip() or "(untitled)"
    applied = False
    hwnd = getattr(window, "_hWnd", None)
    if hwnd and os.name == "nt":
        try:
            import ctypes

            user32 = ctypes.windll.user32
            handle = int(hwnd)
            # Restore first so maximized/minimized windows can be placed explicitly.
            try:
                if user32.IsIconic(handle) or user32.IsZoomed(handle):
                    user32.ShowWindow(handle, 9)
            except Exception:  # noqa: BLE001
                pass
            swp_nozorder = 0x0004
            swp_noactivate = 0x0010
            if user32.SetWindowPos(
                handle, 0, target_x, target_y, target_w, target_h, swp_nozorder | swp_noactivate
            ):
                applied = True
        except Exception:  # noqa: BLE001
            applied = False
    if not applied:
        move_to = getattr(window, "moveTo", None)
        resize_to = getattr(window, "resizeTo", None)
        try:
            if callable(move_to):
                move_to(target_x, target_y)
            else:
                setattr(window, "left", target_x)
                setattr(window, "top", target_y)
            if callable(resize_to):
                resize_to(target_w, target_h)
            else:
                setattr(window, "width", target_w)
                setattr(window, "height", target_h)
            applied = True
        except Exception:  # noqa: BLE001
            applied = False
    try:
        actual_x, actual_y, actual_w, actual_h = _window_rect(window)
    except Exception:  # noqa: BLE001
        actual_x, actual_y, actual_w, actual_h = target_x, target_y, target_w, target_h
    return {
        "window": label,
        "x": int(actual_x),
        "y": int(actual_y),
        "width": int(actual_w),
        "height": int(actual_h),
    }


def set_window_geometry(
    title: str,
    *,
    x: int | None = None,
    y: int | None = None,
    width: int | None = None,
    height: int | None = None,
) -> dict[str, Any]:
    """Move and/or resize a window found by title substring; returns its resulting geometry."""
    if x is None and y is None and width is None and height is None:
        raise ValueError("provide at least one of x, y, width, height")
    return _set_window_geometry_for(
        find_window_by_title(title),
        x=x,
        y=y,
        width=width,
        height=height,
    )
