"""Wake-word provider registry and factory."""

from __future__ import annotations

from typing import Any, Callable

from ..config import Config
from ..plugins import load_provider
from .base import WakeWordDetector
from .vosk_wake import VoskWakeDetector

BUILTINS: dict[str, Callable[[dict[str, Any]], WakeWordDetector]] = {
    "vosk": VoskWakeDetector,
}


def create_wake(cfg: Config, name: str | None = None) -> WakeWordDetector:
    active = name or str(cfg.get("wake.active", "vosk"))
    section = f"wake.{active}" if ":" not in active else "wake.custom"
    options = dict(cfg.section(section))
    options.setdefault("_root", str(cfg.root))
    return load_provider("wake", active, options, BUILTINS)


__all__ = ["BUILTINS", "WakeWordDetector", "create_wake"]
