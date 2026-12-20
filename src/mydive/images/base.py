"""Image-generation provider interface, result types and resolution helpers."""

from __future__ import annotations

import io
import math
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass
class ImageGenerationResult:
    """One generated image plus metadata about how it was produced."""

    data: bytes
    mime: str = "image/png"
    prompt: str = ""
    width: int = 0
    height: int = 0
    seed: int | None = None
    provider: str = ""
    mode: str = ""
    meta: dict[str, Any] = field(default_factory=dict)


def clamp_pixels(width: int, height: int, max_pixels: int | None) -> tuple[int, int]:
    """Scale width/height down proportionally so width*height <= max_pixels.

    Aspect ratio is preserved. ``max_pixels <= 0`` disables the limit.
    """
    w = max(1, int(width))
    h = max(1, int(height))
    limit = int(max_pixels or 0)
    if limit <= 0 or w * h <= limit:
        return w, h
    scale = math.sqrt(limit / float(w * h))
    return max(1, int(round(w * scale))), max(1, int(round(h * scale)))


def limit_image_data(
    data: bytes,
    mime: str,
    max_pixels: int | None,
) -> tuple[bytes, str, int, int, tuple[int, int] | None]:
    """Downscale encoded image bytes so width*height <= max_pixels.

    Returns ``(data, mime, width, height, original_size_or_None)``; the original
    bytes/mime are returned unchanged when the limit is disabled or satisfied.
    """
    limit = int(max_pixels or 0)
    if limit <= 0 or not data:
        return data, mime, 0, 0, None
    try:
        from PIL import Image

        with Image.open(io.BytesIO(data)) as image:
            w, h = image.size
            if w * h <= limit:
                return data, mime, int(w), int(h), None
            scale = math.sqrt(limit / float(w * h))
            new_w = max(1, int(round(w * scale)))
            new_h = max(1, int(round(h * scale)))
            resized = image.resize((new_w, new_h), Image.Resampling.LANCZOS)
            normalized_mime = str(mime or "image/png").lower().split(";")[0].strip()
            buffer = io.BytesIO()
            out_mime = normalized_mime
            if normalized_mime == "image/jpeg":
                if resized.mode not in ("RGB", "L"):
                    resized = resized.convert("RGB")
                resized.save(buffer, format="JPEG", quality=92)
            elif normalized_mime == "image/webp":
                resized.save(buffer, format="WEBP", quality=92)
            else:
                if resized.mode == "P":
                    resized = resized.convert("RGBA")
                resized.save(buffer, format="PNG")
                out_mime = "image/png"
            return buffer.getvalue(), out_mime, new_w, new_h, (w, h)
    except Exception:  # noqa: BLE001 - image limit must never break generation
        return data, mime, 0, 0, None


class ImageClient(ABC):
    """Text-to-image provider (local runtime or cloud API)."""

    name = ""

    def __init__(self, options: dict[str, Any] | None = None):
        self.options = dict(options or {})
        self.root = Path(str(self.options.get("_root", "."))).expanduser()

    def resolve_path(self, value: str | Path) -> Path:
        path = Path(str(value)).expanduser()
        return path if path.is_absolute() else (self.root / path)

    @abstractmethod
    def generate(
        self,
        prompt: str,
        *,
        width: int | None = None,
        height: int | None = None,
        steps: int | None = None,
        seed: int | None = None,
        negative_prompt: str = "",
        mode: str = "auto",
        reference_image: str | Path | None = None,
        strength: float | None = None,
    ) -> ImageGenerationResult:
        """Generate one image from a text prompt (optionally using a reference image)."""

    def capabilities(self) -> dict[str, Any]:
        """Describe what this provider supports so the agent can choose valid calls."""
        return {
            "text_to_image": True,
            "reference_image": False,
            "batch": True,
            "load_unload": False,
        }

    def load_model(self) -> str:
        """Preload/keep the model ready for fast repeated generation (if supported)."""
        return "This provider does not need a local model preload."

    def unload_model(self) -> str:
        """Release any loaded local model/process/VRAM."""
        return "This provider has no loaded local model to unload."

    def download_model(self) -> str:
        """Download required model files (if supported)."""
        return "This provider has no local model files to download."

    def status(self) -> dict[str, Any]:
        """Return a JSON-serializable status description."""
        return {
            "provider": self.name,
            "loaded": False,
            "capabilities": self.capabilities(),
        }

    def close(self) -> None:
        """Release resources when the tool/assistant is reloaded or stopped."""

    def cancel(self) -> None:
        """Abort the current generation if the user cancelled the task."""
