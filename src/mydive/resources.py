"""Incremental resource manager: local models/resources are versioned and updated separately from the app."""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, Callable
from urllib.parse import quote

DEFAULT_MANIFEST_URL = (
    "https://github.com/ghzcool/mydive/releases/download/resources-v1/resources-manifest.json"
)
RESOURCES_TAG = "resources-v1"
RESOURCES_RELEASE_NAME = "MyDive Resources v1"


@dataclass
class ResourceFile:
    path: str
    asset: str
    sha256: str
    size: int = 0


def asset_name_for_path(relative_path: str) -> str:
    return relative_path.replace("\\", "/").strip("/").replace("/", "__")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _safe_relative(path: str) -> str:
    posix = PurePosixPath(str(path).replace("\\", "/"))
    if posix.is_absolute() or any(part in {"..", ""} for part in posix.parts):
        raise ValueError(f"unsafe resource path: {path}")
    return str(posix)


def parse_manifest(manifest: dict[str, Any]) -> tuple[str, str, list[ResourceFile]]:
    if not isinstance(manifest, dict):
        raise ValueError("invalid resource manifest")
    version = str(manifest.get("version", ""))
    base_url = str(manifest.get("base_url", "") or "")
    files: list[ResourceFile] = []
    for item in manifest.get("files", []) or []:
        if not isinstance(item, dict):
            continue
        rel = _safe_relative(str(item.get("path", "")))
        # Obsolete: the old stable-diffusion.cpp runtime is no longer used
        # (local Z-Image runs in-process through diffusers).
        if rel == "sdcpp" or rel.startswith("sdcpp/"):
            continue
        asset = str(item.get("asset") or asset_name_for_path(rel))
        files.append(
            ResourceFile(
                path=rel,
                asset=asset,
                sha256=str(item.get("sha256", "")).lower(),
                size=int(item.get("size", 0) or 0),
            )
        )
    return version, base_url, files


def fetch_manifest(url: str, *, client: Any = None, timeout: float = 20.0) -> dict[str, Any]:
    import httpx

    headers = {"User-Agent": "mydive-resources/1.0", "Cache-Control": "no-cache"}
    if client is not None:
        response = client.get(url, headers=headers)
    else:
        response = httpx.get(url, headers=headers, follow_redirects=True, timeout=timeout)
    response.raise_for_status()
    data = response.json()
    if not isinstance(data, dict):
        raise ValueError("invalid resource manifest")
    return data


def build_manifest(root: Path, version: str, base_url: str, paths: list[str]) -> dict[str, Any]:
    files: list[dict[str, Any]] = []
    for rel in sorted(paths):
        rel = _safe_relative(rel)
        local = Path(root) / rel
        if not local.is_file():
            raise FileNotFoundError(local)
        files.append(
            {
                "path": rel,
                "asset": asset_name_for_path(rel),
                "sha256": sha256_file(local),
                "size": local.stat().st_size,
            }
        )
    return {"version": version, "base_url": base_url, "files": files}


def plan_resource_updates(
    manifest: dict[str, Any],
    root: str | Path,
    *,
    progress: Callable[[str], None] | None = None,
) -> list[ResourceFile]:
    """Return only missing or changed files (by size + sha256); unchanged files are skipped."""
    _version, _base, files = parse_manifest(manifest)
    root = Path(root)
    needed: list[ResourceFile] = []
    for item in files:
        target = root / item.path
        if target.is_file():
            try:
                if item.size and target.stat().st_size != item.size:
                    raise ValueError("size")
                if sha256_file(target) == item.sha256:
                    continue
            except Exception:  # noqa: BLE001
                pass
        needed.append(item)
        if progress is not None:
            try:
                progress(f"need {item.path}")
            except Exception:  # noqa: BLE001
                pass
    return needed


def resource_status(manifest: dict[str, Any], root: str | Path) -> dict[str, Any]:
    _version, _base, files = parse_manifest(manifest)
    root = Path(root)
    missing = 0
    changed = 0
    present = 0
    needed_bytes = 0
    for item in files:
        target = root / item.path
        ok = False
        if target.is_file():
            try:
                ok = target.stat().st_size == item.size and sha256_file(target) == item.sha256
            except Exception:  # noqa: BLE001
                ok = False
        if ok:
            present += 1
        else:
            if target.exists():
                changed += 1
            else:
                missing += 1
            needed_bytes += item.size
    return {
        "total_files": len(files),
        "present_files": present,
        "missing_files": missing,
        "changed_files": changed,
        "update_count": missing + changed,
        "needed_bytes": needed_bytes,
    }


def sync_resources(
    manifest: dict[str, Any],
    root: str | Path,
    *,
    client: Any = None,
    base_url: str | None = None,
    timeout: float = 120.0,
    on_file: Callable[[ResourceFile, int, int, int], None] | None = None,
) -> dict[str, Any]:
    """Download only missing/changed resource files, verify sha256 and atomically replace them."""
    import httpx

    version, manifest_base, files = parse_manifest(manifest)
    root = Path(root)
    base = (base_url or manifest_base or "").rstrip("/")
    needed = plan_resource_updates(manifest, root)
    result: dict[str, Any] = {
        "version": version,
        "total_files": len(files),
        "downloaded_files": 0,
        "downloaded_bytes": 0,
        "paths": [],
    }
    if not needed:
        return result
    if not base:
        raise RuntimeError("resource manifest has no base_url")
    own_client = None
    if client is None:
        own_client = httpx.Client(follow_redirects=True, timeout=timeout)
        client = own_client
    try:
        for index, item in enumerate(needed, start=1):
            url = f"{base}/{quote(item.asset)}"
            target = root / item.path
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp = target.with_name(target.name + ".part")
            size = 0
            try:
                with client.stream("GET", url) as response:
                    response.raise_for_status()
                    with tmp.open("wb") as fh:
                        for chunk in response.iter_bytes(chunk_size=1024 * 256):
                            if not chunk:
                                continue
                            fh.write(chunk)
                            size += len(chunk)
                if item.size and size != item.size:
                    raise RuntimeError(f"size mismatch for {item.path}: {size} != {item.size}")
                actual = sha256_file(tmp)
                if item.sha256 and actual != item.sha256:
                    raise RuntimeError(f"sha256 mismatch for {item.path}")
                os.replace(tmp, target)
            finally:
                try:
                    if tmp.exists():
                        tmp.unlink()
                except OSError:
                    pass
            result["downloaded_files"] += 1
            result["downloaded_bytes"] += size
            result["paths"].append(item.path)
            if on_file is not None:
                try:
                    on_file(item, index, len(needed), size)
                except Exception:  # noqa: BLE001
                    pass
    finally:
        if own_client is not None:
            own_client.close()
    return result


def local_resource_paths(root: str | Path) -> list[str]:
    """List files currently present under models/ (for publishing a manifest)."""
    root = Path(root)
    prefixes = ("models/vosk-model-small-ru-0.22", "models/piper")
    paths: list[str] = []
    for prefix in prefixes:
        base = root / prefix
        if not base.is_dir():
            continue
        paths.extend(str(p.relative_to(root)).replace("\\", "/") for p in base.rglob("*") if p.is_file())
    deps_base = root / "deps"
    if deps_base.is_dir():
        paths.extend(
            str(p.relative_to(root)).replace("\\", "/")
            for p in deps_base.glob("*.zip")
            if p.is_file()
        )
    return sorted(paths)
