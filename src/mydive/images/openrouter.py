"""OpenRouter cloud image-generation provider."""

from __future__ import annotations

import base64
import io
import os
from pathlib import Path
from typing import Any

from ..config import ConfigError
from .base import ImageClient, ImageGenerationResult, clamp_pixels


def _image_size(data: bytes, mime: str, fallback_w: int, fallback_h: int) -> tuple[int, int]:
    try:
        from PIL import Image

        with Image.open(io.BytesIO(data)) as image:
            return int(image.width), int(image.height)
    except Exception:  # noqa: BLE001
        return int(fallback_w), int(fallback_h)


def _nearest_aspect_ratio(width: int, height: int, descriptor: Any) -> str:
    """Map pixel dimensions to the nearest aspect_ratio value accepted by a model."""
    candidates: list[str] = []
    if isinstance(descriptor, dict) and isinstance(descriptor.get("values"), list):
        candidates = [str(v) for v in descriptor["values"] if isinstance(v, str) and v != "auto"]
    if not candidates:
        return ""
    target = max(1, int(width)) / max(1, int(height))
    best = candidates[0]
    best_delta = float("inf")
    for candidate in candidates:
        left, _, right = candidate.partition(":")
        try:
            ratio = float(left) / float(right)
        except (ValueError, ZeroDivisionError):
            continue
        delta = abs(ratio - target)
        if delta < best_delta:
            best_delta = delta
            best = candidate
    return best


class OpenRouterImageClient(ImageClient):
    """Text-to-image through OpenRouter's unified Image API (POST /images)."""

    name = "openrouter"

    def __init__(self, options: dict[str, Any] | None = None):
        super().__init__(options)
        opts = dict(options or {})
        self.name = str(opts.get("provider_name") or "openrouter")
        self.base_url = str(opts.get("base_url", "https://openrouter.ai/api/v1") or "https://openrouter.ai/api/v1").rstrip("/")
        self.model = str(opts.get("model", "recraft/recraft-v4.1-flash-v2") or "recraft/recraft-v4.1-flash-v2")
        self.api_key_env = str(opts.get("api_key_env", "OPENROUTER_API_KEY") or "OPENROUTER_API_KEY")
        self.timeout_s = float(opts.get("timeout_s", 300) or 300)
        self.http_referer = str(opts.get("http_referer", "") or "")
        self.app_title = str(opts.get("app_title", "MyDive") or "MyDive")
        self.max_pixels = max(0, int(opts.get("max_pixels", 0) or 0))
        self._model_caps_cache: dict[str, dict[str, Any] | None] = {}

    def _model_supported_parameters(self, client: Any, headers: dict[str, str]) -> dict[str, Any] | None:
        """Best-effort model capability lookup (cached); None when unavailable."""
        if self.model in self._model_caps_cache:
            return self._model_caps_cache[self.model]
        supported: dict[str, Any] | None = None
        try:
            response = client.get(
                f"{self.base_url}/images/models",
                headers=headers,
                timeout=min(10.0, max(3.0, self.timeout_s)),
            )
            if getattr(response, "status_code", 0) == 200:
                body = response.json()
                for item in body.get("data", []) if isinstance(body, dict) else []:
                    if isinstance(item, dict) and item.get("id") == self.model:
                        params = item.get("supported_parameters")
                        if isinstance(params, dict):
                            supported = params
                        break
        except Exception:  # noqa: BLE001 - capability discovery is optional
            supported = None
        self._model_caps_cache[self.model] = supported
        return supported

    def _api_key(self) -> str:
        value = os.environ.get(self.api_key_env, "").strip()
        if not value:
            raise ConfigError(
                f"Image generation (OpenRouter): environment variable {self.api_key_env} is not set "
                "(add it to the local .env file)."
            )
        return value

    def generate(
        self,
        prompt: str,
        *,
        width: int | None = None,
        height: int | None = None,
        steps: int | None = None,
        seed: int | None = None,
        negative_prompt: str = "",
        mode: str = "auto",
        reference_image: str | Path | None = None,
        strength: float | None = None,
    ) -> ImageGenerationResult:
        if reference_image:
            raise ValueError(
                "OpenRouter provider does not support reference_image; use a local provider "
                "whose capabilities include reference_image."
            )
        text = str(prompt or "").strip()
        if not text:
            raise ValueError("prompt must not be empty")
        import httpx

        api_key = self._api_key()
        payload: dict[str, Any] = {
            "model": self.model,
            "prompt": text,
            "response_format": "b64_json",
            "n": 1,
        }
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "X-Title": self.app_title,
        }
        if self.http_referer:
            headers["HTTP-Referer"] = self.http_referer
        url = f"{self.base_url}/images"
        timeout = httpx.Timeout(connect=30.0, read=max(30.0, self.timeout_s), write=60.0, pool=30.0)
        with httpx.Client(timeout=timeout, follow_redirects=True) as client:
            supported = self._model_supported_parameters(client, headers)
            if width and height:
                req_w, req_h = clamp_pixels(int(width), int(height), self.max_pixels)
                if supported is None or "size" in supported:
                    payload["size"] = f"{int(req_w)}x{int(req_h)}"
                elif "aspect_ratio" in supported:
                    ratio = _nearest_aspect_ratio(int(req_w), int(req_h), supported.get("aspect_ratio"))
                    if ratio:
                        payload["aspect_ratio"] = ratio
            if seed is not None and (supported is None or "seed" in supported):
                payload["seed"] = int(seed)
            try:
                response = client.post(url, headers=headers, json=payload)
            except Exception as exc:  # noqa: BLE001
                raise RuntimeError(
                    f"OpenRouter image request failed: {type(exc).__name__}: {exc}"
                ) from exc
            if response.status_code < 200 or response.status_code >= 300:
                detail = response.text[:500]
                try:
                    body = response.json()
                    if isinstance(body, dict):
                        err = body.get("error")
                        if isinstance(err, dict):
                            detail = str(err.get("message") or detail)
                        elif err:
                            detail = str(err)
                except Exception:  # noqa: BLE001
                    pass
                raise RuntimeError(
                    f"OpenRouter image generation failed (HTTP {response.status_code}): {detail}"
                )
            try:
                body = response.json()
            except Exception as exc:  # noqa: BLE001
                raise RuntimeError(f"OpenRouter returned invalid JSON: {exc}") from exc
            items = body.get("data") if isinstance(body, dict) else None
            if not isinstance(items, list) or not items:
                raise RuntimeError("OpenRouter returned no images.")
            first = items[0] if isinstance(items[0], dict) else {}
            mime = str(first.get("media_type") or "image/png")
            if first.get("b64_json"):
                try:
                    data = base64.b64decode(str(first["b64_json"]))
                except Exception as exc:  # noqa: BLE001
                    raise RuntimeError(f"OpenRouter returned invalid base64 image data: {exc}") from exc
            elif first.get("url"):
                try:
                    image_response = client.get(str(first["url"]), timeout=120.0)
                    image_response.raise_for_status()
                except Exception as exc:  # noqa: BLE001
                    raise RuntimeError(f"Failed to download generated image URL: {exc}") from exc
                data = image_response.content
                mime = str(
                    first.get("media_type")
                    or image_response.headers.get("content-type")
                    or mime
                ).split(";")[0].strip()
            else:
                raise RuntimeError("OpenRouter returned an image item without b64_json or url.")
            usage = body.get("usage") if isinstance(body, dict) else None
            generation_id = response.headers.get("X-Generation-Id", "")
            provider_name = response.headers.get("X-Provider-Name", "")
        fallback_w = int(width or 0)
        fallback_h = int(height or 0)
        w, h = _image_size(data, mime, fallback_w, fallback_h)
        return ImageGenerationResult(
            data=data,
            mime=mime or "image/png",
            prompt=text,
            width=w,
            height=h,
            seed=seed,
            provider=self.name,
            mode="cloud",
            meta={
                "model": self.model,
                "usage": usage,
                "generation_id": generation_id,
                "provider_name": provider_name,
            },
        )

    def load_model(self) -> str:
        return "OpenRouter is a cloud provider; there is no local model to load."

    def unload_model(self) -> str:
        return "OpenRouter is a cloud provider; there is no local model to unload."

    def download_model(self) -> str:
        return "OpenRouter is a cloud provider; no model files are downloaded."

    def status(self) -> dict[str, Any]:
        return {
            "provider": self.name,
            "base_url": self.base_url,
            "model": self.model,
            "api_key_env": self.api_key_env,
            "api_key_set": bool(os.environ.get(self.api_key_env, "").strip()),
            "cloud": True,
            "loaded": False,
            "max_pixels": self.max_pixels,
            "modes": ["cloud"],
        }
