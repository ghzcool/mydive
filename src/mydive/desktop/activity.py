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

from typing import Any

from ..log_files import tail_lines, trim_log_file

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from ..i18n import localize_widget_tree, tr
from .automation_ui import AutomationEditDialog
from .state import display_text, state_info


CRASH_LOG_MAX_LINES = 1000
_CRASH_LOCK = threading.Lock()
_CRASH_STREAM: object | None = None
_CRASH_PATH: Path | None = None
_CRASH_LINE_COUNT = 0


def crash_log_path(log_dir: Path) -> Path:
    return Path(log_dir) / "crash.log"


def _trim_crash_log_locked() -> None:
    """Close, rewrite and reopen the crash log once it exceeds its line limit."""
    global _CRASH_STREAM, _CRASH_LINE_COUNT
    path = _CRASH_PATH
    if path is None:
        return
    stream = _CRASH_STREAM
    _CRASH_STREAM = None
    if stream is not None:
        try:
            stream.close()  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001
            pass
    kept = trim_log_file(path, CRASH_LOG_MAX_LINES)
    try:
        stream = open(path, "a", encoding="utf-8", buffering=1)
        _CRASH_STREAM = stream
        _CRASH_LINE_COUNT = len(kept)
        try:
            faulthandler.enable(file=stream, all_threads=True)
        except Exception:  # noqa: BLE001
            pass
    except Exception:  # noqa: BLE001
        _CRASH_STREAM = None
        _CRASH_LINE_COUNT = len(kept)


def write_crash_log(text: str) -> None:
    """Append a diagnostic line to logs/crash.log (safe to call from any thread/signal handler)."""
    global _CRASH_STREAM, _CRASH_LINE_COUNT
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    entry = f"{stamp} {str(text).rstrip()}\n"
    with _CRASH_LOCK:
        stream = _CRASH_STREAM
        wrote = False
        if stream is not None:
            try:
                stream.write(entry)  # type: ignore[attr-defined]
                stream.flush()  # type: ignore[attr-defined]
                wrote = True
            except Exception:  # noqa: BLE001
                pass
        if not wrote and _CRASH_PATH is not None:
            try:
                _CRASH_PATH.parent.mkdir(parents=True, exist_ok=True)
                with _CRASH_PATH.open("a", encoding="utf-8") as fh:
                    fh.write(entry)
                wrote = True
            except Exception:  # noqa: BLE001
                pass
        if wrote and _CRASH_PATH is not None:
            _CRASH_LINE_COUNT += entry.count("\n")
            if _CRASH_LINE_COUNT > CRASH_LOG_MAX_LINES:
                _trim_crash_log_locked()


def install_crash_logging(log_dir: Path) -> Path:
    """Enable faulthandler + global unhandled-exception hooks writing to logs/crash.log."""
    global _CRASH_STREAM, _CRASH_PATH, _CRASH_LINE_COUNT
    path = crash_log_path(log_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    existing = tail_lines(path, CRASH_LOG_MAX_LINES + 1)
    if len(existing) > CRASH_LOG_MAX_LINES:
        existing = trim_log_file(path, CRASH_LOG_MAX_LINES)
    _CRASH_PATH = path
    stream = open(path, "a", encoding="utf-8", buffering=1)
    _CRASH_STREAM = stream
    _CRASH_LINE_COUNT = len(existing)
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
        self._max_lines = max(1, int(max_lines))
        self._lines: deque[str] = deque(maxlen=self._max_lines)
        self._lock = threading.Lock()
        self._file_line_count = 0
        self._file_path = Path(file_path) if file_path else None
        if self._file_path is not None and self._file_path.is_file():
            try:
                existing = self._file_path.read_text(encoding="utf-8", errors="replace").splitlines()
                if len(existing) > self._max_lines:
                    # Keep the file bounded so startup/reload never has to parse an unbounded log.
                    tail = existing[-self._max_lines :]
                    self._write_lines_locked(tail)
                    existing = tail
                self._lines.extend(existing[-self._max_lines :])
                self._file_line_count = len(existing)
            except OSError:
                pass

    def _write_lines_locked(self, lines: list[str]) -> None:
        if self._file_path is None:
            return
        self._file_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._file_path.with_name(self._file_path.name + ".tmp")
        payload = "\n".join(lines)
        if payload:
            payload += "\n"
        tmp.write_text(payload, encoding="utf-8")
        os.replace(tmp, self._file_path)

    def _trim_file_locked(self) -> None:
        """Keep the on-disk log bounded; trim to half the limit to amortize rewrites."""
        keep = max(1, self._max_lines // 2)
        tail = list(self._lines)[-keep:]
        try:
            self._write_lines_locked(tail)
            self._file_line_count = len(tail)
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
                    self._file_line_count += 1
                    if self._file_line_count > self._max_lines:
                        self._trim_file_locked()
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
                    self._file_line_count = 0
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


class ChildSessionDetailsDialog(QDialog):
    """Live details dialog for one background child session (limited to that child's own log)."""

    def __init__(self, child_manager: Any, session_id: str, parent: QWidget | None = None):
        super().__init__(parent)
        self.child_manager = child_manager
        self.session_id = str(session_id or "").strip()
        self._last_summary = ""
        self._last_prompt = ""
        self._last_log = ""
        self._context_action_busy = False
        self._context_action_result: dict[str, str] | None = None
        self.setWindowTitle(tr("MyDive — сессия {}").format(self.session_id))
        self.setWindowFlags(
            self.windowFlags()
            | Qt.WindowType.WindowMinimizeButtonHint
            | Qt.WindowType.WindowSystemMenuHint
        )
        self.resize(840, 700)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        self._summary_label = QLabel(self)
        self._summary_label.setWordWrap(True)
        self._summary_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self._summary_label)

        self._context_label = QLabel(self)
        self._context_label.setWordWrap(True)
        layout.addWidget(self._context_label)
        self._context_bar = QProgressBar(self)
        self._context_bar.setRange(0, 100)
        self._context_bar.setTextVisible(False)
        layout.addWidget(self._context_bar)

        layout.addWidget(QLabel("Промпт сессии:", self))
        self._prompt_view = QPlainTextEdit(self)
        self._prompt_view.setReadOnly(True)
        self._prompt_view.setMinimumHeight(100)
        layout.addWidget(self._prompt_view, 1)

        layout.addWidget(QLabel("Журнал сессии:", self))
        self._log_view = QPlainTextEdit(self)
        self._log_view.setReadOnly(True)
        self._log_view.setMaximumBlockCount(2000)
        self._log_view.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self._log_view.setFont(QFont("Consolas", 9))
        layout.addWidget(self._log_view, 2)

        self._context_status_label = QLabel("", self)
        self._context_status_label.setWordWrap(True)
        self._context_status_label.setStyleSheet("color: #555;")
        layout.addWidget(self._context_status_label)

        buttons = QHBoxLayout()
        self._compact_button = QPushButton("Сжать контекст", self)
        self._clear_button = QPushButton("Очистить контекст", self)
        refresh_button = QPushButton("Обновить", self)
        close_button = QPushButton("Закрыть", self)
        self._compact_button.setToolTip(
            "Суммировать историю этой дочерней сессии независимо от основной сессии."
        )
        self._clear_button.setToolTip(
            "Очистить историю и контекст этой дочерней сессии независимо от основной сессии."
        )
        self._compact_button.clicked.connect(lambda: self._guarded_context_action("compact"))
        self._clear_button.clicked.connect(lambda: self._guarded_context_action("clear"))
        refresh_button.clicked.connect(lambda: self._guarded_refresh())
        close_button.clicked.connect(self.close)
        buttons.addWidget(self._compact_button)
        buttons.addWidget(self._clear_button)
        buttons.addWidget(refresh_button)
        buttons.addStretch(1)
        buttons.addWidget(close_button)
        layout.addLayout(buttons)

        localize_widget_tree(self)
        self._timer = QTimer(self)
        self._timer.setInterval(700)
        self._timer.timeout.connect(lambda: self._guarded_refresh())
        self._timer.start()
        self.refresh()

    @staticmethod
    def _guarded_refresh_bound(dialog: "ChildSessionDetailsDialog"):
        def wrapper(*_args, **_kwargs):
            try:
                dialog.refresh()
            except Exception:  # noqa: BLE001 - Qt slots must never raise
                write_crash_log("[child details] " + traceback.format_exc())

        return wrapper

    def _guarded_refresh(self) -> None:
        try:
            self.refresh()
        except Exception:  # noqa: BLE001 - Qt slots must never raise
            write_crash_log("[child details] " + traceback.format_exc())

    def _guarded_context_action(self, action: str) -> None:
        try:
            self._request_context_action(action)
        except Exception:  # noqa: BLE001 - Qt slots must never raise
            write_crash_log("[child details] " + traceback.format_exc())

    def _request_context_action(self, action: str) -> None:
        if self.child_manager is None or self._context_action_busy:
            return
        method_name = "compact_session_context" if action == "compact" else "clear_session_context"
        method = getattr(self.child_manager, method_name, None)
        if not callable(method):
            self._context_status_label.setText(tr("Действие недоступно."))
            return
        self._context_action_busy = True
        self._compact_button.setEnabled(False)
        self._clear_button.setEnabled(False)
        self._context_status_label.setText(tr("Выполняю…"))

        def worker() -> None:
            try:
                message = str(method(self.session_id) or "")
                self._context_action_result = {"message": message, "error": ""}
            except Exception as exc:  # noqa: BLE001
                self._context_action_result = {
                    "message": "",
                    "error": f"{type(exc).__name__}: {exc}",
                }

        threading.Thread(
            target=worker, daemon=True, name="mydive-child-context-action"
        ).start()

    def refresh(self) -> None:
        payload = self._context_action_result
        if payload is not None:
            self._context_action_result = None
            self._context_action_busy = False
            self._compact_button.setEnabled(True)
            self._clear_button.setEnabled(True)
            text = str(payload.get("message") or payload.get("error") or "")
            if text:
                self._context_status_label.setText(text)
        if self.child_manager is None:
            self._summary_label.setText(tr("Менеджер дочерних сессий недоступен."))
            return
        details_method = getattr(self.child_manager, "get_session_details", None)
        try:
            info = (
                details_method(self.session_id)
                if callable(details_method)
                else self.child_manager.get_session(self.session_id)
            )
        except Exception as exc:  # noqa: BLE001
            self._summary_label.setText(tr("Сессия {}: {}").format(self.session_id, exc))
            return
        name = str(info.get("name") or info.get("session_id") or self.session_id)
        state = str(info.get("state") or "unknown")
        role = tr(str(info.get("role") or "общая"))
        tools = ", ".join(str(x) for x in (info.get("allowed_tools") or [])) or "—"
        current_tool = str(info.get("current_tool") or "").strip() or "—"
        messages = info.get("messages")
        task_count = info.get("task_count")
        context = info.get("context") if isinstance(info.get("context"), dict) else {}
        used_tokens = int(info.get("used_tokens", context.get("used_tokens", 0)) or 0)
        limit_tokens = int(info.get("limit_tokens", context.get("limit_tokens", 0)) or 0)
        ratio = float(info.get("context_ratio", context.get("ratio", 0.0)) or 0.0)
        percent = info.get("context_percent", context.get("percent"))
        if percent is None:
            percent = round(max(0.0, min(1.0, ratio)) * 100.0, 1)
        compacted = bool(info.get("compacted", context.get("compacted", False)))
        self._context_label.setText(
            tr("Контекст сессии: {}% ({} / {} токенов)").format(
                round(float(percent)), used_tokens, limit_tokens
            )
            + (tr(" (сжата)") if compacted else "")
        )
        self._context_bar.setValue(int(round(max(0.0, min(1.0, ratio)) * 100.0)))
        summary_lines = [
            tr("ID: {}   Имя: {}   Роль: {}").format(self.session_id, name, role),
            tr("Состояние: {}   Сейчас: {}   Задач выполнено: {}   Сообщений: {}").format(
                state, current_tool, task_count, messages
            ),
            tr("Инструменты: {}").format(tools),
        ]
        if info.get("last_error"):
            summary_lines.append(tr("Ошибка: {}").format(info.get("last_error")))
        if info.get("last_result") and state != "running":
            result_text = " ".join(str(info.get("last_result") or "").split())
            summary_lines.append(tr("Результат: {}").format(result_text[:1000]))
        summary = "\n".join(summary_lines)
        if summary != self._last_summary:
            self._summary_label.setText(summary)
            self._last_summary = summary

        prompt = str(
            info.get("prompt")
            or info.get("current_prompt")
            or info.get("current_task")
            or info.get("last_prompt")
            or info.get("last_task")
            or ""
        ).strip()
        if not prompt:
            prompt = tr("(промпт пока не сформирован)")
        if prompt != self._last_prompt:
            self._prompt_view.setPlainText(prompt)
            self._last_prompt = prompt

        log_lines = info.get("log")
        if not isinstance(log_lines, list):
            get_log = getattr(self.child_manager, "get_session_log", None)
            log_lines = get_log(self.session_id) if callable(get_log) else []
        log_text = "\n".join(str(x) for x in log_lines)
        if log_text != self._last_log:
            self._log_view.setPlainText(log_text)
            self._last_log = log_text
            bar = self._log_view.verticalScrollBar()
            if bar is not None:
                bar.setValue(bar.maximum())

    def closeEvent(self, event) -> None:  # noqa: N802 - Qt API
        try:
            self._timer.stop()
        except Exception:  # noqa: BLE001
            pass
        super().closeEvent(event)


class LogWindow(QDialog):
    """Non-modal window with live state, terminal log and active child sessions tabs."""

    clear_context_requested = Signal()
    compact_context_requested = Signal()
    text_command_requested = Signal(str)

    def __init__(
        self,
        activity: ActivityLog,
        parent: QWidget | None = None,
        *,
        child_manager: Any = None,
        config: Any = None,
        config_path: Any = None,
    ):
        super().__init__(parent)
        self.activity = activity
        self.child_manager = child_manager
        self.cfg = config
        self.config_path = config_path
        self._automation_store: Any = None
        if self.cfg is not None:
            from ..automation import AutomationStore

            self._automation_store = AutomationStore(
                self.cfg.resolve_path(self.cfg.get("automation.path", ".mydive/automations.json"))
            )
        self._details_dialog: ChildSessionDetailsDialog | None = None
        self._wake_phrase = "Алиса"
        self._state = "waiting_wake"
        self._detail = ""
        self.setWindowTitle("MyDive — активность и журнал")
        self.setWindowFlags(
            self.windowFlags()
            | Qt.WindowType.WindowMinimizeButtonHint
            | Qt.WindowType.WindowSystemMenuHint
        )
        self.resize(820, 560)

        layout = QVBoxLayout(self)
        self.tabs = QTabWidget(self)
        layout.addWidget(self.tabs)

        command_row = QHBoxLayout()
        self._command_edit = QLineEdit(self)
        self._command_edit.setPlaceholderText(
            "Введите команду текстом, если микрофон недоступен…"
        )
        self._command_edit.setClearButtonEnabled(True)
        self._say_button = QPushButton("Сказать", self)
        self._say_button.setToolTip(
            "Отправить команду текстом как голосовую — работает, даже если микрофон недоступен."
        )
        command_row.addWidget(self._command_edit, 1)
        command_row.addWidget(self._say_button)
        layout.addLayout(command_row)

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
        self._path_label = QLabel(tr("Файлы логов: {}").format(self.activity.log_dir()), log_tab)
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

        self._build_sessions_tab()
        self._build_automation_tab()

        for line in activity.lines():
            self._log_view.appendPlainText(line)
        activity.line_added.connect(self._append_line)
        clear_button.clicked.connect(self._guarded(self._clear))
        copy_button.clicked.connect(self._guarded(self._copy))
        folder_button.clicked.connect(self._guarded(self._open_folder))
        self._clear_context_button.clicked.connect(self._guarded(self._clear_context))
        self._compact_context_button.clicked.connect(self._guarded(self._compact_context))
        self._say_button.clicked.connect(self._guarded(self._send_text_command))
        self._command_edit.returnPressed.connect(self._guarded(self._send_text_command))
        localize_widget_tree(self)

    def _build_sessions_tab(self) -> None:
        sessions_tab = QWidget(self)
        layout = QVBoxLayout(sessions_tab)
        layout.setContentsMargins(10, 10, 10, 10)
        hint = QLabel(
            "Фоновые дочерние сессии, которые основная сессия запускает для долгих или параллельных задач. "
            "Свободные сессии переиспользуются для похожих задач (та же роль и набор инструментов). "
            "Двойной щелчок по строке или кнопка «Подробнее» открывает промпт, состояние и последние сообщения. "
            "Здесь их можно остановить, удалить или посмотреть результат.",
            sessions_tab,
        )
        hint.setWordWrap(True)
        hint.setStyleSheet("color: #555;")
        layout.addWidget(hint)
        self._sessions_table = QTableWidget(0, 8, sessions_tab)
        self._sessions_table.setHorizontalHeaderLabels(
            ["ID", "Имя", "Роль", "Статус", "Контекст", "Инструменты", "Задача", "Результат"]
        )
        self._sessions_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._sessions_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self._sessions_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._sessions_table.cellDoubleClicked.connect(
            lambda _row, _col: self._guarded(self._open_selected_session_details)()
        )
        header = self._sessions_table.horizontalHeader()
        for column in range(5):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(5, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(6, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(7, QHeaderView.ResizeMode.Stretch)
        layout.addWidget(self._sessions_table, 1)
        buttons = QHBoxLayout()
        self._sessions_refresh_button = QPushButton("Обновить", sessions_tab)
        self._sessions_details_button = QPushButton("Подробнее", sessions_tab)
        self._sessions_stop_button = QPushButton("Остановить", sessions_tab)
        self._sessions_delete_button = QPushButton("Удалить", sessions_tab)
        self._sessions_clear_button = QPushButton("Удалить свободные", sessions_tab)
        self._sessions_refresh_button.clicked.connect(self._guarded(self._refresh_sessions))
        self._sessions_details_button.clicked.connect(self._guarded(self._open_selected_session_details))
        self._sessions_stop_button.clicked.connect(self._guarded(self._stop_selected_session))
        self._sessions_delete_button.clicked.connect(self._guarded(self._delete_selected_session))
        self._sessions_clear_button.clicked.connect(self._guarded(self._clear_idle_sessions))
        for button in (
            self._sessions_refresh_button,
            self._sessions_details_button,
            self._sessions_stop_button,
            self._sessions_delete_button,
            self._sessions_clear_button,
        ):
            buttons.addWidget(button)
        buttons.addStretch(1)
        layout.addLayout(buttons)
        self._sessions_status_label = QLabel(sessions_tab)
        self._sessions_status_label.setWordWrap(True)
        self._sessions_status_label.setStyleSheet("color: #555;")
        layout.addWidget(self._sessions_status_label)
        if self.child_manager is None:
            self._sessions_status_label.setText(
                "Управление дочерними сессиями доступно в запущенном приложении MyDive."
            )
        else:
            self._sessions_timer = QTimer(self)
            self._sessions_timer.setInterval(800)
            self._sessions_timer.timeout.connect(self._guarded(self._refresh_sessions))
            self._sessions_timer.start()
            self._refresh_sessions()
        self.tabs.addTab(sessions_tab, "Активные сессии")

    def _build_automation_tab(self) -> None:
        tab = QWidget(self)
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(10, 10, 10, 10)
        hint = QLabel(
            "Запланированные задачи выполняются автоматически (один раз, ежедневно или каждые N минут). "
            "Их также можно создавать и менять голосом. Изменения сохраняются сразу.",
            tab,
        )
        hint.setWordWrap(True)
        hint.setStyleSheet("color: #555;")
        layout.addWidget(hint)
        self._automation_table = QTableWidget(0, 6, tab)
        self._automation_table.setHorizontalHeaderLabels(
            ["Название", "Расписание", "Следующий запуск", "Голос", "Вкл", "Сессия"]
        )
        self._automation_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._automation_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self._automation_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._automation_table.setMinimumHeight(180)
        header = self._automation_table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for column in range(1, 6):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        layout.addWidget(self._automation_table, 1)
        buttons = QHBoxLayout()
        self._automation_add_btn = QPushButton("Добавить…", tab)
        self._automation_edit_btn = QPushButton("Изменить…", tab)
        self._automation_delete_btn = QPushButton("Удалить", tab)
        self._automation_toggle_btn = QPushButton("Вкл/Выкл", tab)
        self._automation_refresh_btn = QPushButton("Обновить", tab)
        self._automation_stop_btn = QPushButton("Остановить выполнение", tab)
        self._automation_reset_btn = QPushButton("Сбросить сессию", tab)
        self._automation_compact_btn = QPushButton("Сжать сессию", tab)
        self._automation_add_btn.clicked.connect(self._guarded(self._add_automation))
        self._automation_edit_btn.clicked.connect(self._guarded(self._edit_automation))
        self._automation_delete_btn.clicked.connect(self._guarded(self._delete_automation))
        self._automation_toggle_btn.clicked.connect(self._guarded(self._toggle_automation))
        self._automation_refresh_btn.clicked.connect(self._guarded(self._refresh_automations))
        self._automation_stop_btn.clicked.connect(self._guarded(self._stop_active_automation))
        self._automation_reset_btn.clicked.connect(self._guarded(self._reset_automation_session))
        self._automation_compact_btn.clicked.connect(self._guarded(self._compact_automation_session))
        automation_buttons = (
            self._automation_add_btn,
            self._automation_edit_btn,
            self._automation_delete_btn,
            self._automation_toggle_btn,
            self._automation_refresh_btn,
            self._automation_stop_btn,
            self._automation_reset_btn,
            self._automation_compact_btn,
        )
        if self._automation_store is None:
            for button in automation_buttons:
                button.setEnabled(False)
        for button in automation_buttons:
            buttons.addWidget(button)
        buttons.addStretch(1)
        layout.addLayout(buttons)
        self._automation_status_label = QLabel(tab)
        self._automation_status_label.setWordWrap(True)
        self._automation_status_label.setStyleSheet("color: #555;")
        layout.addWidget(self._automation_status_label)
        if self._automation_store is None:
            self._automation_status_label.setText(
                "Управление автоматизациями доступно в запущенном приложении MyDive."
            )
        self._automation_session_result: dict[str, Any] | None = None
        self._automation_compact_busy = False
        self._automation_timer = QTimer(self)
        self._automation_timer.setInterval(400)
        self._automation_timer.timeout.connect(self._guarded(self._update_automation_session_result))
        if self._automation_store is not None:
            self._automation_timer.start()
        self.tabs.addTab(tab, "Автоматизация")
        if self._automation_store is not None:
            self._refresh_automations()

    def set_config(self, config: Any, config_path: Any = None) -> None:
        """Update config used by the automation tab after settings are saved."""
        self.cfg = config
        if config_path is not None:
            self.config_path = config_path
        if self.cfg is None:
            return
        from ..automation import AutomationStore

        self._automation_store = AutomationStore(
            self.cfg.resolve_path(self.cfg.get("automation.path", ".mydive/automations.json"))
        )
        for button in (
            self._automation_add_btn,
            self._automation_edit_btn,
            self._automation_delete_btn,
            self._automation_toggle_btn,
            self._automation_refresh_btn,
            self._automation_stop_btn,
            self._automation_reset_btn,
            self._automation_compact_btn,
        ):
            button.setEnabled(True)
        if not self._automation_timer.isActive():
            self._automation_timer.start()
        self._refresh_automations()

    def _refresh_automations(self) -> None:
        if self._automation_store is None or self.cfg is None:
            return
        try:
            tasks = self._automation_store.load()
        except Exception:  # noqa: BLE001
            tasks = []
        table = self._automation_table
        table.setRowCount(len(tasks))
        from ..automation import automation_session_info, list_active_automation_runs

        window_tokens = int(self.cfg.get("llm.context_window_tokens", 1000000) or 1000000)
        ratio = float(self.cfg.get("automation.compact_at_ratio", 0.7) or 0.7)
        active_ids = {item.get("task_id") for item in list_active_automation_runs(self.cfg.root)}
        for row, task in enumerate(tasks):
            if not bool(getattr(task, "persist_session", True)):
                session_text = tr("не сохраняется")
            else:
                info = automation_session_info(
                    self.cfg.root,
                    task.id,
                    context_window_tokens=window_tokens,
                    compact_at_ratio=ratio,
                )
                if not info.get("exists"):
                    session_text = tr("нет")
                elif info.get("error"):
                    session_text = tr("ошибка")
                else:
                    session_text = tr("{} сообщ., {}%").format(
                        info.get("messages", 0), info.get("percent", 0)
                    )
                    if info.get("has_summary"):
                        session_text += tr(" (сжата)")
            if task.id in active_ids:
                session_text = tr("ВЫПОЛНЯЕТСЯ; ") + session_text
            values = [
                task.title,
                self._describe_automation_schedule(task),
                self._describe_automation_next(task),
                tr("да") if task.speak else tr("нет"),
                tr("да") if task.enabled else tr("нет"),
                session_text,
            ]
            for col, value in enumerate(values):
                item = QTableWidgetItem(value)
                if col == 0:
                    item.setData(Qt.ItemDataRole.UserRole, task.id)
                table.setItem(row, col, item)

    @staticmethod
    def _describe_automation_schedule(task: Any) -> str:
        from ..automation import describe_schedule

        return describe_schedule(task)

    @staticmethod
    def _describe_automation_next(task: Any) -> str:
        from ..automation import describe_next

        return describe_next(task)

    def _selected_automation_id(self) -> str | None:
        table = getattr(self, "_automation_table", None)
        if table is None:
            return None
        row = table.currentRow()
        if row < 0:
            return None
        item = table.item(row, 0)
        if item is None:
            return None
        value = item.data(Qt.ItemDataRole.UserRole)
        return str(value) if value else None

    def _require_automation_store(self) -> Any | None:
        if self._automation_store is None:
            if getattr(self, "_automation_status_label", None) is not None:
                self._automation_status_label.setText(
                    tr("Управление автоматизациями доступно в запущенном приложении MyDive.")
                )
            return None
        return self._automation_store

    def _add_automation(self) -> None:
        store = self._require_automation_store()
        if store is None:
            return
        try:
            from ..automation import AutomationTask

            dialog = AutomationEditDialog(self, None, title=tr("Новая автоматизация"))
            if dialog.exec() == QDialog.DialogCode.Accepted:
                data = dialog.collect()
                task = AutomationTask(id="", **{**data, "enabled": True})
                store.add(task)
                self._refresh_automations()
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(
                self, tr("Автоматизация"), tr("Не удалось добавить задачу:\n{}").format(exc)
            )

    def _edit_automation(self) -> None:
        store = self._require_automation_store()
        if store is None:
            return
        task_id = self._selected_automation_id()
        if not task_id:
            QMessageBox.information(self, tr("Автоматизация"), tr("Выберите задачу в таблице."))
            return
        try:
            task = next((t for t in store.load() if t.id == task_id), None)
            if task is None:
                return
            dialog = AutomationEditDialog(self, task, title=tr("Изменение автоматизации"))
            if dialog.exec() == QDialog.DialogCode.Accepted:
                store.update(task_id, dialog.collect())
                self._refresh_automations()
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(
                self, tr("Автоматизация"), tr("Не удалось изменить задачу:\n{}").format(exc)
            )

    def _delete_automation(self) -> None:
        store = self._require_automation_store()
        if store is None:
            return
        task_id = self._selected_automation_id()
        if not task_id:
            QMessageBox.information(self, tr("Автоматизация"), tr("Выберите задачу в таблице."))
            return
        try:
            if (
                QMessageBox.question(
                    self,
                    tr("Автоматизация"),
                    tr("Удалить выбранную задачу?"),
                )
                != QMessageBox.StandardButton.Yes
            ):
                return
            store.delete(task_id)
            self._refresh_automations()
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(
                self, tr("Автоматизация"), tr("Не удалось удалить задачу:\n{}").format(exc)
            )

    def _toggle_automation(self) -> None:
        store = self._require_automation_store()
        if store is None:
            return
        task_id = self._selected_automation_id()
        if not task_id:
            QMessageBox.information(self, tr("Автоматизация"), tr("Выберите задачу в таблице."))
            return
        try:
            task = next((t for t in store.load() if t.id == task_id), None)
            if task is None:
                return
            store.set_enabled(task_id, not task.enabled)
            self._refresh_automations()
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(
                self, tr("Автоматизация"), tr("Не удалось переключить задачу:\n{}").format(exc)
            )

    def _stop_active_automation(self) -> None:
        store = self._require_automation_store()
        if store is None:
            return
        task_id = self._selected_automation_id()
        if not task_id:
            QMessageBox.information(self, tr("Автоматизация"), tr("Выберите задачу в таблице."))
            return
        from ..automation import cancel_automation_run

        if self.cfg is not None and cancel_automation_run(self.cfg.root, task_id):
            self._automation_status_label.setText(
                tr("Запрошена остановка активного выполнения задачи {}.").format(task_id)
            )
        else:
            self._automation_status_label.setText(
                tr("Задача {} сейчас не выполняется.").format(task_id)
            )
        self._refresh_automations()

    def _reset_automation_session(self) -> None:
        store = self._require_automation_store()
        if store is None:
            return
        task_id = self._selected_automation_id()
        if not task_id:
            QMessageBox.information(self, tr("Автоматизация"), tr("Выберите задачу в таблице."))
            return
        try:
            from ..automation import reset_automation_session

            removed = reset_automation_session(self.cfg.root, task_id)
            self._automation_status_label.setText(
                tr("Сессия автоматизации {} сброшена.").format(task_id)
                if removed
                else tr("У задачи {} нет сохранённой сессии.").format(task_id)
            )
            self._refresh_automations()
        except Exception as exc:  # noqa: BLE001
            self._automation_status_label.setText(tr("Ошибка сброса сессии: {}").format(exc))

    def _compact_automation_session(self) -> None:
        store = self._require_automation_store()
        if store is None:
            return
        task_id = self._selected_automation_id()
        if not task_id:
            QMessageBox.information(self, tr("Автоматизация"), tr("Выберите задачу в таблице."))
            return
        if self._automation_compact_busy:
            return
        from ..automation import automation_session_path

        session_path = automation_session_path(self.cfg.root, task_id)
        if not session_path.is_file():
            self._automation_status_label.setText(
                tr("У выбранной автоматизации нет сохранённой сессии для сжатия.")
            )
            return
        self._automation_compact_busy = True
        self._automation_compact_btn.setEnabled(False)
        self._automation_status_label.setText(
            tr("Сжимаю сессию автоматизации {}…").format(task_id)
        )

        def worker() -> None:
            try:
                from ..automation import compact_automation_session
                from ..config import Config

                cfg = (
                    Config.load(self.config_path)
                    if self.config_path is not None and Path(self.config_path).is_file()
                    else self.cfg
                )
                message = compact_automation_session(cfg, task_id)
                self._automation_session_result = {"task_id": task_id, "message": message, "error": ""}
            except Exception as exc:  # noqa: BLE001
                self._automation_session_result = {
                    "task_id": task_id,
                    "message": "",
                    "error": f"{type(exc).__name__}: {exc}",
                }

        threading.Thread(
            target=worker, daemon=True, name="mydive-automation-compact"
        ).start()

    def _update_automation_session_result(self) -> None:
        payload = self._automation_session_result
        if payload is None:
            return
        self._automation_session_result = None
        self._automation_compact_busy = False
        self._automation_compact_btn.setEnabled(True)
        label = getattr(self, "_automation_status_label", None)
        if label is not None:
            if payload.get("error"):
                label.setText(
                    tr("Не удалось сжать сессию: {}").format(payload["error"])
                )
            else:
                label.setText(str(payload.get("message") or tr("Сессия сжата.")))
        self._refresh_automations()

    def closeEvent(self, event) -> None:  # noqa: N802 - Qt API
        try:
            if hasattr(self, "_automation_timer"):
                self._automation_timer.stop()
            if hasattr(self, "_sessions_timer"):
                self._sessions_timer.stop()
        except Exception:  # noqa: BLE001
            pass
        super().closeEvent(event)

    def _selected_session_id(self) -> str:
        table = getattr(self, "_sessions_table", None)
        if table is None:
            return ""
        row = table.currentRow()
        if row < 0:
            return ""
        item = table.item(row, 0)
        return item.text().strip() if item is not None else ""

    def _refresh_sessions(self) -> None:
        table = getattr(self, "_sessions_table", None)
        if table is None or self.child_manager is None:
            return
        try:
            sessions = self.child_manager.list_sessions()
        except Exception as exc:  # noqa: BLE001
            self._sessions_status_label.setText(tr("Не удалось получить список сессий: {}").format(exc))
            return
        selected = self._selected_session_id()
        table.setRowCount(len(sessions))
        selected_row = -1
        for row, info in enumerate(sessions):
            context = info.get("context") if isinstance(info.get("context"), dict) else {}
            used_tokens = int(info.get("used_tokens", context.get("used_tokens", 0)) or 0)
            limit_tokens = int(info.get("limit_tokens", context.get("limit_tokens", 0)) or 0)
            percent = info.get("context_percent", context.get("percent", 0.0)) or 0.0
            context_text = f"{round(float(percent))}%"
            if limit_tokens:
                context_text += f" ({used_tokens}/{limit_tokens})"
            if bool(info.get("compacted", context.get("compacted", False))):
                context_text += tr(" (сжата)")
            values = [
                str(info.get("id") or ""),
                str(info.get("name") or ""),
                tr(str(info.get("role") or "общая")),
                str(info.get("state") or ""),
                context_text,
                ", ".join(info.get("allowed_tools") or []),
                str(info.get("current_task") or info.get("last_task") or ""),
                str(info.get("last_result") or info.get("last_error") or ""),
            ]
            for col, value in enumerate(values):
                item = QTableWidgetItem(value.replace("\n", " ")[:300])
                if col == 0 and value == selected:
                    selected_row = row
                table.setItem(row, col, item)
        if selected_row >= 0:
            table.selectRow(selected_row)
        running = sum(1 for info in sessions if info.get("state") == "running")
        self._sessions_status_label.setText(
            tr("Всего сессий: {}; выполняются сейчас: {}").format(len(sessions), running)
        )

    def _open_selected_session_details(self) -> None:
        if self.child_manager is None:
            return
        sid = self._selected_session_id()
        if not sid:
            self._sessions_status_label.setText(tr("Выберите строку с дочерней сессией."))
            return
        try:
            if self._details_dialog is not None:
                try:
                    self._details_dialog.close()
                except Exception:  # noqa: BLE001
                    pass
            dialog = ChildSessionDetailsDialog(self.child_manager, sid, self)
            dialog.setWindowIcon(self.windowIcon())
            self._details_dialog = dialog
            dialog.show()
            dialog.raise_()
            dialog.activateWindow()
        except Exception as exc:  # noqa: BLE001
            self._session_action_error(exc)

    def _session_action_error(self, exc: Exception) -> None:
        label = getattr(self, "_sessions_status_label", None)
        if label is not None:
            label.setText(tr("Ошибка: {}").format(exc))

    def _stop_selected_session(self) -> None:
        if self.child_manager is None:
            return
        sid = self._selected_session_id()
        if not sid:
            self._sessions_status_label.setText(tr("Выберите строку с дочерней сессией."))
            return
        try:
            self.child_manager.cancel_session(sid)
            self._sessions_status_label.setText(tr("Запрошена остановка сессии {}.").format(sid))
        except Exception as exc:  # noqa: BLE001
            self._session_action_error(exc)
        self._refresh_sessions()

    def _delete_selected_session(self) -> None:
        if self.child_manager is None:
            return
        sid = self._selected_session_id()
        if not sid:
            self._sessions_status_label.setText(tr("Выберите строку с дочерней сессией."))
            return
        try:
            self.child_manager.delete_session(sid)
            self._sessions_status_label.setText(tr("Сессия {} удалена.").format(sid))
        except Exception as exc:  # noqa: BLE001
            self._session_action_error(exc)
        self._refresh_sessions()

    def _clear_idle_sessions(self) -> None:
        if self.child_manager is None:
            return
        try:
            result = self.child_manager.clear_idle()
            self._sessions_status_label.setText(
                tr("Удалено свободных сессий: {}").format(result.get("removed", 0))
            )
        except Exception as exc:  # noqa: BLE001
            self._session_action_error(exc)
        self._refresh_sessions()

    @staticmethod
    def _guarded(fn):
        def wrapper(*_args, **_kwargs):
            try:
                return fn()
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

    def _send_text_command(self) -> None:
        text = str(self._command_edit.text() or "").strip()
        if not text:
            return
        self._command_edit.clear()
        self.text_command_requested.emit(text)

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
        self._context_label.setText(
            tr("{}% ({} / {} токенов)").format(percent, used_tokens, limit_tokens)
        )
        self._context_bar.setValue(percent)
