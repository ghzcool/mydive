"""Wake-word provider registry and factory."""

from __future__ import annotations

from typing import Any, Callable

from ..config import Config
from ..plugins import load_provider
from .base import WakeWordDetector
from .tinyasr_wake import TinyAsrWakeDetector
from .vosk_wake import VoskWakeDetector

BUILTINS: dict[str, Callable[[dict[str, Any]], WakeWordDetector]] = {
    "vosk": VoskWakeDetector,
    "tinyasr": TinyAsrWakeDetector,
}


def create_wake(cfg: Config, name: str | None = None) -> WakeWordDetector:
    active_stt = str(cfg.get("stt.active", "local_whisper") or "local_whisper")
    active = name or str(cfg.get("wake.active", "vosk") or "vosk")
    # A single active speech-recognition model: when TinyASR is selected for
    # STT, it also detects the wake phrase in wake-word mode (same model files,
    # no extra model selection or download).
    if name is None and active_stt == "tinyasr":
        active = "tinyasr"
    if active == "tinyasr":
        options = dict(cfg.section("stt.tinyasr"))
        options.update(
            {
                "phrase": cfg.get("wake.vosk.phrase", "компьютер"),
                "aliases": cfg.get("wake.vosk.aliases", []),
                "sample_rate": int(cfg.get("audio.sample_rate", 16000) or 16000),
                "_root": str(cfg.root),
            }
        )
    else:
        section = f"wake.{active}" if ":" not in active else "wake.custom"
        options = dict(cfg.section(section))
        options.setdefault("_root", str(cfg.root))
    return load_provider("wake", active, options, BUILTINS)


__all__ = ["BUILTINS", "WakeWordDetector", "create_wake"]
