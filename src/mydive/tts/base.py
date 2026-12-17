"""Text-to-speech provider interface."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any


class TTSClient(ABC):
    """Synthesize text into WAV audio bytes."""

    @abstractmethod
    def synthesize(self, text: str, voice: str | None = None) -> bytes:
        """Return 16-bit PCM WAV bytes for the given text."""

    def synthesize_with_options(self, text: str, **options: Any) -> bytes:
        """Synthesize with optional per-call style/voice settings.

        Providers that do not support extra options (instructions, reference
        audio/image, model override, ...) only accept ``voice`` and raise a
        clear error for unsupported fields.
        """
        cleaned = {
            key: value
            for key, value in options.items()
            if value not in (None, "")
            and not (key == "speed" and _is_default_speed(value))
        }
        voice = cleaned.pop("voice", None)
        if cleaned:
            supported = ", ".join(sorted(cleaned))
            raise RuntimeError(
                f"Active TTS provider does not support advanced voice options: {supported}"
            )
        return self.synthesize(text, voice=str(voice) if voice is not None else None)

    def close(self) -> None:
        """Release network/client resources (no-op by default)."""


def _is_default_speed(value: Any) -> bool:
    try:
        return abs(float(value) - 1.0) < 1e-6
    except (TypeError, ValueError):
        return False
