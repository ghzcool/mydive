"""Cloud or local OpenAI-compatible /audio/speech text-to-speech."""

from __future__ import annotations

from typing import Any

from ..config import require_env
from .base import TTSClient


class OpenAISpeechTTS(TTSClient):
    context_name = "TTS module 'openai'"

    def __init__(self, options: dict[str, Any]):
        import httpx

        self.options = dict(options)
        base_url = str(options.get("base_url", "")).rstrip("/")
        self.model = str(options.get("model", ""))
        self.voice = str(options.get("voice", "alloy") or "alloy")
        self.response_format = str(options.get("response_format", "wav") or "wav")
        if not base_url or not self.model:
            raise ValueError("TTS module 'openai' requires 'base_url' and 'model'")
        self.url = base_url + "/audio/speech"
        env_name = str(options.get("api_key_env", "") or "")
        self.api_key = require_env(env_name, self.context_name) if env_name else ""
        self.timeout = float(options.get("timeout_s", 120))
        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        self._client = httpx.Client(timeout=self.timeout, headers=headers)

    def synthesize(self, text: str, voice: str | None = None) -> bytes:
        text = str(text).strip()
        if not text:
            raise ValueError("Text to speak must not be empty")
        body = {
            "model": self.model,
            "voice": voice or self.voice,
            "input": text,
            "response_format": self.response_format,
        }
        try:
            response = self._client.post(self.url, json=body)
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError(f"TTS request failed: {exc}") from exc
        if response.status_code >= 400:
            raise RuntimeError(f"TTS failed ({response.status_code}): {response.text[:300]}")
        data = response.content
        if not data:
            raise RuntimeError("TTS returned empty audio")
        if self.response_format == "wav" and not data.startswith(b"RIFF"):
            raise RuntimeError("TTS endpoint did not return WAV audio; set response_format='wav'")
        return data
