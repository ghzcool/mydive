"""Microphone capture via sounddevice (16 kHz mono int16)."""

from __future__ import annotations

import logging
import time
from typing import Any

from .vad import Endpointer
from .wav import AudioClip, pcm16_to_float32

logger = logging.getLogger(__name__)


def resolve_device(value: Any, kind: str) -> int | None:
    """Resolve an input/output device by index or case-insensitive name substring."""
    if value is None or value == "":
        return None
    if isinstance(value, int):
        return value
    text = str(value).strip()
    if text.isdigit():
        return int(text)

    import sounddevice as sd

    needle = text.lower()
    devices = sd.query_devices()
    key = "max_input_channels" if kind == "input" else "max_output_channels"
    for idx, dev in enumerate(devices):
        if int(dev.get(key, 0)) <= 0:
            continue
        name = str(dev.get("name", ""))
        if needle in name.lower():
            return idx
    raise ValueError(f"No {kind} device matches '{text}'")


def list_input_devices() -> list[dict[str, Any]]:
    """Return available audio input devices with index, name, host API and channels."""
    try:
        import sounddevice as sd

        devices = sd.query_devices()
        try:
            hostapis = sd.query_hostapis()
        except Exception:  # noqa: BLE001
            hostapis = []
    except Exception:  # noqa: BLE001 - PortAudio unavailable / no devices
        return []
    result: list[dict[str, Any]] = []
    for idx, dev in enumerate(devices):
        try:
            channels = int(dev.get("max_input_channels", 0) or 0)
        except Exception:  # noqa: BLE001
            channels = 0
        if channels <= 0:
            continue
        host = ""
        try:
            hidx = int(dev.get("hostapi", 0) or 0)
            if hostapis and 0 <= hidx < len(hostapis):
                host = str(hostapis[hidx].get("name", "") or "")
        except Exception:  # noqa: BLE001
            host = ""
        name = str(dev.get("name", "") or f"Input device {idx}")
        result.append({"index": idx, "name": name, "hostapi": host, "channels": channels})
    return result


def system_default_input_key() -> tuple[int, str, str] | None:
    """Return a key (index, name, hostapi) for the current system default input device."""
    try:
        import sounddevice as sd

        info = sd.query_devices(kind="input")
        if not isinstance(info, dict):
            return None
        try:
            idx = int(info.get("index", -1))
        except Exception:  # noqa: BLE001
            idx = -1
        name = str(info.get("name", "") or "")
        host = ""
        try:
            hidx = int(info.get("hostapi", -1))
            if hidx >= 0:
                hostapis = sd.query_hostapis()
                if 0 <= hidx < len(hostapis):
                    host = str(hostapis[hidx].get("name", "") or "")
        except Exception:  # noqa: BLE001
            host = ""
        return (idx, name, host)
    except Exception:  # noqa: BLE001 - no input device / PortAudio unavailable
        return None


class Microphone:
    """Thin wrapper around sounddevice.RawInputStream for testable capture."""

    def __init__(self, options: dict[str, Any] | None = None):
        options = options or {}
        self.sample_rate = int(options.get("sample_rate", 16000))
        block_ms = int(options.get("block_ms", 100))
        self.block_frames = max(1, self.sample_rate * block_ms // 1000)
        self.device_option = options.get("input_device", "")
        self._stream = None
        self._using_default = False
        self._opened_default_key: tuple[int, str, str] | None = None
        self._last_default_check = 0.0

    def start(self) -> None:
        if self._stream is not None:
            return
        import sounddevice as sd

        device = None
        if self.device_option not in (None, ""):
            try:
                device = resolve_device(self.device_option, "input")
            except ValueError as exc:
                print(
                    f"[audio] selected microphone {self.device_option!r} not available ({exc}); "
                    "using system default microphone",
                    flush=True,
                )
                device = None
        using_default = device is None
        default_key = system_default_input_key() if using_default else None
        last_error: Exception | None = None
        for attempt in range(3):
            stream = None
            try:
                stream = sd.RawInputStream(
                    samplerate=self.sample_rate,
                    blocksize=self.block_frames,
                    device=device,
                    dtype="int16",
                    channels=1,
                )
                stream.start()
                self._stream = stream
                self._using_default = using_default
                self._opened_default_key = default_key
                self._last_default_check = time.monotonic()
                return
            except Exception as exc:  # noqa: BLE001 - device may be busy right after a previous stream
                last_error = exc
                if stream is not None:
                    try:
                        stream.close()
                    except Exception:  # noqa: BLE001
                        pass
                if attempt < 2:
                    time.sleep(0.12)
        if last_error is not None:
            raise last_error

    def default_input_changed(self, min_interval_s: float = 0.7) -> bool:
        """Return True when the system default input device changed while using the default microphone."""
        if not self._using_default:
            return False
        now = time.monotonic()
        if min_interval_s > 0 and (now - self._last_default_check) < min_interval_s:
            return False
        self._last_default_check = now
        current = system_default_input_key()
        if current is None:
            return False
        if self._opened_default_key is None:
            self._opened_default_key = current
            return False
        return current != self._opened_default_key

    def read_chunk(self) -> bytes:
        if self._stream is None:
            raise RuntimeError("Microphone is not started")
        data, _overflowed = self._stream.read(self.block_frames)
        return bytes(data)

    def flush(self) -> None:
        """Discard audio currently buffered in the input stream (non-blocking)."""
        stream = self._stream
        if stream is None:
            return
        try:
            available = int(stream.read_available)
            while available > 0:
                stream.read(min(available, self.block_frames))
                available = int(stream.read_available)
        except Exception:  # noqa: BLE001 - best-effort flush
            pass

    def stop(self) -> None:
        stream, self._stream = self._stream, None
        self._using_default = False
        self._opened_default_key = None
        if stream is None:
            return
        try:
            stream.stop()
        finally:
            stream.close()


def record_command(
    mic: Any,
    endpointer: Endpointer,
    sample_rate: int = 16000,
) -> AudioClip | None:
    """Read chunks from a started microphone until the endpointer finishes."""
    while not endpointer.finished:
        chunk = mic.read_chunk()
        pcm = pcm16_to_float32(chunk)
        endpointer.feed(pcm)
        if sample_rate != endpointer.sample_rate:
            raise ValueError("Microphone sample rate does not match endpointer sample rate")
    if endpointer.state == "timeout":
        return None
    return endpointer.clip()
