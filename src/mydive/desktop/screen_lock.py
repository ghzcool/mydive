"""Detect whether the Windows workstation is locked (commands must be ignored)."""

from __future__ import annotations

import sys
from typing import Any


def _input_desktop_name() -> str | None:
    """Return the name of the current input desktop (usually 'Default'), or None if unavailable."""
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.OpenInputDesktop.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        user32.OpenInputDesktop.restype = wintypes.HANDLE
        user32.GetUserObjectInformationW.argtypes = [
            wintypes.HANDLE,
            ctypes.c_int,
            wintypes.LPVOID,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD),
        ]
        user32.GetUserObjectInformationW.restype = wintypes.BOOL
        user32.CloseDesktop.argtypes = [wintypes.HANDLE]
        user32.CloseDesktop.restype = wintypes.BOOL
        desktop_switch_desktop = 0x0100
        handle = user32.OpenInputDesktop(0, False, desktop_switch_desktop)
        if not handle:
            return None
        try:
            buffer = ctypes.create_unicode_buffer(256)
            needed = wintypes.DWORD(0)
            ok = user32.GetUserObjectInformationW(
                wintypes.HANDLE(handle),
                2,  # UOI_NAME
                buffer,
                ctypes.sizeof(buffer),
                ctypes.byref(needed),
            )
            if not ok:
                return None
            name = buffer.value.strip()
            return name or None
        finally:
            try:
                user32.CloseDesktop(wintypes.HANDLE(handle))
            except Exception:  # noqa: BLE001
                pass
    except Exception:  # noqa: BLE001 - non-Windows or restricted environment
        return None


def is_screen_locked() -> bool:
    """Return True when the Windows lock screen (or another non-default input desktop) is active.

    While locked, OpenInputDesktop either fails (access denied to Winlogon desktop) or
    reports a desktop name other than 'Default'. On non-Windows this always returns False.
    """
    if sys.platform != "win32":
        return False
    name = _input_desktop_name()
    if name is None:
        return True
    return name.strip().lower() != "default"


def screen_lock_info() -> dict[str, Any]:
    """Small diagnostic helper used in tests/logging."""
    if sys.platform != "win32":
        return {"platform": sys.platform, "locked": False, "desktop": None}
    name = _input_desktop_name()
    return {"platform": sys.platform, "locked": name is None or name.strip().lower() != "default", "desktop": name}
