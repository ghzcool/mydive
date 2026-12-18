"""Shared helpers for temporary files/directories created by tools."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path


def tool_temp_root() -> Path:
    """Return the per-user temporary folder used by tool-created scratch files."""
    root = Path(tempfile.gettempdir()) / "MyDive"
    root.mkdir(parents=True, exist_ok=True)
    return root


def make_temp_dir(prefix: str = "tool-") -> Path:
    """Create and return a new temporary directory under the MyDive temp root."""
    return Path(tempfile.mkdtemp(prefix=prefix, dir=str(tool_temp_root())))


def make_temp_file(prefix: str = "tool-", suffix: str = "") -> Path:
    """Create and return a new temporary file path under the MyDive temp root."""
    fd, name = tempfile.mkstemp(prefix=prefix, suffix=suffix, dir=str(tool_temp_root()))
    try:
        os.close(fd)
    except OSError:
        pass
    return Path(name)
