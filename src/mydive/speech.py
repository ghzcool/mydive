"""Shared speech coordination: global serialization, duplicate suppression and status."""

from __future__ import annotations

import difflib
import re
import threading
import time
from dataclasses import dataclass
from typing import Any


def normalize_speech_text(text: str) -> str:
    value = str(text or "").lower().replace("ё", "е")
    value = re.sub(r"[^\w\s]", " ", value, flags=re.UNICODE)
    return " ".join(value.split())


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
        self._current_text = ""
        self._current_norm = ""
        self._current_owner = ""
        self._current_token = 0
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
    ) -> tuple[SpeechLease | None, str]:
        """Acquire the single playback slot.

        Returns ``(lease, "acquired")`` or ``(None, reason)`` where reason is
        ``duplicate_current``, ``duplicate_recent``, ``busy``, ``cancelled`` or ``empty``.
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
                    self._current_text = str(text)
                    self._current_norm = norm
                    self._current_owner = str(owner or "unknown")
                    self._current_token = token
                    self._waiting = max(0, self._waiting - 1)
                    got = True
                    self._cond.notify_all()
                    return SpeechLease(token=token, text=str(text), norm=norm, owner=str(owner or "unknown")), "acquired"
            finally:
                if not got:
                    self._waiting = max(0, self._waiting - 1)
                    self._cond.notify_all()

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
            self._current_text = ""
            self._current_norm = ""
            self._current_owner = ""
            self._current_token = 0
            if completed and norm:
                now = time.monotonic()
                self._recent.append((now, norm, text, owner))
                self._prune_recent(now)
            self._cond.notify_all()
            return True

    def is_speaking(self) -> bool:
        with self._cond:
            return self._busy

    def current_text(self) -> str:
        with self._cond:
            return self._current_text

    def status(self) -> dict[str, Any]:
        with self._cond:
            now = time.monotonic()
            self._prune_recent(now)
            recent = [
                {"text": text, "owner": owner, "age_s": round(now - ts, 2)}
                for ts, _norm, text, owner in reversed(self._recent[-5:])
            ]
            return {
                "speaking": self._busy,
                "busy": self._busy,
                "current_text": self._current_text,
                "owner": self._current_owner,
                "queue": self._waiting,
                "recently_spoken": recent,
            }

    def reset_for_tests(self) -> None:
        with self._cond:
            self._busy = False
            self._current_text = ""
            self._current_norm = ""
            self._current_owner = ""
            self._current_token = 0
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
