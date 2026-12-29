"""WAV playback through a dedicated blocking output stream (thread-safe, safely stoppable)."""

from __future__ import annotations

import threading
import weakref
from typing import Any

import numpy as np

from .capture import resolve_device
from .wav import AudioClip

_PLAYERS: "weakref.WeakSet[AudioPlayer]" = weakref.WeakSet()
_PLAYERS_LOCK = threading.Lock()


def stop_all_playback() -> None:
    """Stop every live AudioPlayer (voice answers, speak tool, notifications)."""
    with _PLAYERS_LOCK:
        players = list(_PLAYERS)
    for player in players:
        try:
            player.stop()
        except Exception:  # noqa: BLE001 - stopping one player must not skip others
            pass


class AudioPlayer:
    """Plays 16-bit PCM WAV bytes on the selected output device.

    Playback never uses the process-global ``sounddevice.play()/stop()`` helpers from
    multiple threads (calling ``sd.stop()`` concurrently with ``sd.play()/sd.wait()``
    can crash PortAudio with an access violation). Instead the playback thread owns a
    dedicated RawOutputStream and ``stop()`` only sets a thread-safe event polled
    between small audio chunks.
    """

    _play_lock = threading.Lock()

    def __init__(self, options: dict[str, Any] | None = None):
        options = options or {}
        self.device_option = options.get("output_device", "")
        self._device: int | None = None
        self._resolved = False
        self._stop_event = threading.Event()
        self._chunk_ms = float(options.get("play_chunk_ms", 30.0) or 30.0)
        with _PLAYERS_LOCK:
            _PLAYERS.add(self)

    def _get_device(self) -> int | None:
        if not self._resolved:
            self._device = resolve_device(self.device_option, "output")
            self._resolved = True
        return self._device

    def begin(self) -> None:
        """Prepare the player for a new utterance (clears a stop request from the previous one)."""
        self._stop_event.clear()

    def is_playing(self) -> bool:
        return not self._stop_event.is_set() and AudioPlayer._play_lock.locked()

    def play_wav_bytes(self, wav_bytes: bytes, blocking: bool = True) -> None:
        import sounddevice as sd

        clip = AudioClip.from_wav_bytes(wav_bytes)
        if clip.pcm.size == 0:
            return
        device = self._get_device()
        sample_rate = int(clip.sample_rate)
        chunk_frames = max(64, int(sample_rate * self._chunk_ms / 1000.0))
        pcm = np.asarray(clip.pcm, dtype=np.float32).reshape(-1, 1)
        total = len(pcm)

        def run_stream() -> None:
            stream = None
            stopped = False
            try:
                stream = sd.RawOutputStream(
                    samplerate=sample_rate,
                    blocksize=chunk_frames,
                    device=device,
                    dtype="float32",
                    channels=1,
                )
                stream.start()
                offset = 0
                while offset < total:
                    if self._stop_event.is_set():
                        stopped = True
                        break
                    block = pcm[offset : offset + chunk_frames]
                    if len(block) < chunk_frames:
                        padded = np.zeros((chunk_frames, 1), dtype=np.float32)
                        padded[: len(block)] = block
                        block = padded
                    stream.write(block.tobytes())
                    offset += chunk_frames
            finally:
                if stream is not None:
                    try:
                        if stopped:
                            stream.abort()
                        else:
                            stream.stop()
                    except Exception:  # noqa: BLE001
                        pass
                    try:
                        stream.close()
                    except Exception:  # noqa: BLE001
                        pass

        if blocking:
            with AudioPlayer._play_lock:
                if self._stop_event.is_set():
                    return
                run_stream()
        else:
            threading.Thread(target=self._play_locked, args=(run_stream,), daemon=True).start()

    @staticmethod
    def _play_locked(run_stream) -> None:
        with AudioPlayer._play_lock:
            run_stream()

    def stop(self) -> None:
        """Request playback stop; never touches PortAudio/sounddevice from the calling thread."""
        self._stop_event.set()
