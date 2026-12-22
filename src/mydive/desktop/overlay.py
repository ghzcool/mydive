"""Agent-controlled on-screen HTML overlay blocks (named «Текст» and «Картинка»).

Each block is a frameless always-on-top window with rich-text HTML content.
The user can drag any block by its body and resize it from its edges/corners;
the agent can create/update/hide any number of blocks independently and read
the current coordinates/size (in physical screen pixels) on demand.
"""

from __future__ import annotations

import base64
import html as html_lib
import io
import json
import math
import re
import threading
import time
import traceback
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from PySide6.QtCore import QEvent, QEventLoop, QObject, QPoint, QPointF, QRect, QRectF, QSize, QTimer, QUrl, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QGuiApplication, QImage, QPainter, QPalette, QPen
from PySide6.QtWidgets import QFrame, QMenu, QTextBrowser, QWidget

try:
    from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer, QVideoSink
except Exception:  # pragma: no cover - optional dependency missing in minimal setups
    QAudioOutput = None  # type: ignore[assignment]
    QMediaPlayer = None  # type: ignore[assignment]
    QVideoSink = None  # type: ignore[assignment]

from ..i18n import tr
from .activity import write_crash_log

KIND_TEXT = "text"
KIND_IMAGE = "image"
KIND_VIDEO = "video"
KIND_WEB = "web"
KIND_TITLES = {KIND_TEXT: "Текст", KIND_IMAGE: "Картинка", KIND_VIDEO: "Видео", KIND_WEB: "Сайт"}
KIND_ACCENTS = {
    KIND_TEXT: QColor("#5aa9ff"),
    KIND_IMAGE: QColor("#ffb454"),
    KIND_VIDEO: QColor("#b48cff"),
    KIND_WEB: QColor("#4fd1c5"),
}
DEFAULT_BACKGROUND = "#11161f"
DEFAULT_PADDING = 4
DEFAULT_OPACITY = 0.94
HEADER_HEIGHT = 24
FRAME_MARGIN = 2
RESIZE_MARGIN = 8
GRIP_SIZE = 18
MIN_WIDTH = 80
MIN_HEIGHT = 80
DEFAULT_TEXT_SIZE = (420, 220)
DEFAULT_IMAGE_SIZE = (480, 480)
DEFAULT_STATE_PATH = ".mydive/overlays.json"

_IMG_SRC_RE = re.compile(
    r"(<img\b[^>]*?\bsrc\s*=\s*)([\"'])(.*?)\2",
    re.IGNORECASE | re.DOTALL,
)


def normalize_kind(value: Any, default: str | None = None) -> str:
    text = str(value or "").strip().lower()
    if not text and default is not None:
        return default
    aliases = {
        "text": KIND_TEXT,
        "txt": KIND_TEXT,
        "html": KIND_TEXT,
        "текст": KIND_TEXT,
        "текстовый": KIND_TEXT,
        "image": KIND_IMAGE,
        "img": KIND_IMAGE,
        "picture": KIND_IMAGE,
        "photo": KIND_IMAGE,
        "картинка": KIND_IMAGE,
        "картинку": KIND_IMAGE,
        "изображение": KIND_IMAGE,
        "фото": KIND_IMAGE,
        "video": KIND_VIDEO,
        "movie": KIND_VIDEO,
        "clip": KIND_VIDEO,
        "ролик": KIND_VIDEO,
        "видео": KIND_VIDEO,
        "видеоролик": KIND_VIDEO,
        "web": KIND_WEB,
        "website": KIND_WEB,
        "site": KIND_WEB,
        "browser": KIND_WEB,
        "webview": KIND_WEB,
        "сайт": KIND_WEB,
        "страница": KIND_WEB,
        "веб": KIND_WEB,
        "браузер": KIND_WEB,
    }
    if text in aliases:
        return aliases[text]
    raise ValueError("kind must be 'text' (текст), 'image' (картинка), 'video' (видео) or 'web' (сайт)")


def normalize_group(value: Any) -> str:
    """Normalize an optional block group name; empty string means ungrouped."""
    text = " ".join(str(value or "").split()).strip()
    return text[:80]


ANCHOR_VALUES = ("top-left", "top-right", "bottom-left", "bottom-right")
_ANCHOR_ALIASES = {
    "top-left": "top-left",
    "top_left": "top-left",
    "topleft": "top-left",
    "tl": "top-left",
    "верх-лево": "top-left",
    "top-right": "top-right",
    "top_right": "top-right",
    "topright": "top-right",
    "tr": "top-right",
    "верх-право": "top-right",
    "bottom-left": "bottom-left",
    "bottom_left": "bottom-left",
    "bottomleft": "bottom-left",
    "bl": "bottom-left",
    "низ-лево": "bottom-left",
    "bottom-right": "bottom-right",
    "bottom_right": "bottom-right",
    "bottomright": "bottom-right",
    "br": "bottom-right",
    "низ-право": "bottom-right",
}


def normalize_anchor(value: Any, default: str = "") -> str:
    """Normalize an overlay screen-corner anchor (or empty string when unset)."""
    if value is None:
        return default
    text = str(value).strip().lower().replace(" ", "-")
    if not text:
        return default
    resolved = _ANCHOR_ALIASES.get(text)
    if resolved is None:
        raise ValueError("anchor must be one of: top-left, top-right, bottom-left, bottom-right")
    return resolved


def normalize_scroll(value: Any, default: str = "auto") -> str:
    if value is None:
        return default
    if isinstance(value, bool):
        return "always" if value else "never"
    text = str(value).strip().lower()
    if text in {"", "auto"}:
        return "auto"
    if text in {"always", "on", "yes", "true", "1", "scroll"}:
        return "always"
    if text in {"never", "off", "no", "false", "0", "none"}:
        return "never"
    raise ValueError("scroll must be one of: auto, always, never")


def _as_bool(value: Any, default: bool = True) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value).strip().lower()
    if text in {"1", "true", "yes", "on", "да", "вкл"}:
        return True
    if text in {"0", "false", "no", "off", "нет", "выкл"}:
        return False
    return bool(value)


def _parse_overlay_color(value: Any) -> QColor:
    text = str(value or "").strip()
    if not text or text.lower() in {"transparent", "none"}:
        return QColor(0, 0, 0, 0)
    rgba = re.fullmatch(r"rgba?\(\s*([0-9.]+)\s*,\s*([0-9.]+)\s*,\s*([0-9.]+)(?:\s*,\s*([0-9.]+))?\s*\)", text, re.IGNORECASE)
    if rgba:
        r, g, b = (max(0, min(255, int(round(float(rgba.group(i)))))) for i in (1, 2, 3))
        alpha = 255 if rgba.group(4) is None else max(0, min(255, int(round(float(rgba.group(4)) * 255))))
        return QColor(r, g, b, alpha)
    if re.fullmatch(r"#[0-9a-fA-F]{8}", text):
        return QColor(int(text[1:3], 16), int(text[3:5], 16), int(text[5:7], 16), int(text[7:9], 16))
    color = QColor(text)
    if not color.isValid():
        raise ValueError(f"invalid background color: {value!r}")
    return color


def _qimage_from_bytes(data: bytes) -> QImage | None:
    try:
        from PIL import Image

        with Image.open(io.BytesIO(data)) as pil_image:
            buffer = io.BytesIO()
            image = pil_image.convert("RGBA")
            image.save(buffer, format="PNG")
            qimage = QImage()
            if qimage.loadFromData(buffer.getvalue(), "PNG"):
                return qimage
    except Exception:  # noqa: BLE001
        pass
    qimage = QImage()
    if qimage.loadFromData(data):
        return qimage
    return None


def _qimage_from_path(path: Path) -> QImage | None:
    try:
        return _qimage_from_bytes(path.read_bytes())
    except OSError:
        return None


def _format_ms(ms: float) -> str:
    total = max(0, int(round(float(ms or 0) / 1000.0)))
    hours, rem = divmod(total, 3600)
    minutes, seconds = divmod(rem, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{seconds:02d}"
    return f"{minutes}:{seconds:02d}"


class _VideoView(QWidget):
    """Paints decoded video frames plus fading action icon and progress bar HUD."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setAutoFillBackground(False)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)
        self._frame: QImage | None = None
        self._sink = QVideoSink(self) if QVideoSink is not None else None
        if self._sink is not None:
            self._sink.videoFrameChanged.connect(self._on_frame)
        self._position_ms = 0
        self._duration_ms = 0
        self._progress_alpha = 0.0
        self._progress_hold_until = 0.0
        self._progress_fade_s = 0.45
        self._icon = ""
        self._icon_alpha = 0.0
        self._icon_hold_until = 0.0
        self._icon_fade_s = 0.4
        self._timer = QTimer(self)
        self._timer.setInterval(33)
        self._timer.timeout.connect(self._tick)
        self._last_tick = time.monotonic()

    @property
    def video_sink(self):
        return self._sink

    def _on_frame(self, frame: Any) -> None:
        try:
            if frame is None or not frame.isValid():
                return
            image = frame.toImage()
            if image is not None and not image.isNull():
                self._frame = image
                self.update()
        except Exception:  # noqa: BLE001 - media frame errors must not crash overlay
            pass

    def clear_frame(self) -> None:
        self._frame = None
        self.update()

    def set_progress(self, position_ms: int | float, duration_ms: int | float) -> None:
        self._position_ms = max(0, int(position_ms or 0))
        self._duration_ms = max(0, int(duration_ms or 0))
        if self._progress_alpha > 0.01:
            self.update()

    def show_progress(
        self,
        position_ms: int | float | None = None,
        duration_ms: int | float | None = None,
        *,
        hold_ms: int = 1800,
    ) -> None:
        if position_ms is not None:
            self._position_ms = max(0, int(position_ms or 0))
        if duration_ms is not None:
            self._duration_ms = max(0, int(duration_ms or 0))
        self._progress_alpha = 1.0
        self._progress_hold_until = time.monotonic() + max(0, hold_ms) / 1000.0
        self._start_timer()
        self.update()

    def show_action_icon(self, name: str, *, hold_ms: int = 850, fade_ms: int = 400) -> None:
        self._icon = str(name or "")
        self._icon_alpha = 1.0
        self._icon_hold_until = time.monotonic() + max(0, hold_ms) / 1000.0
        self._icon_fade_s = max(0.05, fade_ms / 1000.0)
        self._start_timer()
        self.update()

    def hud_state(self) -> dict[str, Any]:
        return {
            "icon": self._icon,
            "icon_alpha": round(self._icon_alpha, 3),
            "progress_alpha": round(self._progress_alpha, 3),
        }

    def _start_timer(self) -> None:
        self._last_tick = time.monotonic()
        if not self._timer.isActive():
            self._timer.start()

    def _tick(self) -> None:
        now = time.monotonic()
        dt = max(0.0, min(0.2, now - self._last_tick))
        self._last_tick = now
        icon_active = self._icon_alpha > 0.01
        progress_active = self._progress_alpha > 0.01
        if icon_active and now >= self._icon_hold_until:
            self._icon_alpha = max(0.0, self._icon_alpha - dt / self._icon_fade_s)
            if self._icon_alpha <= 0.01:
                self._icon_alpha = 0.0
                self._icon = ""
        if progress_active and now >= self._progress_hold_until:
            self._progress_alpha = max(0.0, self._progress_alpha - dt / self._progress_fade_s)
            if self._progress_alpha <= 0.01:
                self._progress_alpha = 0.0
        if self._icon_alpha <= 0.0 and self._progress_alpha <= 0.0:
            self._timer.stop()
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt API
        painter = QPainter(self)
        try:
            painter.fillRect(self.rect(), QColor(0, 0, 0))
            width, height = self.width(), self.height()
            if self._frame is not None and not self._frame.isNull() and width > 0 and height > 0:
                frame = self._frame
                scale = min(width / max(1, frame.width()), height / max(1, frame.height()))
                dw = max(1, int(round(frame.width() * scale)))
                dh = max(1, int(round(frame.height() * scale)))
                dx = (width - dw) // 2
                dy = (height - dh) // 2
                painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
                painter.drawImage(QRect(dx, dy, dw, dh), frame)
            if self._progress_alpha > 0.01:
                painter.save()
                painter.setOpacity(self._progress_alpha)
                margin = 14.0
                bar_w = max(10.0, width - 2 * margin)
                bar_h = 4.0
                bar_y = height - 14.0
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor(255, 255, 255, 70))
                painter.drawRoundedRect(QRectF(margin, bar_y, bar_w, bar_h), 2.0, 2.0)
                ratio = 0.0
                if self._duration_ms > 0:
                    ratio = max(0.0, min(1.0, self._position_ms / float(self._duration_ms)))
                fill_w = bar_w * ratio
                if fill_w > 0.5:
                    painter.setBrush(QColor(255, 255, 255, 235))
                    painter.drawRoundedRect(QRectF(margin, bar_y, fill_w, bar_h), 2.0, 2.0)
                remaining = max(0, self._duration_ms - self._position_ms)
                if self._duration_ms > 0:
                    painter.setPen(QColor(255, 255, 255, 225))
                    font = QFont("Segoe UI", 8)
                    painter.setFont(font)
                    text = f"{_format_ms(self._position_ms)} / {_format_ms(self._duration_ms)}  (-{_format_ms(remaining)})"
                    painter.drawText(
                        QRectF(margin, bar_y - 20.0, bar_w, 18.0),
                        int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter),
                        text,
                    )
                painter.restore()
            if self._icon_alpha > 0.01 and self._icon:
                painter.save()
                painter.setOpacity(self._icon_alpha)
                self._draw_icon(painter, self._icon, QPointF(width / 2.0, height - 46.0))
                painter.restore()
        finally:
            painter.end()

    @staticmethod
    def _draw_icon(painter: QPainter, name: str, center: QPointF) -> None:
        cx, cy = center.x(), center.y()
        white = QColor(255, 255, 255, 250)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(white)
        if name == "pause":
            painter.drawRoundedRect(QRectF(cx - 10.0, cy - 10.0, 6.0, 20.0), 2.0, 2.0)
            painter.drawRoundedRect(QRectF(cx + 4.0, cy - 10.0, 6.0, 20.0), 2.0, 2.0)
            return
        if name == "stop":
            painter.drawRoundedRect(QRectF(cx - 9.0, cy - 9.0, 18.0, 18.0), 3.0, 3.0)
            return
        if name in {"forward", "backward"}:
            sign = 1.0 if name == "forward" else -1.0
            for offset in (-8.0, 4.0):
                x0 = cx + sign * offset
                points = [
                    QPointF(x0 - sign * 7.0, cy - 9.0),
                    QPointF(x0 - sign * 7.0, cy + 9.0),
                    QPointF(x0 + sign * 6.0, cy),
                ]
                painter.drawPolygon(points)
            return
        if name in {"volume", "mute"}:
            painter.drawPolygon([
                QPointF(cx - 14.0, cy - 5.0),
                QPointF(cx - 8.0, cy - 5.0),
                QPointF(cx - 1.0, cy - 12.0),
                QPointF(cx - 1.0, cy + 12.0),
                QPointF(cx - 8.0, cy + 5.0),
                QPointF(cx - 14.0, cy + 5.0),
            ])
            pen = QPen(white, 2.2)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            if name == "mute":
                painter.drawLine(QPointF(cx + 4.0, cy - 6.0), QPointF(cx + 14.0, cy + 6.0))
                painter.drawLine(QPointF(cx + 14.0, cy - 6.0), QPointF(cx + 4.0, cy + 6.0))
            else:
                painter.drawArc(QRectF(cx - 1.0, cy - 7.0, 12.0, 14.0), -55 * 16, 110 * 16)
                painter.drawArc(QRectF(cx - 1.0, cy - 11.0, 20.0, 22.0), -55 * 16, 110 * 16)
            return
        if name in {"fullscreen", "fullscreen_exit"}:
            pen = QPen(white, 2.6)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            s = 11.0
            k = 6.0 if name == "fullscreen" else -6.0
            for sx, sy in ((-1, -1), (1, -1), (-1, 1), (1, 1)):
                x = cx + sx * s
                y = cy + sy * s
                painter.drawLine(QPointF(x, y), QPointF(x - sx * k, y))
                painter.drawLine(QPointF(x, y), QPointF(x, y - sy * k))
            return
        if name == "info":
            pen = QPen(white, 2.4)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawEllipse(QPointF(cx, cy), 12.0, 12.0)
            painter.setBrush(white)
            painter.drawEllipse(QPointF(cx, cy - 5.0), 1.7, 1.7)
            painter.drawLine(QPointF(cx, cy - 1.0), QPointF(cx, cy + 6.0))
            return
        # Default / "play": right-pointing white triangle.
        painter.drawPolygon([
            QPointF(cx - 8.0, cy - 11.0),
            QPointF(cx - 8.0, cy + 11.0),
            QPointF(cx + 12.0, cy),
        ])


class _HtmlContentView(QTextBrowser):
    """Read-only transparent rich-text view that resolves synthetic image URLs."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._resources: dict[str, QImage] = {}
        self._scroll_enabled = True
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setReadOnly(True)
        self.setOpenExternalLinks(False)
        self.setOpenLinks(False)
        self.setTextInteractionFlags(Qt.TextInteractionFlag.NoTextInteraction)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.viewport().setAutoFillBackground(False)
        self.setStyleSheet(
            "QTextBrowser { background: transparent; border: none; color: #F3F6FA; }"
            "QScrollBar:vertical { background: rgba(255,255,255,18); width: 9px; margin: 2px; border-radius: 4px; }"
            "QScrollBar::handle:vertical { background: rgba(255,255,255,95); border-radius: 4px; min-height: 22px; }"
            "QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0px; }"
            "QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }"
        )
        palette = self.palette()
        palette.setColor(QPalette.ColorRole.Base, Qt.GlobalColor.transparent)
        palette.setColor(QPalette.ColorRole.Text, QColor("#F3F6FA"))
        palette.setColor(QPalette.ColorRole.Window, Qt.GlobalColor.transparent)
        self.setPalette(palette)
        self.document().setDocumentMargin(0)
        self.document().setDefaultFont(QFont("Segoe UI", 10))
        self.document().setDefaultStyleSheet(
            "body { color: #F3F6FA; font-family: 'Segoe UI'; font-size: 11pt; }"
            "a { color: #7CC4FF; }"
        )

    def reset_resources(self) -> None:
        self._resources.clear()

    def register_resource(self, name: str, image: QImage) -> None:
        self._resources[name] = image

    def loadResource(self, resource_type: int, url: QUrl) -> Any:  # noqa: N802 - Qt API
        name = url.toString()
        if name in self._resources:
            return self._resources[name]
        return super().loadResource(resource_type, url)

    def set_scroll_policy(self, policy: Qt.ScrollBarPolicy, enabled: bool) -> None:
        self._scroll_enabled = bool(enabled)
        self.setVerticalScrollBarPolicy(policy)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

    def wheelEvent(self, event) -> None:  # noqa: N802 - Qt API
        if not self._scroll_enabled:
            event.ignore()
            return
        super().wheelEvent(event)


class OverlayWindow(QWidget):
    """One draggable/resizable overlay block with HTML content."""

    geometry_changed = Signal()
    hide_requested = Signal(str)
    delete_requested = Signal(str)
    window_state_changed = Signal(str)

    def __init__(
        self,
        block_id: str,
        kind: str,
        *,
        base_dir: Path | None = None,
        scroll_mode: str = "auto",
        show_header: bool = True,
        show_border: bool = True,
        group: str = "",
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.block_id = str(block_id)
        self.kind = normalize_kind(kind)
        self._base_dir = Path(base_dir) if base_dir is not None else Path.cwd()
        self._scroll_mode = normalize_scroll(scroll_mode)
        self._show_header = bool(show_header)
        self._show_border = bool(show_border)
        self._group = normalize_group(group)
        self._title_suffix = ""
        self._auto_height = False
        self._anchor = ""
        self._monitor: int | None = None
        self._margin = 16
        self._html = ""
        self._plain_text = ""
        self._image_path: Path | None = None
        self._source_image: QImage | None = None
        self._background = QColor(DEFAULT_BACKGROUND)
        self._background_css = DEFAULT_BACKGROUND
        self._background_opacity = 1.0
        self._padding = DEFAULT_PADDING
        self._show_grip = True
        self._opacity = DEFAULT_OPACITY
        self._drag_offset: QPoint | None = None
        self._resize_edges = 0
        self._resize_start_global = QPoint()
        self._resize_start_geometry = QRect()
        self._rendering = False
        self._interaction_moved = False
        self._last_interaction_moved = False
        # video state
        self._video_path = ""
        self._media_player: Any = None
        self._audio_output: Any = None
        self._video_loop = False
        self._video_volume = 100
        self._video_muted = False
        self._pending_position_ms: int | None = None
        self._video_error = ""
        # web state
        self._web_url = ""
        self._web_view: Any = None
        self._web_zoom = 1.0
        self._web_error = ""
        self._web_fallback = False
        self._web_transparent = False
        # fullscreen state
        self._is_fullscreen = False
        self._saved_geometry: QRect | None = None
        self._saved_header_visible: bool | None = None
        self._saved_border_visible: bool | None = None
        self._saved_physical_size: tuple[int, int] | None = None
        self._saved_last_dpr = 0.0
        self._saved_last_screen: Any = None
        self._last_dpr = 0.0
        self._last_screen: Any = None
        self._physical_size: tuple[int, int] | None = None
        self._dpi_guard = False
        self._connected_window: Any = None

        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setMinimumSize(MIN_WIDTH, MIN_HEIGHT)
        self.setMouseTracking(True)
        self.setWindowOpacity(self._opacity)

        self._view = _HtmlContentView(self)
        self._view.document().setDocumentMargin(float(self._padding))
        self._view.setGeometry(FRAME_MARGIN, HEADER_HEIGHT, 100, 100)
        self._view.viewport().setCursor(Qt.CursorShape.SizeAllCursor)
        self._view.viewport().installEventFilter(self)
        self._video_view = _VideoView(self)
        self._video_view.setGeometry(FRAME_MARGIN, HEADER_HEIGHT, 100, 100)
        self._video_view.setCursor(Qt.CursorShape.SizeAllCursor)
        self._video_view.installEventFilter(self)
        self._video_view.hide()
        self._apply_scroll_policy()
        self._layout_view()
        self._update_content_visibility()
        self._last_screen = self._current_screen()
        self._last_dpr = self._current_dpr()

    def scroll_mode(self) -> str:
        return self._scroll_mode

    def show_header(self) -> bool:
        return self._show_header

    def show_border(self) -> bool:
        return self._show_border

    def _content_margins(self) -> tuple[int, int, int, int]:
        """Return (left, top, width, height) for content views honoring header and border."""
        margin = FRAME_MARGIN if self._show_border else 0
        top = HEADER_HEIGHT if self._show_header else margin
        content_w = max(10, self.width() - 2 * margin)
        content_h = max(10, self.height() - top - margin)
        return margin, top, content_w, content_h

    def group(self) -> str:
        return self._group

    def set_group(self, group: Any) -> None:
        self._group = normalize_group(group)

    def background_opacity(self) -> float:
        return float(self._background_opacity)

    def padding(self) -> int:
        return int(self._padding)

    def show_grip(self) -> bool:
        return bool(self._show_grip)

    def web_transparent(self) -> bool:
        return bool(self._web_transparent)

    def set_web_transparent(self, enabled: Any) -> None:
        """Enable per-pixel alpha for a web block so a transparent page shows the desktop."""
        value = _as_bool(enabled, False)
        if value == self._web_transparent:
            if self._web_view is not None:
                self._apply_web_transparency()
            return
        self._web_transparent = value
        self._apply_web_transparency()
        self.update()

    def _apply_web_transparency(self) -> None:
        view = self._web_view
        if view is None or self.kind != KIND_WEB:
            return
        transparent = bool(self._web_transparent)
        try:
            from PySide6.QtGui import QPalette as _QPalette

            view.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, transparent)
            view.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, transparent)
            if transparent:
                view.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, False)
            view.setAutoFillBackground(False)
            view.setStyleSheet("background: transparent; border: none;" if transparent else "")
            if transparent:
                palette = view.palette()
                palette.setColor(_QPalette.ColorRole.Window, QColor(0, 0, 0, 0))
                palette.setColor(_QPalette.ColorRole.Base, QColor(0, 0, 0, 0))
                view.setPalette(palette)
            else:
                try:
                    view.setPalette(view.style().standardPalette())
                except Exception:  # noqa: BLE001
                    pass
            try:
                page = view.page()
                page.setBackgroundColor(QColor(0, 0, 0, 0) if transparent else QColor(Qt.GlobalColor.white))
            except Exception:  # noqa: BLE001
                pass
            # Qt WebEngine creates internal render/focus child widgets; make them
            # transparent too so the compositor keeps per-pixel alpha.
            for child in view.findChildren(QWidget):
                child.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, transparent)
                child.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, transparent)
                if transparent:
                    child.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, False)
                child.setAutoFillBackground(False)
        except Exception:  # noqa: BLE001 - transparency must never break web blocks
            pass
        try:
            view.update()
        except Exception:  # noqa: BLE001
            pass

    def set_padding(self, value: Any) -> None:
        try:
            padding = max(0, int(value))
        except (TypeError, ValueError) as exc:
            raise ValueError(f"invalid padding: {value!r}") from exc
        if padding == self._padding:
            return
        self._padding = padding
        self._view.document().setDocumentMargin(float(padding))
        self._apply_content_layout()
        if self._image_path is not None:
            self._render_content()
        self.update()

    def set_grip(self, visible: Any) -> None:
        self._show_grip = _as_bool(visible, True)
        self.update()

    def auto_height(self) -> bool:
        return bool(self._auto_height)

    def anchor(self) -> str:
        return self._anchor

    def monitor(self) -> int | None:
        return self._monitor

    def margin(self) -> int:
        return int(self._margin)

    def configure_layout(
        self,
        *,
        auto_height: Any = None,
        anchor: Any = None,
        monitor: Any = None,
        margin: Any = None,
    ) -> None:
        if auto_height is not None:
            self._auto_height = _as_bool(auto_height, False)
        if anchor is not None:
            self._anchor = normalize_anchor(anchor)
        if monitor is not None and str(monitor).strip() != "":
            try:
                value = int(monitor)
            except (TypeError, ValueError) as exc:
                raise ValueError(f"invalid monitor: {monitor!r}") from exc
            if value < 1:
                raise ValueError("monitor must be a 1-based monitor index (>= 1)")
            self._monitor = value
        if margin is not None and str(margin).strip() != "":
            try:
                value = max(0, int(margin))
            except (TypeError, ValueError) as exc:
                raise ValueError(f"invalid margin: {margin!r}") from exc
            self._margin = value

    def content_height_for_width(self, logical_width: int | None = None) -> int:
        """Return the window height needed to fit the current text/HTML content."""
        if self.kind != KIND_TEXT:
            return max(MIN_HEIGHT, int(self.height()))
        width = max(MIN_WIDTH, int(logical_width if logical_width is not None else self.width()))
        margin = FRAME_MARGIN if self._show_border else 0
        base_top = HEADER_HEIGHT if self._show_header else margin
        content_w = max(10, width - 2 * margin)
        document = self._view.document()
        document.setTextWidth(max(10, content_w))
        doc_height = float(document.documentLayout().documentSize().height())
        total = base_top + int(math.ceil(doc_height)) + 2 + margin
        return max(MIN_HEIGHT, total)

    def fit_height_to_content(
        self,
        *,
        width: int | None = None,
        max_height: int | None = None,
    ) -> int:
        """Resize the text block to its rendered content height and return actual height."""
        width_value = max(MIN_WIDTH, int(width if width is not None else self.width()))
        desired = self.content_height_for_width(width_value)
        if max_height is not None:
            desired = max(MIN_HEIGHT, min(int(max_height), desired))
        if width_value != self.width() or desired != self.height():
            self._dpi_guard = True
            try:
                self.resize(width_value, desired)
            finally:
                self._dpi_guard = False
            self._layout_view()
            screen = self._current_screen()
            dpr = self._current_dpr()
            self._last_screen = screen
            self._last_dpr = dpr
            self._physical_size = (
                int(round(self.width() * dpr)),
                int(round(self.height() * dpr)),
            )
        return int(self.height())

    def title_suffix(self) -> str:
        return self._title_suffix

    def background_css(self) -> str:
        return self._background_css

    def opacity(self) -> float:
        return self._opacity

    def state_geometry(self) -> QRect:
        if self._is_fullscreen and self._saved_geometry is not None:
            return QRect(self._saved_geometry)
        return QRect(self.geometry())

    def state_header(self) -> bool:
        if self._is_fullscreen and self._saved_header_visible is not None:
            return bool(self._saved_header_visible)
        return self._show_header

    def state_border(self) -> bool:
        if self._is_fullscreen and self._saved_border_visible is not None:
            return bool(self._saved_border_visible)
        return self._show_border

    def is_fullscreen(self) -> bool:
        return bool(self._is_fullscreen)

    def _current_screen(self):
        screen = None
        try:
            screen = QGuiApplication.screenAt(self.frameGeometry().center())
        except Exception:  # noqa: BLE001
            screen = None
        if screen is None:
            try:
                screen = self.screen()
            except Exception:  # noqa: BLE001
                screen = None
        if screen is None:
            screen = QGuiApplication.primaryScreen()
        return screen

    def _actual_dpr(self) -> float:
        """Return the DPR the window is actually painted with (not a stale screen guess)."""
        try:
            handle = self.windowHandle()
        except Exception:  # noqa: BLE001
            handle = None
        if handle is not None:
            try:
                value = float(handle.devicePixelRatio())
                if value >= 0.5:
                    return value
            except Exception:  # noqa: BLE001
                pass
        try:
            value = float(self.devicePixelRatioF())
            if value >= 0.5:
                return value
        except Exception:  # noqa: BLE001
            pass
        screen = self._current_screen()
        if screen is not None:
            try:
                return max(0.5, float(screen.devicePixelRatio()))
            except Exception:  # noqa: BLE001
                pass
        return 1.0

    def _current_dpr(self) -> float:
        return self._actual_dpr()

    def _max_logical_size(self) -> tuple[int, int]:
        screen = self._current_screen()
        if screen is None:
            return (16384, 16384)
        try:
            geo = screen.geometry()
            return (max(MIN_WIDTH, int(geo.width())), max(MIN_HEIGHT, int(geo.height())))
        except Exception:  # noqa: BLE001
            return (16384, 16384)

    def _snapshot_physical_size(self) -> None:
        dpr = self._current_dpr()
        self._last_dpr = dpr
        self._last_screen = self._current_screen()
        self._physical_size = (
            int(round(self.width() * dpr)),
            int(round(self.height() * dpr)),
        )

    def _clamp_to_screen(self) -> bool:
        if self._dpi_guard:
            return False
        max_w, max_h = self._max_logical_size()
        new_w = max(MIN_WIDTH, min(max_w, self.width()))
        new_h = max(MIN_HEIGHT, min(max_h, self.height()))
        if new_w == self.width() and new_h == self.height():
            return False
        self._dpi_guard = True
        try:
            self.resize(new_w, new_h)
        finally:
            self._dpi_guard = False
        return True

    def _enforce_physical_size(self, new_dpr: float, screen: Any = None) -> bool:
        """Resize the logical window so its physical pixel size stays invariant."""
        if self._physical_size is None or self._is_fullscreen:
            return False
        new_dpr = max(0.5, float(new_dpr))
        max_w, max_h = self._max_logical_size()
        if screen is not None:
            try:
                geo = screen.geometry()
                max_w, max_h = max(MIN_WIDTH, int(geo.width())), max(MIN_HEIGHT, int(geo.height()))
            except Exception:  # noqa: BLE001
                pass
        target_w = max(MIN_WIDTH, min(max_w, int(round(self._physical_size[0] / new_dpr))))
        target_h = max(MIN_HEIGHT, min(max_h, int(round(self._physical_size[1] / new_dpr))))
        if target_w == self.width() and target_h == self.height():
            return False
        self._dpi_guard = True
        try:
            self.resize(target_w, target_h)
        finally:
            self._dpi_guard = False
        return True

    def _handle_dpi_change(self, new_dpr: float, screen: Any = None) -> None:
        """Keep the physical pixel size constant when crossing monitors with a different DPI."""
        new_dpr = max(0.5, float(new_dpr))
        if self._dpi_guard:
            return
        old_dpr = self._last_dpr if self._last_dpr > 0 else new_dpr
        if self._physical_size is None:
            self._physical_size = (
                max(1, int(round(self.width() * old_dpr))),
                max(1, int(round(self.height() * old_dpr))),
            )
        self._last_dpr = new_dpr
        if screen is not None:
            self._last_screen = screen
        # The remembered physical size is authoritative: never re-snapshot it here,
        # otherwise rounding (or Qt's own WM_DPICHANGED geometry update) can make the
        # block grow/shrink on every monitor crossing.
        self._enforce_physical_size(new_dpr, screen=screen)

    def _sync_dpi_from_screen(self) -> None:
        if self._dpi_guard:
            return
        screen = self._current_screen()
        dpr = self._actual_dpr()
        if self._last_screen is None:
            self._last_screen = screen
            self._last_dpr = dpr
            if self._physical_size is None:
                self._physical_size = (
                    int(round(self.width() * dpr)),
                    int(round(self.height() * dpr)),
                )
            return
        if screen is not self._last_screen or (
            self._last_dpr > 0 and abs(dpr - self._last_dpr) >= 0.001
        ):
            self._handle_dpi_change(dpr, screen=screen)
            return
        # While dragging, Qt/Windows may deliver its own DPI-scaled geometry; keep
        # enforcing the remembered physical size so the block never grows/shrinks.
        if self._drag_offset is not None and self._physical_size is not None:
            self._enforce_physical_size(dpr, screen=screen)

    def _header_height(self) -> int:
        return HEADER_HEIGHT if self._show_header else 0

    def set_header(self, visible: bool) -> None:
        value = bool(visible)
        if value == self._show_header:
            return
        self._show_header = value
        self._apply_content_layout()
        if self._image_path is not None:
            self._render_content()
        self.update()

    def set_border(self, visible: bool) -> None:
        value = bool(visible)
        if value == self._show_border:
            return
        self._show_border = value
        self._apply_content_layout()
        if self._image_path is not None:
            self._render_content()
        self.update()

    def _apply_content_layout(self) -> None:
        self._layout_view()
        self._update_content_visibility()

    def set_scroll_mode(self, mode: str) -> None:
        self._scroll_mode = normalize_scroll(mode)
        self._apply_scroll_policy()

    def _apply_scroll_policy(self) -> None:
        if self.kind == KIND_VIDEO or (
            self.kind == KIND_WEB and not self._web_fallback
        ) or self._image_path is not None or self._scroll_mode == "never":
            self._view.set_scroll_policy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff, enabled=False)
        elif self._scroll_mode == "always":
            self._view.set_scroll_policy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn, enabled=True)
        else:
            self._view.set_scroll_policy(Qt.ScrollBarPolicy.ScrollBarAsNeeded, enabled=True)

    def is_scrollable(self) -> bool:
        if self.kind == KIND_VIDEO or (self.kind == KIND_WEB and not self._web_fallback):
            return False
        return bool(
            self._view._scroll_enabled and self._view.verticalScrollBar().maximum() > 0
        )

    def scroll_state(self) -> tuple[int, int]:
        if self.kind == KIND_VIDEO or (self.kind == KIND_WEB and not self._web_fallback):
            return 0, 0
        bar = self._view.verticalScrollBar()
        return int(bar.value()), int(bar.maximum())

    def scroll(
        self,
        *,
        direction: Any = "down",
        amount: Any = None,
        position: Any = None,
        percent: Any = None,
    ) -> dict[str, Any]:
        """Scroll block content programmatically (HTML text/image blocks)."""
        if self.kind == KIND_VIDEO:
            raise ValueError("video blocks do not scroll")
        if self.kind == KIND_WEB and not self._web_fallback:
            if self._web_view is None:
                raise RuntimeError("web view is not available")
            # Web pages scroll inside the embedded browser; use web action='scroll' for details.
            delta = 0
            page_height = 0
            current = 0
            viewport = max(1, int(self._web_view.height()))
            try:
                callback_value = self._run_web_js_sync(
                    "JSON.stringify({y: window.scrollY || 0, h: document.documentElement.scrollHeight || 0, vh: window.innerHeight || 0})",
                    timeout_ms=3000,
                )
                if isinstance(callback_value, str) and callback_value:
                    data = json.loads(callback_value)
                    current = int(data.get("y") or 0)
                    page_height = int(data.get("h") or 0)
                    viewport = max(1, int(data.get("vh") or viewport))
            except Exception:
                viewport = max(1, int(self._web_view.height()))
            step = max(40, int(viewport * 0.7))
            if position is not None:
                target = max(0, int(float(position)))
            elif percent is not None:
                maximum = max(0, page_height - self._web_view.height())
                target = int(round(maximum * max(0.0, min(100.0, float(percent))) / 100.0))
            else:
                direction_text = str(direction or "down").strip().lower()
                if direction_text in {"top", "start"}:
                    target = 0
                elif direction_text in {"bottom", "end"}:
                    target = max(0, page_height - self._web_view.height())
                else:
                    if amount is None:
                        step_amount = step
                    else:
                        try:
                            step_amount = int(float(amount))
                        except (TypeError, ValueError):
                            step_amount = step
                    if direction_text in {"up", "page_up"}:
                        delta = -abs(step_amount)
                    else:
                        delta = abs(step_amount)
                    target = current + delta
            try:
                self._web_view.page().runJavaScript(f"window.scrollTo(0, {int(target)});")
            except Exception:
                pass
            self._web_view.update()
            return {"scroll_value": int(target), "scroll_max": max(0, page_height - self._web_view.height())}
        bar = self._view.verticalScrollBar()
        maximum = int(bar.maximum())
        current = int(bar.value())
        direction_text = str(direction or "down").strip().lower()
        if position is not None:
            target = int(float(position))
        elif percent is not None:
            target = int(round(maximum * max(0.0, min(100.0, float(percent))) / 100.0))
        else:
            if amount is None:
                step = max(40, int(self._view.viewport().height() * 0.7))
            else:
                try:
                    step = abs(int(float(amount)))
                except (TypeError, ValueError):
                    step = max(40, int(self._view.viewport().height() * 0.7))
            if direction_text in {"top", "start"}:
                target = 0
            elif direction_text in {"bottom", "end"}:
                target = maximum
            elif direction_text in {"up", "page_up"}:
                target = current - step
            else:
                target = current + step
        target = max(0, min(maximum, int(target)))
        bar.setValue(target)
        return {"scroll_value": int(bar.value()), "scroll_max": maximum}

    # --- content -------------------------------------------------------
    def _kind_title(self) -> str:
        base = KIND_TITLES.get(self.kind, self.kind)
        if self._title_suffix:
            return f"{base} · {self._title_suffix}"
        return base

    def set_title(self, title: str | None) -> None:
        self._title_suffix = " ".join(str(title or "").split())[:80]
        self.update()

    def title_text(self) -> str:
        return self._kind_title()

    def set_style(
        self,
        background: str | None = None,
        opacity: float | None = None,
        background_opacity: float | None = None,
    ) -> None:
        if background is not None:
            text = str(background).strip()
            color = _parse_overlay_color(text)
            self._background = color
            self._background_css = text
        if opacity is not None:
            try:
                value = float(opacity)
            except (TypeError, ValueError) as exc:
                raise ValueError(f"invalid opacity: {opacity!r}") from exc
            self._opacity = max(0.0, min(1.0, value))
            self.setWindowOpacity(self._opacity)
        if background_opacity is not None:
            try:
                value = float(background_opacity)
            except (TypeError, ValueError) as exc:
                raise ValueError(f"invalid background_opacity: {background_opacity!r}") from exc
            self._background_opacity = max(0.0, min(1.0, value))
        self.update()

    def set_content(
        self,
        *,
        html: str | None = None,
        text: str | None = None,
        image_path: Path | None = None,
        video_path: str | Path | None = None,
        url: str | None = None,
        autoplay: bool = True,
        loop: bool | None = None,
        volume: float | int | None = None,
        muted: bool | None = None,
        position_s: float | int | None = None,
        zoom: float | None = None,
    ) -> None:
        if video_path is not None:
            if self.kind != KIND_VIDEO:
                raise ValueError("video_path is only valid for kind='video' blocks")
            self._image_path = None
            self._source_image = None
            self._html = ""
            self._plain_text = ""
            self.set_video_source(
                str(video_path),
                autoplay=autoplay,
                loop=loop,
                volume=volume,
                muted=muted,
                position_s=position_s,
            )
            return
        if url is not None:
            if self.kind != KIND_WEB:
                raise ValueError("url is only valid for kind='web' blocks")
            self._image_path = None
            self._source_image = None
            self._html = ""
            self._plain_text = ""
            self._web_load(str(url), zoom=zoom)
            return
        if self.kind in {KIND_VIDEO, KIND_WEB}:
            raise ValueError(f"kind='{self.kind}' blocks require {'video_path' if self.kind == KIND_VIDEO else 'url'}")
        if image_path is not None:
            self._image_path = Path(image_path)
            self._source_image = _qimage_from_path(self._image_path)
            if self._source_image is None:
                raise ValueError(f"could not load image file: {self._image_path}")
            self._html = ""
            self._plain_text = ""
        elif html is not None:
            self._image_path = None
            self._source_image = None
            self._plain_text = ""
            self._html = str(html)
        elif text is not None:
            self._image_path = None
            self._source_image = None
            self._html = ""
            escaped = html_lib.escape(str(text)).replace("\n", "<br>")
            self._plain_text = escaped
        else:
            return
        self._apply_scroll_policy()
        self._render_content()

    def has_image(self) -> bool:
        return self._image_path is not None

    def image_path(self) -> str:
        return str(self._image_path) if self._image_path is not None else ""

    def has_video(self) -> bool:
        return self.kind == KIND_VIDEO and bool(self._video_path)

    def video_path(self) -> str:
        return self._video_path

    def has_web(self) -> bool:
        return self.kind == KIND_WEB

    def web_url(self) -> str:
        if self._web_view is not None:
            try:
                current = self._web_view.url().toString()
                if current and current != "about:blank":
                    return current
            except Exception:  # noqa: BLE001
                pass
        return self._web_url

    def html_content(self) -> str:
        if self._image_path is not None:
            return f'<img src="{self._image_path.as_posix()}" />'
        if self.kind == KIND_VIDEO:
            return f'<video src="{self._video_path}" />'
        if self.kind == KIND_WEB:
            return f'<iframe src="{self._web_url}" />'
        return self._plain_text or self._html

    # --- video playback ------------------------------------------------
    def _ensure_player(self) -> Any:
        if self._media_player is not None:
            return self._media_player
        if QMediaPlayer is None or QAudioOutput is None:
            raise RuntimeError("QtMultimedia is not available; install PySide6-Addons")
        player = QMediaPlayer(self)
        audio = QAudioOutput(self)
        player.setAudioOutput(audio)
        sink = self._video_view.video_sink
        if sink is not None:
            player.setVideoSink(sink)
        player.positionChanged.connect(self._on_video_position_changed)
        player.durationChanged.connect(self._on_video_duration_changed)
        player.mediaStatusChanged.connect(self._on_video_media_status)
        player.errorOccurred.connect(self._on_video_error)
        audio.setVolume(max(0.0, min(1.0, self._video_volume / 100.0)))
        audio.setMuted(self._video_muted)
        self._media_player = player
        self._audio_output = audio
        return player

    def _on_video_position_changed(self, position: int) -> None:
        duration = int(self._media_player.duration()) if self._media_player is not None else 0
        self._video_view.set_progress(int(position), duration)

    def _on_video_duration_changed(self, duration: int) -> None:
        position = int(self._media_player.position()) if self._media_player is not None else 0
        self._video_view.set_progress(position, int(duration))
        if self._pending_position_ms is not None and self._media_player is not None and int(duration) > 0:
            target = max(0, min(int(duration), int(self._pending_position_ms)))
            self._pending_position_ms = None
            self._media_player.setPosition(target)
            self._video_view.set_progress(target, int(duration))
            self._video_view.show_progress(target, int(duration))

    def _on_video_media_status(self, status: Any) -> None:
        if self._media_player is None:
            return
        if self._pending_position_ms is not None and status in {
            QMediaPlayer.MediaStatus.LoadedMedia,
            QMediaPlayer.MediaStatus.BufferedMedia,
        }:
            duration = int(self._media_player.duration())
            target = int(self._pending_position_ms)
            if duration > 0:
                target = max(0, min(duration, target))
            self._pending_position_ms = None
            self._media_player.setPosition(target)
            self._video_view.set_progress(target, duration)
            self._video_view.show_progress(target, duration)

    def _on_video_error(self, error: Any, error_string: str = "") -> None:
        try:
            self._video_error = str(error_string or error)
        except Exception:  # noqa: BLE001
            self._video_error = "video playback error"

    @staticmethod
    def _video_url_from_source(source: str) -> QUrl:
        text = str(source or "").strip()
        if re.match(r"^(?:https?|rtsp|rtmps?|ftp)://", text, re.IGNORECASE) or text.lower().startswith("file:"):
            return QUrl(text)
        return QUrl.fromLocalFile(text)

    def set_video_source(
        self,
        source: str,
        *,
        autoplay: bool = True,
        loop: bool | None = None,
        volume: float | int | None = None,
        muted: bool | None = None,
        position_s: float | int | None = None,
    ) -> None:
        player = self._ensure_player()
        self._video_path = str(source or "").strip()
        self._video_error = ""
        if loop is not None:
            self._video_loop = bool(loop)
        if volume is not None:
            try:
                self._video_volume = max(0, min(100, int(round(float(volume)))))
            except (TypeError, ValueError):
                pass
        if muted is not None:
            self._video_muted = bool(muted)
        player.stop()
        self._video_view.clear_frame()
        try:
            player.setLoops(QMediaPlayer.Loops.Infinite if self._video_loop else 1)
        except Exception:  # noqa: BLE001
            pass
        if self._audio_output is not None:
            self._audio_output.setVolume(max(0.0, min(1.0, self._video_volume / 100.0)))
            self._audio_output.setMuted(self._video_muted)
        self._pending_position_ms = None
        if position_s is not None:
            try:
                self._pending_position_ms = max(0, int(round(float(position_s) * 1000.0)))
            except (TypeError, ValueError):
                self._pending_position_ms = None
        player.setSource(self._video_url_from_source(self._video_path))
        duration = int(player.duration()) if player is not None else 0
        pos_ms = self._pending_position_ms or 0
        self._video_view.set_progress(pos_ms, duration)
        self._video_view.show_progress(pos_ms, duration)
        self._update_content_visibility()
        self._layout_view()
        if autoplay:
            player.play()
            self._video_view.show_action_icon("play")
        elif self._pending_position_ms is not None and player is not None:
            try:
                player.setPosition(self._pending_position_ms)
            except Exception:  # noqa: BLE001
                pass

    def configure_video(
        self,
        *,
        loop: bool | None = None,
        volume: float | int | None = None,
        muted: bool | None = None,
        autoplay: bool | None = None,
        position: float | int | None = None,
    ) -> dict[str, Any]:
        player = self._ensure_player()
        if loop is not None:
            self._video_loop = bool(loop)
            try:
                player.setLoops(QMediaPlayer.Loops.Infinite if self._video_loop else 1)
            except Exception:  # noqa: BLE001
                pass
        if volume is not None or muted is not None:
            if volume is not None:
                try:
                    self._video_volume = max(0, min(100, int(round(float(volume)))))
                except (TypeError, ValueError):
                    pass
            if muted is not None:
                self._video_muted = bool(muted)
            if self._audio_output is not None:
                self._audio_output.setVolume(max(0.0, min(1.0, self._video_volume / 100.0)))
                self._audio_output.setMuted(self._video_muted)
        if position is not None:
            self.video_control("seek", position=position)
        if autoplay is True:
            self.video_control("play")
        elif autoplay is False:
            self.video_control("pause")
        return self.video_status()

    def video_status(self) -> dict[str, Any]:
        player = self._media_player
        playing = False
        paused = False
        position_ms = 0
        duration_ms = 0
        if player is not None:
            try:
                state = player.playbackState()
                playing = state == QMediaPlayer.PlaybackState.PlayingState
                paused = state == QMediaPlayer.PlaybackState.PausedState
            except Exception:  # noqa: BLE001
                pass
            try:
                position_ms = int(player.position())
            except Exception:  # noqa: BLE001
                position_ms = 0
            try:
                duration_ms = int(player.duration())
            except Exception:  # noqa: BLE001
                duration_ms = 0
        volume = self._video_volume
        muted = self._video_muted
        if self._audio_output is not None:
            try:
                volume = int(round(float(self._audio_output.volume()) * 100.0))
            except Exception:  # noqa: BLE001
                pass
            try:
                muted = bool(self._audio_output.isMuted())
            except Exception:  # noqa: BLE001
                pass
        remaining_ms = max(0, duration_ms - position_ms) if duration_ms > 0 else 0
        ratio = (position_ms / float(duration_ms)) if duration_ms > 0 else 0.0
        return {
            "video_path": self._video_path,
            "playing": bool(playing),
            "paused": bool(paused),
            "position": round(position_ms / 1000.0, 2),
            "duration": round(duration_ms / 1000.0, 2),
            "remaining": round(remaining_ms / 1000.0, 2),
            "position_text": _format_ms(position_ms),
            "duration_text": _format_ms(duration_ms),
            "remaining_text": _format_ms(remaining_ms),
            "progress": round(max(0.0, min(1.0, ratio)), 4),
            "volume": max(0, min(100, int(volume))),
            "muted": bool(muted),
            "fullscreen": bool(self._is_fullscreen),
            "loop": bool(self._video_loop),
            "video_error": self._video_error,
        }

    @staticmethod
    def _parse_time_value(value: Any) -> float | None:
        if value is None or value == "":
            return None
        if isinstance(value, (int, float)):
            return float(value)
        text = str(value).strip().replace(",", ".")
        if ":" in text:
            parts = text.split(":")
            try:
                numbers = [float(part) for part in parts]
            except ValueError:
                return None
            total = 0.0
            for number in numbers:
                total = total * 60.0 + number
            return total
        try:
            return float(text)
        except ValueError:
            return None

    def _video_show_hud(self, icon: str) -> None:
        player = self._media_player
        pos = int(player.position()) if player is not None else 0
        dur = int(player.duration()) if player is not None else 0
        self._video_view.set_progress(pos, dur)
        self._video_view.show_progress(pos, dur)
        self._video_view.show_action_icon(icon)

    def video_control(self, action: str, **kwargs: Any) -> dict[str, Any]:
        op = str(action or "status").strip().lower()
        if self.kind != KIND_VIDEO:
            raise ValueError(f"block '{self.block_id}' is not a video block")
        player = self._ensure_player()
        if op in {"play", "resume"}:
            player.play()
            self._video_show_hud("play")
        elif op == "pause":
            player.pause()
            self._video_show_hud("pause")
        elif op in {"toggle", "play_pause"}:
            if player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
                player.pause()
                self._video_show_hud("pause")
            else:
                player.play()
                self._video_show_hud("play")
        elif op == "stop":
            player.stop()
            self._pending_position_ms = None
            self._video_show_hud("stop")
        elif op in {"seek", "seek_to", "seek_by", "seek_relative"}:
            duration_ms = max(0, int(player.duration()))
            current_ms = max(0, int(player.position()))
            target_ms: int | None = None
            percent = kwargs.get("percent")
            if percent is not None:
                try:
                    pct = max(0.0, min(100.0, float(percent)))
                except (TypeError, ValueError):
                    pct = 0.0
                if op in {"seek_by", "seek_relative"}:
                    target_ms = current_ms + int(round(duration_ms * pct / 100.0))
                else:
                    target_ms = int(round(duration_ms * pct / 100.0))
            else:
                raw = kwargs.get("position", kwargs.get("seconds", kwargs.get("delta", kwargs.get("value"))))
                seconds = self._parse_time_value(raw)
                if seconds is None:
                    raise ValueError("seek requires 'position'/'seconds', 'delta' for seek_by, or 'percent'")
                if op in {"seek_by", "seek_relative"}:
                    target_ms = current_ms + int(round(seconds * 1000.0))
                else:
                    target_ms = int(round(seconds * 1000.0))
            if duration_ms > 0:
                target_ms = max(0, min(duration_ms, int(target_ms)))
            else:
                target_ms = max(0, int(target_ms))
            self._pending_position_ms = None
            if duration_ms <= 0:
                self._pending_position_ms = target_ms
            player.setPosition(target_ms)
            self._video_view.set_progress(target_ms, duration_ms)
            icon = "forward" if target_ms >= current_ms else "backward"
            self._video_show_hud(icon)
        elif op in {"volume", "set_volume"}:
            raw = kwargs.get("volume", kwargs.get("level", kwargs.get("value")))
            if raw is None:
                raise ValueError("volume action requires 'volume' (0-100)")
            try:
                level = max(0, min(100, int(round(float(raw)))))
            except (TypeError, ValueError) as exc:
                raise ValueError(f"invalid volume: {raw!r}") from exc
            self._video_volume = level
            if self._audio_output is not None:
                self._audio_output.setVolume(level / 100.0)
                self._audio_output.setMuted(self._video_muted)
            self._video_show_hud("mute" if self._video_muted else "volume")
        elif op in {"mute", "unmute", "toggle_mute"}:
            raw_mute = kwargs.get("mute")
            if op == "unmute":
                muted = False
            elif op == "mute":
                muted = (not self._video_muted) if raw_mute is None else bool(raw_mute)
            elif raw_mute is None:
                muted = not self._video_muted
            else:
                muted = bool(raw_mute)
            self._video_muted = muted
            if self._audio_output is not None:
                self._audio_output.setMuted(muted)
            self._video_show_hud("mute" if muted else "volume")
        elif op in {"fullscreen", "fullscreen_toggle"}:
            raw_fs = kwargs.get("fullscreen")
            enable = (not self._is_fullscreen) if raw_fs is None else bool(raw_fs)
            self._set_fullscreen(enable)
            self._video_show_hud("fullscreen" if enable else "fullscreen_exit")
        elif op in {"status", "info"}:
            self._video_show_hud("info")
        else:
            raise ValueError(f"Unsupported video action: {action}")
        self._layout_view()
        self.update()
        return self.video_status()

    def _set_fullscreen(self, enable: bool, *, hide_chrome: bool = True) -> None:
        enable = bool(enable)
        if enable == self._is_fullscreen:
            return
        old_guard = self._dpi_guard
        if enable:
            self._saved_geometry = QRect(self.geometry())
            self._saved_header_visible = self._show_header
            self._saved_border_visible = self._show_border
            self._saved_physical_size = self._physical_size
            self._saved_last_dpr = self._last_dpr
            self._saved_last_screen = self._last_screen
            self._is_fullscreen = True
            if hide_chrome:
                self._show_header = False
                self._show_border = False
            self._apply_content_layout()
            screen = QGuiApplication.screenAt(self.geometry().center()) or QGuiApplication.primaryScreen()
            self._dpi_guard = True
            try:
                if screen is not None:
                    self.setGeometry(screen.geometry())
            finally:
                self._dpi_guard = old_guard
            self.raise_()
        else:
            self._is_fullscreen = False
            if self._saved_header_visible is not None:
                self._show_header = self._saved_header_visible
            if self._saved_border_visible is not None:
                self._show_border = self._saved_border_visible
            self._apply_content_layout()
            self._dpi_guard = True
            try:
                if self._saved_geometry is not None:
                    self.setGeometry(self._saved_geometry)
            finally:
                self._dpi_guard = old_guard
            if self._saved_physical_size is not None:
                self._physical_size = self._saved_physical_size
            if self._saved_last_dpr > 0:
                self._last_dpr = self._saved_last_dpr
            if self._saved_last_screen is not None:
                self._last_screen = self._saved_last_screen
            self._saved_geometry = None
            self._saved_header_visible = None
            self._saved_border_visible = None
            self._saved_physical_size = None
            self._saved_last_dpr = 0.0
            self._saved_last_screen = None
        self.update()
        self.window_state_changed.emit(self.block_id)

    def toggle_fullscreen(self) -> bool:
        """Toggle fullscreen from the header menu while keeping the header accessible."""
        self._set_fullscreen(not self._is_fullscreen, hide_chrome=False)
        return self._is_fullscreen

    def _request_hide(self) -> None:
        if self._is_fullscreen:
            self._set_fullscreen(False)
        self.hide_requested.emit(self.block_id)

    def _request_delete(self) -> None:
        self.delete_requested.emit(self.block_id)

    def build_header_context_menu(self, global_pos: QPoint | None = None) -> QMenu:
        """Build the right-click menu for a block header."""
        menu = QMenu(self)
        hide_action = menu.addAction(tr("Скрыть"))
        hide_action.triggered.connect(self._request_hide)
        delete_action = menu.addAction(tr("Удалить"))
        delete_action.triggered.connect(self._request_delete)
        menu.addSeparator()
        fullscreen_label = tr("Восстановить размер") if self._is_fullscreen else tr("Весь экран")
        fullscreen_action = menu.addAction(fullscreen_label)
        fullscreen_action.triggered.connect(self.toggle_fullscreen)
        return menu

    def is_header_menu_pos(self, pos: QPoint) -> bool:
        return bool(self._show_header) and 0 <= pos.y() <= HEADER_HEIGHT

    def contextMenuEvent(self, event) -> None:  # noqa: N802 - Qt API
        if not self.is_header_menu_pos(event.pos()):
            event.ignore()
            return
        menu = self.build_header_context_menu(event.globalPos())
        menu.exec(event.globalPos())
        event.accept()

    # --- embedded website ----------------------------------------------
    def _ensure_web_view(self) -> Any:
        if self._web_view is not None:
            return self._web_view
        if self._web_fallback:
            return None
        try:
            from PySide6.QtWebEngineCore import QWebEngineSettings
            from PySide6.QtWebEngineWidgets import QWebEngineView
        except Exception as exc:  # pragma: no cover - optional dependency
            self._web_fallback = True
            self._web_error = (
                f"QtWebEngine is not available ({exc}); showing static HTML in the same block"
            )
            return None
        try:
            view = QWebEngineView(self)
        except Exception as exc:  # noqa: BLE001 - runtime/binary mismatch: graceful fallback
            self._web_fallback = True
            self._web_error = (
                f"QtWebEngine could not create a view ({exc}); showing static HTML in the same block"
            )
            return None
        try:
            settings = view.settings()
            settings.setAttribute(QWebEngineSettings.WebAttribute.JavascriptEnabled, True)
            settings.setAttribute(QWebEngineSettings.WebAttribute.LocalStorageEnabled, True)
            settings.setAttribute(QWebEngineSettings.WebAttribute.PluginsEnabled, False)
            settings.setAttribute(QWebEngineSettings.WebAttribute.JavascriptCanOpenWindows, True)
            settings.setAttribute(QWebEngineSettings.WebAttribute.ScrollAnimatorEnabled, True)
        except Exception:  # noqa: BLE001
            pass
        view.loadStarted.connect(lambda: setattr(self, "_web_loading", True))
        view.loadFinished.connect(self._on_web_load_finished)
        view.urlChanged.connect(self._on_web_url_changed)
        view.titleChanged.connect(self._on_web_title_changed)
        view.installEventFilter(self)
        view.setZoomFactor(self._web_zoom)
        self._web_view = view
        self._web_loading = False
        self._web_title = ""
        self._apply_web_transparency()
        return view

    def _on_web_load_finished(self, ok: bool) -> None:
        self._web_loading = False
        if not ok:
            self._web_error = "page failed to load"
        if self._web_transparent:
            self._apply_web_transparency()

    def _on_web_url_changed(self, url: QUrl) -> None:
        value = url.toString()
        if value:
            self._web_url = value

    def _on_web_title_changed(self, title: str) -> None:
        self._web_title = str(title or "")

    def _web_load_fallback(self, url: str) -> None:
        """Render HTML statically in the block's rich-text view when WebEngine is unavailable."""
        html = ""
        try:
            lowered = str(url or "").lower()
            if lowered.startswith("file:"):
                local = QUrl(url).toLocalFile()
                path = Path(local) if local else None
                if path is not None and path.is_file():
                    html = path.read_text(encoding="utf-8", errors="replace")
            elif lowered.startswith(("http://", "https://")):
                import urllib.request

                request = urllib.request.Request(
                    url, headers={"User-Agent": "Mozilla/5.0 MyDive"}
                )
                with urllib.request.urlopen(request, timeout=8) as response:
                    raw = response.read(2_000_000)
                    charset = response.headers.get_content_charset() or "utf-8"
                    html = raw.decode(charset, errors="replace")
            elif lowered.startswith("data:"):
                header, _, payload = url.partition(",")
                if ";base64" in header.lower():
                    html = base64.b64decode(payload).decode("utf-8", errors="replace")
                else:
                    from urllib.parse import unquote

                    html = unquote(payload)
            elif lowered.startswith("about:"):
                html = "<p></p>"
            else:
                path = Path(str(url)).expanduser()
                if not path.is_absolute():
                    path = self._base_dir / path
                if path.is_file():
                    html = path.read_text(encoding="utf-8", errors="replace")
                else:
                    html = str(url)
        except Exception as exc:  # noqa: BLE001
            self._web_error = f"Не удалось загрузить страницу статически: {exc}"
            html = f"<p>{html_lib.escape(str(exc))}</p>"
        self._html = html or "<p></p>"
        self._plain_text = ""
        self._apply_scroll_policy()
        self._render_content()
        self._update_content_visibility()

    def _web_load(self, url: str, zoom: float | None = None) -> None:
        view = self._ensure_web_view()
        self._web_url = str(url or "").strip()
        if view is not None:
            self._web_error = ""
        if zoom is not None:
            try:
                self._web_zoom = max(0.25, min(3.0, float(zoom)))
            except (TypeError, ValueError):
                pass
        if view is None:
            self._web_load_fallback(self._web_url)
            self._update_content_visibility()
            self._layout_view()
            return
        try:
            view.setZoomFactor(self._web_zoom)
        except Exception:  # noqa: BLE001
            pass
        self._update_content_visibility()
        self._layout_view()
        try:
            view.setUrl(QUrl(self._web_url))
        except Exception as exc:  # noqa: BLE001
            self._web_error = str(exc)

    @staticmethod
    def _parse_js_json(value: Any) -> Any:
        if isinstance(value, str):
            try:
                return json.loads(value)
            except Exception:  # noqa: BLE001
                return value
        return value

    def _run_web_js_sync(self, script: str, timeout_ms: int = 5000) -> Any:
        view = self._ensure_web_view()
        loop = QEventLoop(self)
        holder: dict[str, Any] = {"done": False, "value": None, "error": None}

        def callback(value: Any) -> None:
            holder["value"] = value
            holder["done"] = True
            try:
                if loop.isRunning():
                    loop.quit()
            except Exception:  # noqa: BLE001
                pass

        timer = QTimer(self)
        timer.setSingleShot(True)
        timer.timeout.connect(loop.quit)
        try:
            view.page().runJavaScript(str(script), callback)
        except Exception as exc:  # noqa: BLE001
            timer.deleteLater()
            raise RuntimeError(f"JavaScript failed: {exc}") from exc
        if not holder["done"]:
            timer.start(max(100, int(timeout_ms)))
            loop.exec()
        timer.stop()
        timer.deleteLater()
        if not holder["done"]:
            raise TimeoutError("JavaScript did not finish in time")
        return holder["value"]

    def web_status(self) -> dict[str, Any]:
        can_back = False
        can_forward = False
        zoom = self._web_zoom
        if self._web_view is not None:
            try:
                history = self._web_view.history()
                can_back = bool(history.canGoBack())
                can_forward = bool(history.canGoForward())
            except Exception:  # noqa: BLE001
                pass
            try:
                zoom = float(self._web_view.zoomFactor())
            except Exception:  # noqa: BLE001
                pass
        return {
            "url": self.web_url(),
            "web_title": str(getattr(self, "_web_title", "")),
            "loading": bool(getattr(self, "_web_loading", False)),
            "can_go_back": can_back,
            "can_go_forward": can_forward,
            "zoom": round(zoom, 3),
            "web_error": self._web_error,
            "web_transparent": bool(self._web_transparent),
        }

    def web_control(self, action: str, **kwargs: Any) -> dict[str, Any]:
        op = str(action or "status").strip().lower()
        if self.kind != KIND_WEB:
            raise ValueError(f"block '{self.block_id}' is not a web block")
        view = self._ensure_web_view()
        result: dict[str, Any] = {}
        if view is None:
            if op in {"navigate", "load", "open", "goto"}:
                url = kwargs.get("url", kwargs.get("value"))
                if not url:
                    raise ValueError("navigate requires 'url'")
                self._web_load(str(url), zoom=kwargs.get("zoom"))
            elif op in {"reload", "refresh"}:
                self._web_load(self._web_url)
            elif op in {"scroll", "scroll_by", "scroll_to"}:
                result.update(self.scroll(
                    direction=kwargs.get("direction", "down"),
                    amount=kwargs.get("amount"),
                    position=kwargs.get("position", kwargs.get("y")),
                    percent=kwargs.get("percent"),
                ))
            elif op in {"status", "info"}:
                pass
            else:
                raise RuntimeError(
                    "QtWebEngine недоступен; для этого блока доступен только статический HTML "
                    "и навигация (navigate/reload/scroll/status)"
                )
            result.update(self.web_status())
            result["web_action"] = op
            return result
        if op in {"navigate", "load", "open", "goto"}:
            url = kwargs.get("url", kwargs.get("value"))
            if not url:
                raise ValueError("navigate requires 'url'")
            self._web_load(str(url), zoom=kwargs.get("zoom"))
        elif op in {"back", "go_back"}:
            try:
                view.back()
            except Exception as exc:  # noqa: BLE001
                raise RuntimeError(f"back failed: {exc}") from exc
        elif op in {"forward", "go_forward"}:
            try:
                view.forward()
            except Exception as exc:  # noqa: BLE001
                raise RuntimeError(f"forward failed: {exc}") from exc
        elif op in {"reload", "refresh"}:
            try:
                view.reload()
            except Exception as exc:  # noqa: BLE001
                raise RuntimeError(f"reload failed: {exc}") from exc
        elif op == "stop":
            try:
                view.stop()
            except Exception:  # noqa: BLE001
                pass
        elif op in {"zoom", "set_zoom"}:
            raw = kwargs.get("zoom", kwargs.get("value", kwargs.get("factor")))
            if raw is None:
                raise ValueError("zoom action requires 'zoom' or 'factor'")
            try:
                self._web_zoom = max(0.25, min(3.0, float(raw)))
            except (TypeError, ValueError) as exc:
                raise ValueError(f"invalid zoom: {raw!r}") from exc
            view.setZoomFactor(self._web_zoom)
        elif op == "zoom_in":
            self._web_zoom = min(3.0, self._web_zoom + 0.1)
            view.setZoomFactor(self._web_zoom)
        elif op == "zoom_out":
            self._web_zoom = max(0.25, self._web_zoom - 0.1)
            view.setZoomFactor(self._web_zoom)
        elif op in {"reset_zoom", "zoom_reset"}:
            self._web_zoom = 1.0
            view.setZoomFactor(1.0)
        elif op in {"run_js", "js", "javascript", "eval", "evaluate"}:
            script = kwargs.get("script", kwargs.get("javascript", kwargs.get("code", kwargs.get("value"))))
            if script is None:
                raise ValueError("run_js requires 'script' or 'javascript'")
            result["js_result"] = self._run_web_js_sync(str(script), timeout_ms=int(kwargs.get("timeout_ms", 5000) or 5000))
        elif op == "click":
            selector = str(kwargs.get("selector", kwargs.get("css", kwargs.get("value", ""))) or "").strip()
            if not selector:
                raise ValueError("click requires 'selector'")
            script = (
                "JSON.stringify((() => { const el = document.querySelector(" + json.dumps(selector) + "); "
                "if (!el) return {ok: false, error: 'selector not found'}; el.click(); return {ok: true}; })())"
            )
            result["js_result"] = self._parse_js_json(self._run_web_js_sync(script))
        elif op in {"fill", "set_value"}:
            selector = str(kwargs.get("selector", kwargs.get("css", "")) or "").strip()
            if not selector:
                raise ValueError("fill requires 'selector'")
            text = str(kwargs.get("value", kwargs.get("text", "")) or "")
            script = (
                "JSON.stringify((() => { const el = document.querySelector(" + json.dumps(selector) + "); "
                "if (!el) return {ok: false, error: 'selector not found'}; el.focus(); el.value = "
                + json.dumps(text)
                + "; el.dispatchEvent(new Event('input', {bubbles: true})); "
                "el.dispatchEvent(new Event('change', {bubbles: true})); return {ok: true}; })())"
            )
            result["js_result"] = self._parse_js_json(self._run_web_js_sync(script))
        elif op in {"status", "info"}:
            pass
        elif op in {"scroll", "scroll_by", "scroll_to"}:
            result.update(self.scroll(
                direction=kwargs.get("direction", "down"),
                amount=kwargs.get("amount"),
                position=kwargs.get("position", kwargs.get("y")),
                percent=kwargs.get("percent"),
            ))
        else:
            raise ValueError(f"Unsupported web action: {action}")
        result.update(self.web_status())
        result["web_action"] = op
        return result

    def _render_content(self) -> None:
        if self.kind == KIND_VIDEO or (self.kind == KIND_WEB and not self._web_fallback):
            return
        if self._rendering:
            return
        self._rendering = True
        try:
            view = self._view
            view.reset_resources()
            if self._image_path is not None and self._source_image is not None:
                image = self._source_image
                _left, _top, content_w, content_h = self._content_margins()
                pad = max(0, int(self._padding))
                avail_w = max(10, content_w - 2 * pad)
                avail_h = max(10, content_h - 2 * pad)
                scale = min(avail_w / max(1, image.width()), avail_h / max(1, image.height()))
                display_w = max(1, int(round(image.width() * scale)))
                display_h = max(1, int(round(image.height() * scale)))
                view.register_resource("mydive-img://main", image)
                markup = (
                    '<div align="center">'
                    f'<img src="mydive-img://main" width="{display_w}" height="{display_h}" />'
                    "</div>"
                )
                view.setHtml(markup)
            else:
                source = self._plain_text or self._html
                counter = 0

                def replace_src(match: re.Match[str]) -> str:
                    nonlocal counter
                    prefix, quote, raw_src = match.group(1), match.group(2), match.group(3)
                    src = html_lib.unescape(raw_src.strip())
                    qimage: QImage | None = None
                    if src.lower().startswith("data:"):
                        try:
                            header, _, payload = src.partition(",")
                            if ";base64" in header.lower():
                                qimage = _qimage_from_bytes(base64.b64decode(payload))
                        except Exception:  # noqa: BLE001
                            qimage = None
                    else:
                        path_text = src
                        if src.lower().startswith("file:"):
                            path_text = QUrl(src).toLocalFile() or src[5:]
                        try:
                            candidate = Path(path_text).expanduser()
                            if not candidate.is_absolute():
                                candidate = self._base_dir / candidate
                            if candidate.is_file():
                                qimage = _qimage_from_path(candidate)
                        except Exception:  # noqa: BLE001
                            qimage = None
                    if qimage is None:
                        return match.group(0)
                    counter += 1
                    name = f"mydive-img://embedded-{counter}"
                    view.register_resource(name, qimage)
                    return f"{prefix}{quote}{name}{quote}"

                prepared = _IMG_SRC_RE.sub(replace_src, source or "")
                if self.kind == KIND_TEXT and not str(prepared).strip():
                    prepared = '<span style="color:#8A96A8;">(пустой блок)</span>'
                view.setHtml(prepared)
            view.verticalScrollBar().setValue(0)
        finally:
            self._rendering = False

    # --- layout / painting --------------------------------------------
    def _update_content_visibility(self) -> None:
        if self.kind == KIND_VIDEO:
            self._view.hide()
            self._video_view.show()
            self._video_view.raise_()
            if self._web_view is not None:
                self._web_view.hide()
        elif self.kind == KIND_WEB:
            self._video_view.hide()
            if self._web_view is not None and not self._web_fallback:
                self._view.hide()
                self._web_view.show()
                self._web_view.raise_()
            else:
                self._view.show()
                if self._web_view is not None:
                    self._web_view.hide()
        else:
            self._view.show()
            self._video_view.hide()
            if self._web_view is not None:
                self._web_view.hide()

    def _layout_view(self) -> None:
        left, top, content_w, content_h = self._content_margins()
        self._view.setGeometry(left, top, content_w, content_h)
        pad = max(0, int(self._padding)) if self.kind in {KIND_VIDEO, KIND_WEB} else 0
        v_left, v_top = left + pad, top + pad
        v_w = max(10, content_w - 2 * pad)
        v_h = max(10, content_h - 2 * pad)
        self._video_view.setGeometry(v_left, v_top, v_w, v_h)
        if self._web_view is not None:
            self._web_view.setGeometry(v_left, v_top, v_w, v_h)

    def _connect_window_signals(self) -> None:
        try:
            handle = self.windowHandle()
        except Exception:  # noqa: BLE001
            handle = None
        if handle is None or handle is self._connected_window:
            return
        try:
            handle.screenChanged.connect(self._on_window_screen_changed)
            self._connected_window = handle
        except Exception:  # noqa: BLE001
            pass

    def _on_window_screen_changed(self, _screen: Any = None) -> None:
        try:
            self._sync_dpi_from_screen()
        except Exception:  # noqa: BLE001 - Qt slot must never raise
            write_crash_log("[overlay dpi] " + traceback.format_exc())

    def showEvent(self, event) -> None:  # noqa: N802 - Qt API
        super().showEvent(event)
        self._connect_window_signals()

    def changeEvent(self, event) -> None:  # noqa: N802 - Qt API
        super().changeEvent(event)
        try:
            etype = event.type()
            dpr_change = getattr(QEvent.Type, "DevicePixelRatioChange", None)
            screen_change = getattr(QEvent.Type, "ScreenChangeInternal", None)
            if etype == dpr_change or etype == screen_change:
                self._sync_dpi_from_screen()
        except Exception:  # noqa: BLE001
            pass

    def moveEvent(self, event) -> None:  # noqa: N802 - Qt API
        super().moveEvent(event)
        self._sync_dpi_from_screen()

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt API
        super().resizeEvent(event)
        if not self._dpi_guard:
            self._sync_dpi_from_screen()
            self._clamp_to_screen()
        self._layout_view()
        if self._image_path is not None:
            self._render_content()
        if not self._dpi_guard and not self._is_fullscreen and self._drag_offset is None:
            dpr = self._actual_dpr()
            if self._last_dpr > 0 and abs(dpr - self._last_dpr) < 0.001:
                self._physical_size = (
                    int(round(self.width() * dpr)),
                    int(round(self.height() * dpr)),
                )

    def hideEvent(self, event) -> None:  # noqa: N802 - Qt API
        super().hideEvent(event)
        if self.kind == KIND_VIDEO and self._media_player is not None:
            try:
                if self._media_player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
                    self._media_player.pause()
            except Exception:  # noqa: BLE001
                pass

    def closeEvent(self, event) -> None:  # noqa: N802 - Qt API
        if self._media_player is not None:
            try:
                self._media_player.stop()
                self._media_player.setSource(QUrl())
            except Exception:  # noqa: BLE001
                pass
        if self._web_view is not None:
            try:
                self._web_view.stop()
            except Exception:  # noqa: BLE001
                pass
        super().closeEvent(event)

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt API
        try:
            self._paint_overlay(event)
        except Exception:  # noqa: BLE001 - painting must never abort the app
            write_crash_log("[overlay paint] " + traceback.format_exc())

    def _paint_overlay(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        chrome = max(0.0, min(1.0, float(self._background_opacity)))
        inset = 1.2 if self._show_border else 0.0
        rect = QRectF(inset, inset, max(1.0, self.width() - 2 * inset), max(1.0, self.height() - 2 * inset))
        accent = KIND_ACCENTS.get(self.kind, QColor("#5aa9ff"))
        background = QColor(self._background)
        bg_alpha = max(0.0, min(1.0, background.alphaF() * chrome))
        if chrome > 0.001:
            if self._show_border:
                border = QColor(accent)
                border.setAlphaF(max(0.0, min(1.0, (175.0 / 255.0) * chrome)))
                painter.setPen(QPen(border, 1.4))
            else:
                painter.setPen(Qt.PenStyle.NoPen)
            if bg_alpha > 0.001:
                background.setAlphaF(bg_alpha)
                painter.setBrush(background)
                painter.drawRoundedRect(rect, 10.0 if self._show_border else 0.0, 10.0 if self._show_border else 0.0)
            if self._show_header:
                # Title strip separator
                sep = QColor(255, 255, 255, int(round(30 * chrome)))
                painter.setPen(QPen(sep, 1.0))
                y = float(HEADER_HEIGHT)
                painter.drawLine(10, y, self.width() - 10, y)
                # Title label
                title_font = QFont("Segoe UI", 8)
                title_font.setWeight(QFont.Weight.DemiBold)
                painter.setFont(title_font)
                title_color = QColor(accent)
                title_color.setAlpha(int(round(235 * chrome)))
                painter.setPen(title_color)
                metrics = QFontMetrics(title_font)
                title = metrics.elidedText(self._kind_title(), Qt.TextElideMode.ElideRight, max(20, self.width() - 30))
                painter.drawText(
                    QRectF(12.0, 1.0, max(20.0, self.width() - 24.0), HEADER_HEIGHT - 2.0),
                    int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft),
                    title,
                )
            # Resize grip (bottom-right corner)
            if self._show_grip:
                grip_color = QColor(255, 255, 255, int(round(90 * chrome)))
                painter.setPen(QPen(grip_color, 1.2))
                right = self.width() - 5.0
                bottom = self.height() - 5.0
                for offset in (4.0, 8.0, 12.0):
                    painter.drawLine(
                        int(right - offset),
                        int(bottom),
                        int(right),
                        int(bottom - offset),
                    )
        painter.end()

    # --- mouse interaction --------------------------------------------
    def _edges_at(self, pos: QPoint) -> int:
        margin = RESIZE_MARGIN
        left_edge = int(Qt.Edge.LeftEdge.value)
        right_edge = int(Qt.Edge.RightEdge.value)
        top_edge = int(Qt.Edge.TopEdge.value)
        bottom_edge = int(Qt.Edge.BottomEdge.value)
        if self.width() - pos.x() <= GRIP_SIZE and self.height() - pos.y() <= GRIP_SIZE:
            return right_edge | bottom_edge
        edges = 0
        if pos.x() <= margin:
            edges |= left_edge
        elif pos.x() >= self.width() - margin:
            edges |= right_edge
        if pos.y() <= margin:
            edges |= top_edge
        elif pos.y() >= self.height() - margin:
            edges |= bottom_edge
        return edges

    @staticmethod
    def _cursor_for_edges(edges: int) -> Qt.CursorShape:
        left = bool(edges & int(Qt.Edge.LeftEdge.value))
        right = bool(edges & int(Qt.Edge.RightEdge.value))
        top = bool(edges & int(Qt.Edge.TopEdge.value))
        bottom = bool(edges & int(Qt.Edge.BottomEdge.value))
        if (left and top) or (right and bottom):
            return Qt.CursorShape.SizeFDiagCursor
        if (right and top) or (left and bottom):
            return Qt.CursorShape.SizeBDiagCursor
        if left or right:
            return Qt.CursorShape.SizeHorCursor
        if top or bottom:
            return Qt.CursorShape.SizeVerCursor
        return Qt.CursorShape.SizeAllCursor

    def _begin_mouse_interaction(self, local_pos: QPoint, global_pos: QPoint, button: Any) -> bool:
        if button != Qt.MouseButton.LeftButton or self._is_fullscreen:
            return False
        edges = self._edges_at(local_pos)
        self._resize_start_global = global_pos
        self._resize_start_geometry = self.geometry()
        self._interaction_moved = False
        if edges:
            self._resize_edges = edges
            self._drag_offset = None
        else:
            self._resize_edges = 0
            if self._physical_size is None:
                self._snapshot_physical_size()
            self._drag_offset = global_pos - self.frameGeometry().topLeft()
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            self._view.viewport().setCursor(Qt.CursorShape.ClosedHandCursor)
            self._video_view.setCursor(Qt.CursorShape.ClosedHandCursor)
        return True

    def _update_mouse_interaction(self, global_pos: QPoint, buttons: Any) -> bool:
        if self._resize_edges and buttons & Qt.MouseButton.LeftButton:
            delta = global_pos - self._resize_start_global
            geo = QRect(self._resize_start_geometry)
            if self._resize_edges & int(Qt.Edge.LeftEdge.value):
                new_left = min(geo.right() - MIN_WIDTH + 1, geo.left() + delta.x())
                geo.setLeft(new_left)
            if self._resize_edges & int(Qt.Edge.RightEdge.value):
                geo.setRight(max(geo.left() + MIN_WIDTH - 1, geo.right() + delta.x()))
            if self._resize_edges & int(Qt.Edge.TopEdge.value):
                new_top = min(geo.bottom() - MIN_HEIGHT + 1, geo.top() + delta.y())
                geo.setTop(new_top)
            if self._resize_edges & int(Qt.Edge.BottomEdge.value):
                geo.setBottom(max(geo.top() + MIN_HEIGHT - 1, geo.bottom() + delta.y()))
            if geo != self.geometry():
                self.setGeometry(geo)
                self._interaction_moved = True
            return True
        if self._drag_offset is not None and buttons & Qt.MouseButton.LeftButton:
            self.move(global_pos - self._drag_offset)
            self._interaction_moved = True
            return True
        return False

    def _end_mouse_interaction(self) -> bool:
        if self._drag_offset is None and not self._resize_edges:
            return False
        self._last_interaction_moved = self._interaction_moved
        self._drag_offset = None
        self._resize_edges = 0
        self._interaction_moved = False
        self.setCursor(Qt.CursorShape.SizeAllCursor)
        self._view.viewport().setCursor(Qt.CursorShape.SizeAllCursor)
        self._video_view.setCursor(Qt.CursorShape.SizeAllCursor)
        self.geometry_changed.emit()
        return True

    def mousePressEvent(self, event) -> None:  # noqa: N802 - Qt API
        global_pos = event.globalPosition().toPoint()
        if self._begin_mouse_interaction(event.position().toPoint(), global_pos, event.button()):
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802 - Qt API
        global_pos = event.globalPosition().toPoint()
        if self._update_mouse_interaction(global_pos, event.buttons()):
            event.accept()
            return
        edges = self._edges_at(event.position().toPoint())
        self.setCursor(self._cursor_for_edges(edges))
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 - Qt API
        if event.button() == Qt.MouseButton.LeftButton and self._end_mouse_interaction():
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def eventFilter(self, obj, event) -> bool:  # noqa: N802 - Qt API
        is_html_viewport = obj is self._view.viewport()
        is_video = obj is self._video_view
        is_web = self._web_view is not None and obj is self._web_view
        if is_html_viewport or is_video or is_web:
            etype = event.type()
            if etype == QEvent.Type.MouseButtonPress:
                global_pos = event.globalPosition().toPoint()
                local_pos = self.mapFromGlobal(global_pos)
                if is_web:
                    # Let page clicks through unless the press is on the block edge for resizing.
                    if not self._is_fullscreen and self._edges_at(local_pos):
                        if self._begin_mouse_interaction(local_pos, global_pos, event.button()):
                            return True
                    return False
                if self._begin_mouse_interaction(local_pos, global_pos, event.button()):
                    return True
            elif etype == QEvent.Type.MouseMove:
                global_pos = event.globalPosition().toPoint()
                if self._update_mouse_interaction(global_pos, event.buttons()):
                    return True
                if not (event.buttons() & Qt.MouseButton.LeftButton):
                    local_pos = self.mapFromGlobal(global_pos)
                    cursor = self._cursor_for_edges(self._edges_at(local_pos))
                    if is_html_viewport:
                        self._view.viewport().setCursor(cursor)
                    elif is_video:
                        self._video_view.setCursor(cursor)
                    elif is_web:
                        edges = self._edges_at(local_pos)
                        if edges:
                            self._web_view.setCursor(cursor)
            elif etype == QEvent.Type.MouseButtonRelease:
                if event.button() == Qt.MouseButton.LeftButton and self._end_mouse_interaction():
                    if is_video and not self._last_interaction_moved and self.kind == KIND_VIDEO:
                        try:
                            self.video_control("toggle")
                        except Exception:  # noqa: BLE001
                            pass
                    return True
            elif etype == QEvent.Type.MouseButtonDblClick and is_video and self.kind == KIND_VIDEO:
                try:
                    self.video_control("fullscreen")
                except Exception:  # noqa: BLE001
                    pass
                return True
        return super().eventFilter(obj, event)


class OverlayManager(QObject):
    """Main-thread owner of overlay blocks; public methods are thread-safe."""

    _dispatch = Signal(object)

    def __init__(
        self,
        *,
        root: Path | None = None,
        on_change: Callable[[str], None] | None = None,
        state_path: Path | str | None = None,
        persist: bool = False,
        parent: QObject | None = None,
    ):
        super().__init__(parent)
        self._root = Path(root) if root is not None else None
        self._on_change = on_change
        self._blocks: dict[str, OverlayWindow] = {}
        self._counter = 0
        self._main_thread = threading.current_thread()
        self._dispatch.connect(self._run_job)
        self._closed = False
        self._persist = bool(persist)
        self._state_path: Path | None = None
        if self._persist:
            if state_path is not None:
                self._state_path = Path(state_path).expanduser()
            elif self._root is not None:
                self._state_path = self._root / DEFAULT_STATE_PATH
            else:
                self._persist = False
        if self._persist and self._state_path is not None:
            self._restore_state()

    # --- cross-thread dispatch ----------------------------------------
    def _run_job(self, job: Callable[[], None]) -> None:
        try:
            job()
        except Exception:  # noqa: BLE001 - job wrapper records errors itself
            write_crash_log("[overlay dispatch] " + traceback.format_exc())

    def _call(self, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        if threading.current_thread() is self._main_thread:
            return fn(*args, **kwargs)
        holder: dict[str, Any] = {}
        done = threading.Event()

        def job() -> None:
            try:
                holder["value"] = fn(*args, **kwargs)
            except BaseException as exc:  # noqa: BLE001 - re-raised in caller thread
                holder["error"] = exc
            finally:
                done.set()

        self._dispatch.emit(job)
        if not done.wait(timeout=30.0):
            raise RuntimeError("Overlay UI did not respond in time.")
        if "error" in holder:
            raise holder["error"]
        return holder.get("value")

    def _notify(self, message: str) -> None:
        if self._on_change is None:
            return
        try:
            self._on_change(message)
        except Exception:  # noqa: BLE001
            pass

    def _wire_window(self, window: OverlayWindow) -> None:
        block_id = window.block_id
        window.geometry_changed.connect(lambda bid=block_id: self._on_window_geometry_changed(bid))
        window.hide_requested.connect(lambda bid=block_id: self.hide(block_id=bid))
        window.delete_requested.connect(lambda bid=block_id: self.clear(block_id=bid))
        window.window_state_changed.connect(lambda bid=block_id: self._on_window_state_changed(bid))

    def _on_window_state_changed(self, block_id: str) -> None:
        window = self._blocks.get(block_id)
        if window is None:
            return
        self._save_state()
        state = "fullscreen" if window.is_fullscreen() else "normal"
        self._notify(f"[overlay] {block_id} {state}")

    # --- persistence ---------------------------------------------------
    def _save_state(self) -> None:
        if not self._persist or self._state_path is None:
            return
        blocks: list[dict[str, Any]] = []
        for window in sorted(self._blocks.values(), key=lambda w: w.block_id):
            dpr = self._dpr(window)
            geo = window.state_geometry()
            x = int(round(geo.x() * dpr))
            y = int(round(geo.y() * dpr))
            width = int(round(geo.width() * dpr))
            height = int(round(geo.height() * dpr))
            entry: dict[str, Any] = {
                "id": window.block_id,
                "kind": window.kind,
                "group": window.group(),
                "title": window.title_suffix(),
                "html": window.html_content(),
                "x": x,
                "y": y,
                "width": width,
                "height": height,
                "background": window.background_css(),
                "background_opacity": window.background_opacity(),
                "opacity": window.opacity(),
                "padding": window.padding(),
                "grip": window.show_grip(),
                "scroll": window.scroll_mode(),
                "header": window.state_header(),
                "border": window.state_border(),
                "auto_height": window.auto_height(),
                "anchor": window.anchor(),
                "monitor": window.monitor(),
                "margin": window.margin(),
                "visible": bool(window.isVisible()),
            }
            if window.kind == KIND_IMAGE and window.has_image():
                entry["image_path"] = window.image_path()
            elif window.kind == KIND_VIDEO:
                status = window.video_status()
                entry["video_path"] = window.video_path()
                entry["loop"] = status.get("loop", False)
                entry["volume"] = status.get("volume", 100)
                entry["muted"] = status.get("muted", False)
                entry["position"] = status.get("position", 0.0)
            elif window.kind == KIND_WEB:
                status = window.web_status()
                entry["url"] = status.get("url", window.web_url())
                entry["zoom"] = status.get("zoom", 1.0)
                entry["web_transparent"] = bool(window.web_transparent())
            blocks.append(entry)
        payload = {
            "version": 1,
            "saved_at": datetime.now().isoformat(timespec="seconds"),
            "blocks": blocks,
        }
        try:
            self._state_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._state_path.with_name(self._state_path.name + ".tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(self._state_path)
        except Exception:  # noqa: BLE001 - persistence must never break the UI
            write_crash_log("[overlay save] " + traceback.format_exc())

    def _restore_state(self) -> None:
        if not self._persist or self._state_path is None or not self._state_path.is_file():
            return
        try:
            payload = json.loads(self._state_path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001 - malformed state is ignored
            write_crash_log("[overlay restore] " + traceback.format_exc())
            return
        entries = payload.get("blocks", []) if isinstance(payload, dict) else []
        if not isinstance(entries, list):
            return
        restored = 0
        for raw in entries:
            if not isinstance(raw, dict):
                continue
            try:
                block_id = str(raw.get("id") or "").strip()
                if not block_id or block_id in self._blocks:
                    continue
                kind = normalize_kind(raw.get("kind"), KIND_TEXT)
                image_text = str(raw.get("image_path") or "").strip()
                image_file: Path | None = None
                video_source = ""
                web_source = ""
                if kind == KIND_IMAGE and image_text:
                    try:
                        image_file = self._resolve_image_path(image_text)
                    except ValueError:
                        write_crash_log(f"[overlay restore] missing image for {block_id}: {image_text}")
                        continue
                if kind == KIND_VIDEO:
                    raw_video = str(raw.get("video_path") or raw.get("url") or "").strip()
                    try:
                        video_source = self._resolve_video_source(raw_video)
                    except ValueError:
                        write_crash_log(f"[overlay restore] missing video for {block_id}: {raw_video}")
                        continue
                if kind == KIND_WEB:
                    raw_web = str(raw.get("url") or raw.get("web_url") or "").strip()
                    try:
                        web_source = self._resolve_web_url(raw_web)
                    except ValueError:
                        write_crash_log(f"[overlay restore] invalid url for {block_id}: {raw_web}")
                        continue
                window = OverlayWindow(
                    block_id,
                    kind,
                    base_dir=self._root,
                    scroll_mode=normalize_scroll(raw.get("scroll"), "auto"),
                    show_header=_as_bool(raw.get("header"), True),
                    show_border=_as_bool(raw.get("border"), True),
                    group=normalize_group(raw.get("group")),
                    parent=None,
                )
                self._blocks[block_id] = window
                self._wire_window(window)
                window.configure_layout(
                    auto_height=raw.get("auto_height"),
                    anchor=raw.get("anchor"),
                    monitor=raw.get("monitor"),
                    margin=raw.get("margin"),
                )
                window.set_padding(raw.get("padding", DEFAULT_PADDING))
                window.set_grip(raw.get("grip", True))
                if window.auto_height() and kind != KIND_TEXT:
                    window.configure_layout(auto_height=False)
                if raw.get("title"):
                    window.set_title(str(raw.get("title")))
                if (
                    raw.get("background") is not None
                    or raw.get("opacity") is not None
                    or raw.get("background_opacity") is not None
                ):
                    window.set_style(
                        background=raw.get("background") if raw.get("background") is not None else None,
                        opacity=raw.get("opacity") if raw.get("opacity") is not None else None,
                        background_opacity=(
                            raw.get("background_opacity")
                            if raw.get("background_opacity") is not None
                            else None
                        ),
                    )
                if kind == KIND_VIDEO:
                    window.set_content(
                        video_path=video_source,
                        autoplay=False,
                        loop=bool(raw.get("loop", False)),
                        volume=raw.get("volume", 100),
                        muted=bool(raw.get("muted", False)),
                        position_s=raw.get("position"),
                    )
                elif kind == KIND_WEB:
                    if raw.get("web_transparent") is not None:
                        window.set_web_transparent(raw.get("web_transparent"))
                    else:
                        window.set_web_transparent(
                            window._background.alpha() == 0 or window.background_opacity() <= 0.001
                        )
                    window.set_content(url=web_source, zoom=raw.get("zoom"))
                elif image_file is not None:
                    window.set_content(image_path=image_file)
                else:
                    window.set_content(html=str(raw.get("html") or ""))
                if window.anchor():
                    self._apply_anchor(
                        window,
                        window.anchor(),
                        window.monitor() or 1,
                        window.margin(),
                        width=raw.get("width"),
                        height=raw.get("height"),
                        auto_height=window.auto_height(),
                    )
                else:
                    self._set_physical_geometry(
                        window,
                        raw.get("x"),
                        raw.get("y"),
                        raw.get("width"),
                        raw.get("height"),
                    )
                    if window.auto_height():
                        window.fit_height_to_content(
                            width=window.width(),
                            max_height=window._max_logical_size()[1],
                        )
                if _as_bool(raw.get("visible"), True):
                    window.show()
                    window.raise_()
                restored += 1
            except Exception:  # noqa: BLE001 - skip a broken entry, keep the rest
                write_crash_log("[overlay restore entry] " + traceback.format_exc())
        if restored:
            self._notify(f"[overlay] restored {restored} saved block(s)")

    # --- geometry helpers ---------------------------------------------
    @staticmethod
    def _dpr(window: OverlayWindow | None = None) -> float:
        screen = None
        if window is not None:
            try:
                screen = window.screen()
            except Exception:  # noqa: BLE001
                screen = None
            if screen is None:
                try:
                    screen = QGuiApplication.screenAt(window.frameGeometry().center())
                except Exception:  # noqa: BLE001
                    screen = None
        if screen is None:
            screen = QGuiApplication.primaryScreen()
        if screen is None:
            return 1.0
        try:
            return max(0.5, float(screen.devicePixelRatio()))
        except Exception:  # noqa: BLE001
            return 1.0

    @staticmethod
    def _screen_for_monitor(monitor: Any = None) -> tuple[Any, int]:
        screens = list(QGuiApplication.screens())
        if not screens:
            raise RuntimeError("no screens available")
        if monitor is None or str(monitor).strip() == "":
            index = 0
        else:
            try:
                index = int(monitor) - 1
            except (TypeError, ValueError) as exc:
                raise ValueError(f"invalid monitor: {monitor!r}") from exc
        if index < 0 or index >= len(screens):
            raise ValueError(
                f"monitor {monitor} out of range; available: 1..{len(screens)}"
            )
        return screens[index], index + 1

    def _apply_anchor(
        self,
        window: OverlayWindow,
        anchor: str,
        monitor: int,
        margin: int,
        *,
        width: Any = None,
        height: Any = None,
        auto_height: bool = False,
    ) -> None:
        screen, _monitor_index = self._screen_for_monitor(monitor)
        try:
            dpr = max(0.5, float(screen.devicePixelRatio()))
        except Exception:  # noqa: BLE001
            dpr = 1.0
        try:
            geo = screen.availableGeometry()
        except Exception:  # noqa: BLE001
            geo = screen.geometry()
        margin_logical = max(0, int(round(float(margin) / dpr)))
        max_w = max(MIN_WIDTH, int(geo.width()))
        max_h = max(MIN_HEIGHT, int(geo.height()))
        if width is not None and str(width).strip() != "":
            try:
                w_logical = max(MIN_WIDTH, int(round(float(width) / dpr)))
            except (TypeError, ValueError) as exc:
                raise ValueError(f"invalid width: {width!r}") from exc
        else:
            w_logical = max(MIN_WIDTH, int(window.width()))
        w_logical = min(w_logical, max_w)
        if auto_height:
            available_h = max(MIN_HEIGHT, max_h - 2 * margin_logical)
            window.fit_height_to_content(width=w_logical, max_height=available_h)
            h_logical = window.height()
        elif height is not None and str(height).strip() != "":
            try:
                h_logical = max(MIN_HEIGHT, int(round(float(height) / dpr)))
            except (TypeError, ValueError) as exc:
                raise ValueError(f"invalid height: {height!r}") from exc
            h_logical = min(h_logical, max_h)
        else:
            h_logical = min(max(MIN_HEIGHT, int(window.height())), max_h)
        if anchor in {"top-left", "bottom-left"}:
            ideal_x = geo.x() + margin_logical
        else:
            ideal_x = geo.x() + geo.width() - w_logical - margin_logical
        if anchor in {"top-left", "top-right"}:
            ideal_y = geo.y() + margin_logical
        else:
            ideal_y = geo.y() + geo.height() - h_logical - margin_logical
        x_logical = max(geo.x(), min(ideal_x, geo.x() + geo.width() - w_logical))
        y_logical = max(geo.y(), min(ideal_y, geo.y() + geo.height() - h_logical))
        old_guard = window._dpi_guard
        window._dpi_guard = True
        try:
            if w_logical != window.width() or h_logical != window.height():
                window.resize(w_logical, h_logical)
            window.move(int(x_logical), int(y_logical))
            window._layout_view()
            window._last_screen = screen
            window._last_dpr = dpr
            window._physical_size = (
                int(round(window.width() * dpr)),
                int(round(window.height() * dpr)),
            )
        finally:
            window._dpi_guard = old_guard

    def _physical_geometry(self, window: OverlayWindow) -> tuple[int, int, int, int]:
        dpr = self._dpr(window)
        geo = window.geometry()
        return (
            int(round(geo.x() * dpr)),
            int(round(geo.y() * dpr)),
            int(round(geo.width() * dpr)),
            int(round(geo.height() * dpr)),
        )

    def _set_physical_geometry(
        self,
        window: OverlayWindow,
        x: int | None,
        y: int | None,
        width: int | None,
        height: int | None,
    ) -> None:
        geo = window.geometry()

        def _coord(value: Any) -> int | None:
            if value is None or value == "":
                return None
            try:
                return int(round(float(value)))
            except (TypeError, ValueError):
                return None

        px, py, pw, ph = _coord(x), _coord(y), _coord(width), _coord(height)
        old_guard = window._dpi_guard
        window._dpi_guard = True
        try:
            dpr = self._dpr(window)
            new_x = geo.x() if px is None else int(round(px / dpr))
            new_y = geo.y() if py is None else int(round(py / dpr))
            if new_x != geo.x() or new_y != geo.y():
                window.move(new_x, new_y)
                # Moving to another monitor may change its DPI; convert size with the new screen DPI.
                dpr = self._dpr(window)
            new_w = geo.width() if pw is None else max(MIN_WIDTH, int(round(pw / dpr)))
            new_h = geo.height() if ph is None else max(MIN_HEIGHT, int(round(ph / dpr)))
            max_w, max_h = window._max_logical_size()
            new_w = min(new_w, max_w)
            new_h = min(new_h, max_h)
            if new_w != window.width() or new_h != window.height():
                window.resize(new_w, new_h)
            window._layout_view()
            if window._physical_size is None:
                window._last_screen = window._current_screen()
                window._last_dpr = dpr
                window._physical_size = (
                    int(round(window.width() * dpr)),
                    int(round(window.height() * dpr)),
                )
            elif pw is not None or ph is not None:
                window._physical_size = (
                    int(round(window.width() * dpr)),
                    int(round(window.height() * dpr)),
                )
                window._last_dpr = dpr
                window._last_screen = window._current_screen()
        finally:
            window._dpi_guard = old_guard

    def _default_geometry(self, kind: str, count: int) -> tuple[int, int, int, int]:
        """Return logical default x, y, width, height for a new block."""
        if kind == KIND_IMAGE:
            width, height = DEFAULT_IMAGE_SIZE
        else:
            width, height = DEFAULT_TEXT_SIZE
        screen = QGuiApplication.primaryScreen()
        if screen is None:
            return 120 + 24 * (count % 8), 120 + 24 * (count % 8), width, height
        geo = screen.availableGeometry()
        width = min(width, max(MIN_WIDTH, geo.width() - 40))
        height = min(height, max(MIN_HEIGHT, geo.height() - 40))
        offset = 26 * (count % 10)
        x = geo.left() + max(0, (geo.width() - width) // 2 + offset - 60)
        y = geo.top() + max(0, (geo.height() - height) // 2 + offset - 60)
        return x, y, width, height

    def _next_id(self, kind: str) -> str:
        while True:
            self._counter += 1
            candidate = f"{kind}-{self._counter}"
            if candidate not in self._blocks:
                return candidate

    def _resolve_image_path(self, value: Any) -> Path:
        text = str(value or "").strip().strip('"')
        if not text:
            raise ValueError("image_path must not be empty")
        path = Path(text).expanduser()
        if not path.is_absolute():
            if self._root is not None:
                path = self._root / path
            else:
                path = Path.cwd() / path
        try:
            path = path.resolve()
        except OSError:
            pass
        if not path.is_file():
            raise ValueError(f"image file not found: {path}")
        return path

    def _resolve_video_source(self, value: Any) -> str:
        text = str(value or "").strip().strip('"')
        if not text:
            raise ValueError("video_path must not be empty")
        if re.match(r"^(?:https?|rtsp|rtmps?|ftp)://", text, re.IGNORECASE) or text.lower().startswith("file:"):
            return text
        path = Path(text).expanduser()
        if not path.is_absolute():
            path = (self._root if self._root is not None else Path.cwd()) / path
        try:
            path = path.resolve()
        except OSError:
            pass
        if not path.is_file():
            raise ValueError(f"video file not found: {path}")
        return str(path)

    def _resolve_web_url(self, value: Any) -> str:
        text = str(value or "").strip().strip('"')
        if not text:
            raise ValueError("url must not be empty")
        lower = text.lower()
        if lower in {"about:blank"}:
            return text
        if re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", text) or lower.startswith(("data:", "file:")):
            if lower.startswith("file:"):
                qurl = QUrl(text)
                candidate = Path(qurl.toLocalFile()) if qurl.toLocalFile() else None
                if candidate is not None and candidate.is_file():
                    return candidate.resolve().as_uri()
                # Allow file URLs to missing files? validate local paths below only.
                local = qurl.toLocalFile()
                if local:
                    path = Path(local).expanduser()
                    if not path.is_absolute():
                        path = (self._root if self._root is not None else Path.cwd()) / path
                    if not path.is_file():
                        raise ValueError(f"web page file not found: {path}")
                    return path.resolve().as_uri()
            return text
        # Plain local path if a matching file exists; otherwise treat as a domain.
        path = Path(text).expanduser()
        if not path.is_absolute():
            path = (self._root if self._root is not None else Path.cwd()) / path
        if path.is_file():
            return path.resolve().as_uri()
        if "." in text and " " not in text:
            return "https://" + text
        raise ValueError("url must be an http(s) URL, local HTML file path, or domain name")

    def _block_info(self, window: OverlayWindow, *, include_content: bool = False) -> dict[str, Any]:
        x, y, width, height = self._physical_geometry(window)
        scroll_value, scroll_max = window.scroll_state()
        info: dict[str, Any] = {
            "id": window.block_id,
            "kind": window.kind,
            "name": KIND_TITLES.get(window.kind, window.kind),
            "title": window.title_text(),
            "group": window.group(),
            "visible": bool(window.isVisible()),
            "x": x,
            "y": y,
            "width": width,
            "height": height,
            "actual_height": height,
            "background": window.background_css(),
            "background_opacity": window.background_opacity(),
            "opacity": window.opacity(),
            "padding": window.padding(),
            "grip": window.show_grip(),
            "auto_height": window.auto_height(),
            "anchor": window.anchor(),
            "monitor": window.monitor(),
            "margin": window.margin(),
            "has_image": window.has_image(),
            "header": bool(window.show_header()),
            "border": bool(window.show_border()),
            "scroll_mode": window.scroll_mode(),
            "scrollable": window.is_scrollable(),
            "scroll_value": scroll_value,
            "scroll_max": scroll_max,
            "fullscreen": bool(window.is_fullscreen()),
        }
        if window.kind == KIND_IMAGE and window.has_image():
            info["image_path"] = window.image_path()
        if window.kind == KIND_VIDEO:
            info.update(window.video_status())
        if window.kind == KIND_WEB:
            info.update(window.web_status())
        html = window.html_content()
        if include_content:
            info["html"] = html[:8000]
        else:
            info["content_preview"] = " ".join(html.split())[:200]
        return info

    def _matching_windows(
        self,
        *,
        block_id: Any = None,
        kind: Any = None,
        group: Any = None,
    ) -> list[OverlayWindow]:
        bid = "" if block_id is None else str(block_id).strip()
        if bid:
            window = self._blocks.get(bid)
            if window is None:
                raise ValueError(f"overlay block '{bid}' not found")
            return [window]
        windows = list(self._blocks.values())
        if kind is not None and str(kind).strip():
            resolved = normalize_kind(kind)
            windows = [w for w in windows if w.kind == resolved]
        if group is not None:
            wanted = normalize_group(group)
            windows = [w for w in windows if w.group() == wanted]
        return windows

    # --- show/update --------------------------------------------------
    def show(
        self,
        *,
        kind: Any = None,
        block_id: Any = None,
        title: Any = None,
        html: Any = None,
        text: Any = None,
        image_path: Any = None,
        video_path: Any = None,
        url: Any = None,
        x: Any = None,
        y: Any = None,
        width: Any = None,
        height: Any = None,
        background: Any = None,
        opacity: Any = None,
        background_opacity: Any = None,
        padding: Any = None,
        grip: Any = None,
        web_transparent: Any = None,
        transparent: Any = None,
        scroll: Any = None,
        header: Any = None,
        border: Any = None,
        group: Any = None,
        autoplay: Any = None,
        loop: Any = None,
        volume: Any = None,
        muted: Any = None,
        position: Any = None,
        zoom: Any = None,
        auto_height: Any = None,
        anchor: Any = None,
        monitor: Any = None,
        margin: Any = None,
        require_existing: bool = False,
    ) -> dict[str, Any]:
        """Create or update and show an overlay block (runs on the UI thread)."""
        if threading.current_thread() is not self._main_thread:
            return self._call(
                self.show,
                kind=kind,
                block_id=block_id,
                title=title,
                html=html,
                text=text,
                image_path=image_path,
                video_path=video_path,
                url=url,
                x=x,
                y=y,
                width=width,
                height=height,
                background=background,
                opacity=opacity,
                background_opacity=background_opacity,
                padding=padding,
                grip=grip,
                web_transparent=web_transparent,
                transparent=transparent,
                scroll=scroll,
                header=header,
                border=border,
                group=group,
                autoplay=autoplay,
                loop=loop,
                volume=volume,
                muted=muted,
                position=position,
                zoom=zoom,
                auto_height=auto_height,
                anchor=anchor,
                monitor=monitor,
                margin=margin,
                require_existing=require_existing,
            )
        if self._closed:
            raise RuntimeError("Overlay manager is closed.")
        requested_id = "" if block_id is None else str(block_id).strip()
        window = self._blocks.get(requested_id) if requested_id else None
        if require_existing:
            if not requested_id:
                raise ValueError("id is required for this overlay action")
            if window is None:
                raise ValueError(f"overlay block '{requested_id}' not found")
        created = window is None
        if window is not None:
            if kind is not None and str(kind).strip():
                resolved_kind = normalize_kind(kind)
                if resolved_kind != window.kind:
                    raise ValueError(
                        f"block '{window.block_id}' is a {window.kind} block, not {resolved_kind}"
                    )
            resolved_kind = window.kind
        else:
            resolved_kind = normalize_kind(kind, KIND_TEXT)
            if not requested_id:
                requested_id = self._next_id(resolved_kind)
        if created:
            window = OverlayWindow(
                requested_id,
                resolved_kind,
                base_dir=self._root,
                scroll_mode=normalize_scroll(scroll) if scroll is not None else "auto",
                show_header=_as_bool(header, True) if header is not None else True,
                show_border=_as_bool(border, True) if border is not None else True,
                group=normalize_group(group) if group is not None else "",
                parent=None,
            )
            self._blocks[requested_id] = window
            self._wire_window(window)
            dx, dy, dw, dh = self._default_geometry(resolved_kind, len(self._blocks) - 1)
            window.setGeometry(dx, dy, dw, dh)
        else:
            if scroll is not None:
                window.set_scroll_mode(normalize_scroll(scroll))
            if header is not None:
                window.set_header(_as_bool(header, True))
            if border is not None:
                window.set_border(_as_bool(border, True))
            if group is not None:
                window.set_group(group)
        if title is not None:
            window.set_title(str(title))
        if background is not None or opacity is not None or background_opacity is not None:
            window.set_style(
                background=background,
                opacity=opacity,
                background_opacity=background_opacity,
            )
        if padding is not None:
            window.set_padding(padding)
        if grip is not None:
            window.set_grip(grip)
        if resolved_kind == KIND_WEB:
            requested_web_transparent = web_transparent if web_transparent is not None else transparent
            if requested_web_transparent is not None:
                window.set_web_transparent(requested_web_transparent)
            elif created or background is not None or background_opacity is not None:
                # A fully transparent block background / chrome also enables
                # QWebEngine per-pixel transparency for web pages.
                window.set_web_transparent(
                    window._background.alpha() == 0 or window.background_opacity() <= 0.001
                )
        has_content = (
            image_path is not None
            or html is not None
            or text is not None
            or video_path is not None
            or url is not None
        )
        if resolved_kind == KIND_VIDEO:
            if video_path is not None and str(video_path).strip():
                resolved_video = self._resolve_video_source(video_path)
                window.set_content(
                    video_path=resolved_video,
                    autoplay=True if autoplay is None else _as_bool(autoplay, True),
                    loop=None if loop is None else _as_bool(loop, False),
                    volume=volume,
                    muted=None if muted is None else _as_bool(muted, False),
                    position_s=position,
                )
            elif created:
                raise ValueError("video_path is required for a new kind='video' block")
            else:
                if loop is not None or volume is not None or muted is not None or autoplay is not None or position is not None:
                    window.configure_video(
                        loop=None if loop is None else _as_bool(loop, False),
                        volume=volume,
                        muted=None if muted is None else _as_bool(muted, False),
                        autoplay=None if autoplay is None else _as_bool(autoplay, True),
                        position=position,
                    )
        elif resolved_kind == KIND_WEB:
            if url is not None and str(url).strip():
                resolved_url = self._resolve_web_url(url)
                window.set_content(url=resolved_url, zoom=zoom)
            elif created:
                raise ValueError("url is required for a new kind='web' block")
            elif zoom is not None:
                window.web_control("zoom", zoom=zoom)
        else:
            if created and not (
                (image_path is not None and str(image_path).strip())
                or html is not None
                or text is not None
            ):
                raise ValueError(
                    "content is required for a new block: provide html, text, image_path, video_path or url"
                )
            if has_content:
                resolved_image: Path | None = None
                if image_path is not None and str(image_path).strip():
                    resolved_image = self._resolve_image_path(image_path)
                if resolved_image is not None:
                    window.set_content(image_path=resolved_image)
                elif html is not None:
                    window.set_content(html=str(html))
                elif text is not None:
                    window.set_content(text=str(text))
        window.configure_layout(
            auto_height=auto_height,
            anchor=anchor,
            monitor=monitor,
            margin=margin,
        )
        if window.auto_height() and resolved_kind != KIND_TEXT:
            window.configure_layout(auto_height=False)
            raise ValueError("auto_height is only supported for kind='text' blocks")
        # Geometry: use given physical screen pixels, screen-corner anchor or content-fit height.
        # While fullscreen, keep the fullscreen geometry; saved parameters are restored on exit.
        if window.is_fullscreen():
            pass
        elif window.anchor():
            self._apply_anchor(
                window,
                window.anchor(),
                window.monitor() or 1,
                window.margin(),
                width=width,
                height=height,
                auto_height=window.auto_height(),
            )
        elif window.auto_height():
            if width is not None:
                self._set_physical_geometry(window, None, None, width, None)
            if x is not None or y is not None:
                self._set_physical_geometry(window, x, y, None, None)
            max_w, max_h = window._max_logical_size()
            window.fit_height_to_content(width=window.width(), max_height=max_h)
            window._snapshot_physical_size()
        elif x is not None or y is not None or width is not None or height is not None:
            self._set_physical_geometry(window, x, y, width, height)
        window.show()
        window.raise_()
        info = self._block_info(window, include_content=True)
        self._save_state()
        self._notify(
            f"[overlay] show {info['id']} ({info['name']}) at "
            f"{info['x']},{info['y']} {info['width']}x{info['height']}"
        )
        return info

    def update(self, **kwargs: Any) -> dict[str, Any]:
        kwargs["require_existing"] = True
        if not kwargs.get("block_id"):
            raise ValueError("id is required for overlay action 'update'")
        return self._call(lambda: self.show(**kwargs))

    def scroll(
        self,
        *,
        block_id: Any = None,
        direction: Any = "down",
        amount: Any = None,
        position: Any = None,
        percent: Any = None,
    ) -> dict[str, Any]:
        if threading.current_thread() is not self._main_thread:
            return self._call(
                self.scroll,
                block_id=block_id,
                direction=direction,
                amount=amount,
                position=position,
                percent=percent,
            )
        bid = "" if block_id is None else str(block_id).strip()
        if not bid:
            raise ValueError("id is required for overlay action 'scroll'")
        window = self._blocks.get(bid)
        if window is None:
            raise ValueError(f"overlay block '{bid}' not found")
        result = window.scroll(
            direction=direction,
            amount=amount,
            position=position,
            percent=percent,
        )
        info = self._block_info(window, include_content=True)
        info.update(result)
        self._notify(
            f"[overlay] scroll {bid} -> {info.get('scroll_value', 0)}/{info.get('scroll_max', 0)}"
        )
        return info

    def video_control(self, *, block_id: Any = None, video_action: Any = "status", **kwargs: Any) -> dict[str, Any]:
        if threading.current_thread() is not self._main_thread:
            return self._call(
                self.video_control,
                block_id=block_id,
                video_action=video_action,
                **kwargs,
            )
        bid = "" if block_id is None else str(block_id).strip()
        if not bid:
            raise ValueError("id is required for video control")
        window = self._blocks.get(bid)
        if window is None:
            raise ValueError(f"overlay block '{bid}' not found")
        if window.kind != KIND_VIDEO:
            raise ValueError(f"block '{bid}' is not a video block")
        status = window.video_control(str(video_action or "status"), **kwargs)
        info = self._block_info(window, include_content=True)
        info.update(status)
        info["video_action"] = str(video_action or "status").strip().lower()
        self._save_state()
        self._notify(
            f"[overlay] video {bid} {info['video_action']} at {info.get('position_text', '0:00')} "
            f"(-{info.get('remaining_text', '0:00')})"
        )
        return info

    def web_control(self, *, block_id: Any = None, web_action: Any = "status", **kwargs: Any) -> dict[str, Any]:
        if threading.current_thread() is not self._main_thread:
            return self._call(
                self.web_control,
                block_id=block_id,
                web_action=web_action,
                **kwargs,
            )
        bid = "" if block_id is None else str(block_id).strip()
        if not bid:
            raise ValueError("id is required for web control")
        window = self._blocks.get(bid)
        if window is None:
            raise ValueError(f"overlay block '{bid}' not found")
        if window.kind != KIND_WEB:
            raise ValueError(f"block '{bid}' is not a web block")
        if str(web_action or "").strip().lower() in {"navigate", "load", "open", "goto"} and kwargs.get("url") is not None:
            kwargs["url"] = self._resolve_web_url(kwargs.get("url"))
        result = window.web_control(str(web_action or "status"), **kwargs)
        info = self._block_info(window, include_content=True)
        info.update(result)
        info["web_action"] = str(web_action or "status").strip().lower()
        self._save_state()
        self._notify(f"[overlay] web {bid} {info['web_action']} -> {info.get('url', '')}")
        return info

    def show_group(self, *, group: Any = None) -> dict[str, Any]:
        """Show all existing blocks assigned to a group without changing their content."""
        if threading.current_thread() is not self._main_thread:
            return self._call(self.show_group, group=group)
        name = normalize_group(group)
        if not name:
            raise ValueError("group must not be empty")
        ids: list[str] = []
        for window in self._blocks.values():
            if window.group() == name:
                window.show()
                window.raise_()
                ids.append(window.block_id)
        if ids:
            self._save_state()
            self._notify(f"[overlay] show group '{name}': {', '.join(sorted(ids))}")
        return {"group": name, "shown": len(ids), "ids": sorted(ids)}

    def show_all(self) -> dict[str, Any]:
        """Show every existing block."""
        if threading.current_thread() is not self._main_thread:
            return self._call(self.show_all)
        ids: list[str] = []
        for window in self._blocks.values():
            window.show()
            window.raise_()
            ids.append(window.block_id)
        if ids:
            self._save_state()
            self._notify(f"[overlay] show all ({len(ids)})")
        return {"shown": len(ids), "ids": sorted(ids)}

    def hide(
        self,
        *,
        block_id: Any = None,
        kind: Any = None,
        group: Any = None,
    ) -> dict[str, Any]:
        if threading.current_thread() is not self._main_thread:
            return self._call(self.hide, block_id=block_id, kind=kind, group=group)
        targets = self._matching_windows(block_id=block_id, kind=kind, group=group)
        ids: list[str] = []
        for window in targets:
            window.hide()
            ids.append(window.block_id)
        if ids:
            self._save_state()
            self._notify(f"[overlay] hide {', '.join(ids)}")
        return {"hidden": len(ids), "ids": ids}

    def hide_group(self, *, group: Any = None) -> dict[str, Any]:
        name = normalize_group(group)
        if not name:
            raise ValueError("group must not be empty")
        result = self.hide(group=name)
        return {"group": name, "hidden": result["hidden"], "ids": result["ids"]}

    def clear(
        self,
        *,
        block_id: Any = None,
        kind: Any = None,
        group: Any = None,
    ) -> dict[str, Any]:
        if threading.current_thread() is not self._main_thread:
            return self._call(self.clear, block_id=block_id, kind=kind, group=group)
        targets = self._matching_windows(block_id=block_id, kind=kind, group=group)
        ids = [w.block_id for w in targets]
        for window in targets:
            self._blocks.pop(window.block_id, None)
            try:
                window.close()
                window.deleteLater()
            except Exception:  # noqa: BLE001
                pass
        if ids:
            self._save_state()
            self._notify(f"[overlay] clear {', '.join(ids)}")
        return {"removed": len(ids), "ids": ids}

    def list_blocks(self, *, kind: Any = None, group: Any = None) -> list[dict[str, Any]]:
        if threading.current_thread() is not self._main_thread:
            return self._call(self.list_blocks, kind=kind, group=group)
        windows = self._matching_windows(kind=kind, group=group)
        return [self._block_info(w) for w in sorted(windows, key=lambda w: w.block_id)]

    def list_groups(self) -> list[dict[str, Any]]:
        if threading.current_thread() is not self._main_thread:
            return self._call(self.list_groups)
        groups: dict[str, dict[str, int]] = {}
        for window in self._blocks.values():
            name = window.group()
            if not name:
                continue
            entry = groups.setdefault(name, {"count": 0, "visible": 0})
            entry["count"] += 1
            if window.isVisible():
                entry["visible"] += 1
        return [
            {"group": name, "count": entry["count"], "visible": entry["visible"]}
            for name, entry in sorted(groups.items())
        ]

    def block_counts(self) -> dict[str, int]:
        if threading.current_thread() is not self._main_thread:
            return self._call(self.block_counts)
        visible = sum(1 for window in self._blocks.values() if window.isVisible())
        total = len(self._blocks)
        return {"total": total, "visible": visible, "hidden": total - visible}

    def get(self, *, block_id: Any = None) -> dict[str, Any]:
        if threading.current_thread() is not self._main_thread:
            return self._call(self.get, block_id=block_id)
        bid = "" if block_id is None else str(block_id).strip()
        if not bid:
            raise ValueError("id is required for overlay action 'get'")
        window = self._blocks.get(bid)
        if window is None:
            raise ValueError(f"overlay block '{bid}' not found")
        return self._block_info(window, include_content=True)

    def _on_window_geometry_changed(self, block_id: str) -> None:
        window = self._blocks.get(block_id)
        if window is None:
            return
        if getattr(window, "_last_interaction_moved", False) and window.anchor():
            # The user explicitly dragged/resized the block: honor that geometry and
            # stop re-pinning it to the original corner on later content updates.
            window.configure_layout(anchor="")
            self._notify(f"[overlay] {block_id} manual geometry kept; corner anchor cleared")
        self._save_state()
        x, y, width, height = self._physical_geometry(window)
        self._notify(f"[overlay] {block_id} moved/resized to {x},{y} {width}x{height}")

    def close_all(self) -> None:
        if threading.current_thread() is not self._main_thread:
            try:
                self._call(self.close_all)
            except Exception:  # noqa: BLE001
                pass
            return
        if self._closed:
            return
        self._save_state()
        self._closed = True
        for window in list(self._blocks.values()):
            try:
                window.close()
                window.deleteLater()
            except Exception:  # noqa: BLE001
                pass
        self._blocks.clear()
