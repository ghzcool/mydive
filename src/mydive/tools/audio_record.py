"""Record microphone input or played device output (loopback) to a WAV file."""

from __future__ import annotations

import threading
import wave
from pathlib import Path
from typing import Any

from ..temp_paths import make_temp_file
from .base import Tool, ToolResult


class RecordAudioTool(Tool):
    name = "record_audio"
    description = (
        "Record audio to a WAV file from a microphone/input device (source='input') or from the audio "
        "currently played by a speaker/output device via loopback capture (source='output'). Specify "
        "duration_s (default 5), optional device name substring and sample_rate/channels; without "
        "output_path the WAV is saved in the system temporary folder (MyDive temp dir)."
    )
    parameters = {
        "type": "object",
        "properties": {
            "source": {
                "type": "string",
                "enum": ["input", "output"],
                "description": "'input' = microphone/input device; 'output' = loopback capture of speaker playback.",
            },
            "duration_s": {
                "type": "number",
                "description": "Recording duration in seconds (default 5, max 300).",
            },
            "device": {
                "type": "string",
                "description": "Optional device name substring (speaker name for output source; microphone name for input).",
            },
            "sample_rate": {
                "type": "integer",
                "description": "Sample rate in Hz (default 44100).",
            },
            "channels": {
                "type": "integer",
                "description": "Channel count (1 or 2, default 1).",
            },
            "output_path": {
                "type": "string",
                "description": "Optional output WAV path; omitted = temporary file in the system temp folder.",
            },
        },
        "required": [],
    }

    def __init__(self, options: dict[str, Any] | None = None):
        super().__init__(options)
        self._root = Path(str(self.options.get("_root", "."))).expanduser()
        self._cancel_event = threading.Event()

    def cancel(self) -> None:
        self._cancel_event.set()

    @staticmethod
    def _choose_device(devices: list[Any], wanted: str):
        if not devices:
            raise RuntimeError("no audio devices available")
        needle = str(wanted or "").strip().lower()
        if not needle:
            return None
        if needle.isdigit():
            index = int(needle)
            if 0 <= index < len(devices):
                return devices[index]
            raise ValueError(f"audio device index {index} out of range (0..{len(devices) - 1})")
        matches = [device for device in devices if needle in str(getattr(device, "name", "")).lower()]
        if not matches:
            available = ", ".join(str(getattr(d, "name", "?")) for d in devices)
            raise ValueError(f"audio device matching {wanted!r} not found; available: {available}")
        return matches[0]

    def run(
        self,
        source: str = "input",
        duration_s: float = 5.0,
        device: str | None = None,
        sample_rate: int = 44100,
        channels: int = 1,
        output_path: str | None = None,
    ) -> ToolResult:
        import numpy as np

        try:
            import soundcard as sc
        except ImportError as exc:  # pragma: no cover - dependency missing in minimal install
            raise RuntimeError("soundcard is not installed; audio recording is unavailable") from exc
        source_kind = str(source or "input").strip().lower()
        if source_kind in {"mic", "microphone", "in"}:
            source_kind = "input"
        if source_kind in {"speaker", "speakers", "loopback", "out", "system"}:
            source_kind = "output"
        if source_kind not in {"input", "output"}:
            raise ValueError("source must be 'input' or 'output'")
        duration = float(duration_s if duration_s is not None else 5.0)
        if duration <= 0:
            raise ValueError("duration_s must be positive")
        duration = min(duration, 300.0)
        rate = int(sample_rate or 44100)
        if rate < 8000 or rate > 192000:
            raise ValueError("sample_rate must be between 8000 and 192000")
        channel_count = 1 if int(channels or 1) <= 1 else 2
        if source_kind == "output":
            speakers = list(sc.all_speakers())
            selected_speaker = self._choose_device(speakers, str(device or ""))
            if selected_speaker is None:
                selected_speaker = sc.default_speaker()
            mic = sc.get_microphone(id=str(selected_speaker.id), include_loopback=True)
            device_name = str(getattr(selected_speaker, "name", "") or "")
        else:
            mics = [m for m in sc.all_microphones(include_loopback=False)]
            selected_mic = self._choose_device(mics, str(device or ""))
            if selected_mic is None:
                selected_mic = sc.default_microphone()
            mic = selected_mic
            device_name = str(getattr(selected_mic, "name", "") or "")
        frames = max(1, int(round(duration * rate)))
        self._cancel_event.clear()
        with mic.recorder(samplerate=rate, channels=channel_count) as recorder:
            audio = recorder.record(numframes=frames)
        data = np.asarray(audio, dtype=np.float32)
        if data.ndim == 1:
            data = data.reshape(-1, 1)
        pcm = (np.clip(data, -1.0, 1.0) * 32767.0).astype("<i2")
        if output_path and str(output_path).strip():
            target = Path(str(output_path).strip().strip('"')).expanduser()
            if not target.is_absolute():
                target = self._root / target
            target.parent.mkdir(parents=True, exist_ok=True)
        else:
            target = make_temp_file(prefix="record-", suffix=".wav")
        with wave.open(str(target), "wb") as handle:
            handle.setnchannels(channel_count)
            handle.setsampwidth(2)
            handle.setframerate(rate)
            handle.writeframes(pcm.tobytes())
        actual_duration = pcm.shape[0] / float(rate)
        return ToolResult(
            text=(
                f"Recorded {actual_duration:.2f}s of {source_kind} audio from device '{device_name}' "
                f"({rate} Hz, {channel_count} ch) to {target} ({target.stat().st_size} bytes)."
            )
        )
