"""Helpers for running child processes without flashing console windows on Windows."""

from __future__ import annotations

import os
import subprocess
from typing import Any


def hidden_process_kwargs(*, new_process_group: bool = False) -> dict[str, Any]:
    """Return ``subprocess`` keyword arguments that keep console windows hidden.

    On Windows a windowed Python process (``pythonw``/PyInstaller windowed build)
    has no console, so launching ``powershell``/``cmd``/console tools without
    ``CREATE_NO_WINDOW`` briefly opens a visible console window.  We also set
    ``STARTUPINFO`` with ``SW_HIDE`` for tools that create their own windows.
    """
    if os.name != "nt":
        return {}
    flags = int(getattr(subprocess, "CREATE_NO_WINDOW", 0) or 0)
    if new_process_group:
        flags |= int(getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) or 0)
    kwargs: dict[str, Any] = {}
    if flags:
        kwargs["creationflags"] = flags
    startupinfo_cls = getattr(subprocess, "STARTUPINFO", None)
    if startupinfo_cls is not None:
        try:
            startupinfo = startupinfo_cls()
            startupinfo.dwFlags |= int(getattr(subprocess, "STARTF_USESHOWWINDOW", 0) or 0)
            startupinfo.wShowWindow = int(getattr(subprocess, "SW_HIDE", 0) or 0)
            kwargs["startupinfo"] = startupinfo
        except Exception:  # noqa: BLE001 - startupinfo is best-effort
            pass
    return kwargs
