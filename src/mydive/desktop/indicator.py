"""Always-on-top on-screen state indicator (frameless, draggable, translucent)."""

from __future__ import annotations

import math

from PySide6.QtCore import QPoint, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen
from PySide6.QtWidgets import QApplication, QWidget

from .state import display_text, state_info


class IndicatorWindow(QWidget):
    """Pill-shaped overlay showing what the assistant is doing right now."""

    moved = Signal(int, int)
    settings_requested = Signal()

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
        self.setFixedSize(300, 46)
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self.setToolTip("MyDive — перетащите, чтобы переместить; двойной клик — настройки")
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)

        self._state = "waiting_wake"
        self._detail = ""
        self._context_ratio: float | None = None
        self._phase = 0.0
        self._drag_offset: QPoint | None = None
        self._timer = QTimer(self)
        self._timer.setInterval(50)
        self._timer.timeout.connect(self._tick)

    # --- state ----------------------------------------------------------
    def state(self) -> str:
        return self._state

    def detail(self) -> str:
        return self._detail

    def context_ratio(self) -> float | None:
        return self._context_ratio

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
        info = state_info(state)
        if info.get("pulse"):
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

    # --- painting -------------------------------------------------------
    def paintEvent(self, event) -> None:  # noqa: N802 - Qt API
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        rect = QRectF(1.0, 1.0, self.width() - 2.0, self.height() - 2.0)
        painter.setPen(QPen(QColor(255, 255, 255, 45), 1.0))
        painter.setBrush(QColor(17, 22, 31, 232))
        painter.drawRoundedRect(rect, 22.0, 22.0)

        info = state_info(self._state)
        color = QColor(str(info["color"]))
        cx = 24.0
        cy = (self.height() - 6.0) / 2.0

        if info.get("pulse"):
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

        text = display_text(self._state, self._detail)
        font = QFont("Segoe UI", 10)
        font.setWeight(QFont.Weight.DemiBold)
        painter.setFont(font)
        painter.setPen(QColor("#F3F6FA"))
        text_rect = QRectF(44.0, -3.0, self.width() - 44.0 - 14.0, float(self.height()) - 3.0)
        metrics = QFontMetrics(font)
        elided = metrics.elidedText(text, Qt.TextElideMode.ElideRight, int(text_rect.width()))
        painter.drawText(
            text_rect,
            int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft),
            elided,
        )

        # Session context fill bar
        if self._context_ratio is not None:
            ratio = max(0.0, min(1.0, self._context_ratio))
            bar_x = 18.0
            bar_w = self.width() - 36.0
            bar_h = 3.5
            bar_y = self.height() - 8.0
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
            self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
            return
        super().mousePressEvent(event)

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
