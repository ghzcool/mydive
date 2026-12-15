"""WAV playback through sounddevice."""

from __future__ import annotations

import threading
from typing import Any

from .capture import resolve_device
from .wav import AudioClip


class AudioPlayer:
    """Plays 16-bit PCM WAV bytes (any sample rate) on the selected output device."""

    # sounddevice playback is process-global; serialize every player instance.
    _play_lock = threading.Lock()

    def __init__(self, options: dict[str, Any] | None = None):
        options = options or {}
        self.device_option = options.get("output_device", "")
        self._device: int | None = None
        self._resolved = False

    def _get_device(self) -> int | None:
        if not self._resolved:
            self._device = resolve_device(self.device_option, "output")
            self._resolved = True
        return self._device

    def play_wav_bytes(self, wav_bytes: bytes, blocking: bool = True) -> None:
        import sounddevice as sd

        clip = AudioClip.from_wav_bytes(wav_bytes)
        device = self._get_device()
        with AudioPlayer._play_lock:
            sd.play(clip.pcm, samplerate=clip.sample_rate, device=device)
            if blocking:
                sd.wait()

    def stop(self) -> None:
        import sounddevice as sd

        sd.stop()
