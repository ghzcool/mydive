"""On-demand screen capture tool with optional coordinate grid/crosshair and shared mapping."""

from __future__ import annotations

import io
import math
import threading
import time
from pathlib import Path
from typing import Any

from ..temp_paths import make_temp_dir

from .base import ImageAttachment, Tool, ToolResult


def _load_font(size: int = 12):
    from PIL import ImageFont

    size = max(12, int(size))
    for name in ("arial.ttf", "segoeui.ttf", "DejaVuSans.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except Exception:  # noqa: BLE001 - font availability varies
            continue
    try:
        return ImageFont.load_default(size=size)
    except Exception:  # noqa: BLE001
        try:
            return ImageFont.load_default()
        except Exception:  # noqa: BLE001
            return None


def _nice_grid_step(value: float) -> int:
    """Round a screen-pixel spacing to a readable 1/2/2.5/5 x 10^n step."""
    if value <= 1.0:
        return 1
    exponent = math.floor(math.log10(value))
    base = 10.0 ** exponent
    fraction = value / base
    choices = (1.0, 1.5, 2.0, 2.5, 3.0, 4.0, 5.0, 10.0)
    best = min(choices, key=lambda item: abs(item - fraction))
    return max(1, int(round(best * base)))


def choose_grid_step(scale_x: float, scale_y: float, configured: int = 0, target_px: float = 50.0) -> int:
    """Choose a screen-pixel grid step ~target_px apart on the scaled image."""
    if int(configured or 0) > 0:
        return max(1, int(configured))
    # scale_x/y is screen pixels per image pixel (>= 1 when downsized);
    # multiply by the desired image spacing to get the screen-pixel step.
    scale = max(abs(float(scale_x or 1.0)), abs(float(scale_y or 1.0)), 1e-6)
    return _nice_grid_step(float(target_px) * scale)


def _draw_grid_label(
    draw: Any,
    x: float,
    y: float,
    text: str,
    font: Any,
    width: int,
    height: int,
    *,
    anchor: str = "left",
) -> tuple[int, int]:
    """Draw a screen-coordinate label with a translucent plaque clamped inside the image."""
    bbox = draw.textbbox((0, 0), text, font=font)
    text_w = max(1, int(round(bbox[2] - bbox[0])))
    text_h = max(1, int(round(bbox[3] - bbox[1])))
    pad_x, pad_y = 3, 2
    plaque_w = text_w + pad_x * 2
    plaque_h = text_h + pad_y * 2
    if anchor == "right":
        left = x - plaque_w
    elif anchor == "center":
        left = x - plaque_w / 2.0
    else:
        left = x
    if anchor == "bottom":
        top = y - plaque_h
    elif anchor == "middle":
        top = y - plaque_h / 2.0
    else:
        top = y
    left = max(0.0, min(float(width - plaque_w), float(left)))
    top = max(0.0, min(float(height - plaque_h), float(top)))
    draw.rounded_rectangle(
        [left, top, left + plaque_w, top + plaque_h],
        radius=3,
        fill=(10, 12, 20, 175),
    )
    draw.text(
        (left + pad_x - bbox[0], top + pad_y - bbox[1]),
        text,
        fill=(255, 190, 230, 250),
        font=font,
    )
    return int(round(left)), int(round(top))


def _draw_overlays(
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
    grid_step: int,
    label_font_px: int = 12,
) -> tuple[Any, dict[str, Any]]:
    """Draw screen-coordinate grid/crosshair labels and return (image, metadata)."""
    from PIL import Image, ImageDraw

    width, height = image.size
    overlay = Image.new("RGBA", image.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    font_size = max(12, int(label_font_px or 12))
    font = _load_font(font_size)
    meta: dict[str, Any] = {
        "grid_step": int(grid_step),
        "label_font_px": int(font_size),
        "x_labels": [],
        "y_labels": [],
        "grid": bool(grid),
    }
    if grid and font is not None:
        step = max(1, int(grid_step))
        grid_color = (255, 105, 180, 78)
        # Vertical lines at screen multiples of step, labeled top and bottom.
        first_x = int(math.ceil(float(origin_x) / step) * step)
        sx = first_x
        while sx < origin_x + orig_w:
            img_x = (float(sx) - float(origin_x)) / float(scale_x)
            if -0.5 <= img_x <= width + 0.5:
                px = min(max(0.0, img_x), float(width - 1))
                draw.line([(px, 0), (px, height)], fill=grid_color, width=1)
                label = str(int(sx))
                _draw_grid_label(draw, px + 3, 2, label, font, width, height, anchor="left")
                _draw_grid_label(
                    draw, px + 3, height - 2, label, font, width, height, anchor="bottom"
                )
                meta["x_labels"].append({"screen": int(sx), "image": round(px, 2)})
            sx += step
        # Horizontal lines at screen multiples of step, labeled left and right.
        first_y = int(math.ceil(float(origin_y) / step) * step)
        sy = first_y
        while sy < origin_y + orig_h:
            img_y = (float(sy) - float(origin_y)) / float(scale_y)
            if -0.5 <= img_y <= height + 0.5:
                py = min(max(0.0, img_y), float(height - 1))
                draw.line([(0, py), (width, py)], fill=grid_color, width=1)
                label = str(int(sy))
                _draw_grid_label(draw, 2, py + 2, label, font, width, height, anchor="left")
                _draw_grid_label(
                    draw, width - 2, py + 2, label, font, width, height, anchor="right"
                )
                meta["y_labels"].append({"screen": int(sy), "image": round(py, 2)})
            sy += step

    if crosshair and cursor is not None and font is not None:
        cx, cy = cursor
        if origin_x <= cx < origin_x + orig_w and origin_y <= cy < origin_y + orig_h:
            img_x = (float(cx) - float(origin_x)) / float(scale_x)
            img_y = (float(cy) - float(origin_y)) / float(scale_y)
            cross_color = (0, 255, 190, 220)
            draw.line([(img_x, 0), (img_x, height)], fill=cross_color, width=1)
            draw.line([(0, img_y), (width, img_y)], fill=cross_color, width=1)
            radius = 7
            draw.ellipse(
                [img_x - radius, img_y - radius, img_x + radius, img_y + radius],
                outline=cross_color,
                width=2,
            )
            label = f"{cx},{cy}"
            label_x = img_x + 10 if img_x + 90 < width else img_x - 10
            label_y = img_y + 10 if img_y + 24 < height else img_y - 24
            _draw_grid_label(
                draw,
                label_x,
                label_y,
                label,
                font,
                width,
                height,
                anchor="right" if label_x < img_x else "left",
            )
            meta["crosshair"] = {"screen": (int(cx), int(cy)), "image": (round(img_x, 2), round(img_y, 2))}
    return Image.alpha_composite(image.convert("RGBA"), overlay).convert("RGB"), meta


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
        "Capture the current screen, monitor, window or region on demand. The returned JPEG is resized to "
        "max_width (default 1600, 0 = original) and overlaid by default with a coordinate grid whose "
        "labels are SCREEN pixel coordinates (top/bottom for X, left/right for Y, including negative "
        "coordinates on monitors with negative origin). Grid step is chosen automatically to keep lines "
        "~40-60 image pixels apart (or fixed tools.screenshot.grid_step screen px), labels are at least "
        "12 px with translucent plaques. Read the screen-coordinate label and pass it directly to "
        "mouse/input_queue (all tools use screen pixels; no coordinate_space or scale conversion needed). "
        "Optional crosshair=true marks the current cursor position. For tiny elements use screenshot_area "
        "(native 1:1) before clicking."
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
                "description": "Overlay the screen-coordinate grid with edge labels (default from tools.screenshot.grid, normally on).",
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
        self.default_grid = bool(self.options.get("grid", True))
        self.default_crosshair = bool(self.options.get("crosshair", False))
        self.grid_step = max(0, int(self.options.get("grid_step", 0) or 0))
        self.label_font_px = max(12, int(self.options.get("label_font_px", 12) or 12))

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

        use_grid = self.default_grid if grid is None else bool(grid)
        use_crosshair = self.default_crosshair if crosshair is None else bool(crosshair)
        chosen_step = choose_grid_step(scale_x, scale_y, self.grid_step)
        overlay_meta: dict[str, Any] = {}
        if use_grid or use_crosshair:
            image, overlay_meta = _draw_overlays(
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
                grid_step=chosen_step,
                label_font_px=self.label_font_px,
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
            cursor_text = (
                f"screen ({cx},{cy}), inside captured area" if in_bounds else f"screen ({cx},{cy}), outside captured area"
            )
        if use_grid:
            grid_text = (
                f"Grid ON: grid labeled in screen pixels, scale={scale_x:.4f}x{scale_y:.4f}, "
                f"origin=({origin_x},{origin_y}), step={chosen_step} screen px "
                f"({'fixed' if self.grid_step > 0 else 'auto from scale'}), "
                f"label font={self.label_font_px}px; X labels on top/bottom and Y labels on left/right "
                "are SCREEN coordinates (negative values included); read labels directly and pass them "
                "to mouse/input_queue as screen pixels (no recalc, coordinate_space not needed)."
            )
        else:
            grid_text = (
                "Grid OFF (pass grid=true to overlay screen-pixel coordinate labels); "
                "mouse/input_queue and all labels use screen pixels directly (no coordinate_space)."
            )
        window_note = f"window={str(window)!r}; " if window else ""
        text = (
            f"Screen captured: {window_note}full screen {primary_w}x{primary_h} px (monitors: {monitor_sizes or 'n/a'}); "
            f"captured area original {orig_w}x{orig_h} px at origin=({origin_x},{origin_y}); "
            f"returned screenshot {ret_w}x{ret_h} px ({resize_desc}); "
            f"size ratio screenshot/screen = {ret_w / float(primary_w):.4f} x {ret_h / float(primary_h):.4f} "
            f"(returned/captured area = {ret_w / float(orig_w):.4f} x {ret_h / float(orig_h):.4f}); "
            f"coordinate scale factor screen/screenshot = {scale_x:.4f} x {scale_y:.4f} "
            f"(screen_x = image_x * {scale_x:.4f} + {origin_x}, "
            f"screen_y = image_y * {scale_y:.4f} + {origin_y}). "
            f"Overlays: grid={'on' if use_grid else 'off'} (step {chosen_step}px), "
            f"crosshair={'on' if use_crosshair else 'off'}; cursor position: {cursor_text}. "
            + grid_text
        )
        return ToolResult(
            text=text,
            images=[ImageAttachment(data=buffer.getvalue(), mime="image/jpeg", label="screenshot")],
        )


class ScreenshotAreaTool(ScreenshotTool):
    """Capture a screen region at native 1:1 resolution for precise clicks and tiny text."""

    name = "screenshot_area"
    description = (
        "Capture a rectangular area of the screen (or a full window) in native 1:1 resolution (no resizing) "
        "for precise mouse operations or reading tiny text. Returns the area origin, native size, screen "
        "coordinate mapping (screen = origin + image pixel) and a native JPEG with optional coordinate grid "
        "labeled in SCREEN pixels (top/bottom X labels, left/right Y labels, origin already included; "
        "negative screen coordinates supported). For small elements take screenshot_area first, read the "
        "screen-coordinate labels, then pass those numbers directly to mouse/input_queue as screen pixels; "
        "no coordinate_space or manual offset/scale conversion is needed."
    )
    parameters = {
        "type": "object",
        "properties": {
            "x": {"type": "integer", "description": "Capture area left X in screen pixels."},
            "y": {"type": "integer", "description": "Capture area top Y in screen pixels."},
            "width": {"type": "integer", "description": "Capture area width in screen pixels (positive)."},
            "height": {"type": "integer", "description": "Capture area height in screen pixels (positive)."},
            "window": {
                "type": "string",
                "description": "Window title substring; captures the full window rectangle (x/y/width/height optional).",
            },
            "grid": {
                "type": "boolean",
                "description": "Overlay a coordinate grid labeled in screen pixels with translucent plaques.",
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
        use_grid = self.default_grid if grid is None else bool(grid)
        use_crosshair = self.default_crosshair if crosshair is None else bool(crosshair)
        step = choose_grid_step(1.0, 1.0, self.grid_step)
        if use_grid or use_crosshair:
            image, _meta = _draw_overlays(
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
                grid_step=step,
                label_font_px=self.label_font_px,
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
                    f"screen ({cx},{cy}), inside captured area at image ({cx - left},{cy - top})"
                )
            else:
                cursor_text = f"screen ({cx},{cy}), outside captured area"
        window_note = f"window={window_title!r}; " if window_title else ""
        if use_grid:
            grid_text = (
                f"Grid ON: labeled in screen pixels (origin=({left},{top}) already included in labels; "
                f"screen = image + origin), step={step} screen px "
                f"({'fixed' if self.grid_step > 0 else 'auto'}), font={self.label_font_px}px; "
                "read labels directly and pass to mouse/input_queue as screen pixels (no coordinate_space)."
            )
        else:
            grid_text = (
                "Grid OFF (pass grid=true to overlay screen-pixel labels); mouse/input_queue use screen pixels "
                "directly (no coordinate_space)."
            )
        text = (
            f"Native-resolution area screenshot: {window_note}captured area {ret_w}x{ret_h} px at screen origin "
            f"({left},{top}); full screen {primary_w}x{primary_h} px (monitors: {monitor_sizes or 'n/a'}); "
            f"returned screenshot {ret_w}x{ret_h} px at native 1:1 resolution (no resize); "
            "coordinate scale factor screen/screenshot = 1.0000 x 1.0000 "
            f"(screen_x = image_x + {left}, screen_y = image_y + {top}). "
            f"Overlays: grid={'on' if use_grid else 'off'} (step {step}px), "
            f"crosshair={'on' if use_crosshair else 'off'}; cursor position: {cursor_text}. "
            + grid_text
        )
        return ToolResult(
            text=text,
            images=[ImageAttachment(data=buffer.getvalue(), mime="image/jpeg", label="screenshot-area")],
        )


class ScreenshotBatchTool(Tool):
    """Capture several screen areas or windows in one call with captions."""

    name = "screenshot_batch"
    description = (
        "Capture multiple screen areas, monitors or windows in one tool call (max 20), each with its own caption/label. "
        "Args: targets list of objects: {label?, window? (title substring), region? [x,y,w,h], monitor? (1-based), "
        "max_width?, grid?, crosshair?}; optional top-level max_width/grid/crosshair defaults. Each capture is resized "
        "to max_width (like screenshot) and gets the screen-coordinate grid with labels in SCREEN pixels (read them "
        "directly and pass to mouse/input_queue; no coordinate_space/recalc). Returns one JPEG per target in target "
        "order plus a captioned text summary. Use screenshot/screenshot_area for single frequent captures; batch is "
        "for several at once."
    )
    parameters = {
        "type": "object",
        "properties": {
            "targets": {
                "type": "array",
                "description": "List of capture targets (window title, region or monitor).",
                "items": {
                    "type": "object",
                    "properties": {
                        "label": {"type": "string", "description": "Caption for this capture."},
                        "window": {"type": "string", "description": "Window title substring."},
                        "title": {"type": "string", "description": "Alias for window."},
                        "region": {
                            "type": "array",
                            "items": {"type": "integer"},
                            "minItems": 4,
                            "maxItems": 4,
                            "description": "Capture region [x,y,width,height] in screen pixels.",
                        },
                        "monitor": {"type": "integer", "description": "1-based monitor index (full monitor area)."},
                        "grid": {"type": "boolean"},
                        "crosshair": {"type": "boolean"},
                    },
                },
            },
            "max_width": {"type": "integer", "description": "Maximum width of each returned image (0 = original; default from tools.screenshot.max_width)."},
            "grid": {"type": "boolean", "description": "Default screen-coordinate grid overlay for all targets."},
            "crosshair": {"type": "boolean", "description": "Default crosshair overlay for all targets."},
        },
        "required": ["targets"],
    }

    def __init__(self, options: dict[str, Any] | None = None):
        super().__init__(options)
        self._shot = ScreenshotTool(options)

    def _capture_one(
        self,
        target: dict[str, Any],
        *,
        default_grid: bool | None,
        default_crosshair: bool | None,
        default_max_width: int | None = None,
    ) -> ToolResult:
        window = target.get("window", target.get("title"))
        grid = target.get("grid", default_grid)
        crosshair = target.get("crosshair", default_crosshair)
        max_width = target.get("max_width", default_max_width)
        if window:
            return self._shot.run(
                window=str(window), max_width=max_width, grid=grid, crosshair=crosshair
            )
        if target.get("region") is not None:
            region = target["region"]
            if not isinstance(region, (list, tuple)) or len(region) != 4:
                raise ValueError("target region must be [x, y, width, height]")
            return self._shot.run(
                region=[int(v) for v in region],
                max_width=max_width,
                grid=grid,
                crosshair=crosshair,
            )
        monitor = target.get("monitor")
        if monitor is not None:
            return self._shot.run(
                monitor=int(monitor),
                max_width=max_width,
                grid=grid,
                crosshair=crosshair,
            )
        raise ValueError("each target requires window/title, region or monitor")

    def run(
        self,
        targets: list[dict[str, Any]],
        grid: bool | None = None,
        crosshair: bool | None = None,
        max_width: int | None = None,
    ) -> ToolResult:
        if not isinstance(targets, list) or not targets:
            raise ValueError("targets must be a non-empty list")
        if len(targets) > 20:
            raise ValueError("too many targets (max 20)")
        blocks: list[str] = []
        images: list[ImageAttachment] = []
        errors = 0
        for index, target in enumerate(targets, start=1):
            if not isinstance(target, dict):
                errors += 1
                blocks.append(f"[{index}] invalid target")
                continue
            label = str(target.get("label") or target.get("window") or target.get("title") or f"target-{index}")
            try:
                result = self._capture_one(
                    target,
                    default_grid=grid,
                    default_crosshair=crosshair,
                    default_max_width=max_width,
                )
                if result.is_error:
                    raise RuntimeError(result.text)
                for image in result.images:
                    images.append(
                        ImageAttachment(data=image.data, mime=image.mime, label=f"{index}:{label}")
                    )
                blocks.append(f"[{index}] {label}\n{result.text}")
            except Exception as exc:  # noqa: BLE001
                errors += 1
                blocks.append(f"[{index}] {label}\nError: {type(exc).__name__}: {exc}")
        text = f"Batch screenshots: {len(targets)} target(s), errors={errors}.\n" + "\n---\n".join(blocks)
        return ToolResult(text=text, images=images, is_error=bool(errors and not images))


class ScreenshotBurstTool(Tool):
    """Capture a timed series/burst of screen or area screenshots."""

    name = "screenshot_burst"
    description = (
        "Capture a timed series of screenshots of the screen, monitor, window or region. Args: frames (number "
        "of shots, default 3, max 120), fps (frames per second, default 1), scale (resolution factor applied to "
        "width and height, default 0.5 = half native per axis), monitor (1-based, default 1), region [x,y,w,h] "
        "or window title substring, output_dir (default a new folder in the system temporary MyDive folder), "
        "jpeg_quality (default 80), format ('jpg'/'png'). Returns a list of saved frame paths and metadata."
    )
    parameters = {
        "type": "object",
        "properties": {
            "frames": {"type": "integer", "description": "Number of screenshots to take (default 3, max 120)."},
            "fps": {"type": "number", "description": "Capture rate in frames per second (default 1)."},
            "scale": {"type": "number", "description": "Resolution scale for each axis (default 0.5 = half native)."},
            "monitor": {"type": "integer", "description": "1-based monitor index when no region/window is given (default 1)."},
            "region": {
                "type": "array",
                "items": {"type": "integer"},
                "minItems": 4,
                "maxItems": 4,
                "description": "Optional [x,y,width,height] area in screen pixels.",
            },
            "window": {"type": "string", "description": "Optional window title substring."},
            "output_dir": {"type": "string", "description": "Folder for frames (default temp folder)."},
            "jpeg_quality": {"type": "integer", "description": "JPEG quality for jpg frames (default 80)."},
            "format": {"type": "string", "enum": ["jpg", "jpeg", "png"], "description": "Frame format (default jpg)."},
        },
        "required": [],
    }

    def __init__(self, options: dict[str, Any] | None = None):
        super().__init__(options)
        self._root = Path(str(self.options.get("_root", "."))).expanduser()
        self._cancel_event = threading.Event()

    def cancel(self) -> None:
        self._cancel_event.set()

    def run(
        self,
        frames: int = 3,
        fps: float = 1.0,
        scale: float = 0.5,
        monitor: int = 1,
        region: list[int] | None = None,
        window: str | None = None,
        output_dir: str | None = None,
        jpeg_quality: int = 80,
        format: str = "jpg",
    ) -> ToolResult:
        import mss
        from PIL import Image

        count = int(frames if frames is not None else 3)
        if count < 1 or count > 120:
            raise ValueError("frames must be between 1 and 120")
        rate = float(fps if fps is not None else 1.0)
        if rate <= 0 or rate > 30:
            raise ValueError("fps must be > 0 and <= 30")
        factor = float(scale if scale is not None else 0.5)
        if factor <= 0 or factor > 2.0:
            raise ValueError("scale must be > 0 and <= 2")
        fmt = str(format or "jpg").strip().lower()
        if fmt == "jpeg":
            fmt = "jpg"
        if fmt not in {"jpg", "png"}:
            raise ValueError("format must be jpg or png")
        if output_dir and str(output_dir).strip():
            out_dir = Path(str(output_dir).strip().strip('"')).expanduser()
            if not out_dir.is_absolute():
                out_dir = self._root / out_dir
            out_dir.mkdir(parents=True, exist_ok=True)
        else:
            out_dir = make_temp_dir(prefix="screenshots-")
        self._cancel_event.clear()
        saved: list[str] = []
        orig_size = (0, 0)
        ret_size = (0, 0)
        origin = (0, 0)
        interval = 1.0 / rate
        with mss.mss() as sct:
            monitors = sct.monitors
            if window:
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
                    raise ValueError(f"monitor {idx} out of range; available indices: 0..{len(monitors) - 1}")
                bbox = monitors[idx]
            origin = (int(bbox["left"]), int(bbox["top"]))
            start = time.monotonic()
            for frame_index in range(count):
                if self._cancel_event.is_set():
                    break
                target_time = start + frame_index * interval
                remaining = target_time - time.monotonic()
                if remaining > 0:
                    time.sleep(remaining)
                shot = sct.grab(bbox)
                image = Image.frombytes("RGB", shot.size, shot.rgb)
                orig_size = image.size
                new_w = max(1, int(round(orig_size[0] * factor)))
                new_h = max(1, int(round(orig_size[1] * factor)))
                if (new_w, new_h) != orig_size:
                    image = image.resize((new_w, new_h), Image.Resampling.LANCZOS)
                ret_size = image.size
                path = out_dir / f"frame-{len(saved) + 1:04d}.{fmt}"
                if fmt == "jpg":
                    image.save(path, format="JPEG", quality=max(1, min(100, int(jpeg_quality or 80))))
                else:
                    image.save(path, format="PNG")
                saved.append(str(path))
        if not saved:
            return ToolResult(text="Screenshot burst cancelled before any frame was captured.", is_error=True)
        lines = [
            f"Captured {len(saved)} frame(s) at {rate:g} fps; scale={factor:g}; "
            f"captured area {orig_size[0]}x{orig_size[1]} at origin=({origin[0]},{origin[1]}); "
            f"returned {ret_size[0]}x{ret_size[1]} px; output dir: {out_dir}",
            "Frames:",
        ]
        lines.extend(f"- {path}" for path in saved)
        return ToolResult(text="\n".join(lines))
