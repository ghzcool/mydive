"""Windows autostart (HKCU Run registry value) helpers."""

from __future__ import annotations

import sys
from pathlib import Path

AUTOSTART_NAME = "MyDive"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


def autostart_command(config_path: str | Path | None = None) -> str:
    """Build the command line stored in the Run registry value.

    Frozen builds (PyInstaller exe) are launched directly. Development runs use the
    virtualenv's pythonw.exe with the module entry point and an explicit config path.
    """
    if getattr(sys, "frozen", False):
        return f'"{Path(sys.executable).resolve()}"'
    exe = Path(sys.executable).resolve()
    pythonw = exe.with_name("pythonw.exe")
    if pythonw.is_file():
        exe = pythonw
    parts = [f'"{exe}"', "-m", "mydive", "desktop"]
    if config_path:
        parts += ["--config", f'"{Path(config_path).resolve()}"']
    return " ".join(parts)


def _get_run_value(name: str) -> str | None:
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_READ) as key:
            value, _value_type = winreg.QueryValueEx(key, name)
            return str(value)
    except FileNotFoundError:
        return None


def _set_run_value(name: str, command: str) -> None:
    import winreg

    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
        winreg.SetValueEx(key, name, 0, winreg.REG_SZ, command)


def _delete_run_value(name: str) -> None:
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
            winreg.DeleteValue(key, name)
    except FileNotFoundError:
        pass


def get_autostart_command(name: str = AUTOSTART_NAME) -> str | None:
    if sys.platform != "win32":
        return None
    try:
        return _get_run_value(name)
    except OSError:
        return None


def is_autostart_enabled(name: str = AUTOSTART_NAME) -> bool:
    if sys.platform != "win32":
        return False
    try:
        return bool(_get_run_value(name))
    except OSError:
        return False


def set_autostart(
    enabled: bool,
    config_path: str | Path | None = None,
    name: str = AUTOSTART_NAME,
) -> None:
    """Enable or disable launch at Windows sign-in for the current user."""
    if sys.platform != "win32":
        raise RuntimeError("Автозапуск поддерживается только в Windows")
    if enabled:
        _set_run_value(name, autostart_command(config_path))
    else:
        _delete_run_value(name)
