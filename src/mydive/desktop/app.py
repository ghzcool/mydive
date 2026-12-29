"""Qt desktop application: system tray icon, on-screen indicator, activity log, settings and voice service."""

from __future__ import annotations

import atexit
import ctypes
import functools
import io
import os
import sys
import threading
import time
import traceback
from pathlib import Path
from typing import Any

from PySide6.QtCore import QCoreApplication, QObject, QPoint, QSettings, QTimer, Qt, Signal
from PySide6.QtGui import QAction, QIcon, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QMenu,
    QMessageBox,
    QSystemTrayIcon,
)

from .. import __version__
from ..automation import AutomationScheduler, AutomationTask
from ..child_sessions import ChildSessionManager
from ..companion.service import CompanionService
from ..config import Config
from ..i18n import (
    language_name,
    localize_actions,
    localize_widget_tree,
    resolve_ui_language,
    set_language,
    tr,
)
from ..log_files import tail_lines, trim_log_file
from ..logging_setup import setup_logging
from ..media_resources import ensure_media_tools as ensure_portable_media_tools, media_tool_status
from ..resources import DEFAULT_MANIFEST_URL, fetch_manifest, resource_status, sync_resources
from ..updater import (
    UpdateInfo,
    check_for_update,
    download_update,
    installed_exe_path,
    launch_detached_installer,
    stop_sd_server_processes,
)
from .activity import (
    ActivityLog,
    ChildSessionDetailsDialog,
    LogWindow,
    install_activity_capture,
    install_crash_logging,
    install_qt_message_handler,
    open_folder,
    write_crash_log,
)
from .companion_ui import CompanionPairDialog
from .hotkey import GlobalHotkeyMonitor
from .indicator import (
    DEFAULT_INDICATOR_OPACITY,
    DEFAULT_INDICATOR_WIDTH,
    ChildSessionDotsWindow,
    IndicatorWindow,
)
from .overlay import OverlayManager
from .service import AssistantService
from .settings_dialog import SettingsDialog
from .settings_store import save_settings
from .state import child_activity_info, display_text, state_info


def _controller_has_active_child_sessions(controller: Any) -> bool:
    manager = getattr(controller, "child_manager", None)
    if manager is None or not hasattr(manager, "list_active_sessions"):
        return False
    try:
        return bool(manager.list_active_sessions())
    except Exception:  # noqa: BLE001
        return False


def _controller_should_autohide_indicator(controller: Any) -> bool:
    indicator = getattr(controller, "indicator", None)
    state_fn = getattr(indicator, "state", None)
    state = state_fn() if callable(state_fn) else "waiting_wake"
    return bool(
        getattr(controller, "_indicator_enabled", False)
        and getattr(controller, "_indicator_auto_hide", False)
        and not getattr(controller, "_muted", False)
        and state == "waiting_wake"
        and not _controller_has_active_child_sessions(controller)
    )


def _controller_update_indicator_autohide_watch(controller: Any) -> None:
    timer = getattr(controller, "_indicator_autohide_timer", None)
    if timer is None:
        return
    if _controller_should_autohide_indicator(controller):
        if not timer.isActive():
            timer.start()
    else:
        timer.stop()


def _controller_enforce_indicator_autohide(controller: Any) -> None:
    if not _controller_should_autohide_indicator(controller):
        timer = getattr(controller, "_indicator_autohide_timer", None)
        if timer is not None:
            timer.stop()
        return
    indicator = getattr(controller, "indicator", None)
    if indicator is None or not indicator.isVisible() or indicator.is_fading_out():
        return
    indicator.fade_out(
        int(getattr(controller, "_indicator_hide_delay_ms", 1200)),
        int(getattr(controller, "_indicator_fade_ms", 450)),
    )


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
    progress_changed = Signal(object)
    wait_progress_changed = Signal(object)
    mic_level_changed = Signal(object)
    context_action = Signal(str)
    child_state_changed = Signal()
    ready = Signal()
    config_reloaded = Signal()
    update_result = Signal(object)
    update_downloaded = Signal(object)
    resources_result = Signal(object)
    emergency_requested = Signal(str)


class DesktopController(QObject):
    def __init__(self, app: QApplication, config_path: Path, show_settings: bool = False):
        super().__init__()
        self.app = app
        self.config_path = Path(config_path)
        self.qsettings = QSettings("MyDive", "MyDive")
        self.cfg = Config.load(self.config_path)
        self._language = set_language(self.cfg.get("desktop.language", ""))
        self._reopen_settings_tab: str | None = None
        self._icons: dict[str, QIcon] = {}
        self._dialog: SettingsDialog | None = None
        self._log_window: LogWindow | None = None
        self._child_detail_dialogs: dict[str, ChildSessionDetailsDialog] = {}
        self._companion_dialog: CompanionPairDialog | None = None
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
        self._indicator_ready_delay_ms = 1800
        self._muted = False
        self._wake_phrase = "Алиса"
        self._available_update: UpdateInfo | None = None
        self._update_busy = False
        self._resources_busy = False
        self._update_notified_version = ""
        self._automation_scheduler: AutomationScheduler | None = None
        self._automation_locks: dict[str, threading.Lock] = {}
        self._automation_locks_guard = threading.Lock()
        self._child_refresh_lock = threading.Lock()
        self._child_refresh_scheduled = False
        self._child_last_refresh_at = 0.0
        self._child_refresh_timer = QTimer(self)
        self._child_refresh_timer.setSingleShot(True)
        self._child_refresh_timer.timeout.connect(self._flush_child_state_refresh)
        # Enforce auto-hide while idle in waiting_wake, even if the indicator
        # was shown again without a subsequent state transition.
        self._indicator_autohide_timer = QTimer(self)
        self._indicator_autohide_timer.setInterval(200)
        self._indicator_autohide_timer.timeout.connect(self._enforce_indicator_autohide)
        self.bridge = _Bridge(self)

        self.activity = ActivityLog(self.cfg.root / "logs" / "activity.log")
        install_activity_capture(self.activity)
        self.activity.add(
            f"[desktop] MyDive {__version__} started (pid={os.getpid()}, config={self.config_path})"
        )
        self._browser_bridge = None
        try:
            from ..tools.browser_bridge import start_browser_bridge

            self._browser_bridge = start_browser_bridge(
                int(self.cfg.get("tools.browser.bridge_port", 39217))
            )
            self.activity.add(
                f"[browser-bridge] listening on 127.0.0.1:{self._browser_bridge.port}"
            )
        except Exception as exc:  # noqa: BLE001 - bridge is optional; tool can report details
            self.activity.add(f"[browser-bridge] not started: {exc}")

        self.overlay = OverlayManager(
            root=self.cfg.root,
            on_change=self.activity.add,
            persist=True,
        )
        from ..mcp import MCPManager

        self.mcp_manager = MCPManager(self.cfg, on_log=self.activity.add)
        self.web_server = None
        try:
            from ..webui import DEFAULT_WEBUI_PORT, get_webui_server

            self.web_server = get_webui_server(
                self.cfg.root,
                port=int(self.cfg.get("tools.webui.port", DEFAULT_WEBUI_PORT) or DEFAULT_WEBUI_PORT),
            )
            self.activity.add(f"[webui] local pages server listening on {self.web_server.base_url}")
        except Exception as exc:  # noqa: BLE001 - web pages are optional
            self.activity.add(f"[webui] server not started: {exc}")
        self.indicator = IndicatorWindow()
        self.child_dots = ChildSessionDotsWindow()
        self.tray = QSystemTrayIcon(self)
        self._build_actions()
        self._build_menu()
        self.tray.setContextMenu(self.menu)
        self.tray.activated.connect(self._on_tray_activated)

        self.indicator.customContextMenuRequested.connect(self._show_indicator_menu)
        self.indicator.moved.connect(self._on_indicator_moved)
        self.indicator.settings_requested.connect(self.open_settings)
        self.indicator.stop_requested.connect(self.stop_current_task)
        self.indicator.log_requested.connect(self.open_log)
        self.indicator.mute_requested.connect(self.toggle_mute)
        self.indicator.geometry_changed.connect(self._position_child_dots)
        self.child_dots.session_selected.connect(self.open_child_session_details)

        self.bridge.state_changed.connect(self._on_state)
        self.bridge.transcript.connect(self._on_transcript)
        self.bridge.answer.connect(self._on_answer)
        self.bridge.notification.connect(self._on_notification)
        self.bridge.error.connect(self._on_error)
        self.bridge.context_changed.connect(self._on_context)
        self.bridge.compacted.connect(self._on_compacted)
        self.bridge.progress_changed.connect(self._on_progress)
        self.bridge.wait_progress_changed.connect(self._on_wait_progress)
        self.bridge.mic_level_changed.connect(self._on_mic_level)
        self.bridge.context_action.connect(self._on_context_action)
        self.bridge.child_state_changed.connect(self._on_child_state_changed)
        self.bridge.ready.connect(self._on_ready_to_listen)
        self.bridge.config_reloaded.connect(self._on_config_reloaded)
        self.bridge.update_result.connect(self._on_update_result)
        self.bridge.update_downloaded.connect(self._on_update_downloaded)
        self.bridge.resources_result.connect(self._on_resources_result)
        self.bridge.emergency_requested.connect(self._on_emergency_requested)

        self.child_manager = ChildSessionManager(
            self.cfg,
            overlay=self.overlay,
            mcp_manager=self.mcp_manager,
            on_report=self._on_child_session_report,
            on_log=self.activity.add,
            on_state_changed=self._notify_child_state_changed,
        )
        self._clipboard_monitor = None
        try:
            from ..clipboard_history import ClipboardHistory, ClipboardMonitor

            clipboard_history = ClipboardHistory(self.cfg.root / ".mydive" / "clipboard_history.json")
            self._clipboard_monitor = ClipboardMonitor(clipboard_history).start()
        except Exception as exc:  # noqa: BLE001 - clipboard history is optional
            self.activity.add(f"[clipboard] monitor not started: {exc}")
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
            on_progress=lambda info: self.bridge.progress_changed.emit(info),
            on_wait_progress=lambda value: self.bridge.wait_progress_changed.emit(value),
            on_mic_level=lambda value: self.bridge.mic_level_changed.emit(value),
            on_context_action=self.bridge.context_action.emit,
            on_ready=self.bridge.ready.emit,
            on_speech_event=self._on_voice_speech_event,
            overlay=self.overlay,
            child_manager=self.child_manager,
            webui_server=self.web_server,
            mcp_manager=self.mcp_manager,
            on_emergency=lambda action: self.bridge.emergency_requested.emit(action),
            on_config_reloaded=self.bridge.config_reloaded.emit,
        )
        self._companion_config_sig = self._companion_config_signature(self.cfg)
        self.companion = CompanionService(
            self.cfg,
            callbacks={
                "command": self._companion_submit_command,
                "voice": self._companion_transcribe_voice,
                "cancel": self._companion_cancel,
                "pause": self.service.pause,
                "resume": self.service.resume,
                "toggle_pause": self.service.toggle_pause,
                "clear_context": self.service.clear_context,
                "compact_context": self.service.compact_context,
                "log": self.activity.add,
            },
            on_log=self.activity.add,
        )

        self._migrate_legacy_indicator_visibility()
        self._apply_indicator_preferences()
        self._restore_indicator()
        self.tray.show()
        self._hotkey_monitor: GlobalHotkeyMonitor | None = None
        self._start_hotkey()
        self._apply_state("waiting_wake", "", initial=True)
        self._publish_companion_children()
        self.service.start()
        try:
            self.companion.start()
        except Exception as exc:  # noqa: BLE001 - companion is optional
            self.activity.add(f"[companion] start failed: {exc}")
        try:
            from ..sync import schedule_startup_sync

            schedule_startup_sync(self.cfg, on_log=self.activity.add)
        except Exception:  # noqa: BLE001
            pass
        self._quitting = False
        self._service_watchdog = QTimer(self)
        self._service_watchdog.setInterval(2000)
        self._service_watchdog.timeout.connect(self._check_service_alive)
        self._service_watchdog.start()
        self._sync_timer = QTimer(self)
        self._sync_timer.timeout.connect(self._run_periodic_sync)
        self._apply_sync_timer()
        self._heartbeat_timer = QTimer(self)
        self._heartbeat_timer.setInterval(300000)
        self._heartbeat_timer.timeout.connect(self._heartbeat)
        self._heartbeat_timer.start()
        self._start_automations()
        if bool(self.cfg.get("updates.auto_check", True)):
            QTimer.singleShot(15000, lambda: self._auto_check_updates())
            check_ms = int(float(self.cfg.get("updates.check_interval_hours", 12)) * 3600 * 1000)
            self._update_timer = QTimer(self)
            self._update_timer.setInterval(max(300000, check_ms))
            self._update_timer.timeout.connect(self._auto_check_updates)
            self._update_timer.start()
        if bool(self.cfg.get("resources.auto_update", True)):
            QTimer.singleShot(5000, lambda: self.update_resources(manual=False))
            res_ms = int(float(self.cfg.get("resources.check_interval_hours", 24)) * 3600 * 1000)
            self._resources_timer = QTimer(self)
            self._resources_timer.setInterval(max(600000, res_ms))
            self._resources_timer.timeout.connect(lambda: self.update_resources(manual=False))
            self._resources_timer.start()
        if show_settings:
            QTimer.singleShot(300, self.open_settings)

    # --- emergency actions ----------------------------------------------
    @_guard_slot
    def _on_emergency_requested(self, action: str) -> None:
        op = str(action or "").strip().lower()
        self.activity.add(f"[emergency] {op} requested")
        if op == "restart":
            self.emergency_restart()
        elif op == "shutdown":
            self.emergency_shutdown()
        else:
            try:
                self.service.request_emergency("stop_all")
            except Exception:  # noqa: BLE001
                pass

    @_guard_slot
    def emergency_shutdown(self) -> None:
        self.activity.add("[emergency] shutting down MyDive")
        self.quit()

    @_guard_slot
    def emergency_restart(self) -> None:
        self.activity.add("[emergency] restarting MyDive")
        try:
            self._launch_self_after_delay()
        except Exception:  # noqa: BLE001
            write_crash_log("[emergency] restart launch failed: " + traceback.format_exc())
        self.quit()

    def _launch_self_after_delay(self, delay_ms: int = 1200) -> None:
        import subprocess

        exe = str(sys.executable)
        args = ""
        if not getattr(sys, "frozen", False):
            args = f'-m mydive desktop --config "{self.config_path}"'
        exe_q = exe.replace("'", "''")
        script = f"Start-Sleep -Milliseconds {int(delay_ms)}; Start-Process -FilePath '{exe_q}'"
        if args:
            args_q = args.replace("'", "''")
            script += f" -ArgumentList '{args_q}'"
        from ..proc import hidden_process_kwargs

        subprocess.Popen(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-WindowStyle", "Hidden", "-Command", script],
            close_fds=True,
            **hidden_process_kwargs(),
        )

    # --- service liveness -----------------------------------------------
    def _check_service_alive(self) -> None:
        if getattr(self, "_quitting", False):
            return
        try:
            if self.service.is_running:
                return
            state = self.indicator.state()
            if state == "error":
                return
            self.activity.add("[desktop] voice service stopped unexpectedly; restarting")
            self._apply_state("waiting_wake", "", initial=False)
            self.service.cfg = self.cfg
            self.service.start()
        except Exception as exc:  # noqa: BLE001
            self.activity.add(f"[desktop] voice service watchdog error: {exc}")

    # --- background sync ------------------------------------------------
    def _apply_sync_timer(self) -> None:
        timer = getattr(self, "_sync_timer", None)
        if timer is None:
            return
        timer.stop()
        active = str(self.cfg.get("sync.active", "local") or "local").strip().lower()
        if active in {"", "local", "none", "folder"}:
            return
        minutes = float(self.cfg.get("sync.interval_minutes", 10) or 10)
        timer.setInterval(max(60000, int(minutes * 60000)))
        timer.start()

    def _run_periodic_sync(self) -> None:
        active = str(self.cfg.get("sync.active", "local") or "local").strip().lower()
        if active in {"", "local", "none", "folder"}:
            return
        try:
            from ..sync import schedule_startup_sync

            schedule_startup_sync(self.cfg, on_log=self.activity.add, force=True)
        except Exception as exc:  # noqa: BLE001
            self.activity.add(f"[sync] periodic sync failed: {exc}")

    # --- child sessions -------------------------------------------------
    def _on_child_session_report(self, text: str, info: Any) -> None:
        try:
            sid = info.get("id") if isinstance(info, dict) else ""
            kind = str(info.get("kind") or "report") if isinstance(info, dict) else "report"
            labels = {
                "report": "reported back to parent session",
                "question": "question waiting for parent reply",
                "confirmation_request": "confirmation request waiting for parent reply",
                "tool_request": "tool request waiting for parent decision",
                "message": "sent message to parent session",
            }
            self.activity.add(f"[child-session] {sid} {labels.get(kind, 'message for parent session')}")
        except Exception:  # noqa: BLE001
            pass
        service = getattr(self, "service", None)
        if service is not None:
            try:
                service.enqueue_parent_event(text)
            except Exception:  # noqa: BLE001
                write_crash_log("[child-session] enqueue parent report failed: " + traceback.format_exc())

    def _has_active_child_sessions(self) -> bool:
        return _controller_has_active_child_sessions(self)

    def _notify_child_state_changed(self) -> None:
        """Coalesce rapid child-session updates from worker threads into one Qt signal."""
        with self._child_refresh_lock:
            if self._child_refresh_scheduled:
                return
            self._child_refresh_scheduled = True
        try:
            self.bridge.child_state_changed.emit()
        except Exception:  # noqa: BLE001
            with self._child_refresh_lock:
                self._child_refresh_scheduled = False

    @_guard_slot
    def _on_child_state_changed(self) -> None:
        elapsed = time.monotonic() - getattr(self, "_child_last_refresh_at", 0.0)
        min_interval = getattr(self, "CHILD_REFRESH_MIN_INTERVAL_S", 0.18)
        delay_ms = int(max(0.0, min_interval - elapsed) * 1000)
        timer = getattr(self, "_child_refresh_timer", None)
        if delay_ms <= 0 or timer is None:
            self._flush_child_state_refresh()
        elif not timer.isActive():
            timer.start(delay_ms)

    @_guard_slot
    def _flush_child_state_refresh(self) -> None:
        with self._child_refresh_lock:
            self._child_refresh_scheduled = False
        self._child_last_refresh_at = time.monotonic()
        self._refresh_child_dots()
        self._publish_companion_children()
        try:
            state = self.indicator.state() if getattr(self, "indicator", None) is not None else "waiting_wake"
            self._sync_indicator(state, initial=False)
        except Exception:  # noqa: BLE001
            pass

    def _refresh_child_dots(self) -> None:
        manager = getattr(self, "child_manager", None)
        sessions: list[dict[str, Any]] = []
        if manager is not None and getattr(self, "_indicator_enabled", True):
            try:
                sessions = [
                    item
                    for item in manager.list_active_sessions()
                    if isinstance(item, dict) and item.get("state") == "running"
                ]
            except Exception:  # noqa: BLE001
                sessions = []
        try:
            self.child_dots.set_sessions(sessions)
            if sessions:
                self._position_child_dots()
        except Exception as exc:  # noqa: BLE001
            self.activity.add(f"[desktop] child dots update failed: {exc}")

    @_guard_slot
    def _position_child_dots(self) -> None:
        dots = getattr(self, "child_dots", None)
        indicator = getattr(self, "indicator", None)
        if dots is None or indicator is None or not dots.isVisible():
            return
        width = dots.width()
        height = dots.height()
        x = indicator.x() + max(0, (indicator.width() - width) // 2)
        y = indicator.y() - height - 2
        screen = self.app.screenAt(indicator.geometry().center()) or self.app.primaryScreen()
        if screen is not None:
            geo = screen.availableGeometry()
            if y < geo.top():
                y = indicator.y() + indicator.height() + 2
            x = max(geo.left(), min(x, geo.right() - width + 1))
            y = max(geo.top(), min(y, geo.bottom() - height + 1))
        target_x, target_y = int(x), int(y)
        if dots.x() != target_x or dots.y() != target_y:
            dots.move(target_x, target_y)

    @_guard_slot
    def open_child_session_details(self, session_id: str) -> None:
        sid = str(session_id or "").strip()
        manager = getattr(self, "child_manager", None)
        if not sid or manager is None:
            return
        existing = self._child_detail_dialogs.get(sid)
        if existing is not None:
            try:
                existing.refresh()
                existing.show()
                existing.raise_()
                existing.activateWindow()
                return
            except Exception:  # noqa: BLE001
                self._child_detail_dialogs.pop(sid, None)
                try:
                    existing.close()
                except Exception:  # noqa: BLE001
                    pass
        dialog = ChildSessionDetailsDialog(manager, sid, None)
        dialog.setWindowIcon(self._icon(self.indicator.state()))
        dialog.finished.connect(lambda *_args, key=sid: self._child_detail_dialogs.pop(key, None))
        self._child_detail_dialogs[sid] = dialog
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()

    # --- resources (models) update, separate from app updates ----------
    @_guard_slot
    def update_resources(self, manual: bool = True) -> None:
        if self._resources_busy:
            if manual:
                QMessageBox.information(
                    None,
                    tr("Ресурсы MyDive"),
                    tr("Проверка/загрузка ресурсов уже выполняется."),
                )
            return
        self._resources_busy = True
        manifest_url = str(self.cfg.get("resources.manifest_url", DEFAULT_MANIFEST_URL) or DEFAULT_MANIFEST_URL)
        root = self.cfg.root
        auto_update = bool(self.cfg.get("resources.auto_update", True))
        self.activity.add(f"[resources] checking manifest {manifest_url}")
        if manual:
            self.resources_action.setEnabled(False)
            self.resources_action.setText(tr("Проверка ресурсов…"))

        def worker() -> None:
            payload: dict[str, Any] = {"manual": manual, "error": "", "status": None, "result": None, "media": None}
            errors: list[str] = []
            result: dict[str, Any] = {
                "downloaded_files": 0,
                "downloaded_bytes": 0,
                "total_files": 0,
                "media_installed": [],
                "media_errors": {},
            }
            try:
                manifest = fetch_manifest(manifest_url)
                status = resource_status(manifest, root)
                payload["status"] = status
                result["total_files"] = int(status.get("total_files", 0) or 0)
                if int(status.get("update_count", 0)) == 0:
                    pass
                elif manual or auto_update:
                    def on_file(item, index, total, size):
                        print(f"[resources] {index}/{total} {item.path} ({size} bytes)", flush=True)

                    synced = sync_resources(manifest, root, on_file=on_file)
                    result.update(synced)
            except Exception as exc:  # noqa: BLE001
                errors.append(str(exc))
                write_crash_log("[resources] update failed: " + traceback.format_exc())
            try:
                from ..deps import extract_dependency_packs

                extracted = extract_dependency_packs(Path(root) / "deps")
                result["extracted_packs"] = [path.name for path in extracted]
            except Exception as exc:  # noqa: BLE001
                errors.append(f"dependency packs: {exc}")
                write_crash_log("[resources] dependency extraction failed: " + traceback.format_exc())
            # Portable ImageMagick/FFmpeg are not in resources-v1. Install them
            # independently here so updates, older installs and installer
            # resource failures are repaired automatically.
            try:
                before = media_tool_status(root)
                if before.get("missing"):
                    media_result = ensure_portable_media_tools(
                        root,
                        progress=lambda message: print(f"[resources] {message}", flush=True),
                    )
                    payload["media"] = media_result
                    result["media_installed"] = list(media_result.get("installed") or [])
                    result["media_errors"] = dict(media_result.get("errors") or {})
                    if media_result.get("errors"):
                        detail = "; ".join(
                            f"{name}: {error}" for name, error in media_result["errors"].items()
                        )
                        errors.append("media tools: " + detail)
                else:
                    payload["media"] = {
                        "installed": [],
                        "skipped": ["imagemagick", "ffmpeg"],
                        "errors": {},
                        "status": before,
                    }
            except Exception as exc:  # noqa: BLE001
                errors.append(f"media tools: {exc}")
                write_crash_log("[media tools] update failed: " + traceback.format_exc())
            payload["result"] = result
            payload["error"] = "; ".join(errors)
            self.bridge.resources_result.emit(payload)

        threading.Thread(target=worker, daemon=True, name="mydive-resources-update").start()

    @_guard_slot
    def _on_resources_result(self, payload: Any) -> None:
        if not isinstance(payload, dict):
            return
        self._resources_busy = False
        manual = bool(payload.get("manual", False))
        if manual:
            self.resources_action.setEnabled(True)
            self.resources_action.setText(tr("Обновить ресурсы…"))
        error = str(payload.get("error") or "")
        if error:
            self.activity.add(f"[resources] error: {error}")
            self._show_tray_message(
                tr("MyDive — ресурсы"),
                tr("Ошибка обновления ресурсов: {}").format(error)[:250],
                self._icon("error"),
                8000,
            )
            if manual:
                QMessageBox.warning(
                    None,
                    tr("Ресурсы MyDive"),
                    tr("Не удалось обновить ресурсы:\n{}").format(error),
                )
            return
        result = payload.get("result") or {}
        downloaded = int(result.get("downloaded_files", 0) or 0)
        downloaded_bytes = int(result.get("downloaded_bytes", 0) or 0)
        total = int(result.get("total_files", 0) or 0)
        media_installed = [str(name) for name in (result.get("media_installed") or []) if str(name)]
        if downloaded > 0 or media_installed:
            parts: list[str] = []
            if downloaded > 0:
                mb = downloaded_bytes / (1024 * 1024)
                parts.append(tr("скачано {} файл(ов), {} МБ").format(downloaded, f"{mb:.1f}"))
            if media_installed:
                parts.append(tr("установлены инструменты: {}").format(", ".join(media_installed)))
            message = tr("Ресурсы обновлены: {} (всего ресурсов: {}).").format("; ".join(parts), total)
            self.activity.add("[resources] " + message)
            self._show_tray_message(tr("MyDive — ресурсы"), message[:250], self._icon("waiting_wake"), 6000)
            try:
                self.service.restart(self.cfg)
            except Exception:  # noqa: BLE001
                pass
            if manual:
                QMessageBox.information(None, tr("Ресурсы MyDive"), message)
        else:
            self.activity.add(f"[resources] up to date ({total} files)")
            if manual:
                QMessageBox.information(
                    None,
                    tr("Ресурсы MyDive"),
                    tr("Все ресурсы актуальны ({} файлов).").format(total),
                )

    # --- automation scheduler ------------------------------------------
    @_guard_slot
    def _start_automations(self) -> None:
        if self._automation_scheduler is not None:
            self._automation_scheduler.stop()
        path = self.cfg.resolve_path(self.cfg.get("automation.path", ".mydive/automations.json"))
        self._automation_scheduler = AutomationScheduler(path, self._on_automation_due, interval_s=5.0)
        self._automation_scheduler.start()

    def _on_automation_due(self, task: AutomationTask) -> None:
        threading.Thread(
            target=self._execute_automation,
            args=(task,),
            daemon=True,
            name=f"mydive-automation-run-{task.id}",
        ).start()

    def _execute_automation(self, task: AutomationTask) -> None:
        from ..automation import (
            automation_session_path,
            register_automation_run,
            unregister_automation_run,
        )

        run = None
        try:
            cfg = Config.load(self.config_path) if self.config_path.is_file() else self.cfg
            run = register_automation_run(cfg.root, task.id, task.title)
            print(f"[automation] running {task.id} «{task.title}»: {task.prompt}", flush=True)
            from ..agent import TaskCancelled
            from ..app import build_agent

            with self._automation_locks_guard:
                task_lock = self._automation_locks.get(task.id)
                if task_lock is None:
                    task_lock = threading.Lock()
                    self._automation_locks[task.id] = task_lock
            cancelled = False
            answer = ""
            answer_silent = False
            with task_lock:
                if run.cancelled:
                    print(f"[automation] {task.id} cancelled before start", flush=True)
                    return
                session_path = (
                    automation_session_path(cfg.root, task.id)
                    if bool(getattr(task, "persist_session", True))
                    else None
                )
                agent = build_agent(
                    cfg,
                    persist_session=False,
                    session_path=session_path,
                    compact_at_ratio=float(cfg.get("automation.compact_at_ratio", 0.9) or 0.9),
                    notify=lambda text: print(f"[notification] {text}", flush=True),
                    overlay=getattr(self, "overlay", None),
                    child_manager=getattr(self, "child_manager", None),
                    webui_server=getattr(self, "web_server", None),
                    mcp_manager=getattr(self, "mcp_manager", None),
                    main_session=False,
                )
                run.agent = agent
                if run.cancelled:
                    agent.request_cancel()
                try:
                    answer = agent.run(task.prompt)
                    answer_silent = bool(getattr(agent, "last_answer_silent", False))
                except TaskCancelled:
                    cancelled = True
                    answer = ""
                finally:
                    try:
                        wait_compaction = getattr(agent, "wait_for_idle_compaction", None)
                        if callable(wait_compaction):
                            wait_compaction(15.0)
                    except Exception:  # noqa: BLE001
                        pass
                    try:
                        agent.close()
                    except Exception:  # noqa: BLE001
                        pass
                    run.agent = None
            if cancelled or run.cancelled:
                print(f"[automation] {task.id} cancelled by user", flush=True)
                return
            print(f"[automation] {task.title}: {answer}", flush=True)
            self.bridge.notification.emit(f"{task.title}: {answer}"[:300])
            if task.speak and answer and not answer_silent:
                try:
                    service = getattr(self, "service", None)
                    spoke = False
                    if service is not None and hasattr(service, "speak_async"):
                        spoke = bool(service.speak_async(answer, force=True))
                    if not spoke:
                        from ..audio.player import AudioPlayer
                        from ..tts import create_tts

                        wav = create_tts(cfg).synthesize(answer)
                        AudioPlayer(cfg.section("audio")).play_wav_bytes(wav)
                except Exception as exc:  # noqa: BLE001
                    print(f"[automation] TTS error: {exc}", flush=True)
        except Exception:  # noqa: BLE001
            tb = traceback.format_exc()
            write_crash_log(f"[automation {task.id}] {tb}")
            print(f"[automation] failed: {tb.splitlines()[-1]}", flush=True)
        finally:
            if run is not None:
                unregister_automation_run(run)


    # --- GitHub updates -------------------------------------------------
    def _auto_check_updates(self) -> None:
        self.check_updates(silent=True)

    def _on_update_action(self) -> None:
        if self._available_update is not None:
            self._prompt_install_update(self._available_update)
        else:
            self.check_updates(silent=False)

    @_guard_slot
    def check_updates(self, silent: bool = False) -> None:
        if self._update_busy:
            if not silent:
                QMessageBox.information(None, tr("Обновление"), tr("Проверка обновлений уже выполняется."))
            return
        self._update_busy = True
        repo = str(self.cfg.get("updates.repo", "ghzcool/mydive") or "ghzcool/mydive")

        def worker() -> None:
            payload: dict[str, Any]
            try:
                info = check_for_update(__version__, repo)
                payload = {"info": info, "silent": silent, "error": ""}
            except Exception as exc:  # noqa: BLE001
                payload = {"info": None, "silent": silent, "error": str(exc)}
            self.bridge.update_result.emit(payload)

        threading.Thread(target=worker, daemon=True, name="mydive-update-check").start()

    @_guard_slot
    def _on_update_result(self, payload: Any) -> None:
        self._update_busy = False
        if not isinstance(payload, dict):
            return
        info = payload.get("info")
        silent = bool(payload.get("silent", False))
        error = str(payload.get("error") or "")
        if error:
            self.activity.add(f"[update] check failed: {error}")
            if not silent:
                QMessageBox.warning(
                    None,
                    tr("Обновление"),
                    tr("Не удалось проверить обновления:\n{}").format(error),
                )
            return
        if info is None:
            self.activity.add(f"[update] no newer release (current v{__version__})")
            if not silent:
                QMessageBox.information(
                    None,
                    tr("Обновление"),
                    tr("У вас установлена последняя версия MyDive v{}.").format(__version__),
                )
            return
        self._available_update = info
        self.update_action.setText(tr("Установить обновление v{}…").format(info.version))
        self.activity.add(f"[update] available v{info.version} ({info.asset_name})")
        if self._update_notified_version != info.version:
            self._update_notified_version = info.version
            self._show_tray_message(
                tr("MyDive — обновление"),
                tr("Доступна версия {}. Меню трея → «Установить обновление v{}…».").format(
                    info.version, info.version
                ),
                self._icon("waiting_wake"),
                8000,
            )
        if not silent:
            self._prompt_install_update(info)

    @_guard_slot
    def _prompt_install_update(self, info: UpdateInfo) -> None:
        answer = QMessageBox.question(
            self._dialog if self._dialog is not None else None,
            tr("Обновление MyDive"),
            tr(
                "Доступна версия {} (у вас {}).\n\n"
                "Установить сейчас? Настройки, память, автоматизации и сессия сохранятся."
            ).format(info.version, __version__),
        )
        if answer == QMessageBox.StandardButton.Yes:
            self._install_update(info)

    @_guard_slot
    def _install_update(self, info: UpdateInfo) -> None:
        if not getattr(sys, "frozen", False):
            QMessageBox.information(
                None,
                tr("Обновление MyDive"),
                tr(
                    "Доступна версия {}.\nАвтоматическая установка доступна в установленной версии.\n\n{}"
                ).format(info.version, info.html_url),
            )
            return
        self._update_busy = True
        self.update_action.setEnabled(False)
        self.update_action.setText(tr("Загрузка обновления v{}…").format(info.version))
        self.activity.add(f"[update] downloading v{info.version} from {info.asset_url}")
        write_crash_log(f"[update] download requested: v{info.version} {info.asset_url}")
        try:
            self._show_tray_message(
                tr("MyDive — обновление"),
                tr("Скачивается v{}… Приложение останется открытым до загрузки.").format(info.version),
                self._icon("waiting_wake"),
                5000,
            )
        except Exception:  # noqa: BLE001
            pass
        import tempfile

        tmpdir = tempfile.mkdtemp(prefix="mydive-update-")

        def worker() -> None:
            payload: dict[str, Any]
            try:
                path = download_update(info, tmpdir)
                write_crash_log(f"[update] downloaded {path} ({path.stat().st_size} bytes)")
                payload = {"path": str(path), "error": "", "info": info}
            except Exception as exc:  # noqa: BLE001
                write_crash_log("[update] download failed: " + traceback.format_exc())
                payload = {"path": "", "error": str(exc), "info": info}
            self.bridge.update_downloaded.emit(payload)

        threading.Thread(target=worker, daemon=True, name="mydive-update-download").start()

    @_guard_slot
    def _on_update_downloaded(self, payload: Any) -> None:
        if not isinstance(payload, dict):
            return
        self._update_busy = False
        info = payload.get("info")
        error = str(payload.get("error") or "")
        if error:
            self.update_action.setEnabled(True)
            if isinstance(info, UpdateInfo):
                self.update_action.setText(tr("Установить обновление v{}…").format(info.version))
            else:
                self.update_action.setText(tr("Проверить обновления…"))
            self.activity.add(f"[update] download failed: {error}")
            self._show_tray_message(
                tr("MyDive — обновление"),
                tr("Не удалось скачать обновление: {}").format(error)[:250],
                self._icon("error"),
                8000,
            )
            QMessageBox.warning(
                None,
                tr("Обновление"),
                tr("Не удалось скачать обновление:\n{}").format(error),
            )
            return
        path = str(payload.get("path") or "")
        if not path or not os.path.isfile(path):
            self.update_action.setEnabled(True)
            self.activity.add("[update] downloaded file is missing")
            QMessageBox.warning(None, tr("Обновление"), tr("Загруженный установщик не найден."))
            return
        try:
            self.service.stop(timeout=3.0)
        except Exception:  # noqa: BLE001
            pass
        # The app is still open here: stop sd-server/sd-cli before handing off to the
        # detached installer so no runtime process blocks the update installation.
        try:
            stopped_sd = stop_sd_server_processes()
            if stopped_sd:
                detail = ", ".join(
                    f"{item.get('name')}(pid {item.get('pid')}): {item.get('status')}"
                    for item in stopped_sd
                )
                self.activity.add(f"[update] stopped sd-server before update: {detail}")
            else:
                self.activity.add("[update] sd-server not running before update")
        except Exception as exc:  # noqa: BLE001
            self.activity.add(f"[update] failed to stop sd-server: {exc}")
            write_crash_log("[update] sd-server stop failed: " + traceback.format_exc())
        log_path = self.cfg.root / "logs" / "update.log"
        exe = installed_exe_path()
        write_crash_log(f"[update] launching detached installer helper for v{getattr(info, 'version', '?')}")
        try:
            helper = launch_detached_installer(path, exe_path=exe, log_path=log_path)
        except Exception as exc:  # noqa: BLE001
            write_crash_log("[update] helper launch failed: " + traceback.format_exc())
            self.update_action.setEnabled(True)
            self.activity.add(f"[update] helper launch failed: {exc}")
            QMessageBox.warning(
                None,
                tr("Обновление"),
                tr("Не удалось запустить установщик обновления:\n{}").format(exc),
            )
            return
        self.activity.add(f"[update] helper started: {helper}; log: {log_path}; quitting for update")
        write_crash_log(f"[update] helper script: {helper}; installer: {path}")
        QTimer.singleShot(400, self.quit)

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
        self._show_tray_message(
            "MyDive",
            tr("Пауза") if paused else tr("Продолжаю слушать"),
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
        self.header_action = QAction("MyDive - ждёт «компьютер»", self)
        self.header_action.setEnabled(False)
        self.context_action = QAction("Заполнение контекста: 0%", self)
        self.context_action.setEnabled(False)

        self.settings_action = QAction("Настройки…", self)
        self.settings_action.triggered.connect(lambda: self.open_settings())

        self.memory_action = QAction("Память и навыки…", self)
        self.memory_action.triggered.connect(lambda: self.open_settings(tab="memory"))

        self.sync_action = QAction("Синхронизация…", self)
        self.sync_action.triggered.connect(lambda: self.open_settings(tab="sync"))

        self.companion_action = QAction("Подключить телефон…", self)
        self.companion_action.triggered.connect(self.open_companion_dialog)

        self.children_action = QAction("Активные сессии…", self)
        self.children_action.triggered.connect(lambda: self.open_active_sessions())

        self.automations_action = QAction("Автоматизация…", self)
        self.automations_action.triggered.connect(lambda: self.open_automations())

        self.guide_action = QAction("Инструкция", self)
        self.guide_action.triggered.connect(self.open_guide)

        self.log_action = QAction("Журнал…", self)
        self.log_action.triggered.connect(self.open_log)

        self.logs_folder_action = QAction("Открыть папку логов", self)
        self.logs_folder_action.triggered.connect(self.open_logs_folder)

        self.update_action = QAction("Проверить обновления…", self)
        self.update_action.triggered.connect(self._on_update_action)

        self.resources_action = QAction("Обновить ресурсы…", self)
        self.resources_action.triggered.connect(lambda: self.update_resources(manual=True))

        self.toggle_indicator_action = QAction("Показать индикатор", self)
        self.toggle_indicator_action.setCheckable(True)
        self.toggle_indicator_action.toggled.connect(self._set_indicator_visible)

        self.hidden_browser_action = QAction("Скрытый браузер", self)
        self.hidden_browser_action.setCheckable(True)
        self.hidden_browser_action.setChecked(bool(self.cfg.get("tools.browser.headless", True)))
        self.hidden_browser_action.setToolTip(
            "Скрывать собственный браузер MyDive для фоновых задач; чтобы включить видимый браузер, снимите галочку."
        )
        self.hidden_browser_action.toggled.connect(self._set_hidden_browser)

        self.mute_action = QAction("Мьют (не слушать)", self)
        self.mute_action.setCheckable(True)
        self.mute_action.setChecked(bool(getattr(self, "_muted", False)))
        self.mute_action.setToolTip(
            "Отключить прослушивание кодового слова; индикатор останется видимым."
        )
        self.mute_action.toggled.connect(self._set_muted_from_action)

        self.pause_action = QAction("Пауза", self)
        self.pause_action.triggered.connect(self.toggle_pause)

        self.quit_action = QAction("Выход", self)
        self.quit_action.triggered.connect(self.quit)
        localize_actions(
            [
                self.header_action,
                self.context_action,
                self.settings_action,
                self.memory_action,
                self.sync_action,
                self.companion_action,
                self.children_action,
                self.automations_action,
                self.guide_action,
                self.log_action,
                self.logs_folder_action,
                self.update_action,
                self.resources_action,
                self.toggle_indicator_action,
                self.hidden_browser_action,
                self.mute_action,
                self.pause_action,
                self.quit_action,
            ]
        )

    def _populate_menu(self, menu: QMenu) -> None:
        menu.addAction(self.header_action)
        menu.addAction(self.context_action)
        menu.addSeparator()
        menu.addAction(self.settings_action)
        menu.addAction(self.memory_action)
        menu.addAction(self.sync_action)
        menu.addAction(self.companion_action)
        menu.addAction(self.children_action)
        menu.addAction(self.automations_action)
        menu.addAction(self.log_action)
        menu.addAction(self.logs_folder_action)
        menu.addAction(self.guide_action)
        overlay_menu = QMenu(tr("Блоки на экране"), menu)
        overlay_menu.aboutToShow.connect(lambda m=overlay_menu: self._refresh_overlay_menu(m))
        menu.addMenu(overlay_menu)
        menu.addAction(self.update_action)
        menu.addAction(self.resources_action)
        menu.addAction(self.toggle_indicator_action)
        menu.addAction(self.hidden_browser_action)
        menu.addAction(self.mute_action)
        menu.addAction(self.pause_action)
        menu.addSeparator()
        menu.addAction(self.quit_action)

    def _refresh_overlay_menu(self, menu: QMenu) -> None:
        menu.clear()
        try:
            counts = self.overlay.block_counts()
            groups = self.overlay.list_groups()
        except Exception as exc:  # noqa: BLE001
            action = menu.addAction(tr("Блоки недоступны: {}").format(exc))
            action.setEnabled(False)
            return
        total = int(counts.get("total", 0))
        visible = int(counts.get("visible", 0))
        hidden = int(counts.get("hidden", 0))
        label = menu.addAction(tr("Блоков: {} (видно {}, скрыто {})").format(total, visible, hidden))
        label.setEnabled(False)
        menu.addSeparator()
        show_all = menu.addAction(tr("Показать все блоки"))
        show_all.setEnabled(total > 0 and hidden > 0)
        show_all.triggered.connect(lambda: self._overlay_menu_action("show_all"))
        hide_all = menu.addAction(tr("Скрыть все блоки"))
        hide_all.setEnabled(visible > 0)
        hide_all.triggered.connect(lambda: self._overlay_menu_action("hide_all"))
        clear_all = menu.addAction(tr("Закрыть все блоки"))
        clear_all.setEnabled(total > 0)
        clear_all.triggered.connect(lambda: self._overlay_menu_action("clear_all"))
        if groups:
            menu.addSeparator()
            group_menu = QMenu(tr("Группы блоков"), menu)
            for entry in groups:
                name = str(entry.get("group") or "")
                if not name:
                    continue
                sub = QMenu(f"{name} ({entry.get('visible', 0)}/{entry.get('count', 0)})", group_menu)
                show_action = sub.addAction(tr("Показать группу"))
                show_action.setEnabled(int(entry.get("visible", 0)) < int(entry.get("count", 0)))
                show_action.triggered.connect(lambda _checked=False, g=name: self._overlay_menu_action("show_group", g))
                hide_action = sub.addAction(tr("Скрыть группу"))
                hide_action.setEnabled(int(entry.get("visible", 0)) > 0)
                hide_action.triggered.connect(lambda _checked=False, g=name: self._overlay_menu_action("hide_group", g))
                clear_action = sub.addAction(tr("Закрыть группу"))
                clear_action.triggered.connect(lambda _checked=False, g=name: self._overlay_menu_action("clear_group", g))
                group_menu.addMenu(sub)
            menu.addMenu(group_menu)

    def _overlay_menu_action(self, action: str, group: str = "") -> None:
        try:
            if action == "show_all":
                self.overlay.show_all()
            elif action == "hide_all":
                self.overlay.hide()
            elif action == "clear_all":
                self.overlay.clear()
            elif action == "show_group":
                self.overlay.show_group(group=group)
            elif action == "hide_group":
                self.overlay.hide_group(group=group)
            elif action == "clear_group":
                self.overlay.clear(group=group)
        except Exception as exc:  # noqa: BLE001
            self.activity.add(f"[overlay] menu action {action} failed: {exc}")

    def _build_menu(self) -> None:
        self.menu = QMenu()
        self._populate_menu(self.menu)

    def _show_indicator_menu(self, global_pos: QPoint) -> None:
        menu = QMenu()
        self._populate_menu(menu)
        menu.exec(global_pos)

    # --- state / events -------------------------------------------------
    def _state_display_label(self, state: str, detail: str = "") -> str:
        if getattr(self, "_muted", False) and state == "waiting_wake":
            return tr("Мьют — не слушаю")
        return display_text(state, detail, self._wake_phrase)

    @_guard_slot
    def toggle_mute(self) -> None:
        self._set_muted(not bool(getattr(self, "_muted", False)))

    @_guard_slot
    def _set_muted_from_action(self, checked: bool) -> None:
        self._set_muted(bool(checked))

    def _set_muted(self, muted: bool) -> None:
        value = bool(muted)
        previous = bool(getattr(self, "_muted", False))
        self._muted = value
        service = getattr(self, "service", None)
        if service is not None:
            try:
                service.set_muted(value)
            except Exception as exc:  # noqa: BLE001
                self.activity.add(f"[desktop] mute update failed: {exc}")
        if hasattr(self, "mute_action"):
            self.mute_action.blockSignals(True)
            self.mute_action.setChecked(value)
            self.mute_action.blockSignals(False)
        self.indicator.set_muted(value)
        if value:
            self.indicator.cancel_fade()
            self.indicator.set_notice("")
            if self._indicator_enabled:
                self.indicator.show_with_fade()
        else:
            self.indicator.set_notice("")
        state = self.indicator.state()
        detail = self.indicator.detail()
        label = self._state_display_label(state, detail)
        actions = self.indicator.actions_text()
        progress_suffix = tr(" | Действия: {}").format(actions) if actions else ""
        self.tray.setToolTip(
            f"MyDive — {label}{progress_suffix}{tr(' | Контекст: {}%').format(self._context_percent)}"
        )
        self.header_action.setText(f"MyDive — {label}")
        companion = getattr(self, "companion", None)
        if companion is not None:
            try:
                companion.publish_state(state, detail, label)
            except Exception:  # noqa: BLE001
                pass
        self._sync_indicator(state, initial=False)
        if value != previous:
            self.activity.add(
                "[desktop] muted; wake word disabled"
                if value
                else "[desktop] unmuted; wake word enabled"
            )

    @_guard_slot
    def _apply_state(self, state: str, detail: str, initial: bool = False) -> None:
        label = self._state_display_label(state, detail)
        icon = self._icon(state)
        if state not in {"thinking", "acting"}:
            self.indicator.set_actions(None, None)
        if state != "listening":
            self.indicator.set_wait_progress(None)
        actions = self.indicator.actions_text()
        progress_suffix = tr(" | Действия: {}").format(actions) if actions else ""
        self.tray.setIcon(icon)
        self.tray.setToolTip(
            f"MyDive — {label}{progress_suffix}{tr(' | Контекст: {}%').format(self._context_percent)}"
        )
        self.header_action.setText(f"MyDive — {label}")
        self.indicator.set_notice("")
        self.indicator.set_state(state, detail)
        companion = getattr(self, "companion", None)
        if companion is not None:
            companion.publish_state(state, detail, label)
            if state not in {"thinking", "acting"}:
                companion.publish_progress(None)
            if state != "listening":
                companion.publish_wait_progress(None)
        if self._last_logged_state != (state, detail):
            self._last_logged_state = (state, detail)
            self.activity.add(f"[state] {label}")
        if self._log_window is not None:
            self._log_window.set_wake_phrase(self._wake_phrase)
            self._log_window.set_state(state, detail)
        self._sync_indicator(state, initial=initial)

    def _context_text(self) -> str:
        if self._context_limit:
            return tr("Контекст сессии: {}% ({} / {} токенов)").format(
                self._context_percent, self._context_used, self._context_limit
            )
        return tr("Контекст сессии: —")

    @_guard_slot
    def _enforce_indicator_autohide(self) -> None:
        _controller_enforce_indicator_autohide(self)

    def _sync_indicator(self, state: str, initial: bool = False) -> None:
        if not self._indicator_enabled:
            self.indicator.hide_now()
            _controller_update_indicator_autohide_watch(self)
            return
        active_children = _controller_has_active_child_sessions(self)
        if (
            self._indicator_auto_hide
            and state == "waiting_wake"
            and not active_children
            and not getattr(self, "_muted", False)
        ):
            if initial:
                # Wait until the assistant is actually ready to listen (on_ready) before showing.
                self.indicator.hide_now()
            elif self.indicator.is_fading_out():
                # Keep the original hide deadline instead of restarting it on duplicate updates.
                _controller_update_indicator_autohide_watch(self)
                return
            elif self.indicator.isVisible():
                self.indicator.fade_out(self._indicator_hide_delay_ms, self._indicator_fade_ms)
        else:
            # Keep the indicator visible while a child session is active or mute is on.
            try:
                already_shown = bool(
                    hasattr(self.indicator, "windowOpacity")
                    and self.indicator.isVisible()
                    and not self.indicator.is_fading_out()
                    and abs(
                        self.indicator.windowOpacity() - self.indicator.opacity_level()
                    )
                    <= 0.02
                )
            except Exception:  # noqa: BLE001
                already_shown = False
            if not already_shown:
                self.indicator.cancel_fade()
                self.indicator.show_with_fade()
        _controller_update_indicator_autohide_watch(self)

    @_guard_slot
    def _on_ready_to_listen(self) -> None:
        self.activity.add("[desktop] assistant ready to listen")
        if not self._indicator_enabled:
            return
        if getattr(self, "_muted", False):
            self.indicator.set_notice("")
            self._sync_indicator(self.indicator.state(), initial=False)
            return
        delay = max(0, self._indicator_ready_delay_ms)
        self.indicator.set_notice(tr("Готов слушать"))
        self.indicator.cancel_fade()
        self.indicator.show_with_fade(180)
        if self._indicator_auto_hide and not _controller_has_active_child_sessions(self):
            self.indicator.fade_out(delay, self._indicator_fade_ms)
            hold_ms = delay + self._indicator_fade_ms + 120
        else:
            hold_ms = delay
        QTimer.singleShot(hold_ms, self._clear_ready_notice)

    @_guard_slot
    def _clear_ready_notice(self) -> None:
        self.indicator.set_notice("")

    @_guard_slot
    def _on_context(self, used_tokens: int, limit_tokens: int, ratio: float) -> None:
        self._context_used = used_tokens
        self._context_limit = limit_tokens
        self._context_ratio = ratio
        self._context_percent = int(round(max(0.0, min(1.0, ratio)) * 100))
        self.indicator.set_context(ratio)
        companion = getattr(self, "companion", None)
        if companion is not None:
            companion.publish_context(used_tokens, limit_tokens, ratio)
        self.context_action.setText(
            tr("Контекст сессии: {}% ({} / {} токенов)").format(
                self._context_percent, used_tokens, limit_tokens
            )
        )
        label = self._state_display_label(self.indicator.state(), self.indicator.detail())
        self.tray.setToolTip(
            f"MyDive — {label}{tr(' | Контекст: {}%').format(self._context_percent)}"
        )
        if self._log_window is not None:
            self._log_window.set_context(used_tokens, limit_tokens, ratio)

    @_guard_slot
    def _on_compacted(self, message: str) -> None:
        self.activity.add(f"[context] {message}")
        companion = getattr(self, "companion", None)
        if companion is not None:
            companion.publish_compacted(message)
        self._show_tray_message(tr("MyDive — контекст"), message, self._icon("waiting_wake"), 6000)

    @_guard_slot
    def _on_context_action(self, message: str) -> None:
        self.activity.add(f"[context] {message}")
        companion = getattr(self, "companion", None)
        if companion is not None:
            companion.publish_context_action(message)
        self._show_tray_message(tr("MyDive — контекст"), message[:250], self._icon("waiting_wake"), 5000)

    @_guard_slot
    def _on_progress(self, info: Any) -> None:
        if not isinstance(info, dict):
            return
        used = info.get("used")
        total = info.get("total", info.get("max_steps"))
        if used is None or total is None:
            return
        self.indicator.set_actions(int(used), int(total))
        companion = getattr(self, "companion", None)
        if companion is not None:
            companion.publish_progress(info)
        label = self._state_display_label(self.indicator.state(), self.indicator.detail())
        self.tray.setToolTip(
            f"MyDive — {label}{tr(' | Действия: {}').format(f'{int(used)}/{int(total)}')}"
            f"{tr(' | Контекст: {}%').format(self._context_percent)}"
        )

    @_guard_slot
    def _on_wait_progress(self, value: Any) -> None:
        companion = getattr(self, "companion", None)
        if value is None:
            self.indicator.set_wait_progress(None)
            if companion is not None:
                companion.publish_wait_progress(None)
            return
        try:
            self.indicator.set_wait_progress(float(value))
            if companion is not None:
                companion.publish_wait_progress(float(value))
        except (TypeError, ValueError):
            pass

    @_guard_slot
    def _on_state(self, state: str, detail: str) -> None:
        self._apply_state(state, detail)
        self.pause_action.setText(tr("Продолжить") if state == "paused" else tr("Пауза"))

    @_guard_slot
    def _on_mic_level(self, value: Any) -> None:
        if value is None:
            self.indicator.set_input_level(None)
            return
        try:
            self.indicator.set_input_level(float(value))
        except (TypeError, ValueError):
            self.indicator.set_input_level(None)

    @_guard_slot
    def _on_transcript(self, text: str) -> None:
        self._last_transcript = text
        companion = getattr(self, "companion", None)
        if companion is not None:
            companion.publish_transcript(text)
        self.tray.setToolTip(tr("MyDive — команда: {}").format(text[:60]))
        if self._log_window is not None:
            self._log_window.set_transcript(text)

    @_guard_slot
    def _on_answer(self, text: str) -> None:
        self._last_answer = text
        companion = getattr(self, "companion", None)
        if companion is not None:
            companion.publish_answer(text)
        self.tray.setToolTip(tr("MyDive — ответ: {}").format(text[:60]))
        if self._log_window is not None:
            self._log_window.set_answer(text)

    def _notifications_enabled(self) -> bool:
        cfg = getattr(self, "cfg", None)
        service = getattr(self, "service", None)
        service_cfg = getattr(service, "cfg", None)
        if service_cfg is not None:
            cfg = service_cfg
        if cfg is None:
            return True
        return bool(cfg.get("desktop.notifications", True))

    def _show_tray_message(self, title: str, message: str, icon: Any, msec: int) -> None:
        if not self._notifications_enabled():
            return
        self.tray.showMessage(title, message, icon, msec)

    @_guard_slot
    def _on_notification(self, text: str) -> None:
        if not self._notifications_enabled():
            return
        companion = getattr(self, "companion", None)
        if companion is not None:
            companion.publish_notification(text)
        self._show_tray_message("MyDive", text[:250], self._icon("waiting_wake"), 6000)

    @_guard_slot
    def _on_error(self, text: str) -> None:
        companion = getattr(self, "companion", None)
        if companion is not None:
            companion.publish_error(text)
        self._show_tray_message(tr("MyDive — ошибка"), text[:300], QSystemTrayIcon.MessageIcon.Warning, 8000)

    @_guard_slot
    def _on_tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in (QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick):
            self.open_settings()

    # --- windows / actions ---------------------------------------------
    def _ensure_log_window(self) -> LogWindow:
        if self._log_window is None:
            self._log_window = LogWindow(
                self.activity,
                child_manager=self.child_manager,
                config=self.cfg,
                config_path=self.config_path,
            )
            self._log_window.setWindowIcon(self._icon(self.indicator.state()))
            self._log_window.set_wake_phrase(self._wake_phrase)
            self._log_window.set_state(self.indicator.state(), self.indicator.detail())
            self._log_window.set_transcript(self._last_transcript)
            self._log_window.set_answer(self._last_answer)
            if self._context_limit:
                self._log_window.set_context(self._context_used, self._context_limit, self._context_ratio)
            self._log_window.clear_context_requested.connect(self.clear_context)
            self._log_window.compact_context_requested.connect(self.compact_context)
            self._log_window.text_command_requested.connect(self.submit_text_command)
        return self._log_window

    def _show_log_tab(self, index: int) -> None:
        window = self._ensure_log_window()
        window.tabs.setCurrentIndex(index)
        window.show()
        window.raise_()
        window.activateWindow()

    @_guard_slot
    def open_log(self) -> None:
        self._show_log_tab(1)

    @_guard_slot
    def open_active_sessions(self) -> None:
        self._show_log_tab(2)

    @_guard_slot
    def open_automations(self) -> None:
        self._show_log_tab(3)

    @_guard_slot
    def stop_current_task(self) -> None:
        self.activity.add("[desktop] stop button pressed")
        if self.service.request_cancel():
            self._show_tray_message(
                "MyDive",
                tr("Останавливаю текущую задачу…"),
                self._icon("paused"),
                1500,
            )
        else:
            self.activity.add("[desktop] no running assistant to stop")
            if not self.service.is_running:
                self._check_service_alive()

    @_guard_slot
    def clear_context(self) -> None:
        self.activity.add("[context] clear requested")
        if not self.service.clear_context():
            self._show_tray_message(
                tr("MyDive — контекст"),
                tr("Ассистент не запущен."),
                self._icon("error"),
                4000,
            )

    @_guard_slot
    def compact_context(self) -> None:
        self.activity.add("[context] compact requested")
        if not self.service.compact_context():
            self._show_tray_message(
                tr("MyDive — контекст"),
                tr("Ассистент не запущен."),
                self._icon("error"),
                4000,
            )

    @_guard_slot
    def submit_text_command(self, text: str) -> None:
        """Send a typed command from the log dialog to the voice service."""
        message = str(text or "").strip()
        if not message:
            return
        self.activity.add(f"[text] {message}")
        if not self.service.submit_text_command(message):
            self._show_tray_message(
                "MyDive",
                tr("Ассистент не запущен."),
                self._icon("error"),
                4000,
            )

    # --- Android companion -------------------------------------------------
    @staticmethod
    def _companion_config_signature(cfg: Config) -> tuple[Any, ...]:
        return (
            bool(cfg.get("companion.enabled", True)),
            str(cfg.get("companion.host", "127.0.0.1") or ""),
            str(cfg.get("companion.port", 39400) or ""),
            str(cfg.get("companion.public_url", "") or ""),
            str(cfg.get("companion.tunnel", "cloudflare") or ""),
            str(cfg.get("companion.cloudflared_path", "") or ""),
            str(cfg.get("companion.name", "") or ""),
            str(cfg.get("companion.path", ".mydive/companion.json") or ""),
        )

    def _on_voice_speech_event(self, event: dict[str, Any]) -> None:
        companion = getattr(self, "companion", None)
        if companion is not None:
            companion.publish_speech_event(event)

    def _companion_submit_command(self, text: str) -> bool:
        message = str(text or "").strip()
        if not message:
            return False
        self.activity.add(f"[companion] phone command: {message[:200]}")
        try:
            return bool(self.service.submit_text_command(message))
        except Exception as exc:  # noqa: BLE001
            self.activity.add(f"[companion] submit command failed: {exc}")
            return False

    def _companion_transcribe_voice(self, wav_bytes: bytes) -> str:
        self.activity.add(f"[companion] phone voice clip: {len(wav_bytes)} bytes")
        try:
            return str(self.service.transcribe_remote_audio(wav_bytes) or "")
        except Exception as exc:  # noqa: BLE001
            self.activity.add(f"[companion] voice transcription failed: {type(exc).__name__}: {exc}")
            raise

    def _companion_cancel(self) -> bool:
        self.activity.add("[companion] phone cancel requested")
        try:
            return bool(self.service.request_cancel())
        except Exception as exc:  # noqa: BLE001
            self.activity.add(f"[companion] cancel failed: {exc}")
            return False

    def _publish_companion_children(self) -> None:
        companion = getattr(self, "companion", None)
        if companion is None:
            return
        sessions: list[dict[str, Any]] = []
        manager = getattr(self, "child_manager", None)
        if manager is not None:
            try:
                for item in manager.list_active_sessions():
                    if not isinstance(item, dict) or item.get("state") != "running":
                        continue
                    activity = child_activity_info(item)
                    sessions.append(
                        {
                            "id": str(item.get("id") or ""),
                            "name": str(item.get("name") or ""),
                            "role": str(item.get("role") or ""),
                            "state": str(item.get("state") or ""),
                            "current_tool": str(item.get("current_tool") or ""),
                            "phase": str(item.get("phase") or ""),
                            "activity": activity,
                            "context_percent": float(item.get("context_percent", 0.0) or 0.0),
                        }
                    )
            except Exception:  # noqa: BLE001
                sessions = []
        companion.publish_children(sessions)

    @_guard_slot
    def open_companion_dialog(self) -> None:
        if self._companion_dialog is not None and self._companion_dialog.isVisible():
            self._companion_dialog.raise_()
            self._companion_dialog.activateWindow()
            return
        # DesktopController is a QObject, not a QWidget; passing it as a QDialog
        # parent raises TypeError in PySide6. Use a top-level dialog instead.
        dialog = CompanionPairDialog(self.companion)
        dialog.setWindowIcon(self._icon(self.indicator.state()))
        self._companion_dialog = dialog
        try:
            dialog.exec()
        finally:
            self._companion_dialog = None

    @_guard_slot
    def _set_hidden_browser(self, hidden: bool) -> None:
        try:
            save_settings(self.config_path, {"tools": {"browser": {"headless": bool(hidden)}}})
        except Exception as exc:  # noqa: BLE001
            self.activity.add(f"[desktop] failed to save hidden browser setting: {exc}")
            self.hidden_browser_action.blockSignals(True)
            self.hidden_browser_action.setChecked(not bool(hidden))
            self.hidden_browser_action.blockSignals(False)
            self._show_tray_message(
                tr("MyDive — браузер"),
                tr("Не удалось сохранить настройку: {}").format(exc)[:250],
                self._icon("error"),
                5000,
            )
            return
        try:
            self.cfg = Config.load(self.config_path)
        except Exception as exc:  # noqa: BLE001
            self.activity.add(f"[desktop] config reload failed: {exc}")
        self.activity.add(f"[desktop] hidden browser {'enabled' if hidden else 'disabled'}")
        try:
            self.service.restart(self.cfg)
        except Exception as exc:  # noqa: BLE001
            self.activity.add(f"[desktop] service restart failed: {exc}")
        self._show_tray_message(
            tr("MyDive — браузер"),
            tr("Скрытый браузер включён: веб-задачи выполняются невидимо.")
            if hidden
            else tr("Скрытый браузер выключен."),
            self._icon("waiting_wake"),
            4000,
        )

    @_guard_slot
    def open_guide(self) -> None:
        try:
            from ..guide import open_user_guide

            if not open_user_guide(None):
                self.activity.add("[desktop] user guide not found")
                self._show_tray_message(
                    tr("MyDive - Инструкция"),
                    tr("Не удалось открыть инструкцию: файл docs/user_guide/index.html не найден."),
                    self._icon("error"),
                    6000,
                )
        except Exception as exc:  # noqa: BLE001
            self.activity.add(f"[desktop] failed to open guide: {exc}")

    def _apply_language_change(self) -> None:
        """Rebuild translated controller UI after the interface language changes."""
        old_log_window = self._log_window
        self._log_window = None
        if old_log_window is not None:
            try:
                old_log_window.close()
            except Exception:  # noqa: BLE001
                pass
        self._build_actions()
        self._build_menu()
        self.tray.setContextMenu(self.menu)
        self.toggle_indicator_action.blockSignals(True)
        self.toggle_indicator_action.setChecked(self._indicator_enabled)
        self.toggle_indicator_action.blockSignals(False)
        self.indicator.refresh_tooltip()
        self.indicator.update()
        self._apply_state(self.indicator.state(), self.indicator.detail())
        self._refresh_child_dots()

    @_guard_slot
    def _apply_settings_saved(self) -> None:
        try:
            self.cfg = Config.load(self.config_path)
            new_language = resolve_ui_language(self.cfg.get("desktop.language", ""))
            language_changed = new_language != self._language
            if language_changed:
                self._language = set_language(new_language)
            try:
                self.child_manager.cfg = self.cfg
                self.mcp_manager.cfg = self.cfg
            except Exception:  # noqa: BLE001
                pass
            if self._log_window is not None:
                try:
                    self._log_window.set_config(self.cfg, self.config_path)
                except Exception:  # noqa: BLE001
                    pass
            self._apply_indicator_preferences()
            self._start_hotkey()
            self._apply_sync_timer()
            self.service.restart(self.cfg)
            new_companion_sig = self._companion_config_signature(self.cfg)
            if new_companion_sig != getattr(self, "_companion_config_sig", None):
                self._companion_config_sig = new_companion_sig
                companion = getattr(self, "companion", None)
                if companion is not None:
                    try:
                        companion.reload(self.cfg)
                    except Exception as exc:  # noqa: BLE001
                        self.activity.add(f"[companion] reload failed: {exc}")
            try:
                from ..sync import schedule_startup_sync

                schedule_startup_sync(self.cfg, on_log=self.activity.add, force=True)
            except Exception:  # noqa: BLE001
                pass
            if language_changed:
                self._apply_language_change()
                self._reopen_settings_tab = "system"
                dialog = self._dialog
                if dialog is not None:
                    QTimer.singleShot(0, dialog.close)
            self.pause_action.setText(tr("Пауза"))
            self._show_tray_message(
                "MyDive",
                tr("Настройки сохранены. Перезапускаю помощника."),
                self._icon("waiting_wake"),
                3000,
            )
            if self._dialog is not None:
                try:
                    self._dialog._save_status_label.setText(
                        self._dialog._save_status_label.text() + " " + tr("Помощник перезапущен.")
                    )
                except Exception:  # noqa: BLE001
                    pass
        except Exception as exc:  # noqa: BLE001
            self.activity.add(f"[desktop] applying saved settings failed: {exc}")
            write_crash_log("[desktop] applying saved settings failed: " + traceback.format_exc())

    @_guard_slot
    def open_settings(self, tab: str | None = None) -> None:
        if self._dialog is not None and self._dialog.isVisible():
            if tab:
                try:
                    self._dialog.select_tab(tab)
                except Exception:  # noqa: BLE001
                    pass
            self._dialog.raise_()
            self._dialog.activateWindow()
            return
        self.cfg = Config.load(self.config_path)
        dialog = SettingsDialog(
            self.cfg,
            self.config_path,
            initial_tab=tab,
            mcp_manager=self.mcp_manager,
        )
        dialog.setWindowIcon(self._icon(self.indicator.state()))
        dialog.settings_saved.connect(self._apply_settings_saved)
        self._dialog = dialog
        try:
            dialog.exec()
        finally:
            self._dialog = None
        reopen_tab = self._reopen_settings_tab
        self._reopen_settings_tab = None
        if reopen_tab:
            QTimer.singleShot(0, lambda: self.open_settings(tab=reopen_tab))

    @_guard_slot
    def toggle_pause(self) -> None:
        paused = self.service.toggle_pause()
        self.pause_action.setText(tr("Продолжить") if paused else tr("Пауза"))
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
        self._indicator_enabled = bool(self.cfg.get("desktop.indicator_enabled", True))
        self._indicator_auto_hide = bool(self.cfg.get("desktop.indicator_auto_hide", True))
        self._indicator_hide_delay_ms = int(self.cfg.get("desktop.indicator_hide_delay_ms", 1200))
        self._indicator_fade_ms = int(self.cfg.get("desktop.indicator_fade_ms", 450))
        self._indicator_ready_delay_ms = int(self.cfg.get("desktop.indicator_ready_delay_ms", 1800))
        if hasattr(self, "toggle_indicator_action"):
            self.toggle_indicator_action.blockSignals(True)
            self.toggle_indicator_action.setChecked(self._indicator_enabled)
            self.toggle_indicator_action.blockSignals(False)
        self.indicator.set_pill_width(width)
        self.indicator.set_opacity_level(opacity)
        self.indicator.set_muted(bool(getattr(self, "_muted", False)))
        if hasattr(self, "mute_action"):
            self.mute_action.blockSignals(True)
            self.mute_action.setChecked(bool(getattr(self, "_muted", False)))
            self.mute_action.blockSignals(False)
        if hasattr(self, "hidden_browser_action"):
            self.hidden_browser_action.blockSignals(True)
            self.hidden_browser_action.setChecked(bool(self.cfg.get("tools.browser.headless", True)))
            self.hidden_browser_action.blockSignals(False)
        if self._log_window is not None:
            self._log_window.setWindowIcon(self._icon(self.indicator.state()))
        if hasattr(self, "bound_indicator"):
            self._apply_state(self.indicator.state(), self.indicator.detail())
        else:
            _controller_update_indicator_autohide_watch(self)
        if hasattr(self, "child_dots"):
            self._refresh_child_dots()
        self._position_child_dots()

    def _config_has_indicator_enabled(self) -> bool:
        try:
            desktop = self.cfg.data.get("desktop")
            return isinstance(desktop, dict) and "indicator_enabled" in desktop
        except Exception:  # noqa: BLE001
            return False

    def _persist_indicator_enabled(self, enabled: bool) -> None:
        value = bool(enabled)
        try:
            desktop = self.cfg.data.get("desktop")
            if not isinstance(desktop, dict):
                desktop = {}
                self.cfg.data["desktop"] = desktop
            desktop["indicator_enabled"] = value
        except Exception:  # noqa: BLE001
            pass
        try:
            if self.config_path is not None and Path(self.config_path).is_file():
                save_settings(
                    Path(self.config_path),
                    {"desktop": {"indicator_enabled": value}},
                )
        except Exception as exc:  # noqa: BLE001 - runtime toggle still applies
            activity = getattr(self, "activity", None)
            if activity is not None:
                try:
                    activity.add(f"[desktop] failed to save indicator setting: {exc}")
                except Exception:  # noqa: BLE001
                    pass

    def _migrate_legacy_indicator_visibility(self) -> None:
        """Move the old QSettings indicator_visible value into config.toml once."""
        if self._config_has_indicator_enabled():
            return
        raw = self.qsettings.value("indicator_visible", None)
        if raw is None:
            return
        parsed = (
            raw
            if isinstance(raw, bool)
            else str(raw).strip().lower() in {"1", "true", "yes"}
        )
        self._persist_indicator_enabled(parsed)

    @_guard_slot
    def _on_config_reloaded(self) -> None:
        try:
            if self.config_path is not None and Path(self.config_path).is_file():
                self.cfg = Config.load(self.config_path)
        except Exception as exc:  # noqa: BLE001
            self.activity.add(f"[desktop] config reload failed: {exc}")
            return
        try:
            self.child_manager.cfg = self.cfg
            self.mcp_manager.cfg = self.cfg
        except Exception:  # noqa: BLE001
            pass
        self._apply_indicator_preferences()

    @_guard_slot
    def _set_indicator_visible(self, visible: bool) -> None:
        self._indicator_enabled = bool(visible)
        self.qsettings.setValue("indicator_visible", self._indicator_enabled)
        self._persist_indicator_enabled(self._indicator_enabled)
        if self._indicator_enabled:
            self.indicator.cancel_fade()
            self.indicator.show_with_fade()
            if (
                self._indicator_auto_hide
                and self.indicator.state() == "waiting_wake"
                and not _controller_has_active_child_sessions(self)
                and not getattr(self, "_muted", False)
            ):
                self.indicator.fade_out(self._indicator_hide_delay_ms, self._indicator_fade_ms)
        else:
            self.indicator.hide_now()
        _controller_update_indicator_autohide_watch(self)
        self._refresh_child_dots()

    def _restore_indicator(self) -> None:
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
        self._quitting = True
        try:
            if getattr(self, "_service_watchdog", None) is not None:
                self._service_watchdog.stop()
            if getattr(self, "_indicator_autohide_timer", None) is not None:
                self._indicator_autohide_timer.stop()
            self.activity.add("[desktop] quit requested")
        except Exception:  # noqa: BLE001
            pass
        try:
            if self._automation_scheduler is not None:
                self._automation_scheduler.stop()
            if self._hotkey_monitor is not None:
                self._hotkey_monitor.stop()
            companion = getattr(self, "companion", None)
            if companion is not None:
                try:
                    companion.stop()
                except Exception:  # noqa: BLE001
                    pass
            self.service.stop(timeout=3.0)
        finally:
            self.qsettings.sync()
            self.tray.hide()
            if self._log_window is not None:
                self._log_window.close()
            for child_dialog in list(self._child_detail_dialogs.values()):
                try:
                    child_dialog.close()
                except Exception:  # noqa: BLE001
                    pass
            self._child_detail_dialogs.clear()
            try:
                self.overlay.close_all()
            except Exception:  # noqa: BLE001
                pass
            try:
                self.child_manager.close()
            except Exception:  # noqa: BLE001
                pass
            try:
                self.mcp_manager.close()
            except Exception:  # noqa: BLE001
                pass
            try:
                self.child_dots.close()
            except Exception:  # noqa: BLE001
                pass
            try:
                if self._clipboard_monitor is not None:
                    self._clipboard_monitor.stop()
            except Exception:  # noqa: BLE001
                pass
            try:
                from ..webui import stop_webui_server

                stop_webui_server(self.cfg.root)
            except Exception:  # noqa: BLE001
                pass
            self.indicator.close()
            self.app.quit()


def _ensure_stdio(root: Path) -> None:
    """When launched via pythonw.exe stdio is None; redirect to logs/desktop.log."""
    if sys.stdout is not None and sys.stderr is not None:
        return
    log_dir = root / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    stream = BoundedLogStream(log_dir / "desktop.log", DEFAULT_MAX_LOG_LINES)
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
    set_language(cfg.get("desktop.language", ""))
    root = cfg.root
    _ensure_stdio(root)
    log_dir = root / "logs"
    install_crash_logging(log_dir)
    install_qt_message_handler()
    write_crash_log(
        f"MyDive {__version__} starting (frozen={bool(getattr(sys, 'frozen', False))}, pid={os.getpid()})"
    )
    atexit.register(lambda: write_crash_log("process exit (atexit)"))
    try:
        QCoreApplication.setAttribute(Qt.ApplicationAttribute.AA_ShareOpenGLContexts, True)
    except Exception:  # noqa: BLE001
        pass
    app = QApplication.instance() or QApplication(sys.argv[:1])
    app.setApplicationName("MyDive")
    app.setApplicationDisplayName("MyDive")
    app.setQuitOnLastWindowClosed(False)

    mutex = _acquire_single_instance()
    if mutex is None:
        QMessageBox.information(None, "MyDive", tr("MyDive уже запущен (иконка в системном трее)."))
        return 0

    path = Path(config_path).expanduser().resolve() if config_path else (cfg.path or (root / "config.toml"))
    if not path.is_file():
        path = root / "config.toml"

    if not QSystemTrayIcon.isSystemTrayAvailable():
        QMessageBox.warning(None, "MyDive", tr("Системный трей недоступен, но индикатор будет показан."))

    controller = DesktopController(app, path, show_settings=show_settings)
    controller._mutex = mutex  # type: ignore[attr-defined]  # keep the handle alive
    app.aboutToQuit.connect(lambda: controller.activity.add("[desktop] event loop about to quit"))
    write_crash_log("event loop starting")
    return int(app.exec())


def main() -> int:
    return run_desktop()
