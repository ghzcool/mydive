"""Tests for the in-process diffusers Z-Image backend orchestration (no real torch needed)."""

from __future__ import annotations

import io
import threading
import types
from pathlib import Path

import pytest
from PIL import Image

from mydive.images.local_model import LocalGenerationRequest
from mydive.images.zimage_runtime import DiffusersZImageBackend, runtime_dependency_status


def _png_bytes() -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (16, 12), "red").save(buffer, format="PNG")
    return buffer.getvalue()


def test_runtime_dependency_status_reports_missing(monkeypatch):
    monkeypatch.setattr(
        "mydive.images.zimage_runtime.missing_runtime_modules",
        lambda: ["torch", "diffusers"],
    )
    info = runtime_dependency_status()
    assert info["available"] is False
    assert info["missing"] == ["torch", "diffusers"]
    assert "imagegen" in info["install_hint"]
    monkeypatch.setattr("mydive.images.zimage_runtime.missing_runtime_modules", lambda: [])
    assert runtime_dependency_status()["available"] is True


class FakeCuda:
    @staticmethod
    def is_available():
        return True

    @staticmethod
    def empty_cache():
        pass


class FakeGenerator:
    def __init__(self, device):
        self.device = device
        self.seed = None

    def manual_seed(self, seed):
        self.seed = seed
        return self


class FakeTorch(types.ModuleType):
    def __init__(self):
        super().__init__("torch")
        self.bfloat16 = "bf16"
        self.float32 = "f32"
        self.float16 = "f16"
        self.cuda = FakeCuda()
        self.generators: list[FakeGenerator] = []

    def Generator(self, device):
        gen = FakeGenerator(device)
        self.generators.append(gen)
        return gen

    class inference_mode:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False


class FakePipeline:
    instances: list["FakePipeline"] = []

    def __init__(self, **components):
        self.components = components
        self.calls: list[dict] = []
        self.to_device = None
        self.offloaded = False
        FakePipeline.instances.append(self)

    def to(self, device):
        self.to_device = device
        return self

    def enable_model_cpu_offload(self):
        self.offloaded = True

    def __call__(self, **kwargs):
        self.calls.append(kwargs)
        callback = kwargs.get("callback_on_step_end")
        if callback is not None:
            callback(self, 0, 0, {})
        img = Image.new("RGB", (int(kwargs.get("width") or 32), int(kwargs.get("height") or 24)), "blue")
        return types.SimpleNamespace(images=[img])


def _fake_modules():
    fake_torch = FakeTorch()

    diffusers = types.ModuleType("diffusers")
    diffusers.GGUFQuantizationConfig = lambda **kwargs: kwargs
    diffusers.FlowMatchEulerDiscreteScheduler = types.SimpleNamespace(
        from_pretrained=lambda *a, **k: object(),
        __call__=lambda *a, **k: object(),
    )

    class FakeScheduler:
        @staticmethod
        def from_pretrained(*args, **kwargs):
            return object()

    diffusers.FlowMatchEulerDiscreteScheduler = FakeScheduler

    class FakeTransformer:
        @staticmethod
        def from_single_file(path, **kwargs):
            return types.SimpleNamespace(source=path, **kwargs)

    class FakeVae:
        @staticmethod
        def from_single_file(path, **kwargs):
            return types.SimpleNamespace(source=path, **kwargs)

        @staticmethod
        def from_pretrained(*args, **kwargs):
            return object()

    diffusers.ZImageTransformer2DModel = FakeTransformer
    diffusers.AutoencoderKL = FakeVae
    diffusers.ZImagePipeline = FakePipeline
    diffusers.ZImageImg2ImgPipeline = FakePipeline

    transformers = types.ModuleType("transformers")

    class FakeTokenizer:
        @staticmethod
        def from_pretrained(*args, **kwargs):
            return object()

    class FakeTextEncoder:
        @staticmethod
        def from_pretrained(*args, **kwargs):
            return types.SimpleNamespace(eval=lambda: None)

    transformers.AutoTokenizer = FakeTokenizer
    transformers.AutoModel = FakeTextEncoder
    return fake_torch, diffusers, transformers


def test_diffusers_backend_load_generate_reference_cancel_unload(tmp_path: Path):
    FakePipeline.instances.clear()
    fake_torch, diffusers, transformers = _fake_modules()
    backend = DiffusersZImageBackend(
        {
            "device": "auto",
            "dtype": "auto",
            "base_model": "fake/base",
            "offload_to_cpu": False,
        },
        "q4_k_s",
        tmp_path / "models",
    )
    backend._import_runtime = lambda: (fake_torch, diffusers, transformers)  # type: ignore[method-assign]
    assert backend.is_loaded() is False
    backend.load()
    assert backend.is_loaded() is True
    status = backend.status()
    assert status["loaded"] is True and status["device"] == "cuda" and status["dtype"] == "bfloat16"
    assert len(FakePipeline.instances) == 2
    txt2img, img2img = FakePipeline.instances

    result = backend.generate(
        LocalGenerationRequest(prompt="a cat", width=512, height=384, steps=9, seed=7)
    )
    assert result.data.startswith(b"\x89PNG")
    assert (result.width, result.height) == (512, 384)
    assert result.seed == 7
    call = txt2img.calls[0]
    assert call["prompt"] == "a cat" and call["width"] == 512 and call["height"] == 384
    assert call["num_inference_steps"] == 9 and call["guidance_scale"] == 1.0
    assert fake_torch.generators[-1].seed == 7

    ref = tmp_path / "ref.png"
    ref.write_bytes(_png_bytes())
    backend.generate(
        LocalGenerationRequest(
            prompt="paint it",
            width=512,
            height=512,
            steps=8,
            seed=8,
            reference_image=ref,
            strength=0.55,
        )
    )
    ref_call = img2img.calls[0]
    assert ref_call["strength"] == pytest.approx(0.55)
    assert isinstance(ref_call["image"], Image.Image)

    cancel_event = threading.Event()
    cancel_event.set()
    with pytest.raises(RuntimeError, match="cancelled"):
        backend.generate(
            LocalGenerationRequest(prompt="x", width=512, height=512, steps=4, seed=1),
            cancel_event=cancel_event,
        )

    backend.unload()
    assert backend.is_loaded() is False
    backend.unload()  # idempotent


def test_remove_frozen_stub_modules_removes_av_stub_and_keeps_real_modules(monkeypatch):
    import sys

    from mydive.stt.compat import remove_frozen_stub_modules

    stub = types.ModuleType("av")
    stub.__file__ = ""
    stub.__spec__ = None
    stub.__loader__ = None
    stub.__path__ = []
    monkeypatch.setitem(sys.modules, "av", stub)
    real = types.ModuleType("demo_real_module")
    real.__file__ = "C:/demo/real.py"
    real.__spec__ = object()
    monkeypatch.setitem(sys.modules, "demo_real_module", real)
    removed = remove_frozen_stub_modules()
    assert "av" in removed and "av" not in sys.modules
    assert "demo_real_module" not in removed and "demo_real_module" in sys.modules


def test_import_runtime_removes_frozen_stubs_before_importing_torch(tmp_path: Path, monkeypatch):
    import sys

    import mydive.images.zimage_runtime as zr

    stub = types.ModuleType("av")
    stub.__file__ = ""
    stub.__spec__ = None
    stub.__loader__ = None
    stub.__path__ = []
    monkeypatch.setitem(sys.modules, "av", stub)
    monkeypatch.setattr(zr, "missing_runtime_modules", lambda: [])
    seen: list[tuple[str, bool]] = []

    def fake_import(name: str):
        seen.append((name, "av" in sys.modules))
        return types.SimpleNamespace(name=name)

    monkeypatch.setattr(zr.importlib, "import_module", fake_import)
    backend = zr.DiffusersZImageBackend({}, "q4_k_s", tmp_path / "models")
    backend._import_runtime()
    assert seen == [("torch", False), ("diffusers", False), ("transformers", False)]
    assert "av" not in sys.modules


def test_pyinstaller_spec_bundles_timeit_and_optional_runtime_stdlib():
    spec = Path(__file__).resolve().parents[1] / "packaging" / "mydive.spec"
    text = spec.read_text(encoding="utf-8")
    for name in (
        "timeit",
        "pickletools",
        "pstats",
        "cProfile",
        "filecmp",
        "doctest",
        "unittest",
        "decimal",
        "statistics",
    ):
        assert f'"{name}"' in text
    assert 'collect_submodules("mydive")' in text
    assert '"tqdm"' in text  # tqdm.contrib is imported dynamically by transformers
