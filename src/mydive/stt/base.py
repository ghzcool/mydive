"""Speech-to-text provider interface."""

from __future__ import annotations

from abc import ABC, abstractmethod

from ..audio.wav import AudioClip


class STTClient(ABC):
    """Convert a mono float32 audio clip into text."""

    @abstractmethod
    def transcribe(self, clip: AudioClip, language: str | None = None) -> str:
        """Return recognized text (empty string when nothing was recognized)."""
