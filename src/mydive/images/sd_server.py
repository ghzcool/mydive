"""Fallback local stable-diffusion.cpp ``sd-server`` backend for Z-Image.

The primary Z-Image runtime is the in-process diffusers backend.  When the
optional diffusers packages are not installed (or cannot be imported in a frozen
build), MyDive can use a local ``sd-server.exe`` process instead.  Startup is
done directly with a hidden background process (parsing the arguments from a
nearby ``server.bat`` when present) and readiness is detected through ``GET /``
or ``GET /v1/models``.  ``/health`` and ``/capabilities`` are not required and
404 responses there are ignored.
"""

from __future__ import annotations

import base64
import io
import json
import os
import re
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

DEFAULT_SERVER_PORT = 4321
DEFAULT_SERVER_START_TIMEOUT_S = 360.0
DEFAULT_GENERATION_TIMEOUT_S = 600.0
ZIMAGE_LOG_MAX_LINES = 2000


def _candidate_runtime_dirs(root: Path) -> list[Path]:
    root = Path(root).expanduser()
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
    candidates.extend(
        [
            root / "sdcpp",
            root / "packaging" / "sdcpp",
            root / "models" / "sdcpp",
        ]
    )
    # External local z-image-cpp checkouts (development/power-user fallback).
    parents = [root.parent, root.parent / "ai-world"]
    for parent in parents:
        candidates.extend(
            [
                parent / "z-image-cpp" / "sdcpp",
                parent / "z-image-cpp",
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


def _has_runtime(path: Path) -> bool:
    return path.is_dir() and (path / "sd-server.exe").is_file()


def find_runtime_dir(root: Path, explicit: str = "") -> Path | None:
    """Locate a folder containing ``sd-server.exe`` (explicit config wins)."""
    raw = str(explicit or "").strip()
    if raw and raw.lower() not in {"auto", "bundled"}:
        path = Path(raw).expanduser()
        if not path.is_absolute():
            path = Path(root).expanduser() / path
        if path.is_file():
            path = path.parent
        if _has_runtime(path):
            return path
        if _has_runtime(path / "sdcpp"):
            return path / "sdcpp"
        return None
    for candidate in _candidate_runtime_dirs(Path(root)):
        if _has_runtime(candidate):
            return candidate
        if _has_runtime(candidate / "sdcpp"):
            return candidate / "sdcpp"
    return None


def find_server_bat(runtime_dir: Path) -> Path | None:
    runtime_dir = Path(runtime_dir)
    for candidate in (
        runtime_dir.parent / "server.bat",
        runtime_dir / "server.bat",
    ):
        if candidate.is_file():
            return candidate
    return None


def _tokenize_batch_line(line: str) -> list[str]:
    tokens = re.findall(r'"[^"]*"|\'[^\']*\'|\S+', line.strip())
    cleaned: list[str] = []
    for token in tokens:
        token = token.strip()
        if len(token) >= 2 and token[0] == token[-1] and token[0] in "\"'":
            token = token[1:-1]
        if token:
            cleaned.append(token)
    return cleaned


def parse_server_bat(bat_path: Path) -> list[str] | None:
    """Extract sd-server arguments from ``server.bat`` without executing cmd.exe."""
    try:
        lines = Path(bat_path).read_text(encoding="utf-8-sig", errors="replace").splitlines()
    except OSError:
        return None
    for line in lines:
        tokens = _tokenize_batch_line(line)
        if not tokens:
            continue
        lowered = [token.lower() for token in tokens]
        exe_index = None
        for index, token in enumerate(lowered):
            base = token.replace("\\", "/").rsplit("/", 1)[-1]
            if base in {"sd-server", "sd-server.exe"}:
                exe_index = index
                break
        if exe_index is None:
            continue
        args = tokens[exe_index + 1 :]
        if args:
            return args
    return None


def _strip_option(args: list[str], option: str) -> tuple[list[str], str | None]:
    result: list[str] = []
    found: str | None = None
    option_lower = option.lower()
    index = 0
    while index < len(args):
        token = str(args[index])
        lower = token.lower()
        if lower == option_lower:
            if index + 1 < len(args):
                found = str(args[index + 1])
            index += 2
            continue
        if lower.startswith(option_lower + "="):
            found = token.split("=", 1)[1]
            index += 1
            continue
        result.append(token)
        index += 1
    return result, found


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


def _free_port(host: str = "127.0.0.1") -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind((host, 0))
        return int(sock.getsockname()[1])


def check_server_ready(base_url: str, *, timeout: float = 1.5) -> tuple[bool, str]:
    """Probe readiness via GET / or GET /v1/models.

    ``/health`` and ``/capabilities`` are intentionally not used: sd-server
    implementations may return 404 for them and that is not an error.
    """
    import httpx

    base = str(base_url or "").rstrip("/")
    if not base:
        return False, "empty server URL"
    last_error = ""
    for path in ("/", "/v1/models"):
        try:
            response = httpx.get(base + path, timeout=max(0.2, float(timeout)))
        except Exception as exc:  # noqa: BLE001
            last_error = f"{path}: {type(exc).__name__}: {exc}"
            continue
        if response.status_code == 200:
            return True, f"{path} 200"
        last_error = f"{path}: HTTP {response.status_code}"
    return False, last_error or "server is not ready"


class SdServerBackend(LocalImageBackend):
    """starts/reuses a local stable-diffusion.cpp HTTP server on loopback."""

    name = "sd_server"

    def __init__(
        self,
        options: dict[str, Any],
        profile: str,
        models_dir: Path,
        root: Path,
    ):
        self.options = dict(options or {})
        self.profile = str(profile)
        self.models_dir = Path(models_dir)
        self.root = Path(root)
        self.runtime_dir = find_runtime_dir(self.root, str(self.options.get("runtime_dir", "") or ""))
        self.requested_port = self._int_option("server_port", DEFAULT_SERVER_PORT)
        self.start_timeout_s = max(0.1, self._float_option("server_start_timeout_s", DEFAULT_SERVER_START_TIMEOUT_S))
        self.generation_timeout_s = max(
            5.0, self._float_option("generation_timeout_s", DEFAULT_GENERATION_TIMEOUT_S)
        )
        self.sampling_method = str(self.options.get("sampling_method", "res_multistep") or "res_multistep")
        self.scheduler = str(self.options.get("scheduler", "simple") or "simple")
        self.rng = str(self.options.get("rng", "cuda") or "cuda")
        self.sampler_rng = str(self.options.get("sampler_rng", "cuda") or "cuda")
        self.offload_to_cpu = bool(self.options.get("offload_to_cpu", True))
        self.default_steps = max(1, min(100, int(self.options.get("steps", 9) or 9)))
        self.cfg_scale = float(
            self.options.get("cfg_scale", 1.0)
            if self.options.get("cfg_scale", 1.0) is not None
            else 1.0
        )
        self.threads = int(self.options.get("threads", 0) or 0)
        self._lock = threading.RLock()
        self._proc: subprocess.Popen[Any] | None = None
        self._port: int = 0
        self._base_url = ""
        self._external = False
        self._loaded = False
        self._log_fh: Any = None
        self._cancel_event = threading.Event()
        self._last_error = ""

    def _int_option(self, name: str, default: int) -> int:
        raw = self.options.get(name, default)
        if raw in (None, ""):
            return int(default)
        try:
            return int(raw)
        except (TypeError, ValueError):
            return int(default)

    def _float_option(self, name: str, default: float) -> float:
        raw = self.options.get(name, default)
        if raw in (None, ""):
            return float(default)
        try:
            return float(raw)
        except (TypeError, ValueError):
            return float(default)

    def runtime_available(self) -> bool:
        return self.runtime_dir is not None and (self.runtime_dir / "sd-server.exe").is_file()

    def capabilities(self) -> dict[str, Any]:
        return {
            "text_to_image": True,
            "reference_image": False,
            "batch": True,
            "load_unload": True,
        }

    def dependency_status(self) -> dict[str, Any]:
        available = self.runtime_available()
        missing = [] if available else ["sd-server.exe"]
        hint = (
            "Set images.zimage.runtime_dir to a folder containing sd-server.exe, or place "
            "the stable-diffusion.cpp runtime in sdcpp/ next to the app."
        )
        return {
            "runtime": "sd_server",
            "available": available,
            "missing": missing,
            "install_hint": hint,
            "runtime_dir": str(self.runtime_dir or ""),
            "base_url": self._base_url,
            "port": self._port,
            "error": self._last_error if not available else "",
        }

    def ensure_dependencies(self) -> None:
        if not self.runtime_available():
            raise RuntimeError(
                "Local Z-Image sd-server runtime was not found "
                f"(runtime_dir={self.runtime_dir or self.root / 'sdcpp'}). "
                "Place sd-server.exe in sdcpp/ or set images.zimage.runtime_dir. "
                "Alternatively install the optional diffusers runtime in Settings -> "
                "«Генерация изображений»."
            )

    # --- paths / command construction ---------------------------------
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

    def _log_tail(self, lines: int = 16) -> str:
        try:
            return " | ".join(
                line.strip() for line in tail_lines(self._log_path(), lines) if line.strip()
            )
        except Exception:  # noqa: BLE001
            return ""

    def _command(self, port: int) -> list[str]:
        assert self.runtime_dir is not None
        exe = self.runtime_dir / "sd-server.exe"
        bat = find_server_bat(self.runtime_dir)
        bat_args = parse_server_bat(bat) if bat is not None else None
        if bat_args:
            args, _old_ip = _strip_option(bat_args, "--listen-ip")
            args, _old_port = _strip_option(args, "--listen-port")
            return [
                str(exe),
                "--listen-ip",
                "127.0.0.1",
                "--listen-port",
                str(port),
                *args,
            ]
        paths = component_paths(self.models_dir, self.profile)
        missing = [str(path) for path in paths.values() if not path.is_file()]
        if missing:
            raise RuntimeError(
                "Z-Image model files are missing for sd-server: "
                + ", ".join(missing)
                + ". Run imagegen action='download' or download the profile first."
            )
        args = [
            str(exe),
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
            "640",
            "--height",
            "480",
            "--rng",
            self.rng,
            "--sampler-rng",
            self.sampler_rng,
        ]
        if self.offload_to_cpu:
            args.append("--offload-to-cpu")
        if self.threads > 0:
            args.extend(["--threads", str(self.threads)])
        return args

    def _choose_port(self) -> int:
        requested = self.requested_port
        if requested <= 0:
            return _free_port()
        base = f"http://127.0.0.1:{requested}"
        ready, _ = check_server_ready(base, timeout=0.8)
        if ready:
            return requested
        if _port_is_free(requested):
            return requested
        fallback = _free_port()
        self._log(
            f"port {requested} is busy and not an sd-server; using free port {fallback}"
        )
        return fallback

    # --- server lifecycle ---------------------------------------------
    def _process_alive(self) -> bool:
        proc = self._proc
        return bool(proc is not None and proc.poll() is None)

    def load(self, cancel_event=None) -> None:
        with self._lock:
            if self._loaded and (self._external or self._process_alive()):
                return
            self.ensure_dependencies()
            self._log_fh_close()
            port = self._choose_port()
            self._port = port
            self._base_url = f"http://127.0.0.1:{port}"
            self._last_error = ""
            if check_server_ready(self._base_url, timeout=0.8)[0] and not self._process_alive():
                # Reuse a manually started/pre-existing sd-server on the port.
                self._external = True
                self._loaded = True
                self._log(f"using existing sd-server at {self._base_url}")
                return
            self._external = False
            self._cancel_event.clear()
            if cancel_event is not None and cancel_event.is_set():
                raise RuntimeError("Image generation cancelled while loading the model.")
            command = self._command(port)
            log_path = self._log_path()
            try:
                if len(tail_lines(log_path, ZIMAGE_LOG_MAX_LINES + 1)) > ZIMAGE_LOG_MAX_LINES:
                    trim_log_file(log_path, ZIMAGE_LOG_MAX_LINES)
            except Exception:  # noqa: BLE001
                pass
            log_fh = log_path.open("ab")
            stamp = time.strftime("%Y-%m-%d %H:%M:%S")
            header = (
                f"\n--- [{stamp}] starting sd-server for profile {self.profile} "
                f"on port {port} (runtime {self.runtime_dir}) ---\n"
            ).encode("utf-8")
            log_fh.write(header)
            log_fh.flush()
            try:
                from ..proc import hidden_process_kwargs

                proc = subprocess.Popen(
                    command,
                    cwd=str(self.runtime_dir),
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
            self._log(
                f"one-off/local sd-server start: profile {self.profile}, port {port}, "
                f"runtime {self.runtime_dir}"
            )
            self._wait_until_ready(proc, cancel_event)
            self._loaded = True
            self._log(f"Z-Image sd-server ready on {self._base_url} (pid {proc.pid})")

    def _wait_until_ready(self, proc: subprocess.Popen[Any], cancel_event=None) -> None:
        deadline = time.monotonic() + self.start_timeout_s
        last_error = ""
        last_log_at = 0.0
        while time.monotonic() < deadline:
            if cancel_event is not None and cancel_event.is_set():
                self._stop_process()
                raise RuntimeError("Image generation cancelled while loading the model.")
            if self._cancel_event.is_set():
                self._stop_process()
                raise RuntimeError("Image generation cancelled while loading the model.")
            exit_code = proc.poll()
            if exit_code is not None:
                tail = self._log_tail()
                self._stop_process()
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
                elapsed = int(self.start_timeout_s - max(0.0, deadline - now))
                self._log(
                    f"waiting for sd-server on {self._base_url} ({elapsed}s/"
                    f"{int(self.start_timeout_s)}s; last probe: {reason})"
                )
            time.sleep(0.25)
        tail = self._log_tail()
        self._stop_process()
        self._last_error = f"sd-server not ready within {self.start_timeout_s:.0f}s ({last_error})"
        raise TimeoutError(
            f"sd-server did not become ready within {self.start_timeout_s:.0f}s "
            f"(last probe: {last_error}). Log tail: {tail}"
        )

    def _stop_process(self) -> None:
        proc = self._proc
        self._proc = None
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

    def _log_fh_close(self) -> None:
        handle = self._log_fh
        self._log_fh = None
        if handle is not None:
            try:
                handle.close()
            except Exception:  # noqa: BLE001
                pass

    def unload(self) -> None:
        with self._lock:
            if not self._loaded and self._proc is None:
                return
            if self._external:
                self._log("detaching from existing sd-server (left running)")
            else:
                self._stop_process()
                self._log("Z-Image sd-server stopped; memory freed.")
            self._loaded = False
            self._external = False
            self._port = 0

    def is_loaded(self) -> bool:
        with self._lock:
            if not self._loaded:
                return False
            if self._external:
                return True
            return self._process_alive()

    def close(self) -> None:
        try:
            self.unload()
        except Exception:  # noqa: BLE001
            pass

    def cancel(self) -> None:
        self._cancel_event.set()
        base = self._base_url
        if base:
            try:
                import httpx

                httpx.post(base + "/sdapi/v1/interrupt", timeout=1.5)
            except Exception:  # noqa: BLE001
                pass

    def status(self) -> dict[str, Any]:
        with self._lock:
            loaded = self.is_loaded()
            proc = self._proc
            pid = proc.pid if proc is not None and proc.poll() is None else None
            return {
                "backend": self.name,
                "loaded": loaded,
                "device": "cuda",
                "dtype": "",
                "runtime_dir": str(self.runtime_dir or ""),
                "server_url": self._base_url,
                "server_port": self._port or None,
                "server_pid": pid,
                "server_external": bool(self._external),
                "error": self._last_error if not self.runtime_available() else "",
            }

    # --- generation ----------------------------------------------------
    def generate(
        self,
        request: LocalGenerationRequest,
        cancel_event=None,
    ) -> ImageGenerationResult:
        if request.reference_image is not None:
            raise ValueError("Local sd-server fallback supports text-to-image only (no reference_image).")
        if not self.is_loaded() and not self._process_alive():
            self.load(cancel_event=cancel_event)
        with self._lock:
            base = self._base_url
        if not base:
            raise RuntimeError("sd-server is not running")
        payload = {
            "prompt": request.prompt,
            "negative_prompt": request.negative_prompt or "",
            "steps": int(request.steps),
            "width": int(request.width),
            "height": int(request.height),
            "cfg_scale": float(self.cfg_scale),
            "sampler_name": self.sampling_method,
            "scheduler": self.scheduler,
            "seed": int(request.seed),
            "n": 1,
            "batch_size": 1,
        }
        self._cancel_event.clear()
        started = time.monotonic()
        import httpx

        try:
            response = httpx.post(
                base + "/sdapi/v1/txt2img",
                json=payload,
                timeout=self.generation_timeout_s,
            )
        except Exception as exc:  # noqa: BLE001
            tail = self._log_tail()
            raise RuntimeError(
                f"Z-Image sd-server request failed: {type(exc).__name__}: {exc}"
                + (f" (log tail: {tail})" if tail else "")
            ) from exc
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
        width, height = request.width, request.height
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
                "server_url": base,
                "server_port": self._port,
                "steps": int(request.steps),
                "cfg_scale": float(self.cfg_scale),
                "elapsed_s": elapsed,
                "server_loaded": True,
            },
        )


__all__ = [
    "DEFAULT_GENERATION_TIMEOUT_S",
    "DEFAULT_SERVER_PORT",
    "DEFAULT_SERVER_START_TIMEOUT_S",
    "SdServerBackend",
    "check_server_ready",
    "find_runtime_dir",
    "find_server_bat",
    "parse_server_bat",
]
