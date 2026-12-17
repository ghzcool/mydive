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
import re
import threading
import traceback
from pathlib import Path
from typing import Any, Callable

from PySide6.QtCore import QEvent, QObject, QPoint, QRect, QRectF, QSize, QTimer, QUrl, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QGuiApplication, QImage, QPainter, QPalette, QPen
from PySide6.QtWidgets import QFrame, QTextBrowser, QWidget

from .activity import write_crash_log

KIND_TEXT = "text"
KIND_IMAGE = "image"
KIND_TITLES = {KIND_TEXT: "Текст", KIND_IMAGE: "Картинка"}
KIND_ACCENTS = {KIND_TEXT: QColor("#5aa9ff"), KIND_IMAGE: QColor("#ffb454")}
DEFAULT_BACKGROUND = "#11161f"
DEFAULT_OPACITY = 0.94
HEADER_HEIGHT = 24
FRAME_MARGIN = 2
RESIZE_MARGIN = 8
GRIP_SIZE = 18
MIN_WIDTH = 80
MIN_HEIGHT = 80
DEFAULT_TEXT_SIZE = (420, 220)
DEFAULT_IMAGE_SIZE = (480, 480)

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
    }
    if text in aliases:
        return aliases[text]
    raise ValueError("kind must be 'text' (текст) or 'image' (картинка)")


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
        self.document().setDocumentMargin(8)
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

    def __init__(
        self,
        block_id: str,
        kind: str,
        *,
        base_dir: Path | None = None,
        scroll_mode: str = "auto",
        show_header: bool = True,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.block_id = str(block_id)
        self.kind = normalize_kind(kind)
        self._base_dir = Path(base_dir) if base_dir is not None else Path.cwd()
        self._scroll_mode = normalize_scroll(scroll_mode)
        self._show_header = bool(show_header)
        self._title_suffix = ""
        self._html = ""
        self._plain_text = ""
        self._image_path: Path | None = None
        self._source_image: QImage | None = None
        self._background = QColor(DEFAULT_BACKGROUND)
        self._background.setAlpha(238)
        self._opacity = DEFAULT_OPACITY
        self._drag_offset: QPoint | None = None
        self._resize_edges = 0
        self._resize_start_global = QPoint()
        self._resize_start_geometry = QRect()
        self._rendering = False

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
        self._view.setGeometry(FRAME_MARGIN, HEADER_HEIGHT, 100, 100)
        self._view.viewport().setCursor(Qt.CursorShape.SizeAllCursor)
        self._view.viewport().installEventFilter(self)
        self._apply_scroll_policy()
        self._layout_view()

    def scroll_mode(self) -> str:
        return self._scroll_mode

    def show_header(self) -> bool:
        return self._show_header

    def _header_height(self) -> int:
        return HEADER_HEIGHT if self._show_header else 0

    def set_header(self, visible: bool) -> None:
        value = bool(visible)
        if value == self._show_header:
            return
        self._show_header = value
        self._layout_view()
        if self._image_path is not None:
            self._render_content()
        self.update()

    def set_scroll_mode(self, mode: str) -> None:
        self._scroll_mode = normalize_scroll(mode)
        self._apply_scroll_policy()

    def _apply_scroll_policy(self) -> None:
        if self._image_path is not None or self._scroll_mode == "never":
            self._view.set_scroll_policy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff, enabled=False)
        elif self._scroll_mode == "always":
            self._view.set_scroll_policy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn, enabled=True)
        else:
            self._view.set_scroll_policy(Qt.ScrollBarPolicy.ScrollBarAsNeeded, enabled=True)

    def is_scrollable(self) -> bool:
        return bool(
            self._view._scroll_enabled and self._view.verticalScrollBar().maximum() > 0
        )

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

    def set_style(self, background: str | None = None, opacity: float | None = None) -> None:
        if background is not None:
            text = str(background).strip()
            color = QColor(text)
            if not color.isValid():
                raise ValueError(f"invalid background color: {background!r}")
            self._background = color
            if color.alpha() == 255:
                self._background.setAlpha(238)
        if opacity is not None:
            try:
                value = float(opacity)
            except (TypeError, ValueError) as exc:
                raise ValueError(f"invalid opacity: {opacity!r}") from exc
            self._opacity = max(0.2, min(1.0, value))
            self.setWindowOpacity(self._opacity)
        self.update()

    def set_content(
        self,
        *,
        html: str | None = None,
        text: str | None = None,
        image_path: Path | None = None,
    ) -> None:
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

    def html_content(self) -> str:
        if self._image_path is not None:
            return f'<img src="{self._image_path.as_posix()}" />'
        return self._plain_text or self._html

    def _render_content(self) -> None:
        if self._rendering:
            return
        self._rendering = True
        try:
            view = self._view
            view.reset_resources()
            if self._image_path is not None and self._source_image is not None:
                image = self._source_image
                content_w = max(20, self.width() - 2 * FRAME_MARGIN)
                content_h = max(20, self.height() - self._header_height() - FRAME_MARGIN)
                avail_w = max(10, content_w - 16)
                avail_h = max(10, content_h - 16)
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
    def _layout_view(self) -> None:
        content_w = max(10, self.width() - 2 * FRAME_MARGIN)
        content_h = max(10, self.height() - self._header_height() - FRAME_MARGIN)
        top = FRAME_MARGIN if not self._show_header else HEADER_HEIGHT
        self._view.setGeometry(FRAME_MARGIN, top, content_w, content_h)

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt API
        super().resizeEvent(event)
        self._layout_view()
        if self._image_path is not None:
            self._render_content()

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt API
        try:
            self._paint_overlay(event)
        except Exception:  # noqa: BLE001 - painting must never abort the app
            write_crash_log("[overlay paint] " + traceback.format_exc())

    def _paint_overlay(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(1.2, 1.2, self.width() - 2.4, self.height() - 2.4)
        accent = KIND_ACCENTS.get(self.kind, QColor("#5aa9ff"))
        border = QColor(accent)
        border.setAlpha(175)
        painter.setPen(QPen(border, 1.4))
        painter.setBrush(self._background)
        painter.drawRoundedRect(rect, 10.0, 10.0)
        if self._show_header:
            # Title strip separator
            sep = QColor(255, 255, 255, 30)
            painter.setPen(QPen(sep, 1.0))
            y = float(HEADER_HEIGHT)
            painter.drawLine(10, y, self.width() - 10, y)
            # Title label
            title_font = QFont("Segoe UI", 8)
            title_font.setWeight(QFont.Weight.DemiBold)
            painter.setFont(title_font)
            title_color = QColor(accent)
            title_color.setAlpha(235)
            painter.setPen(title_color)
            metrics = QFontMetrics(title_font)
            title = metrics.elidedText(self._kind_title(), Qt.TextElideMode.ElideRight, max(20, self.width() - 30))
            painter.drawText(
                QRectF(12.0, 1.0, max(20.0, self.width() - 24.0), HEADER_HEIGHT - 2.0),
                int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft),
                title,
            )
        # Resize grip (bottom-right corner)
        grip_color = QColor(255, 255, 255, 90)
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
        if button != Qt.MouseButton.LeftButton:
            return False
        edges = self._edges_at(local_pos)
        self._resize_start_global = global_pos
        self._resize_start_geometry = self.geometry()
        if edges:
            self._resize_edges = edges
            self._drag_offset = None
        else:
            self._resize_edges = 0
            self._drag_offset = global_pos - self.frameGeometry().topLeft()
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            self._view.viewport().setCursor(Qt.CursorShape.ClosedHandCursor)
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
            self.setGeometry(geo)
            return True
        if self._drag_offset is not None and buttons & Qt.MouseButton.LeftButton:
            self.move(global_pos - self._drag_offset)
            return True
        return False

    def _end_mouse_interaction(self) -> bool:
        if self._drag_offset is None and not self._resize_edges:
            return False
        self._drag_offset = None
        self._resize_edges = 0
        self.setCursor(Qt.CursorShape.SizeAllCursor)
        self._view.viewport().setCursor(Qt.CursorShape.SizeAllCursor)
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
        if obj is self._view.viewport():
            etype = event.type()
            if etype == QEvent.Type.MouseButtonPress:
                global_pos = event.globalPosition().toPoint()
                local_pos = self.mapFromGlobal(global_pos)
                if self._begin_mouse_interaction(local_pos, global_pos, event.button()):
                    return True
            elif etype == QEvent.Type.MouseMove:
                global_pos = event.globalPosition().toPoint()
                if self._update_mouse_interaction(global_pos, event.buttons()):
                    return True
                if not (event.buttons() & Qt.MouseButton.LeftButton):
                    local_pos = self.mapFromGlobal(global_pos)
                    cursor = self._cursor_for_edges(self._edges_at(local_pos))
                    self._view.viewport().setCursor(cursor)
            elif etype == QEvent.Type.MouseButtonRelease:
                if event.button() == Qt.MouseButton.LeftButton and self._end_mouse_interaction():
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

    # --- geometry helpers ---------------------------------------------
    @staticmethod
    def _dpr() -> float:
        screen = QGuiApplication.primaryScreen()
        if screen is None:
            return 1.0
        try:
            return max(0.5, float(screen.devicePixelRatio()))
        except Exception:  # noqa: BLE001
            return 1.0

    def _physical_geometry(self, window: OverlayWindow) -> tuple[int, int, int, int]:
        dpr = self._dpr()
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
        dpr = self._dpr()
        geo = window.geometry()
        new_w = geo.width() if width is None else max(MIN_WIDTH, int(round(int(width) / dpr)))
        new_h = geo.height() if height is None else max(MIN_HEIGHT, int(round(int(height) / dpr)))
        new_x = geo.x() if x is None else int(round(int(x) / dpr))
        new_y = geo.y() if y is None else int(round(int(y) / dpr))
        if new_w != geo.width() or new_h != geo.height():
            window.resize(new_w, new_h)
        if new_x != geo.x() or new_y != geo.y():
            window.move(new_x, new_y)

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

    def _block_info(self, window: OverlayWindow, *, include_content: bool = False) -> dict[str, Any]:
        x, y, width, height = self._physical_geometry(window)
        info: dict[str, Any] = {
            "id": window.block_id,
            "kind": window.kind,
            "name": KIND_TITLES.get(window.kind, window.kind),
            "title": window.title_text(),
            "visible": bool(window.isVisible()),
            "x": x,
            "y": y,
            "width": width,
            "height": height,
            "has_image": window.has_image(),
            "header": bool(window.show_header()),
            "scroll_mode": window.scroll_mode(),
            "scrollable": window.is_scrollable(),
        }
        if window.has_image():
            info["image_path"] = window.image_path()
        html = window.html_content()
        if include_content:
            info["html"] = html[:8000]
        else:
            info["content_preview"] = " ".join(html.split())[:200]
        return info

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
        x: Any = None,
        y: Any = None,
        width: Any = None,
        height: Any = None,
        background: Any = None,
        opacity: Any = None,
        scroll: Any = None,
        header: Any = None,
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
                x=x,
                y=y,
                width=width,
                height=height,
                background=background,
                opacity=opacity,
                scroll=scroll,
                header=header,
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
                parent=None,
            )
            self._blocks[requested_id] = window
            window.geometry_changed.connect(
                lambda bid=requested_id: self._on_window_geometry_changed(bid)
            )
            dx, dy, dw, dh = self._default_geometry(resolved_kind, len(self._blocks) - 1)
            window.setGeometry(dx, dy, dw, dh)
        else:
            if scroll is not None:
                window.set_scroll_mode(normalize_scroll(scroll))
            if header is not None:
                window.set_header(_as_bool(header, True))
        if title is not None:
            window.set_title(str(title))
        if background is not None or opacity is not None:
            window.set_style(background=background, opacity=opacity)
        has_content = image_path is not None or html is not None or text is not None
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
        elif created:
            raise ValueError("content is required for a new block: provide html, text, or image_path")
        # Geometry: use given physical screen pixels or keep the current/user-moved geometry.
        if x is not None or y is not None or width is not None or height is not None:
            self._set_physical_geometry(window, x, y, width, height)
        window.show()
        window.raise_()
        info = self._block_info(window, include_content=True)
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

    def hide(self, *, block_id: Any = None, kind: Any = None) -> dict[str, Any]:
        if threading.current_thread() is not self._main_thread:
            return self._call(self.hide, block_id=block_id, kind=kind)
        ids: list[str] = []
        bid = "" if block_id is None else str(block_id).strip()
        if bid:
            window = self._blocks.get(bid)
            if window is None:
                raise ValueError(f"overlay block '{bid}' not found")
            targets = [window]
        else:
            targets = list(self._blocks.values())
            if kind is not None and str(kind).strip():
                resolved = normalize_kind(kind)
                targets = [w for w in targets if w.kind == resolved]
        for window in targets:
            window.hide()
            ids.append(window.block_id)
        if ids:
            self._notify(f"[overlay] hide {', '.join(ids)}")
        return {"hidden": len(ids), "ids": ids}

    def clear(self, *, block_id: Any = None, kind: Any = None) -> dict[str, Any]:
        if threading.current_thread() is not self._main_thread:
            return self._call(self.clear, block_id=block_id, kind=kind)
        bid = "" if block_id is None else str(block_id).strip()
        if bid:
            windows = [self._blocks[bid]] if bid in self._blocks else []
            if not windows:
                raise ValueError(f"overlay block '{bid}' not found")
        else:
            windows = list(self._blocks.values())
            if kind is not None and str(kind).strip():
                resolved = normalize_kind(kind)
                windows = [w for w in windows if w.kind == resolved]
        ids = [w.block_id for w in windows]
        for window in windows:
            self._blocks.pop(window.block_id, None)
            try:
                window.close()
                window.deleteLater()
            except Exception:  # noqa: BLE001
                pass
        if ids:
            self._notify(f"[overlay] clear {', '.join(ids)}")
        return {"removed": len(ids), "ids": ids}

    def list_blocks(self, *, kind: Any = None) -> list[dict[str, Any]]:
        if threading.current_thread() is not self._main_thread:
            return self._call(self.list_blocks, kind=kind)
        windows = list(self._blocks.values())
        if kind is not None and str(kind).strip():
            resolved = normalize_kind(kind)
            windows = [w for w in windows if w.kind == resolved]
        return [self._block_info(w) for w in sorted(windows, key=lambda w: w.block_id)]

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
        x, y, width, height = self._physical_geometry(window)
        self._notify(f"[overlay] {block_id} moved/resized to {x},{y} {width}x{height}")

    def close_all(self) -> None:
        if threading.current_thread() is not self._main_thread:
            try:
                self._call(self.close_all)
            except Exception:  # noqa: BLE001
                pass
            return
        self._closed = True
        for window in list(self._blocks.values()):
            try:
                window.close()
                window.deleteLater()
            except Exception:  # noqa: BLE001
                pass
        self._blocks.clear()
