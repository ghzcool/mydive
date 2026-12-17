"""Image-generation provider registry and factory."""

from __future__ import annotations

from typing import Any, Callable

from ..config import Config
from ..plugins import load_provider
from .base import ImageClient, ImageGenerationResult
from .openrouter import OpenRouterImageClient
from .zimage import ZImageClient

BUILTINS: dict[str, Callable[[dict[str, Any]], ImageClient]] = {
    "zimage": ZImageClient,
    "openrouter": OpenRouterImageClient,
}


def create_image_client(cfg: Config, name: str | None = None) -> ImageClient:
    """Create an image-generation provider from configuration."""
    active = str(name or cfg.get("images.active", "zimage") or "zimage")
    section = f"images.{active}" if ":" not in active else "images.custom"
    options = dict(cfg.section(section))
    options["_root"] = str(cfg.root)
    options["output_dir"] = str(cfg.get("images.output_dir", "artifacts/images") or "artifacts/images")
    options["max_pixels"] = int(cfg.get("images.max_pixels", 262144) or 0)
    options["provider_name"] = active
    return load_provider("images", active, options, BUILTINS)


__all__ = [
    "BUILTINS",
    "ImageClient",
    "ImageGenerationResult",
    "create_image_client",
]
