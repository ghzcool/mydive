"""TTS provider registry and factory."""

from __future__ import annotations

from typing import Any, Callable

from ..config import Config
from ..plugins import load_provider
from .base import TTSClient
from .macvox import MacVoxTTS
from .openai_speech import OpenAISpeechTTS
from .openrouter import OpenRouterTTS
from .piper import PiperTTS
from .sapi import SapiTTS
from .voxcpm2 import VoxCPM2TTS

BUILTINS: dict[str, Callable[[dict[str, Any]], TTSClient]] = {
    "macvox": MacVoxTTS,
    "voxcpm2": VoxCPM2TTS,
    "openai": OpenAISpeechTTS,
    "openrouter": OpenRouterTTS,
    "sapi": SapiTTS,
    "piper": PiperTTS,
}


def create_tts(cfg: Config, name: str | None = None) -> TTSClient:
    active = name or str(cfg.get("tts.active", "macvox"))
    section = f"tts.{active}" if ":" not in active else "tts.custom"
    options = dict(cfg.section(section))
    options.setdefault("_root", str(cfg.root))
    return load_provider("tts", active, options, BUILTINS)


__all__ = ["BUILTINS", "TTSClient", "create_tts"]
