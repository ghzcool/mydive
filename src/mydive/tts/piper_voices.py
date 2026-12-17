"""Piper voice catalog checks and background voice downloads."""

from __future__ import annotations

import re
import threading
from pathlib import Path
from typing import Any

VOICE_ID_RE = re.compile(r"^[A-Za-z0-9_.-]+$")

_LOCK = threading.Lock()
_STATES: dict[tuple[str, str], dict[str, Any]] = {}
_THREADS: dict[tuple[str, str], threading.Thread] = {}


def voice_key(model_dir: str | Path, voice: str) -> tuple[str, str]:
    import os

    raw = os.path.abspath(os.path.expanduser(str(Path(model_dir).expanduser())))
    return (os.path.normcase(raw), str(voice or "").strip())


def valid_voice_id(voice: str) -> bool:
    text = str(voice or "").strip()
    return bool(text) and bool(VOICE_ID_RE.match(text)) and ".." not in text and len(text) <= 100


def voice_paths(model_dir: str | Path, voice: str) -> tuple[Path, Path]:
    base = Path(model_dir).expanduser()
    name = str(voice or "").strip()
    return base / f"{name}.onnx", base / f"{name}.onnx.json"


def is_voice_installed(model_dir: str | Path, voice: str) -> bool:
    onnx_path, json_path = voice_paths(model_dir, voice)
    try:
        return (
            onnx_path.is_file()
            and onnx_path.stat().st_size > 0
            and json_path.is_file()
            and json_path.stat().st_size > 0
        )
    except OSError:
        return False


def installed_voices(model_dir: str | Path) -> list[str]:
    base = Path(model_dir).expanduser()
    if not base.is_dir():
        return []
    voices: list[str] = []
    for onnx_path in sorted(base.glob("*.onnx")):
        voice = onnx_path.stem
        if is_voice_installed(base, voice):
            voices.append(voice)
    return voices


def _dir_size_for_voice(model_dir: Path, voice: str) -> int:
    total = 0
    for path in model_dir.glob(f"*{voice}*"):
        try:
            if path.is_file():
                total += path.stat().st_size
        except OSError:
            continue
    return total


def get_voice_state(model_dir: str | Path, voice: str) -> dict[str, Any]:
    name = str(voice or "").strip()
    base = Path(model_dir).expanduser()
    key = voice_key(base, name)
    with _LOCK:
        state = _STATES.get(key)
        thread = _THREADS.get(key)
        if state is not None:
            result = dict(state)
        else:
            result = {}
    if result.get("state") == "downloading" and (thread is None or not thread.is_alive()):
        # Thread finished without updating state properly; inspect disk.
        if is_voice_installed(base, name):
            return _set_state(key, state="ready", downloaded=_dir_size_for_voice(base, name), total=_dir_size_for_voice(base, name), path=str(voice_paths(base, name)[0]), error="")
        return _set_state(key, state="error", error="voice download interrupted")
    if result:
        return result
    if is_voice_installed(base, name):
        size = _dir_size_for_voice(base, name)
        return _set_state(key, state="ready", downloaded=size, total=size, path=str(voice_paths(base, name)[0]), error="")
    return {
        "voice": name,
        "state": "missing",
        "downloaded": 0,
        "total": 0,
        "path": "",
        "error": "",
    }


def _set_state(key: tuple[str, str], **updates: Any) -> dict[str, Any]:
    with _LOCK:
        state = _STATES.setdefault(
            key,
            {
                "voice": key[1],
                "state": "missing",
                "downloaded": 0,
                "total": 0,
                "path": "",
                "error": "",
            },
        )
        state.update(updates)
        return dict(state)


def start_voice_download(model_dir: str | Path, voice: str) -> dict[str, Any]:
    """Start downloading a Piper voice in the background and return its state."""
    name = str(voice or "").strip()
    if not valid_voice_id(name):
        raise ValueError("invalid Piper voice id (use e.g. ru_RU-denis-medium)")
    base = Path(model_dir).expanduser()
    key = voice_key(base, name)
    if is_voice_installed(base, name):
        size = _dir_size_for_voice(base, name)
        return _set_state(key, state="ready", downloaded=size, total=size, path=str(voice_paths(base, name)[0]), error="")
    with _LOCK:
        existing = _THREADS.get(key)
        if existing is not None and existing.is_alive():
            return dict(_STATES.get(key, {"voice": name, "state": "downloading", "downloaded": 0, "total": 0, "path": "", "error": ""}))
        _STATES[key] = {
            "voice": name,
            "state": "downloading",
            "downloaded": _dir_size_for_voice(base, name),
            "total": 0,
            "path": "",
            "error": "",
        }

    def worker() -> None:
        base.mkdir(parents=True, exist_ok=True)
        try:
            try:
                from piper_tts.download_voices import download_voice  # type: ignore[import-not-found]
            except ImportError:
                from piper.download_voices import download_voice  # type: ignore[import-not-found]
            current_name = download_voice(name, base)
            final_name = str(current_name or name)
            if not is_voice_installed(base, final_name):
                _set_state(key, state="error", error=f"voice files were not created for {final_name}")
                return
            size = _dir_size_for_voice(base, final_name)
            _set_state(
                key,
                state="ready",
                downloaded=size,
                total=size,
                path=str(voice_paths(base, final_name)[0]),
                error="",
                resolved_voice=final_name,
            )
        except Exception as exc:  # noqa: BLE001 - surface in settings UI
            _set_state(key, state="error", error=f"{type(exc).__name__}: {exc}")

    thread = threading.Thread(target=worker, daemon=True, name=f"mydive-piper-download-{name}")
    with _LOCK:
        _THREADS[key] = thread
        initial = dict(_STATES[key])
    thread.start()
    return initial


def reset_states() -> None:
    """Test helper: clear cached download states/threads."""
    with _LOCK:
        _STATES.clear()
        _THREADS.clear()
