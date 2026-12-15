"""Speech-to-text via an OpenAI-compatible /audio/transcriptions endpoint."""

from __future__ import annotations

from typing import Any

from ..audio.wav import AudioClip
from ..config import require_env
from .base import STTClient


class OpenAITranscribeSTT(STTClient):
    """Cloud (OpenAI, compatible gateways) or local server transcription."""

    context_name = "STT module 'openai'"

    def __init__(self, options: dict[str, Any]):
        import httpx

        self.options = dict(options)
        base_url = str(options.get("base_url", "")).rstrip("/")
        self.model = str(options.get("model", ""))
        if not base_url or not self.model:
            raise ValueError("STT module 'openai' requires 'base_url' and 'model'")
        self.url = base_url + "/audio/transcriptions"
        env_name = str(options.get("api_key_env", "") or "")
        self.api_key = require_env(env_name, self.context_name) if env_name else ""
        self.language = str(options.get("language", "") or "")
        self.timeout = float(options.get("timeout_s", 60))
        self._client = httpx.Client(timeout=self.timeout)

    def transcribe(self, clip: AudioClip, language: str | None = None) -> str:
        wav = clip.to_wav_bytes()
        data: dict[str, str] = {"model": self.model}
        lang = self.language if language is None else language
        if lang:
            data["language"] = lang
        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        try:
            response = self._client.post(
                self.url,
                headers=headers,
                files={"file": ("audio.wav", wav, "audio/wav")},
                data=data,
            )
            response.raise_for_status()
            payload = response.json()
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError(f"STT request failed: {exc}") from exc
        if isinstance(payload, dict) and "text" in payload:
            return str(payload["text"]).strip()
        raise RuntimeError(f"Unexpected STT response: {str(payload)[:200]}")
