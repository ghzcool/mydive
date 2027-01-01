"""STT provider registry and factory."""

from __future__ import annotations

from typing import Any, Callable

from ..config import Config
from ..plugins import load_provider
from .base import STTClient
from .local_whisper import LocalWhisperSTT
from .openai_transcribe import OpenAITranscribeSTT
from .tinyasr_native import TinyAsrSTT

BUILTINS: dict[str, Callable[[dict[str, Any]], STTClient]] = {
    "local_whisper": LocalWhisperSTT,
    "tinyasr": TinyAsrSTT,
    "openai": OpenAITranscribeSTT,
}


def create_stt(cfg: Config, name: str | None = None) -> STTClient:
    active = name or str(cfg.get("stt.active", "local_whisper"))
    section = f"stt.{active}" if ":" not in active else "stt.custom"
    options = dict(cfg.section(section))
    options.setdefault("_root", str(cfg.root))
    return load_provider("stt", active, options, BUILTINS)


__all__ = ["BUILTINS", "STTClient", "create_stt"]
