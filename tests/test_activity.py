import io
import os
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from mydive.desktop.activity import ActivityLog, LogWindow, TeeStream  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def test_activity_log_persists_and_reloads(tmp_path: Path):
    log_path = tmp_path / "logs" / "activity.log"
    log = ActivityLog(log_path)
    received: list[str] = []
    log.line_added.connect(received.append)
    log.add("первая строка")
    log.add("вторая\n")
    log.add("   ")
    assert len(received) == 2
    assert received[0].endswith("первая строка")
    assert log_path.is_file()
    reloaded = ActivityLog(log_path)
    assert len(reloaded.lines()) == 2
    assert reloaded.lines()[1].endswith("вторая")
    log.clear()
    assert log.lines() == [] and log_path.read_text(encoding="utf-8") == ""


def test_tee_stream_splits_lines_and_passes_through(tmp_path: Path):
    log = ActivityLog(tmp_path / "activity.log")
    original = io.StringIO()
    stream = TeeStream(original, log)
    stream.write("start ")
    stream.write("line\nsecond")
    stream.write(" line\n\nthird")
    assert log.lines()[0].endswith("start line")
    assert log.lines()[1].endswith("second line")
    stream.flush()
    assert log.lines()[-1].endswith("third")
    assert "start line" in original.getvalue()
    assert stream.isatty() is False and stream.writable() is True


def test_log_window_now_and_log_tabs(qapp, tmp_path: Path):
    log = ActivityLog(tmp_path / "activity.log")
    log.add("old terminal line")
    window = LogWindow(log)
    window.set_state("acting", "screenshot")
    window.set_transcript("сделай звук потише")
    window.set_answer("Готово.")
    window.set_context(6400, 32000, 0.2)
    log.add("fresh line")
    qapp.processEvents()
    window.show()
    qapp.processEvents()
    assert "Журнал" in window.tabs.tabText(1)
    assert window.windowFlags() & Qt.WindowType.WindowMinimizeButtonHint
    assert "old terminal line" in window._log_view.toPlainText()
    assert "fresh line" in window._log_view.toPlainText()
    assert "сделай звук потише" in window._transcript_label.text()
    assert "Готово." in window._answer_label.text()
    assert "20%" in window._context_label.text()
    assert window._context_bar.value() == 20
    assert "снимок экрана" in window._state_label.text()
    window._clear()
    assert window._log_view.toPlainText() == ""
    window.close()
