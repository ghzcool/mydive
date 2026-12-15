"""AudioClip type and WAV encode/decode helpers."""

from __future__ import annotations

import io
import wave
from dataclasses import dataclass

import numpy as np


@dataclass
class AudioClip:
    """Mono float32 PCM audio in [-1, 1]."""

    pcm: np.ndarray
    sample_rate: int = 16000

    def __post_init__(self) -> None:
        arr = np.asarray(self.pcm, dtype=np.float32)
        if arr.ndim > 1:
            arr = arr.reshape(-1)
        self.pcm = np.clip(arr, -1.0, 1.0)
        self.sample_rate = int(self.sample_rate)

    @property
    def duration_s(self) -> float:
        return len(self.pcm) / float(self.sample_rate) if self.sample_rate else 0.0

    def to_wav_bytes(self) -> bytes:
        """Encode as 16-bit PCM mono WAV."""
        data = np.clip(self.pcm, -1.0, 1.0)
        pcm16 = (data * 32767.0).astype("<i2")
        buffer = io.BytesIO()
        with wave.open(buffer, "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(self.sample_rate)
            wav.writeframes(pcm16.tobytes())
        return buffer.getvalue()

    @classmethod
    def from_wav_bytes(cls, data: bytes) -> "AudioClip":
        """Decode a PCM WAV file (8/16/24/32-bit, mono or multi-channel)."""
        with wave.open(io.BytesIO(data), "rb") as wav:
            channels = wav.getnchannels()
            width = wav.getsampwidth()
            rate = wav.getframerate()
            raw = wav.readframes(wav.getnframes())

        if width == 1:
            arr = (np.frombuffer(raw, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
        elif width == 2:
            arr = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
        elif width == 3:
            b = np.frombuffer(raw, dtype=np.uint8).reshape(-1, 3).astype(np.int32)
            vals = b[:, 0] | (b[:, 1] << 8) | (b[:, 2] << 16)
            vals = np.where(vals & 0x800000, vals | ~0xFFFFFF, vals)
            arr = vals.astype(np.float32) / 8388608.0
        elif width == 4:
            arr = np.frombuffer(raw, dtype="<i4").astype(np.float32) / 2147483648.0
        else:
            raise ValueError(f"Unsupported WAV sample width: {width} bytes")

        if channels > 1:
            arr = arr.reshape(-1, channels).mean(axis=1)
        return cls(arr.astype(np.float32), int(rate))


def pcm16_to_float32(chunk: bytes) -> np.ndarray:
    """Convert little-endian int16 PCM bytes to float32 in [-1, 1]."""
    if not chunk:
        return np.zeros(0, dtype=np.float32)
    return np.frombuffer(chunk, dtype="<i2").astype(np.float32) / 32768.0
