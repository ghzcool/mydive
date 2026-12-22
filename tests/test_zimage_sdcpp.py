"""Tests for the fast local stable-diffusion.cpp Z-Image backend and resource wiring."""

from __future__ import annotations

import base64
import io
import json
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

from mydive.resources import parse_manifest
from mydive.images import sdcpp_runtime
from mydive.images.local_model import LocalGenerationRequest
from mydive.images.sdcpp_runtime import (
    RUNTIME_FILES,
    SdCppBackend,
    check_server_ready,
    find_runtime_dir,
    sdcpp_runtime_status,
)
from mydive.images.zimage import ZImageClient
from mydive.images.zimage_models import component_paths

ROOT_SRC = Path(__file__).resolve().parents[1]


def _png_bytes(width: int = 32, height: int = 24, color: str = "red") -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (width, height), color).save(buffer, format="PNG")
    return buffer.getvalue()


def _write_runtime(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    for name in RUNTIME_FILES:
        (path / name).write_bytes(b"MZ" + b"0" * 32)
    return path


def _write_models(root: Path, profile: str = "q4_k_s") -> Path:
    models_dir = root / "models"
    models_dir.mkdir(parents=True, exist_ok=True)
    for path in component_paths(models_dir, profile).values():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"model")
    return models_dir


def test_sdcpp_runtime_discovery_and_status(tmp_path: Path):
    root = tmp_path / "root"
    runtime = _write_runtime(root / "sdcpp")
    assert find_runtime_dir(root) == runtime
    info = sdcpp_runtime_status(root)
    assert info["available"] is True and info["runtime"] == "sdcpp"
    assert info["runtime_dir"] == str(runtime)

    missing_root = tmp_path / "empty-root"
    missing = sdcpp_runtime_status(missing_root)
    assert missing["available"] is False
    assert "sd-server.exe" in missing["missing"]
    assert find_runtime_dir(missing_root) is None

    # External/local sibling folders are never searched at runtime: the runtime
    # must be bundled in the application distribution (root/sdcpp in dev/tests).
    external_root = tmp_path / "external-root"
    external_root.mkdir()
    _write_runtime(tmp_path / "z-image-cpp" / "sdcpp")
    assert find_runtime_dir(external_root) is None
    assert sdcpp_runtime_status(external_root)["available"] is False


def test_sdcpp_readiness_probe_order(monkeypatch):
    seen: list[str] = []

    class Response:
        def __init__(self, status_code: int, payload: Any = None):
            self.status_code = status_code
            self._payload = payload
            self.text = json.dumps(payload or {})

        def json(self):
            return self._payload

    def fake_get(url: str, timeout: float = 0):
        seen.append(url)
        if url.endswith("/sdapi/v1/options"):
            return Response(200, {"sd_model_checkpoint": ""})
        return Response(404)

    monkeypatch.setattr("httpx.get", fake_get)
    ready, reason = check_server_ready("http://127.0.0.1:4321")
    assert ready is True and "/sdapi/v1/options 200" in reason
    assert seen == ["http://127.0.0.1:4321/sdapi/v1/options"]


def test_sdcpp_backend_load_txt2img_img2img_and_unload(tmp_path: Path, monkeypatch):
    root = tmp_path / "root"
    runtime = _write_runtime(root / "sdcpp")
    models_dir = _write_models(root)

    launched: dict[str, Any] = {}

    class FakeProc:
        def __init__(self, command: list[str], **kwargs: Any):
            self.command = command
            self.kwargs = kwargs
            self.pid = 4242
            self.returncode: int | None = None
            self.terminated = False
            launched.update({"proc": self, "command": command, "kwargs": kwargs})

        def poll(self):
            return self.returncode

        def terminate(self):
            self.terminated = True
            self.returncode = 0

        def kill(self):
            self.terminated = True
            self.returncode = -9

        def wait(self, timeout: float | None = None):
            return self.returncode or 0

    def fake_popen(command: list[str], **kwargs: Any):
        return FakeProc(command, **kwargs)

    monkeypatch.setattr(sdcpp_runtime.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(sdcpp_runtime, "check_server_ready", lambda *a, **k: (True, "ok"))

    calls: list[dict[str, Any]] = []
    png = _png_bytes()

    class FakeResponse:
        status_code = 200
        text = ""

        def json(self):
            return {"images": [base64.b64encode(png).decode("ascii")], "info": "{}"}

    def fake_post(url: str, **kwargs: Any):
        calls.append({"url": url, **kwargs})
        return FakeResponse()

    monkeypatch.setattr("httpx.post", fake_post)

    backend = SdCppBackend(
        {
            "sampling_method": "res_multistep",
            "scheduler": "simple",
            "offload_to_cpu": True,
            "server_port": 0,
        },
        "q4_k_s",
        models_dir,
        root,
    )
    assert backend.runtime_available() is True
    backend.load()
    assert launched["proc"].terminated is False
    command = launched["command"]
    assert command[0] == str(runtime / "sd-server.exe")
    assert command[1:5] == ["--listen-ip", "127.0.0.1", "--listen-port", command[4]]
    assert "--diffusion-model" in command and "--llm" in command and "--vae" in command
    assert "--offload-to-cpu" in command
    assert launched["kwargs"]["cwd"] == str(runtime)
    status = backend.status()
    assert status["backend"] == "sdcpp" and status["loaded"] is True
    assert status["server_pid"] == 4242 and status["server_port"] == int(command[4])

    request = LocalGenerationRequest(
        prompt="a cat", width=512, height=512, steps=9, seed=7
    )
    result = backend.generate(request)
    assert result.data == png and result.width == 32 and result.height == 24
    assert result.seed == 7 and result.meta["backend"] == "sdcpp"
    txt = calls[0]
    assert txt["url"].endswith("/sdapi/v1/txt2img")
    assert txt["json"]["prompt"] == "a cat"
    assert txt["json"]["width"] == 512 and txt["json"]["height"] == 512
    assert txt["json"]["steps"] == 9 and txt["json"]["seed"] == 7

    ref = tmp_path / "ref.png"
    ref.write_bytes(png)
    backend.generate(
        LocalGenerationRequest(
            prompt="repaint",
            width=512,
            height=512,
            steps=4,
            seed=9,
            reference_image=ref,
            strength=0.42,
        )
    )
    img = calls[1]
    assert img["url"].endswith("/sdapi/v1/img2img")
    assert img["json"]["denoising_strength"] == pytest.approx(0.42)
    assert base64.b64decode(img["json"]["init_images"][0]) == png

    # A second load reuses the running process; unload stops it.
    pid = launched["proc"].pid
    backend.load()
    assert launched["proc"].pid == pid
    backend.unload()
    assert launched["proc"].terminated is True
    assert backend.is_loaded() is False
    backend.unload()


def test_sdcpp_backend_missing_runtime_and_model_files(tmp_path: Path):
    root = tmp_path / "root"
    backend = SdCppBackend({}, "q4_k_s", root / "models", root)
    assert backend.runtime_available() is False
    with pytest.raises(RuntimeError, match="stable-diffusion.cpp"):
        backend.load()

    _write_runtime(root / "sdcpp")
    with pytest.raises(RuntimeError, match="model files are missing"):
        backend.load()


def test_resources_manifest_skips_legacy_sdcpp_entries():
    manifest = {
        "version": "test",
        "base_url": "https://example.invalid/",
        "files": [
            {"path": "models/vosk-model-small-ru-0.22/file", "sha256": "a", "size": 1},
            {"path": "sdcpp/sd-server.exe", "sha256": "b", "size": 2},
            {"path": "sdcpp/stable-diffusion.dll", "sha256": "c", "size": 3},
            {"path": "deps/playwright.zip", "sha256": "d", "size": 4},
            {"path": "deps/sdcpp.zip", "sha256": "e", "size": 5},
        ],
    }
    _version, _base, files = parse_manifest(manifest)
    paths = [item.path for item in files]
    assert "sdcpp/sd-server.exe" not in paths and "sdcpp/stable-diffusion.dll" not in paths
    assert "models/vosk-model-small-ru-0.22/file" in paths
    assert "deps/playwright.zip" in paths and "deps/sdcpp.zip" in paths


def test_sdcpp_runtime_discovered_from_extracted_resource_pack(tmp_path: Path):
    root = tmp_path / "data"
    pack_dir = root / "deps" / "_extracted" / "sdcpp-123-456"
    runtime = _write_runtime(pack_dir)
    (pack_dir / ".ready").write_text("ok", encoding="utf-8")
    info = sdcpp_runtime_status(root)
    assert find_runtime_dir(root) == runtime
    assert info["available"] is True and info["runtime_dir"] == str(runtime)
    assert "deps/sdcpp.zip" in info.get("install_hint", "") or not info.get("install_hint")


def test_build_dependency_packs_creates_root_level_sdcpp_zip(tmp_path: Path, monkeypatch):
    import importlib.util
    import shutil
    import sys
    import zipfile

    from mydive.deps import extract_dependency_packs

    script = ROOT_SRC / "scripts" / "build_dependency_packs.py"
    spec = importlib.util.spec_from_file_location("mydive_build_dependency_packs", script)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    source = tmp_path / "sdcpp"
    source.mkdir()
    for name in module.SDCPP_FILES:
        (source / name).write_bytes(b"MZ" + name.encode("utf-8"))
    (source / "ggml.txt").write_text("info", encoding="utf-8")
    (source / "index.html").write_text("not packed", encoding="utf-8")
    target = module.build_sdcpp_pack(source, tmp_path / "deps")
    with zipfile.ZipFile(target) as archive:
        names = set(archive.namelist())
    assert names == set(module.SDCPP_FILES) | {"ggml.txt"}
    assert "index.html" not in names

    data = tmp_path / "data"
    deps_dir = data / "deps"
    deps_dir.mkdir(parents=True)
    shutil.copyfile(target, deps_dir / "sdcpp.zip")
    old_path = list(sys.path)
    try:
        extracted = extract_dependency_packs(deps_dir)
        assert extracted and find_runtime_dir(data) == extracted[0]
        assert sdcpp_runtime_status(data)["available"] is True
    finally:
        sys.path[:] = old_path


def test_distribution_publishes_sdcpp_runtime_as_resource_pack():
    builder = (ROOT_SRC / "scripts" / "build_installer.ps1").read_text(encoding="utf-8")
    assert "runtimeStage = Join-Path $root \"sdcpp\"" in builder
    assert "MYDIVE_SDCPP_DIR" in builder
    assert "sd-server.exe" in builder and "stable-diffusion.dll" in builder
    assert "dist\\MyDive\\_internal\\sdcpp" not in builder
    assert "Copy-Item -Path (Join-Path $runtimeStage" not in builder
    assert "scripts\\build_dependency_packs.py" in builder
    spec = (ROOT_SRC / "packaging" / "mydive.spec").read_text(encoding="utf-8")
    assert '(str(runtime_dir), "sdcpp")' not in spec
    packs = (ROOT_SRC / "scripts" / "build_dependency_packs.py").read_text(encoding="utf-8")
    assert '"sdcpp"' in packs and "build_sdcpp_pack" in packs and "sdcpp.zip" in packs


def test_zimage_model_catalog_urls_are_pinned_to_verified_hf_revisions():
    from mydive.images import zimage_models as zm

    assert len(zm.ZIMAGE_HF_REVISIONS) == 3
    for repo, revision in zm.ZIMAGE_HF_REVISIONS.items():
        assert len(revision) == 40 and all(c in "0123456789abcdef" for c in revision)
        assert repo in {"jayn7/Z-Image-Turbo-GGUF", "unsloth/Qwen3-4B-Instruct-2507-GGUF", "Comfy-Org/Z-Image-Turbo"}
    for profile in zm.ZIMAGE_PROFILES.values():
        for item in profile["components"]:
            repo = item["url"].split("https://huggingface.co/", 1)[1].split("/resolve/", 1)[0]
            revision = item["url"].split("/resolve/", 1)[1].split("/", 1)[0]
            assert revision == zm.ZIMAGE_HF_REVISIONS[repo]
            assert len(item["sha256"]) == 64 and int(item["size"]) > 0


def test_zimage_auto_prefers_sdcpp_runtime_when_present(tmp_path: Path, monkeypatch):
    root = tmp_path / "root"
    _write_runtime(root / "sdcpp")
    _write_models(root)
    monkeypatch.setattr(
        "mydive.images.zimage.is_model_ready", lambda *a, **k: True
    )
    client = ZImageClient(
        {
            "_root": str(root),
            "models_dir": str(root / "models"),
            "backend": "auto",
        }
    )
    status = client.status()
    assert status["backend"] == "sdcpp"
    assert status["runtime"] == "sdcpp"
    assert status["runtime_available"] is True
