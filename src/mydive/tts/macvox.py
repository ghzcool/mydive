"""MacVox / VoxCPM2 HTTP API text-to-speech module (LAN or cloud endpoint)."""

from __future__ import annotations

from typing import Any

from ..config import optional_env, require_env
from .base import TTSClient

HAZEL_VOICE_ID = "fbb65e5d-afe4-4dbe-939f-a0c8358d09da"


class MacVoxTTS(TTSClient):
    context_name = "TTS module 'macvox'"

    def __init__(self, options: dict[str, Any]):
        import httpx

        self.options = dict(options)
        base_url = str(options.get("base_url", "http://10.100.1.77:8080")).rstrip("/")
        if not base_url:
            raise ValueError("TTS module 'macvox' requires 'base_url'")
        self.base_url = base_url
        self.voice = str(options.get("voice", "hazel") or "hazel")
        self.mode = str(options.get("mode", "clone") or "clone")
        self.format = str(options.get("format", "wav") or "wav")
        self.require_key = bool(options.get("require_api_key", False))
        env_name = str(options.get("api_key_env", "MACVOX_API_KEY") or "")
        magic = str(options.get("_api_key", "") or "")
        if env_name:
            if self.require_key:
                self.api_key = require_env(env_name, self.context_name)
            else:
                self.api_key = optional_env(env_name)
        else:
            self.api_key = magic
        timeout = float(options.get("timeout_s", 300))
        self.timeout = timeout
        self._voice_ids: dict[str, str] = {}
        self._client = httpx.Client(
            timeout=timeout,
            headers=self._headers(),
        )

    def _headers(self) -> dict[str, str]:
        return {"X-API-Key": self.api_key} if getattr(self, "api_key", "") else {}

    def resolve_voice_id(self, voice: str | None = None) -> str:
        name = (voice or self.voice or "hazel").strip()
        if name.lower() in self._voice_ids:
            return self._voice_ids[name.lower()]
        try:
            response = self._client.get(f"{self.base_url}/api/voices", timeout=20.0)
            if response.status_code < 400:
                payload = response.json()
                voices = payload.get("voices", []) if isinstance(payload, dict) else []
                names: list[str] = []
                for item in voices:
                    if not isinstance(item, dict):
                        continue
                    vid = str(item.get("id", ""))
                    vname = str(item.get("name", ""))
                    if vname:
                        names.append(vname)
                    if vid:
                        self._voice_ids[vid.lower()] = vid
                    if vname and vid:
                        self._voice_ids[vname.lower()] = vid
                if name.lower() in self._voice_ids:
                    return self._voice_ids[name.lower()]
                raise ValueError(
                    f"Voice '{name}' not found on MacVox server; available: {', '.join(names) or '(none)'}"
                )
        except ValueError:
            raise
        except Exception as exc:  # noqa: BLE001
            if name.lower() == "hazel":
                self._voice_ids["hazel"] = HAZEL_VOICE_ID
                return HAZEL_VOICE_ID
            raise RuntimeError(
                f"Could not read the voice list from {self.base_url}/api/voices: {exc}"
            ) from exc
        if name.lower() == "hazel":
            return HAZEL_VOICE_ID
        raise RuntimeError(f"Could not resolve MacVox voice '{name}'")

    def synthesize(self, text: str, voice: str | None = None) -> bytes:
        text = str(text).strip()
        if not text:
            raise ValueError("Text to speak must not be empty")
        if len(text) > 12000:
            raise ValueError("Text exceeds the MacVox 12,000 character limit")
        voice_id = self.resolve_voice_id(voice)
        body = {
            "text": text,
            "mode": self.mode,
            "voiceId": voice_id,
            "format": self.format,
            "save": False,
        }
        try:
            response = self._client.post(f"{self.base_url}/api/tts", json=body)
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError(f"MacVox TTS request failed: {exc}") from exc
        if response.status_code >= 400:
            detail = response.text[:300]
            raise RuntimeError(f"MacVox TTS failed ({response.status_code}): {detail}")
        data = response.content
        if not data:
            raise RuntimeError("MacVox TTS returned empty audio")
        return data
