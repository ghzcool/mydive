"""Tests for the local stable-diffusion.cpp sd-server fallback and frozen stdlib bundling."""

from __future__ import annotations

import base64
import io
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

from mydive.images import sd_server
from mydive.images.local_model import LocalGenerationRequest
from mydive.images.sd_server import (
    SdServerBackend,
    check_server_ready,
    find_runtime_dir,
    find_server_bat,
    parse_server_bat,
)
from mydive.images.zimage import ZImageClient
from mydive.images.zimage_runtime import DiffusersZImageBackend


def _png_bytes() -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (16, 12), "green").save(buffer, format="PNG")
    return buffer.getvalue()


class _FakeHTTPResponse:
    def __init__(self, status_code: int, payload: Any = None, text: str = ""):
        self.status_code = int(status_code)
        self._payload = payload
        self.text = text or str(payload or "")

    def json(self) -> Any:
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload


def _write_bat(root: Path, runtime: Path) -> str:
    runtime.mkdir(parents=True, exist_ok=True)
    (runtime / "sd-server.exe").write_bytes(b"MZ" + b"0" * 32)
    bat = root / "server.bat"
    bat.write_text(
        "@echo off\n"
        "cd sdcpp\n"
        "CALL sd-server --serve-html-path ./index.html --listen-ip 0.0.0.0 --listen-port 4321 "
        "--diffusion-model ../models/z_image_turbo-Q4_K_S.gguf "
        "--llm ../models/Qwen3-4B-Instruct-2507-Q4_K_S.gguf --vae ../models/ae.safetensors "
        "--sampling-method res_multistep --scheduler simple --steps 9 --cfg-scale 1.0 "
        "--width 640 --height 480 --rng cuda --sampler-rng cuda --offload-to-cpu\n",
        encoding="utf-8",
    )
    return bat.read_text(encoding="utf-8")


def test_runtime_discovery_and_server_bat_parsing(tmp_path: Path):
    root = tmp_path / "mydive-root"
    root.mkdir()
    runtime = root / "sdcpp"
    _write_bat(root, runtime)
    assert find_runtime_dir(root) == runtime
    assert find_server_bat(runtime) == root / "server.bat"
    args = parse_server_bat(root / "server.bat")
    assert args is not None
    assert args[0] == "--serve-html-path"
    assert "--listen-ip" in args and "--listen-port" in args
    assert "--diffusion-model" in args

    backend = SdServerBackend({"_root": str(root)}, "q4_k_s", root / "models", root)
    assert backend.runtime_available() is True
    command = backend._command(4321)
    assert command[0].endswith("sd-server.exe")
    assert command[1:5] == ["--listen-ip", "127.0.0.1", "--listen-port", "4321"]
    assert "0.0.0.0" not in command
    assert command.count("--listen-port") == 1
    assert "--diffusion-model" in command and "--offload-to-cpu" in command

    explicit_root = tmp_path / "explicit"
    explicit_root.mkdir(parents=True)
    assert find_runtime_dir(root, str(explicit_root)) is None
    (explicit_root / "sdcpp").mkdir()
    (explicit_root / "sdcpp" / "sd-server.exe").write_bytes(b"MZ")
    assert find_runtime_dir(root, str(explicit_root)) == explicit_root / "sdcpp"


def test_generated_sd_server_command_without_bat(tmp_path: Path):
    root = tmp_path / "root"
    runtime = root / "sdcpp"
    runtime.mkdir(parents=True)
    (runtime / "sd-server.exe").write_bytes(b"MZ")
    models = root / "models"
    models.mkdir()
    for name in (
        "z_image_turbo-Q4_K_S.gguf",
        "Qwen3-4B-Instruct-2507-Q4_K_S.gguf",
        "ae.safetensors",
    ):
        (models / name).write_bytes(b"x")
    backend = SdServerBackend(
        {
            "sampling_method": "Euler",
            "scheduler": "simple",
            "steps": 9,
            "cfg_scale": 1.0,
            "offload_to_cpu": True,
        },
        "q4_k_s",
        models,
        root,
    )
    command = backend._command(4321)
    assert command[0].endswith("sd-server.exe")
    assert "--listen-port" in command and "4321" in command
    assert "--diffusion-model" in command
    assert str(models / "z_image_turbo-Q4_K_S.gguf") in command
    assert "--sampling-method" in command and "Euler" in command
    assert "--offload-to-cpu" in command


def test_readiness_probes_root_and_v1_models_not_health_capabilities(monkeypatch):
    seen: list[str] = []

    def fake_get(url: str, timeout: float = 0):
        seen.append(url)
        if url.endswith("/health") or url.endswith("/capabilities"):
            return _FakeHTTPResponse(404)
        if url.endswith("/v1/models"):
            return _FakeHTTPResponse(200, {"data": [{"id": "sd-cpp-local"}]})
        return _FakeHTTPResponse(404)

    monkeypatch.setattr("httpx.get", fake_get)
    ready, reason = check_server_ready("http://127.0.0.1:4321")
    assert ready is True and "/v1/models 200" in reason
    assert not any("/health" in u or "/capabilities" in u for u in seen)
    assert any(u.endswith("/") for u in seen) and any(u.endswith("/v1/models") for u in seen)

    def all_404(url: str, timeout: float = 0):
        return _FakeHTTPResponse(404)

    monkeypatch.setattr("httpx.get", all_404)
    ready_404, _reason = check_server_ready("http://127.0.0.1:4321")
    assert ready_404 is False


def test_sd_server_direct_start_parses_bat_and_waits_for_readiness(tmp_path: Path, monkeypatch):
    root = tmp_path / "root"
    runtime = root / "sdcpp"
    _write_bat(root, runtime)
    backend = SdServerBackend({"server_port": 4321, "server_start_timeout_s": 5.0}, "q4_k_s", root / "models", root)

    launched: dict[str, Any] = {}

    class FakeProc:
        def __init__(self, command: list[str], **kwargs: Any):
            self.command = command
            self.kwargs = kwargs
            self.pid = 4242
            self.returncode: int | None = None
            self.terminated = False
            launched.update({"command": command, "kwargs": kwargs, "proc": self})

        def poll(self) -> int | None:
            return self.returncode

        def terminate(self) -> None:
            self.terminated = True
            self.returncode = 0

        def wait(self, timeout: float | None = None) -> int:
            return self.returncode or 0

        def kill(self) -> None:
            self.terminated = True
            self.returncode = -9

    def fake_popen(command: list[str], **kwargs: Any):
        return FakeProc(command, **kwargs)

    probes: list[bool] = [False, False, True]

    def fake_ready(base_url: str, *, timeout: float = 1.5):
        return (probes.pop(0) if probes else True), "/ 200"

    monkeypatch.setattr(sd_server.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(sd_server, "check_server_ready", fake_ready)
    monkeypatch.setattr(sd_server, "_port_is_free", lambda port, host="127.0.0.1": True)

    backend.load()
    assert launched["proc"].terminated is False
    cmd = launched["command"]
    assert cmd[0].endswith("sd-server.exe")
    assert cmd[1:5] == ["--listen-ip", "127.0.0.1", "--listen-port", "4321"]
    assert launched["kwargs"]["cwd"] == str(runtime)
    assert backend.is_loaded() is True
    status = backend.status()
    assert status["server_port"] == 4321 and status["server_url"] == "http://127.0.0.1:4321"
    assert status["server_pid"] == 4242 and status["backend"] == "sd_server"

    # A second load reuses the running process instead of spawning another one.
    backend.load()
    assert launched["proc"].pid == 4242
    backend.unload()
    assert launched["proc"].terminated is True
    assert backend.is_loaded() is False


def test_sd_server_start_timeout_and_early_exit_are_clear(tmp_path: Path, monkeypatch):
    root = tmp_path / "root"
    runtime = root / "sdcpp"
    _write_bat(root, runtime)

    class HangingProc:
        def __init__(self, command: list[str], **kwargs: Any):
            self.pid = 1
            self.returncode: int | None = None
            self.killed = False

        def poll(self) -> int | None:
            return self.returncode

        def terminate(self) -> None:
            self.returncode = 0

        def wait(self, timeout: float | None = None) -> int:
            return self.returncode or 0

        def kill(self) -> None:
            self.killed = True
            self.returncode = -9

    monkeypatch.setattr(sd_server.subprocess, "Popen", lambda cmd, **kw: HangingProc(cmd, **kw))
    monkeypatch.setattr(sd_server, "check_server_ready", lambda base, *, timeout=1.5: (False, "still loading"))
    monkeypatch.setattr(sd_server, "_port_is_free", lambda port, host="127.0.0.1": True)
    backend = SdServerBackend({"server_start_timeout_s": 0.15}, "q4_k_s", root / "models", root)
    with pytest.raises(TimeoutError, match="did not become ready"):
        backend.load()
    assert backend.is_loaded() is False
    # The previous probe result is preserved in _choose_port path; a direct wait
    # with a process that exits reports the exit code and log tail.
    class ExitedProc(HangingProc):
        def __init__(self, command: list[str], **kwargs: Any):
            super().__init__(command, **kwargs)
            self.returncode = 7

        def poll(self) -> int | None:
            return self.returncode

    monkeypatch.setattr(sd_server.subprocess, "Popen", lambda cmd, **kw: ExitedProc(cmd, **kw))
    backend2 = SdServerBackend({"server_start_timeout_s": 5.0}, "q4_k_s", root / "models", root)
    with pytest.raises(RuntimeError, match="exited with code 7"):
        backend2.load()


def test_sd_server_generate_contract_and_http_error(tmp_path: Path, monkeypatch):
    root = tmp_path / "root"
    runtime = root / "sdcpp"
    _write_bat(root, runtime)
    backend = SdServerBackend({"server_port": 4321}, "q4_k_s", root / "models", root)
    backend._loaded = True
    backend._external = True
    backend._port = 4321
    backend._base_url = "http://127.0.0.1:4321"
    png = _png_bytes()
    calls: list[tuple[str, dict[str, Any], float]] = []

    def fake_post(url: str, json: dict[str, Any] | None = None, timeout: float = 0):
        calls.append((url, dict(json or {}), timeout))
        return _FakeHTTPResponse(
            200,
            {
                "images": [base64.b64encode(png).decode("ascii")],
                "info": '{"all_seeds": [123]}',
            },
        )

    monkeypatch.setattr("httpx.post", fake_post)
    result = backend.generate(
        LocalGenerationRequest(prompt="a cat", width=512, height=512, steps=9, seed=77, negative_prompt="blur")
    )
    assert result.data == png and result.provider == "zimage"
    assert result.seed == 123 and (result.width, result.height) == (16, 12)
    assert result.meta["backend"] == "sd_server"
    url, payload, timeout = calls[-1]
    assert url == "http://127.0.0.1:4321/sdapi/v1/txt2img"
    assert payload["prompt"] == "a cat" and payload["negative_prompt"] == "blur"
    assert payload["width"] == 512 and payload["height"] == 512 and payload["steps"] == 9
    assert payload["cfg_scale"] == 1.0 and payload["seed"] == 77

    def error_post(url: str, json: dict[str, Any] | None = None, timeout: float = 0):
        return _FakeHTTPResponse(500, {"error": "out of memory"})

    monkeypatch.setattr("httpx.post", error_post)
    with pytest.raises(RuntimeError, match="HTTP 500.*out of memory"):
        backend.generate(LocalGenerationRequest(prompt="x", width=512, height=512, steps=9, seed=1))
    with pytest.raises(ValueError, match="reference_image"):
        backend.generate(
            LocalGenerationRequest(prompt="x", width=512, height=512, steps=9, seed=1, reference_image=root / "x.png")
        )


def test_zimage_auto_selects_sd_server_when_diffusers_missing(tmp_path: Path, monkeypatch):
    root = tmp_path / "root"
    runtime = root / "sdcpp"
    _write_bat(root, runtime)
    monkeypatch.setattr(
        "mydive.images.zimage.runtime_dependency_status",
        lambda: {"runtime": "diffusers", "available": False, "missing": ["torch"], "install_hint": "install"},
    )
    client = ZImageClient(
        {
            "_root": str(root),
            "models_dir": str(root / "models"),
            "model_profile": "q4_k_s",
            "max_pixels": 262144,
            "active": "zimage",
        }
    )
    assert isinstance(client._backend, SdServerBackend)
    status = client.status()
    assert status["provider"] == "zimage" and status["backend"] == "sd_server"
    assert status["runtime"] == "sd_server" and status["runtime_available"] is True
    assert status["runtime_missing"] == []
    assert status["max_pixels"] == 262144
    assert status["capabilities"]["text_to_image"] is True
    assert status["capabilities"]["reference_image"] is False
    assert status["runtime_dir"] == str(runtime)

    # Explicit diffusers preference still uses the in-process backend.
    diffusers = ZImageClient(
        {
            "_root": str(root),
            "models_dir": str(root / "models"),
            "model_profile": "q4_k_s",
            "backend": "diffusers",
            "_backend": _FakeDiffusers(),
        }
    )
    assert isinstance(diffusers._backend, _FakeDiffusers)


class _FakeDiffusers:
    name = "diffusers"

    def capabilities(self):
        return {"text_to_image": True, "reference_image": True, "batch": True, "load_unload": True}

    def status(self):
        return {"backend": "diffusers", "loaded": False, "device": "cuda", "dtype": "bfloat16"}

    def is_loaded(self):
        return False


def test_zimage_falls_back_from_diffusers_import_error(tmp_path: Path, monkeypatch):
    root = tmp_path / "root"
    runtime = root / "sdcpp"
    _write_bat(root, runtime)
    monkeypatch.setattr(
        "mydive.images.zimage.runtime_dependency_status",
        lambda: {"runtime": "diffusers", "available": True, "missing": [], "install_hint": ""},
    )
    client = ZImageClient(
        {
            "_root": str(root),
            "models_dir": str(root / "models"),
            "model_profile": "q4_k_s",
            "backend": "auto",
        }
    )
    assert isinstance(client._backend, DiffusersZImageBackend)
    # The fallback is only used for auto preference and an actually present sd-server.
    assert client._fallback_to_sd_server() is True
    assert isinstance(client._backend, SdServerBackend)

    forced = ZImageClient(
        {
            "_root": str(root),
            "models_dir": str(root / "models"),
            "model_profile": "q4_k_s",
            "backend": "diffusers",
        }
    )
    assert forced._fallback_to_sd_server() is False
    assert isinstance(forced._backend, DiffusersZImageBackend)


def test_pyinstaller_spec_bundles_timeit_and_optional_runtime_stdlib():
    spec = Path(__file__).resolve().parents[1] / "packaging" / "mydive.spec"
    text = spec.read_text(encoding="utf-8")
    for name in ("timeit", "pickletools", "pstats", "cProfile", "unittest"):
        assert f'"{name}"' in text
    assert "collect_submodules(\"mydive\")" in text
