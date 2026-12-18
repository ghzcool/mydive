"""Background input emulation into a specific window (without changing foreground focus)."""

from __future__ import annotations

import ctypes
import sys
import time
from ctypes import wintypes
from typing import Any

from .base import Tool, ToolResult
from .windows import find_window_by_title

_VK_CODES = {
    "enter": 0x0D,
    "return": 0x0D,
    "tab": 0x09,
    "esc": 0x1B,
    "escape": 0x1B,
    "space": 0x20,
    "backspace": 0x08,
    "delete": 0x2E,
    "del": 0x2E,
    "up": 0x26,
    "down": 0x28,
    "left": 0x25,
    "right": 0x27,
    "home": 0x24,
    "end": 0x23,
    "pageup": 0x21,
    "pagedown": 0x22,
    "shift": 0x10,
    "ctrl": 0x11,
    "control": 0x11,
    "alt": 0x12,
    "win": 0x5B,
}


def _vk_for_key(key: str) -> int:
    text = str(key or "").strip().lower()
    if not text:
        raise ValueError("key is required")
    if text in _VK_CODES:
        return _VK_CODES[text]
    if len(text) == 1:
        ch = text.upper()
        if ch.isalnum():
            return ord(ch)
        if ch == "\r":
            return 0x0D
    if text.startswith("f") and text[1:].isdigit() and 1 <= int(text[1:]) <= 24:
        return 0x70 + int(text[1:]) - 1
    raise ValueError(f"unsupported key: {key!r}")


def _lparam_point(x: int, y: int) -> int:
    return ((int(y) & 0xFFFF) << 16) | (int(x) & 0xFFFF)


class WindowInputTool(Tool):
    name = "window_input"
    description = (
        "Send keyboard/mouse input directly to a specific window by title substring using Win32 window "
        "messages (WM_CHAR/WM_KEYDOWN/WM_KEYUP/WM_LBUTTONDOWN/WM_LBUTTONUP) without moving foreground focus "
        "or the real cursor. Args: title (or window alias; required), actions list of {action: type|key|hotkey|"
        "click|scroll|wait, text?, key?, keys?, x?, y?, clicks?, delta?, ms?}; x/y for click/scroll are window "
        "client coordinates (or set client_coordinates=false for screen coordinates, converted automatically). "
        "Works best with classic Win32 controls; modern apps may ignore background messages."
    )
    parameters = {
        "type": "object",
        "properties": {
            "title": {"type": "string", "description": "Target window title substring."},
            "window": {"type": "string", "description": "Alias for title."},
            "client_coordinates": {
                "type": "boolean",
                "description": "Interpret x/y as client coordinates of the target window (default true; false = screen pixels).",
            },
            "delay_ms": {"type": "integer", "description": "Delay between actions in ms (default 40)."},
            "actions": {
                "type": "array",
                "description": "Ordered input actions.",
                "items": {
                    "type": "object",
                    "properties": {
                        "action": {"type": "string", "enum": ["type", "key", "hotkey", "click", "scroll", "wait"]},
                        "text": {"type": "string"},
                        "key": {"type": "string"},
                        "keys": {"type": "array", "items": {"type": "string"}},
                        "x": {"type": "integer"},
                        "y": {"type": "integer"},
                        "clicks": {"type": "integer"},
                        "delta": {"type": "integer"},
                        "ms": {"type": "integer"},
                    },
                    "required": ["action"],
                },
            },
        },
        "required": ["actions"],
    }

    def __init__(self, options: dict[str, Any] | None = None):
        super().__init__(options)
        self._delay_ms = int(options.get("delay_ms", 40)) if options else 40

    @staticmethod
    def _target_hwnd(window: Any) -> int:
        hwnd = getattr(window, "_hWnd", None)
        if hwnd:
            return int(hwnd)
        title = str(getattr(window, "title", "") or "")
        if sys.platform == "win32":
            user32 = ctypes.windll.user32
            handle = user32.FindWindowW(None, title)
            if handle:
                return int(handle)
        raise RuntimeError(f"could not resolve window handle for '{title}'")

    @staticmethod
    def _post_message(user32: Any, hwnd: int, msg: int, wparam: int, lparam: int) -> None:
        if not user32.PostMessageW(int(hwnd), int(msg), int(wparam), int(lparam)):
            raise RuntimeError("PostMessageW failed")

    def _send_key(self, user32: Any, hwnd: int, vk: int, *, up: bool = False) -> None:
        scan = int(user32.MapVirtualKeyW(vk, 0) & 0xFF)
        lparam = 1 | (scan << 16)
        if up:
            lparam |= (1 << 30) | (1 << 31)
        else:
            lparam |= (1 << 30) if vk in {0x26, 0x28, 0x25, 0x27, 0x21, 0x22, 0x24, 0x23, 0x2E, 0x08, 0x0D} else 0
        self._post_message(user32, hwnd, 0x0100 if not up else 0x0101, vk, lparam)

    def _send_click(self, user32: Any, hwnd: int, hwnd_child: int, x: int, y: int, *, button: str = "left", clicks: int = 1) -> None:
        target = hwnd_child or hwnd
        lx, ly = x, y
        if hwnd_child:
            try:
                pt = wintypes.POINT(int(x), int(y))
                user32.ClientToScreen(hwnd, ctypes.byref(pt))
                user32.ScreenToClient(hwnd_child, ctypes.byref(pt))
                lx, ly = int(pt.x), int(pt.y)
            except Exception:  # noqa: BLE001
                lx, ly = x, y
        lp = _lparam_point(lx, ly)
        if button == "right":
            down, up, wp = 0x0204, 0x0205, 0x0002
        elif button == "middle":
            down, up, wp = 0x0207, 0x0208, 0x0010
        else:
            down, up, wp = 0x0201, 0x0202, 0x0001
        for _ in range(max(1, int(clicks or 1))):
            self._post_message(user32, target, 0x0200, 0, lp)
            self._post_message(user32, target, down, wp, lp)
            self._post_message(user32, target, up, 0, lp)

    def _send_scroll(self, user32: Any, hwnd: int, x: int, y: int, delta: int) -> None:
        # WM_MOUSEWHEEL lParam uses screen coordinates; callers pass client-relative values already
        # resolved to screen when using client mode.
        lp = _lparam_point(x, y)
        wp = ((int(delta) & 0xFFFF) << 16)
        self._post_message(user32, hwnd, 0x020A, wp, lp)

    def _child_at_point(self, user32: Any, hwnd: int, x: int, y: int) -> int:
        try:
            point = wintypes.POINT(int(x), int(y))
            child = user32.ChildWindowFromPointEx(hwnd, point, 0x0001 | 0x0002)
            return int(child or 0)
        except Exception:  # noqa: BLE001
            return 0

    def run(
        self,
        actions: list[dict[str, Any]],
        title: str | None = None,
        window: str | None = None,
        client_coordinates: bool = True,
        delay_ms: int | None = None,
    ) -> ToolResult:
        if sys.platform != "win32":
            raise RuntimeError("window_input is implemented for Windows only")
        target = str(title or window or "").strip()
        if not target:
            raise ValueError("title (or window alias) is required")
        if not isinstance(actions, list) or not actions:
            raise ValueError("actions must be a non-empty list")
        win = find_window_by_title(target)
        hwnd = self._target_hwnd(win)
        user32 = ctypes.windll.user32
        if title is None and window is not None:
            target = window
        delay = self._delay_ms if delay_ms is None else max(0, int(delay_ms))
        coords_client = bool(client_coordinates)
        lines: list[str] = []
        errors = 0
        executed = 0
        for index, item in enumerate(actions, start=1):
            if not isinstance(item, dict):
                errors += 1
                lines.append(f"{index}. invalid action")
                break
            action = str(item.get("action") or "").strip().lower()
            try:
                if action == "type":
                    text = str(item.get("text") or "")
                    for char in text:
                        self._post_message(user32, hwnd, 0x0102, ord(char), 1)
                    executed += 1
                    lines.append(f"{index}. type: {len(text)} chars")
                elif action == "key":
                    vk = _vk_for_key(str(item.get("key") or ""))
                    self._send_key(user32, hwnd, vk, up=False)
                    self._send_key(user32, hwnd, vk, up=True)
                    executed += 1
                    lines.append(f"{index}. key: {item.get('key')}")
                elif action == "hotkey":
                    keys = item.get("keys") or []
                    if not keys:
                        raise ValueError("keys is required for hotkey")
                    codes = [_vk_for_key(k) for k in keys]
                    for vk in codes:
                        self._send_key(user32, hwnd, vk, up=False)
                    for vk in reversed(codes):
                        self._send_key(user32, hwnd, vk, up=True)
                    executed += 1
                    lines.append(f"{index}. hotkey: {'+'.join(str(k) for k in keys)}")
                elif action == "click":
                    x = int(item.get("x") or 0)
                    y = int(item.get("y") or 0)
                    if coords_client:
                        cx, cy = x, y
                    else:
                        pt = wintypes.POINT(x, y)
                        user32.ScreenToClient(hwnd, ctypes.byref(pt))
                        cx, cy = int(pt.x), int(pt.y)
                    child = self._child_at_point(user32, hwnd, cx, cy)
                    self._send_click(user32, hwnd, child, cx, cy, button=str(item.get("button") or "left"), clicks=int(item.get("clicks") or 1))
                    executed += 1
                    lines.append(f"{index}. click: ({cx},{cy})")
                elif action == "scroll":
                    x = int(item.get("x") or 0)
                    y = int(item.get("y") or 0)
                    delta = int(item.get("delta") or -120)
                    # Convert target client point to screen coords for WM_MOUSEWHEEL lParam.
                    pt = wintypes.POINT(x, y)
                    user32.ClientToScreen(hwnd, ctypes.byref(pt))
                    self._send_scroll(user32, hwnd, int(pt.x), int(pt.y), delta)
                    executed += 1
                    lines.append(f"{index}. scroll: {delta}")
                elif action == "wait":
                    ms = max(0, min(30000, int(item.get("ms") or 0)))
                    time.sleep(ms / 1000.0)
                    executed += 1
                    lines.append(f"{index}. wait: {ms} ms")
                else:
                    raise ValueError(f"unsupported action: {action}")
            except Exception as exc:  # noqa: BLE001
                errors += 1
                lines.append(f"{index}. {action}: Error: {type(exc).__name__}: {exc}")
                break
            if delay > 0:
                time.sleep(delay / 1000.0)
        return ToolResult(
            text=f"Window input into '{target}' (background, no focus change): executed {executed}/{len(actions)}, errors={errors}."
            + ("\n" + "\n".join(lines) if lines else ""),
            is_error=bool(errors),
        )
