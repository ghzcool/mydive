"""Pause-based speech segmentation for continuous Whisper listening.

Streaming Silero VAD (bundled with faster-whisper) detects voice activity on
32 ms frames at 16 kHz. Speech segments end only after a continuous voice pause
of the configured duration; there is no timer-based maximum-length cut.
"""

from __future__ import annotations

import collections
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import numpy as np

SAMPLE_RATE = 16000
FRAME_SIZE = 512  # 32 ms at 16 kHz, Silero VAD v6 frame
VAD_CONTEXT_SIZE = 64


class StreamingSileroVad:
    """Streaming Silero VAD v6 from the faster-whisper package assets (CPU ONNX)."""

    def __init__(self) -> None:
        import onnxruntime

        # faster_whisper/__init__.py imports faster_whisper.audio, which imports
        # PyAV. The frozen build excludes PyAV (numpy audio is passed directly),
        # so install the compatibility stub before importing faster_whisper.
        from ..stt.compat import ensure_pyav_compat

        ensure_pyav_compat()
        from faster_whisper.utils import get_assets_path

        path = Path(get_assets_path()) / "silero_vad_v6.onnx"
        if not path.is_file():
            raise RuntimeError(f"Silero VAD model not found: {path}")
        opts = onnxruntime.SessionOptions()
        opts.inter_op_num_threads = 1
        opts.intra_op_num_threads = 1
        opts.enable_cpu_mem_arena = False
        opts.log_severity_level = 4
        self.session = onnxruntime.InferenceSession(
            str(path),
            providers=["CPUExecutionProvider"],
            sess_options=opts,
        )
        self.h = np.zeros((1, 1, 128), dtype=np.float32)
        self.c = np.zeros((1, 1, 128), dtype=np.float32)
        self.context = np.zeros((1, VAD_CONTEXT_SIZE), dtype=np.float32)

    def reset(self) -> None:
        self.h = np.zeros((1, 1, 128), dtype=np.float32)
        self.c = np.zeros((1, 1, 128), dtype=np.float32)
        self.context = np.zeros((1, VAD_CONTEXT_SIZE), dtype=np.float32)

    def prob(self, frame: np.ndarray) -> float:
        data = np.asarray(frame, dtype=np.float32).reshape(-1)
        if data.size != FRAME_SIZE:
            raise ValueError(f"Silero VAD frame must have {FRAME_SIZE} samples, got {data.size}")
        x = np.concatenate([self.context, data.reshape(1, FRAME_SIZE)], axis=1)
        output, self.h, self.c = self.session.run(
            None,
            {"input": x, "h": self.h, "c": self.c},
        )
        self.context = data[-VAD_CONTEXT_SIZE:].reshape(1, VAD_CONTEXT_SIZE).copy()
        return float(np.asarray(output).reshape(-1)[0])


@dataclass
class SpeechSegment:
    samples: np.ndarray
    duration_s: float
    queued_at: float


class PauseSegmenter:
    """Split 16 kHz audio into utterances by voice-pause duration (Silero VAD).

    A segment ends only when consecutive frames stay below the silence threshold
    for at least ``pause_ms``. No timer-based max length cut is applied.
    """

    def __init__(
        self,
        *,
        prob_fn: Callable[[np.ndarray], float] | None = None,
        sample_rate: int = SAMPLE_RATE,
        frame_size: int = FRAME_SIZE,
        threshold: float = 0.5,
        neg_threshold: float | None = None,
        pause_ms: int = 2000,
        min_speech_ms: int = 200,
        pre_roll_ms: int = 320,
        speech_pad_ms: int = 250,
    ) -> None:
        self.sample_rate = sample_rate
        self.frame_size = frame_size
        self.threshold = threshold
        self.neg_threshold = (
            float(neg_threshold)
            if neg_threshold is not None
            else max(threshold - 0.15, 0.01)
        )
        self.pause_samples = max(1, int(sample_rate * pause_ms / 1000))
        self.min_speech_samples = max(1, int(sample_rate * min_speech_ms / 1000))
        self.pad_samples = max(0, int(sample_rate * speech_pad_ms / 1000))
        self.pre_roll_frames = max(1, int(pre_roll_ms / (1000 * frame_size / sample_rate)))
        self._vad = None if prob_fn is not None else StreamingSileroVad()
        self._prob = prob_fn or self._vad.prob
        self._recent: collections.deque[tuple[int, np.ndarray, float]] = collections.deque(
            maxlen=self.pre_roll_frames
        )
        self._active_frames: list[tuple[int, np.ndarray, float]] = []
        self._processed_samples = 0
        self._last_voice_end = 0
        self._active = False
        self._buffer = np.zeros(0, dtype=np.float32)

    @property
    def is_speaking(self) -> bool:
        """True while VAD has detected an active utterance (before its pause)."""
        return bool(self._active)

    def reset(self) -> None:
        self._recent.clear()
        self._active_frames = []
        self._processed_samples = 0
        self._last_voice_end = 0
        self._active = False
        self._buffer = np.zeros(0, dtype=np.float32)
        if self._vad is not None:
            self._vad.reset()

    def feed_samples(self, samples: np.ndarray) -> list[SpeechSegment]:
        samples = np.asarray(samples, dtype=np.float32).reshape(-1)
        if samples.size:
            self._buffer = (
                samples.copy()
                if self._buffer.size == 0
                else np.concatenate([self._buffer, samples])
            )
        output: list[SpeechSegment] = []
        while self._buffer.size >= self.frame_size:
            frame = self._buffer[: self.frame_size].copy()
            self._buffer = self._buffer[self.frame_size :]
            segment = self.feed_frame(frame)
            if segment is not None:
                output.append(segment)
        return output

    def feed_frame(self, frame: np.ndarray) -> SpeechSegment | None:
        frame = np.asarray(frame, dtype=np.float32).reshape(-1)
        if frame.size != self.frame_size:
            raise ValueError(f"Expected frame size {self.frame_size}, got {frame.size}")
        prob = float(self._prob(frame))
        start = self._processed_samples
        self._processed_samples += frame.size
        self._recent.append((start, frame.copy(), prob))

        if not self._active:
            if prob < self.threshold:
                return None
            self._active = True
            self._active_frames = list(self._recent)
            self._last_voice_end = self._processed_samples
            return None

        self._active_frames.append((start, frame.copy(), prob))
        if prob >= self.neg_threshold:
            self._last_voice_end = self._processed_samples
        elif self._processed_samples - self._last_voice_end >= self.pause_samples:
            return self._finish()
        return None

    def flush(self) -> SpeechSegment | None:
        """Finish a currently active utterance (used when a finite input ends)."""
        if not self._active:
            return None
        return self._finish()

    def _finish(self) -> SpeechSegment | None:
        frames = self._active_frames
        self._active = False
        self._active_frames = []
        if not frames:
            return None
        cut_end = min(self._processed_samples, self._last_voice_end + self.pad_samples)
        selected: list[tuple[np.ndarray, float]] = []
        for start, frame, prob in frames:
            if start >= cut_end:
                break
            end = start + frame.size
            if end <= cut_end:
                selected.append((frame, prob))
            else:
                take = cut_end - start
                if take > 0:
                    selected.append((frame[:take], prob))
                break
        if not selected:
            return None
        voiced_samples = sum(frame.size for frame, prob in selected if prob >= self.neg_threshold)
        if voiced_samples < self.min_speech_samples:
            return None
        audio = np.concatenate([frame for frame, _prob in selected])
        return SpeechSegment(
            samples=audio.astype(np.float32, copy=False),
            duration_s=audio.size / float(self.sample_rate),
            queued_at=time.monotonic(),
        )
