"""Tests for modular image generation and the HTML overlay blocks."""

from __future__ import annotations

import base64
import hashlib
import io
import os
import shutil
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image

from mydive.config import Config
from mydive.images import ImageClient, ImageGenerationResult, create_image_client
from mydive.images import zimage_models as zm
from mydive.images.local_model import LocalGenerationRequest, LocalImageBackend
from mydive.images.zimage import ZImageClient, _normalize_dimension, _normalize_mode
from mydive.tools.base import ToolRegistry
from mydive.tools.imagegen import ImagegenTool
from mydive.tools.overlay import OverlayTool
from mydive.tools.settings import SettingsTool


def _png_bytes(width: int = 32, height: int = 24, color: str = "red") -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (width, height), color).save(buffer, format="PNG")
    return buffer.getvalue()


PNG_BYTES = _png_bytes()


class FakeLocalBackend(LocalImageBackend):
    name = "diffusers"

    def __init__(self, *, reference_ok: bool = True):
        self.reference_ok = reference_ok
        self.loaded = False
        self.load_calls: list[str] = []
        self.unload_calls: list[str] = []
        self.requests: list[LocalGenerationRequest] = []
        self.png = PNG_BYTES
        self.block_event: threading.Event | None = None
        self.entered = threading.Event()

    def capabilities(self):
        return {
            "text_to_image": True,
            "reference_image": self.reference_ok,
            "batch": True,
            "load_unload": True,
        }

    def dependency_status(self):
        return {"runtime": "diffusers", "available": True, "missing": [], "install_hint": ""}

    def ensure_dependencies(self):
        return None

    def load(self, cancel_event=None):
        self.load_calls.append("load")
        self.loaded = True

    def unload(self):
        self.unload_calls.append("unload")
        self.loaded = False

    def is_loaded(self):
        return self.loaded

    def status(self):
        return {
            "backend": self.name,
            "loaded": self.loaded,
            "device": "cuda",
            "dtype": "bfloat16",
        }

    def generate(self, request, cancel_event=None):
        self.requests.append(request)
        if self.block_event is not None:
            self.entered.set()
            self.block_event.wait(5)
        if cancel_event is not None and cancel_event.is_set():
            raise RuntimeError("Image generation cancelled.")
        return ImageGenerationResult(
            data=self.png,
            mime="image/png",
            prompt=request.prompt,
            width=32,
            height=24,
            seed=request.seed,
            provider="zimage",
            mode="loaded",
            meta={"backend": self.name},
        )


def _make_zimage(tmp_path: Path, monkeypatch, backend=None, **options) -> tuple[ZImageClient, FakeLocalBackend]:
    backend = backend or FakeLocalBackend()
    models = tmp_path / "models"
    models.mkdir(exist_ok=True)
    opts = {
        "_root": str(tmp_path),
        "models_dir": str(models),
        "model_profile": "q4_k_s",
        "width": 512,
        "height": 512,
        "steps": 9,
        "_backend": backend,
    }
    opts.update(options)
    monkeypatch.setattr("mydive.images.zimage.is_model_ready", lambda *a, **k: True)
    monkeypatch.setattr(
        "mydive.images.zimage.download_profile",
        lambda *a, **k: {"downloaded": 1, "total": 1, "state": "ready"},
    )
    return ZImageClient(opts), backend


# --- z-image model catalog / downloader ----------------------------------


def test_zimage_profiles_metadata_and_paths(tmp_path: Path):
    assert "q4_k_s" in zm.ZIMAGE_PROFILES
    assert {"q3_k_s", "q4_k_s", "q4_k_m"}.issubset(zm.ZIMAGE_PROFILES)
    names = {name for name, _label in zm.ZIMAGE_PROFILE_CHOICES}
    assert names == set(zm.ZIMAGE_PROFILES)
    paths = zm.component_paths(tmp_path / "models", "q4_k_s")
    assert set(paths) == {"diffusion", "llm", "vae"}
    assert paths["vae"].name == "ae.safetensors"
    assert zm.resolve_profile("") == zm.DEFAULT_ZIMAGE_PROFILE
    with pytest.raises(ValueError):
        zm.resolve_profile("does-not-exist")
    state = zm.get_download_state(tmp_path / "missing_models", "q4_k_s")
    assert state["state"] == "missing"
    assert state["total"] > 7_000_000_000
    assert len(state["components"]) == 3


def test_zimage_downloader_downloads_and_verifies(tmp_path: Path, monkeypatch):
    payloads = {"a": b"AAA", "b": b"BBBB"}
    profile = {
        "label": "test profile",
        "components": [
            {
                "key": "a",
                "filename": "a.bin",
                "url": "https://example.invalid/a",
                "size": 3,
                "sha256": hashlib.sha256(payloads["a"]).hexdigest(),
            },
            {
                "key": "b",
                "filename": "b.bin",
                "url": "https://example.invalid/b",
                "size": 4,
                "sha256": hashlib.sha256(payloads["b"]).hexdigest(),
            },
        ],
    }
    bad_profile = {
        "label": "bad checksum",
        "components": [
            {
                "key": "a",
                "filename": "bad.bin",
                "url": "https://example.invalid/a",
                "size": 3,
                "sha256": "0" * 64,
            }
        ],
    }
    monkeypatch.setitem(zm.ZIMAGE_PROFILES, "qtest", profile)
    monkeypatch.setitem(zm.ZIMAGE_PROFILES, "qbad", bad_profile)

    def fake_stream(url: str, part_path: Path, expected: int, on_progress: Any = None):
        key = url.rsplit("/", 1)[-1]
        part_path.parent.mkdir(parents=True, exist_ok=True)
        part_path.write_bytes(payloads[key])
        if on_progress is not None:
            on_progress(len(payloads[key]))

    monkeypatch.setattr(zm, "_stream_download", fake_stream)
    models = tmp_path / "models"
    initial = zm.get_download_state(models, "qtest")
    assert initial["state"] == "missing" and initial["total"] == 7
    started = zm.start_download(models, "qtest")
    assert started["state"] in {"downloading", "ready"}
    final = zm.download_profile(models, "qtest")
    assert final["state"] == "ready"
    assert (models / "a.bin").read_bytes() == b"AAA"
    assert (models / "b.bin").read_bytes() == b"BBBB"
    assert not list(models.glob("*.part"))
    assert zm.is_model_ready(models, "qtest")

    with pytest.raises(RuntimeError, match="Checksum mismatch"):
        zm.download_profile(models, "qbad")
    state = zm.get_download_state(models, "qbad")
    assert state["state"] == "error"
    assert "Checksum mismatch" in state["error"]


# --- z-image client modes / lifecycle / queue / capabilities ---------------


def test_zimage_helpers_normalize_mode_and_dimensions():
    assert _normalize_mode("") == "auto"
    assert _normalize_mode("one-off") == "one_off"
    assert _normalize_mode("loaded") == "loaded"
    assert _normalize_dimension(None, 1024, "width") == 1024
    assert _normalize_dimension(1000, 1024, "width") % 16 == 0
    assert _normalize_dimension(10, 1024, "width") == 64
    assert _normalize_dimension(99999, 1024, "width") == 4096
    with pytest.raises(ValueError):
        _normalize_mode("weird")


def test_zimage_one_off_loads_generates_and_unloads(tmp_path: Path, monkeypatch):
    client, backend = _make_zimage(tmp_path, monkeypatch)
    result = client.generate(
        "a cat on a mat", width=640, height=480, steps=8, seed=77, mode="one_off"
    )
    assert backend.load_calls == ["load"]
    assert backend.unload_calls == ["unload"]
    assert backend.is_loaded() is False
    request = backend.requests[0]
    assert request.prompt == "a cat on a mat"
    assert request.width == 640 and request.height == 480
    assert request.steps == 8 and request.seed == 77
    assert result.provider == "zimage"
    assert result.mode == "one_off"
    assert result.seed == 77
    assert result.data == PNG_BYTES
    assert result.meta["profile"] == "q4_k_s"
    assert result.meta["model_loaded"] is False


def test_zimage_loaded_mode_auto_reuse_status_and_unload(tmp_path: Path, monkeypatch):
    client, backend = _make_zimage(tmp_path, monkeypatch)
    initial = client.status()
    assert initial["loaded"] is False
    assert initial["runtime_available"] is True
    assert initial["capabilities"]["reference_image"] is True
    assert initial["capabilities"]["batch"] is True
    assert initial["queue_length"] == 0 and initial["busy"] is False

    first = client.generate("a cat", width=640, height=640, steps=9, seed=12, mode="loaded")
    assert first.mode == "loaded" and first.meta["model_loaded"] is True
    assert backend.load_calls == ["load"]
    status = client.status()
    assert status["loaded"] is True and status["device"] == "cuda"

    second = client.generate("a dog", mode="auto")
    assert second.mode == "loaded"
    assert backend.load_calls == ["load"]  # auto reused the loaded in-memory model

    message = client.unload_model()
    assert "unloaded" in message.lower() and backend.is_loaded() is False
    assert client.status()["loaded"] is False
    assert "not loaded" in client.unload_model().lower()
    # auto after unload behaves as one-off and leaves nothing loaded.
    third = client.generate("a bird", mode="auto")
    assert third.mode == "one_off" and backend.is_loaded() is False
    assert backend.unload_calls[-1] == "unload"


def test_zimage_reference_image_uses_img2img_request(tmp_path: Path, monkeypatch):
    client, backend = _make_zimage(tmp_path, monkeypatch)
    ref = tmp_path / "ref.png"
    ref.write_bytes(PNG_BYTES)
    result = client.generate(
        "oil painting style",
        reference_image="ref.png",
        strength=0.45,
        seed=5,
        mode="one_off",
    )
    request = backend.requests[0]
    assert request.reference_image == ref
    assert request.strength == pytest.approx(0.45)
    assert result.meta["reference_image"] is True
    assert result.meta["strength"] == pytest.approx(0.45)
    missing_dir = tmp_path / "missing"
    missing_dir.mkdir()
    missing, _backend = _make_zimage(missing_dir, monkeypatch)
    with pytest.raises(FileNotFoundError):
        missing.generate("x", reference_image="no-such.png", mode="loaded")
    unsupported_dir = tmp_path / "unsupported"
    unsupported_dir.mkdir()
    unsupported, _ = _make_zimage(
        unsupported_dir, monkeypatch, backend=FakeLocalBackend(reference_ok=False)
    )
    with pytest.raises(ValueError, match="reference_image"):
        unsupported.generate("x", reference_image=str(ref), mode="loaded")
    with pytest.raises(ValueError):
        client.generate("x", reference_image=str(ref), strength=1.5, mode="loaded")


def test_zimage_queue_serializes_and_reports_queue_length(tmp_path: Path, monkeypatch):
    backend = FakeLocalBackend()
    backend.block_event = threading.Event()
    client, _ = _make_zimage(tmp_path, monkeypatch, backend=backend)
    results: list[Any] = []

    def run(prompt: str) -> None:
        results.append(client.generate(prompt, mode="loaded"))

    first = threading.Thread(target=run, args=("first",))
    first.start()
    assert backend.entered.wait(3)
    second = threading.Thread(target=run, args=("second",))
    second.start()
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline and client.status()["queue_length"] < 1:
        time.sleep(0.02)
    status = client.status()
    assert status["busy"] is True and status["queue_length"] == 1
    assert [r.prompt for r in backend.requests] == ["first"]
    backend.block_event.set()
    first.join(3)
    second.join(3)
    assert [r.prompt for r in backend.requests] == ["first", "second"]
    assert len(results) == 2
    assert client.status()["queue_length"] == 0 and client.status()["busy"] is False


def test_zimage_missing_runtime_fails_fast_without_server_timeout(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(
        "mydive.images.zimage_runtime.missing_runtime_modules",
        lambda: ["torch", "diffusers"],
    )
    client = ZImageClient({"_root": str(tmp_path), "models_dir": str(tmp_path / "models")})
    status = client.status()
    assert status["runtime"] == "diffusers"
    assert status["runtime_available"] is False
    assert status["runtime_missing"] == ["torch", "diffusers"]
    started = time.monotonic()
    with pytest.raises(RuntimeError, match="torch"):
        client.load_model()
    assert time.monotonic() - started < 2.0


def test_zimage_default_512_and_max_pixels_aspect_budget(tmp_path: Path, monkeypatch):
    from mydive.images.base import clamp_pixels

    assert clamp_pixels(1024, 512, 262144) == (724, 362)
    assert clamp_pixels(512, 512, 262144) == (512, 512)
    assert clamp_pixels(4096, 4096, 0) == (4096, 4096)

    client, backend = _make_zimage(
        tmp_path, monkeypatch, width=512, height=512, max_pixels=262144
    )
    client.generate("default size", mode="one_off")
    request = backend.requests[-1]
    assert (request.width, request.height) == (512, 512)
    client.generate("wide", width=1024, height=512, mode="one_off")
    request = backend.requests[-1]
    assert request.width % 16 == 0 and request.height % 16 == 0
    assert request.width * request.height <= 262144
    assert abs(request.width / request.height - 2.0) < 0.1
    client.generate("tall", width=512, height=1024, mode="one_off")
    request = backend.requests[-1]
    assert request.width * request.height <= 262144 and request.height > request.width


def test_limit_image_data_downscales_to_pixel_budget():
    from mydive.images.base import limit_image_data

    big = _png_bytes(1024, 512)
    data, mime, w, h, original = limit_image_data(big, "image/png", 262144)
    assert original == (1024, 512)
    assert mime == "image/png"
    assert w * h <= 262144
    assert abs(w / h - 2.0) < 0.02
    with Image.open(io.BytesIO(data)) as image:
        assert image.size == (w, h)
    unchanged, mime2, w2, h2, original2 = limit_image_data(PNG_BYTES, "image/png", 262144)
    assert unchanged == PNG_BYTES and original2 is None and w2 == 32 and h2 == 24


def test_imagegen_tool_downscales_oversized_cloud_result(tmp_path: Path):
    class BigClient(_FakeImageClient):
        def generate(self, prompt, **kwargs):
            self.calls.append(("generate", {"prompt": prompt, **kwargs}))
            return ImageGenerationResult(
                data=_png_bytes(1024, 512),
                mime="image/png",
                prompt=prompt,
                width=1024,
                height=512,
                seed=5,
                provider="fake",
                mode="cloud",
                meta={"model": "fake-model"},
            )

    cfg = Config({"images": {"max_pixels": 262144, "active": "zimage"}}, tmp_path)
    tool = ImagegenTool(
        {
            "_root": str(tmp_path),
            "_cfg": cfg,
            "_client_factory": lambda name: BigClient(),
            "_overlay": _FakeOverlay(),
        }
    )
    result = tool.run(action="generate", prompt="wide banner", show=False)
    assert not result.is_error
    assert "Resolution budget:" in result.text and "downscaled from 1024x512" in result.text
    saved_line = next(line for line in result.text.splitlines() if line.startswith("Saved:"))
    path = Path(saved_line.split("Saved:", 1)[1].strip())
    with Image.open(path) as image:
        assert image.width * image.height <= 262144
        assert abs(image.width / image.height - 2.0) < 0.05


# --- openrouter provider ---------------------------------------------------


def test_openrouter_image_generation_payload_and_decode(monkeypatch):
    import httpx

    from mydive.images.openrouter import OpenRouterImageClient

    monkeypatch.setenv("MYDIVE_TEST_OPENROUTER_KEY", "secret-key")
    monkeypatch.delenv("MYDIVE_MISSING_KEY", raising=False)
    recorded: dict[str, Any] = {}

    class FakeResponse:
        status_code = 200
        text = ""
        headers = {"X-Generation-Id": "gen-1", "X-Provider-Name": "provider-x"}

        def json(self):
            return {
                "data": [
                    {
                        "b64_json": base64.b64encode(PNG_BYTES).decode("ascii"),
                        "media_type": "image/png",
                    }
                ],
                "usage": {"cost": 0.01},
            }

    class FakeClient:
        def __init__(self, **kwargs):
            recorded["client_kwargs"] = kwargs

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def post(self, url, headers=None, json=None):
            recorded["post"] = (url, dict(headers or {}), dict(json or {}))
            return FakeResponse()

    monkeypatch.setattr(httpx, "Client", FakeClient)
    client = OpenRouterImageClient(
        {
            "base_url": "https://example.test/api/v1/",
            "model": "test/model-image",
            "api_key_env": "MYDIVE_TEST_OPENROUTER_KEY",
            "timeout_s": 30,
        }
    )
    result = client.generate("a red fox", width=512, height=512, seed=4)
    assert result.provider == "openrouter"
    assert result.mode == "cloud"
    assert result.data == PNG_BYTES
    assert result.width == 32 and result.height == 24
    assert result.meta["generation_id"] == "gen-1"
    url, headers, payload = recorded["post"]
    assert url == "https://example.test/api/v1/images"
    assert headers["Authorization"] == "Bearer secret-key"
    assert payload["model"] == "test/model-image"
    assert payload["prompt"] == "a red fox"
    assert payload["size"] == "512x512"
    assert payload["seed"] == 4
    assert payload["response_format"] == "b64_json"
    status = client.status()
    assert status["cloud"] is True and status["api_key_set"] is True
    assert "no local model" in client.load_model().lower()
    assert "no local model" in client.unload_model().lower()

    missing = OpenRouterImageClient(
        {"model": "m", "api_key_env": "MYDIVE_MISSING_KEY"}
    )
    with pytest.raises(Exception):
        missing.generate("x")


def test_openrouter_recraft_default_uses_aspect_ratio_and_omits_unsupported(monkeypatch):
    import httpx

    from mydive.images.openrouter import OpenRouterImageClient, _nearest_aspect_ratio

    assert _nearest_aspect_ratio(1024, 1024, {"values": ["1:1", "16:9"]}) == "1:1"
    assert _nearest_aspect_ratio(1280, 720, {"values": ["1:1", "16:9", "4:3"]}) == "16:9"
    assert _nearest_aspect_ratio(1000, 1000, {"type": "enum"}) == ""

    monkeypatch.setenv("MYDIVE_TEST_OPENROUTER_KEY", "secret-key")
    recorded: dict[str, Any] = {}

    class CapResponse:
        status_code = 200

        def json(self):
            return {
                "data": [
                    {
                        "id": "recraft/recraft-v4.1-flash-v2",
                        "supported_parameters": {
                            "aspect_ratio": {
                                "type": "enum",
                                "values": ["1:1", "2:1", "4:3", "16:9", "9:16"],
                            },
                            "n": {"type": "range", "min": 1, "max": 6},
                        },
                    }
                ]
            }

    class ImageResponse:
        status_code = 200
        text = ""
        headers = {}

        def json(self):
            return {
                "data": [
                    {
                        "b64_json": base64.b64encode(PNG_BYTES).decode("ascii"),
                        "media_type": "image/png",
                    }
                ]
            }

    class FakeClient:
        def __init__(self, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, url, headers=None, timeout=None):
            recorded["get_url"] = url
            return CapResponse()

        def post(self, url, headers=None, json=None):
            recorded["post"] = (url, dict(headers or {}), dict(json or {}))
            return ImageResponse()

    monkeypatch.setattr(httpx, "Client", FakeClient)
    client = OpenRouterImageClient(
        {
            "base_url": "https://example.test/api/v1",
            "model": "recraft/recraft-v4.1-flash-v2",
            "api_key_env": "MYDIVE_TEST_OPENROUTER_KEY",
        }
    )
    client.generate("poster", width=1280, height=720, seed=7)
    assert recorded["get_url"].endswith("/images/models")
    _url, _headers, payload = recorded["post"]
    assert payload["model"] == "recraft/recraft-v4.1-flash-v2"
    assert payload["aspect_ratio"] == "16:9"
    assert "size" not in payload and "seed" not in payload


# --- imagegen tool / factory ----------------------------------------------


def test_create_image_client_selects_provider(tmp_path: Path):
    cfg = Config(
        {
            "images": {
                "active": "openrouter",
                "output_dir": "custom/out",
                "openrouter": {"model": "foo/bar", "base_url": "https://x"},
                "zimage": {"model_profile": "q3_k_s", "models_dir": "m", "device": "cpu"},
            }
        },
        tmp_path,
    )
    client = create_image_client(cfg)
    assert isinstance(client, ImageClient)
    assert client.name == "openrouter"
    assert client.model == "foo/bar"
    z = create_image_client(cfg, "zimage")
    assert isinstance(z, ZImageClient)
    assert z.model_profile == "q3_k_s"


class _FakeImageClient(ImageClient):
    name = "fake"

    def __init__(self, *, reference_ok: bool = True):
        super().__init__({})
        self.reference_ok = reference_ok
        self.calls: list[tuple[str, Any]] = []

    def capabilities(self):
        return {
            "text_to_image": True,
            "reference_image": self.reference_ok,
            "batch": True,
            "load_unload": True,
        }

    def generate(
        self,
        prompt,
        *,
        width=None,
        height=None,
        steps=None,
        seed=None,
        negative_prompt="",
        mode="auto",
        reference_image=None,
        strength=None,
    ):
        self.calls.append(
            (
                "generate",
                {
                    "prompt": prompt,
                    "width": width,
                    "height": height,
                    "steps": steps,
                    "seed": seed,
                    "mode": mode,
                    "reference_image": reference_image,
                    "strength": strength,
                },
            )
        )
        return ImageGenerationResult(
            data=PNG_BYTES,
            mime="image/png",
            prompt=prompt,
            width=32,
            height=24,
            seed=seed if seed is not None else 99,
            provider="fake",
            mode=mode,
            meta={"model": "fake-model"},
        )

    def load_model(self):
        self.calls.append(("load", None))
        return "fake loaded"

    def unload_model(self):
        self.calls.append(("unload", None))
        return "fake unloaded"

    def download_model(self):
        self.calls.append(("download", None))
        return "fake downloaded"

    def status(self):
        return {"provider": "fake", "loaded": False, "capabilities": self.capabilities()}


class _FakeOverlay:
    def __init__(self):
        self.shows: list[dict[str, Any]] = []

    def show(self, **kwargs):
        self.shows.append(kwargs)
        return {
            "id": kwargs.get("block_id"),
            "name": "Картинка",
            "x": 10,
            "y": 20,
            "width": 300,
            "height": 200,
            "visible": True,
        }


def test_imagegen_tool_saves_shows_and_routes_actions(tmp_path: Path):
    fake = _FakeImageClient()
    overlay = _FakeOverlay()
    tool = ImagegenTool(
        {
            "_root": str(tmp_path),
            "_client_factory": lambda name: fake,
            "_overlay": overlay,
        }
    )
    result = tool.run(
        action="generate",
        prompt="a lighthouse at sunset",
        width=512,
        height=512,
        steps=8,
        seed=42,
        mode="one_off",
    )
    assert not result.is_error
    assert "Image generated successfully." in result.text
    assert "Saved:" in result.text
    assert "Provider: fake" in result.text
    assert "mode=one_off" in result.text
    assert fake.calls[0][0] == "generate"
    assert fake.calls[0][1]["mode"] == "one_off"
    assert overlay.shows and overlay.shows[0]["kind"] == "image"
    saved_path = Path(overlay.shows[0]["image_path"])
    assert saved_path.is_file() and saved_path.read_bytes() == PNG_BYTES
    assert saved_path.parent == tmp_path / "artifacts" / "images"
    assert overlay.shows[0]["block_id"] == "image-1"

    no_show = tool.run(
        action="generate", prompt="x", output_path=str(tmp_path / "out" / "custom.png"), show=False
    )
    assert (tmp_path / "out" / "custom.png").is_file()
    assert "not shown" in no_show.text.lower()
    assert len(overlay.shows) == 1

    ref = tmp_path / "ref.png"
    ref.write_bytes(PNG_BYTES)
    with_ref = tool.run(
        action="generate",
        prompt="watercolor",
        reference_image=str(ref),
        strength=0.5,
        show=False,
    )
    assert not with_ref.is_error
    assert fake.calls[-1][1]["reference_image"] == str(ref)
    assert fake.calls[-1][1]["strength"] == 0.5

    batch = tool.run(
        action="batch",
        prompts=["first", "second"],
        output_path=str(tmp_path / "batch"),
        show=False,
    )
    assert not batch.is_error
    assert "2 requested, 2 succeeded, 0 failed" in batch.text
    saved_batch = sorted((tmp_path / "batch").glob("*.png"))
    assert len(saved_batch) == 2
    assert len([call for call in fake.calls if call[0] == "generate"]) == 5

    unsupported = _FakeImageClient(reference_ok=False)
    unsupported_tool = ImagegenTool(
        {
            "_root": str(tmp_path),
            "_client_factory": lambda name: unsupported,
            "_overlay": overlay,
        }
    )
    with pytest.raises(ValueError, match="reference_image"):
        unsupported_tool.run(
            action="generate", prompt="x", reference_image=str(ref), show=False
        )
    assert unsupported.calls == []

    assert "fake loaded" in tool.run(action="load").text
    assert "fake unloaded" in tool.run(action="unload").text
    assert "fake downloaded" in tool.run(action="download").text
    status = tool.run(action="status").text
    assert '"provider": "fake"' in status and '"capabilities"' in status
    assert ("load", None) in fake.calls


def test_build_default_registry_attaches_overlay_and_imagegen(tmp_path: Path):
    from mydive.tools import build_default_registry

    cfg = Config(
        {
            "images": {"active": "zimage"},
            "tools": {"disabled": ["browser", "opencode", "shell", "screenshot", "screenshot_area", "mouse", "keyboard", "windows", "system", "input_queue", "automations"]},
        },
        tmp_path,
    )
    marker = object()
    registry = build_default_registry(cfg, overlay=marker)
    names = registry.names()
    assert "imagegen" in names and "overlay" in names
    assert registry.get("overlay")._overlay is marker
    assert registry.get("imagegen")._overlay is marker
    assert registry.get("imagegen")._cfg is cfg
    result = registry.execute("overlay", {"action": "list"})
    assert result.is_error  # marker is not a real OverlayManager


# --- overlay manager / tool ------------------------------------------------


@pytest.fixture(scope="module")
def qapp():
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    return app


def test_overlay_blocks_multiple_move_resize_hide_clear(qapp, tmp_path: Path):
    from mydive.desktop.overlay import OverlayManager

    image_path = tmp_path / "pic.png"
    image_path.write_bytes(PNG_BYTES)
    events: list[str] = []
    manager = OverlayManager(root=tmp_path, on_change=events.append)
    try:
        first = manager.show(
            kind="text",
            html='<b>Выбор:</b><ol><li><span style="color:#e74c3c">Красный</span></li><li>Синий</li></ol>',
            x=100,
            y=120,
            width=400,
            height=240,
            background="#222222",
            opacity=0.8,
        )
        qapp.processEvents()
        assert first["id"] == "text-1"
        assert first["kind"] == "text" and first["name"] == "Текст"
        assert (first["x"], first["y"], first["width"], first["height"]) == (100, 120, 400, 240)
        window = manager._blocks["text-1"]
        assert window.isVisible()
        assert "Выбор" in window._view.toPlainText()
        assert not window.grab().isNull()

        second = manager.show(kind="text", text="Подсказка\nвторая строка", x=50, y=60, width=300, height=120)
        qapp.processEvents()
        assert second["id"] == "text-2"
        image = manager.show(
            kind="image",
            block_id="image-1",
            image_path=str(image_path),
            x=600,
            y=100,
            width=300,
            height=240,
        )
        qapp.processEvents()
        assert image["id"] == "image-1" and image["kind"] == "image" and image["name"] == "Картинка"
        assert image["has_image"] is True and image["image_path"] == str(image_path.resolve())
        assert manager._blocks["image-1"]._source_image is not None

        listed = {item["id"]: item for item in manager.list_blocks()}
        assert set(listed) == {"text-1", "text-2", "image-1"}
        assert listed["text-1"]["visible"] and listed["image-1"]["visible"]

        # Simulate the user dragging/resizing a block with the mouse: live geometry is read back.
        handled = manager._blocks["text-1"]
        handled.move(150, 170)
        handled.resize(333, 222)
        qapp.processEvents()
        refreshed = manager.get(block_id="text-1")
        assert (refreshed["x"], refreshed["y"], refreshed["width"], refreshed["height"]) == (150, 170, 333, 222)
        assert "<b>Выбор:</b>" in refreshed["html"]

        # Updating content without geometry preserves the user-moved geometry.
        updated = manager.show(block_id="text-1", html="<i>Новый текст</i>")
        qapp.processEvents()
        assert (updated["x"], updated["y"], updated["width"], updated["height"]) == (150, 170, 333, 222)
        assert manager.get(block_id="text-1")["html"] == "<i>Новый текст</i>"

        hidden = manager.hide(kind="image")
        assert hidden == {"hidden": 1, "ids": ["image-1"]}
        assert not manager._blocks["image-1"].isVisible()
        assert manager.list_blocks(kind="text") and len(manager.list_blocks()) == 3
        assert manager.show(block_id="image-1")["visible"] is True

        updated_geo = manager.update(block_id="text-2", x=10, y=20, width=280, height=140)
        assert (updated_geo["x"], updated_geo["y"], updated_geo["width"], updated_geo["height"]) == (10, 20, 280, 140)

        removed = manager.clear(kind="text")
        assert set(removed["ids"]) == {"text-1", "text-2"}
        assert [b["id"] for b in manager.list_blocks()] == ["image-1"]
        qapp.processEvents()
        assert manager.clear() == {"removed": 1, "ids": ["image-1"]}
        assert manager.list_blocks() == []
        assert any("show text-1" in line for line in events)
    finally:
        manager.close_all()


def test_overlay_tool_operations_and_missing_manager(qapp, tmp_path: Path):
    from mydive.desktop.overlay import OverlayManager

    manager = OverlayManager(root=tmp_path)
    try:
        tool = OverlayTool({"_overlay": manager})
        shown = tool.run(action="show", kind="text", html="<b>Вариант 1</b>", x=20, y=30, width=320, height=180)
        assert not shown.is_error
        assert '"id": "text-1"' in shown.text
        assert '"name": "Текст"' in shown.text
        image = tmp_path / "img.png"
        image.write_bytes(PNG_BYTES)
        shown_img = tool.run(action="show", kind="image", image_path=str(image), id="pic", width=200, height=150)
        assert '"id": "pic"' in shown_img.text and '"kind": "image"' in shown_img.text
        listing = tool.run(action="list")
        assert '"text-1"' in listing.text and '"pic"' in listing.text
        got = tool.run(action="get", id="pic")
        assert '"image_path"' in got.text and "img.png" in got.text
        updated = tool.run(action="update", id="text-1", html="<span style=\"color:#00ff00\">OK</span>")
        assert not updated.is_error
        hidden = tool.run(action="hide", kind="image")
        assert '"hidden": 1' in hidden.text
        cleared = tool.run(action="clear", id="text-1")
        assert '"removed": 1' in cleared.text
        qapp.processEvents()
    finally:
        manager.close_all()
    assert OverlayTool({}).run(action="list").is_error


def test_overlay_scroll_auto_optional_and_image_fits(qapp, tmp_path: Path):
    from PySide6.QtCore import QPoint, QPointF, Qt
    from PySide6.QtGui import QWheelEvent
    from PySide6.QtTest import QTest

    from mydive.desktop.overlay import OverlayManager

    manager = OverlayManager(root=tmp_path)
    try:
        long_html = "<p>" + ("Очень длинный текст для проверки прокрутки. " * 40) + "</p>"
        info = manager.show(kind="text", html=long_html, x=50, y=50, width=300, height=140)
        qapp.processEvents()
        window = manager._blocks[info["id"]]
        assert info["scroll_mode"] == "auto" and info["scrollable"] is True
        assert window._view.verticalScrollBarPolicy() == Qt.ScrollBarPolicy.ScrollBarAsNeeded
        assert window._view.verticalScrollBar().maximum() > 0
        viewport = window._view.viewport()
        assert viewport.cursor().shape() == Qt.CursorShape.SizeAllCursor
        wheel = QWheelEvent(
            QPointF(60, 60),
            QPointF(60, 60),
            QPoint(0, 0),
            QPoint(0, -120),
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
            Qt.ScrollPhase.NoScrollPhase,
            False,
        )
        qapp.sendEvent(viewport, wheel)
        qapp.processEvents()
        assert window._view.verticalScrollBar().value() > 0

        # Dragging on the content viewport still moves the block.
        old_geo = window.geometry().getRect()
        QTest.mousePress(viewport, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, QPoint(100, 50))
        QTest.mouseMove(viewport, QPoint(140, 80))
        QTest.mouseRelease(viewport, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, QPoint(140, 80))
        qapp.processEvents()
        new_geo = window.geometry().getRect()
        assert new_geo[:2] == (old_geo[0] + 40, old_geo[1] + 30)
        assert new_geo[2:] == old_geo[2:]

        # scroll='never' hides the scrollbar and ignores wheel scrolling.
        manager.show(block_id=info["id"], scroll="never")
        qapp.processEvents()
        bar = window._view.verticalScrollBar()
        bar.setValue(0)
        assert window._view.verticalScrollBarPolicy() == Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        assert window._view._scroll_enabled is False and window.is_scrollable() is False
        qapp.sendEvent(viewport, wheel)
        qapp.processEvents()
        assert bar.value() == 0

        # A single-image block never scrolls and scales with the block size.
        image = tmp_path / "pic.png"
        Image.new("RGB", (400, 200), "red").save(image)
        image_info = manager.show(
            kind="image", image_path=str(image), width=300, height=200, scroll="always"
        )
        qapp.processEvents()
        img_window = manager._blocks[image_info["id"]]
        assert image_info["scroll_mode"] == "always"
        assert image_info["scrollable"] is False
        assert img_window._view.verticalScrollBarPolicy() == Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        assert img_window._view._scroll_enabled is False
        # Short text with auto scroll does not show a scrollbar (not scrollable).
        short = manager.show(kind="text", text="Коротко", width=300, height=140)
        qapp.processEvents()
        assert short["scroll_mode"] == "auto" and short["scrollable"] is False
        # Forced always keeps the scrollbar policy on for HTML content.
        forced = manager.show(kind="text", text="Коротко", width=300, height=140, scroll="always")
        qapp.processEvents()
        forced_window = manager._blocks[forced["id"]]
        assert forced_window._view.verticalScrollBarPolicy() == Qt.ScrollBarPolicy.ScrollBarAlwaysOn
    finally:
        manager.close_all()


def test_overlay_optional_header_and_minimum_80x80(qapp, tmp_path: Path):
    from mydive.desktop.overlay import (
        FRAME_MARGIN,
        HEADER_HEIGHT,
        MIN_HEIGHT,
        MIN_WIDTH,
        OverlayManager,
    )

    assert MIN_WIDTH == 80 and MIN_HEIGHT == 80
    manager = OverlayManager(root=tmp_path)
    try:
        info = manager.show(
            kind="text", text="Без заголовка", x=10, y=10, width=400, height=200, header=False
        )
        qapp.processEvents()
        assert info["header"] is False and info["name"] == "Текст"
        window = manager._blocks[info["id"]]
        assert window.show_header() is False
        assert window._view.geometry().y() == FRAME_MARGIN
        updated = manager.update(block_id=info["id"], header=True)
        qapp.processEvents()
        assert updated["header"] is True
        assert window.show_header() is True
        assert window._view.geometry().y() == HEADER_HEIGHT
        small = manager.show(
            kind="text", text="tiny", x=0, y=0, width=20, height=20, header=False
        )
        qapp.processEvents()
        assert small["width"] == 80 and small["height"] == 80
        assert small["header"] is False
        tiny_window = manager._blocks[small["id"]]
        assert tiny_window.minimumWidth() == 80 and tiny_window.minimumHeight() == 80
        # Image-only block without header uses the full block height and still scales to fit.
        image_path = tmp_path / "pic.png"
        Image.new("RGB", (400, 200), "red").save(image_path)
        image = manager.show(
            kind="image", image_path=str(image_path), width=80, height=80, header=False
        )
        qapp.processEvents()
        assert image["header"] is False and image["scrollable"] is False
        img_window = manager._blocks[image["id"]]
        assert img_window._view.geometry().y() == FRAME_MARGIN
        assert img_window._view.geometry().height() == 80 - 2 * FRAME_MARGIN
        # Header height is consistently excluded from content on a normal block.
        headed = manager.show(kind="text", text="headed", width=300, height=200)
        qapp.processEvents()
        headed_window = manager._blocks[headed["id"]]
        assert headed_window._view.geometry().y() == HEADER_HEIGHT
        assert headed_window._view.geometry().height() == 200 - HEADER_HEIGHT - FRAME_MARGIN
        # Border can be turned off for edge-to-edge content.
        borderless = manager.show(
            kind="text", text="borderless", width=300, height=200, header=False, border=False
        )
        qapp.processEvents()
        assert borderless["border"] is False
        borderless_window = manager._blocks[borderless["id"]]
        assert borderless_window._view.geometry().getRect() == (0, 0, 300, 200)
        borderless_head = manager.update(block_id=borderless["id"], header=True)
        qapp.processEvents()
        assert borderless_head["header"] is True and borderless_head["border"] is False
        assert borderless_window._view.geometry().getRect() == (0, HEADER_HEIGHT, 300, 200 - HEADER_HEIGHT)
    finally:
        manager.close_all()


def test_overlay_mouse_drag_and_resize(qapp, tmp_path: Path):
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest

    from mydive.desktop.overlay import OverlayManager

    manager = OverlayManager(root=tmp_path)
    try:
        manager.show(kind="text", text="drag me", x=100, y=100, width=300, height=200)
        qapp.processEvents()
        window = manager._blocks["text-1"]
        QTest.mousePress(
            window, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, QPoint(150, 120)
        )
        QTest.mouseMove(window, QPoint(200, 160))
        QTest.mouseRelease(
            window, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, QPoint(200, 160)
        )
        qapp.processEvents()
        assert window.geometry().getRect() == (150, 140, 300, 200)
        grip_start = QPoint(window.width() - 3, window.height() - 3)
        grip_end = QPoint(window.width() + 40, window.height() + 30)
        QTest.mousePress(window, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, grip_start)
        QTest.mouseMove(window, grip_end)
        QTest.mouseRelease(window, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, grip_end)
        qapp.processEvents()
        assert window.geometry().getRect() == (150, 140, 343, 233)
        assert manager.get(block_id="text-1")["width"] == 343
    finally:
        manager.close_all()


def test_overlay_manager_thread_dispatch(qapp, tmp_path: Path):
    from mydive.desktop.overlay import OverlayManager

    manager = OverlayManager(root=tmp_path)
    holder: dict[str, Any] = {}

    def worker():
        try:
            shown = manager.show(kind="text", text="from thread", x=5, y=6, width=250, height=100)
            holder["shown"] = shown
            holder["listed"] = manager.list_blocks()
            holder["hidden"] = manager.hide(kind="text")
        except BaseException as exc:  # noqa: BLE001
            holder["error"] = exc

    thread = threading.Thread(target=worker, daemon=True)
    thread.start()
    deadline = time.monotonic() + 5.0
    while thread.is_alive() and time.monotonic() < deadline:
        qapp.processEvents()
        time.sleep(0.005)
    qapp.processEvents()
    assert not thread.is_alive(), "cross-thread overlay call timed out"
    assert "error" not in holder
    assert holder["shown"]["id"] == "text-1"
    assert holder["listed"][0]["visible"] is True
    assert holder["hidden"]["hidden"] == 1
    manager.close_all()


# --- settings tool / dialog ------------------------------------------------


def test_settings_tool_images_paths(tmp_path: Path):
    source = Path(__file__).resolve().parents[1] / "config.toml"
    default_cfg = Config.load(source)
    assert default_cfg.get("images.openrouter.model") == "recraft/recraft-v4.1-flash-v2"
    assert default_cfg.get("images.max_pixels") == 262144
    assert default_cfg.get("images.zimage.models_dir") == "models"
    assert default_cfg.get("images.zimage.device") == "auto"
    assert default_cfg.get("images.zimage.dtype") == "auto"
    assert default_cfg.get("images.zimage.width") == 512
    assert default_cfg.get("images.zimage.height") == 512
    config_path = tmp_path / "config.toml"
    config_path.write_text(source.read_text(encoding="utf-8"), encoding="utf-8")
    tool = SettingsTool({"_root": str(tmp_path), "_config_path": str(config_path)})
    result = tool.run(
        action="set",
        changes={
            "images.active": "openrouter",
            "images.max_pixels": 1048576,
            "images.zimage.model_profile": "q4_k_m",
            "images.zimage.models_dir": "custom/models",
            "images.zimage.device": "cpu",
            "images.zimage.dtype": "float32",
            "images.zimage.strength": 0.4,
            "images.openrouter.model": "google/gemini-3-pro-image",
            "images.zimage.steps": 12,
        },
    )
    assert not result.is_error
    cfg = Config.load(config_path)
    assert cfg.get("images.active") == "openrouter"
    assert cfg.get("images.max_pixels") == 1048576
    assert cfg.get("images.zimage.model_profile") == "q4_k_m"
    assert cfg.get("images.zimage.models_dir") == "custom/models"
    assert cfg.get("images.zimage.device") == "cpu"
    assert cfg.get("images.zimage.dtype") == "float32"
    assert cfg.get("images.zimage.strength") == pytest.approx(0.4)
    assert cfg.get("images.openrouter.model") == "google/gemini-3-pro-image"
    assert cfg.get("images.zimage.steps") == 12
    summary = tool.run(action="get").text
    assert "openrouter.model" in summary and "zimage.model_profile" in summary
    with pytest.raises(ValueError):
        tool.run(action="set", path="images.zimage.model_profile", value="nope")
    with pytest.raises(ValueError):
        tool.run(action="set", path="images.active", value="unknown")
    with pytest.raises(ValueError):
        tool.run(action="set", path="images.zimage.dtype", value="int4")
    tool.run(action="set", path="images.zimage.device", value="auto")
    assert Config.load(config_path).get("images.zimage.device") == "auto"
    tool.run(action="set", changes={"images.enabled": False})
    assert Config.load(config_path).get("images.enabled") is False
    assert '"enabled": false' in tool.run(action="get").text
    tool.run(action="set", changes={"images.enabled": True})
    assert Config.load(config_path).get("images.enabled") is True


def test_images_disabled_hides_tool_and_prompt(tmp_path: Path):
    from mydive.agent import default_system_prompt
    from mydive.tools import build_default_registry

    enabled_prompt = default_system_prompt(True)
    disabled_prompt = default_system_prompt(False)
    assert "`imagegen`: create/save images" in enabled_prompt
    assert "`imagegen`: create/save images" not in disabled_prompt
    assert "Image generation is disabled" in disabled_prompt
    assert "не пытаться" not in disabled_prompt  # prompt stays English; model replies in user's language

    cfg = Config(
        {
            "images": {"enabled": False, "active": "zimage"},
            "tools": {
                "disabled": [
                    "browser",
                    "opencode",
                    "shell",
                    "screenshot",
                    "screenshot_area",
                    "mouse",
                    "keyboard",
                    "windows",
                    "system",
                    "input_queue",
                    "automations",
                ]
            },
        },
        tmp_path,
    )
    registry = build_default_registry(cfg, overlay=object())
    names = registry.names()
    assert "imagegen" not in names
    assert "overlay" in names

    fake = _FakeImageClient()
    tool = ImagegenTool(
        {
            "_cfg": cfg,
            "_root": str(tmp_path),
            "_client_factory": lambda name: fake,
            "_overlay": _FakeOverlay(),
        }
    )
    result = tool.run(action="generate", prompt="a cat")
    assert result.is_error
    assert "disabled" in result.text.lower()
    assert "settings" in result.text.lower()
    assert fake.calls == []
    assert tool.run(action="status").is_error


def test_settings_dialog_images_disabled_skips_validation(qapp, tmp_path: Path, monkeypatch):
    source = Path(__file__).resolve().parents[1] / "config.toml"
    config_path = tmp_path / "config.toml"
    shutil.copy(source, config_path)
    monkeypatch.setattr("mydive.desktop.settings_dialog.is_autostart_enabled", lambda: False)
    monkeypatch.setattr(
        "mydive.desktop.settings_dialog.set_autostart",
        lambda enabled, config_path=None: None,
    )
    from mydive.desktop.settings_dialog import SettingsDialog

    dialog = SettingsDialog(Config.load(config_path), config_path)
    try:
        assert dialog._images_enabled.isChecked() is True
        dialog._images_enabled.setChecked(False)
        zpage = dialog._images_pages["zimage"]
        zpage["models_dir"].setCurrentText("")
        updates, _env = dialog._collect()
        assert updates["images"]["enabled"] is False
        assert dialog._validate(updates) is None
        dialog.accept()
        assert Config.load(config_path).get("images.enabled") is False
    finally:
        dialog.close()


def test_settings_dialog_images_tab(qapp, tmp_path: Path, monkeypatch):
    source = Path(__file__).resolve().parents[1] / "config.toml"
    config_path = tmp_path / "config.toml"
    shutil.copy(source, config_path)
    monkeypatch.setattr("mydive.desktop.settings_dialog.is_autostart_enabled", lambda: False)
    monkeypatch.setattr(
        "mydive.desktop.settings_dialog.set_autostart",
        lambda enabled, config_path=None: None,
    )
    from mydive.desktop.settings_dialog import SettingsDialog

    dialog = SettingsDialog(Config.load(config_path), config_path)
    try:
        assert dialog._images_combo.findData("zimage") >= 0
        assert dialog._images_combo.findData("openrouter") >= 0
        dialog._images_combo.setCurrentIndex(dialog._images_combo.findData("openrouter"))
        dialog._images_pages["openrouter"]["model"].setCurrentText("openai/gpt-image-2")
        dialog._images_pages["openrouter"]["base_url"].setCurrentText("https://openrouter.ai/api/v1")
        updates, env_updates = dialog._collect()
        assert dialog._validate(updates) is None
        assert updates["images"]["active"] == "openrouter"
        assert updates["images"]["openrouter"]["model"] == "openai/gpt-image-2"

        dialog._images_combo.setCurrentIndex(dialog._images_combo.findData("zimage"))
        zpage = dialog._images_pages["zimage"]
        profile = zpage["model_profile"]
        profile.setCurrentIndex(profile.findData("q4_k_m"))
        zpage["models_dir"].setCurrentText("models/zimage-custom")
        updates, env_updates = dialog._collect()
        assert dialog._validate(updates) is None
        assert updates["images"]["max_pixels"] == 262144
        dialog.accept()
        saved = Config.load(config_path)
        assert saved.get("images.active") == "zimage"
        assert saved.get("images.zimage.model_profile") == "q4_k_m"
        assert saved.get("images.zimage.models_dir") == "models/zimage-custom"
    finally:
        dialog.close()


def test_settings_dialog_zimage_runtime_install_progress(qapp, tmp_path: Path, monkeypatch):
    source = Path(__file__).resolve().parents[1] / "config.toml"
    config_path = tmp_path / "config.toml"
    shutil.copy(source, config_path)
    monkeypatch.setattr("mydive.desktop.settings_dialog.is_autostart_enabled", lambda: False)
    monkeypatch.setattr(
        "mydive.desktop.settings_dialog.set_autostart",
        lambda enabled, config_path=None: None,
    )
    runtime_info = {"available": False, "missing": ["torch", "diffusers"]}
    state = {"state": "idle"}
    started: list[int] = []
    cancelled: list[int] = []

    from mydive.desktop import settings_dialog as settings_mod

    monkeypatch.setattr(settings_mod, "zimage_runtime_status", lambda: dict(runtime_info))
    monkeypatch.setattr(settings_mod, "runtime_install_status", lambda: dict(state))
    monkeypatch.setattr(
        settings_mod,
        "start_runtime_install",
        lambda: started.append(1) or True,
    )
    monkeypatch.setattr(
        settings_mod,
        "cancel_runtime_install",
        lambda: cancelled.append(1) or True,
    )

    dialog = settings_mod.SettingsDialog(Config.load(config_path), config_path)
    try:
        dialog._images_combo.setCurrentIndex(dialog._images_combo.findData("zimage"))
        dialog._update_zimage_status()
        label = dialog._zimage_runtime_status_label
        progress = dialog._zimage_runtime_progress
        install_btn = dialog._zimage_runtime_install_btn
        cancel_btn = dialog._zimage_runtime_cancel_btn
        assert "torch" in label.text()
        assert progress.isHidden() is True
        assert install_btn.isEnabled() is True
        assert cancel_btn.isHidden() is True

        install_btn.click()
        qapp.processEvents()
        assert started == [1]
        state.update(
            {
                "state": "running",
                "stage": "downloading",
                "package": "torch",
                "percent": 37,
                "downloaded_bytes": 900 * 1024 * 1024,
                "total_bytes": 2700 * 1024 * 1024,
            }
        )
        dialog._update_zimage_status()
        assert "37%" in label.text() and "torch" in label.text()
        assert progress.isHidden() is False and progress.value() == 37
        assert install_btn.isEnabled() is False
        assert cancel_btn.isHidden() is False

        cancel_btn.click()
        qapp.processEvents()
        assert cancelled == [1]
        state.update({"state": "cancelled", "stage": "cancelled"})
        dialog._update_zimage_status()
        assert "отменена" in label.text()
        assert progress.isHidden() is True
        assert install_btn.isEnabled() is True

        state.update({"state": "done", "stage": "done", "percent": 100})
        runtime_info.update({"available": True, "missing": []})
        dialog._update_zimage_status()
        assert "готовы" in label.text()
        assert progress.isHidden() is True
        assert install_btn.isEnabled() is False
        assert "Установлено" in install_btn.text()
    finally:
        dialog.close()
