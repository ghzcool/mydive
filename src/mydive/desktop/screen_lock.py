"""Detect whether the Windows workstation is locked (mic commands must be ignored)."""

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


def _wts_session_locked() -> bool | None:
    """Query WTSSessionInfoEx.SessionFlags for the current session.

    Returns True when Windows reports WTS_SESSIONSTATE_LOCK (0), False for
    WTS_SESSIONSTATE_UNLOCK (1), or None when the query is unavailable/fails.
    This catches builds where OpenInputDesktop still reports "Default" while
    the workstation is locked, and detects the lock screen independently of
    the input desktop name.
    """
    if sys.platform != "win32":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        wtsapi32 = ctypes.WinDLL("wtsapi32", use_last_error=True)
        wtsapi32.WTSQuerySessionInformationW.argtypes = [
            wintypes.HANDLE,
            wintypes.DWORD,
            ctypes.c_int,
            ctypes.POINTER(ctypes.c_void_p),
            ctypes.POINTER(wintypes.DWORD),
        ]
        wtsapi32.WTSQuerySessionInformationW.restype = wintypes.BOOL
        wtsapi32.WTSFreeMemory.argtypes = [ctypes.c_void_p]
        wtsapi32.WTSFreeMemory.restype = None

        buffer = ctypes.c_void_p()
        returned = wintypes.DWORD(0)
        ok = wtsapi32.WTSQuerySessionInformationW(
            None,  # WTS_CURRENT_SERVER_HANDLE
            wintypes.DWORD(0xFFFFFFFF),  # WTS_CURRENT_SESSION
            25,  # WTSSessionInfoEx
            ctypes.byref(buffer),
            ctypes.byref(returned),
        )
        if not ok or not buffer.value or returned.value < 20:
            return None
        try:
            # WTSINFOEXW layout (x64): DWORD Level at 0, padding, union at 8;
            # WTSINFOEX_LEVEL1_W has SessionId at 8, SessionState at 12,
            # SessionFlags at 16. Read raw bytes to avoid ctypes alignment drift.
            raw = ctypes.string_at(buffer.value, min(int(returned.value), 32))
            if len(raw) < 20:
                return None
            level = int.from_bytes(raw[0:4], "little")
            if level != 1:
                return None
            flags = int.from_bytes(raw[16:20], "little", signed=True)
            if flags == 0:  # WTS_SESSIONSTATE_LOCK
                return True
            if flags == 1:  # WTS_SESSIONSTATE_UNLOCK
                return False
            return None
        finally:
            try:
                wtsapi32.WTSFreeMemory(buffer)
            except Exception:  # noqa: BLE001
                pass
    except Exception:  # noqa: BLE001 - non-Windows or restricted environment
        return None


def is_screen_locked() -> bool:
    """Return True when the Windows lock screen (or another non-default input desktop) is active.

    Two independent signals are combined: the input desktop name (Winlogon /
    inaccessible input desktop) and the WTS session lock flag (catches cases
    where the input desktop still reports 'Default'). On non-Windows this
    always returns False.
    """
    if sys.platform != "win32":
        return False
    wts_locked = _wts_session_locked()
    if wts_locked is True:
        return True
    name = _input_desktop_name()
    if name is None:
        return True
    return name.strip().lower() != "default"


def screen_lock_info() -> dict[str, Any]:
    """Small diagnostic helper used in tests/logging."""
    if sys.platform != "win32":
        return {"platform": sys.platform, "locked": False, "desktop": None, "wts_locked": None}
    name = _input_desktop_name()
    wts_locked = _wts_session_locked()
    return {
        "platform": sys.platform,
        "locked": bool(wts_locked is True or name is None or (name or "").strip().lower() != "default"),
        "desktop": name,
        "wts_locked": wts_locked,
    }
