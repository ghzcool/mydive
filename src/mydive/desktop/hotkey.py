"""Global pause/resume hotkey via polling GetAsyncKeyState (Windows)."""

from __future__ import annotations

import ctypes
import sys
from typing import Callable

from PySide6.QtCore import QObject, QTimer, Signal

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008

_MODIFIER_ALIASES = {
    "ctrl": MOD_CONTROL,
    "control": MOD_CONTROL,
    "alt": MOD_ALT,
    "shift": MOD_SHIFT,
    "win": MOD_WIN,
    "super": MOD_WIN,
    "cmd": MOD_WIN,
    "windows": MOD_WIN,
}

_NAMED_KEYS = {
    "space": 0x20,
    "tab": 0x09,
    "enter": 0x0D,
    "return": 0x0D,
    "esc": 0x1B,
    "escape": 0x1B,
    "insert": 0x2D,
    "delete": 0x2E,
    "del": 0x2E,
    "home": 0x24,
    "end": 0x23,
    "pageup": 0x21,
    "pagedown": 0x22,
    "up": 0x26,
    "down": 0x28,
    "left": 0x25,
    "right": 0x27,
    "pause": 0x13,
    "printscreen": 0x2C,
}

# Generic modifier virtual keys plus both Windows keys.
_MODIFIER_VKS = {
    MOD_CONTROL: (0x11,),
    MOD_ALT: (0x12,),
    MOD_SHIFT: (0x10,),
    MOD_WIN: (0x5B, 0x5C),
}


def parse_hotkey(spec: str) -> tuple[int, int]:
    """Parse strings like 'ctrl+alt+m' into (modifier_mask, virtual_key)."""
    parts = [p.strip().lower() for p in str(spec or "").split("+") if p.strip()]
    if not parts:
        raise ValueError("empty hotkey")
    modifiers = 0
    key_vk: int | None = None
    for part in parts:
        if part in _MODIFIER_ALIASES:
            modifiers |= _MODIFIER_ALIASES[part]
            continue
        if key_vk is not None:
            raise ValueError(f"multiple non-modifier keys in hotkey: {spec!r}")
        if len(part) == 1 and part.isalnum():
            key_vk = ord(part.upper())
        elif part.startswith("f") and part[1:].isdigit() and 1 <= int(part[1:]) <= 24:
            key_vk = 0x70 + int(part[1:]) - 1
        elif part in _NAMED_KEYS:
            key_vk = _NAMED_KEYS[part]
        else:
            raise ValueError(f"unknown key '{part}' in hotkey {spec!r}")
    if key_vk is None:
        raise ValueError(f"hotkey has no non-modifier key: {spec!r}")
    if modifiers == 0:
        raise ValueError(f"hotkey must include at least one modifier (ctrl/alt/shift/win): {spec!r}")
    return modifiers, key_vk


class GlobalHotkeyMonitor(QObject):
    """Polls a global key combination and emits ``activated`` on each press edge."""

    activated = Signal()

    def __init__(self, spec: str = "ctrl+alt+m", parent: QObject | None = None, interval_ms: int = 60):
        super().__init__(parent)
        self.spec = spec
        self.modifiers, self.vk = parse_hotkey(spec)
        self._prev_down = False
        self._timer = QTimer(self)
        self._timer.setInterval(int(interval_ms))
        self._timer.timeout.connect(self._poll)

    @staticmethod
    def _pressed(vk: int) -> bool:
        if sys.platform != "win32":
            return False
        return bool(ctypes.windll.user32.GetAsyncKeyState(int(vk)) & 0x8000)

    def _is_down(self) -> bool:
        if not self._pressed(self.vk):
            return False
        for modifier, vks in _MODIFIER_VKS.items():
            if self.modifiers & modifier:
                if not any(self._pressed(vk) for vk in vks):
                    return False
        return True

    def poll_once(self) -> bool:
        """Check the key state once; returns True if the hotkey edge fired."""
        down = self._is_down()
        fired = down and not self._prev_down
        self._prev_down = down
        if fired:
            self.activated.emit()
        return fired

    def _poll(self) -> None:
        self.poll_once()

    def start(self) -> None:
        self._prev_down = self._is_down()
        self._timer.start()

    def stop(self) -> None:
        self._timer.stop()
