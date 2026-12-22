"""Local stable-diffusion.cpp runtime for Z-Image (fast GGUF inference).

The runtime is the same prebuilt ``sd-server.exe`` + ``stable-diffusion.dll``
bundle used by the local z-image-cpp setup. It keeps the GGUF weights quantized
on the GPU (unlike the optional diffusers in-process backend, which dequantizes
the text encoder on every load), loads in a few seconds and generates a
512x512 image in several seconds.
"""

from __future__ import annotations

import base64
import io
import json
import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

from ..log_files import tail_lines, trim_log_file
from .base import ImageGenerationResult
from .local_model import LocalGenerationRequest, LocalImageBackend
from .zimage_models import component_paths

RUNTIME_FILES = (
    "sd-server.exe",
    "stable-diffusion.dll",
    "cublas64_12.dll",
    "cublasLt64_12.dll",
    "cudart64_12.dll",
)
DEFAULT_SERVER_START_TIMEOUT_S = 180.0
DEFAULT_GENERATION_TIMEOUT_S = 600.0
ZIMAGE_LOG_MAX_LINES = 2000


def _is_runtime_dir(path: Path) -> bool:
    return path.is_dir() and all((path / name).is_file() for name in RUNTIME_FILES)


def runtime_candidates(root: str | Path) -> list[Path]:
    """Return candidate folders that may contain the stable-diffusion.cpp runtime."""
    root_path = Path(root).expanduser()
    candidates: list[Path] = []
    if getattr(sys, "frozen", False):
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            candidates.append(Path(meipass) / "sdcpp")
        try:
            exe_dir = Path(sys.executable).resolve().parent
        except Exception:  # noqa: BLE001
            exe_dir = None
        if exe_dir is not None:
            candidates.append(exe_dir / "_internal" / "sdcpp")
            candidates.append(exe_dir / "sdcpp")
        try:
            from ..frozen import user_data_dir

            candidates.append(user_data_dir() / "sdcpp")
        except Exception:  # noqa: BLE001
            pass
    candidates.extend(
        [
            root_path / "sdcpp",
            root_path / "packaging" / "sdcpp",
            root_path / "models" / "sdcpp",
        ]
    )
    # Local development checkout (C:\fun\z-image-cpp\sdcpp next to C:\fun\mydive).
    parent = root_path.resolve().parent
    candidates.extend(
        [
            parent / "z-image-cpp" / "sdcpp",
            parent / "ai-world" / "z-image-cpp" / "sdcpp",
        ]
    )
    unique: list[Path] = []
    seen: set[str] = set()
    for candidate in candidates:
        key = str(candidate)
        if key not in seen:
            seen.add(key)
            unique.append(candidate)
    return unique


def find_runtime_dir(root: str | Path, explicit: str = "") -> Path | None:
    """Resolve the stable-diffusion.cpp runtime folder (explicit path wins)."""
    root_path = Path(root).expanduser()
    raw = str(explicit or "").strip()
    if raw and raw.lower() not in {"auto", "bundled"}:
        path = Path(raw).expanduser()
        if not path.is_absolute():
            path = root_path / path
        if _is_runtime_dir(path):
            return path
        if _is_runtime_dir(path / "sdcpp"):
            return path / "sdcpp"
        return None
    for candidate in runtime_candidates(root_path):
        if _is_runtime_dir(candidate):
            return candidate
    return None


def sdcpp_runtime_status(root: str | Path, explicit: str = "") -> dict[str, Any]:
    """Report whether the local stable-diffusion.cpp runtime is available."""
    root_path = Path(root).expanduser()
    runtime_dir = find_runtime_dir(root_path, explicit)
    if runtime_dir is not None:
        return {
            "runtime": "sdcpp",
            "available": True,
            "missing": [],
            "runtime_dir": str(runtime_dir),
            "install_hint": "",
        }
    raw = str(explicit or "").strip()
    candidates: list[Path] = []
    if raw and raw.lower() not in {"auto", "bundled"}:
        path = Path(raw).expanduser()
        if not path.is_absolute():
            path = root_path / path
        candidates.append(path)
        candidates.append(path / "sdcpp")
    else:
        candidates.extend(runtime_candidates(root_path))
    missing = list(RUNTIME_FILES)
    for candidate in candidates:
        if candidate.is_dir():
            found = [name for name in RUNTIME_FILES if not (candidate / name).is_file()]
            if len(found) < len(missing):
                missing = found
    return {
        "runtime": "sdcpp",
        "available": False,
        "missing": missing,
        "runtime_dir": "",
        "install_hint": (
            "Update MyDive resources to download the stable-diffusion.cpp runtime, "
            "or set images.zimage.runtime_dir to a folder containing sd-server.exe, "
            "stable-diffusion.dll and the CUDA/cuBLAS DLLs."
        ),
    }


def _free_port(host: str = "127.0.0.1") -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind((host, 0))
        return int(sock.getsockname()[1])


def _port_is_free(port: int, host: str = "127.0.0.1") -> bool:
    if port <= 0:
        return False
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind((host, int(port)))
            return True
    except OSError:
        return False


def check_server_ready(base_url: str, *, timeout: float = 1.0) -> tuple[bool, str]:
    """Probe local sd-server readiness endpoints."""
    import httpx

    base = str(base_url or "").rstrip("/")
    if not base:
        return False, "empty server URL"
    last_error = ""
    for path in ("/sdapi/v1/options", "/v1/models", "/"):
        try:
            response = httpx.get(base + path, timeout=max(0.2, float(timeout)))
        except Exception as exc:  # noqa: BLE001
            last_error = f"{path}: {type(exc).__name__}: {exc}"
            continue
        if response.status_code == 200:
            return True, f"{path} 200"
        last_error = f"{path}: HTTP {response.status_code}"
    return False, last_error or "server is not ready"


class SdCppBackend(LocalImageBackend):
    """Run Z-Image through a private local ``sd-server.exe`` process."""

    name = "sdcpp"

    def __init__(
        self,
        options: dict[str, Any],
        profile: str,
        models_dir: Path,
        root: str | Path | None = None,
    ):
        self.options = dict(options or {})
        self.profile = str(profile)
        self.models_dir = Path(models_dir)
        root_value = root if root is not None else self.options.get("_root", ".")
        self.root = Path(str(root_value)).expanduser()
        self.requested_runtime_dir = str(self.options.get("runtime_dir", "") or "").strip()
        self.sampling_method = str(
            self.options.get("sampling_method", "res_multistep") or "res_multistep"
        )
        self.scheduler = str(self.options.get("scheduler", "simple") or "simple")
        self.rng = str(self.options.get("rng", "cuda") or "cuda")
        self.sampler_rng = str(self.options.get("sampler_rng", "cuda") or "cuda")
        self.offload_to_cpu = bool(self.options.get("offload_to_cpu", True))
        self.default_width = max(64, min(4096, int(self.options.get("width", 512) or 512)))
        self.default_height = max(64, min(4096, int(self.options.get("height", 512) or 512)))
        self.default_steps = max(1, min(100, int(self.options.get("steps", 9) or 9)))
        self.cfg_scale = float(
            self.options.get("cfg_scale", 1.0)
            if self.options.get("cfg_scale", 1.0) is not None
            else 1.0
        )
        self.server_port = int(self.options.get("server_port", 0) or 0)
        self.server_start_timeout_s = max(
            5.0,
            float(
                self.options.get(
                    "server_start_timeout_s", DEFAULT_SERVER_START_TIMEOUT_S
                )
                or DEFAULT_SERVER_START_TIMEOUT_S
            ),
        )
        self.generation_timeout_s = max(
            5.0,
            float(
                self.options.get("generation_timeout_s", DEFAULT_GENERATION_TIMEOUT_S)
                or DEFAULT_GENERATION_TIMEOUT_S
            ),
        )
        self.threads = int(self.options.get("threads", 0) or 0)
        self._lock = threading.RLock()
        self._proc: subprocess.Popen[Any] | None = None
        self._port = 0
        self._base_url = ""
        self._loaded = False
        self._log_fh: Any = None
        self._cancel_event = threading.Event()
        self._last_error = ""

    # --- runtime discovery / status -----------------------------------
    def _runtime_dir(self) -> Path | None:
        return find_runtime_dir(self.root, self.requested_runtime_dir)

    def runtime_available(self) -> bool:
        return self._runtime_dir() is not None

    def capabilities(self) -> dict[str, Any]:
        return {
            "text_to_image": True,
            "reference_image": True,
            "batch": True,
            "load_unload": True,
        }

    def dependency_status(self) -> dict[str, Any]:
        info = sdcpp_runtime_status(self.root, self.requested_runtime_dir)
        info["base_url"] = self._base_url
        info["port"] = self._port
        info["error"] = self._last_error if not info.get("available") else ""
        return info

    def ensure_dependencies(self) -> None:
        runtime_dir = self._runtime_dir()
        if runtime_dir is None:
            info = sdcpp_runtime_status(self.root, self.requested_runtime_dir)
            missing = ", ".join(str(name) for name in info.get("missing", []))
            raise RuntimeError(
                "Local Z-Image stable-diffusion.cpp runtime was not found "
                f"(missing: {missing or 'sd-server.exe'}). "
                + str(info.get("install_hint", ""))
            )

    # --- paths / command ----------------------------------------------
    def _log_path(self) -> Path:
        path = self.root / "logs" / "zimage.log"
        path.parent.mkdir(parents=True, exist_ok=True)
        return path

    def _log(self, message: str) -> None:
        line = f"[imagegen] {message}"
        print(line, flush=True)
        try:
            with self._log_path().open("a", encoding="utf-8") as handle:
                handle.write(line + "\n")
        except OSError:
            pass

    def _log_tail(self, lines: int = 12) -> str:
        try:
            return " | ".join(
                line.strip() for line in tail_lines(self._log_path(), lines) if line.strip()
            )
        except Exception:  # noqa: BLE001
            return ""

    def _server_command(self, runtime_dir: Path, port: int) -> list[str]:
        paths = component_paths(self.models_dir, self.profile)
        missing = [str(path) for path in paths.values() if not path.is_file()]
        if missing:
            raise RuntimeError(
                "Z-Image model files are missing: "
                + ", ".join(missing)
                + ". Run imagegen action='download' or download the profile first."
            )
        command = [
            str(runtime_dir / "sd-server.exe"),
            "--listen-ip",
            "127.0.0.1",
            "--listen-port",
            str(port),
            "--diffusion-model",
            str(paths["diffusion"]),
            "--llm",
            str(paths["llm"]),
            "--vae",
            str(paths["vae"]),
            "--sampling-method",
            self.sampling_method,
            "--scheduler",
            self.scheduler,
            "--steps",
            str(self.default_steps),
            "--cfg-scale",
            str(self.cfg_scale),
            "--width",
            str(self.default_width),
            "--height",
            str(self.default_height),
            "--rng",
            self.rng,
            "--sampler-rng",
            self.sampler_rng,
        ]
        if self.offload_to_cpu:
            command.append("--offload-to-cpu")
        if self.threads > 0:
            command.extend(["--threads", str(self.threads)])
        return command

    def _choose_port(self) -> int:
        requested = int(self.server_port or 0)
        if requested > 0 and _port_is_free(requested):
            return requested
        return _free_port()

    # --- server lifecycle ---------------------------------------------
    def _process_alive(self) -> bool:
        proc = self._proc
        return bool(proc is not None and proc.poll() is None)

    def load(self, cancel_event=None) -> None:
        with self._lock:
            if self._loaded and self._process_alive():
                return
            if cancel_event is not None and cancel_event.is_set():
                raise RuntimeError("Image generation cancelled while loading the model.")
            self._cancel_event.clear()
            self._last_error = ""
            self.ensure_dependencies()
            runtime_dir = self._runtime_dir()
            if runtime_dir is None:
                self.ensure_dependencies()
                return
            self._log_fh_close()
            port = self._choose_port()
            base_url = f"http://127.0.0.1:{port}"
            command = self._server_command(runtime_dir, port)
            log_path = self._log_path()
            try:
                if len(tail_lines(log_path, ZIMAGE_LOG_MAX_LINES + 1)) > ZIMAGE_LOG_MAX_LINES:
                    trim_log_file(log_path, ZIMAGE_LOG_MAX_LINES)
            except Exception:  # noqa: BLE001
                pass
            log_fh = log_path.open("ab")
            stamp = time.strftime("%Y-%m-%d %H:%M:%S")
            log_fh.write(
                (
                    f"\n--- [{stamp}] starting sd-server for profile {self.profile} "
                    f"on port {port} (runtime {runtime_dir}) ---\n"
                ).encode("utf-8")
            )
            log_fh.flush()
            try:
                from ..proc import hidden_process_kwargs

                proc = subprocess.Popen(
                    command,
                    cwd=str(runtime_dir),
                    stdin=subprocess.DEVNULL,
                    stdout=log_fh,
                    stderr=subprocess.STDOUT,
                    **hidden_process_kwargs(),
                )
            except Exception:
                log_fh.close()
                raise
            self._proc = proc
            self._log_fh = log_fh
            self._port = port
            self._base_url = base_url
            self._loaded = True
            self._log(
                f"starting sd-server: profile {self.profile}, port {port}, "
                f"runtime {runtime_dir}"
            )
            try:
                self._wait_until_ready(proc, cancel_event)
            except Exception:
                self._stop_process()
                raise
            self._log(f"Z-Image sd-server ready on {base_url} (pid {proc.pid})")

    def _wait_until_ready(self, proc: subprocess.Popen[Any], cancel_event=None) -> None:
        deadline = time.monotonic() + self.server_start_timeout_s
        last_error = ""
        last_log_at = 0.0
        while time.monotonic() < deadline:
            if (cancel_event is not None and cancel_event.is_set()) or self._cancel_event.is_set():
                raise RuntimeError("Image generation cancelled while loading the model.")
            exit_code = proc.poll()
            if exit_code is not None:
                tail = self._log_tail()
                self._last_error = f"sd-server exited with code {exit_code}"
                raise RuntimeError(
                    f"sd-server exited with code {exit_code} before becoming ready. "
                    f"Log tail: {tail}"
                )
            ready, reason = check_server_ready(self._base_url, timeout=0.8)
            if ready:
                return
            last_error = reason
            now = time.monotonic()
            if now - last_log_at >= 15.0:
                last_log_at = now
                elapsed = int(self.server_start_timeout_s - max(0.0, deadline - now))
                self._log(
                    f"waiting for sd-server on {self._base_url} ({elapsed}s/"
                    f"{int(self.server_start_timeout_s)}s; last probe: {reason})"
                )
            time.sleep(0.2)
        self._last_error = f"sd-server not ready within {self.server_start_timeout_s:.0f}s"
        raise TimeoutError(
            f"sd-server did not become ready within {self.server_start_timeout_s:.0f}s "
            f"(last probe: {last_error}). Log tail: {self._log_tail()}"
        )

    def _log_fh_close(self) -> None:
        handle = self._log_fh
        self._log_fh = None
        if handle is not None:
            try:
                handle.close()
            except Exception:  # noqa: BLE001
                pass

    def _stop_process(self) -> None:
        proc = self._proc
        self._proc = None
        self._loaded = False
        self._port = 0
        self._base_url = ""
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=8.0)
            except Exception:  # noqa: BLE001
                try:
                    proc.kill()
                    proc.wait(timeout=5.0)
                except Exception:  # noqa: BLE001
                    pass
        self._log_fh_close()

    def unload(self) -> None:
        with self._lock:
            if self._proc is None and not self._loaded:
                return
            self._stop_process()
            self._log("Z-Image sd-server stopped; memory freed.")

    def is_loaded(self) -> bool:
        with self._lock:
            return bool(self._loaded and self._process_alive())

    def status(self) -> dict[str, Any]:
        with self._lock:
            loaded = bool(self._loaded and self._process_alive())
            proc = self._proc
            pid = proc.pid if loaded and proc is not None else None
            return {
                "backend": self.name,
                "loaded": loaded,
                "device": "cuda",
                "dtype": "gguf",
                "runtime_dir": str(self._runtime_dir() or ""),
                "server_url": self._base_url if loaded else "",
                "server_port": self._port if loaded else None,
                "server_pid": pid,
                "error": self._last_error if not self.runtime_available() else "",
            }

    def close(self) -> None:
        try:
            self.unload()
        except Exception:  # noqa: BLE001
            pass

    def cancel(self) -> None:
        self._cancel_event.set()

    # --- generation ----------------------------------------------------
    def generate(
        self,
        request: LocalGenerationRequest,
        cancel_event=None,
    ) -> ImageGenerationResult:
        with self._lock:
            if self._proc is None or not self._process_alive() or not self._base_url:
                self.load(cancel_event=cancel_event)
            base_url = self._base_url
        if not base_url:
            raise RuntimeError("Z-Image sd-server is not running.")
        if (cancel_event is not None and cancel_event.is_set()) or self._cancel_event.is_set():
            raise RuntimeError("Image generation cancelled.")
        self._cancel_event.clear()

        endpoint = "/sdapi/v1/txt2img"
        payload: dict[str, Any] = {
            "prompt": request.prompt,
            "negative_prompt": request.negative_prompt or "",
            "steps": int(request.steps),
            "width": int(request.width),
            "height": int(request.height),
            "cfg_scale": float(self.cfg_scale),
            "sampler_name": self.sampling_method,
            "scheduler": self.scheduler,
            "seed": int(request.seed),
            "batch_size": 1,
            "n": 1,
        }
        if request.reference_image is not None:
            try:
                raw = Path(request.reference_image).read_bytes()
            except OSError as exc:
                raise RuntimeError(
                    f"Could not read reference image {request.reference_image}: {exc}"
                ) from exc
            endpoint = "/sdapi/v1/img2img"
            payload["init_images"] = [base64.b64encode(raw).decode("ascii")]
            payload["denoising_strength"] = float(request.strength)

        self._log(
            f"{'img2img' if request.reference_image is not None else 'txt2img'} "
            f"({self.profile}, {request.width}x{request.height}, steps={request.steps})"
        )
        started = time.monotonic()
        holder: dict[str, Any] = {}

        def post() -> None:
            try:
                import httpx

                holder["response"] = httpx.post(
                    base_url + endpoint,
                    json=payload,
                    timeout=self.generation_timeout_s,
                )
            except BaseException as exc:  # noqa: BLE001
                holder["error"] = exc

        worker = threading.Thread(target=post, daemon=True, name="mydive-sdcpp-request")
        worker.start()
        while worker.is_alive():
            if (cancel_event is not None and cancel_event.is_set()) or self._cancel_event.is_set():
                self._stop_process()
                worker.join(timeout=1.0)
                raise RuntimeError("Image generation cancelled.")
            worker.join(timeout=0.05)
        if "error" in holder:
            exc = holder["error"]
            tail = self._log_tail()
            raise RuntimeError(
                f"Z-Image sd-server request failed: {type(exc).__name__}: {exc}"
                + (f" (log tail: {tail})" if tail else "")
            )
        response = holder.get("response")
        if response is None:
            raise RuntimeError("Z-Image sd-server returned no response.")
        if response.status_code != 200:
            detail = response.text[:500]
            try:
                body = response.json()
                if isinstance(body, dict):
                    detail = str(body.get("error") or body.get("message") or detail)
            except Exception:  # noqa: BLE001
                pass
            raise RuntimeError(
                f"Z-Image sd-server error (HTTP {response.status_code}): {detail}"
            )
        try:
            body = response.json()
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError(f"Z-Image sd-server returned invalid JSON: {exc}") from exc
        images = body.get("images") if isinstance(body, dict) else None
        if not isinstance(images, list) or not images:
            raise RuntimeError("Z-Image sd-server returned no images.")
        try:
            data = base64.b64decode(str(images[0]))
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError(f"Z-Image sd-server returned invalid image data: {exc}") from exc
        if not data:
            raise RuntimeError("Z-Image sd-server returned empty image data.")
        actual_seed = int(request.seed)
        info_raw = body.get("info") if isinstance(body, dict) else None
        if isinstance(info_raw, str):
            try:
                info = json.loads(info_raw)
                seeds = info.get("all_seeds") if isinstance(info, dict) else None
                if isinstance(seeds, list) and seeds:
                    actual_seed = int(seeds[0])
            except Exception:  # noqa: BLE001
                pass
        elapsed = round(time.monotonic() - started, 2)
        width, height = int(request.width), int(request.height)
        try:
            from PIL import Image

            with Image.open(io.BytesIO(data)) as image:
                width, height = int(image.width), int(image.height)
        except Exception:  # noqa: BLE001
            pass
        return ImageGenerationResult(
            data=data,
            mime="image/png",
            prompt=request.prompt,
            width=width,
            height=height,
            seed=actual_seed,
            provider="zimage",
            mode="loaded",
            meta={
                "backend": self.name,
                "profile": self.profile,
                "server_url": base_url,
                "server_port": self._port,
                "steps": int(request.steps),
                "cfg_scale": float(self.cfg_scale),
                "elapsed_s": elapsed,
                "reference_image": request.reference_image is not None,
                "strength": float(request.strength)
                if request.reference_image is not None
                else None,
                "server_loaded": True,
            },
        )


__all__ = [
    "DEFAULT_GENERATION_TIMEOUT_S",
    "DEFAULT_SERVER_START_TIMEOUT_S",
    "RUNTIME_FILES",
    "SdCppBackend",
    "check_server_ready",
    "find_runtime_dir",
    "runtime_candidates",
    "sdcpp_runtime_status",
]
