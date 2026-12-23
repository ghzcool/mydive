"""Always-on-top on-screen state indicator (frameless, draggable, translucent)."""

from __future__ import annotations

import math

from PySide6.QtCore import QEasingCurve, QPoint, QPointF, QPropertyAnimation, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen
from PySide6.QtWidgets import QApplication, QToolTip, QWidget

from ..i18n import tr
from .state import child_activity_info, display_text, state_info

DEFAULT_INDICATOR_WIDTH = 240
MIN_INDICATOR_WIDTH = 180
MAX_INDICATOR_WIDTH = 460
DEFAULT_INDICATOR_OPACITY = 0.85


class IndicatorWindow(QWidget):
    """Pill-shaped overlay showing what the assistant is doing right now."""

    moved = Signal(int, int)
    geometry_changed = Signal()
    settings_requested = Signal()
    stop_requested = Signal()
    log_requested = Signal()
    mute_requested = Signal()

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setFixedSize(DEFAULT_INDICATOR_WIDTH, 46)
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self._muted = False
        self.setToolTip(self._tooltip_text())
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)

        self._state = "waiting_wake"
        self._detail = ""
        self._wake_phrase = "Алиса"
        self._context_ratio: float | None = None
        self._actions_used: int | None = None
        self._actions_total: int | None = None
        self._wait_progress: float | None = None
        self._input_level: float | None = None
        self._notice: str = ""
        self._phase = 0.0
        self._opacity_level = DEFAULT_INDICATOR_OPACITY
        self._drag_offset: QPoint | None = None
        self._timer = QTimer(self)
        self._timer.setInterval(50)
        self._timer.timeout.connect(self._tick)

        self._fade_anim = QPropertyAnimation(self, b"windowOpacity", self)
        self._fade_anim.setEasingCurve(QEasingCurve.Type.InOutQuad)
        self._fade_anim.finished.connect(self._on_fade_finished)
        self._fade_out_pending = False
        self._hide_timer = QTimer(self)
        self._hide_timer.setSingleShot(True)
        self._hide_timer.timeout.connect(self._start_fade_out)
        # Failsafe: always finish hiding even if the animation never reports finished.
        self._fade_finish_timer = QTimer(self)
        self._fade_finish_timer.setSingleShot(True)
        self._fade_finish_timer.timeout.connect(self._finish_fade_out)
        self.setWindowOpacity(self._opacity_level)

    # --- opacity / width / fade ----------------------------------------
    def pill_width(self) -> int:
        return self.width()

    def opacity_level(self) -> float:
        return self._opacity_level

    def set_pill_width(self, width: int) -> None:
        try:
            value = int(width)
        except (TypeError, ValueError):
            value = DEFAULT_INDICATOR_WIDTH
        value = max(MIN_INDICATOR_WIDTH, min(MAX_INDICATOR_WIDTH, value))
        if value != self.width():
            self.setFixedSize(value, self.height())
            self.update()

    def set_opacity_level(self, level: float) -> None:
        try:
            value = float(level)
        except (TypeError, ValueError):
            value = DEFAULT_INDICATOR_OPACITY
        self._opacity_level = max(0.25, min(1.0, value))
        if self._fade_anim.state() != QPropertyAnimation.State.Running and self.isVisible() and not self._fade_out_pending:
            self.setWindowOpacity(self._opacity_level)

    def is_fading_out(self) -> bool:
        return bool(self._fade_out_pending)

    def hide_now(self) -> None:
        self._hide_timer.stop()
        self._fade_finish_timer.stop()
        self._fade_out_pending = False
        if self._fade_anim.state() == QPropertyAnimation.State.Running:
            self._fade_anim.stop()
        self.hide()
        self.setWindowOpacity(self._opacity_level)

    def cancel_fade(self) -> None:
        self._hide_timer.stop()
        self._fade_finish_timer.stop()
        self._fade_out_pending = False
        if self._fade_anim.state() == QPropertyAnimation.State.Running:
            self._fade_anim.stop()
        if self.isVisible():
            self.setWindowOpacity(self._opacity_level)

    def show_with_fade(self, duration_ms: int = 180) -> None:
        """Show the indicator (if needed) and animate opacity up to the configured level."""
        self._hide_timer.stop()
        self._fade_finish_timer.stop()
        self._fade_out_pending = False
        if self._fade_anim.state() == QPropertyAnimation.State.Running:
            self._fade_anim.stop()
        was_visible = self.isVisible()
        current = self.windowOpacity() if was_visible else 0.0
        if was_visible and abs(current - self._opacity_level) < 0.02:
            self.setWindowOpacity(self._opacity_level)
            return
        if not was_visible:
            self.setWindowOpacity(0.0)
            self.show()
        if not was_visible:
            self.raise_()
        if duration_ms <= 0:
            self.setWindowOpacity(self._opacity_level)
            return
        self._fade_anim.stop()
        self._fade_anim.setDuration(int(duration_ms))
        self._fade_anim.setStartValue(float(current))
        self._fade_anim.setEndValue(float(self._opacity_level))
        self._fade_anim.start()

    def fade_out(self, delay_ms: int = 0, duration_ms: int = 450) -> None:
        """Fade the indicator out smoothly, optionally after a delay, then hide it."""
        self._hide_timer.stop()
        self._fade_finish_timer.stop()
        if not self.isVisible() and not self._fade_out_pending:
            return
        if self._fade_anim.state() == QPropertyAnimation.State.Running:
            self._fade_anim.stop()
        self._fade_duration_ms = max(50, int(duration_ms))
        self._fade_out_pending = True
        if delay_ms > 0:
            self._hide_timer.start(int(delay_ms))
            self._fade_finish_timer.start(int(delay_ms) + self._fade_duration_ms + 100)
        else:
            self._start_fade_out()

    def _start_fade_out(self) -> None:
        self._hide_timer.stop()
        if not self.isVisible():
            self._fade_out_pending = False
            self._fade_finish_timer.stop()
            return
        self._fade_anim.stop()
        self._fade_anim.setDuration(int(getattr(self, "_fade_duration_ms", 450)))
        self._fade_anim.setStartValue(float(self.windowOpacity()))
        self._fade_anim.setEndValue(0.0)
        self._fade_anim.start()
        self._fade_finish_timer.start(int(getattr(self, "_fade_duration_ms", 450)) + 100)

    def _finish_fade_out(self) -> None:
        if not self._fade_out_pending:
            return
        self._hide_timer.stop()
        self._fade_finish_timer.stop()
        self._fade_out_pending = False
        if self._fade_anim.state() == QPropertyAnimation.State.Running:
            self._fade_anim.stop()
        self.hide()
        self.setWindowOpacity(self._opacity_level)

    def _on_fade_finished(self) -> None:
        if self._fade_out_pending:
            self._finish_fade_out()

    # --- state ----------------------------------------------------------
    def state(self) -> str:
        return self._state

    def detail(self) -> str:
        return self._detail

    def context_ratio(self) -> float | None:
        return self._context_ratio

    def muted(self) -> bool:
        return self._muted

    def _tooltip_text(self) -> str:
        if self._muted:
            return tr(
                "MyDive — мьют: кодовое слово не слушается; нажмите на левый кружок, "
                "чтобы включить прослушивание"
            )
        return tr(
            "MyDive — перетащите, чтобы переместить; левый кружок — мьют/включить прослушивание; "
            "двойной клик — настройки; счётчик действий открывает журнал; кнопка справа — стоп"
        )

    def refresh_tooltip(self) -> None:
        self.setToolTip(self._tooltip_text())

    def set_muted(self, muted: bool) -> None:
        value = bool(muted)
        if value == self._muted:
            self.refresh_tooltip()
            return
        self._muted = value
        self.refresh_tooltip()
        if value:
            self.cancel_fade()
        self.update()

    def actions_text(self) -> str:
        if self._actions_used is None or not self._actions_total:
            return ""
        return f"{self._actions_used}/{self._actions_total}"

    def set_actions(self, used: int | None, total: int | None) -> None:
        """Show how many actions (steps) of the per-request limit have been used."""
        if used is None or total is None:
            self._actions_used = None
            self._actions_total = None
        else:
            try:
                self._actions_used = max(0, int(used))
                self._actions_total = max(0, int(total))
            except (TypeError, ValueError):
                self._actions_used = None
                self._actions_total = None
        self.update()

    def notice_text(self) -> str:
        return self._notice

    def set_notice(self, text: str) -> None:
        """Show a temporary status notice (e.g. «Готов слушать»); empty clears it."""
        value = " ".join(str(text or "").split())
        if value == self._notice:
            return
        self._notice = value
        if value:
            self._phase = 0.0
            if not self._timer.isActive():
                self._timer.start()
        elif not state_info(self._state).get("pulse"):
            self._timer.stop()
            self._phase = 0.5
        self.update()

    def wait_progress(self) -> float | None:
        return self._wait_progress

    def set_wait_progress(self, progress: float | None) -> None:
        """Set timed-wait progress (0..1) painted as the bottom fill bar; None hides it."""
        if progress is None:
            if self._wait_progress is not None:
                self._wait_progress = None
                self.update()
            return
        try:
            value = float(progress)
        except (TypeError, ValueError):
            value = 0.0
        self._wait_progress = max(0.0, min(1.0, value))
        self.update()

    def input_level(self) -> float | None:
        return self._input_level

    def set_input_level(self, level: float | None) -> None:
        """Show microphone input volume (0..1) while recording; None hides the meter."""
        if level is None:
            if self._input_level is not None:
                self._input_level = None
                self.update()
            return
        try:
            value = max(0.0, min(1.0, float(level)))
        except (TypeError, ValueError):
            value = 0.0
        self._input_level = value
        self.update()

    def set_wake_phrase(self, phrase: str | None) -> None:
        from .state import wake_display_name

        self._wake_phrase = wake_display_name(phrase)
        self.update()

    def set_context(self, ratio: float) -> None:
        """Set session context fill ratio (0..1) shown as a thin bar at the bottom."""
        try:
            value = float(ratio)
        except (TypeError, ValueError):
            value = 0.0
        self._context_ratio = max(0.0, min(1.0, value))
        self.update()

    def set_state(self, state: str, detail: str = "") -> None:
        self._state = state
        self._detail = detail or ""
        if state != "listening":
            self._wait_progress = None
            self._input_level = None
        if state != "waiting_wake":
            self._notice = ""
        info = state_info(state)
        if info.get("pulse") or self._notice:
            self._phase = 0.0
            if not self._timer.isActive():
                self._timer.start()
        else:
            self._timer.stop()
            self._phase = 0.5
        self.update()

    def _tick(self) -> None:
        self._phase = (self._phase + 0.08) % 1.0
        self.update()

    def mute_button_rect(self) -> QRectF:
        """Hit target around the left state circle: click toggles wake-word mute."""
        cy = (self.height() - 6.0) / 2.0
        return QRectF(6.0, cy - 14.0, 28.0, 28.0)

    def stop_button_rect(self) -> QRectF:
        size = 20.0
        top = (self.height() - 6.0 - size) / 2.0
        return QRectF(self.width() - 8.0 - size, top, size, size)

    def actions_badge_rect(self) -> QRectF | None:
        """Clickable used/total action counter that opens the journal."""
        text = self.actions_text()
        if not text:
            return None
        stop = self.stop_button_rect()
        font = QFont("Segoe UI", 8)
        metrics = QFontMetrics(font)
        badge_w = metrics.horizontalAdvance(text) + 12.0
        return QRectF(stop.left() - 6.0 - badge_w, stop.top() + 1.0, badge_w, 18.0)

    # --- painting -------------------------------------------------------
    def paintEvent(self, event) -> None:  # noqa: N802 - Qt API
        try:
            self._paint_indicator(event)
        except Exception:  # noqa: BLE001 - painting errors must never abort the app
            try:
                import traceback

                from .activity import write_crash_log

                write_crash_log("[indicator paint] " + traceback.format_exc())
            except Exception:  # noqa: BLE001
                pass

    def _paint_indicator(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        rect = QRectF(1.0, 1.0, self.width() - 2.0, self.height() - 2.0)
        painter.setPen(QPen(QColor(255, 255, 255, 45), 1.0))
        painter.setBrush(QColor(17, 22, 31, 232))
        painter.drawRoundedRect(rect, 22.0, 22.0)

        info = state_info(self._state)
        notice = self._notice
        if self._muted:
            color = QColor("#95A5A6")
            pulse = False
        else:
            color = QColor("#2ecc71") if notice else QColor(str(info["color"]))
            pulse = True if notice else bool(info.get("pulse"))
        cx = 20.0
        cy = (self.height() - 6.0) / 2.0

        if pulse:
            wave = 0.5 + 0.5 * math.sin(self._phase * 2.0 * math.pi)
            halo = QColor(color)
            halo.setAlpha(int(35 + 70 * wave))
            halo_radius = 12.0 + 3.0 * wave
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(halo)
            painter.drawEllipse(QPointF(cx, cy), halo_radius, halo_radius)
            dot_radius = 5.5 + 1.0 * wave
        else:
            dot_radius = 5.5
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        painter.drawEllipse(QPointF(cx, cy), dot_radius, dot_radius)
        if self._muted:
            painter.setPen(QPen(QColor("#F3F6FA"), 1.8))
            painter.drawLine(QPointF(cx - 4.0, cy - 4.0), QPointF(cx + 4.0, cy + 4.0))

        if self._muted and self._state == "waiting_wake":
            text = tr("Мьют — не слушаю")
        else:
            text = notice or display_text(self._state, self._detail, self._wake_phrase)
        font = QFont("Segoe UI", 10)
        font.setWeight(QFont.Weight.DemiBold)
        actions_text = self.actions_text()
        stop_rect = self.stop_button_rect()
        badge_rect = self.actions_badge_rect()
        badge_left_limit = badge_rect.left() - 4.0 if badge_rect is not None else stop_rect.left() - 6.0
        if actions_text and badge_rect is not None:
            actions_font = QFont("Segoe UI", 8)
            painter.setFont(actions_font)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(255, 255, 255, 28))
            painter.drawRoundedRect(badge_rect, 7.0, 7.0)
            painter.setPen(QColor("#AEBBCB"))
            painter.drawText(
                badge_rect,
                int(Qt.AlignmentFlag.AlignCenter),
                actions_text,
            )
        # Stop button (filled square)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(220, 68, 68, 220))
        painter.drawRoundedRect(stop_rect, 6.0, 6.0)
        painter.setBrush(QColor("#FFFFFF"))
        center = stop_rect.center()
        painter.drawRoundedRect(QRectF(center.x() - 3.8, center.y() - 3.8, 7.6, 7.6), 1.5, 1.5)
        if self._input_level is not None:
            meter_w = 25.6
            meter_right = badge_left_limit - 4.0
            meter_left = meter_right - meter_w
            level_color = (
                QColor("#2ecc71")
                if self._input_level < 0.65
                else QColor("#f39c12")
                if self._input_level < 0.85
                else QColor("#e74c3c")
            )
            for index, factor in enumerate((0.45, 0.75, 1.0, 0.75, 0.45)):
                full_h = 18.0 * factor
                bar_x_pos = meter_left + index * 5.2
                bar_top = cy - full_h / 2.0
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor(255, 255, 255, 40))
                painter.drawRoundedRect(QRectF(bar_x_pos, bar_top, 3.2, full_h), 1.6, 1.6)
                fill_h = max(1.6, full_h * max(0.0, min(1.0, self._input_level)))
                painter.setBrush(level_color)
                painter.drawRoundedRect(
                    QRectF(bar_x_pos, bar_top + full_h - fill_h, 3.2, fill_h),
                    1.6,
                    1.6,
                )
            text_right_limit = meter_left - 4.0
        else:
            text_right_limit = badge_left_limit
        painter.setFont(font)
        painter.setPen(QColor("#F3F6FA"))
        text_left = 37.0
        text_rect = QRectF(
            text_left,
            -3.0,
            max(10.0, text_right_limit - text_left),
            float(self.height()) - 3.0,
        )
        metrics = QFontMetrics(font)
        elided = metrics.elidedText(text, Qt.TextElideMode.ElideRight, int(max(10.0, text_rect.width())))
        painter.drawText(
            text_rect,
            int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft),
            elided,
        )

        # Bottom bar: timed-wait progress takes precedence over the session context fill.
        bar_x = 13.0
        bar_w = self.width() - 26.0
        bar_h = 3.5
        bar_y = self.height() - 8.0
        if self._wait_progress is not None:
            ratio = max(0.0, min(1.0, self._wait_progress))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(255, 255, 255, 35))
            painter.drawRoundedRect(QRectF(bar_x, bar_y, bar_w, bar_h), 1.7, 1.7)
            if ratio > 0.0:
                painter.setBrush(QColor("#56B6F7"))
                fill_w = max(bar_h, bar_w * ratio)
                painter.drawRoundedRect(QRectF(bar_x, bar_y, fill_w, bar_h), 1.7, 1.7)
        elif self._context_ratio is not None:
            ratio = max(0.0, min(1.0, self._context_ratio))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(255, 255, 255, 35))
            painter.drawRoundedRect(QRectF(bar_x, bar_y, bar_w, bar_h), 1.7, 1.7)
            if ratio > 0.0:
                if ratio < 0.5:
                    bar_color = QColor("#2ecc71")
                elif ratio < 0.75:
                    bar_color = QColor("#f39c12")
                else:
                    bar_color = QColor("#e74c3c")
                painter.setBrush(bar_color)
                fill_w = max(bar_h, bar_w * ratio)
                painter.drawRoundedRect(QRectF(bar_x, bar_y, fill_w, bar_h), 1.7, 1.7)
        painter.end()

    # --- mouse interaction ----------------------------------------------
    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            pos = event.position()
            if self.mute_button_rect().contains(pos):
                self.mute_requested.emit()
                event.accept()
                return
            if self.stop_button_rect().contains(pos):
                self.stop_requested.emit()
                event.accept()
                return
            badge = self.actions_badge_rect()
            if badge is not None and badge.contains(pos):
                self.log_requested.emit()
                event.accept()
                return
            self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
            return
        super().mousePressEvent(event)

    def moveEvent(self, event) -> None:  # noqa: N802 - Qt API
        super().moveEvent(event)
        try:
            self.geometry_changed.emit()
        except Exception:  # noqa: BLE001
            pass

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt API
        super().resizeEvent(event)
        try:
            self.geometry_changed.emit()
        except Exception:  # noqa: BLE001
            pass

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if self._drag_offset is not None and event.buttons() & Qt.MouseButton.LeftButton:
            new_pos = event.globalPosition().toPoint() - self._drag_offset
            self.move(new_pos)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and self._drag_offset is not None:
            self._drag_offset = None
            self.setCursor(Qt.CursorShape.OpenHandCursor)
            self.moved.emit(self.x(), self.y())
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            if self.mute_button_rect().contains(event.position()):
                event.accept()
                return
            self.settings_requested.emit()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def move_to_default_position(self) -> None:
        screen = QApplication.primaryScreen()
        if screen is None:
            self.move(100, 100)
            return
        geo = screen.availableGeometry()
        self.move(geo.left() + (geo.width() - self.width()) // 2, geo.bottom() - self.height() - 64)


class ChildSessionDotsWindow(QWidget):
    """Small always-on-top row of colored circles above the indicator for active child sessions."""

    session_selected = Signal(str)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.resize(24, 26)
        self._sessions: list[dict] = []
        self._circles: list[tuple[QRectF, dict]] = []
        self._phase = 0.0
        self._timer = QTimer(self)
        self._timer.setInterval(90)
        self._timer.timeout.connect(self._tick)

    def sessions(self) -> list[dict]:
        return [dict(item) for item in self._sessions]

    def set_sessions(self, sessions: list[dict] | None) -> None:
        active = [dict(item) for item in (sessions or []) if isinstance(item, dict)]
        active = [item for item in active if str(item.get("state") or "running") == "running"]
        if active == self._sessions:
            return
        self._sessions = active
        width = max(26, 10 + len(active) * 22) if active else 24
        if self.width() != width or self.height() != 26:
            self.setFixedSize(width, 26)
        self._rebuild_circles()
        if active:
            if not self.isVisible():
                self.show()
                self.raise_()
            if not self._timer.isActive():
                self._timer.start()
        else:
            self._timer.stop()
            self.hide()
        self.update()

    def _rebuild_circles(self) -> None:
        count = len(self._sessions)
        diameter = 14.0
        gap = 8.0
        total = count * diameter + max(0, count - 1) * gap
        start_x = max(5.0, (self.width() - total) / 2.0)
        y = (self.height() - diameter) / 2.0
        self._circles = [
            (QRectF(start_x + index * (diameter + gap), y, diameter, diameter), session)
            for index, session in enumerate(self._sessions)
        ]

    def circle_rects(self) -> list[QRectF]:
        return [rect for rect, _session in self._circles]

    def session_at(self, pos: QPointF) -> str:
        for rect, session in self._circles:
            probe = rect.adjusted(-3.0, -3.0, 3.0, 3.0)
            if probe.contains(pos):
                return str(session.get("session_id") or session.get("id") or "")
        return ""

    def _tick(self) -> None:
        if not self._sessions:
            self._timer.stop()
            return
        self._phase = (self._phase + 0.08) % 1.0
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt API
        try:
            self._paint_dots()
        except Exception:  # noqa: BLE001
            pass

    def _paint_dots(self) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        wave = 0.5 + 0.5 * math.sin(self._phase * 2.0 * math.pi)
        for rect, session in self._circles:
            activity = child_activity_info(session)
            color = QColor(str(activity.get("color") or "#9b59b6"))
            center = rect.center()
            halo = QColor(color)
            halo.setAlpha(int(45 + 65 * wave))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(halo)
            painter.drawEllipse(center, rect.width() / 2.0 + 3.0 + 1.5 * wave, rect.height() / 2.0 + 3.0 + 1.5 * wave)
            painter.setBrush(color)
            painter.setPen(QPen(QColor(255, 255, 255, 190), 1.2))
            painter.drawEllipse(rect)
        painter.end()

    def mouseMoveEvent(self, event) -> None:  # noqa: N802 - Qt API
        sid = self.session_at(event.position())
        if sid:
            session = next(
                (
                    item
                    for item in self._sessions
                    if str(item.get("session_id") or item.get("id") or "") == sid
                ),
                {},
            )
            activity = child_activity_info(session)
            name = str(session.get("name") or sid)
            role = tr(str(session.get("role") or "общая"))
            percent = session.get("context_percent")
            context = (
                " | " + tr("Контекст: {}%").format(int(round(float(percent or 0))))
                if percent is not None
                else ""
            )
            QToolTip.showText(
                event.globalPosition().toPoint(),
                f"{name} ({role}): {activity['label']}{context}",
                self,
            )
        else:
            QToolTip.hideText()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802 - Qt API
        QToolTip.hideText()
        super().leaveEvent(event)

    def mousePressEvent(self, event) -> None:  # noqa: N802 - Qt API
        if event.button() == Qt.MouseButton.LeftButton:
            sid = self.session_at(event.position())
            if sid:
                self.session_selected.emit(sid)
                event.accept()
                return
        super().mousePressEvent(event)
