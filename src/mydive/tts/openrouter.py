"""OpenRouter text-to-speech provider (OpenAI-compatible /audio/speech).

Supports ready voices plus optional stateless voice cloning (reference audio),
voice design / scene conditioning (reference image) and delivery instructions
or multi-speaker turns for models that accept input references / turn lists.
PCM output (default 44.1 kHz 16-bit mono for Fish Audio / HeyGen) is wrapped as
WAV so MyDive's AudioPlayer can play it directly.
"""

from __future__ import annotations

import base64
import io
import mimetypes
import threading
import wave
from pathlib import Path
from typing import Any

from ..config import require_env
from .base import TTSClient

DEFAULT_MODEL = "fish-audio/s3-pro:free"


class OpenRouterTTS(TTSClient):
    context_name = "TTS module 'openrouter'"

    def __init__(self, options: dict[str, Any] | None = None):
        import httpx

        self.options = dict(options or {})
        self.root = Path(str(self.options.get("_root", "."))).expanduser()
        self.base_url = str(
            self.options.get("base_url", "https://openrouter.ai/api/v1")
            or "https://openrouter.ai/api/v1"
        ).rstrip("/")
        self.model = str(self.options.get("model", DEFAULT_MODEL) or DEFAULT_MODEL)
        if not self.base_url or not self.model:
            raise ValueError("TTS module 'openrouter' requires 'base_url' and 'model'")
        self.api_key_env = str(
            self.options.get("api_key_env", "OPENROUTER_API_KEY") or "OPENROUTER_API_KEY"
        )
        self.api_key = require_env(self.api_key_env, self.context_name)
        self.voice = str(self.options.get("voice", "") or "")
        self.instructions = str(self.options.get("instructions", "") or "")
        self.reference_audio = str(self.options.get("reference_audio", "") or "")
        self.reference_text = str(self.options.get("reference_text", "") or "")
        self.reference_image = str(self.options.get("reference_image", "") or "")
        self.speed = float(self.options.get("speed", 1.0) or 1.0)
        self.sample_rate = int(self.options.get("sample_rate", 44100) or 44100)
        self.timeout_s = float(self.options.get("timeout_s", 120) or 120)
        self.http_referer = str(self.options.get("http_referer", "") or "")
        self.app_title = str(self.options.get("app_title", "MyDive") or "MyDive")
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "X-Title": self.app_title,
        }
        if self.http_referer:
            headers["HTTP-Referer"] = self.http_referer
        self._client = httpx.Client(timeout=self.timeout_s, headers=headers)
        self._lock = threading.Lock()
        self.last_generation_id = ""

    def _resolve_source(self, value: str) -> tuple[str, Path | None]:
        text = str(value or "").strip().strip('"')
        if not text:
            return "", None
        if text.lower().startswith(("http://", "https://")):
            return "url", None
        if text.lower().startswith("data:"):
            return "data", None
        path = Path(text).expanduser()
        if not path.is_absolute():
            path = self.root / path
        try:
            path = path.resolve()
        except OSError:
            pass
        if not path.is_file():
            raise ValueError(f"reference file not found: {path}")
        return "file", path

    def _audio_reference(self, value: str) -> dict[str, Any]:
        kind, path = self._resolve_source(value)
        if kind == "url":
            return {"type": "input_audio", "input_audio": {"url": str(value).strip()}}
        if kind == "data":
            return {"type": "input_audio", "input_audio": {"data": str(value).strip()}}
        assert path is not None
        raw = path.read_bytes()
        if len(raw) > 15 * 1024 * 1024:
            raise ValueError(
                f"reference audio file is too large ({len(raw)} bytes; max 15 MiB): {path}"
            )
        mime = mimetypes.guess_type(path.name)[0] or "audio/wav"
        if path.suffix.lower() == ".wav":
            mime = "audio/wav"
        elif path.suffix.lower() == ".mp3":
            mime = "audio/mpeg"
        encoded = base64.b64encode(raw).decode("ascii")
        return {
            "type": "input_audio",
            "input_audio": {"data": f"data:{mime};base64,{encoded}"},
        }

    def _image_reference(self, value: str) -> dict[str, Any]:
        kind, path = self._resolve_source(value)
        if kind == "url":
            return {"type": "image_url", "image_url": {"url": str(value).strip()}}
        if kind == "data":
            return {"type": "image_url", "image_url": {"url": str(value).strip()}}
        assert path is not None
        raw = path.read_bytes()
        if len(raw) > 15 * 1024 * 1024:
            raise ValueError(
                f"reference image file is too large ({len(raw)} bytes; max 15 MiB): {path}"
            )
        mime = mimetypes.guess_type(path.name)[0] or "image/png"
        encoded = base64.b64encode(raw).decode("ascii")
        return {
            "type": "image_url",
            "image_url": {"url": f"data:{mime};base64,{encoded}"},
        }

    def synthesize(self, text: str, voice: str | None = None) -> bytes:
        options: dict[str, Any] = {}
        if voice is not None:
            options["voice"] = voice
        return self.synthesize_with_options(text, **options)

    def synthesize_with_options(self, text: str = "", **options: Any) -> bytes:
        turns = options.pop("turns", None)
        voice_arg = options.pop("voice", None)
        model = str(options.pop("model", "") or self.model)
        voice = self.voice if voice_arg is None else str(voice_arg or "")
        instructions_arg = options.pop("instructions", None)
        instructions = (
            self.instructions
            if instructions_arg is None
            else str(instructions_arg or "")
        )
        ref_audio_arg = options.pop("reference_audio", None)
        reference_audio = (
            self.reference_audio
            if ref_audio_arg is None
            else str(ref_audio_arg or "")
        )
        ref_text_arg = options.pop("reference_text", None)
        reference_text = (
            self.reference_text if ref_text_arg is None else str(ref_text_arg or "")
        )
        ref_image_arg = options.pop("reference_image", None)
        reference_image = (
            self.reference_image
            if ref_image_arg is None
            else str(ref_image_arg or "")
        )
        speed_arg = options.pop("speed", None)
        speed = self.speed if speed_arg is None else float(speed_arg)
        sample_rate = int(options.pop("sample_rate", self.sample_rate) or self.sample_rate)

        payload: dict[str, Any] = {
            "model": model,
            "response_format": "pcm",
        }
        if turns:
            cleaned_turns: list[dict[str, Any]] = []
            for raw_turn in turns:
                if not isinstance(raw_turn, dict):
                    continue
                turn_text = str(raw_turn.get("text", "") or "").strip()
                if not turn_text:
                    continue
                item: dict[str, Any] = {"text": turn_text}
                turn_voice = raw_turn.get("voice")
                if turn_voice not in (None, ""):
                    item["voice"] = str(turn_voice)
                turn_instructions = raw_turn.get("instructions")
                if turn_instructions not in (None, ""):
                    item["instructions"] = str(turn_instructions)
                cleaned_turns.append(item)
            if not cleaned_turns:
                raise ValueError("turns must contain at least one non-empty text turn")
            payload["input"] = cleaned_turns
        else:
            body = str(text).strip()
            if not body:
                raise ValueError("Text to speak must not be empty")
            payload["input"] = body
        if voice:
            payload["voice"] = voice
        if instructions:
            payload["instructions"] = instructions
        if abs(speed - 1.0) > 1e-6:
            if model.lower().startswith("heygen/"):
                raise ValueError(
                    "HeyGen TTS models do not support speed control (use speed=1.0)."
                )
            payload["speed"] = speed

        references: list[dict[str, Any]] = []
        if reference_audio:
            references.append(self._audio_reference(reference_audio))
            if reference_text:
                references.append({"type": "text", "text": reference_text})
        if reference_image:
            references.append(self._image_reference(reference_image))
        if references:
            payload["input_references"] = references

        url = f"{self.base_url}/audio/speech"
        try:
            with self._lock:
                response = self._client.post(url, json=payload)
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError(f"OpenRouter TTS request failed: {type(exc).__name__}: {exc}") from exc
        self.last_generation_id = response.headers.get("X-Generation-Id", "")
        if response.status_code >= 400:
            detail = response.text[:500]
            try:
                body = response.json()
                if isinstance(body, dict):
                    err = body.get("error")
                    if isinstance(err, dict):
                        detail = str(err.get("message") or detail)
                    elif err:
                        detail = str(err)
                    elif body.get("message"):
                        detail = str(body.get("message"))
            except Exception:  # noqa: BLE001
                pass
            raise RuntimeError(
                f"OpenRouter TTS failed (HTTP {response.status_code}): {detail}"
            )
        data = response.content
        if not data:
            raise RuntimeError("OpenRouter TTS returned empty audio")
        content_type = str(response.headers.get("content-type", "")).lower()
        if data[:4] == b"RIFF":
            return data
        if content_type.startswith("application/json"):
            detail = data[:500].decode("utf-8", errors="replace")
            raise RuntimeError(f"OpenRouter TTS returned JSON instead of audio: {detail}")
        if len(data) % 2:
            data = data[:-1]
        buffer = io.BytesIO()
        with wave.open(buffer, "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(max(8000, sample_rate))
            wav.writeframes(data)
        return buffer.getvalue()

    def close(self) -> None:
        try:
            self._client.close()
        except Exception:  # noqa: BLE001
            pass
