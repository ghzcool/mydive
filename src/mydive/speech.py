"""Shared speech coordination: global serialization, duplicate suppression and status."""

from __future__ import annotations

import difflib
import io
import re
import threading
import time
import wave
from dataclasses import dataclass
from typing import Any


def normalize_speech_text(text: str) -> str:
    value = str(text or "").lower().replace("ё", "е")
    value = re.sub(r"[^\w\s]", " ", value, flags=re.UNICODE)
    return " ".join(value.split())


_SPEECH_SUFFIX_RE = re.compile(
    r"(?:иями|ями|ами|ого|его|ому|ему|ыми|ими|ией|иях|иям|ов|ев|ам|ям|ах|ях|ом|ем|"
    r"ой|ей|ий|ый|ая|яя|ое|ее|ые|ие|ую|юю|а|я|о|е|и|ы|у|ю|ь)$"
)
_SPEECH_STOPWORDS = frozenset(
    {
        "это", "этот", "эта", "эти", "этого", "этой", "этом", "как", "так", "уже",
        "еще", "все", "всё", "что", "чтобы", "или", "для", "при", "над", "под", "без",
        "про", "через", "после", "перед", "между", "тоже", "также", "только", "очень",
        "можно", "нужно", "было", "были", "быть", "есть", "его", "ее", "её", "их",
        "она", "они", "оно", "если", "когда", "тогда", "там", "тут", "здесь", "меня",
        "тебя", "вас", "нам", "вам", "мой", "твой", "свой", "наш", "ваш", "который",
        "которая", "которое", "которые", "сессия", "сессии", "сессию", "сообщает",
        "сообщил", "сообщила", "сообщение", "готово", "выполнено", "сделано", "задача",
        "задачи", "задачу", "результат", "статус", "отчет", "отчёт", "работа",
        "работает", "работу", "пожалуйста",
        "the", "and", "that", "this", "with", "have", "has", "was", "were", "are",
        "for", "from", "done", "ready", "completed", "status", "report", "session",
        "task", "result", "already", "now", "will", "can", "could", "should", "just",
        "very",
    }
)


def _speech_stem(word: str) -> str:
    stem = _SPEECH_SUFFIX_RE.sub("", word)
    if len(stem) < 3:
        stem = word
    return stem[:6]


def speech_content_tokens(text: str) -> list[str]:
    """Return coarse content-word stems used to detect paraphrased duplicates."""
    words = normalize_speech_text(text).split()
    tokens: list[str] = []
    for word in words:
        if len(word) < 3 or word in _SPEECH_STOPWORDS:
            continue
        stem = _speech_stem(word)
        if stem not in tokens:
            tokens.append(stem)
    return tokens


def speech_texts_restatement(first: str, second: str) -> bool:
    """Return True when two answers communicate essentially the same thing in different words."""
    if speech_texts_similar(first, second):
        return True
    a = normalize_speech_text(first)
    b = normalize_speech_text(second)
    if not a or not b:
        return False
    shorter, longer = (a, b) if len(a) <= len(b) else (b, a)
    if len(shorter) >= 12 and shorter in longer and len(shorter) / float(len(longer)) >= 0.6:
        return True
    ratio = 0.0
    if min(len(a), len(b)) >= 16:
        ratio = difflib.SequenceMatcher(None, a, b).ratio()
        if ratio >= 0.62:
            return True
    tokens_a = speech_content_tokens(first)
    tokens_b = speech_content_tokens(second)
    shared = set(tokens_a) & set(tokens_b)
    if len(shared) >= 2:
        overlap = (2.0 * len(shared)) / float(len(tokens_a) + len(tokens_b))
        if overlap >= 0.5 and ratio >= 0.48:
            return True
    return False


def speech_texts_similar(first: str, second: str) -> bool:
    """Return True when two utterances are essentially the same for duplicate suppression."""
    a = normalize_speech_text(first)
    b = normalize_speech_text(second)
    if not a or not b:
        return False
    if a == b:
        return True
    if min(len(a), len(b)) < 4:
        return False
    if (a in b or b in a) and min(len(a), len(b)) / float(max(len(a), len(b))) >= 0.75:
        return True
    return difflib.SequenceMatcher(None, a, b).ratio() >= 0.9


def wav_duration_s(wav: bytes) -> float:
    """Return WAV audio duration in seconds (0.0 when unavailable)."""
    try:
        with wave.open(io.BytesIO(wav), "rb") as handle:
            rate = handle.getframerate() or 0
            if rate <= 0:
                return 0.0
            return float(handle.getnframes()) / float(rate)
    except Exception:  # noqa: BLE001 - duration is optional metadata
        return 0.0


@dataclass
class SpeechLease:
    token: int
    text: str
    norm: str
    owner: str


class SpeechCoordinator:
    """Process-wide coordinator for one active speech playback at a time."""

    def __init__(self, recent_window_s: float = 6.0, max_recent: int = 24):
        self._cond = threading.Condition()
        self._next_token = 1
        self._busy = False
        self._playing = False
        self._current_text = ""
        self._current_norm = ""
        self._current_owner = ""
        self._current_token = 0
        self._current_started_at: float | None = None
        self._current_duration_s: float | None = None
        self._waiting = 0
        self._recent: list[tuple[float, str, str, str]] = []
        self.recent_window_s = float(recent_window_s)
        self.max_recent = max(1, int(max_recent))

    def _prune_recent(self, now: float) -> None:
        keep_seconds = max(60.0, self.recent_window_s * 4.0)
        self._recent = [item for item in self._recent if (now - item[0]) <= keep_seconds]
        if len(self._recent) > self.max_recent:
            self._recent = self._recent[-self.max_recent :]

    def _recent_duplicate(self, norm: str, now: float, window_s: float) -> str:
        if window_s <= 0:
            return ""
        for ts, old_norm, _text, _owner in reversed(self._recent):
            if (now - ts) <= window_s and speech_texts_similar(norm, old_norm):
                return "duplicate_recent"
        return ""

    def acquire(
        self,
        text: str,
        *,
        owner: str = "",
        cancel_event: threading.Event | None = None,
        check_recent: bool = True,
        recent_window_s: float | None = None,
        wait: bool = True,
        playing: bool = False,
        duration_s: float | None = None,
    ) -> tuple[SpeechLease | None, str]:
        """Acquire the single playback slot.

        Returns ``(lease, "acquired")`` or ``(None, reason)`` where reason is
        ``duplicate_current``, ``duplicate_recent``, ``busy``, ``cancelled`` or ``empty``.
        ``playing`` marks actual audio playback immediately; otherwise call
        :meth:`mark_playing` when playback actually starts.
        """
        norm = normalize_speech_text(text)
        if not norm:
            return None, "empty"
        window = self.recent_window_s if recent_window_s is None else max(0.0, float(recent_window_s))
        with self._cond:
            self._waiting += 1
            got = False
            try:
                while True:
                    if cancel_event is not None and cancel_event.is_set():
                        return None, "cancelled"
                    now = time.monotonic()
                    self._prune_recent(now)
                    if self._busy:
                        if speech_texts_similar(norm, self._current_norm):
                            return None, "duplicate_current"
                        if not wait:
                            return None, "busy"
                        self._cond.wait(0.05)
                        continue
                    if check_recent:
                        recent_reason = self._recent_duplicate(norm, now, window)
                        if recent_reason:
                            return None, recent_reason
                    token = self._next_token
                    self._next_token += 1
                    self._busy = True
                    self._playing = bool(playing)
                    self._current_text = str(text)
                    self._current_norm = norm
                    self._current_owner = str(owner or "unknown")
                    self._current_token = token
                    self._current_started_at = now if self._playing else None
                    duration = float(duration_s) if duration_s is not None else 0.0
                    self._current_duration_s = duration if duration > 0 else None
                    self._waiting = max(0, self._waiting - 1)
                    got = True
                    self._cond.notify_all()
                    return SpeechLease(token=token, text=str(text), norm=norm, owner=str(owner or "unknown")), "acquired"
            finally:
                if not got:
                    self._waiting = max(0, self._waiting - 1)
                    self._cond.notify_all()

    def mark_playing(self, lease: SpeechLease | None, *, duration_s: float | None = None) -> bool:
        """Mark the leased utterance as actually playing (with optional audio duration)."""
        if lease is None:
            return False
        with self._cond:
            if not self._busy or lease.token != self._current_token:
                return False
            self._playing = True
            self._current_started_at = time.monotonic()
            if duration_s is not None:
                value = float(duration_s)
                self._current_duration_s = value if value > 0 else None
            return True

    def release(self, lease: SpeechLease | None, *, completed: bool = True) -> bool:
        if lease is None:
            return False
        with self._cond:
            if not self._busy or lease.token != self._current_token:
                return False
            text = self._current_text
            norm = self._current_norm
            owner = self._current_owner
            self._busy = False
            self._playing = False
            self._current_text = ""
            self._current_norm = ""
            self._current_owner = ""
            self._current_token = 0
            self._current_started_at = None
            self._current_duration_s = None
            if completed and norm:
                now = time.monotonic()
                self._recent.append((now, norm, text, owner))
                self._prune_recent(now)
            self._cond.notify_all()
            return True

    def is_speaking(self) -> bool:
        with self._cond:
            return bool(self._busy and self._playing)

    def current_text(self) -> str:
        with self._cond:
            return self._current_text

    def status(self) -> dict[str, Any]:
        with self._cond:
            now = time.monotonic()
            self._prune_recent(now)
            playing = bool(self._busy and self._playing)
            elapsed: float | None = None
            remaining: float | None = None
            duration = self._current_duration_s
            if playing and self._current_started_at is not None:
                elapsed = max(0.0, now - self._current_started_at)
                if duration is not None:
                    remaining = max(0.0, duration - elapsed)
            recent = [
                {"text": text, "owner": owner, "age_s": round(now - ts, 2)}
                for ts, _norm, text, owner in reversed(self._recent[-5:])
            ]
            return {
                "is_speaking": playing,
                "speaking": playing,
                "playing": playing,
                "busy": bool(self._busy),
                "phase": "playing" if playing else ("synthesizing" if self._busy else "idle"),
                "current_text": self._current_text,
                "owner": self._current_owner,
                "queue": self._waiting,
                "queue_length": self._waiting,
                "elapsed_s": round(elapsed, 3) if elapsed is not None else None,
                "duration_s": round(duration, 3) if playing and duration is not None else None,
                "remaining_s": round(remaining, 3) if remaining is not None else None,
                "remaining_ms": int(round(remaining * 1000)) if remaining is not None else None,
                "recently_spoken": recent,
            }

    def reset_for_tests(self) -> None:
        with self._cond:
            self._busy = False
            self._playing = False
            self._current_text = ""
            self._current_norm = ""
            self._current_owner = ""
            self._current_token = 0
            self._current_started_at = None
            self._current_duration_s = None
            self._waiting = 0
            self._recent.clear()
            self._cond.notify_all()


_COORDINATOR = SpeechCoordinator()


def get_speech_coordinator() -> SpeechCoordinator:
    return _COORDINATOR


def reset_speech_coordinator() -> SpeechCoordinator:
    global _COORDINATOR
    _COORDINATOR = SpeechCoordinator()
    return _COORDINATOR
