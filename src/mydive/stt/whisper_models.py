"""Local faster-whisper model cache inspection and background downloads."""

from __future__ import annotations

import fnmatch
import os
import threading
import time
from pathlib import Path
from typing import Any

from .compat import ensure_pyav_compat
from .local_whisper import normalize_model_name

ALLOW_PATTERNS = [
    "config.json",
    "preprocessor_config.json",
    "model.bin",
    "tokenizer.json",
    "vocabulary.*",
]

_WHISPER_REPOS = {
    "tiny.en": "Systran/faster-whisper-tiny.en",
    "tiny": "Systran/faster-whisper-tiny",
    "base.en": "Systran/faster-whisper-base.en",
    "base": "Systran/faster-whisper-base",
    "small.en": "Systran/faster-whisper-small.en",
    "small": "Systran/faster-whisper-small",
    "medium.en": "Systran/faster-whisper-medium.en",
    "medium": "Systran/faster-whisper-medium",
    "large-v1": "Systran/faster-whisper-large-v1",
    "large-v2": "Systran/faster-whisper-large-v2",
    "large-v3": "Systran/faster-whisper-large-v3",
    "large": "Systran/faster-whisper-large-v3",
    "distil-large-v2": "Systran/faster-distil-whisper-large-v2",
    "distil-medium.en": "Systran/faster-distil-whisper-medium.en",
    "distil-small.en": "Systran/faster-distil-whisper-small.en",
    "distil-large-v3": "Systran/faster-distil-whisper-large-v3",
    "large-v3-turbo": "mobiuslabsgmbh/faster-whisper-large-v3-turbo",
    "turbo": "mobiuslabsgmbh/faster-whisper-large-v3-turbo",
}

_LOCK = threading.Lock()
_STATES: dict[tuple[str, str], dict[str, Any]] = {}


def repo_id_for(model: str) -> str:
    name = normalize_model_name(model)
    if "/" in name:
        return name
    return _WHISPER_REPOS.get(name, f"Systran/faster-whisper-{name}")


def cache_folder_name(model: str) -> str:
    return "models--" + repo_id_for(model).replace("/", "--")


def _allowed(filename: str) -> bool:
    return any(fnmatch.fnmatch(filename, pattern) for pattern in ALLOW_PATTERNS)


def _snapshot_ready(path: Path) -> bool:
    if not path.is_dir():
        return False
    if not (path / "model.bin").is_file() or not (path / "config.json").is_file():
        return False
    has_tokenizer = (path / "tokenizer.json").is_file()
    has_vocab = any(path.glob("vocabulary.*"))
    return has_tokenizer and has_vocab


def installed_model_path(download_root: str | Path, model: str) -> Path | None:
    """Return the local snapshot directory for the model if fully cached, else None."""
    root = Path(download_root).expanduser()
    name = normalize_model_name(model)
    direct_candidates = [root / name, root / repo_id_for(model)]
    if "/" not in name:
        direct_candidates.append(root / name)
    repo_folder = root / cache_folder_name(model)
    snapshots = repo_folder / "snapshots"
    if snapshots.is_dir():
        for child in sorted(snapshots.iterdir(), reverse=True):
            if _snapshot_ready(child):
                return child
    for candidate in direct_candidates:
        if _snapshot_ready(candidate):
            return candidate
    return None


def is_model_installed(download_root: str | Path, model: str) -> bool:
    return installed_model_path(download_root, model) is not None


def _dir_size(path: Path) -> int:
    if not path.exists():
        return 0
    total = 0
    try:
        for root, _dirs, files in os.walk(path):
            for filename in files:
                full = Path(root) / filename
                try:
                    if full.is_symlink():
                        continue
                    total += full.stat().st_size
                except OSError:
                    continue
    except OSError:
        pass
    return int(total)


def _remote_total_bytes(repo_id: str) -> int:
    try:
        from huggingface_hub import HfApi

        info = HfApi().model_info(repo_id=repo_id, files_metadata=True)
        total = 0
        for item in getattr(info, "siblings", None) or []:
            name = str(getattr(item, "rfilename", "") or "")
            if not _allowed(name):
                continue
            size = getattr(item, "size", None)
            if size is None:
                lfs = getattr(item, "lfs", None)
                size = getattr(lfs, "size", None) if lfs is not None else None
            total += int(size or 0)
        return total
    except Exception:  # noqa: BLE001 - progress falls back to indeterminate
        return 0


def _key(download_root: str | Path, model: str) -> tuple[str, str]:
    return (str(Path(download_root).expanduser().resolve()), normalize_model_name(model))


def _snapshot(model: str, download_root: str | Path) -> dict[str, Any]:
    key = _key(download_root, model)
    with _LOCK:
        state = _STATES.get(key)
        if state is not None:
            return dict(state)
    installed = installed_model_path(download_root, model)
    if installed is not None:
        size = _dir_size(Path(download_root).expanduser() / cache_folder_name(model))
        return {
            "model": normalize_model_name(model),
            "state": "ready",
            "downloaded": size,
            "total": size,
            "path": str(installed),
            "error": "",
        }
    return {
        "model": normalize_model_name(model),
        "state": "missing",
        "downloaded": 0,
        "total": 0,
        "path": "",
        "error": "",
    }


def get_state(download_root: str | Path, model: str) -> dict[str, Any]:
    """Return current download/readiness state for a local Whisper model."""
    return _snapshot(model, download_root)


def _set_state(key: tuple[str, str], **updates: Any) -> dict[str, Any]:
    with _LOCK:
        state = _STATES.setdefault(
            key,
            {
                "model": key[1],
                "state": "missing",
                "downloaded": 0,
                "total": 0,
                "path": "",
                "error": "",
            },
        )
        state.update(updates)
        return dict(state)


def start_download(download_root: str | Path, model: str) -> dict[str, Any]:
    """Start downloading a Whisper model in the background if needed and return its state."""
    root = Path(download_root).expanduser()
    normalized = normalize_model_name(model)
    key = _key(root, normalized)
    installed = installed_model_path(root, normalized)
    if installed is not None:
        size = _dir_size(root / cache_folder_name(normalized))
        return _set_state(key, state="ready", downloaded=size, total=size, path=str(installed), error="")
    with _LOCK:
        current = _STATES.get(key)
        if current is not None and current.get("state") == "downloading":
            return dict(current)
        _STATES[key] = {
            "model": normalized,
            "state": "downloading",
            "downloaded": 0,
            "total": 0,
            "path": "",
            "error": "",
        }

    def worker() -> None:
        repo_id = repo_id_for(normalized)
        folder = root / cache_folder_name(normalized)
        total = _remote_total_bytes(repo_id)
        _set_state(key, state="downloading", downloaded=_dir_size(folder), total=total, error="")
        stop_monitor = threading.Event()

        def monitor() -> None:
            while not stop_monitor.wait(0.3):
                _set_state(key, downloaded=_dir_size(folder))

        monitor_thread = threading.Thread(target=monitor, daemon=True, name="mydive-whisper-progress")
        monitor_thread.start()
        try:
            from huggingface_hub import snapshot_download

            kwargs: dict[str, Any] = {
                "repo_id": repo_id,
                "cache_dir": str(root),
                "allow_patterns": ALLOW_PATTERNS,
                "local_files_only": False,
            }
            try:
                ensure_pyav_compat()
                from faster_whisper.utils import disabled_tqdm

                kwargs["tqdm_class"] = disabled_tqdm
            except Exception:  # noqa: BLE001
                pass
            snapshot_download(**kwargs)
            stop_monitor.set()
            monitor_thread.join(timeout=1.0)
            path = installed_model_path(root, normalized)
            if path is None:
                _set_state(key, state="error", error="Файлы модели не найдены после загрузки.")
                return
            size = _dir_size(folder)
            _set_state(
                key,
                state="ready",
                downloaded=size,
                total=max(size, total),
                path=str(path),
                error="",
            )
        except Exception as exc:  # noqa: BLE001 - surface in settings UI
            stop_monitor.set()
            monitor_thread.join(timeout=1.0)
            _set_state(key, state="error", error=f"{type(exc).__name__}: {exc}")

    threading.Thread(target=worker, daemon=True, name="mydive-whisper-download").start()
    time.sleep(0)  # yield so the initial state is visible immediately
    return _snapshot(normalized, root)


def format_bytes(value: int | float) -> str:
    size = float(value or 0)
    if size >= 1024 * 1024 * 1024:
        return f"{size / (1024 * 1024 * 1024):.2f} ГБ"
    return f"{size / (1024 * 1024):.1f} МБ"
