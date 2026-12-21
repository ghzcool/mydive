"""Local Z-Image model provider with in-process lifecycle, queue and capabilities.

The model files (GGUF diffusion/text encoder and FLUX VAE) are downloaded on
demand from public Hugging Face repositories into the shared models folder. The
actual inference backend lives in ``zimage_runtime.py`` (diffusers in-process);
no external sd-server/sd-cli process or localhost server is required.
"""

from __future__ import annotations

import random
import threading
import time
from pathlib import Path
from typing import Any

from .base import ImageClient, ImageGenerationResult, clamp_pixels
from .local_model import LocalGenerationRequest
from .zimage_models import (
    DEFAULT_ZIMAGE_PROFILE,
    download_profile,
    format_bytes,
    get_download_state,
    is_model_ready,
    resolve_profile,
)
from .zimage_runtime import (
    DiffusersZImageBackend,
    runtime_dependency_status,
)
from .sd_server import SdServerBackend


def _normalize_dimension(value: Any, default: int, label: str) -> int:
    try:
        number = int(value) if value not in (None, "") else int(default)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label} must be an integer") from exc
    number = max(64, min(4096, number))
    # Z-Image dimensions should be multiples of 16 for the DiT/VAE patches.
    return max(64, int(round(number / 16.0)) * 16)


def _normalize_mode(mode: Any) -> str:
    text = str(mode or "auto").strip().lower().replace("-", "_").replace(" ", "_")
    if text in {"", "auto", "авто"}:
        return "auto"
    if text in {"one_off", "oneoff", "single", "oneshot", "one_time", "разовая"}:
        return "one_off"
    if text in {"loaded", "load", "keep_loaded", "persistent", "fast", "загруженная"}:
        return "loaded"
    raise ValueError("mode must be one of: auto, one_off, loaded")


class ZImageClient(ImageClient):
    """Local Z-Image provider: explicit load/unload, sequential queue, txt2img/img2img.

    Modes:
    - ``one_off``: load, generate one image, unload (frees memory).
    - ``loaded``: keep the model in memory for fast repeated calls.
    - ``auto``: reuse the model if already loaded, otherwise one-off.
    """

    name = "zimage"

    def __init__(self, options: dict[str, Any] | None = None):
        super().__init__(options)
        self.options = dict(options or {})
        self.model_profile = resolve_profile(self.options.get("model_profile", DEFAULT_ZIMAGE_PROFILE))
        self.models_dir = self.resolve_path(self.options.get("models_dir", "models"))
        self.default_width = _normalize_dimension(self.options.get("width", 512), 512, "width")
        self.default_height = _normalize_dimension(self.options.get("height", 512), 512, "height")
        self.default_steps = max(1, min(100, int(self.options.get("steps", 9) or 9)))
        self.max_pixels = max(0, int(self.options.get("max_pixels", 0) or 0))
        self.cfg_scale = float(
            self.options.get("cfg_scale", 1.0)
            if self.options.get("cfg_scale", 1.0) is not None
            else 1.0
        )
        self.default_strength = max(
            0.0, min(1.0, float(self.options.get("strength", 0.6) or 0.6))
        )
        self.backend_preference = str(self.options.get("backend", "auto") or "auto").strip().lower()
        self.runtime_dir = str(self.options.get("runtime_dir", "") or "").strip()
        self._sd_backend: SdServerBackend | None = None
        injected = self.options.get("_backend")
        self._backend = injected if injected is not None else self._select_backend()
        self._gen_lock = threading.Lock()
        self._queue_lock = threading.Lock()
        self._queue_waiting = 0
        self._queue_active = False
        self._cancel_event = threading.Event()
        self._state_lock = threading.RLock()

    def _new_sd_backend(self) -> SdServerBackend:
        if self._sd_backend is None:
            self._sd_backend = SdServerBackend(
                self.options, self.model_profile, self.models_dir, self.root
            )
        return self._sd_backend

    def _select_backend(self) -> Any:
        pref = self.backend_preference.replace("-", "_")
        if pref in {"sd_server", "sdserver", "server", "stable_diffusion"}:
            return self._new_sd_backend()
        if pref in {"diffusers", "inprocess", "in_process", "torch"}:
            return DiffusersZImageBackend(self.options, self.model_profile, self.models_dir)
        # auto: prefer the in-process diffusers runtime; if its optional packages are
        # absent (common in a frozen install) and a local sd-server runtime exists,
        # use that instead of failing with a missing-module error.
        if runtime_dependency_status().get("missing"):
            sd_backend = self._new_sd_backend()
            if sd_backend.runtime_available():
                return sd_backend
        return DiffusersZImageBackend(self.options, self.model_profile, self.models_dir)

    def _fallback_to_sd_server(self) -> bool:
        if not isinstance(self._backend, DiffusersZImageBackend):
            return False
        if self.backend_preference.replace("-", "_") not in {"auto", ""}:
            return False
        sd_backend = self._new_sd_backend()
        if not sd_backend.runtime_available():
            return False
        self._backend = sd_backend
        print(
            "[imagegen] diffusers runtime failed to import; falling back to local sd-server "
            f"({sd_backend.runtime_dir})",
            flush=True,
        )
        return True

    # --- status / paths ------------------------------------------------
    def capabilities(self) -> dict[str, Any]:
        caps = dict(self._backend.capabilities())
        caps.setdefault("text_to_image", True)
        caps.setdefault("reference_image", False)
        caps.setdefault("batch", True)
        caps.setdefault("load_unload", True)
        return caps

    def _model_state(self) -> dict[str, Any]:
        return get_download_state(self.models_dir, self.model_profile)

    def _runtime_status(self) -> dict[str, Any]:
        if isinstance(self._backend, DiffusersZImageBackend):
            return runtime_dependency_status()
        getter = getattr(self._backend, "dependency_status", None)
        if callable(getter):
            try:
                return dict(getter())
            except Exception:  # noqa: BLE001
                pass
        return {
            "runtime": str(getattr(self._backend, "name", "custom") or "custom"),
            "available": True,
            "missing": [],
            "install_hint": "",
        }

    def _check_backend_ready(self) -> None:
        ensure = getattr(self._backend, "ensure_dependencies", None)
        if callable(ensure):
            ensure()

    def _apply_resolution_limit(self, width: int, height: int) -> tuple[int, int]:
        """Fit width/height into the max_pixels budget preserving aspect ratio (multiples of 16)."""
        if self.max_pixels <= 0:
            return width, height
        limit = max(4096, self.max_pixels)
        w, h = clamp_pixels(width, height, limit)
        w = min(4096, max(64, int(w) // 16 * 16))
        h = min(4096, max(64, int(h) // 16 * 16))
        while w * h > limit and (w > 64 or h > 64):
            if w >= h and w > 64:
                w = max(64, w - 16)
            elif h > 64:
                h = max(64, h - 16)
            else:
                break
        return w, h

    def status(self) -> dict[str, Any]:
        model = self._model_state()
        runtime = self._runtime_status()
        with self._queue_lock:
            waiting = self._queue_waiting
            active = self._queue_active
        backend_status: dict[str, Any] = {}
        try:
            backend_status = dict(self._backend.status() or {})
        except Exception:  # noqa: BLE001 - status must never crash
            backend_status = {}
        with self._state_lock:
            loaded = bool(self._backend.is_loaded())
        error = str(model.get("error", "") or "")
        runtime_error = str(runtime.get("error", "") or "")
        if not error and runtime_error:
            error = runtime_error
        return {
            "provider": "zimage",
            "backend": str(getattr(self._backend, "name", "") or ""),
            "model_profile": self.model_profile,
            "models_dir": str(self.models_dir),
            "runtime_dir": str(runtime.get("runtime_dir", "") or backend_status.get("runtime_dir", "") or ""),
            "model_ready": bool(model.get("state") == "ready"),
            "model_state": model.get("state", "missing"),
            "downloaded_bytes": int(model.get("downloaded", 0) or 0),
            "total_bytes": int(model.get("total", 0) or 0),
            "error": error,
            "loaded": loaded,
            "busy": active,
            "queue_length": waiting,
            "runtime": runtime.get("runtime", "diffusers"),
            "runtime_available": bool(runtime.get("available", False)),
            "runtime_missing": list(runtime.get("missing", []) or []),
            "install_hint": str(runtime.get("install_hint", "") or ""),
            "device": backend_status.get("device", ""),
            "dtype": backend_status.get("dtype", ""),
            "server_url": str(backend_status.get("server_url", "") or runtime.get("base_url", "") or ""),
            "server_port": backend_status.get("server_port", runtime.get("port") or None),
            "server_pid": backend_status.get("server_pid"),
            "capabilities": self.capabilities(),
            "mode": "loaded" if loaded else "one_off",
            "modes": ["one_off", "loaded", "auto"],
            "max_pixels": self.max_pixels,
            "max_resolution": self.max_pixels,
            "defaults": {
                "width": self.default_width,
                "height": self.default_height,
                "steps": self.default_steps,
                "cfg_scale": self.cfg_scale,
                "strength": self.default_strength,
                "max_pixels": self.max_pixels,
            },
        }

    # --- model files / lifecycle ---------------------------------------
    def download_model(self) -> str:
        if is_model_ready(self.models_dir, self.model_profile):
            return f"Z-Image model '{self.model_profile}' is already downloaded in {self.models_dir}."
        total = int(self._model_state().get("total", 0) or 0)
        print(
            f"[imagegen] downloading Z-Image model '{self.model_profile}' "
            f"({format_bytes(total)}) into {self.models_dir} ...",
            flush=True,
        )
        state = download_profile(self.models_dir, self.model_profile)
        return (
            f"Downloaded Z-Image model '{self.model_profile}' "
            f"({format_bytes(state.get('downloaded', total))}) to {self.models_dir}."
        )

    def _prepare_and_load_backend(self) -> None:
        self._check_backend_ready()
        if not is_model_ready(self.models_dir, self.model_profile):
            self.download_model()
        self._backend.load(cancel_event=self._cancel_event)

    def _load_locked(self) -> str:
        if self._backend.is_loaded():
            return (
                f"Z-Image model '{self.model_profile}' is already loaded in memory."
            )
        try:
            self._prepare_and_load_backend()
        except Exception as exc:  # noqa: BLE001 - optional diffusers runtime may fail to import
            if not self._fallback_to_sd_server():
                raise
            print(f"[imagegen] diffusers backend error: {type(exc).__name__}: {exc}", flush=True)
            self._prepare_and_load_backend()
        device = ""
        try:
            device = str(self._backend.status().get("device") or "")
        except Exception:  # noqa: BLE001
            pass
        suffix = f" on {device}" if device else ""
        if isinstance(self._backend, SdServerBackend):
            server = ""
            try:
                server = str(self._backend.status().get("server_url") or "")
            except Exception:  # noqa: BLE001
                pass
            where = f" via local sd-server {server}" if server else " via local sd-server"
            return (
                f"Z-Image model '{self.model_profile}' loaded in memory{suffix}{where}; "
                "repeated generations reuse it. Call imagegen action='unload' when finished to free memory."
            )
        return (
            f"Z-Image model '{self.model_profile}' loaded in memory{suffix}; "
            "repeated generations reuse it. Call imagegen action='unload' when finished to free memory."
        )

    def _unload_locked(self) -> str:
        if not self._backend.is_loaded():
            return "Z-Image model is not loaded."
        self._backend.unload()
        print("[imagegen] Z-Image model unloaded from memory.", flush=True)
        return "Z-Image model unloaded from memory."

    def load_model(self) -> str:
        with self._gen_lock:
            return self._load_locked()

    def unload_model(self) -> str:
        with self._gen_lock:
            return self._unload_locked()

    def close(self) -> None:
        try:
            with self._gen_lock:
                self._backend.close()
        except Exception:  # noqa: BLE001 - cleanup must not raise
            pass

    def cancel(self) -> None:
        self._cancel_event.set()
        cancel = getattr(self._backend, "cancel", None)
        if callable(cancel):
            try:
                cancel()
            except Exception:  # noqa: BLE001
                pass

    # --- generation ----------------------------------------------------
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
        text = str(prompt or "").strip()
        if not text:
            raise ValueError("prompt must not be empty")
        w = _normalize_dimension(width, self.default_width, "width")
        h = _normalize_dimension(height, self.default_height, "height")
        w, h = self._apply_resolution_limit(w, h)
        step_count = max(1, min(100, int(steps if steps is not None else self.default_steps)))
        actual_seed = int(seed) if seed is not None else random.randrange(0, 2**31 - 1)
        chosen_mode = _normalize_mode(mode)
        negative = str(negative_prompt or "")
        reference_path: Path | None = None
        if reference_image not in (None, ""):
            caps = self.capabilities()
            if not caps.get("reference_image"):
                raise ValueError(
                    "Provider 'zimage' does not support reference_image in this configuration."
                )
            reference_path = self.resolve_path(str(reference_image))
            if not reference_path.is_file():
                raise FileNotFoundError(f"reference image not found: {reference_path}")
        ref_strength = self.default_strength
        if strength not in (None, ""):
            try:
                ref_strength = float(strength)
            except (TypeError, ValueError) as exc:
                raise ValueError("strength must be a number between 0 and 1") from exc
            if not (0.0 <= ref_strength <= 1.0):
                raise ValueError("strength must be between 0 and 1")

        with self._queue_lock:
            self._queue_waiting += 1
        acquired = False
        try:
            self._gen_lock.acquire()
            acquired = True
            with self._queue_lock:
                self._queue_waiting -= 1
                self._queue_active = True
            try:
                self._cancel_event.clear()
                if isinstance(self._backend, SdServerBackend):
                    # Keep the local sd-server warm across auto/loaded generations;
                    # only an explicit one_off request stops it after generation.
                    keep_loaded = chosen_mode != "one_off"
                elif chosen_mode == "auto":
                    keep_loaded = bool(self._backend.is_loaded())
                else:
                    keep_loaded = chosen_mode == "loaded"
                if chosen_mode == "one_off" and self._backend.is_loaded():
                    self._unload_locked()
                was_loaded = bool(self._backend.is_loaded())
                if not was_loaded:
                    self._load_locked()
                if isinstance(self._backend, SdServerBackend) and reference_path is not None:
                    raise ValueError(
                        "Provider 'zimage' local sd-server fallback does not support reference_image."
                    )
                request = LocalGenerationRequest(
                    prompt=text,
                    width=w,
                    height=h,
                    steps=step_count,
                    seed=actual_seed,
                    negative_prompt=negative,
                    reference_image=reference_path,
                    strength=ref_strength,
                )
                started = time.monotonic()
                try:
                    result = self._backend.generate(request, cancel_event=self._cancel_event)
                except Exception:
                    if not keep_loaded and self._backend.is_loaded():
                        self._unload_locked()
                    raise
                elapsed = round(time.monotonic() - started, 2)
                if not keep_loaded and self._backend.is_loaded():
                    self._unload_locked()
                result.provider = "zimage"
                result.prompt = text
                result.seed = actual_seed
                result.mode = "loaded" if keep_loaded else "one_off"
                result.meta = dict(result.meta or {})
                result.meta.update(
                    {
                        "profile": self.model_profile,
                        "steps": step_count,
                        "cfg_scale": self.cfg_scale,
                        "elapsed_s": elapsed,
                        "model_loaded": bool(keep_loaded),
                        "reference_image": bool(reference_path is not None),
                        "strength": ref_strength if reference_path is not None else None,
                    }
                )
                return result
            finally:
                with self._queue_lock:
                    self._queue_active = False
                self._gen_lock.release()
        finally:
            if not acquired:
                with self._queue_lock:
                    self._queue_waiting -= 1
