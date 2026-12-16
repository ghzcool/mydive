"""Offline streaming wake-word detection with Vosk."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from .base import WakeWordDetector


def normalize_text(text: str) -> str:
    text = text.lower().replace("ё", "е")
    text = re.sub(r"[^\w\s]", " ", text, flags=re.UNICODE)
    return " ".join(text.split())


class VoskWakeDetector(WakeWordDetector):
    context_name = "wake module 'vosk'"

    def __init__(self, options: dict[str, Any]):
        self.options = dict(options)
        phrase = str(options.get("phrase", "алиса") or "алиса")
        aliases = options.get("aliases") or []
        if isinstance(aliases, str):
            aliases = [aliases]
        normalized = [normalize_text(str(a)) for a in aliases if str(a).strip()]
        phrase_norm = normalize_text(phrase)
        # The configured phrase always works even if aliases omitted it after editing.
        if phrase_norm and phrase_norm not in normalized:
            normalized.insert(0, phrase_norm)
        self.aliases = [a for a in normalized if a]
        self.sample_rate = int(options.get("sample_rate", 16000))

        model_path = Path(str(options.get("model_path", "models/vosk-model-small-ru-0.22"))).expanduser()
        if not model_path.is_absolute():
            root = Path(str(options.get("_root", "."))).expanduser()
            model_path = root / model_path
        self.model_path = model_path
        if not model_path.exists():
            raise RuntimeError(
                f"Vosk model not found at {model_path}. Run: python -m mydive download-models"
            )

        try:
            import vosk
        except ImportError as exc:  # pragma: no cover - optional dependency
            raise RuntimeError("vosk is not installed. Run: uv sync --extra wake") from exc

        try:
            vosk.SetLogLevel(-1)
        except Exception:  # noqa: BLE001
            pass
        self._vosk = vosk
        self._model = vosk.Model(str(model_path))
        self._recognizer = self._new_recognizer()

    def _new_recognizer(self):
        return self._vosk.KaldiRecognizer(self._model, float(self.sample_rate))

    def reset(self) -> None:
        self._recognizer = self._new_recognizer()

    def _matches(self, text: str) -> bool:
        tokens = normalize_text(text).split()
        for alias in self.aliases:
            for token in tokens:
                if token == alias or token.startswith(alias):
                    return True
        return False

    def feed(self, pcm16: bytes) -> bool:
        if not pcm16:
            return False
        if self._recognizer.AcceptWaveform(pcm16):
            payload = json.loads(self._recognizer.Result())
            text = str(payload.get("text", ""))
        else:
            payload = json.loads(self._recognizer.PartialResult())
            text = str(payload.get("partial", ""))
        if self._matches(text):
            self.reset()
            return True
        return False
