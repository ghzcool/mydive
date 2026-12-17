"""Fast, low-resource local neural TTS using Piper (ONNX, CPU by default)."""

from __future__ import annotations

import io
import threading
import wave
from pathlib import Path
from typing import Any

from .base import TTSClient

# espeak-ng / Piper native state is process-global and not fully thread-safe;
# serialize every synthesis across all PiperTTS instances.
_PIPER_LOCK = threading.RLock()


class PiperTTS(TTSClient):
    """Piper neural voices: quick CPU synthesis, much lighter than VoxCPM2."""

    context_name = "TTS module 'piper'"

    def __init__(self, options: dict[str, Any]):
        self.options = dict(options)
        root = Path(str(options.get("_root", "."))).expanduser()
        model_dir = Path(str(options.get("model_dir", "models/piper"))).expanduser()
        if not model_dir.is_absolute():
            model_dir = root / model_dir
        self.model_dir = model_dir
        self.voice = str(options.get("voice", "ru_RU-irina-medium") or "ru_RU-irina-medium").strip()
        self.device = str(options.get("device", "cpu") or "cpu").strip().lower()
        raw_speaker = options.get("speaker_id", None)
        try:
            self.speaker_id = int(raw_speaker) if raw_speaker not in (None, "") else None
        except (TypeError, ValueError):
            self.speaker_id = None
        self.length_scale = float(options.get("length_scale", 1.0))
        self.noise_scale = float(options.get("noise_scale", 0.667))
        self.noise_w_scale = float(options.get("noise_w_scale", 0.8))
        self._voices: dict[str, Any] = {}

    def _resolve_model(self, voice: str | None) -> tuple[str, Path]:
        name = str(voice or self.voice).strip() or self.voice
        candidate = Path(name).expanduser()
        if candidate.suffix.lower() == ".onnx" and candidate.is_file():
            return str(candidate), candidate
        onnx_path = self.model_dir / f"{name}.onnx"
        return name, onnx_path

    def _get_voice(self, name: str, onnx_path: Path):
        if name in self._voices:
            return self._voices[name]
        if not onnx_path.is_file():
            raise RuntimeError(
                f"Piper voice model not found: {onnx_path}. Place {name}.onnx and {name}.onnx.json "
                f"into {self.model_dir} (or run: python -m mydive download-models piper and set tts.piper.voice)."
            )
        try:
            try:
                from piper_tts import PiperVoice  # type: ignore[import-not-found]
            except ImportError:
                from piper import PiperVoice  # type: ignore[import-not-found]
        except ImportError as exc:  # pragma: no cover - optional dependency
            raise RuntimeError("piper-tts is not installed. Run: uv sync --extra piper") from exc
        config_path = onnx_path.with_name(onnx_path.name + ".json")
        voice = PiperVoice.load(
            str(onnx_path),
            config_path=str(config_path) if config_path.is_file() else None,
            use_cuda=(self.device == "cuda"),
        )
        self._voices[name] = voice
        return voice

    def synthesize(self, text: str, voice: str | None = None) -> bytes:
        text = str(text).strip()
        if not text:
            raise ValueError("Text to speak must not be empty")
        with _PIPER_LOCK:
            name, onnx_path = self._resolve_model(voice)
            voice_obj = self._get_voice(name, onnx_path)
            try:
                try:
                    from piper_tts import SynthesisConfig  # type: ignore[import-not-found]
                except ImportError:
                    from piper import SynthesisConfig  # type: ignore[import-not-found]
            except ImportError as exc:  # pragma: no cover
                raise RuntimeError("piper-tts is not installed. Run: uv sync --extra piper") from exc
            config = SynthesisConfig(
                speaker_id=self.speaker_id,
                length_scale=self.length_scale,
                noise_scale=self.noise_scale,
                noise_w_scale=self.noise_w_scale,
            )
            buffer = io.BytesIO()
            with wave.open(buffer, "wb") as wav_file:
                voice_obj.synthesize_wav(text, wav_file, syn_config=config)
            data = buffer.getvalue()
            if not data.startswith(b"RIFF") or len(data) < 100:
                raise RuntimeError("Piper produced no audio")
            return data
