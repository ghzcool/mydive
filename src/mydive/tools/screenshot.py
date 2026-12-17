"""On-demand screen capture tool with optional coordinate grid/crosshair and shared mapping."""

from __future__ import annotations

import io
import math
import threading
from typing import Any

from .base import ImageAttachment, Tool, ToolResult


class ScreenMapping:
    """Mapping from the most recent screenshot pixels back to original screen pixels."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.origin_x = 0.0
        self.origin_y = 0.0
        self.scale_x = 1.0
        self.scale_y = 1.0
        self.image_w = 0
        self.image_h = 0
        self.valid = False

    def update(
        self,
        origin_x: float,
        origin_y: float,
        scale_x: float,
        scale_y: float,
        image_w: int,
        image_h: int,
    ) -> None:
        with self._lock:
            self.origin_x = float(origin_x)
            self.origin_y = float(origin_y)
            self.scale_x = float(scale_x)
            self.scale_y = float(scale_y)
            self.image_w = int(image_w)
            self.image_h = int(image_h)
            self.valid = True

    def to_screen(self, x: float, y: float) -> tuple[int, int]:
        with self._lock:
            if not self.valid:
                raise ValueError(
                    "No screenshot coordinates available yet: take a screenshot first or use screen coordinates."
                )
            screen_x = self.origin_x + float(x) * self.scale_x
            screen_y = self.origin_y + float(y) * self.scale_y
            return int(round(screen_x)), int(round(screen_y))

    def info(self) -> dict[str, Any]:
        with self._lock:
            return {
                "valid": self.valid,
                "origin_x": self.origin_x,
                "origin_y": self.origin_y,
                "scale_x": self.scale_x,
                "scale_y": self.scale_y,
                "image_w": self.image_w,
                "image_h": self.image_h,
            }


def _load_font(size: int = 12):
    from PIL import ImageFont

    for name in ("arial.ttf", "segoeui.ttf", "DejaVuSans.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except Exception:  # noqa: BLE001 - font availability varies
            continue
    try:
        return ImageFont.load_default()
    except Exception:  # noqa: BLE001
        return None


def _cursor_position() -> tuple[int, int] | None:
    """Return current cursor screen coordinates even when the cursor is hidden."""
    try:
        import ctypes
        from ctypes import wintypes

        point = wintypes.POINT()
        if ctypes.windll.user32.GetCursorPos(ctypes.byref(point)):
            return int(point.x), int(point.y)
    except Exception:  # noqa: BLE001 - non-Windows or restricted environment
        pass
    try:
        import pyautogui

        pos = pyautogui.position()
        return int(pos.x), int(pos.y)
    except Exception:  # noqa: BLE001
        return None


class ScreenshotTool(Tool):
    name = "screenshot"
    description = (
        "Capture the current screen on demand. Returns the full screen size, captured area size, "
        "returned screenshot size, the screenshot/screen size ratio, the screen/screenshot coordinate "
        "scale factor and origin, plus the image itself. Optional overlays: grid=true draws a faint "
        "translucent pink coordinate grid every 100 screen pixels with coordinate labels along the top/left "
        "edges; crosshair=true draws a crosshair at the current mouse cursor position even if the cursor is "
        "hidden. Mouse/input_queue accept either original screen pixels (coordinate_space='screen') or "
        "screenshot pixels directly (coordinate_space='screenshot') using the reported mapping."
    )
    parameters = {
        "type": "object",
        "properties": {
            "monitor": {
                "type": "integer",
                "description": "1-based monitor index; 1 is the primary monitor (default 1).",
            },
            "region": {
                "type": "array",
                "items": {"type": "integer"},
                "minItems": 4,
                "maxItems": 4,
                "description": "Optional capture region [x, y, width, height] in screen pixels.",
            },
            "window": {
                "type": "string",
                "description": "Optional window title substring; captures that window's rectangle instead of monitor/region.",
            },
            "max_width": {
                "type": "integer",
                "description": "Maximum width of the returned image in pixels (0 = original, no resize).",
            },
            "grid": {
                "type": "boolean",
                "description": "Overlay a faint translucent pink coordinate grid (step 100 screen px) with edge labels.",
            },
            "crosshair": {
                "type": "boolean",
                "description": "Overlay a crosshair at the current cursor position (even if cursor is hidden).",
            },
        },
    }

    def __init__(self, options: dict[str, Any] | None = None):
        super().__init__(options)
        self.default_max_width = int(self.options.get("max_width", 1600))
        self.quality = int(self.options.get("jpeg_quality", 80))
        self.default_grid = bool(self.options.get("grid", False))
        self.default_crosshair = bool(self.options.get("crosshair", False))
        self.grid_step = max(10, int(self.options.get("grid_step", 100)))
        screen_map = self.options.get("_screen_map")
        self.screen_map = screen_map if isinstance(screen_map, ScreenMapping) else ScreenMapping()

    def _draw_overlays(
        self,
        image: Any,
        *,
        origin_x: int,
        origin_y: int,
        orig_w: int,
        orig_h: int,
        scale_x: float,
        scale_y: float,
        grid: bool,
        crosshair: bool,
        cursor: tuple[int, int] | None,
    ):
        from PIL import Image, ImageDraw

        width, height = image.size
        overlay = Image.new("RGBA", image.size, (0, 0, 0, 0))
        draw = ImageDraw.Draw(overlay)
        font = _load_font(11)

        if grid:
            step = self.grid_step
            grid_color = (255, 105, 180, 70)
            label_color = (255, 105, 180, 175)
            # Vertical lines (screen X multiples).
            first_x = int(math.ceil(float(origin_x) / step) * step)
            sx = first_x
            while sx < origin_x + orig_w:
                img_x = (sx - origin_x) / scale_x
                if 0 <= img_x < width:
                    draw.line([(img_x, 0), (img_x, height)], fill=grid_color, width=1)
                    label = str(sx)
                    draw.text((img_x + 2, 2), label, fill=label_color, font=font)
                sx += step
            # Horizontal lines (screen Y multiples).
            first_y = int(math.ceil(float(origin_y) / step) * step)
            sy = first_y
            while sy < origin_y + orig_h:
                img_y = (sy - origin_y) / scale_y
                if 0 <= img_y < height:
                    draw.line([(0, img_y), (width, img_y)], fill=grid_color, width=1)
                    draw.text((2, img_y + 1), str(sy), fill=label_color, font=font)
                sy += step

        if crosshair and cursor is not None:
            cx, cy = cursor
            if (
                origin_x <= cx < origin_x + orig_w
                and origin_y <= cy < origin_y + orig_h
            ):
                img_x = (cx - origin_x) / scale_x
                img_y = (cy - origin_y) / scale_y
                cross_color = (0, 255, 190, 205)
                draw.line([(img_x, 0), (img_x, height)], fill=cross_color, width=1)
                draw.line([(0, img_y), (width, img_y)], fill=cross_color, width=1)
                radius = 7
                draw.ellipse(
                    [img_x - radius, img_y - radius, img_x + radius, img_y + radius],
                    outline=cross_color,
                    width=2,
                )
                label = f"{cx},{cy}"
                text_x = img_x + 10 if img_x + 80 < width else max(2, img_x - 72)
                text_y = img_y + 10 if img_y + 20 < height else max(2, img_y - 20)
                draw.rectangle(
                    [text_x - 3, text_y - 1, text_x + 68, text_y + 15],
                    fill=(0, 0, 0, 120),
                )
                draw.text((text_x, text_y), label, fill=cross_color, font=font)

        return Image.alpha_composite(image.convert("RGBA"), overlay).convert("RGB")

    def run(
        self,
        monitor: int = 1,
        region: list[int] | None = None,
        max_width: int | None = None,
        grid: bool | None = None,
        crosshair: bool | None = None,
        window: str | None = None,
    ) -> ToolResult:
        import mss
        from PIL import Image

        with mss.mss() as sct:
            monitors = sct.monitors
            if window:
                if region is not None:
                    raise ValueError("provide either window or region, not both")
                from .windows import get_window_rect

                wx, wy, ww, wh = get_window_rect(str(window))
                bbox = {"left": wx, "top": wy, "width": ww, "height": wh}
            elif region is not None:
                if len(region) != 4:
                    raise ValueError("region must be [x, y, width, height]")
                x, y, w, h = (int(v) for v in region)
                if w <= 0 or h <= 0:
                    raise ValueError("region width and height must be positive")
                bbox = {"left": x, "top": y, "width": w, "height": h}
            else:
                idx = int(monitor)
                if idx < 0 or idx >= len(monitors):
                    raise ValueError(
                        f"monitor {idx} out of range; available indices: 0..{len(monitors) - 1} "
                        "(0 = all monitors combined, 1 = primary)"
                    )
                bbox = monitors[idx]
            shot = sct.grab(bbox)
            image = Image.frombytes("RGB", shot.size, shot.rgb)

        cursor = _cursor_position()
        orig_w, orig_h = image.size
        primary_w = int(monitors[1]["width"]) if len(monitors) > 1 else orig_w
        primary_h = int(monitors[1]["height"]) if len(monitors) > 1 else orig_h
        monitor_sizes = "; ".join(
            f"{i}: {int(m['width'])}x{int(m['height'])} at ({int(m['left'])},{int(m['top'])})"
            for i, m in enumerate(monitors[1:], start=1)
        )
        limit = self.default_max_width if max_width is None else int(max_width)
        scale_x = 1.0
        scale_y = 1.0
        resized = False
        if limit > 0 and orig_w > limit:
            new_w = limit
            new_h = max(1, round(orig_h * limit / orig_w))
            image = image.resize((new_w, new_h), Image.Resampling.LANCZOS)
            scale_x = orig_w / float(new_w)
            scale_y = orig_h / float(new_h)
            resized = True
        ret_w, ret_h = image.size
        origin_x = int(bbox["left"])
        origin_y = int(bbox["top"])
        self.screen_map.update(origin_x, origin_y, scale_x, scale_y, ret_w, ret_h)

        use_grid = self.default_grid if grid is None else bool(grid)
        use_crosshair = self.default_crosshair if crosshair is None else bool(crosshair)
        if use_grid or use_crosshair:
            image = self._draw_overlays(
                image,
                origin_x=origin_x,
                origin_y=origin_y,
                orig_w=orig_w,
                orig_h=orig_h,
                scale_x=scale_x,
                scale_y=scale_y,
                grid=use_grid,
                crosshair=use_crosshair,
                cursor=cursor,
            )

        buffer = io.BytesIO()
        image.save(buffer, format="JPEG", quality=self.quality)
        resize_desc = (
            f"resized max_width={limit}" if resized else ("original (no resize)" if limit <= 0 else "original (fits max_width)")
        )
        cursor_text = "n/a"
        if cursor is not None:
            cx, cy = cursor
            in_bounds = origin_x <= cx < origin_x + orig_w and origin_y <= cy < origin_y + orig_h
            img_x = (cx - origin_x) / scale_x
            img_y = (cy - origin_y) / scale_y
            inside = f"inside captured area at screenshot ({img_x:.1f},{img_y:.1f})" if in_bounds else "outside captured area"
            cursor_text = f"screen ({cx},{cy}), {inside}"
        text = (
            f"Screen captured: full screen {primary_w}x{primary_h} px (monitors: {monitor_sizes or 'n/a'}); "
            f"captured area original {orig_w}x{orig_h} px at origin=({origin_x},{origin_y}); "
            f"returned screenshot {ret_w}x{ret_h} px ({resize_desc}); "
            f"size ratio screenshot/screen = {ret_w / float(primary_w):.4f} x {ret_h / float(primary_h):.4f} "
            f"(returned/captured area = {ret_w / float(orig_w):.4f} x {ret_h / float(orig_h):.4f}); "
            f"coordinate scale factor screen/screenshot = {scale_x:.4f} x {scale_y:.4f} "
            f"(screen_x = image_x * {scale_x:.4f} + {origin_x}, "
            f"screen_y = image_y * {scale_y:.4f} + {origin_y}). "
            f"Overlays: grid={'on' if use_grid else 'off'} (step {self.grid_step}px), "
            f"crosshair={'on' if use_crosshair else 'off'}; cursor position: {cursor_text}. "
            "Mouse/input_queue can use these screenshot pixels directly with coordinate_space='screenshot' "
            "(no manual recalculation), or original screen pixels with coordinate_space='screen'."
        )
        return ToolResult(
            text=text,
            images=[ImageAttachment(data=buffer.getvalue(), mime="image/jpeg", label="screenshot")],
        )


class ScreenshotAreaTool(ScreenshotTool):
    """Capture a screen region at native 1:1 resolution for precise clicks and tiny text."""

    name = "screenshot_area"
    description = (
        "Capture a rectangular area of the screen in native 1:1 resolution (no resizing) for precise mouse "
        "operations with real screen coordinates or for reading tiny text. Returns the area origin, native size, "
        "coordinate mapping (screen_x = x + image_x, screen_y = y + image_y), cursor position, optional faint pink "
        "100-px coordinate grid with edge labels and optional cursor crosshair, plus the native JPEG image. "
        "After this call mouse/input_queue accept returned image pixels directly with coordinate_space='screenshot', "
        "or original screen pixels with coordinate_space='screen'."
    )
    parameters = {
        "type": "object",
        "properties": {
            "x": {"type": "integer", "description": "Capture area left X in original screen pixels."},
            "y": {"type": "integer", "description": "Capture area top Y in original screen pixels."},
            "width": {"type": "integer", "description": "Capture area width in original screen pixels (positive)."},
            "height": {"type": "integer", "description": "Capture area height in original screen pixels (positive)."},
            "window": {
                "type": "string",
                "description": "Window title substring; captures the full window rectangle (x/y/width/height optional).",
            },
            "grid": {
                "type": "boolean",
                "description": "Overlay a faint translucent pink coordinate grid (step 100 screen px) with edge labels.",
            },
            "crosshair": {
                "type": "boolean",
                "description": "Overlay a crosshair at the current cursor position (even if cursor is hidden).",
            },
        },
        "required": [],
    }

    def __init__(self, options: dict[str, Any] | None = None):
        super().__init__(options)
        self.quality = int(self.options.get("jpeg_quality", 92))

    def run(
        self,
        x: int | None = None,
        y: int | None = None,
        width: int | None = None,
        height: int | None = None,
        grid: bool | None = None,
        crosshair: bool | None = None,
        window: str | None = None,
    ) -> ToolResult:
        import mss
        from PIL import Image

        window_title = ""
        if window:
            from .windows import get_window_rect

            left, top, w, h = get_window_rect(str(window))
            window_title = str(window)
        else:
            if x is None or y is None or width is None or height is None:
                raise ValueError("provide x, y, width, height or a window title")
            left = int(x)
            top = int(y)
            w = int(width)
            h = int(height)
        if w <= 0 or h <= 0:
            raise ValueError("area width and height must be positive")
        with mss.mss() as sct:
            monitors = sct.monitors
            all_bounds = monitors[0] if monitors else {"left": 0, "top": 0, "width": 0, "height": 0}
            s_left = int(all_bounds.get("left", 0))
            s_top = int(all_bounds.get("top", 0))
            s_w = int(all_bounds.get("width", 0))
            s_h = int(all_bounds.get("height", 0))
            if s_w > 0 and s_h > 0:
                if left < s_left or top < s_top or left + w > s_left + s_w or top + h > s_top + s_h:
                    raise ValueError(
                        f"area ({left},{top},{w},{h}) is outside screen bounds "
                        f"({s_left},{s_top},{s_w},{s_h})"
                    )
            bbox = {"left": left, "top": top, "width": w, "height": h}
            shot = sct.grab(bbox)
            image = Image.frombytes("RGB", shot.size, shot.rgb)
        cursor = _cursor_position()
        ret_w, ret_h = image.size
        self.screen_map.update(left, top, 1.0, 1.0, ret_w, ret_h)
        use_grid = self.default_grid if grid is None else bool(grid)
        use_crosshair = self.default_crosshair if crosshair is None else bool(crosshair)
        if use_grid or use_crosshair:
            image = self._draw_overlays(
                image,
                origin_x=left,
                origin_y=top,
                orig_w=ret_w,
                orig_h=ret_h,
                scale_x=1.0,
                scale_y=1.0,
                grid=use_grid,
                crosshair=use_crosshair,
                cursor=cursor,
            )
        buffer = io.BytesIO()
        image.save(buffer, format="JPEG", quality=self.quality)
        primary_w = int(monitors[1]["width"]) if len(monitors) > 1 else ret_w
        primary_h = int(monitors[1]["height"]) if len(monitors) > 1 else ret_h
        monitor_sizes = "; ".join(
            f"{i}: {int(m['width'])}x{int(m['height'])} at ({int(m['left'])},{int(m['top'])})"
            for i, m in enumerate(monitors[1:], start=1)
        )
        cursor_text = "n/a"
        if cursor is not None:
            cx, cy = cursor
            in_bounds = left <= cx < left + ret_w and top <= cy < top + ret_h
            if in_bounds:
                cursor_text = (
                    f"screen ({cx},{cy}), inside captured area at screenshot ({cx - left},{cy - top})"
                )
            else:
                cursor_text = f"screen ({cx},{cy}), outside captured area"
        window_note = f"window={window_title!r}; " if window_title else ""
        text = (
            f"Native-resolution area screenshot: {window_note}captured area {ret_w}x{ret_h} px at screen origin "
            f"({left},{top}); full screen {primary_w}x{primary_h} px (monitors: {monitor_sizes or 'n/a'}); "
            f"returned screenshot {ret_w}x{ret_h} px at native 1:1 resolution (no resize); "
            "coordinate scale factor screen/screenshot = 1.0000 x 1.0000 "
            f"(screen_x = image_x + {left}, screen_y = image_y + {top}). "
            f"Overlays: grid={'on' if use_grid else 'off'} (step {self.grid_step}px), "
            f"crosshair={'on' if use_crosshair else 'off'}; cursor position: {cursor_text}. "
            "Use mouse/input_queue coordinate_space='screenshot' with these returned image pixels directly "
            "for precise operations, or coordinate_space='screen' with original screen coordinates."
        )
        return ToolResult(
            text=text,
            images=[ImageAttachment(data=buffer.getvalue(), mime="image/jpeg", label="screenshot-area")],
        )
