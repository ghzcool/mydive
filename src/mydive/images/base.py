"""Image-generation provider interface and result types."""

from __future__ import annotations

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
    ) -> ImageGenerationResult:
        """Generate one image from a text prompt."""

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
        return {"provider": self.name, "loaded": False}

    def close(self) -> None:
        """Release resources when the tool/assistant is reloaded or stopped."""

    def cancel(self) -> None:
        """Abort the current generation if the user cancelled the task."""
