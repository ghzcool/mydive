"""Download helpers for local model files (Vosk wake-word models, Piper voices)."""

from __future__ import annotations

import shutil
import tempfile
import threading
import zipfile
from pathlib import Path
from typing import Any, Callable

from .config import Config

VOSK_RU_URL = "https://alphacephei.com/vosk/models/vosk-model-small-ru-0.22.zip"
VOSK_RU_DIR = "vosk-model-small-ru-0.22"

# Selectable Vosk Russian wake-word models. Larger full models are more accurate
# and produce fewer false wake-word triggers at the cost of RAM/startup time.
VOSK_WAKE_MODELS: tuple[dict[str, Any], ...] = (
    {
        "name": "vosk-model-small-ru-0.22",
        "path": "models/vosk-model-small-ru-0.22",
        "url": VOSK_RU_URL,
        "bytes": 46236750,
        "size": "~46 МБ",
        "title": "small-ru-0.22 — быстрая, лёгкая (по умолчанию)",
        "note": "мало памяти, но больше ложных срабатываний",
    },
    {
        "name": "vosk-model-ru-0.22",
        "path": "models/vosk-model-ru-0.22",
        "url": "https://alphacephei.com/vosk/models/vosk-model-ru-0.22.zip",
        "bytes": 1559419132,
        "size": "~1.5 ГБ",
        "title": "ru-0.22 — полная, точнее и меньше ложных срабатываний",
        "note": "требует ~2 ГБ ОЗУ, дольше загружается",
    },
    {
        "name": "vosk-model-ru-0.42",
        "path": "models/vosk-model-ru-0.42",
        "url": "https://alphacephei.com/vosk/models/vosk-model-ru-0.42.zip",
        "bytes": 1937602113,
        "size": "~1.9 ГБ",
        "title": "ru-0.42 — новая полная, максимальная точность",
        "note": "требует ~3 ГБ ОЗУ, самая низкая частота ложных срабатываний",
    },
)

_WAKE_DOWNLOAD_LOCK = threading.Lock()
_WAKE_DOWNLOAD_STATES: dict[str, dict[str, Any]] = {}


def _looks_like_model(path: Path) -> bool:
    return path.is_dir() and any((path / marker).exists() for marker in ("conf", "am", "graph", "README"))


def _normalized(value: str | Path) -> str:
    return str(value).replace("\\", "/").strip().rstrip("/")


def wake_model_preset(model_path: str | Path | None) -> dict[str, Any] | None:
    """Return the known Vosk wake-model preset for a configured path/name."""
    raw = _normalized(model_path or "")
    if not raw:
        return None
    name = raw.rsplit("/", 1)[-1]
    for preset in VOSK_WAKE_MODELS:
        if raw == preset["path"] or name == preset["name"]:
            return dict(preset)
    return None


def resolve_wake_model_path(value: str | Path | None) -> str:
    """Resolve a preset id/name/path to its configured relative model path."""
    raw = str(value or "").strip()
    if not raw:
        return ""
    normalized = _normalized(raw)
    aliases = {
        "small": "models/vosk-model-small-ru-0.22",
        "small-ru-0.22": "models/vosk-model-small-ru-0.22",
        "vosk-model-small-ru-0.22": "models/vosk-model-small-ru-0.22",
        "ru-0.22": "models/vosk-model-ru-0.22",
        "vosk-model-ru-0.22": "models/vosk-model-ru-0.22",
        "ru-0.42": "models/vosk-model-ru-0.42",
        "vosk-model-ru-0.42": "models/vosk-model-ru-0.42",
    }
    if normalized.lower() in aliases:
        return aliases[normalized.lower()]
    preset = wake_model_preset(normalized)
    if preset is not None:
        return str(preset["path"])
    return raw


def _wake_model_url(cfg: Config, configured_path: str, model_path: str | None) -> str:
    override = str(cfg.get("wake.vosk.download_url", "") or "").strip()
    if model_path is None:
        if override:
            return override
        preset = wake_model_preset(configured_path)
        return str(preset["url"]) if preset else VOSK_RU_URL
    preset = wake_model_preset(model_path)
    same = _normalized(model_path) == _normalized(configured_path)
    if override and (same or preset is None):
        return override
    if preset is not None:
        return str(preset["url"])
    return override or VOSK_RU_URL


def _safe_extract(zip_path: Path, dest_dir: Path) -> None:
    dest_dir.mkdir(parents=True, exist_ok=True)
    base = dest_dir.resolve()
    with zipfile.ZipFile(zip_path) as zf:
        for member in zf.infolist():
            target = (dest_dir / member.filename).resolve()
            if base != target and base not in target.parents:
                raise RuntimeError(f"Unsafe path in archive: {member.filename}")
        zf.extractall(dest_dir)


def _wake_download_key(destination: Path) -> str:
    return str(destination)


def wake_model_download_state(cfg: Config, model_path: str | Path | None = None) -> dict[str, Any]:
    """Return installed/download state for a Vosk wake-word model path."""
    configured = str(cfg.get("wake.vosk.model_path", f"models/{VOSK_RU_DIR}") or f"models/{VOSK_RU_DIR}")
    chosen = str(model_path) if model_path else configured
    destination = cfg.resolve_path(chosen)
    key = _wake_download_key(destination)
    with _WAKE_DOWNLOAD_LOCK:
        current = _WAKE_DOWNLOAD_STATES.get(key)
        snapshot = dict(current) if current is not None else None
    installed = _looks_like_model(destination)
    if installed and (snapshot is None or snapshot.get("state") != "downloading"):
        preset = wake_model_preset(chosen)
        total = int(preset["bytes"]) if preset else 0
        return {
            "model_path": chosen,
            "state": "ready",
            "downloaded": total,
            "total": total,
            "path": str(destination),
            "error": "",
        }
    if snapshot is not None:
        return snapshot
    return {
        "model_path": chosen,
        "state": "missing",
        "downloaded": 0,
        "total": int(wake_model_preset(chosen)["bytes"]) if wake_model_preset(chosen) else 0,
        "path": "",
        "error": "",
    }


def start_wake_model_download(
    cfg: Config,
    model_path: str | Path | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """Start downloading the selected Vosk wake-word model in the background."""
    configured = str(cfg.get("wake.vosk.model_path", f"models/{VOSK_RU_DIR}") or f"models/{VOSK_RU_DIR}")
    chosen = str(model_path) if model_path else configured
    destination = cfg.resolve_path(chosen)
    key = _wake_download_key(destination)
    preset = wake_model_preset(chosen)
    if _looks_like_model(destination) and not force:
        return wake_model_download_state(cfg, chosen)
    with _WAKE_DOWNLOAD_LOCK:
        current = _WAKE_DOWNLOAD_STATES.get(key)
        if current is not None and current.get("state") == "downloading":
            return dict(current)
        _WAKE_DOWNLOAD_STATES[key] = {
            "model_path": chosen,
            "state": "downloading",
            "downloaded": 0,
            "total": int(preset["bytes"]) if preset else 0,
            "path": "",
            "error": "",
        }

    def set_state(**updates: Any) -> None:
        with _WAKE_DOWNLOAD_LOCK:
            state = _WAKE_DOWNLOAD_STATES.setdefault(key, {})
            state.update(updates)

    def report(downloaded: int, total: int) -> None:
        set_state(downloaded=int(downloaded), total=int(total))

    def worker() -> None:
        try:
            download_wake_model(
                cfg,
                target="wake",
                force=force,
                model_path=chosen,
                quiet=True,
                progress=report,
            )
            if not _looks_like_model(destination):
                raise RuntimeError("Файлы модели не найдены после загрузки.")
            total = int(preset["bytes"]) if preset else 0
            set_state(
                state="ready",
                downloaded=total,
                total=total,
                path=str(destination),
                error="",
            )
        except Exception as exc:  # noqa: BLE001 - surface in settings UI
            with _WAKE_DOWNLOAD_LOCK:
                state = _WAKE_DOWNLOAD_STATES.setdefault(key, {})
                downloaded = int(state.get("downloaded") or 0)
                total = int(state.get("total") or 0)
            set_state(
                state="error",
                downloaded=downloaded,
                total=total,
                error=f"{type(exc).__name__}: {exc}",
            )

    threading.Thread(target=worker, daemon=True, name="mydive-wake-model-download").start()
    return wake_model_download_state(cfg, chosen)


def install_wake_model_from_zip(
    cfg: Config,
    zip_path: Path,
    url: str = VOSK_RU_URL,
    *,
    model_path: str | None = None,
) -> Path:
    """Extract a downloaded wake-word archive into the configured model path."""
    configured = model_path or cfg.get("wake.vosk.model_path", f"models/{VOSK_RU_DIR}")
    destination = cfg.resolve_path(str(configured))
    if _looks_like_model(destination):
        print(f"Wake-word model already installed at {destination}")
        return destination
    destination.parent.mkdir(parents=True, exist_ok=True)
    temp_dir = Path(tempfile.mkdtemp(prefix=".vosk-extract-", dir=str(destination.parent)))
    try:
        try:
            _safe_extract(zip_path, temp_dir)
        except zipfile.BadZipFile as exc:
            raise RuntimeError(f"Downloaded file is not a valid zip archive: {zip_path}") from exc
        if _looks_like_model(temp_dir):
            source = temp_dir
        else:
            candidates = [p for p in temp_dir.iterdir() if _looks_like_model(p)]
            if not candidates:
                raise RuntimeError(f"No Vosk model directory found inside {zip_path}")
            source = candidates[0]
        if destination.exists():
            shutil.rmtree(destination)
        shutil.move(str(source), str(destination))
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)
    return destination


def download_piper_voices(cfg: Config, voices: list[str] | None = None) -> int:
    """Download Piper ONNX voice models into the configured model directory."""
    try:
        from piper.download_voices import download_voice
    except ImportError as exc:
        raise RuntimeError("piper-tts is not installed. Run: uv sync --extra piper") from exc

    model_dir = cfg.resolve_path(cfg.get("tts.piper.model_dir", "models/piper"))
    model_dir.mkdir(parents=True, exist_ok=True)
    if voices is None:
        voices = [str(cfg.get("tts.piper.voice", "ru_RU-irina-medium") or "ru_RU-irina-medium")]
    for voice in voices:
        onnx_path = model_dir / f"{voice}.onnx"
        json_path = model_dir / f"{voice}.onnx.json"
        if onnx_path.is_file() and json_path.is_file():
            print(f"Piper voice already installed: {voice} ({model_dir})")
            continue
        print(f"Downloading Piper voice {voice} ...")
        download_voice(voice, model_dir)
        if not onnx_path.is_file():
            print(f"Piper voice download failed for {voice}")
            return 1
        print(f"Piper voice installed: {voice}")
    return 0


def download_wake_model(
    cfg: Config,
    target: str = "all",
    force: bool = False,
    *,
    model_path: str | None = None,
    quiet: bool = False,
    progress: Callable[[int, int], None] | None = None,
) -> int:
    if target not in {"all", "wake"}:
        print(f"Unknown model target: {target}")
        return 2
    import httpx

    def say(message: str) -> None:
        if not quiet:
            print(message)

    configured = str(cfg.get("wake.vosk.model_path", f"models/{VOSK_RU_DIR}") or f"models/{VOSK_RU_DIR}")
    chosen = model_path or configured
    destination = cfg.resolve_path(chosen)
    url = _wake_model_url(cfg, configured, model_path)
    if _looks_like_model(destination) and not force:
        say(f"Wake-word model already installed at {destination}")
        return 0
    if force and destination.exists():
        shutil.rmtree(destination)
    models_dir = destination.parent
    models_dir.mkdir(parents=True, exist_ok=True)
    part_path = models_dir / f"{destination.name}.zip.part"
    zip_path = models_dir / f"{destination.name}.zip"
    if force:
        try:
            part_path.unlink()
        except OSError:
            pass
    existing = part_path.stat().st_size if part_path.is_file() else 0
    headers: dict[str, str] = {}
    if existing > 0:
        headers["Range"] = f"bytes={existing}-"
    say(f"Downloading Vosk Russian model from {url} ...")
    downloaded = existing
    total = 0
    with httpx.stream(
        "GET",
        url,
        follow_redirects=True,
        headers=headers or None,
        timeout=httpx.Timeout(120.0, connect=30.0),
    ) as response:
        status = int(getattr(response, "status_code", 200) or 200)
        if existing and status == 416:
            total = existing
            if progress is not None:
                progress(downloaded, total)
        else:
            response.raise_for_status()
            if existing and status != 206:
                existing = 0
                downloaded = 0
                mode = "wb"
            else:
                mode = "ab" if existing else "wb"
            length_header = response.headers.get("content-length") if hasattr(response, "headers") else None
            try:
                total = existing + int(length_header or 0)
            except (TypeError, ValueError):
                total = 0
            if progress is not None:
                progress(downloaded, total)
            with part_path.open(mode) as fh:
                for chunk in response.iter_bytes(chunk_size=1024 * 256):
                    fh.write(chunk)
                    downloaded += len(chunk)
                    if progress is not None:
                        progress(downloaded, total)
    if not part_path.is_file():
        raise RuntimeError(f"Downloaded file was not saved: {part_path}")
    if total > 0 and downloaded < total:
        raise RuntimeError(f"Incomplete download: {downloaded} of {total} bytes")
    part_path.replace(zip_path)
    say(f"Downloaded {downloaded / (1024 * 1024):.1f} MB; extracting ...")
    try:
        path = install_wake_model_from_zip(cfg, zip_path, url, model_path=chosen)
    finally:
        try:
            zip_path.unlink()
        except OSError:
            pass
    say(f"Wake-word model installed at {path}")
    return 0
