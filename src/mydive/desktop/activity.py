"""Live activity log capture and the 'Активность и журнал' window."""

from __future__ import annotations

import io
import logging
import sys
import threading
from collections import deque
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from .state import display_text, state_info


class ActivityLog(QObject):
    """Thread-safe ring buffer + optional file persistence with a Qt signal per line."""

    line_added = Signal(str)

    def __init__(self, file_path: Path | None = None, max_lines: int = 3000, parent: QObject | None = None):
        super().__init__(parent)
        self._lines: deque[str] = deque(maxlen=max_lines)
        self._lock = threading.Lock()
        self._file_path = Path(file_path) if file_path else None
        if self._file_path is not None and self._file_path.is_file():
            try:
                tail = self._file_path.read_text(encoding="utf-8", errors="replace").splitlines()[-max_lines:]
                self._lines.extend(tail)
            except OSError:
                pass

    def add(self, text: str) -> None:
        line = str(text).rstrip("\r\n")
        if not line.strip():
            return
        stamped = f"{datetime.now().strftime('%H:%M:%S')} {line}"
        with self._lock:
            self._lines.append(stamped)
            if self._file_path is not None:
                try:
                    self._file_path.parent.mkdir(parents=True, exist_ok=True)
                    with self._file_path.open("a", encoding="utf-8") as fh:
                        fh.write(stamped + "\n")
                except OSError:
                    pass
        self.line_added.emit(stamped)

    def lines(self) -> list[str]:
        with self._lock:
            return list(self._lines)

    def clear(self, clear_file: bool = True) -> None:
        with self._lock:
            self._lines.clear()
            if clear_file and self._file_path is not None:
                try:
                    self._file_path.parent.mkdir(parents=True, exist_ok=True)
                    self._file_path.write_text("", encoding="utf-8")
                except OSError:
                    pass


class TeeStream(io.TextIOBase):
    """Write-through stream that forwards text to the original stream and an ActivityLog."""

    def __init__(self, original, log: ActivityLog):
        self._original = original
        self._log = log
        self._buffer = ""
        self._lock = threading.Lock()

    @property
    def encoding(self):  # type: ignore[override]
        return getattr(self._original, "encoding", "utf-8") or "utf-8"

    def write(self, text):  # type: ignore[override]
        if not isinstance(text, str):
            text = str(text)
        if self._original is not None:
            try:
                self._original.write(text)
                self._original.flush()
            except Exception:  # noqa: BLE001
                pass
        with self._lock:
            self._buffer += text
            while "\n" in self._buffer:
                line, self._buffer = self._buffer.split("\n", 1)
                if line.strip():
                    self._log.add(line)
        return len(text)

    def flush(self):  # type: ignore[override]
        with self._lock:
            if self._buffer.strip():
                self._log.add(self._buffer)
            self._buffer = ""
        if self._original is not None:
            try:
                self._original.flush()
            except Exception:  # noqa: BLE001
                pass

    def isatty(self) -> bool:
        return False

    def writable(self) -> bool:
        return True


def install_activity_capture(log: ActivityLog) -> None:
    """Capture stdout/stderr (including worker threads) and route logging through the log."""
    if not isinstance(sys.stdout, TeeStream):
        sys.stdout = TeeStream(sys.stdout, log)
    if not isinstance(sys.stderr, TeeStream):
        sys.stderr = TeeStream(sys.stderr, log)
    root = logging.getLogger()
    for handler in root.handlers:
        if isinstance(handler, logging.StreamHandler) and not isinstance(handler, logging.FileHandler):
            try:
                handler.stream = sys.stderr
            except Exception:  # noqa: BLE001
                pass


class LogWindow(QDialog):
    """Non-modal window with 'Сейчас' (live state) and 'Журнал' (terminal log) tabs."""

    def __init__(self, activity: ActivityLog, parent: QWidget | None = None):
        super().__init__(parent)
        self.activity = activity
        self._wake_phrase = "Алиса"
        self._state = "waiting_wake"
        self._detail = ""
        self.setWindowTitle("MyDive — активность и журнал")
        self.resize(820, 560)

        layout = QVBoxLayout(self)
        self.tabs = QTabWidget(self)
        layout.addWidget(self.tabs)

        now_tab = QWidget(self)
        form = QFormLayout(now_tab)
        form.setContentsMargins(16, 16, 16, 16)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        self._state_label = QLabel("Жду «Алиса»", now_tab)
        font = QFont("Segoe UI", 13)
        font.setWeight(QFont.Weight.DemiBold)
        self._state_label.setFont(font)
        self._detail_label = QLabel("", now_tab)
        self._detail_label.setWordWrap(True)
        self._transcript_label = QLabel("—", now_tab)
        self._transcript_label.setWordWrap(True)
        self._transcript_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self._answer_label = QLabel("—", now_tab)
        self._answer_label.setWordWrap(True)
        self._answer_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self._context_label = QLabel("0% (0 / 0 токенов)", now_tab)
        self._context_bar = QProgressBar(now_tab)
        self._context_bar.setRange(0, 100)
        self._context_bar.setTextVisible(False)
        form.addRow("Состояние:", self._state_label)
        form.addRow("Детали:", self._detail_label)
        form.addRow("Услышанная команда:", self._transcript_label)
        form.addRow("Последний ответ:", self._answer_label)
        form.addRow("Контекст сессии:", self._context_label)
        form.addRow("", self._context_bar)
        self.tabs.addTab(now_tab, "Сейчас")

        log_tab = QWidget(self)
        log_layout = QVBoxLayout(log_tab)
        log_layout.setContentsMargins(10, 10, 10, 10)
        self._log_view = QPlainTextEdit(log_tab)
        self._log_view.setReadOnly(True)
        self._log_view.setMaximumBlockCount(3000)
        self._log_view.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        mono = QFont("Consolas", 9)
        self._log_view.setFont(mono)
        log_layout.addWidget(self._log_view, 1)
        buttons = QHBoxLayout()
        clear_button = QPushButton("Очистить журнал", log_tab)
        copy_button = QPushButton("Копировать всё", log_tab)
        buttons.addWidget(clear_button)
        buttons.addWidget(copy_button)
        buttons.addStretch(1)
        log_layout.addLayout(buttons)
        self.tabs.addTab(log_tab, "Журнал")

        for line in activity.lines():
            self._log_view.appendPlainText(line)
        activity.line_added.connect(self._append_line)
        clear_button.clicked.connect(self._clear)
        copy_button.clicked.connect(self._copy)

    def _append_line(self, line: str) -> None:
        self._log_view.appendPlainText(line)

    def _clear(self) -> None:
        self._log_view.clear()
        self.activity.clear(clear_file=True)

    def _copy(self) -> None:
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(self._log_view.toPlainText())

    def set_wake_phrase(self, phrase: str | None) -> None:
        from .state import wake_display_name

        self._wake_phrase = wake_display_name(phrase)
        self._state_label.setText(display_text(self._state, self._detail, self._wake_phrase))

    def set_state(self, state: str, detail: str = "") -> None:
        self._state = state
        self._detail = detail or ""
        self._state_label.setText(display_text(state, detail, self._wake_phrase))
        color = str(state_info(state)["color"])
        self._state_label.setStyleSheet(f"color: {color};")
        self._detail_label.setText(detail or "—")

    def set_transcript(self, text: str) -> None:
        self._transcript_label.setText(text or "—")

    def set_answer(self, text: str) -> None:
        self._answer_label.setText(text or "—")

    def set_context(self, used_tokens: int, limit_tokens: int, ratio: float) -> None:
        percent = int(round(max(0.0, min(1.0, ratio)) * 100))
        self._context_label.setText(f"{percent}% ({used_tokens} / {limit_tokens} токенов)")
        self._context_bar.setValue(percent)
