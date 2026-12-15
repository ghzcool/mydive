"""Keyboard input tool: type text, press keys and hotkeys."""

from __future__ import annotations

import time
from typing import Any

from .base import Tool, ToolResult

_ALIASES = {
    "control": "ctrl",
    "ctrl": "ctrl",
    "cmd": "win",
    "command": "win",
    "super": "win",
    "win": "win",
    "windows": "win",
    "return": "enter",
    "escape": "esc",
    "del": "delete",
    "option": "alt",
}


def _norm_key(key: str) -> str:
    k = str(key).strip()
    low = k.lower()
    if low in _ALIASES:
        return _ALIASES[low]
    if len(k) == 1:
        return low
    return low


class KeyboardTool(Tool):
    name = "keyboard"
    description = (
        "Type text, press a single key, or press a hotkey combination. "
        "Typing supports Unicode (including Russian) via clipboard paste."
    )
    parameters = {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": ["type", "press", "hotkey"],
                "description": "Keyboard action.",
            },
            "text": {"type": "string", "description": "Text to type for action='type'."},
            "key": {"type": "string", "description": "Key name for action='press' (e.g. enter, esc, f5)."},
            "keys": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Keys for action='hotkey' (e.g. ['ctrl', 'shift', 't']).",
            },
        },
        "required": ["action"],
    }

    @staticmethod
    def _pag():
        import pyautogui

        pyautogui.PAUSE = 0.05
        return pyautogui

    def run(self, action: str, **kwargs: Any) -> ToolResult:
        pyautogui = self._pag()
        action = str(action).lower()

        if action == "type":
            text = kwargs.get("text")
            if text is None:
                raise ValueError("'text' is required for action='type'")
            text = str(text)
            import pyperclip

            old = None
            try:
                old = pyperclip.paste()
            except Exception:  # noqa: BLE001 - clipboard may contain non-text data
                old = None
            pyperclip.copy(text)
            pyautogui.hotkey("ctrl", "v")
            time.sleep(0.2)
            if isinstance(old, str):
                try:
                    pyperclip.copy(old)
                except Exception:  # noqa: BLE001
                    pass
            return ToolResult(text=f"Typed {len(text)} characters.")
        if action == "press":
            key = kwargs.get("key")
            if not key:
                raise ValueError("'key' is required for action='press'")
            pyautogui.press(_norm_key(str(key)))
            return ToolResult(text=f"Pressed {key}.")
        if action == "hotkey":
            keys = kwargs.get("keys")
            if not keys or not isinstance(keys, list):
                raise ValueError("'keys' list is required for action='hotkey'")
            normalized = [_norm_key(str(k)) for k in keys]
            pyautogui.hotkey(*normalized)
            return ToolResult(text="Pressed hotkey " + "+".join(normalized) + ".")
        raise ValueError(f"Unsupported keyboard action: {action}")
