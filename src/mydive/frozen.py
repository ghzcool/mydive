"""Helpers for the frozen (PyInstaller) Windows build."""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

from .log_files import BoundedLogStream, DEFAULT_MAX_LOG_LINES

APP_NAME = "MyDive"


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def bundle_dir() -> Path:
    """Directory of bundled resources (sys._MEIPASS in a PyInstaller build)."""
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        return Path(meipass)
    return Path(__file__).resolve().parents[2]


def user_data_dir() -> Path:
    """Writable per-user data directory: %LOCALAPPDATA%\\MyDive."""
    local = os.environ.get("LOCALAPPDATA")
    base = Path(local) if local else (Path.home() / "AppData" / "Local")
    return base / APP_NAME


def prepare_user_data() -> Path:
    """Create the per-user data directory and seed config.toml from the bundle."""
    data_dir = user_data_dir()
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "models").mkdir(exist_ok=True)
    (data_dir / "logs").mkdir(exist_ok=True)
    cfg = data_dir / "config.toml"
    if not cfg.is_file():
        for candidate in (bundle_dir() / "config.example.toml", Path.cwd() / "config.example.toml"):
            if candidate.is_file():
                shutil.copyfile(candidate, cfg)
                break
    return data_dir


def ensure_frozen_stdio() -> None:
    """Redirect missing stdio to logs/desktop.log (windowed PyInstaller exe)."""
    if sys.stdout is not None and sys.stderr is not None:
        return
    try:
        data_dir = user_data_dir()
        log_dir = data_dir / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        stream = BoundedLogStream(log_dir / "desktop.log", DEFAULT_MAX_LOG_LINES)
    except Exception:  # noqa: BLE001
        import io

        stream = io.StringIO()
    if sys.stdout is None:
        sys.stdout = stream
    if sys.stderr is None:
        sys.stderr = stream
