"""Pluggable local image-model backend interface.

Image generation providers (``images/<name>.py``) select a backend module; a new
local model can be added by implementing ``LocalImageBackend`` and wiring it in a
provider without changing the agent tool or queue/lifecycle code.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .base import ImageGenerationResult


@dataclass
class LocalGenerationRequest:
    prompt: str
    width: int
    height: int
    steps: int
    seed: int
    negative_prompt: str = ""
    reference_image: Path | None = None
    strength: float = 0.6


class LocalImageBackend(ABC):
    """One in-process local model implementation (loaded and unloaded by the provider)."""

    name = ""

    def capabilities(self) -> dict[str, Any]:
        return {
            "text_to_image": True,
            "reference_image": False,
            "batch": True,
            "load_unload": True,
        }

    def ensure_dependencies(self) -> None:
        """Raise a clear, immediate error when the optional runtime is not installed."""

    @abstractmethod
    def load(self, cancel_event=None) -> None:
        """Load model weights into memory."""

    @abstractmethod
    def unload(self) -> None:
        """Release model weights and device memory."""

    @abstractmethod
    def is_loaded(self) -> bool:
        """Return True while model weights are resident in memory."""

    @abstractmethod
    def generate(
        self,
        request: LocalGenerationRequest,
        cancel_event=None,
    ) -> ImageGenerationResult:
        """Generate one image using the loaded model."""

    def status(self) -> dict[str, Any]:
        return {"backend": self.name, "loaded": self.is_loaded()}

    def cancel(self) -> None:
        """Optional hook for aborting work inside the backend."""

    def close(self) -> None:
        try:
            self.unload()
        except Exception:  # noqa: BLE001 - cleanup must never raise
            pass
