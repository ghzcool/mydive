import os
import sys
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")

from mydive.desktop.activity import ActivityLog, LogWindow, crash_log_path, install_crash_logging, write_crash_log  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def test_crash_logging_hooks_write_to_crash_log(tmp_path: Path):
    log_dir = tmp_path / "logs"
    old_excepthook, old_threadhook = sys.excepthook, __import__("threading").excepthook
    try:
        path = install_crash_logging(log_dir)
        assert path == crash_log_path(log_dir)
        write_crash_log("test mark")
        try:
            raise ValueError("boom-unhandled")
        except ValueError:
            sys.excepthook(*sys.exc_info())
        content = path.read_text(encoding="utf-8")
        assert "test mark" in content
        assert "boom-unhandled" in content and "UNHANDLED EXCEPTION" in content
    finally:
        sys.excepthook = old_excepthook
        import threading

        threading.excepthook = old_threadhook


def test_log_window_shows_log_path(qapp, tmp_path: Path):
    log = ActivityLog(tmp_path / "logs" / "activity.log")
    window = LogWindow(log)
    assert str(tmp_path / "logs") in window._path_label.text()
    window.close()
