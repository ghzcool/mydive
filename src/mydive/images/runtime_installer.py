"""Download and install optional third-party imagegen runtime packages in-app.

The frozen app does not bundle torch/diffusers/transformers (they are several GB).
This module downloads official wheels directly from PyPI / the PyTorch CUDA index
into ``%LOCALAPPDATA%\\MyDive\\imagegen-site`` with streaming progress and unpacks
them, so users never need a terminal or manual pip commands.
"""

from __future__ import annotations

import hashlib
import html
import importlib
import importlib.util
import json
import os
import re
import shutil
import sys
import threading
import time
import zipfile
from pathlib import Path, PurePosixPath
from typing import Any, Callable
from urllib.parse import quote, unquote, urljoin

from ..frozen import user_data_dir

TORCH_INDEX_URL = "https://download.pytorch.org/whl/cu128/torch/"
PYPI_JSON_URL = "https://pypi.org/pypi/{name}/{version}/json"
DOWNLOAD_CHUNK_BYTES = 256 * 1024

# (PyPI distribution name, exact version, import module name, wheel source)
# Pinned to the versions live-tested with the in-process Z-Image backend.
RUNTIME_PACKAGES: list[tuple[str, str, str, str]] = [
    ("torch", "2.11.0+cu128", "torch", "torch_cu128"),
    ("diffusers", "0.43.0", "diffusers", "pypi"),
    ("transformers", "5.27.1", "transformers", "pypi"),
    ("accelerate", "1.16.0", "accelerate", "pypi"),
    ("safetensors", "0.8.0", "safetensors", "pypi"),
    ("gguf", "0.19.0", "gguf", "pypi"),
    ("kernels", "0.19.3", "kernels", "pypi"),
    ("regex", "2026.12.19", "regex", "pypi"),
    ("PyYAML", "6.0.5", "yaml", "pypi"),
    ("filelock", "4.6.1", "filelock", "pypi"),
    ("fsspec", "2026.9.0", "fsspec", "pypi"),
    ("sympy", "1.14.0", "sympy", "pypi"),
    ("networkx", "3.7", "networkx", "pypi"),
    ("jinja2", "3.1.6", "jinja2", "pypi"),
    ("MarkupSafe", "3.0.3", "markupsafe", "pypi"),
    ("mpmath", "1.3.0", "mpmath", "pypi"),
    ("setuptools", "78.1.0", "setuptools", "pypi"),
    ("typing-extensions", "4.16.0", "typing_extensions", "pypi"),
    ("importlib-metadata", "10.2.0", "importlib_metadata", "pypi"),
    ("zipp", "4.1.2", "zipp", "pypi"),
    ("rich", "15.0.0", "rich", "pypi"),
    ("pygments", "2.21.0", "pygments", "pypi"),
    ("typer", "0.29.5", "typer", "pypi"),
    ("shellingham", "1.5.4", "shellingham", "pypi"),
    ("markdown-it-py", "4.4.0", "markdown_it", "pypi"),
    ("mdurl", "0.1.2", "mdurl", "pypi"),
    ("annotated-doc", "0.0.7", "annotated_doc", "pypi"),
    ("lazy-importer", "0.1.0", "lazy_importer", "pypi"),
    ("huggingface-hub", "2.7.0", "huggingface_hub", "pypi"),
    ("tokenizers", "0.23.3", "tokenizers", "pypi"),
    ("numpy", "2.5.5", "numpy", "pypi"),
    ("pillow", "13.0.0", "PIL", "pypi"),
    ("requests", "2.34.2", "requests", "pypi"),
    ("tqdm", "4.70.1", "tqdm", "pypi"),
    ("packaging", "26.4", "packaging", "pypi"),
    ("psutil", "7.2.2", "psutil", "pypi"),
    ("click", "8.5.1", "click", "pypi"),
    ("colorama", "0.4.6", "colorama", "pypi"),
    ("anyio", "4.16.0", "anyio", "pypi"),
    ("certifi", "2026.11.20", "certifi", "pypi"),
    ("charset-normalizer", "3.5.3", "charset_normalizer", "pypi"),
    ("h11", "0.16.0", "h11", "pypi"),
    ("httpcore2", "2.18.1", "httpcore2", "pypi"),
    ("httpx2", "2.18.1", "httpx2", "pypi"),
    ("hf-xet", "1.8.2", "hf_xet", "pypi"),
    ("idna", "3.22", "idna", "pypi"),
    ("pydantic", "2.14.4", "pydantic", "pypi"),
    ("pydantic-core", "2.50.5", "pydantic_core", "pypi"),
    ("annotated-types", "0.8.0", "annotated_types", "pypi"),
    ("typing-inspection", "0.4.5", "typing_inspection", "pypi"),
    ("tomlkit", "0.15.3", "tomlkit", "pypi"),
    ("truststore", "0.10.5", "truststore", "pypi"),
    ("urllib3", "2.8.1", "urllib3", "pypi"),
]


class InstallCancelled(Exception):
    """Raised when the user cancels the runtime download/install."""


def runtime_install_dir() -> Path:
    explicit = str(os.environ.get("MYDIVE_IMAGEGEN_SITE", "") or "").strip()
    if explicit:
        return Path(explicit).expanduser()
    return user_data_dir() / "imagegen-site"


def _prepare_site_path() -> None:
    target = runtime_install_dir()
    if target.is_dir():
        text = str(target)
        if text not in sys.path:
            sys.path.insert(0, text)


def _module_available(module: str) -> bool:
    _prepare_site_path()
    try:
        return importlib.util.find_spec(module) is not None
    except Exception:  # noqa: BLE001
        return False


def plan_runtime_packages() -> list[tuple[str, str, str, str]]:
    """Return only the runtime wheels whose modules are not already available."""
    selected: list[tuple[str, str, str, str]] = []
    for entry in RUNTIME_PACKAGES:
        _name, _version, module, _source = entry
        if not _module_available(module):
            selected.append(entry)
    return selected


def _http_client():
    import httpx

    return httpx.Client(
        follow_redirects=True,
        timeout=httpx.Timeout(connect=30.0, read=120.0, write=30.0, pool=30.0),
        headers={"User-Agent": "MyDive imagegen runtime installer/1.0"},
    )


def _select_wheel_file(files: list[dict[str, Any]]) -> dict[str, Any] | None:
    candidates: list[tuple[int, dict[str, Any]]] = []
    for item in files:
        if not isinstance(item, dict) or item.get("packagetype") != "bdist_wheel":
            continue
        filename = str(item.get("filename") or "")
        if not filename.lower().endswith(".whl"):
            continue
        low = filename.lower()
        if low.endswith("-cp312-cp312-win_amd64.whl"):
            rank = 0
        elif low.endswith("-abi3-win_amd64.whl") or low.endswith("-none-win_amd64.whl"):
            rank = 1
        elif low.endswith("-none-any.whl"):
            rank = 2
        else:
            continue
        candidates.append((rank, item))
    if not candidates:
        return None
    candidates.sort(key=lambda pair: pair[0])
    return candidates[0][1]


def _parse_torch_index(html_text: str, version: str) -> dict[str, Any] | None:
    wanted_prefix = f"torch-{version}-"
    for match in re.finditer(r'href="([^"]+)"', html_text or ""):
        raw_href = html.unescape(match.group(1))
        base = raw_href.split("#", 1)[0]
        filename = unquote(base.rsplit("/", 1)[-1])
        if not filename.startswith(wanted_prefix):
            continue
        low = filename.lower()
        if not (low.endswith("-cp312-cp312-win_amd64.whl") or low.endswith("-abi3-win_amd64.whl")):
            continue
        sha256 = ""
        if "#sha256=" in raw_href:
            sha256 = raw_href.split("#sha256=", 1)[1].split("&", 1)[0]
        return {
            "filename": filename,
            "url": urljoin(TORCH_INDEX_URL, base),
            "sha256": sha256,
        }
    return None


def _head_size(client: Any, url: str) -> int:
    try:
        response = client.head(url)
        if response.status_code < 400:
            return int(response.headers.get("content-length") or 0)
    except Exception:  # noqa: BLE001 - size is only for progress display
        pass
    return 0


def resolve_wheel_spec(
    entry: tuple[str, str, str, str],
    *,
    client: Any = None,
) -> dict[str, Any]:
    """Resolve a pinned package to one Windows/Python 3.12 wheel URL + sha256."""
    name, version, module, source = entry
    own_client = None
    if client is None:
        own_client = _http_client()
        client = own_client
    try:
        if source == "torch_cu128":
            response = client.get(TORCH_INDEX_URL)
            response.raise_for_status()
            found = _parse_torch_index(response.text, version)
            if found is None:
                raise RuntimeError(
                    f"torch {version} Windows/Python 3.12 wheel not found at {TORCH_INDEX_URL}"
                )
            size = _head_size(client, found["url"])
            return {
                "name": name,
                "version": version,
                "module": module,
                "filename": found["filename"],
                "url": found["url"],
                "sha256": str(found.get("sha256") or ""),
                "size": size,
            }
        api_url = PYPI_JSON_URL.format(name=quote(name), version=quote(version))
        response = client.get(api_url)
        response.raise_for_status()
        data = response.json()
        chosen = _select_wheel_file(data.get("urls") or [])
        if chosen is None:
            raise RuntimeError(
                f"no compatible Windows/Python 3.12 wheel for {name}=={version}"
            )
        return {
            "name": name,
            "version": version,
            "module": module,
            "filename": str(chosen["filename"]),
            "url": str(chosen["url"]),
            "sha256": str((chosen.get("digests") or {}).get("sha256") or "").lower(),
            "size": int(chosen.get("size") or 0),
        }
    finally:
        if own_client is not None:
            own_client.close()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def download_wheel(
    spec: dict[str, Any],
    cache_dir: Path,
    on_bytes: Callable[[int], None] | None = None,
    cancel_event: threading.Event | None = None,
    *,
    client: Any = None,
) -> Path:
    cache_dir.mkdir(parents=True, exist_ok=True)
    filename = str(spec["filename"])
    target = cache_dir / filename
    part = cache_dir / (filename + ".part")
    expected_sha = str(spec.get("sha256") or "").lower()
    if target.is_file():
        try:
            if not expected_sha or _sha256_file(target).lower() == expected_sha:
                return target
        except OSError:
            pass
    own_client = None
    if client is None:
        own_client = _http_client()
        client = own_client
    try:
        existing = part.stat().st_size if part.is_file() else 0
        headers: dict[str, str] = {}
        if existing > 0:
            headers["Range"] = f"bytes={existing}-"
        with client.stream("GET", str(spec["url"]), headers=headers) as response:
            status = int(response.status_code)
            if status == 416 and existing > 0:
                pass
            elif status >= 400:
                raise RuntimeError(f"HTTP {status} while downloading {filename}")
            else:
                if existing > 0 and status == 206:
                    mode, written = "ab", existing
                else:
                    mode, written = "wb", 0
                if on_bytes is not None:
                    on_bytes(written)
                with part.open(mode) as fh:
                    for chunk in response.iter_bytes(chunk_size=DOWNLOAD_CHUNK_BYTES):
                        if cancel_event is not None and cancel_event.is_set():
                            raise InstallCancelled()
                        if not chunk:
                            continue
                        fh.write(chunk)
                        written += len(chunk)
                        if on_bytes is not None:
                            on_bytes(written)
        if not part.is_file():
            raise RuntimeError(f"download produced no file for {filename}")
        if expected_sha and _sha256_file(part).lower() != expected_sha:
            part.unlink(missing_ok=True)
            raise RuntimeError(f"sha256 mismatch for {filename}")
        os.replace(part, target)
        return target
    finally:
        if own_client is not None:
            own_client.close()


def _merge_tree(staging: Path, target_root: Path) -> None:
    for child in staging.iterdir():
        destination = target_root / child.name
        if child.is_dir() and not destination.exists():
            os.replace(child, destination)
            continue
        if child.is_dir():
            for source in child.rglob("*"):
                if not source.is_file():
                    continue
                rel = source.relative_to(child)
                out = destination / rel
                out.parent.mkdir(parents=True, exist_ok=True)
                os.replace(source, out)
            shutil.rmtree(child, ignore_errors=True)
        else:
            destination.parent.mkdir(parents=True, exist_ok=True)
            os.replace(child, destination)


def extract_wheel(
    wheel_path: Path,
    target_dir: Path,
    cancel_event: threading.Event | None = None,
    progress: Callable[[int, int], None] | None = None,
) -> None:
    """Safely unpack a wheel via a staging folder, then merge into target_dir."""
    target_root = Path(target_dir).expanduser().resolve()
    target_root.mkdir(parents=True, exist_ok=True)
    staging = target_root.parent / (
        f".{target_root.name}.extract-{os.getpid()}-{threading.get_ident()}"
    )
    if staging.exists():
        shutil.rmtree(staging, ignore_errors=True)
    staging.mkdir(parents=True, exist_ok=True)
    try:
        with zipfile.ZipFile(wheel_path) as archive:
            infos = [info for info in archive.infolist() if not info.is_dir()]
            total_size = sum(max(0, int(info.file_size or 0)) for info in infos)
            done = 0
            last_percent = -1
            for info in infos:
                if cancel_event is not None and cancel_event.is_set():
                    raise InstallCancelled()
                name = info.filename.replace("\\", "/")
                posix = PurePosixPath(name)
                if posix.is_absolute() or any(part in {"", ".", ".."} for part in posix.parts):
                    raise RuntimeError(f"unsafe path in wheel {wheel_path.name}: {info.filename}")
                destination = (staging / Path(*posix.parts)).resolve()
                try:
                    destination.relative_to(staging)
                except ValueError as exc:
                    raise RuntimeError(
                        f"unsafe path in wheel {wheel_path.name}: {info.filename}"
                    ) from exc
                destination.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(info) as source, destination.open("wb") as out:
                    while True:
                        chunk = source.read(1024 * 1024)
                        if not chunk:
                            break
                        out.write(chunk)
                        done += len(chunk)
                        if progress is not None and total_size > 0:
                            percent = min(100, int(done * 100 / total_size))
                            if percent != last_percent:
                                last_percent = percent
                                progress(done, total_size)
                if progress is not None and total_size <= 0:
                    progress(done, 0)
        if cancel_event is not None and cancel_event.is_set():
            raise InstallCancelled()
        _merge_tree(staging, target_root)
    finally:
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)


def install_runtime_packages(
    packages: list[tuple[str, str, str, str]] | None = None,
    *,
    target_dir: Path | None = None,
    progress: Callable[[dict[str, Any]], None] | None = None,
    cancel_event: threading.Event | None = None,
    client: Any = None,
) -> dict[str, Any]:
    """Resolve, download, verify and unpack packages with progress callbacks."""
    selected = list(RUNTIME_PACKAGES if packages is None else packages)
    target = Path(target_dir or runtime_install_dir()).expanduser()
    target.mkdir(parents=True, exist_ok=True)
    cache_dir = target / ".downloads"
    state: dict[str, Any] = {
        "state": "running",
        "stage": "resolving",
        "package": "",
        "index": 0,
        "total_packages": len(selected),
        "downloaded_bytes": 0,
        "total_bytes": 0,
        "file_downloaded_bytes": 0,
        "file_total_bytes": 0,
        "percent": 0,
        "error": "",
        "target": str(target),
        "cancelled": False,
    }

    def emit(**fields: Any) -> None:
        state.update(fields)
        if progress is not None:
            try:
                progress(dict(state))
            except Exception:  # noqa: BLE001 - progress UI must never break install
                pass

    def check_cancel() -> None:
        if cancel_event is not None and cancel_event.is_set():
            raise InstallCancelled()

    own_client = None
    try:
        if client is None:
            own_client = _http_client()
            client = own_client
        emit(state="running", stage="resolving", package="", index=0, percent=0)
        specs: list[dict[str, Any]] = []
        for index, entry in enumerate(selected, start=1):
            check_cancel()
            emit(package=f"{entry[0]}=={entry[1]}", index=index)
            specs.append(resolve_wheel_spec(entry, client=client))
            emit(percent=min(2, int(index * 2 / max(1, len(selected)))))
        total_bytes = sum(int(spec.get("size") or 0) for spec in specs)
        emit(total_bytes=total_bytes, downloaded_bytes=0, percent=2 if specs else 0)
        downloaded_total = 0
        for index, spec in enumerate(specs, start=1):
            check_cancel()
            emit(
                stage="downloading",
                package=str(spec["name"]),
                index=index,
                file_downloaded_bytes=0,
                file_total_bytes=int(spec.get("size") or 0),
                percent=2 + int((index - 1) * 90 / max(1, len(specs))),
            )

            def on_bytes(count: int, *, base: int = downloaded_total) -> None:
                if cancel_event is not None and cancel_event.is_set():
                    raise InstallCancelled()
                done = base + int(count)
                if total_bytes > 0:
                    percent = min(92, 2 + int(done * 90 / total_bytes))
                else:
                    percent = min(92, 2 + int((index - 1) * 90 / max(1, len(specs))))
                emit(downloaded_bytes=done, file_downloaded_bytes=int(count), percent=percent)

            wheel_path = download_wheel(
                spec, cache_dir, on_bytes, cancel_event, client=client
            )
            try:
                size = wheel_path.stat().st_size
            except OSError:
                size = int(spec.get("size") or 0)
            downloaded_total += size
            emit(downloaded_bytes=downloaded_total, percent=min(92, 2 + int((index) * 90 / max(1, len(specs)))))
            check_cancel()
            emit(
                stage="extracting",
                package=str(spec["name"]),
                index=index,
                percent=92 + int((index - 1) * 7 / max(1, len(specs))),
            )
            def on_extract(done_bytes: int, total_files_bytes: int) -> None:
                if cancel_event is not None and cancel_event.is_set():
                    raise InstallCancelled()
                frac = (done_bytes / total_files_bytes) if total_files_bytes > 0 else 0.0
                percent = 92 + int(((index - 1) + frac) * 7 / max(1, len(specs)))
                emit(
                    percent=min(99, max(92, percent)),
                    file_downloaded_bytes=done_bytes,
                    file_total_bytes=total_files_bytes,
                )

            extract_wheel(wheel_path, target, cancel_event, on_extract)
            try:
                wheel_path.unlink()
            except OSError:
                pass
            emit(percent=92 + int(index * 7 / max(1, len(specs))))
        try:
            shutil.rmtree(cache_dir, ignore_errors=True)
        except OSError:
            pass
        importlib.invalidate_caches()
        target_text = str(target.resolve())
        if target_text not in sys.path:
            sys.path.insert(0, target_text)
        _prepare_site_path()
        missing_after = [
            f"{name} ({module})"
            for name, _version, module, _source in selected
            if not _module_available(module)
        ]
        if missing_after:
            raise RuntimeError(
                "runtime packages were extracted but modules are still missing: "
                + ", ".join(missing_after)
            )
        marker = target / ".ready"
        marker.write_text(
            json.dumps(
                {
                    "installed_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                    "packages": [f"{s['name']}=={s['version']}" for s in specs],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        emit(state="done", stage="done", package="", index=len(specs), percent=100)
        return dict(state)
    except InstallCancelled:
        emit(state="cancelled", stage="cancelled", error="cancelled", cancelled=True)
        return dict(state)
    except Exception as exc:  # noqa: BLE001 - report install failure to UI
        emit(state="error", stage="error", error=f"{type(exc).__name__}: {exc}")
        return dict(state)
    finally:
        if own_client is not None:
            own_client.close()


_STATE_LOCK = threading.Lock()
_CANCEL_EVENT = threading.Event()
_INSTALL_THREAD: threading.Thread | None = None
_INSTALL_STATE: dict[str, Any] = {
    "state": "idle",
    "stage": "",
    "package": "",
    "index": 0,
    "total_packages": 0,
    "downloaded_bytes": 0,
    "total_bytes": 0,
    "file_downloaded_bytes": 0,
    "file_total_bytes": 0,
    "percent": 0,
    "error": "",
    "target": str(runtime_install_dir()),
    "cancelled": False,
    "started_at": 0.0,
    "finished_at": 0.0,
}


def runtime_install_status() -> dict[str, Any]:
    with _STATE_LOCK:
        data = dict(_INSTALL_STATE)
    if data.get("state") != "running":
        data["target"] = str(runtime_install_dir())
    return data


def _set_install_state(**fields: Any) -> None:
    with _STATE_LOCK:
        _INSTALL_STATE.update(fields)


def _install_worker(packages: list[tuple[str, str, str, str]], target: Path) -> None:
    global _INSTALL_THREAD

    def progress(snapshot: dict[str, Any]) -> None:
        _set_install_state(**snapshot)

    try:
        result = install_runtime_packages(
            packages,
            target_dir=target,
            progress=progress,
            cancel_event=_CANCEL_EVENT,
        )
        if result.get("state") == "done":
            _set_install_state(finished_at=time.time(), cancelled=False)
        elif result.get("state") == "error":
            _set_install_state(
                state="error",
                stage="error",
                error=str(result.get("error") or "install failed"),
                finished_at=time.time(),
            )
        elif result.get("state") == "cancelled":
            _set_install_state(
                state="cancelled",
                stage="cancelled",
                error="cancelled",
                cancelled=True,
                finished_at=time.time(),
            )
    except Exception as exc:  # noqa: BLE001 - never leave UI stuck in running state
        _set_install_state(
            state="error",
            stage="error",
            error=f"{type(exc).__name__}: {exc}",
            finished_at=time.time(),
        )
    finally:
        with _STATE_LOCK:
            if _INSTALL_THREAD is threading.current_thread():
                _INSTALL_THREAD = None


def start_runtime_install(*, force: bool = False) -> bool:
    """Start downloading missing imagegen runtime wheels in a background thread."""
    global _INSTALL_THREAD
    with _STATE_LOCK:
        if _INSTALL_STATE.get("state") == "running":
            return False
    packages = plan_runtime_packages()
    if force:
        packages = list(RUNTIME_PACKAGES)
    target = runtime_install_dir()
    _CANCEL_EVENT.clear()
    with _STATE_LOCK:
        _INSTALL_STATE.clear()
        _INSTALL_STATE.update(
            {
                "state": "running",
                "stage": "preparing",
                "package": "",
                "index": 0,
                "total_packages": len(packages),
                "downloaded_bytes": 0,
                "total_bytes": 0,
                "file_downloaded_bytes": 0,
                "file_total_bytes": 0,
                "percent": 0,
                "error": "",
                "target": str(target),
                "cancelled": False,
                "started_at": time.time(),
                "finished_at": 0.0,
            }
        )
    thread = threading.Thread(
        target=_install_worker,
        args=(packages, target),
        daemon=True,
        name="mydive-imagegen-install",
    )
    _INSTALL_THREAD = thread
    thread.start()
    return True


def cancel_runtime_install() -> bool:
    if _INSTALL_THREAD is None or not _INSTALL_THREAD.is_alive():
        return False
    _CANCEL_EVENT.set()
    _set_install_state(stage="cancelling")
    return True


def _reset_runtime_install_state_for_tests() -> None:
    global _INSTALL_THREAD
    _CANCEL_EVENT.clear()
    _INSTALL_THREAD = None
    with _STATE_LOCK:
        _INSTALL_STATE.clear()
        _INSTALL_STATE.update(
            {
                "state": "idle",
                "stage": "",
                "package": "",
                "index": 0,
                "total_packages": 0,
                "downloaded_bytes": 0,
                "total_bytes": 0,
                "file_downloaded_bytes": 0,
                "file_total_bytes": 0,
                "percent": 0,
                "error": "",
                "target": str(runtime_install_dir()),
                "cancelled": False,
                "started_at": 0.0,
                "finished_at": 0.0,
            }
        )
