"""Text-to-speech provider interface."""

from __future__ import annotations

from abc import ABC, abstractmethod


class TTSClient(ABC):
    """Synthesize text into WAV audio bytes."""

    @abstractmethod
    def synthesize(self, text: str, voice: str | None = None) -> bytes:
        """Return 16-bit PCM WAV bytes for the given text."""
