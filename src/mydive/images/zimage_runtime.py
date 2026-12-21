"""In-process Z-Image-Turbo runtime backend built on diffusers (no external server)."""

from __future__ import annotations

import gc
import importlib
import importlib.util
import io
import os
import sys
from pathlib import Path
from typing import Any

from .base import ImageGenerationResult
from .local_model import LocalGenerationRequest, LocalImageBackend
from .zimage_models import component_paths

REQUIRED_MODULES = ("torch", "diffusers", "transformers", "accelerate", "safetensors", "gguf")


def extra_site_dirs() -> list[Path]:
    """Optional user-installed imagegen package folders (dev/frozen runtime support)."""
    dirs: list[Path] = []
    env = str(os.environ.get("MYDIVE_IMAGEGEN_SITE", "") or "").strip()
    if env:
        dirs.append(Path(env).expanduser())
    local = str(os.environ.get("LOCALAPPDATA", "") or "").strip()
    if local:
        dirs.append(Path(local) / "MyDive" / "imagegen-site")
    return [path for path in dirs if path.is_dir()]


def _prepare_extra_site() -> None:
    for path in reversed(extra_site_dirs()):
        text = str(path)
        if text not in sys.path:
            sys.path.insert(0, text)


def missing_runtime_modules() -> list[str]:
    """Return names of optional packages missing for the in-process Z-Image runtime."""
    _prepare_extra_site()
    missing: list[str] = []
    for name in REQUIRED_MODULES:
        try:
            found = importlib.util.find_spec(name) is not None
        except Exception:  # noqa: BLE001
            found = False
        if not found:
            missing.append(name)
    return missing


def runtime_dependency_status() -> dict[str, Any]:
    missing = missing_runtime_modules()
    return {
        "runtime": "diffusers",
        "available": not missing,
        "missing": missing,
        "install_hint": (
            "Open Settings → «Генерация изображений» → «Установить компоненты» "
            "(downloads and installs the imagegen runtime automatically without manual commands). "
            "For development: uv sync --extra imagegen (or pip install torch diffusers transformers "
            "accelerate safetensors gguf)."
        ),
    }


class DiffusersZImageBackend(LocalImageBackend):
    """Loads Z-Image-Turbo in the app process and runs txt2img / img2img pipelines."""

    name = "diffusers"

    def __init__(self, options: dict[str, Any], profile: str, models_dir: Path):
        self.options = dict(options or {})
        self.profile = str(profile)
        self.models_dir = Path(models_dir)
        self._torch: Any = None
        self._pipeline: Any = None
        self._img2img_pipeline: Any = None
        self._device = ""
        self._dtype_label = ""
        self._offloaed = False

    def capabilities(self) -> dict[str, Any]:
        return {
            "text_to_image": True,
            "reference_image": True,
            "batch": True,
            "load_unload": True,
        }

    def ensure_dependencies(self) -> None:
        missing = missing_runtime_modules()
        if missing:
            raise RuntimeError(
                "Local Z-Image in-process runtime is not installed "
                f"(missing packages: {', '.join(missing)}). "
                "Open Settings → «Генерация изображений» and press «Установить компоненты» "
                "to download/install the imagegen runtime automatically (no manual commands needed). "
                "For development: uv sync --extra imagegen (or pip install torch diffusers "
                "transformers accelerate safetensors gguf)."
            )

    def _import_runtime(self):
        # PyInstaller/torch inspect init breaks on synthetic frozen stubs with
        # __file__ == "" (notably the optional PyAV stub); remove them first.
        from ..stt.compat import remove_frozen_stub_modules

        remove_frozen_stub_modules()
        self.ensure_dependencies()
        _prepare_extra_site()
        torch = importlib.import_module("torch")
        diffusers = importlib.import_module("diffusers")
        transformers = importlib.import_module("transformers")
        return torch, diffusers, transformers

    def _resolve_device(self, torch: Any) -> str:
        requested = str(self.options.get("device", "auto") or "auto").strip().lower()
        cuda_ok = bool(getattr(torch, "cuda", None) and torch.cuda.is_available())
        if requested in {"", "auto"}:
            return "cuda" if cuda_ok else "cpu"
        if requested.startswith("cuda"):
            if not cuda_ok:
                raise RuntimeError("images.zimage.device requests CUDA but CUDA is not available.")
            return requested
        return requested

    def _resolve_dtype(self, torch: Any, device: str) -> tuple[Any, str]:
        requested = str(self.options.get("dtype", "auto") or "auto").strip().lower()
        if requested in {"", "auto"}:
            requested = "bfloat16" if device.startswith("cuda") else "float32"
        mapping = {
            "bfloat16": getattr(torch, "bfloat16", None),
            "float16": getattr(torch, "float16", None),
            "float32": getattr(torch, "float32", None),
        }
        dtype = mapping.get(requested)
        if dtype is None:
            raise RuntimeError(
                "images.zimage.dtype must be one of: auto, bfloat16, float16, float32"
            )
        return dtype, requested

    @staticmethod
    def _load_vae(diffusers: Any, vae_path: Path, torch_dtype: Any, base_model: str) -> Any:
        if vae_path.is_file():
            try:
                return diffusers.AutoencoderKL.from_single_file(
                    str(vae_path), torch_dtype=torch_dtype
                )
            except Exception:  # noqa: BLE001 - fall back to the base repo config/files
                pass
        return diffusers.AutoencoderKL.from_pretrained(
            base_model, subfolder="vae", torch_dtype=torch_dtype
        )

    @staticmethod
    def _load_tokenizer(transformers: Any, llm_path: Path, options: dict[str, Any]) -> Any:
        explicit = str(options.get("tokenizer_path", "") or "").strip()
        if explicit:
            return transformers.AutoTokenizer.from_pretrained(explicit)
        try:
            return transformers.AutoTokenizer.from_pretrained(
                str(llm_path.parent), gguf_file=llm_path.name
            )
        except Exception:  # noqa: BLE001 - GGUF metadata may not contain tokenizer files
            base_model = str(options.get("base_model", "Tongyi-MAI/Z-Image-Turbo") or "").strip()
            try:
                return transformers.AutoTokenizer.from_pretrained(base_model, subfolder="tokenizer")
            except Exception:  # noqa: BLE001
                return transformers.AutoTokenizer.from_pretrained(base_model)

    @staticmethod
    def _load_text_encoder(
        transformers: Any,
        llm_path: Path,
        torch_dtype: Any,
        options: dict[str, Any],
    ) -> Any:
        try:
            model = transformers.AutoModel.from_pretrained(
                str(llm_path.parent),
                gguf_file=llm_path.name,
                torch_dtype=torch_dtype,
                low_cpu_mem_usage=True,
            )
        except Exception:
            repo = str(
                options.get("text_encoder_repo", "unsloth/Qwen3-4B-Instruct-2507-GGUF") or ""
            ).strip()
            model = transformers.AutoModel.from_pretrained(
                repo,
                gguf_file=llm_path.name,
                torch_dtype=torch_dtype,
                low_cpu_mem_usage=True,
            )
        try:
            model.eval()
        except Exception:  # noqa: BLE001
            pass
        return model

    @staticmethod
    def _load_scheduler(diffusers: Any, base_model: str) -> Any:
        try:
            return diffusers.FlowMatchEulerDiscreteScheduler.from_pretrained(
                base_model, subfolder="scheduler"
            )
        except Exception:  # noqa: BLE001 - works offline with defaults if config cached/optional
            return diffusers.FlowMatchEulerDiscreteScheduler()

    def load(self, cancel_event=None) -> None:
        if self._pipeline is not None:
            return
        if cancel_event is not None and cancel_event.is_set():
            raise RuntimeError("Image generation cancelled.")
        torch, diffusers, transformers = self._import_runtime()
        device = self._resolve_device(torch)
        torch_dtype, dtype_label = self._resolve_dtype(torch, device)
        paths = component_paths(self.models_dir, self.profile)
        base_model = str(self.options.get("base_model", "Tongyi-MAI/Z-Image-Turbo") or "").strip()
        print(
            f"[imagegen] loading Z-Image model '{self.profile}' into memory on {device} "
            f"({dtype_label})...",
            flush=True,
        )
        transformer = diffusers.ZImageTransformer2DModel.from_single_file(
            str(paths["diffusion"]),
            quantization_config=diffusers.GGUFQuantizationConfig(compute_dtype=torch_dtype),
            torch_dtype=torch_dtype,
            low_cpu_mem_usage=True,
        )
        vae = self._load_vae(diffusers, paths["vae"], torch_dtype, base_model)
        tokenizer = self._load_tokenizer(transformers, paths["llm"], self.options)
        text_encoder = self._load_text_encoder(transformers, paths["llm"], torch_dtype, self.options)
        scheduler = self._load_scheduler(diffusers, base_model)
        txt2img = diffusers.ZImagePipeline(
            vae=vae,
            text_encoder=text_encoder,
            tokenizer=tokenizer,
            transformer=transformer,
            scheduler=scheduler,
        )
        img2img_cls = getattr(diffusers, "ZImageImg2ImgPipeline", None)
        img2img = None
        if img2img_cls is not None:
            img2img = img2img_cls(
                vae=vae,
                text_encoder=text_encoder,
                tokenizer=tokenizer,
                transformer=transformer,
                scheduler=scheduler,
            )
        offload = bool(self.options.get("offload_to_cpu", True))
        offloaded = False
        if device.startswith("cuda") and offload:
            try:
                txt2img.enable_model_cpu_offload()
                if img2img is not None:
                    img2img.enable_model_cpu_offload()
                offloaded = True
            except Exception:  # noqa: BLE001 - fall back to a fixed device
                offloaded = False
        if not offloaded:
            txt2img.to(device)
            if img2img is not None:
                img2img.to(device)
        if cancel_event is not None and cancel_event.is_set():
            self._release_references(
                [txt2img, img2img, transformer, vae, text_encoder, scheduler]
            )
            raise RuntimeError("Image generation cancelled.")
        self._torch = torch
        self._pipeline = txt2img
        self._img2img_pipeline = img2img
        self._device = device
        self._dtype_label = dtype_label
        self._offloaed = offloaded
        print(
            f"[imagegen] Z-Image model '{self.profile}' loaded in memory on {device}.",
            flush=True,
        )

    @staticmethod
    def _release_references(objects: list[Any]) -> None:
        objects.clear()
        gc.collect()

    def unload(self) -> None:
        if self._pipeline is None and self._img2img_pipeline is None:
            return
        pipeline = self._pipeline
        img2img = self._img2img_pipeline
        torch = self._torch
        self._pipeline = None
        self._img2img_pipeline = None
        self._torch = None
        self._offloaed = False
        try:
            if pipeline is not None:
                for attr in ("transformer", "vae", "text_encoder", "tokenizer", "scheduler"):
                    try:
                        setattr(pipeline, attr, None)
                    except Exception:  # noqa: BLE001
                        pass
            if img2img is not None:
                for attr in ("transformer", "vae", "text_encoder", "tokenizer", "scheduler"):
                    try:
                        setattr(img2img, attr, None)
                    except Exception:  # noqa: BLE001
                        pass
        finally:
            del pipeline, img2img
            gc.collect()
            if torch is not None:
                try:
                    if getattr(torch, "cuda", None) and torch.cuda.is_available():
                        torch.cuda.empty_cache()
                except Exception:  # noqa: BLE001
                    pass

    def is_loaded(self) -> bool:
        return self._pipeline is not None

    def status(self) -> dict[str, Any]:
        return {
            "backend": self.name,
            "loaded": self.is_loaded(),
            "device": self._device,
            "dtype": self._dtype_label,
            "cpu_offload": bool(self._offloaed),
        }

    def generate(
        self,
        request: LocalGenerationRequest,
        cancel_event=None,
    ) -> ImageGenerationResult:
        if self._pipeline is None or self._torch is None:
            raise RuntimeError("Z-Image model is not loaded in memory; call load_model() first.")
        if cancel_event is not None and cancel_event.is_set():
            raise RuntimeError("Image generation cancelled.")
        torch = self._torch
        generator_device = "cuda" if self._device.startswith("cuda") else "cpu"
        generator = torch.Generator(device=generator_device).manual_seed(int(request.seed))
        cfg_scale = float(self.options.get("cfg_scale", 1.0) if self.options.get("cfg_scale", 1.0) is not None else 1.0)
        kwargs: dict[str, Any] = {
            "prompt": request.prompt,
            "width": int(request.width),
            "height": int(request.height),
            "num_inference_steps": int(request.steps),
            "guidance_scale": cfg_scale,
            "generator": generator,
        }
        if request.negative_prompt:
            kwargs["negative_prompt"] = request.negative_prompt

        def on_step_end(pipeline, step, timestep, callback_kwargs):
            if cancel_event is not None and cancel_event.is_set():
                raise RuntimeError("Image generation cancelled.")
            return callback_kwargs

        kwargs["callback_on_step_end"] = on_step_end
        if request.reference_image is not None:
            if self._img2img_pipeline is None:
                raise RuntimeError(
                    "reference_image requires diffusers with ZImageImg2ImgPipeline; "
                    "update the imagegen runtime."
                )
            from PIL import Image

            with Image.open(request.reference_image) as image:
                reference = image.convert("RGB")
            kwargs["image"] = reference
            kwargs["strength"] = float(request.strength)
            pipe = self._img2img_pipeline
        else:
            pipe = self._pipeline
        with torch.inference_mode():
            output = pipe(**kwargs)
        images = getattr(output, "images", None)
        if images is None and isinstance(output, (tuple, list)) and output:
            images = output[0]
        if not images:
            raise RuntimeError("Z-Image pipeline returned no images.")
        image = images[0]
        buffer = io.BytesIO()
        image.save(buffer, format="PNG")
        return ImageGenerationResult(
            data=buffer.getvalue(),
            mime="image/png",
            prompt=request.prompt,
            width=int(getattr(image, "width", request.width)),
            height=int(getattr(image, "height", request.height)),
            seed=int(request.seed),
            provider="zimage",
            mode="loaded",
            meta={
                "backend": self.name,
                "device": self._device,
                "dtype": self._dtype_label,
                "reference_image": bool(request.reference_image is not None),
            },
        )
