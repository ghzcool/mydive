"""Offline streaming wake-word detection with TinyASR."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import numpy as np

from ..stt import tinyasr_models as tm
from ..stt.tinyasr_native import TinyAsrEngine, _words_to_text, find_tinyasr_library
from .base import WakeWordDetector
from .vosk_wake import _edit_distance_at_most_one, normalize_text

logger = logging.getLogger(__name__)


class TinyAsrWakeDetector(WakeWordDetector):
    """Streaming TinyASR session that matches the configured wake phrase/aliases."""

    context_name = "wake module 'tinyasr'"

    def __init__(self, options: dict[str, Any]):
        self.options = dict(options)
        phrase = str(options.get("phrase", "компьютер") or "компьютер")
        aliases = options.get("aliases") or []
        if isinstance(aliases, str):
            aliases = [aliases]
        normalized: list[str] = []
        for value in [phrase, *aliases]:
            text = normalize_text(str(value))
            if text and text not in normalized:
                normalized.append(text)
        phrase_norm = normalize_text(phrase)
        if phrase_norm and phrase_norm not in normalized:
            normalized.insert(0, phrase_norm)
        self.aliases = normalized
        self._alias_token_lists = [alias.split() for alias in normalized if alias.split()]
        self.sample_rate = int(options.get("sample_rate", 16000))
        self.model_setting = str(options.get("model", "") or "").strip()
        self.language_setting = str(options.get("language", "") or "").strip()
        self.threads = int(options.get("threads", 0) or 0)
        root = Path(str(options.get("_root", ".") or ".")).expanduser()
        self.root = root
        download_root = Path(
            str(options.get("download_root", "models/tinyasr") or "models/tinyasr")
            .replace("\\", "/")
        ).expanduser()
        if not download_root.is_absolute():
            download_root = root / download_root
        self.download_root = download_root

        model_id = tm.resolve_model_id(self.model_setting, self.language_setting or "ru")
        language = tm.resolve_model_language(model_id, self.language_setting) if self.language_setting else None
        if language is None:
            # Streaming recognition needs one concrete language. For auto mode
            # prefer Russian when the model supports it, otherwise the first one.
            try:
                language = tm.resolve_model_language(model_id, "ru")
            except ValueError:
                languages = tm.model_languages(model_id)
                if not languages:
                    raise RuntimeError(f"TinyASR model {model_id!r} has no languages") from None
                language = languages[0]
        self.model_id = model_id
        self.language = language
        paths = tm.ensure_downloaded(self.download_root, model_id, language)
        library = find_tinyasr_library(self.root)
        if library is None:
            raise RuntimeError(
                "TinyASR runtime library (tinyasr.dll) is not installed. "
                "Update MyDive resources (deps/tinyasr.zip)."
            )
        self._engine = TinyAsrEngine(library)
        self._engine.load_model(paths["asr"], paths["vad"], threads=self.threads)
        self._engine_language = self._engine._match_language(language) or language
        self._committed: list[dict[str, Any]] = []
        self._draft: list[dict[str, Any]] = []
        self._start_stream()

    def _start_stream(self) -> None:
        self._engine.start_stream(self._engine_language, low_cpu=False)

    def reset(self) -> None:
        self._committed = []
        self._draft = []
        try:
            self._engine.close_stream()
        except Exception:  # noqa: BLE001
            pass
        try:
            self._start_stream()
        except Exception as exc:  # noqa: BLE001 - wake detector must not kill the loop
            logger.warning("TinyASR wake stream reset failed: %s", exc)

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

    def _apply_events(self, events: list[dict[str, Any]]) -> bool:
        for event in events:
            kind = str(event.get("type") or "")
            if kind == "commit":
                words = event.get("words")
                if isinstance(words, list):
                    self._committed.extend(item for item in words if isinstance(item, dict))
                self._draft = []
            elif kind == "replace":
                words = event.get("words")
                self._committed = [item for item in words if isinstance(item, dict)] if isinstance(words, list) else []
                self._draft = []
            elif kind == "partial":
                opened = event.get("open")
                tail = event.get("tail")
                self._draft = [
                    item
                    for item in [
                        *(opened if isinstance(opened, list) else []),
                        *(tail if isinstance(tail, list) else []),
                    ]
                    if isinstance(item, dict)
                ]
        text = _words_to_text(self._committed + self._draft)
        return self._matches(text)

    def feed(self, pcm16: bytes) -> bool:
        if not pcm16:
            return False
        usable = len(pcm16) - (len(pcm16) % 2)
        if usable <= 0:
            return False
        try:
            pcm = np.frombuffer(pcm16[:usable], dtype="<i2").astype(np.float32) / 32768.0
            events = self._engine.push_stream(pcm)
        except Exception as exc:  # noqa: BLE001 - keep the wake loop alive
            logger.warning("TinyASR wake feed error: %s", exc)
            self.reset()
            return False
        if self._apply_events(events):
            self.reset()
            return True
        return False

    def close(self) -> None:
        try:
            self._engine.close()
        except Exception:  # noqa: BLE001
            pass
