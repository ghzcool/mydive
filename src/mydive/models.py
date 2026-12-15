"""Download helpers for local model files (Vosk wake-word model)."""

from __future__ import annotations

import shutil
import zipfile
from pathlib import Path

from .config import Config

VOSK_RU_URL = "https://alphacephei.com/vosk/models/vosk-model-small-ru-0.22.zip"
VOSK_RU_DIR = "vosk-model-small-ru-0.22"


def _looks_like_model(path: Path) -> bool:
    return path.is_dir() and any((path / marker).exists() for marker in ("conf", "am", "graph", "README"))


def _safe_extract(zip_path: Path, dest_dir: Path) -> None:
    dest_dir.mkdir(parents=True, exist_ok=True)
    base = dest_dir.resolve()
    with zipfile.ZipFile(zip_path) as zf:
        for member in zf.infolist():
            target = (dest_dir / member.filename).resolve()
            if base != target and base not in target.parents:
                raise RuntimeError(f"Unsafe path in archive: {member.filename}")
        zf.extractall(dest_dir)


def install_wake_model_from_zip(cfg: Config, zip_path: Path, url: str = VOSK_RU_URL) -> Path:
    """Extract a downloaded wake-word archive into the configured model path."""
    configured = cfg.get("wake.vosk.model_path", f"models/{VOSK_RU_DIR}")
    destination = cfg.resolve_path(configured)
    if _looks_like_model(destination):
        print(f"Wake-word model already installed at {destination}")
        return destination
    destination.parent.mkdir(parents=True, exist_ok=True)
    try:
        _safe_extract(zip_path, destination.parent)
    except zipfile.BadZipFile as exc:
        raise RuntimeError(f"Downloaded file is not a valid zip archive: {zip_path}") from exc

    if _looks_like_model(destination):
        return destination
    # Archive root directory may have a different name; find it and move/rename.
    candidates = [p for p in destination.parent.iterdir() if _looks_like_model(p) and p != destination]
    if not candidates:
        raise RuntimeError(f"No Vosk model directory found inside {zip_path}")
    source = candidates[0]
    if destination.exists():
        shutil.rmtree(destination)
    source.rename(destination)
    return destination


def download_wake_model(cfg: Config, target: str = "all", force: bool = False) -> int:
    if target not in {"all", "wake"}:
        print(f"Unknown model target: {target}")
        return 2
    import httpx

    url = str(cfg.get("wake.vosk.download_url", VOSK_RU_URL))
    destination = cfg.resolve_path(cfg.get("wake.vosk.model_path", f"models/{VOSK_RU_DIR}"))
    if _looks_like_model(destination) and not force:
        print(f"Wake-word model already installed at {destination}")
        return 0
    if force and destination.exists():
        shutil.rmtree(destination)
    models_dir = destination.parent
    models_dir.mkdir(parents=True, exist_ok=True)
    zip_path = models_dir / f"{destination.name}.zip"
    print(f"Downloading Vosk Russian model from {url} ...")
    total = 0
    with httpx.stream("GET", url, follow_redirects=True, timeout=httpx.Timeout(120.0, connect=30.0)) as response:
        response.raise_for_status()
        with zip_path.open("wb") as fh:
            for chunk in response.iter_bytes(chunk_size=1024 * 256):
                fh.write(chunk)
                total += len(chunk)
    print(f"Downloaded {total / (1024 * 1024):.1f} MB; extracting ...")
    try:
        path = install_wake_model_from_zip(cfg, zip_path, url)
    finally:
        try:
            zip_path.unlink()
        except OSError:
            pass
    print(f"Wake-word model installed at {path}")
    return 0
