"""Runtime loading of dependency packs (zip archives downloaded with the separate resources release)."""

from __future__ import annotations

import os
import shutil
import sys
import zipfile
from pathlib import Path

from .frozen import is_frozen, user_data_dir


def deps_root_dir() -> Path:
    """Directory containing downloaded dependency zips/extracted packs in the user data folder."""
    return user_data_dir() / "deps"


def _zip_key(path: Path) -> str:
    stat = path.stat()
    return f"{stat.st_size}-{stat.st_mtime_ns}"


def _safe_extract(zip_path: Path, target: Path) -> None:
    tmp = target.with_name(target.name + f".tmp-{os.getpid()}")
    if tmp.exists():
        shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True, exist_ok=True)
    try:
        with zipfile.ZipFile(zip_path) as archive:
            for info in archive.infolist():
                name = info.filename.replace("\\", "/")
                parts = Path(name).parts
                if name.startswith("/") or ".." in parts or (len(parts) > 1 and parts[0] == ""):
                    raise RuntimeError(f"unsafe path in dependency pack {zip_path.name}: {info.filename}")
            archive.extractall(tmp)
        (tmp / ".ready").write_text("ok", encoding="utf-8")
        if target.exists():
            shutil.rmtree(target, ignore_errors=True)
        try:
            tmp.replace(target)
        except OSError:
            # Another process may have extracted the same pack concurrently.
            if target.is_dir():
                shutil.rmtree(tmp, ignore_errors=True)
            else:
                raise
    finally:
        if tmp.exists():
            shutil.rmtree(tmp, ignore_errors=True)


def extract_dependency_packs(deps_dir: str | Path) -> list[Path]:
    """Extract all deps/*.zip packs to versioned folders and prepend them to sys.path."""
    root = Path(deps_dir).expanduser()
    extracted: list[Path] = []
    if not root.is_dir():
        return extracted
    target_root = root / "_extracted"
    target_root.mkdir(parents=True, exist_ok=True)
    keep: set[str] = set()
    for zip_path in sorted(root.glob("*.zip")):
        try:
            key = _zip_key(zip_path)
        except OSError:
            continue
        target = target_root / f"{zip_path.stem}-{key}"
        keep.add(target.name)
        if not (target / ".ready").is_file():
            try:
                _safe_extract(zip_path, target)
            except Exception as exc:  # noqa: BLE001 - one bad pack must not break the app; caller/selfcheck reports it
                print(f"[deps] failed to extract {zip_path.name}: {type(exc).__name__}: {exc}", flush=True)
                continue
        if target.is_dir():
            target_text = str(target)
            if target_text not in sys.path:
                sys.path.insert(0, target_text)
            extracted.append(target)
    # Remove stale extracted versions not referenced by the current zips.
    try:
        for child in target_root.iterdir():
            if child.is_dir() and child.name not in keep and ".tmp-" not in child.name:
                shutil.rmtree(child, ignore_errors=True)
    except Exception:  # noqa: BLE001
        pass
    return extracted


def extracted_pack_dirs(pack_name: str, deps_dir: str | Path | None = None) -> list[Path]:
    """Return extracted, ready pack directories for one dependency pack (newest first)."""
    root = Path(deps_dir) if deps_dir is not None else deps_root_dir()
    extracted_root = root / "_extracted"
    if not extracted_root.is_dir():
        return []
    prefix = f"{pack_name}-"
    found: list[Path] = []
    for child in extracted_root.iterdir():
        if child.is_dir() and child.name.startswith(prefix) and (child / ".ready").is_file():
            found.append(child)
    found.sort(key=lambda path: (path.stat().st_mtime_ns, path.name), reverse=True)
    return found


def setup_resource_dependencies(deps_dir: str | Path | None = None, *, force: bool = False) -> list[Path]:
    """Load dependency packs for the frozen app (no-op in development unless force/deps_dir is given)."""
    if deps_dir is None:
        if not is_frozen() and not force:
            return []
        deps_dir = deps_root_dir()
    return extract_dependency_packs(deps_dir)


def dependency_pack_names() -> list[str]:
    return ["playwright", "vosk", "onnxruntime", "ctranslate2", "piper_tts", "pyside6", "tinyasr", "sdcpp"]
