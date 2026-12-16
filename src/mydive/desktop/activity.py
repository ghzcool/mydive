"""Live activity log capture and the 'Активность и журнал' window."""

from __future__ import annotations

import faulthandler
import io
import logging
import os
import subprocess
import sys
import threading
import traceback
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


_CRASH_LOCK = threading.Lock()
_CRASH_STREAM: object | None = None
_CRASH_PATH: Path | None = None


def crash_log_path(log_dir: Path) -> Path:
    return Path(log_dir) / "crash.log"


def write_crash_log(text: str) -> None:
    """Append a diagnostic line to logs/crash.log (safe to call from any thread/signal handler)."""
    global _CRASH_STREAM
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with _CRASH_LOCK:
        stream = _CRASH_STREAM
        if stream is not None:
            try:
                stream.write(f"{stamp} {text.rstrip()}\n")
                stream.flush()
                return
            except Exception:  # noqa: BLE001
                pass
        if _CRASH_PATH is not None:
            try:
                _CRASH_PATH.parent.mkdir(parents=True, exist_ok=True)
                with _CRASH_PATH.open("a", encoding="utf-8") as fh:
                    fh.write(f"{stamp} {text.rstrip()}\n")
            except Exception:  # noqa: BLE001
                pass


def install_crash_logging(log_dir: Path) -> Path:
    """Enable faulthandler + global unhandled-exception hooks writing to logs/crash.log."""
    global _CRASH_STREAM, _CRASH_PATH
    path = crash_log_path(log_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    _CRASH_PATH = path
    stream = open(path, "a", encoding="utf-8", buffering=1)
    _CRASH_STREAM = stream
    try:
        faulthandler.enable(file=stream, all_threads=True)
    except Exception:  # noqa: BLE001
        pass

    def _excepthook(exc_type, exc, tb):
        if issubclass(exc_type, KeyboardInterrupt):
            return
        write_crash_log("UNHANDLED EXCEPTION:\n" + "".join(traceback.format_exception(exc_type, exc, tb)))

    def _threadhook(args):
        name = getattr(getattr(args, "thread", None), "name", "thread")
        write_crash_log(
            f"UNHANDLED THREAD EXCEPTION ({name}):\n"
            + "".join(traceback.format_exception(args.exc_type, args.exc_value, args.exc_traceback))
        )

    sys.excepthook = _excepthook
    threading.excepthook = _threadhook
    return path


def install_qt_message_handler() -> None:
    """Route Qt warnings/critical/fatal messages to logs/crash.log."""
    try:
        from PySide6.QtCore import QtMsgType, qInstallMessageHandler
    except Exception:  # noqa: BLE001
        return

    def handler(mode, context, message):
        try:
            name = getattr(mode, "name", str(mode))
            write_crash_log(f"[qt:{name}] {message}")
        except Exception:  # noqa: BLE001
            pass

    try:
        qInstallMessageHandler(handler)
    except Exception:  # noqa: BLE001
        pass


def open_folder(path: Path) -> None:
    """Open a folder in Windows Explorer / the default file manager."""
    path = Path(path)
    path.mkdir(parents=True, exist_ok=True)
    try:
        if os.name == "nt":
            os.startfile(str(path))  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            subprocess.Popen(["open", str(path)])
        else:
            subprocess.Popen(["xdg-open", str(path)])
    except Exception as exc:  # noqa: BLE001
        write_crash_log(f"failed to open folder {path}: {exc}")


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

    def log_dir(self) -> Path:
        if self._file_path is not None:
            return self._file_path.parent
        return Path("logs")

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

    clear_context_requested = Signal()
    compact_context_requested = Signal()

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
        context_buttons = QWidget(now_tab)
        context_buttons_layout = QHBoxLayout(context_buttons)
        context_buttons_layout.setContentsMargins(0, 0, 0, 0)
        self._clear_context_button = QPushButton("Очистить контекст", context_buttons)
        self._clear_context_button.setToolTip("Забыть историю текущей сессии (память и навыки сохраняются).")
        self._compact_context_button = QPushButton("Сжать контекст", context_buttons)
        self._compact_context_button.setToolTip("Суммировать историю сессии, чтобы освободить окно контекста.")
        context_buttons_layout.addWidget(self._clear_context_button)
        context_buttons_layout.addWidget(self._compact_context_button)
        context_buttons_layout.addStretch(1)
        form.addRow("Контекст:", context_buttons)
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
        self._path_label = QLabel(f"Файлы логов: {self.activity.log_dir()}", log_tab)
        self._path_label.setStyleSheet("color: #666;")
        self._path_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        log_layout.addWidget(self._path_label)
        log_layout.addWidget(self._log_view, 1)
        buttons = QHBoxLayout()
        clear_button = QPushButton("Очистить журнал", log_tab)
        copy_button = QPushButton("Копировать всё", log_tab)
        folder_button = QPushButton("Открыть папку логов", log_tab)
        buttons.addWidget(clear_button)
        buttons.addWidget(copy_button)
        buttons.addWidget(folder_button)
        buttons.addStretch(1)
        log_layout.addLayout(buttons)
        self.tabs.addTab(log_tab, "Журнал")

        for line in activity.lines():
            self._log_view.appendPlainText(line)
        activity.line_added.connect(self._append_line)
        clear_button.clicked.connect(self._guarded(self._clear))
        copy_button.clicked.connect(self._guarded(self._copy))
        folder_button.clicked.connect(self._guarded(self._open_folder))
        self._clear_context_button.clicked.connect(self._guarded(self._clear_context))
        self._compact_context_button.clicked.connect(self._guarded(self._compact_context))

    @staticmethod
    def _guarded(fn):
        def wrapper(*args, **kwargs):
            try:
                return fn(*args, **kwargs)
            except Exception:  # noqa: BLE001 - Qt slots must never raise
                write_crash_log(f"[log window] {traceback.format_exc()}")
                return None

        return wrapper

    def _append_line(self, line: str) -> None:
        try:
            self._log_view.appendPlainText(line)
        except Exception:  # noqa: BLE001
            write_crash_log(f"[log window] append failed: {traceback.format_exc()}")

    def _clear(self) -> None:
        self._log_view.clear()
        self.activity.clear(clear_file=True)

    def _copy(self) -> None:
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(self._log_view.toPlainText())

    def _open_folder(self) -> None:
        open_folder(self.activity.log_dir())

    def _clear_context(self) -> None:
        self.clear_context_requested.emit()

    def _compact_context(self) -> None:
        self.compact_context_requested.emit()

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
