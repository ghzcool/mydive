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


class ScreenshotBatchTool(Tool):
    """Capture several screen areas or windows in one call with captions."""

    name = "screenshot_batch"
    description = (
        "Capture multiple screen areas or windows in one tool call (max 20), each with its own caption/label. "
        "Args: targets list of objects: {label?, window? (title substring), region? [x,y,w,h], monitor? (1-based), "
        "grid?, crosshair?}; optional top-level grid/crosshair defaults. Each capture is native 1:1 resolution, "
        "updates the shared ScreenMapping, and returns one JPEG per target in target order plus a captioned text "
        "summary. Use screenshot/screenshot_area for single frequent captures; batch is for several at once."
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
            "grid": {"type": "boolean", "description": "Default grid overlay for all targets."},
            "crosshair": {"type": "boolean", "description": "Default crosshair overlay for all targets."},
        },
        "required": ["targets"],
    }

    def __init__(self, options: dict[str, Any] | None = None):
        super().__init__(options)
        self._area = ScreenshotAreaTool(options)

    def _capture_one(
        self,
        target: dict[str, Any],
        *,
        default_grid: bool | None,
        default_crosshair: bool | None,
    ) -> ToolResult:
        window = target.get("window", target.get("title"))
        grid = target.get("grid", default_grid)
        crosshair = target.get("crosshair", default_crosshair)
        if window:
            return self._area.run(window=str(window), grid=grid, crosshair=crosshair)
        if target.get("region") is not None:
            region = target["region"]
            if not isinstance(region, (list, tuple)) or len(region) != 4:
                raise ValueError("target region must be [x, y, width, height]")
            x, y, w, h = (int(v) for v in region)
            return self._area.run(x=x, y=y, width=w, height=h, grid=grid, crosshair=crosshair)
        monitor = target.get("monitor")
        if monitor is not None:
            import mss

            with mss.mss() as sct:
                monitors = sct.monitors
                idx = int(monitor)
                if idx < 0 or idx >= len(monitors):
                    raise ValueError(f"monitor {idx} out of range; available: 0..{len(monitors) - 1}")
                bbox = monitors[idx]
            return self._area.run(
                x=int(bbox["left"]),
                y=int(bbox["top"]),
                width=int(bbox["width"]),
                height=int(bbox["height"]),
                grid=grid,
                crosshair=crosshair,
            )
        raise ValueError("each target requires window/title, region or monitor")

    def run(
        self,
        targets: list[dict[str, Any]],
        grid: bool | None = None,
        crosshair: bool | None = None,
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
                result = self._capture_one(target, default_grid=grid, default_crosshair=crosshair)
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
