"""Offline streaming wake-word detection with Vosk."""

from __future__ import annotations

import json
import logging
import re
import sys
from pathlib import Path
from typing import Any

from .base import WakeWordDetector

logger = logging.getLogger(__name__)


def normalize_text(text: str) -> str:
    text = text.lower().replace("ё", "е")
    text = re.sub(r"[^\w\s]", " ", text, flags=re.UNICODE)
    return " ".join(text.split())


def _edit_distance_at_most_one(first: str, second: str) -> bool:
    """Return True when two tokens differ by at most one inserted/deleted/replaced char."""
    a, b = str(first), str(second)
    if a == b:
        return True
    la, lb = len(a), len(b)
    if abs(la - lb) > 1:
        return False
    if la > lb:
        a, b = b, a
        la, lb = lb, la
    i = j = 0
    mismatches = 0
    while i < la and j < lb:
        if a[i] == b[j]:
            i += 1
            j += 1
            continue
        mismatches += 1
        if mismatches > 1:
            return False
        if la == lb:
            i += 1
            j += 1
        else:
            j += 1
    if j < lb:
        mismatches += 1
    return mismatches <= 1


class VoskWakeDetector(WakeWordDetector):
    context_name = "wake module 'vosk'"

    def __init__(self, options: dict[str, Any]):
        self.options = dict(options)
        phrase = str(options.get("phrase", "алиса") or "алиса")
        aliases = options.get("aliases") or []
        if isinstance(aliases, str):
            aliases = [aliases]
        normalized: list[str] = []
        for value in [phrase, *aliases]:
            text = normalize_text(str(value))
            if text and text not in normalized:
                normalized.append(text)
        # The configured phrase always works even if aliases omitted it after editing.
        phrase_norm = normalize_text(phrase)
        if phrase_norm and phrase_norm not in normalized:
            normalized.insert(0, phrase_norm)
        self.aliases = normalized
        self._alias_token_lists = [alias.split() for alias in normalized if alias.split()]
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
        self.unsupported_words: list[str] = []
        self._grammar = self._build_grammar()
        if self.unsupported_words:
            message = (
                "[wake] words not present in the Vosk model vocabulary: "
                + ", ".join(self.unsupported_words)
                + "; add a phonetic alias/recognized variant in wake.vosk.aliases"
            )
            logger.warning(message)
            print(message, file=sys.stderr, flush=True)
        self._recognizer = self._new_recognizer()

    def _build_grammar(self) -> list[str]:
        """Constrain Vosk to wake phrases when all words are in its vocabulary.

        A constrained grammar containing only the old/supported alias would make
        a newly configured phrase impossible to recognize, so if any word of any
        configured phrase is missing from the model vocabulary we leave the
        recognizer unconstrained and let fuzzy partial matching handle variants.
        """
        finder = getattr(self._model, "vosk_model_find_word", None)
        if not callable(finder):
            return []
        supported_phrases: list[str] = []
        unsupported: list[str] = []
        all_supported = True
        for alias in self.aliases:
            words = alias.split()
            if not words:
                continue
            missing = False
            for word in words:
                try:
                    found = finder(word)
                except Exception:  # noqa: BLE001
                    return []
                if isinstance(found, int) and found < 0:
                    unsupported.append(word)
                    missing = True
                elif found is None:
                    # Models without the vocabulary lookup are treated as unrestricted.
                    return []
            if missing:
                all_supported = False
            else:
                supported_phrases.append(alias)
        seen: list[str] = []
        for word in unsupported:
            if word not in seen:
                seen.append(word)
        self.unsupported_words = seen
        if not all_supported:
            return []
        return supported_phrases

    def _new_recognizer(self):
        if self._grammar:
            grammar = json.dumps([*self._grammar, "[unk]"], ensure_ascii=False)
            return self._vosk.KaldiRecognizer(
                self._model, float(self.sample_rate), grammar
            )
        return self._vosk.KaldiRecognizer(self._model, float(self.sample_rate))

    def reset(self) -> None:
        self._recognizer = self._new_recognizer()

    @staticmethod
    def _token_matches(alias_token: str, found_token: str) -> bool:
        if not alias_token or not found_token:
            return False
        if found_token == alias_token or found_token.startswith(alias_token):
            return True
        if len(alias_token) >= 5 and len(found_token) >= 5:
            return _edit_distance_at_most_one(alias_token, found_token)
        return False

    def _matches(self, text: str) -> bool:
        tokens = normalize_text(text).split()
        if not tokens:
            return False
        for alias_tokens in self._alias_token_lists:
            span = len(alias_tokens)
            if not span or len(tokens) < span:
                continue
            for start in range(0, len(tokens) - span + 1):
                if all(
                    self._token_matches(alias_tokens[offset], tokens[start + offset])
                    for offset in range(span)
                ):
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
