"""Wake-word detector interface."""

from __future__ import annotations

from abc import ABC, abstractmethod


class WakeWordDetector(ABC):
    """Streaming detector fed with 16-bit mono PCM chunks."""

    @abstractmethod
    def reset(self) -> None:
        """Reset internal recognizer state."""

    @abstractmethod
    def feed(self, pcm16: bytes) -> bool:
        """Feed a chunk of int16 LE mono audio; return True when the wake phrase is heard."""
