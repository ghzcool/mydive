"""Local speech-to-text built on faster-whisper (CTranslate2)."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from ..audio.wav import AudioClip
from .base import STTClient
from .compat import ensure_pyav_compat

logger = logging.getLogger(__name__)

_MODEL_ALIASES = {
    "whisper-large-v3-turbo": "large-v3-turbo",
    "whisper-large-v3": "large-v3",
    "whisper-large-v2": "large-v2",
    "whisper-medium": "medium",
    "whisper-small": "small",
    "whisper-base": "base",
    "whisper-tiny": "tiny",
}


def normalize_model_name(value: str) -> str:
    name = str(value or "").strip()
    if name.lower() in _MODEL_ALIASES:
        return _MODEL_ALIASES[name.lower()]
    return name


class LocalWhisperSTT(STTClient):
    """Offline transcription with faster-whisper on CUDA when available, else CPU."""

    context_name = "STT module 'local_whisper'"

    def __init__(self, options: dict[str, Any]):
        self.options = dict(options)
        self.model_name = normalize_model_name(str(options.get("model", "small")))
        self.device = str(options.get("device", "auto") or "auto")
        self.compute_type = str(options.get("compute_type", "auto") or "auto")
        self.language = str(options.get("language", "ru") or "") or None
        download_root = Path(
            str(options.get("download_root", "models/whisper")).replace("\\", "/")
        ).expanduser()
        if not download_root.is_absolute():
            root = Path(str(options.get("_root", "."))).expanduser()
            download_root = root / download_root
        self.download_root = download_root
        self.beam_size = int(options.get("beam_size", 5))
        self._model = None

    def _ensure_model(self):
        if self._model is not None:
            return self._model
        ensure_pyav_compat()
        try:
            from faster_whisper import WhisperModel
        except ImportError as exc:  # pragma: no cover - depends on optional extras
            raise RuntimeError(
                "faster-whisper is not installed. Run: uv sync --extra stt"
            ) from exc

        device = self.device
        compute = self.compute_type
        if device == "auto":
            try:
                import ctranslate2

                device = "cuda" if ctranslate2.get_cuda_device_count() > 0 else "cpu"
            except Exception:  # noqa: BLE001
                device = "cpu"
        if compute in {"", "auto"}:
            compute = "float16" if device == "cuda" else "int8"
        logger.info("loading faster-whisper model '%s' on %s (%s)", self.model_name, device, compute)
        model_source: str = self.model_name
        try:
            from .whisper_models import installed_model_path

            cached = installed_model_path(self.download_root, self.model_name)
            if cached is not None:
                model_source = str(cached)
        except Exception:  # noqa: BLE001 - fall back to faster-whisper cache handling
            pass
        self._model = WhisperModel(
            model_source,
            device=device,
            compute_type=compute,
            download_root=str(self.download_root),
        )
        return self._model

    def transcribe(self, clip: AudioClip, language: str | None = None) -> str:
        model = self._ensure_model()
        lang = self.language if language is None else (language or None)
        segments, _info = model.transcribe(
            clip.pcm.astype("float32"),
            language=lang,
            beam_size=self.beam_size,
            vad_filter=False,
        )
        text = " ".join(segment.text.strip() for segment in segments if segment.text)
        return " ".join(text.split()).strip()
