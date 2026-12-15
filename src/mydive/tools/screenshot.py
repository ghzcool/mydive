"""On-demand screen capture tool."""

from __future__ import annotations

import io
from typing import Any

from .base import ImageAttachment, Tool, ToolResult


class ScreenshotTool(Tool):
    name = "screenshot"
    description = (
        "Capture the current screen on demand. Returns the full screen size, captured area size, "
        "returned screenshot size, the screenshot/screen size ratio, the screen/screenshot coordinate "
        "scale factor and the origin, plus the image itself. Mouse coordinates use original screen "
        "pixels: convert image coordinates using the reported scale factor and origin."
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
            "max_width": {
                "type": "integer",
                "description": "Maximum width of the returned image in pixels (default 1600).",
            },
        },
    }

    def __init__(self, options: dict[str, Any] | None = None):
        super().__init__(options)
        self.default_max_width = int(self.options.get("max_width", 1600))
        self.quality = int(self.options.get("jpeg_quality", 80))

    def run(
        self,
        monitor: int = 1,
        region: list[int] | None = None,
        max_width: int | None = None,
    ) -> ToolResult:
        import mss
        from PIL import Image

        with mss.mss() as sct:
            monitors = sct.monitors
            if region is not None:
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

        orig_w, orig_h = image.size
        primary_w = int(monitors[1]["width"]) if len(monitors) > 1 else orig_w
        primary_h = int(monitors[1]["height"]) if len(monitors) > 1 else orig_h
        monitor_sizes = "; ".join(
            f"{i}: {int(m['width'])}x{int(m['height'])} at ({int(m['left'])},{int(m['top'])})"
            for i, m in enumerate(monitors[1:], start=1)
        )
        limit = int(max_width) if max_width else self.default_max_width
        scale_x = 1.0
        scale_y = 1.0
        if limit and orig_w > limit:
            new_w = limit
            new_h = max(1, round(orig_h * limit / orig_w))
            image = image.resize((new_w, new_h), Image.Resampling.LANCZOS)
            scale_x = orig_w / float(new_w)
            scale_y = orig_h / float(new_h)
        ret_w, ret_h = image.size

        buffer = io.BytesIO()
        image.save(buffer, format="JPEG", quality=self.quality)
        text = (
            f"Screen captured: full screen {primary_w}x{primary_h} px (monitors: {monitor_sizes or 'n/a'}); "
            f"captured area original {orig_w}x{orig_h} px at origin=({bbox['left']},{bbox['top']}); "
            f"returned screenshot {ret_w}x{ret_h} px; "
            f"size ratio screenshot/screen = {ret_w / float(primary_w):.4f} x {ret_h / float(primary_h):.4f} "
            f"(returned/captured area = {ret_w / float(orig_w):.4f} x {ret_h / float(orig_h):.4f}); "
            f"coordinate scale factor screen/screenshot = {scale_x:.4f} x {scale_y:.4f} "
            f"(screen_x = image_x * {scale_x:.4f} + {bbox['left']}, "
            f"screen_y = image_y * {scale_y:.4f} + {bbox['top']}). "
            "Mouse coordinates are original screen pixels."
        )
        return ToolResult(
            text=text,
            images=[ImageAttachment(data=buffer.getvalue(), mime="image/jpeg", label="screenshot")],
        )
