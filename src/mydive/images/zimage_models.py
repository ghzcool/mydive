"""Z-Image model catalog, local file checks and resumable downloads from Hugging Face.

The models are not bundled into the MyDive installer or the resources release:
they are downloaded on demand from the public Hugging Face repositories where
their authors publish them, into a user-configurable models directory.
"""

from __future__ import annotations

import hashlib
import os
import threading
import time
from pathlib import Path
from typing import Any

DEFAULT_ZIMAGE_PROFILE = "q4_k_s"

# Pinned Hugging Face revisions (verified against the repository LFS metadata):
# download URLs stay immutable even if the upstream repositories change.
ZIMAGE_HF_REVISIONS: dict[str, str] = {
    "jayn7/Z-Image-Turbo-GGUF": "6e2dff8e3abd78051c1211fb5833a03818a2f3cc",
    "unsloth/Qwen3-4B-Instruct-2507-GGUF": "a06e946bb6b655725eafa393f4a9745d460374c9",
    "Comfy-Org/Z-Image-Turbo": "6fc90a3b1b653e935a0d175e260736de25b84df5",
}


def _hf_url(repo: str, filename: str) -> str:
    revision = ZIMAGE_HF_REVISIONS[repo]
    return f"https://huggingface.co/{repo}/resolve/{revision}/{filename}"


_VAE = {
    "key": "vae",
    "filename": "ae.safetensors",
    "url": _hf_url("Comfy-Org/Z-Image-Turbo", "split_files/vae/ae.safetensors"),
    "size": 335304388,
    "sha256": "afc8e28272cd15db3919bacdb6918ce9c1ed22e96cb12c4d5ed0fba823529e38",
}


def _component(key: str, repo: str, filename: str, size: int, sha256: str) -> dict[str, Any]:
    return {
        "key": key,
        "filename": filename,
        "url": _hf_url(repo, filename),
        "size": int(size),
        "sha256": sha256,
    }


# Model profiles offered in Settings and via the imagegen tool/config. Each
# profile uses the Z-Image-Turbo GGUF diffusion model (jayn7/Z-Image-Turbo-GGUF)
# and matching Qwen3-4B-Instruct-2507 text encoder (unsloth) plus the FLUX VAE
# published in Comfy-Org/Z-Image-Turbo.
ZIMAGE_PROFILES: dict[str, dict[str, Any]] = {
    "q3_k_s": {
        "label": "Q3_K_S — компактная (~6.0 ГБ, минимум памяти)",
        "components": [
            _component(
                "diffusion",
                "jayn7/Z-Image-Turbo-GGUF",
                "z_image_turbo-Q3_K_S.gguf",
                3790825536,
                "82839e2cbb0116c8a60a7e4421ce1d5fe95827906ab32858d95622801b65624e",
            ),
            _component(
                "llm",
                "unsloth/Qwen3-4B-Instruct-2507-GGUF",
                "Qwen3-4B-Instruct-2507-Q3_K_S.gguf",
                1886997600,
                "0ce20058cc0ed6b6c9213bb383589327e458c12ffce0842fc96867042d669c75",
            ),
            dict(_VAE),
        ],
    },
    "q4_k_s": {
        "label": "Q4_K_S — рекомендуемая (~7.4 ГБ)",
        "components": [
            _component(
                "diffusion",
                "jayn7/Z-Image-Turbo-GGUF",
                "z_image_turbo-Q4_K_S.gguf",
                4658972736,
                "c193f86867daf4e57007ec2fdb7bee8e7273b0f6ea20153ef2cb4037c4930257",
            ),
            _component(
                "llm",
                "unsloth/Qwen3-4B-Instruct-2507-GGUF",
                "Qwen3-4B-Instruct-2507-Q4_K_S.gguf",
                2383309920,
                "90bc7227557ed8a417696b6ed8a94b2c351ad1d94de39bf2889ad8778366c68a",
            ),
            dict(_VAE),
        ],
    },
    "q4_k_m": {
        "label": "Q4_K_M — выше качество (~7.8 ГБ)",
        "components": [
            _component(
                "diffusion",
                "jayn7/Z-Image-Turbo-GGUF",
                "z_image_turbo-Q4_K_M.gguf",
                4981532736,
                "745ec270db042409fde084d6b5cfccabf214a7fe5a494edf994a391125656afd",
            ),
            _component(
                "llm",
                "unsloth/Qwen3-4B-Instruct-2507-GGUF",
                "Qwen3-4B-Instruct-2507-Q4_K_M.gguf",
                2497281120,
                "3605803b982cb64aead44f6c1b2ae36e3acdb41d8e46c8a94c6533bc4c67e597",
            ),
            dict(_VAE),
        ],
    },
}

ZIMAGE_PROFILE_CHOICES: list[tuple[str, str]] = [
    (name, str(spec["label"])) for name, spec in ZIMAGE_PROFILES.items()
]

_LOCK = threading.Lock()
_THREADS: dict[tuple[str, str], threading.Thread] = {}
_ERRORS: dict[tuple[str, str], str] = {}


def format_bytes(value: int | float) -> str:
    size = float(value or 0)
    if size >= 1024 * 1024 * 1024:
        return f"{size / (1024 * 1024 * 1024):.2f} ГБ"
    if size >= 1024 * 1024:
        return f"{size / (1024 * 1024):.1f} МБ"
    return f"{size / 1024:.1f} КБ"


def resolve_profile(profile: str | None) -> str:
    name = str(profile or "").strip().lower() or DEFAULT_ZIMAGE_PROFILE
    if name not in ZIMAGE_PROFILES:
        allowed = ", ".join(ZIMAGE_PROFILES)
        raise ValueError(f"Unknown Z-Image model profile '{profile}'. Available: {allowed}")
    return name


def profile_components(profile: str | None) -> list[dict[str, Any]]:
    name = resolve_profile(profile)
    return [dict(item) for item in ZIMAGE_PROFILES[name]["components"]]


def component_paths(models_dir: str | Path, profile: str | None) -> dict[str, Path]:
    root = Path(models_dir).expanduser()
    return {item["key"]: root / item["filename"] for item in profile_components(profile)}


def _component_ready(path: Path, item: dict[str, Any]) -> bool:
    try:
        if not path.is_file():
            return False
        expected = int(item.get("size") or 0)
        return expected <= 0 or path.stat().st_size == expected
    except OSError:
        return False


def missing_components(models_dir: str | Path, profile: str | None) -> list[dict[str, Any]]:
    root = Path(models_dir).expanduser()
    missing: list[dict[str, Any]] = []
    for item in profile_components(profile):
        path = root / item["filename"]
        if not _component_ready(path, item):
            missing.append(item)
    return missing


def is_model_ready(models_dir: str | Path, profile: str | None) -> bool:
    return not missing_components(models_dir, profile)


def _key(models_dir: str | Path, profile: str | None) -> tuple[str, str]:
    try:
        root = str(Path(models_dir).expanduser().resolve())
    except OSError:
        root = str(Path(models_dir).expanduser())
    return (root, resolve_profile(profile))


def _disk_snapshot(models_dir: str | Path, profile: str | None) -> dict[str, Any]:
    root = Path(models_dir).expanduser()
    components: list[dict[str, Any]] = []
    downloaded = 0
    total = 0
    for item in profile_components(profile):
        size = int(item.get("size") or 0)
        total += size
        target = root / item["filename"]
        part = root / (item["filename"] + ".part")
        ready = _component_ready(target, item)
        got = 0
        if ready:
            got = size or target.stat().st_size
        elif part.is_file():
            try:
                got = min(size, part.stat().st_size) if size > 0 else part.stat().st_size
            except OSError:
                got = 0
        downloaded += got
        components.append(
            {
                "key": item["key"],
                "filename": item["filename"],
                "path": str(target),
                "size": size,
                "downloaded": got,
                "ready": ready,
            }
        )
    return {
        "profile": resolve_profile(profile),
        "state": "ready" if all(c["ready"] for c in components) else "missing",
        "downloaded": downloaded,
        "total": total,
        "components": components,
        "path": str(root),
        "error": "",
    }


def get_download_state(models_dir: str | Path, profile: str | None) -> dict[str, Any]:
    """Return current readiness/download state for a Z-Image model profile."""
    try:
        snapshot = _disk_snapshot(models_dir, profile)
    except Exception as exc:  # noqa: BLE001 - status must never crash the settings dialog
        return {
            "profile": str(profile or ""),
            "state": "error",
            "downloaded": 0,
            "total": 0,
            "components": [],
            "path": str(models_dir),
            "error": f"{type(exc).__name__}: {exc}",
        }
    if snapshot["state"] == "ready":
        return snapshot
    key = _key(models_dir, profile)
    with _LOCK:
        thread = _THREADS.get(key)
        if thread is not None and thread.is_alive():
            snapshot["state"] = "downloading"
            return snapshot
        error = _ERRORS.get(key, "")
    if error:
        snapshot["state"] = "error"
        snapshot["error"] = error
    return snapshot


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _stream_download(
    url: str,
    part_path: Path,
    expected_size: int,
    on_progress: Any | None = None,
) -> None:
    """Download one file into ``part_path`` (resumes an existing .part via Range)."""
    import httpx

    existing = part_path.stat().st_size if part_path.is_file() else 0
    if expected_size > 0 and existing >= expected_size:
        return
    headers = {"User-Agent": "MyDive/0.1 imagegen (+https://github.com/ghzcool/mydive)"}
    if existing > 0:
        headers["Range"] = f"bytes={existing}-"
    timeout = httpx.Timeout(connect=30.0, read=120.0, write=30.0, pool=30.0)
    with httpx.Client(follow_redirects=True, timeout=timeout) as client:
        with client.stream("GET", url, headers=headers) as response:
            status = int(response.status_code)
            if status == 416 and existing > 0:
                return
            if status >= 400:
                raise RuntimeError(f"HTTP {status} while downloading {url}")
            if existing > 0 and status == 200:
                # Server ignored the Range header: start over.
                mode = "wb"
                base = 0
            elif existing > 0 and status == 206:
                mode = "ab"
                base = existing
            else:
                mode = "wb"
                base = 0
            part_path.parent.mkdir(parents=True, exist_ok=True)
            written = base
            last_report = 0.0
            with part_path.open(mode) as fh:
                for chunk in response.iter_bytes(chunk_size=1024 * 1024):
                    if not chunk:
                        continue
                    fh.write(chunk)
                    written += len(chunk)
                    if on_progress is not None:
                        now = time.monotonic()
                        if now - last_report >= 0.5:
                            last_report = now
                            try:
                                on_progress(written)
                            except Exception:  # noqa: BLE001 - progress UI must not break download
                                pass


def _download_one(root: Path, item: dict[str, Any]) -> None:
    filename = str(item["filename"])
    url = str(item["url"])
    expected = int(item.get("size") or 0)
    sha256 = str(item.get("sha256") or "").lower()
    target = root / filename
    part = root / (filename + ".part")
    if _component_ready(target, item):
        return
    root.mkdir(parents=True, exist_ok=True)
    # Reuse a partially downloaded target if present and plausible.
    if target.is_file() and not part.is_file():
        try:
            size = target.stat().st_size
            if expected <= 0 or size < expected:
                os.replace(target, part)
            else:
                target.unlink(missing_ok=True)
        except OSError:
            pass
    _stream_download(url, part, expected)
    if not part.is_file():
        raise RuntimeError(f"Download finished without a file for {filename}")
    actual = part.stat().st_size
    if expected > 0 and actual != expected:
        # Keep the .part for a later resume if it is short; discard oversized files.
        if actual > expected:
            part.unlink(missing_ok=True)
        raise RuntimeError(
            f"Incomplete download for {filename}: got {actual} bytes, expected {expected}"
        )
    if sha256:
        digest = _file_sha256(part)
        if digest.lower() != sha256:
            part.unlink(missing_ok=True)
            raise RuntimeError(
                f"Checksum mismatch for {filename}: got {digest}, expected {sha256}"
            )
    os.replace(part, target)


def _download_worker(key: tuple[str, str], root: Path, profile: str) -> None:
    try:
        for item in profile_components(profile):
            _download_one(root, item)
        with _LOCK:
            _ERRORS.pop(key, None)
    except Exception as exc:  # noqa: BLE001 - surface error in status/tool result
        with _LOCK:
            _ERRORS[key] = f"{type(exc).__name__}: {exc}"
    finally:
        with _LOCK:
            _THREADS.pop(key, None)


def _ensure_thread(models_dir: str | Path, profile: str | None) -> tuple[tuple[str, str], threading.Thread | None]:
    name = resolve_profile(profile)
    root = Path(models_dir).expanduser()
    key = _key(root, name)
    if is_model_ready(root, name):
        with _LOCK:
            _ERRORS.pop(key, None)
        return key, None
    root.mkdir(parents=True, exist_ok=True)
    with _LOCK:
        thread = _THREADS.get(key)
        if thread is not None and thread.is_alive():
            return key, thread
        _ERRORS.pop(key, None)
        thread = threading.Thread(
            target=_download_worker,
            args=(key, root, name),
            daemon=True,
            name=f"mydive-zimage-download-{name}",
        )
        _THREADS[key] = thread
        thread.start()
        return key, thread


def start_download(models_dir: str | Path, profile: str | None) -> dict[str, Any]:
    """Start downloading a Z-Image profile in the background if needed."""
    name = resolve_profile(profile)
    root = Path(models_dir).expanduser()
    key = _key(root, name)
    if is_model_ready(root, name):
        with _LOCK:
            _ERRORS.pop(key, None)
        return get_download_state(root, name)
    _ensure_thread(root, name)
    time.sleep(0)
    return get_download_state(root, name)


def download_profile(models_dir: str | Path, profile: str | None) -> dict[str, Any]:
    """Block until a Z-Image profile is fully downloaded; raise on failure."""
    name = resolve_profile(profile)
    root = Path(models_dir).expanduser()
    key = _key(root, name)
    if not is_model_ready(root, name):
        _ensure_thread(root, name)
        with _LOCK:
            thread = _THREADS.get(key)
        if thread is not None and thread is not threading.current_thread():
            thread.join()
    state = get_download_state(root, name)
    if state.get("state") != "ready":
        raise RuntimeError(str(state.get("error") or f"Z-Image model '{name}' is not ready"))
    return state
