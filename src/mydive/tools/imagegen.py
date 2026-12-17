"""Agent tool for modular image generation (local Z-Image or cloud OpenRouter)."""

from __future__ import annotations

import json
import os
import re
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from ..images import ImageClient, ImageGenerationResult, create_image_client
from ..images.base import limit_image_data
from .base import Tool, ToolResult

_MIME_EXT = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/webp": ".webp",
    "image/gif": ".gif",
    "image/svg+xml": ".svg",
}


def _bool_arg(value: Any, default: bool = True) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    low = str(value).strip().lower()
    if low in {"1", "true", "yes", "on", "да", "вкл"}:
        return True
    if low in {"0", "false", "no", "off", "нет", "выкл"}:
        return False
    return bool(value)


def _slug(text: str, limit: int = 24) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_-]+", "-", str(text or "").lower()).strip("-")
    return cleaned[:limit] or "image"


def _extension(mime: str, path: Path | None = None) -> str:
    if path is not None and path.suffix:
        return path.suffix
    return _MIME_EXT.get(str(mime or "").lower().split(";")[0].strip(), ".png")


class ImagegenTool(Tool):
    name = "imagegen"
    description = (
        "Generate an image from a text prompt with MyDive's modular image provider, save it to disk "
        "and optionally show it to the user in the «картинка» overlay. Active provider, model profile "
        "and OpenRouter model are selected in Settings (images.active = zimage | openrouter). "
        "Resolution: default is 512x512; width/height can be omitted or chosen in any aspect ratio, "
        "but total pixels width*height are capped by Settings → «Максимальное разрешение» "
        "(images.max_pixels, default 262144 = 512x512): requests over budget are scaled proportionally "
        "to fit, and cloud results exceeding the budget are downscaled before saving. "
        "Local provider 'zimage' runs Z-Image-Turbo through the bundled stable-diffusion.cpp runtime "
        "and auto-downloads the selected model files from Hugging Face into the shared models folder on first use. Modes let you decide how to trade "
        "time vs memory: mode='one_off' loads the model, generates one image and unloads it (good for "
        "a single image); mode='loaded' keeps/reuses a background model server so each next generation "
        "is faster (use for multiple images/variants, then call action='unload' when finished to free "
        "VRAM/RAM); mode='auto' (default) reuses a loaded model if one is already running, otherwise "
        "runs one-off. Cloud provider 'openrouter' generates through OpenRouter's Image API. "
        "Actions: generate (default), load (preload local model), unload (free local model), download "
        "(download model files only), status. width/height are pixels (default 512x512; any aspect "
        "ratio; total pixels capped by images.max_pixels); steps default 9; seed optional "
        "(random when omitted); provider optionally overrides the active module ('zimage'/'openrouter'). "
        "show=true (default) displays the saved image in the «Картинка» overlay block 'image-1' (or "
        "block_id) while preserving any position/size the user moved it to; set show=false for images "
        "that should only be saved. For custom placement/size or showing an existing file, use the "
        "overlay tool."
    )
    parameters = {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": ["generate", "load", "unload", "download", "status"],
                "description": "Operation (default 'generate').",
            },
            "prompt": {
                "type": "string",
                "description": "Text description of the image to generate.",
            },
            "negative_prompt": {
                "type": "string",
                "description": "Optional things to avoid (local provider).",
            },
            "width": {"type": "integer", "description": "Image width in pixels (optional; default 512; any aspect ratio within images.max_pixels budget)."},
            "height": {"type": "integer", "description": "Image height in pixels (optional; default 512; any aspect ratio within images.max_pixels budget)."},
            "steps": {"type": "integer", "description": "Sampling steps (local, default 9)."},
            "seed": {"type": "integer", "description": "Optional seed; random if omitted."},
            "provider": {
                "type": "string",
                "description": "Optional module override: 'zimage' (local) or 'openrouter' (cloud).",
            },
            "mode": {
                "type": "string",
                "enum": ["auto", "one_off", "loaded"],
                "description": "Local model lifecycle mode: auto, one_off (load/generate/unload), loaded (keep model ready for fast repeats).",
            },
            "show": {
                "type": "boolean",
                "description": "Show the saved image in the «Картинка» overlay (default true).",
            },
            "block_id": {
                "type": "string",
                "description": "Overlay block id to display the image in (default 'image-1').",
            },
            "output_path": {
                "type": "string",
                "description": "Optional file path or directory for saving; default artifacts/images/<auto name>.",
            },
        },
    }

    def __init__(self, options: dict[str, Any] | None = None):
        super().__init__(options)
        self._cfg = self.options.get("_cfg")
        self._overlay = self.options.get("_overlay")
        self._factory = self.options.get("_client_factory")
        self._root = Path(str(self.options.get("_root", getattr(self._cfg, "root", ".")))).expanduser()
        self._clients: dict[str, ImageClient] = {}
        self._lock = threading.RLock()

    def _max_pixels(self) -> int:
        if self._cfg is not None:
            try:
                return max(0, int(self._cfg.get("images.max_pixels", 262144) or 0))
            except (TypeError, ValueError):
                return 262144
        return 262144

    def _active_provider(self) -> str:
        if self._cfg is not None:
            return str(self._cfg.get("images.active", "zimage") or "zimage")
        return "zimage"

    def _get_client(self, provider: str | None = None) -> tuple[str, ImageClient]:
        name = str(provider or self._active_provider()).strip() or "zimage"
        with self._lock:
            cached = self._clients.get(name)
            if cached is not None:
                return name, cached
            if callable(self._factory):
                client = self._factory(name)
            else:
                if self._cfg is None:
                    raise RuntimeError("imagegen is not configured with a Config object")
                client = create_image_client(self._cfg, name)
            self._clients[name] = client
            return name, client

    def _output_dir(self) -> Path:
        if self._cfg is not None:
            value = self._cfg.get("images.output_dir", "artifacts/images") or "artifacts/images"
            if hasattr(self._cfg, "resolve_path"):
                return Path(self._cfg.resolve_path(value))
        return self._root / "artifacts" / "images"

    def _save_image(
        self,
        result: ImageGenerationResult,
        provider: str,
        output_path: str | None = None,
    ) -> Path:
        data = bytes(result.data or b"")
        if not data:
            raise RuntimeError("Image provider returned empty image data")
        mime = str(result.mime or "image/png")
        requested = str(output_path or "").strip().strip('"')
        if requested:
            path = Path(requested).expanduser()
            if not path.is_absolute():
                path = self._root / path
            if path.is_dir() or not path.suffix:
                path.mkdir(parents=True, exist_ok=True)
                ext = _extension(mime)
                stem = f"{_slug(provider)}-{datetime.now().strftime('%Y%m%d-%H%M%S')}"
                if result.seed is not None:
                    stem += f"-seed{result.seed}"
                target = path / f"{stem}{ext}"
                counter = 2
                while target.exists():
                    target = path / f"{stem}-{counter}{ext}"
                    counter += 1
                path = target
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
        else:
            out_dir = self._output_dir()
            out_dir.mkdir(parents=True, exist_ok=True)
            ext = _extension(mime)
            stem = f"{_slug(provider)}-{datetime.now().strftime('%Y%m%d-%H%M%S')}"
            if result.seed is not None:
                stem += f"-seed{result.seed}"
            path = out_dir / f"{stem}{ext}"
            counter = 2
            while path.exists():
                path = out_dir / f"{stem}-{counter}{ext}"
                counter += 1
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_bytes(data)
        os.replace(tmp, path)
        return path

    def _show_image(
        self,
        path: Path,
        *,
        block_id: Any = None,
        show: bool = True,
    ) -> dict[str, Any] | None:
        if not show:
            return None
        overlay = self._overlay
        if overlay is None:
            return {"error": "overlay is unavailable (desktop app is not running with an overlay controller)"}
        use_id = str(block_id or "").strip() or "image-1"
        try:
            info = overlay.show(
                kind="image",
                block_id=use_id,
                image_path=str(path),
            )
            return {
                "id": info.get("id", use_id),
                "name": info.get("name", "Картинка"),
                "x": info.get("x"),
                "y": info.get("y"),
                "width": info.get("width"),
                "height": info.get("height"),
                "visible": info.get("visible", True),
            }
        except Exception as exc:  # noqa: BLE001 - saving succeeded; surface overlay issue as note
            return {"error": f"{type(exc).__name__}: {exc}"}

    def run(self, action: str = "generate", **kwargs: Any) -> ToolResult:
        if self._cfg is not None and not bool(self._cfg.get("images.enabled", True)):
            return ToolResult(
                text=(
                    "Image generation is disabled in Settings (images.enabled = false). "
                    "Do not try to generate images; ask the user to enable it in "
                    "Настройки → «Генерация изображений» or with the settings tool "
                    "(images.enabled=true)."
                ),
                is_error=True,
            )
        op = str(action or "generate").strip().lower()
        if op in {"load_model", "load_model_loaded", "preload"}:
            op = "load"
        elif op in {"unload_model", "release"}:
            op = "unload"
        elif op in {"download_model", "ensure_model"}:
            op = "download"
        provider_arg = kwargs.get("provider")
        if op == "status":
            if str(provider_arg or "").strip():
                name, client = self._get_client(str(provider_arg))
                status = client.status()
                status.setdefault("provider", name)
                return ToolResult(text=json.dumps(status, ensure_ascii=False, indent=2))
            active = self._active_provider()
            name, client = self._get_client(active)
            status = client.status()
            status["active"] = active
            return ToolResult(text=json.dumps(status, ensure_ascii=False, indent=2))
        name, client = self._get_client(str(provider_arg) if provider_arg else None)
        if op == "download":
            message = client.download_model()
            return ToolResult(text=str(message))
        if op == "load":
            message = client.load_model()
            return ToolResult(text=str(message))
        if op == "unload":
            message = client.unload_model()
            return ToolResult(text=str(message))
        if op != "generate":
            raise ValueError(f"Unsupported imagegen action: {action}")

        prompt = str(kwargs.get("prompt") or "").strip()
        if not prompt:
            raise ValueError("prompt is required for imagegen action='generate'")
        width = kwargs.get("width")
        height = kwargs.get("height")
        steps = kwargs.get("steps")
        seed = kwargs.get("seed")
        if width in ("", None):
            width = None
        if height in ("", None):
            height = None
        if steps in ("", None):
            steps = None
        if seed in ("", None):
            seed = None
        try:
            width_i = int(width) if width is not None else None
            height_i = int(height) if height is not None else None
            steps_i = int(steps) if steps is not None else None
            seed_i = int(seed) if seed is not None else None
        except (TypeError, ValueError) as exc:
            raise ValueError("width, height, steps and seed must be integers") from exc
        if width_i is not None and not (64 <= width_i <= 4096):
            raise ValueError("width must be between 64 and 4096")
        if height_i is not None and not (64 <= height_i <= 4096):
            raise ValueError("height must be between 64 and 4096")
        if steps_i is not None and not (1 <= steps_i <= 100):
            raise ValueError("steps must be between 1 and 100")
        negative = str(kwargs.get("negative_prompt") or "")
        mode = str(kwargs.get("mode") or "auto")
        started = time.monotonic()
        result = client.generate(
            prompt,
            width=width_i,
            height=height_i,
            steps=steps_i,
            seed=seed_i,
            negative_prompt=negative,
            mode=mode,
        )
        max_pixels = self._max_pixels()
        if max_pixels > 0:
            data, mime, new_w, new_h, original = limit_image_data(
                result.data, result.mime, max_pixels
            )
            if original is not None:
                result.data = data
                result.mime = mime
                result.width = new_w
                result.height = new_h
                result.meta = dict(result.meta or {})
                result.meta["downscaled_from"] = f"{original[0]}x{original[1]}"
        elapsed = round(time.monotonic() - started, 2)
        saved = self._save_image(
            result,
            str(result.provider or name),
            kwargs.get("output_path") or kwargs.get("save_path"),
        )
        show = _bool_arg(kwargs.get("show"), True)
        shown = self._show_image(saved, block_id=kwargs.get("block_id"), show=show)

        status = client.status() if hasattr(client, "status") else {}
        lines = [
            "Image generated successfully.",
            f"Saved: {saved}",
            f"Provider: {result.provider or name}",
            f"Image: {result.width or '?'}x{result.height or '?'}, "
            f"seed={result.seed if result.seed is not None else '?'}, "
            f"mode={result.mode or mode}, elapsed={elapsed}s",
        ]
        meta = result.meta or {}
        max_pixels = self._max_pixels()
        if max_pixels > 0:
            lines.append(
                f"Resolution budget: {result.width * result.height if result.width and result.height else '?'}"
                f" / {max_pixels} px"
                + (
                    f" (downscaled from {meta.get('downscaled_from')})"
                    if meta.get("downscaled_from")
                    else ""
                )
            )
        if result.provider == "zimage" or name == "zimage":
            profile = meta.get("profile") or status.get("model_profile") or ""
            if profile:
                lines.append(f"Local model profile: {profile}")
            if meta.get("server_loaded") or result.mode == "loaded":
                lines.append(
                    "The model remains loaded in the background server for fast subsequent "
                    "generations; call imagegen action='unload' when finished to free memory."
                )
            else:
                lines.append("The model was loaded for this generation and unloaded (one-off mode).")
        elif meta.get("model"):
            lines.append(f"Cloud model: {meta.get('model')}")
        if show:
            if shown and shown.get("error"):
                lines.append(f"Overlay: not shown ({shown['error']})")
            elif shown:
                lines.append(
                    f"Overlay: shown in block '{shown.get('id')}' ({shown.get('name', 'Картинка')}) "
                    f"at x={shown.get('x')}, y={shown.get('y')}, "
                    f"{shown.get('width')}x{shown.get('height')}."
                )
        else:
            lines.append("Overlay: not shown (show=false).")
        return ToolResult(text="\n".join(lines))

    def close(self) -> None:
        with self._lock:
            clients = list(self._clients.values())
            self._clients.clear()
        for client in clients:
            try:
                client.close()
            except Exception:  # noqa: BLE001 - cleanup must not raise
                pass

    def cancel(self) -> None:
        with self._lock:
            clients = list(self._clients.values())
        for client in clients:
            try:
                client.cancel()
            except Exception:  # noqa: BLE001
                pass
