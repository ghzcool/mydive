"""User guide location and opening helpers."""

from __future__ import annotations

import sys
import webbrowser
from pathlib import Path


def user_guide_dir() -> Path:
    candidates: list[Path] = []
    if getattr(sys, "frozen", False) and getattr(sys, "_MEIPASS", None):
        base = Path(getattr(sys, "_MEIPASS"))
        candidates.append(base / "docs" / "user_guide")
        candidates.append(base / "user_guide")
    repo_root = Path(__file__).resolve().parents[2]
    candidates.append(repo_root / "docs" / "user_guide")
    candidates.append(Path.cwd() / "docs" / "user_guide")
    for candidate in candidates:
        if (candidate / "index.html").is_file():
            return candidate
    return candidates[0]


def user_guide_index() -> Path:
    return user_guide_dir() / "index.html"


def open_user_guide(parent: object | None = None) -> bool:  # noqa: ARG001 - optional Qt parent kept for API symmetry
    """Open the bundled user guide in the default browser (or Qt desktop services)."""
    path = user_guide_index()
    if not path.is_file():
        return False
    url = str(path.resolve())
    try:
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices

        return bool(QDesktopServices.openUrl(QUrl.fromLocalFile(url)))
    except Exception:  # noqa: BLE001 - fallback for non-Qt runtimes
        try:
            return bool(webbrowser.open(path.resolve().as_uri()))
        except Exception:  # noqa: BLE001
            return False
