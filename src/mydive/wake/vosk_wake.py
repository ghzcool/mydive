"""Offline streaming wake-word detection with Vosk."""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Any

from .base import WakeWordDetector

logger = logging.getLogger(__name__)

DEFAULT_CONTROL_WORDS = (
    "стоп",
    "отмена",
    "отмени",
    "остановись",
    "останови",
    "хватит",
    "прекрати",
    "замолчи",
    "замолкни",
)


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
        raw_control = options.get("control_words", DEFAULT_CONTROL_WORDS)
        if isinstance(raw_control, str):
            raw_control = [raw_control]
        control_words: list[str] = []
        for item in raw_control or []:
            word = normalize_text(str(item))
            if word and word not in control_words:
                control_words.append(word)
        self._control_words = control_words
        self._control_recognizer = None
        self._control_enabled = False
        if self._control_words:
            try:
                self._control_recognizer = self._new_control_recognizer()
                self._control_enabled = True
            except Exception as exc:  # noqa: BLE001 - direct stop words are optional
                logger.warning("vosk control-word recognizer disabled: %s", exc)
                self._control_enabled = False
        self._recognizer = self._new_recognizer()

    def _new_recognizer(self):
        return self._vosk.KaldiRecognizer(self._model, float(self.sample_rate))

    def _new_control_recognizer(self):
        grammar = json.dumps([*self._control_words, "[unk]"], ensure_ascii=False)
        return self._vosk.KaldiRecognizer(self._model, float(self.sample_rate), grammar)

    def _reset_control(self) -> None:
        if not self._control_enabled:
            return
        try:
            self._control_recognizer = self._new_control_recognizer()
        except Exception:  # noqa: BLE001
            self._control_enabled = False
            self._control_recognizer = None

    def reset(self) -> None:
        self._recognizer = self._new_recognizer()
        self._reset_control()

    def feed_control(self, pcm16: bytes) -> str:
        """Recognize standalone control words (e.g. «стоп») without the wake phrase."""
        if not self._control_enabled or self._control_recognizer is None or not pcm16:
            return ""
        try:
            if self._control_recognizer.AcceptWaveform(pcm16):
                payload = json.loads(self._control_recognizer.Result())
                text = str(payload.get("text", ""))
            else:
                payload = json.loads(self._control_recognizer.PartialResult())
                text = str(payload.get("partial", ""))
        except Exception:  # noqa: BLE001 - never break wake monitoring
            self._control_enabled = False
            self._control_recognizer = None
            return ""
        tokens = normalize_text(text).split()
        for token in tokens:
            for word in self._control_words:
                if token == word or token.startswith(word):
                    self._reset_control()
                    return word
        return ""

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
