"""Qt desktop application: system tray icon, on-screen indicator, settings and voice service."""

from __future__ import annotations

import ctypes
import io
import sys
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
from .hotkey import GlobalHotkeyMonitor
from .indicator import IndicatorWindow
from .service import AssistantService
from .settings_dialog import SettingsDialog
from .state import display_text, state_info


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
        self._context_percent = 0
        self.bridge = _Bridge(self)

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

        self._restore_indicator()
        self._apply_state("waiting_wake", "")
        self.indicator.show()
        self.tray.show()
        self._hotkey_monitor: GlobalHotkeyMonitor | None = None
        self._start_hotkey()
        self.service.start()
        if show_settings:
            QTimer.singleShot(300, self.open_settings)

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
        menu.addAction(self.toggle_indicator_action)
        menu.addAction(self.pause_action)
        menu.addSeparator()
        menu.addAction(self.quit_action)
        menu.exec(global_pos)

    # --- state / events -------------------------------------------------
    def _apply_state(self, state: str, detail: str) -> None:
        label = display_text(state, detail)
        icon = self._icon(state)
        self.tray.setIcon(icon)
        self.tray.setToolTip(f"MyDive — {label} | Контекст: {self._context_percent}%")
        self.header_action.setText(f"MyDive — {label}")
        self.indicator.set_state(state, detail)

    def _on_context(self, used_tokens: int, limit_tokens: int, ratio: float) -> None:
        self._context_percent = int(round(max(0.0, min(1.0, ratio)) * 100))
        self.indicator.set_context(ratio)
        self.context_action.setText(
            f"Контекст сессии: {self._context_percent}% ({used_tokens} / {limit_tokens} токенов)"
        )
        label = display_text(self.indicator.state(), self.indicator.detail())
        self.tray.setToolTip(f"MyDive — {label} | Контекст: {self._context_percent}%")

    def _on_compacted(self, message: str) -> None:
        self.tray.showMessage("MyDive — контекст", message, self._icon("waiting_wake"), 6000)

    def _on_state(self, state: str, detail: str) -> None:
        self._apply_state(state, detail)
        if self.pause_action.text() == "Пауза" and state == "paused":
            self.pause_action.setText("Продолжить")
        elif self.pause_action.text() == "Продолжить" and state != "paused":
            self.pause_action.setText("Пауза")

    def _on_transcript(self, text: str) -> None:
        self.tray.setToolTip(f"MyDive — команда: {text[:60]}")

    def _on_answer(self, text: str) -> None:
        # The indicator switches to "speaking" through the voice runtime; keep the answer in tooltip.
        self.tray.setToolTip(f"MyDive — ответ: {text[:60]}")

    def _on_notification(self, text: str) -> None:
        self.tray.showMessage("MyDive", text[:250], self._icon("waiting_wake"), 6000)

    def _on_error(self, text: str) -> None:
        self.tray.showMessage("MyDive — ошибка", text[:300], QSystemTrayIcon.MessageIcon.Warning, 8000)

    def _on_tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in (QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick):
            self.open_settings()

    # --- actions --------------------------------------------------------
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
            self._start_hotkey()
            self.service.restart(self.cfg)
            self.pause_action.setText("Пауза")
            self.tray.showMessage(
                "MyDive",
                "Настройки сохранены. Ассистент перезапущен.",
                self._icon("waiting_wake"),
                3000,
            )

    def toggle_pause(self) -> None:
        paused = self.service.toggle_pause()
        self.pause_action.setText("Продолжить" if paused else "Пауза")
        if paused:
            self._apply_state("paused", "")

    def _set_indicator_visible(self, visible: bool) -> None:
        self.indicator.setVisible(bool(visible))
        self.qsettings.setValue("indicator_visible", bool(visible))

    def _restore_indicator(self) -> None:
        raw_visible = self.qsettings.value("indicator_visible", True)
        visible = raw_visible if isinstance(raw_visible, bool) else str(raw_visible).lower() in {"1", "true", "yes"}
        self.toggle_indicator_action.blockSignals(True)
        self.toggle_indicator_action.setChecked(visible)
        self.toggle_indicator_action.blockSignals(False)
        self.indicator.setVisible(visible)

        pos = self.qsettings.value("indicator_pos", None)
        restored = False
        if isinstance(pos, QPoint) and self.app.screenAt(pos) is not None:
            self.indicator.move(pos)
            restored = True
        if not restored:
            self.indicator.move_to_default_position()

    def _on_indicator_moved(self, x: int, y: int) -> None:
        self.qsettings.setValue("indicator_pos", QPoint(x, y))
        self.qsettings.sync()

    def quit(self) -> None:
        try:
            if self._hotkey_monitor is not None:
                self._hotkey_monitor.stop()
            self.service.stop(timeout=3.0)
        finally:
            self.qsettings.sync()
            self.tray.hide()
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
    return int(app.exec())


def main() -> int:
    return run_desktop()
