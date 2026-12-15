"""Qt desktop application: system tray icon, on-screen indicator, activity log, settings and voice service."""

from __future__ import annotations

import atexit
import ctypes
import functools
import io
import os
import sys
import traceback
from pathlib import Path
from typing import Any

from PySide6.QtCore import QObject, QPoint, QSettings, QTimer, Qt, Signal
from PySide6.QtGui import QAction, QIcon, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QMenu,
    QMessageBox,
    QSystemTrayIcon,
)

from .. import __version__
from ..config import Config
from ..logging_setup import setup_logging
from .activity import (
    ActivityLog,
    LogWindow,
    install_activity_capture,
    install_crash_logging,
    install_qt_message_handler,
    open_folder,
    write_crash_log,
)
from .hotkey import GlobalHotkeyMonitor
from .indicator import (
    DEFAULT_INDICATOR_OPACITY,
    DEFAULT_INDICATOR_WIDTH,
    IndicatorWindow,
)
from .service import AssistantService
from .settings_dialog import SettingsDialog
from .state import display_text, state_info


def _guard_slot(fn):
    """Protect Qt slots/virtual callbacks: log exceptions instead of letting PySide abort the app."""

    @functools.wraps(fn)
    def wrapper(self, *args, **kwargs):
        try:
            return fn(self, *args, **kwargs)
        except Exception:  # noqa: BLE001
            tb = traceback.format_exc()
            try:
                write_crash_log(f"[slot {fn.__name__}] {tb}")
            except Exception:  # noqa: BLE001
                pass
            try:
                activity = getattr(self, "activity", None)
                if activity is not None:
                    activity.add(f"[error] {fn.__name__}: {tb.splitlines()[-1]}")
            except Exception:  # noqa: BLE001
                pass
            return None

    return wrapper


def make_state_icon(color_hex: str) -> QIcon:
    """Draw a round colored tray icon with a white 'M' using Pillow."""
    from PIL import Image, ImageDraw, ImageFont

    size = 64
    image = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    hex_color = color_hex.lstrip("#")
    rgb = tuple(int(hex_color[i : i + 2], 16) for i in (0, 2, 4))
    draw.ellipse((4, 4, size - 5, size - 5), fill=rgb + (255,))
    try:
        font = ImageFont.truetype("arialbd.ttf", 34)
        draw.text((size // 2, size // 2 - 1), "M", font=font, fill=(255, 255, 255, 255), anchor="mm")
    except Exception:  # noqa: BLE001 - fallback font if Arial is unavailable
        try:
            font = ImageFont.load_default(size=30)
            draw.text((size // 2, size // 2), "M", font=font, fill=(255, 255, 255, 255), anchor="mm")
        except Exception:  # noqa: BLE001
            draw.text((20, 16), "M", fill=(255, 255, 255, 255))
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    pixmap = QPixmap()
    pixmap.loadFromData(buffer.getvalue(), "PNG")
    return QIcon(pixmap)


class _Bridge(QObject):
    state_changed = Signal(str, str)
    transcript = Signal(str)
    answer = Signal(str)
    notification = Signal(str)
    error = Signal(str)
    context_changed = Signal(int, int, float)
    compacted = Signal(str)


class DesktopController(QObject):
    def __init__(self, app: QApplication, config_path: Path, show_settings: bool = False):
        super().__init__()
        self.app = app
        self.config_path = Path(config_path)
        self.qsettings = QSettings("MyDive", "MyDive")
        self.cfg = Config.load(self.config_path)
        self._icons: dict[str, QIcon] = {}
        self._dialog: SettingsDialog | None = None
        self._log_window: LogWindow | None = None
        self._context_percent = 0
        self._context_used = 0
        self._context_limit = 0
        self._context_ratio = 0.0
        self._last_transcript = ""
        self._last_answer = ""
        self._last_logged_state: tuple[str, str] | None = None
        self._indicator_enabled = True
        self._indicator_auto_hide = True
        self._indicator_hide_delay_ms = 1200
        self._indicator_fade_ms = 450
        self._wake_phrase = "Алиса"
        self.bridge = _Bridge(self)

        self.activity = ActivityLog(self.cfg.root / "logs" / "activity.log")
        install_activity_capture(self.activity)
        self.activity.add(
            f"[desktop] MyDive {__version__} started (pid={os.getpid()}, config={self.config_path})"
        )

        self.indicator = IndicatorWindow()
        self.tray = QSystemTrayIcon(self)
        self._build_actions()
        self._build_menu()
        self.tray.setContextMenu(self.menu)
        self.tray.activated.connect(self._on_tray_activated)

        self.indicator.customContextMenuRequested.connect(self._show_indicator_menu)
        self.indicator.moved.connect(self._on_indicator_moved)
        self.indicator.settings_requested.connect(self.open_settings)

        self.bridge.state_changed.connect(self._on_state)
        self.bridge.transcript.connect(self._on_transcript)
        self.bridge.answer.connect(self._on_answer)
        self.bridge.notification.connect(self._on_notification)
        self.bridge.error.connect(self._on_error)
        self.bridge.context_changed.connect(self._on_context)
        self.bridge.compacted.connect(self._on_compacted)

        self.service = AssistantService(
            self.cfg,
            on_state=lambda state, detail="": self.bridge.state_changed.emit(state, detail),
            on_transcript=self.bridge.transcript.emit,
            on_answer=self.bridge.answer.emit,
            on_notification=self.bridge.notification.emit,
            on_error=self.bridge.error.emit,
            on_context=lambda info: self.bridge.context_changed.emit(
                int(info.get("used_tokens", 0)),
                int(info.get("limit_tokens", 1)),
                float(info.get("ratio", 0.0)),
            ),
            on_compaction=self.bridge.compacted.emit,
        )

        self._apply_indicator_preferences()
        self._restore_indicator()
        self.tray.show()
        self._hotkey_monitor: GlobalHotkeyMonitor | None = None
        self._start_hotkey()
        self._apply_state("waiting_wake", "", initial=True)
        self.service.start()
        self._heartbeat_timer = QTimer(self)
        self._heartbeat_timer.setInterval(300000)
        self._heartbeat_timer.timeout.connect(self._heartbeat)
        self._heartbeat_timer.start()
        if show_settings:
            QTimer.singleShot(300, self.open_settings)

    @_guard_slot
    def _heartbeat(self) -> None:
        self.activity.add(
            f"[heartbeat] state={self.indicator.state()} context={self._context_percent}% "
            f"service_running={self.service.is_running} log_lines={len(self.activity.lines())}"
        )

    @_guard_slot
    def open_logs_folder(self) -> None:
        open_folder(self.cfg.root / "logs")

    def _start_hotkey(self) -> None:
        if self._hotkey_monitor is not None:
            self._hotkey_monitor.stop()
            self._hotkey_monitor.deleteLater()
            self._hotkey_monitor = None
        spec = str(self.cfg.get("desktop.pause_hotkey", "ctrl+alt+m") or "").strip()
        if not spec:
            return
        try:
            monitor = GlobalHotkeyMonitor(spec, self)
        except ValueError as exc:
            print(f"[desktop] invalid pause_hotkey {spec!r}: {exc}", file=sys.stderr, flush=True)
            return
        monitor.activated.connect(self._on_hotkey)
        monitor.start()
        self._hotkey_monitor = monitor

    @_guard_slot
    def _on_hotkey(self) -> None:
        self.toggle_pause()
        paused = self.service.is_paused
        self.tray.showMessage(
            "MyDive",
            "Пауза" if paused else "Продолжаю слушать",
            self._icon("paused" if paused else "waiting_wake"),
            2000,
        )

    # --- icons / actions / menu ----------------------------------------
    def _icon(self, state: str) -> QIcon:
        color = str(state_info(state)["color"])
        if color not in self._icons:
            self._icons[color] = make_state_icon(color)
        return self._icons[color]

    def _build_actions(self) -> None:
        self.header_action = QAction("MyDive — Жду «Алиса»", self)
        self.header_action.setEnabled(False)
        self.context_action = QAction("Контекст сессии: 0%", self)
        self.context_action.setEnabled(False)

        self.settings_action = QAction("Настройки…", self)
        self.settings_action.triggered.connect(self.open_settings)

        self.log_action = QAction("Журнал…", self)
        self.log_action.triggered.connect(self.open_log)

        self.logs_folder_action = QAction("Открыть папку логов", self)
        self.logs_folder_action.triggered.connect(self.open_logs_folder)

        self.toggle_indicator_action = QAction("Показать индикатор", self)
        self.toggle_indicator_action.setCheckable(True)
        self.toggle_indicator_action.toggled.connect(self._set_indicator_visible)

        self.pause_action = QAction("Пауза", self)
        self.pause_action.triggered.connect(self.toggle_pause)

        self.quit_action = QAction("Выход", self)
        self.quit_action.triggered.connect(self.quit)

    def _build_menu(self) -> None:
        self.menu = QMenu()
        self.menu.addAction(self.header_action)
        self.menu.addAction(self.context_action)
        self.menu.addSeparator()
        self.menu.addAction(self.settings_action)
        self.menu.addAction(self.log_action)
        self.menu.addAction(self.logs_folder_action)
        self.menu.addAction(self.toggle_indicator_action)
        self.menu.addAction(self.pause_action)
        self.menu.addSeparator()
        self.menu.addAction(self.quit_action)

    def _show_indicator_menu(self, global_pos: QPoint) -> None:
        menu = QMenu()
        menu.addAction(self.header_action)
        menu.addAction(self.context_action)
        menu.addSeparator()
        menu.addAction(self.settings_action)
        menu.addAction(self.log_action)
        menu.addAction(self.logs_folder_action)
        menu.addAction(self.toggle_indicator_action)
        menu.addAction(self.pause_action)
        menu.addSeparator()
        menu.addAction(self.quit_action)
        menu.exec(global_pos)

    # --- state / events -------------------------------------------------
    @_guard_slot
    def _apply_state(self, state: str, detail: str, initial: bool = False) -> None:
        label = display_text(state, detail, self._wake_phrase)
        icon = self._icon(state)
        self.tray.setIcon(icon)
        self.tray.setToolTip(f"MyDive — {label} | Контекст: {self._context_percent}%")
        self.header_action.setText(f"MyDive — {label}")
        self.indicator.set_state(state, detail)
        if self._last_logged_state != (state, detail):
            self._last_logged_state = (state, detail)
            self.activity.add(f"[state] {label}")
        if self._log_window is not None:
            self._log_window.set_wake_phrase(self._wake_phrase)
            self._log_window.set_state(state, detail)
        self._sync_indicator(state, initial=initial)

    def _sync_indicator(self, state: str, initial: bool = False) -> None:
        if not self._indicator_enabled:
            self.indicator.hide_now()
            return
        if self._indicator_auto_hide and state == "waiting_wake":
            if initial:
                self.indicator.show_with_fade(160)
                self.indicator.fade_out(self._indicator_hide_delay_ms, self._indicator_fade_ms)
            elif self.indicator.isVisible() or self.indicator.is_fading_out():
                self.indicator.fade_out(self._indicator_hide_delay_ms, self._indicator_fade_ms)
        else:
            self.indicator.cancel_fade()
            self.indicator.show_with_fade()

    @_guard_slot
    def _on_context(self, used_tokens: int, limit_tokens: int, ratio: float) -> None:
        self._context_used = used_tokens
        self._context_limit = limit_tokens
        self._context_ratio = ratio
        self._context_percent = int(round(max(0.0, min(1.0, ratio)) * 100))
        self.indicator.set_context(ratio)
        self.context_action.setText(
            f"Контекст сессии: {self._context_percent}% ({used_tokens} / {limit_tokens} токенов)"
        )
        label = display_text(self.indicator.state(), self.indicator.detail(), self._wake_phrase)
        self.tray.setToolTip(f"MyDive — {label} | Контекст: {self._context_percent}%")
        if self._log_window is not None:
            self._log_window.set_context(used_tokens, limit_tokens, ratio)

    @_guard_slot
    def _on_compacted(self, message: str) -> None:
        self.activity.add(f"[context] {message}")
        self.tray.showMessage("MyDive — контекст", message, self._icon("waiting_wake"), 6000)

    @_guard_slot
    def _on_state(self, state: str, detail: str) -> None:
        self._apply_state(state, detail)
        if self.pause_action.text() == "Пауза" and state == "paused":
            self.pause_action.setText("Продолжить")
        elif self.pause_action.text() == "Продолжить" and state != "paused":
            self.pause_action.setText("Пауза")

    @_guard_slot
    def _on_transcript(self, text: str) -> None:
        self._last_transcript = text
        self.tray.setToolTip(f"MyDive — команда: {text[:60]}")
        if self._log_window is not None:
            self._log_window.set_transcript(text)

    @_guard_slot
    def _on_answer(self, text: str) -> None:
        self._last_answer = text
        self.tray.setToolTip(f"MyDive — ответ: {text[:60]}")
        if self._log_window is not None:
            self._log_window.set_answer(text)

    @_guard_slot
    def _on_notification(self, text: str) -> None:
        self.tray.showMessage("MyDive", text[:250], self._icon("waiting_wake"), 6000)

    @_guard_slot
    def _on_error(self, text: str) -> None:
        self.tray.showMessage("MyDive — ошибка", text[:300], QSystemTrayIcon.MessageIcon.Warning, 8000)

    @_guard_slot
    def _on_tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in (QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick):
            self.open_settings()

    # --- windows / actions ---------------------------------------------
    @_guard_slot
    def open_log(self) -> None:
        if self._log_window is None:
            self._log_window = LogWindow(self.activity)
            self._log_window.setWindowIcon(self._icon(self.indicator.state()))
            self._log_window.set_wake_phrase(self._wake_phrase)
            self._log_window.set_state(self.indicator.state(), self.indicator.detail())
            self._log_window.set_transcript(self._last_transcript)
            self._log_window.set_answer(self._last_answer)
            if self._context_limit:
                self._log_window.set_context(self._context_used, self._context_limit, self._context_ratio)
        self._log_window.show()
        self._log_window.raise_()
        self._log_window.activateWindow()

    @_guard_slot
    def open_settings(self) -> None:
        if self._dialog is not None and self._dialog.isVisible():
            self._dialog.raise_()
            self._dialog.activateWindow()
            return
        self.cfg = Config.load(self.config_path)
        dialog = SettingsDialog(self.cfg, self.config_path)
        dialog.setWindowIcon(self._icon(self.indicator.state()))
        self._dialog = dialog
        try:
            result = dialog.exec()
        finally:
            self._dialog = None
        if result == QDialog.DialogCode.Accepted:
            self.cfg = Config.load(self.config_path)
            self._apply_indicator_preferences()
            self._start_hotkey()
            self.service.restart(self.cfg)
            self.pause_action.setText("Пауза")
            self.tray.showMessage(
                "MyDive",
                "Настройки сохранены. Ассистент перезапущен.",
                self._icon("waiting_wake"),
                3000,
            )

    @_guard_slot
    def toggle_pause(self) -> None:
        paused = self.service.toggle_pause()
        self.pause_action.setText("Продолжить" if paused else "Пауза")
        if paused:
            self._apply_state("paused", "")

    @_guard_slot
    def _apply_indicator_preferences(self) -> None:
        from .state import wake_display_name

        wake_phrase = str(self.cfg.get("wake.vosk.phrase", "алиса") or "алиса")
        self._wake_phrase = wake_display_name(wake_phrase)
        self.indicator.set_wake_phrase(wake_phrase)
        if self._log_window is not None:
            self._log_window.set_wake_phrase(wake_phrase)
        width = int(self.cfg.get("desktop.indicator_width", DEFAULT_INDICATOR_WIDTH))
        opacity = float(self.cfg.get("desktop.indicator_opacity", DEFAULT_INDICATOR_OPACITY))
        self._indicator_auto_hide = bool(self.cfg.get("desktop.indicator_auto_hide", True))
        self._indicator_hide_delay_ms = int(self.cfg.get("desktop.indicator_hide_delay_ms", 1200))
        self._indicator_fade_ms = int(self.cfg.get("desktop.indicator_fade_ms", 450))
        self.indicator.set_pill_width(width)
        self.indicator.set_opacity_level(opacity)
        if self._log_window is not None:
            self._log_window.setWindowIcon(self._icon(self.indicator.state()))
        if hasattr(self, "bound_indicator"):
            self._apply_state(self.indicator.state(), self.indicator.detail())

    @_guard_slot
    def _set_indicator_visible(self, visible: bool) -> None:
        self._indicator_enabled = bool(visible)
        self.qsettings.setValue("indicator_visible", self._indicator_enabled)
        if self._indicator_enabled:
            self.indicator.cancel_fade()
            self.indicator.show_with_fade()
            if self._indicator_auto_hide and self.indicator.state() == "waiting_wake":
                self.indicator.fade_out(self._indicator_hide_delay_ms, self._indicator_fade_ms)
        else:
            self.indicator.hide_now()

    def _restore_indicator(self) -> None:
        raw_visible = self.qsettings.value("indicator_visible", True)
        self._indicator_enabled = (
            raw_visible if isinstance(raw_visible, bool) else str(raw_visible).lower() in {"1", "true", "yes"}
        )
        self.toggle_indicator_action.blockSignals(True)
        self.toggle_indicator_action.setChecked(self._indicator_enabled)
        self.toggle_indicator_action.blockSignals(False)

        pos = self.qsettings.value("indicator_pos", None)
        restored = False
        if isinstance(pos, QPoint) and self.app.screenAt(pos) is not None:
            self.indicator.move(pos)
            restored = True
        if not restored:
            self.indicator.move_to_default_position()
        self.bound_indicator = True

    @_guard_slot
    def _on_indicator_moved(self, x: int, y: int) -> None:
        self.qsettings.setValue("indicator_pos", QPoint(x, y))
        self.qsettings.sync()

    @_guard_slot
    def quit(self) -> None:
        try:
            self.activity.add("[desktop] quit requested")
        except Exception:  # noqa: BLE001
            pass
        try:
            if self._hotkey_monitor is not None:
                self._hotkey_monitor.stop()
            self.service.stop(timeout=3.0)
        finally:
            self.qsettings.sync()
            self.tray.hide()
            if self._log_window is not None:
                self._log_window.close()
            self.indicator.close()
            self.app.quit()


def _ensure_stdio(root: Path) -> None:
    """When launched via pythonw.exe stdio is None; redirect to logs/desktop.log."""
    if sys.stdout is not None and sys.stderr is not None:
        return
    log_dir = root / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    stream = open(log_dir / "desktop.log", "a", encoding="utf-8", buffering=1)
    if sys.stdout is None:
        sys.stdout = stream
    if sys.stderr is None:
        sys.stderr = stream
    setup_logging("INFO")


def _acquire_single_instance() -> Any | None:
    if sys.platform != "win32":
        return object()
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    handle = kernel32.CreateMutexW(None, False, "Local\\MyDiveDesktopSingleton")
    if not handle:
        return object()
    if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
        kernel32.CloseHandle(handle)
        return None
    return handle


def run_desktop(
    cfg: Config | None = None,
    config_path: str | Path | None = None,
    show_settings: bool = False,
) -> int:
    cfg = cfg or Config.load(config_path)
    root = cfg.root
    _ensure_stdio(root)
    log_dir = root / "logs"
    install_crash_logging(log_dir)
    install_qt_message_handler()
    write_crash_log(
        f"MyDive {__version__} starting (frozen={bool(getattr(sys, 'frozen', False))}, pid={os.getpid()})"
    )
    atexit.register(lambda: write_crash_log("process exit (atexit)"))
    app = QApplication.instance() or QApplication(sys.argv[:1])
    app.setApplicationName("MyDive")
    app.setApplicationDisplayName("MyDive")
    app.setQuitOnLastWindowClosed(False)

    mutex = _acquire_single_instance()
    if mutex is None:
        QMessageBox.information(None, "MyDive", "MyDive уже запущен (иконка в системном трее).")
        return 0

    path = Path(config_path).expanduser().resolve() if config_path else (cfg.path or (root / "config.toml"))
    if not path.is_file():
        path = root / "config.toml"

    if not QSystemTrayIcon.isSystemTrayAvailable():
        QMessageBox.warning(None, "MyDive", "Системный трей недоступен, но индикатор будет показан.")

    controller = DesktopController(app, path, show_settings=show_settings)
    controller._mutex = mutex  # type: ignore[attr-defined]  # keep the handle alive
    app.aboutToQuit.connect(lambda: controller.activity.add("[desktop] event loop about to quit"))
    write_crash_log("event loop starting")
    return int(app.exec())


def main() -> int:
    return run_desktop()
