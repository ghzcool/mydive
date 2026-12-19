"""Local Z-Image provider backed by stable-diffusion.cpp (sd-cli / sd-server)."""

from __future__ import annotations

import base64
import io
import random
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

from ..log_files import tail_lines, trim_log_file
from .base import ImageClient, ImageGenerationResult, clamp_pixels
from .zimage_models import (
    DEFAULT_ZIMAGE_PROFILE,
    component_paths,
    download_profile,
    format_bytes,
    get_download_state,
    is_model_ready,
    resolve_profile,
)

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_RUNTIME_FILES = ("sd-cli.exe", "sd-server.exe")
ZIMAGE_LOG_MAX_LINES = 2000


def bundled_runtime_candidates(root: Path | None = None) -> list[Path]:
    """Return candidate folders for the stable-diffusion.cpp runtime (bundled first)."""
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
    repo_root = Path(__file__).resolve().parents[3]
    if root is not None:
        candidates.append(Path(root) / "packaging" / "sdcpp")
        candidates.append(Path(root) / "sdcpp")
        candidates.append(Path(root) / "models" / "sdcpp")
    candidates.append(repo_root / "packaging" / "sdcpp")
    unique: list[Path] = []
    seen: set[str] = set()
    for candidate in candidates:
        key = str(candidate)
        if key not in seen:
            seen.add(key)
            unique.append(candidate)
    return unique


def _runtime_ok(path: Path) -> bool:
    return path.is_dir() and all((path / name).is_file() for name in _RUNTIME_FILES)


def find_runtime_dir(root: Path | None = None, explicit: str | Path | None = None) -> Path | None:
    """Resolve stable-diffusion.cpp runtime: explicit config path, else bundled locations."""
    raw = str(explicit or "").strip()
    if raw and raw.lower() not in {"auto", "bundled"}:
        path = Path(raw).expanduser()
        if not path.is_absolute() and root is not None:
            path = Path(root) / path
        if _runtime_ok(path):
            return path
    for candidate in bundled_runtime_candidates(root):
        if _runtime_ok(candidate):
            return candidate
    return None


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
    if text in {"loaded", "load", "keep_loaded", "persistent", "server", "fast", "загруженная"}:
        return "loaded"
    raise ValueError("mode must be one of: auto, one_off, loaded")


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


class ZImageClient(ImageClient):
    """Z-Image-Turbo via stable-diffusion.cpp GPU/CPU runtime.

    Modes:
    - ``one_off``: run ``sd-cli.exe`` (loads models, generates, exits/unloads).
    - ``loaded``: start/reuse ``sd-server.exe`` with the models kept in memory,
      generating through ``POST /sdapi/v1/txt2img`` (faster subsequent images).
    - ``auto``: reuse a running server if present, otherwise one-off.
    """

    name = "zimage"

    def __init__(self, options: dict[str, Any] | None = None):
        super().__init__(options)
        self.options = dict(options or {})
        self.model_profile = resolve_profile(self.options.get("model_profile", DEFAULT_ZIMAGE_PROFILE))
        self.models_dir = self.resolve_path(self.options.get("models_dir", "models"))
        raw_runtime = str(self.options.get("runtime_dir", "") or "").strip()
        self._explicit_runtime_dir = (
            raw_runtime if raw_runtime.lower() not in {"auto", "bundled"} else ""
        )
        resolved_runtime = find_runtime_dir(self.root, raw_runtime)
        if resolved_runtime is not None:
            self.runtime_dir = resolved_runtime
        elif self._explicit_runtime_dir:
            self.runtime_dir = self.resolve_path(self._explicit_runtime_dir)
        else:
            candidates = bundled_runtime_candidates(self.root)
            self.runtime_dir = candidates[0] if candidates else self.root / "sdcpp"
        self.default_width = _normalize_dimension(self.options.get("width", 512), 512, "width")
        self.default_height = _normalize_dimension(self.options.get("height", 512), 512, "height")
        self.default_steps = max(1, min(100, int(self.options.get("steps", 9) or 9)))
        self.max_pixels = max(0, int(self.options.get("max_pixels", 0) or 0))
        self.cfg_scale = float(self.options.get("cfg_scale", 1.0) if self.options.get("cfg_scale", 1.0) is not None else 1.0)
        self.sampling_method = str(self.options.get("sampling_method", "res_multistep") or "res_multistep")
        self.scheduler = str(self.options.get("scheduler", "simple") or "simple")
        self.rng = str(self.options.get("rng", "cuda") or "cuda")
        self.sampler_rng = str(self.options.get("sampler_rng", "cuda") or "cuda")
        self.offload_to_cpu = bool(self.options.get("offload_to_cpu", True))
        self.threads = int(self.options.get("threads", 0) or 0)
        self.server_port = int(self.options.get("server_port", 0) or 0)
        self.server_start_timeout_s = float(self.options.get("server_start_timeout_s", 180) or 180)
        self.generation_timeout_s = float(self.options.get("generation_timeout_s", 600) or 600)

        self._state_lock = threading.RLock()
        self._gen_lock = threading.Lock()
        self._proc: subprocess.Popen[bytes] | None = None
        self._server_port: int | None = None
        self._server_key: tuple[str, str] | None = None
        self._server_log_fh: Any = None
        self._active_proc: subprocess.Popen[bytes] | None = None
        self._cancel_event = threading.Event()

    # --- status / paths ------------------------------------------------
    def _exe(self, name: str) -> Path:
        return self.runtime_dir / name

    def _check_runtime(self) -> None:
        missing = [
            name
            for name in ("sd-cli.exe", "sd-server.exe")
            if not self._exe(name).is_file()
        ]
        if missing:
            if self._explicit_runtime_dir:
                hint = (
                    "Set images.zimage.runtime_dir to a folder with sd-cli.exe, sd-server.exe, "
                    "stable-diffusion.dll and the CUDA/cuBLAS DLLs, or clear it to use the bundled runtime."
                )
            else:
                hint = "Download/update resources (the runtime is in the resources release) or set images.zimage.runtime_dir explicitly."
            raise RuntimeError(
                f"stable-diffusion.cpp runtime not found in '{self.runtime_dir}' "
                f"(missing: {', '.join(missing)}). {hint}"
            )

    def _paths(self) -> dict[str, Path]:
        return component_paths(self.models_dir, self.model_profile)

    def _server_alive(self) -> bool:
        proc = self._proc
        return bool(proc is not None and proc.poll() is None and self._server_port)

    def _model_state(self) -> dict[str, Any]:
        return get_download_state(self.models_dir, self.model_profile)

    def _apply_resolution_limit(self, width: int, height: int) -> tuple[int, int]:
        """Fit width/height into the max_pixels budget preserving aspect ratio (multiples of 16)."""
        if self.max_pixels <= 0:
            return width, height
        limit = max(4096, self.max_pixels)
        w, h = clamp_pixels(width, height, limit)
        # Keep Z-Image dimensions multiples of 16 while never exceeding the pixel budget.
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
        with self._state_lock:
            loaded = self._server_alive()
            port = self._server_port if loaded else None
            proc_pid = self._proc.pid if loaded and self._proc is not None else None
        model = self._model_state()
        return {
            "provider": "zimage",
            "model_profile": self.model_profile,
            "models_dir": str(self.models_dir),
            "runtime_dir": str(self.runtime_dir),
            "runtime_bundled": not bool(self._explicit_runtime_dir),
            "runtime_ok": self._exe("sd-cli.exe").is_file() and self._exe("sd-server.exe").is_file(),
            "model_ready": bool(model.get("state") == "ready"),
            "model_state": model.get("state", "missing"),
            "downloaded_bytes": int(model.get("downloaded", 0) or 0),
            "total_bytes": int(model.get("total", 0) or 0),
            "error": str(model.get("error", "") or ""),
            "loaded": loaded,
            "server_port": port,
            "server_pid": proc_pid,
            "max_pixels": self.max_pixels,
            "max_resolution": self.max_pixels,  # backwards-compatible alias
            "modes": ["one_off", "loaded", "auto"],
            "defaults": {
                "width": self.default_width,
                "height": self.default_height,
                "steps": self.default_steps,
                "cfg_scale": self.cfg_scale,
                "sampling_method": self.sampling_method,
                "scheduler": self.scheduler,
                "max_pixels": self.max_pixels,
            },
        }

    # --- model files ---------------------------------------------------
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

    # --- persistent server lifecycle ----------------------------------
    def _log_path(self) -> Path:
        path = self.root / "logs" / "zimage.log"
        path.parent.mkdir(parents=True, exist_ok=True)
        return path

    def _server_command(self, port: int, paths: dict[str, Path]) -> list[str]:
        cmd = [
            str(self._exe("sd-server.exe")),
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
            cmd.append("--offload-to-cpu")
        if self.threads > 0:
            cmd += ["--threads", str(self.threads)]
        return cmd

    def load_model(self) -> str:
        """Start the background sd-server and wait until it accepts requests."""
        with self._gen_lock:
            return self._load_model_locked()

    def _load_model_locked(self) -> str:
        self._check_runtime()
        if not is_model_ready(self.models_dir, self.model_profile):
            self.download_model()
        key = (self.model_profile, str(self.models_dir))
        with self._state_lock:
            if self._server_alive() and self._server_key == key:
                return (
                    f"Z-Image model '{self.model_profile}' is already loaded "
                    f"(server 127.0.0.1:{self._server_port})."
                )
        if self._server_alive():
            self._unload_locked()
        paths = self._paths()
        port = self.server_port if self.server_port > 0 else _free_port()
        log_path = self._log_path()
        if len(tail_lines(log_path, ZIMAGE_LOG_MAX_LINES + 1)) > ZIMAGE_LOG_MAX_LINES:
            trim_log_file(log_path, ZIMAGE_LOG_MAX_LINES)
        log_fh = log_path.open("ab")
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        log_fh.write(
            f"\n--- [{stamp}] starting sd-server for profile {self.model_profile} on port {port} ---\n".encode(
                "utf-8"
            )
        )
        log_fh.flush()
        cmd = self._server_command(port, paths)
        self._cancel_event.clear()
        try:
            proc = subprocess.Popen(
                cmd,
                cwd=str(self.runtime_dir),
                stdout=log_fh,
                stderr=subprocess.STDOUT,
                creationflags=_CREATE_NO_WINDOW,
            )
        except Exception:
            log_fh.close()
            raise
        with self._state_lock:
            self._proc = proc
            self._server_port = port
            self._server_key = key
            self._server_log_fh = log_fh
        import httpx

        deadline = time.monotonic() + max(5.0, self.server_start_timeout_s)
        url = f"http://127.0.0.1:{port}/sdapi/v1/options"
        last_error = ""
        while time.monotonic() < deadline:
            if self._cancel_event.is_set():
                self._unload_locked()
                raise RuntimeError("Image generation cancelled while loading the model.")
            if proc.poll() is not None:
                tail = self._log_tail()
                self._unload_locked()
                raise RuntimeError(
                    f"sd-server exited with code {proc.returncode} before becoming ready. "
                    f"Log tail: {tail}"
                )
            try:
                response = httpx.get(url, timeout=1.0)
                if response.status_code == 200:
                    print(
                        f"[imagegen] Z-Image server ready on 127.0.0.1:{port} (profile {self.model_profile})",
                        flush=True,
                    )
                    return (
                        f"Z-Image model '{self.model_profile}' loaded in background server "
                        f"127.0.0.1:{port}; repeated generations will be faster. "
                        "Call imagegen action='unload' when finished to free memory."
                    )
            except Exception as exc:  # noqa: BLE001 - server still starting
                last_error = f"{type(exc).__name__}: {exc}"
            time.sleep(0.4)
        self._unload_locked()
        raise RuntimeError(
            f"sd-server did not become ready within {self.server_start_timeout_s:.0f}s "
            f"(last error: {last_error})."
        )

    def _log_tail(self, lines: int = 12) -> str:
        try:
            return " | ".join(line.strip() for line in tail_lines(self._log_path(), lines) if line.strip())
        except Exception:  # noqa: BLE001
            return ""

    def _unload_locked(self) -> str:
        with self._state_lock:
            proc = self._proc
            log_fh = self._server_log_fh
            self._proc = None
            self._server_port = None
            self._server_key = None
            self._server_log_fh = None
        if proc is None or proc.poll() is not None:
            if log_fh is not None:
                try:
                    log_fh.close()
                except Exception:  # noqa: BLE001
                    pass
            return "Z-Image model is not loaded."
        proc.terminate()
        try:
            proc.wait(timeout=8.0)
        except Exception:  # noqa: BLE001
            proc.kill()
            try:
                proc.wait(timeout=5.0)
            except Exception:  # noqa: BLE001
                pass
        if log_fh is not None:
            try:
                log_fh.close()
            except Exception:  # noqa: BLE001
                pass
        print("[imagegen] Z-Image server stopped; model unloaded.", flush=True)
        return "Z-Image model unloaded (server stopped, memory freed)."

    def unload_model(self) -> str:
        with self._gen_lock:
            return self._unload_locked()

    def close(self) -> None:
        try:
            with self._gen_lock:
                self._unload_locked()
        except Exception:  # noqa: BLE001 - cleanup must not raise
            pass

    def cancel(self) -> None:
        self._cancel_event.set()
        proc = self._active_proc
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
            except Exception:  # noqa: BLE001
                pass
        port = self._server_port
        if port:
            try:
                import httpx

                httpx.post(f"http://127.0.0.1:{port}/sdapi/v1/interrupt", timeout=1.5)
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
    ) -> ImageGenerationResult:
        text = str(prompt or "").strip()
        if not text:
            raise ValueError("prompt must not be empty")
        w = _normalize_dimension(width, self.default_width, "width")
        h = _normalize_dimension(height, self.default_height, "height")
        w, h = self._apply_resolution_limit(w, h)
        step_count = max(1, min(100, int(steps if steps is not None else self.default_steps)))
        actual_seed = (
            int(seed)
            if seed is not None
            else random.randrange(0, 2**31 - 1)
        )
        chosen_mode = _normalize_mode(mode)
        negative = str(negative_prompt or "")

        with self._gen_lock:
            if chosen_mode == "auto":
                chosen_mode = "loaded" if self._server_alive() else "one_off"
            if chosen_mode == "loaded":
                self._load_model_locked()
                return self._generate_with_server(
                    text, w, h, step_count, actual_seed, negative
                )
            # One-off: make sure a persistent server is not holding VRAM/RAM.
            if self._server_alive():
                self._unload_locked()
            self._check_runtime()
            if not is_model_ready(self.models_dir, self.model_profile):
                self.download_model()
            return self._generate_with_cli(
                text, w, h, step_count, actual_seed, negative
            )

    def _generate_with_server(
        self,
        prompt: str,
        width: int,
        height: int,
        steps: int,
        seed: int,
        negative_prompt: str,
    ) -> ImageGenerationResult:
        import httpx

        with self._state_lock:
            port = self._server_port
        if not port:
            raise RuntimeError("sd-server is not running")
        payload = {
            "prompt": prompt,
            "negative_prompt": negative_prompt,
            "steps": int(steps),
            "width": int(width),
            "height": int(height),
            "cfg_scale": float(self.cfg_scale),
            "sampler_name": self.sampling_method,
            "scheduler": self.scheduler,
            "seed": int(seed),
            "batch_size": 1,
        }
        self._cancel_event.clear()
        started = time.monotonic()
        try:
            response = httpx.post(
                f"http://127.0.0.1:{port}/sdapi/v1/txt2img",
                json=payload,
                timeout=self.generation_timeout_s,
            )
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError(f"Z-Image server request failed: {type(exc).__name__}: {exc}") from exc
        if response.status_code != 200:
            detail = response.text[:500]
            try:
                body = response.json()
                if isinstance(body, dict):
                    detail = str(body.get("error") or body.get("message") or detail)
            except Exception:  # noqa: BLE001
                pass
            raise RuntimeError(f"Z-Image server error (HTTP {response.status_code}): {detail}")
        try:
            body = response.json()
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError(f"Z-Image server returned invalid JSON: {exc}") from exc
        images = body.get("images") if isinstance(body, dict) else None
        if not isinstance(images, list) or not images:
            raise RuntimeError("Z-Image server returned no images.")
        try:
            data = base64.b64decode(images[0])
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError(f"Z-Image server returned invalid image data: {exc}") from exc
        actual_seed = seed
        info_raw = body.get("info") if isinstance(body, dict) else None
        if isinstance(info_raw, str):
            try:
                import json

                info = json.loads(info_raw)
                seeds = info.get("all_seeds") if isinstance(info, dict) else None
                if isinstance(seeds, list) and seeds:
                    actual_seed = int(seeds[0])
            except Exception:  # noqa: BLE001
                pass
        elapsed = round(time.monotonic() - started, 2)
        w, h = _image_size(data, width, height)
        return ImageGenerationResult(
            data=data,
            mime="image/png",
            prompt=prompt,
            width=w,
            height=h,
            seed=actual_seed,
            provider="zimage",
            mode="loaded",
            meta={
                "profile": self.model_profile,
                "server_port": port,
                "steps": steps,
                "cfg_scale": self.cfg_scale,
                "elapsed_s": elapsed,
                "server_loaded": True,
            },
        )

    def _cli_command(
        self,
        prompt: str,
        width: int,
        height: int,
        steps: int,
        seed: int,
        negative_prompt: str,
        output_path: Path,
        paths: dict[str, Path],
    ) -> list[str]:
        cmd = [
            str(self._exe("sd-cli.exe")),
            "--diffusion-model",
            str(paths["diffusion"]),
            "--llm",
            str(paths["llm"]),
            "--vae",
            str(paths["vae"]),
            "-p",
            prompt,
            "-W",
            str(width),
            "-H",
            str(height),
            "--steps",
            str(steps),
            "--cfg-scale",
            str(self.cfg_scale),
            "--seed",
            str(seed),
            "--sampling-method",
            self.sampling_method,
            "--scheduler",
            self.scheduler,
            "--rng",
            self.rng,
            "--sampler-rng",
            self.sampler_rng,
            "-o",
            str(output_path),
        ]
        if negative_prompt:
            cmd += ["-n", negative_prompt]
        if self.offload_to_cpu:
            cmd.append("--offload-to-cpu")
        if self.threads > 0:
            cmd += ["--threads", str(self.threads)]
        return cmd

    def _generate_with_cli(
        self,
        prompt: str,
        width: int,
        height: int,
        steps: int,
        seed: int,
        negative_prompt: str,
    ) -> ImageGenerationResult:
        paths = self._paths()
        tmpdir = Path(tempfile.mkdtemp(prefix="mydive-zimage-"))
        output_path = tmpdir / "output.png"
        log_path = tmpdir / "sd-cli.log"
        cmd = self._cli_command(
            prompt, width, height, steps, seed, negative_prompt, output_path, paths
        )
        self._cancel_event.clear()
        started = time.monotonic()
        print(f"[imagegen] one-off Z-Image generation ({self.model_profile}, {width}x{height}, steps={steps})", flush=True)
        with log_path.open("wb") as log_fh:
            try:
                proc = subprocess.Popen(
                    cmd,
                    cwd=str(self.runtime_dir),
                    stdout=log_fh,
                    stderr=subprocess.STDOUT,
                    creationflags=_CREATE_NO_WINDOW,
                )
            except Exception as exc:  # noqa: BLE001
                raise RuntimeError(
                    f"Failed to start sd-cli.exe: {type(exc).__name__}: {exc}"
                ) from exc
            self._active_proc = proc
            try:
                deadline = time.monotonic() + self.generation_timeout_s
                while proc.poll() is None:
                    if self._cancel_event.is_set():
                        proc.terminate()
                        try:
                            proc.wait(timeout=5.0)
                        except Exception:  # noqa: BLE001
                            proc.kill()
                        raise RuntimeError("Image generation cancelled.")
                    if time.monotonic() > deadline:
                        proc.kill()
                        raise RuntimeError(
                            f"sd-cli timed out after {self.generation_timeout_s:.0f}s."
                        )
                    time.sleep(0.2)
                code = proc.returncode
            finally:
                self._active_proc = None
        if code != 0:
            tail = ""
            try:
                tail = " | ".join(
                    line.strip()
                    for line in tail_lines(log_path, 8)
                    if line.strip()
                )
            except Exception:  # noqa: BLE001
                pass
            raise RuntimeError(f"sd-cli failed (exit {code}): {tail}")
        if not output_path.is_file():
            raise RuntimeError("sd-cli finished without producing an output image.")
        data = output_path.read_bytes()
        elapsed = round(time.monotonic() - started, 2)
        w, h = _image_size(data, width, height)
        try:
            import shutil

            shutil.rmtree(tmpdir, ignore_errors=True)
        except Exception:  # noqa: BLE001
            pass
        return ImageGenerationResult(
            data=data,
            mime="image/png",
            prompt=prompt,
            width=w,
            height=h,
            seed=seed,
            provider="zimage",
            mode="one_off",
            meta={
                "profile": self.model_profile,
                "steps": steps,
                "cfg_scale": self.cfg_scale,
                "elapsed_s": elapsed,
                "server_loaded": False,
            },
        )


def _image_size(data: bytes, fallback_w: int, fallback_h: int) -> tuple[int, int]:
    try:
        from PIL import Image

        with Image.open(io.BytesIO(data)) as image:
            return int(image.width), int(image.height)
    except Exception:  # noqa: BLE001
        return int(fallback_w), int(fallback_h)
