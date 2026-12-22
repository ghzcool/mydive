"""Energy-based voice activity endpointer for one spoken command."""

from __future__ import annotations

import math
from collections import deque

import numpy as np

from .wav import AudioClip


class Endpointer:
    """Collects audio after a wake word until a trailing pause ends the command.

    States: ``waiting`` (no speech yet), ``speaking``, ``done`` (command recorded),
    ``timeout`` (no speech started within ``start_timeout_s``).
    """

    def __init__(
        self,
        sample_rate: int = 16000,
        rms_threshold: float = 0.02,
        silence_ms: int = 2000,
        min_speech_ms: int = 300,
        max_duration_s: float = 20.0,
        pre_roll_ms: int = 300,
        start_timeout_s: float = 6.0,
    ):
        self.sample_rate = int(sample_rate)
        self.rms_threshold = float(rms_threshold)
        self.silence_ms = float(silence_ms)
        self.min_speech_ms = float(min_speech_ms)
        self.max_duration_ms = float(max_duration_s) * 1000.0
        self.pre_roll_ms = float(pre_roll_ms)
        self.start_timeout_ms = float(start_timeout_s) * 1000.0

        self.state = "waiting"
        self._audio: list[np.ndarray] = []
        self._recorded_ms = 0.0
        self._speech_ms = 0.0
        self._silence_ms = 0.0
        self._waiting_ms = 0.0
        self._pre_roll: deque[tuple[np.ndarray, float]] = deque()
        self._pre_roll_buffered_ms = 0.0

    @property
    def finished(self) -> bool:
        return self.state in {"done", "timeout"}

    @property
    def speech_ms(self) -> float:
        return self._speech_ms

    @property
    def wait_progress(self) -> float | None:
        """Fraction (0..1) of the waiting-for-speech timeout elapsed, or None when not waiting."""
        if self.state != "waiting" or self.start_timeout_ms <= 0:
            return None
        return max(0.0, min(1.0, self._waiting_ms / self.start_timeout_ms))

    @property
    def wait_remaining_s(self) -> float | None:
        if self.state != "waiting" or self.start_timeout_ms <= 0:
            return None
        return max(0.0, (self.start_timeout_ms - self._waiting_ms) / 1000.0)

    def reset(self) -> None:
        self.__init__(  # type: ignore[misc]
            sample_rate=self.sample_rate,
            rms_threshold=self.rms_threshold,
            silence_ms=self.silence_ms,
            min_speech_ms=self.min_speech_ms,
            max_duration_s=self.max_duration_ms / 1000.0,
            pre_roll_ms=self.pre_roll_ms,
            start_timeout_s=self.start_timeout_ms / 1000.0,
        )

    @staticmethod
    def rms(pcm: np.ndarray) -> float:
        if pcm.size == 0:
            return 0.0
        data = np.asarray(pcm, dtype=np.float64)
        return float(math.sqrt(float(np.mean(data * data))))

    def _duration_ms(self, pcm: np.ndarray) -> float:
        return len(pcm) * 1000.0 / float(self.sample_rate)

    def feed(self, pcm: np.ndarray) -> bool:
        """Feed one chunk of float32 mono audio. Returns True when finished."""
        if self.finished:
            return True
        chunk = np.asarray(pcm, dtype=np.float32).reshape(-1)
        if chunk.size == 0:
            return False
        duration = self._duration_ms(chunk)
        loud = self.rms(chunk) >= self.rms_threshold

        if self.state == "waiting":
            self._waiting_ms += duration
            if loud:
                # Include buffered pre-roll so the first syllable is not clipped.
                for buffered, _ms in self._pre_roll:
                    self._audio.append(buffered)
                    self._recorded_ms += self._duration_ms(buffered)
                self._pre_roll.clear()
                self._pre_roll_buffered_ms = 0.0
                self._audio.append(chunk)
                self._recorded_ms += duration
                self._speech_ms += duration
                self.state = "speaking"
                self._silence_ms = 0.0
            else:
                self._pre_roll.append((chunk, duration))
                self._pre_roll_buffered_ms += duration
                while self._pre_roll and self._pre_roll_buffered_ms - self._pre_roll[0][1] >= self.pre_roll_ms:
                    _, old_ms = self._pre_roll.popleft()
                    self._pre_roll_buffered_ms -= old_ms
                if self.start_timeout_ms > 0 and self._waiting_ms >= self.start_timeout_ms:
                    self.state = "timeout"
                    return True
            return False

        # state == "speaking"
        self._audio.append(chunk)
        self._recorded_ms += duration
        if loud:
            self._speech_ms += duration
            self._silence_ms = 0.0
        else:
            self._silence_ms += duration

        if self._recorded_ms >= self.max_duration_ms:
            self.state = "done"
            return True
        if self._silence_ms >= self.silence_ms:
            self.state = "done"
            return True
        return False

    def clip(self) -> AudioClip | None:
        """Return the recorded clip, or None if there is no usable speech."""
        if not self._audio:
            return None
        pcm = np.concatenate(self._audio).astype(np.float32)
        clip = AudioClip(pcm, self.sample_rate)
        if clip.duration_s * 1000.0 < self.min_speech_ms or self._speech_ms < self.min_speech_ms:
            return None
        return clip
