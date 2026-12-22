"""Download and install portable media tools (ImageMagick, FFmpeg) into the MyDive data dir.

The Windows installer runs the same steps in ``installer/install_resources.ps1``.
The app calls this module on resource updates and on demand when an
ImageMagick/FFmpeg tool is used while its executable is missing (for example
after updating from an older release or if the installer resource phase failed).
"""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import tempfile
import threading
import zipfile
from pathlib import Path
from typing import Any, Callable

IMAGEMAGICK_VERSION = "7.1.2-38"
IMAGEMAGICK_URL = (
    "https://github.com/ImageMagick/ImageMagick/releases/download/"
    "7.1.2-38/ImageMagick-7.1.2-38-portable-Q16-x64.7z"
)
IMAGEMAGICK_SHA256 = "19fa9c5a02bbcb3f980f47b27d2fc3170dc94839dcd412661526676fd92b37a7"
IMAGEMAGICK_SIZE = 12325936

FFMPEG_ASSET_NAME = "ffmpeg-n8.1-latest-win64-gpl-shared-8.1.zip"
SEVENZIP_URL = "https://www.7-zip.org/a/7zr.exe"
SEVENZIP_SHA256 = "256feca8e274e5da655e2a284fabafd9f554365eb164862089dacd4e8276d282"
SEVENZIP_SIZE = 602624
FFMPEG_FALLBACK_URL = (
    "https://github.com/FFmpeg-Builds/FFmpeg-Builds/releases/download/latest/"
    + FFMPEG_ASSET_NAME
)
FFMPEG_RELEASE_API = "https://api.github.com/repos/FFmpeg-Builds/FFmpeg-Builds/releases/latest"

_INSTALL_LOCK = threading.Lock()


def _valid_exe(path: Path) -> bool:
    try:
        return path.is_file() and path.stat().st_size > 0
    except OSError:
        return False


def media_tool_status(root: str | Path) -> dict[str, Any]:
    """Return presence/paths of the portable ImageMagick and FFmpeg tools."""
    base = Path(root).expanduser()
    magick = base / "imagemagick" / "magick.exe"
    ffmpeg = base / "ffmpeg" / "bin" / "ffmpeg.exe"
    ffprobe = base / "ffmpeg" / "bin" / "ffprobe.exe"
    magick_ok = _valid_exe(magick)
    ffmpeg_ok = _valid_exe(ffmpeg) and _valid_exe(ffprobe)
    missing: list[str] = []
    if not magick_ok:
        missing.append("imagemagick")
    if not ffmpeg_ok:
        missing.append("ffmpeg")
    return {
        "imagemagick": str(magick) if magick_ok else "",
        "imagemagick_ok": magick_ok,
        "ffmpeg": str(ffmpeg) if ffmpeg_ok else "",
        "ffprobe": str(ffprobe) if ffmpeg_ok else "",
        "ffmpeg_ok": ffmpeg_ok,
        "missing": missing,
    }


def _safe_extract_zip(zip_path: Path, dest: Path) -> None:
    base = dest.resolve()
    with zipfile.ZipFile(zip_path) as zf:
        for info in zf.infolist():
            name = info.filename.replace("\\", "/")
            if name.startswith("/") or ".." in Path(name).parts:
                raise RuntimeError(f"unsafe path in archive {zip_path.name}: {info.filename}")
            target = (dest / info.filename).resolve()
            if target != base and base not in target.parents:
                raise RuntimeError(f"unsafe path in archive {zip_path.name}: {info.filename}")
        zf.extractall(dest)


def _reset_extract_dir(dest: Path) -> None:
    if dest.exists():
        shutil.rmtree(dest, ignore_errors=True)
    dest.mkdir(parents=True, exist_ok=True)


def _extract_7z_with_tool(tool: Path, archive: Path, dest: Path) -> None:
    from .proc import hidden_process_kwargs

    _reset_extract_dir(dest)
    proc = subprocess.run(
        [str(tool), "x", str(archive), f"-o{dest}", "-y"],
        capture_output=True,
        timeout=300,
        **hidden_process_kwargs(),
    )
    if int(proc.returncode or 0) != 0:
        detail = (proc.stderr or proc.stdout or b"").decode("utf-8", "replace").strip()
        raise RuntimeError(f"{tool.name} failed to extract {archive.name}: {detail[:300]}")
    if not any(dest.iterdir()):
        raise RuntimeError(f"{tool.name} extracted no files from {archive.name}")


def _extract_7z_with_7zr(archive: Path, dest: Path) -> None:
    tool = dest.parent / "7zr.exe"
    _download_file(
        SEVENZIP_URL,
        tool,
        expected_sha256=SEVENZIP_SHA256,
        expected_size=SEVENZIP_SIZE,
        timeout=60.0,
    )
    _extract_7z_with_tool(tool, archive, dest)


def _extract_7z_with_system_tar(archive: Path, dest: Path) -> None:
    from .proc import hidden_process_kwargs

    system_root = os.environ.get("SystemRoot", r"C:\Windows")
    tar = Path(system_root) / "System32" / "tar.exe"
    if not tar.is_file():
        found = shutil.which("tar.exe")
        if not found:
            raise RuntimeError("System32 tar.exe is not available")
        tar = Path(found)
    _reset_extract_dir(dest)
    proc = subprocess.run(
        [str(tar), "-xf", str(archive), "-C", str(dest)],
        capture_output=True,
        timeout=300,
        **hidden_process_kwargs(),
    )
    if int(proc.returncode or 0) != 0:
        detail = (proc.stderr or proc.stdout or b"").decode("utf-8", "replace").strip()
        raise RuntimeError(f"{tar.name} failed to extract {archive.name}: {detail[:300]}")


def _extract_archive(archive: Path, dest: Path) -> None:
    """Extract a .zip or .7z archive into dest."""
    dest.mkdir(parents=True, exist_ok=True)
    suffix = archive.suffix.lower()
    if suffix == ".zip":
        _safe_extract_zip(archive, dest)
        return
    if suffix == ".7z":
        errors: list[str] = []
        try:
            _extract_7z_with_7zr(archive, dest)
            return
        except Exception as exc:  # noqa: BLE001 - fall back to the OS extractor
            errors.append(f"7zr: {type(exc).__name__}: {exc}")
        try:
            _extract_7z_with_system_tar(archive, dest)
            return
        except Exception as exc:  # noqa: BLE001
            errors.append(f"tar.exe: {type(exc).__name__}: {exc}")
        raise RuntimeError(f"failed to extract {archive.name}: " + "; ".join(errors))
    raise RuntimeError(f"unsupported archive format: {archive.name}")


def _download_file(
    url: str,
    dest: Path,
    *,
    expected_sha256: str = "",
    expected_size: int = 0,
    client: Any = None,
    progress: Callable[[int, int], None] | None = None,
    timeout: float = 180.0,
) -> Path:
    """Download url to dest with .part resume, size/SHA-256 verification."""
    import httpx

    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    existing = part.stat().st_size if part.is_file() else 0
    headers = {"User-Agent": "mydive-media-tools/1.0"}
    if existing > 0:
        headers["Range"] = f"bytes={existing}-"
    own_client = None
    if client is None:
        own_client = httpx.Client(follow_redirects=True, timeout=timeout)
        client = own_client
    downloaded = existing
    total = int(expected_size or 0)
    try:
        with client.stream("GET", url, headers=headers) as response:
            status = int(response.status_code)
            if existing and status == 416:
                total = max(total, downloaded)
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
                try:
                    length = int(response.headers.get("content-length") or 0)
                except (TypeError, ValueError):
                    length = 0
                if length > 0:
                    total = existing + length
                if progress is not None:
                    progress(downloaded, total)
                with part.open(mode) as fh:
                    for chunk in response.iter_bytes(chunk_size=1024 * 256):
                        if not chunk:
                            continue
                        fh.write(chunk)
                        downloaded += len(chunk)
                        if progress is not None:
                            progress(downloaded, total)
    finally:
        if own_client is not None:
            own_client.close()
    if not part.is_file():
        raise RuntimeError(f"downloaded file was not saved: {part}")
    actual_size = part.stat().st_size
    if expected_size and actual_size != expected_size:
        try:
            part.unlink()
        except OSError:
            pass
        raise RuntimeError(f"size mismatch for {dest.name}: {actual_size} != {expected_size}")
    if expected_sha256:
        digest = hashlib.sha256()
        with part.open("rb") as fh:
            for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                if not chunk:
                    break
                digest.update(chunk)
        actual = digest.hexdigest().lower()
        if actual != str(expected_sha256).lower():
            try:
                part.unlink()
            except OSError:
                pass
            raise RuntimeError(f"sha256 mismatch for {dest.name}: {actual}")
    os.replace(part, dest)
    return dest


def ffmpeg_archive_info(client: Any = None, *, timeout: float = 20.0) -> dict[str, Any]:
    """Resolve the latest FFmpeg portable archive URL and SHA-256 digest."""
    import httpx

    own_client = None
    if client is None:
        own_client = httpx.Client(follow_redirects=True, timeout=timeout)
        client = own_client
    try:
        response = client.get(
            FFMPEG_RELEASE_API,
            headers={
                "User-Agent": "mydive-media-tools/1.0",
                "Accept": "application/vnd.github+json",
            },
        )
        response.raise_for_status()
        payload = response.json()
        assets = payload.get("assets") if isinstance(payload, dict) else None
        for asset in assets or []:
            if not isinstance(asset, dict):
                continue
            if str(asset.get("name") or "") != FFMPEG_ASSET_NAME:
                continue
            digest = str(asset.get("digest") or "").strip().lower()
            sha256 = digest.split(":", 1)[1] if digest.startswith("sha256:") else ""
            return {
                "url": str(asset.get("browser_download_url") or FFMPEG_FALLBACK_URL),
                "sha256": sha256,
                "size": int(asset.get("size") or 0),
            }
    except Exception:  # noqa: BLE001 - fall back to direct latest URL/checksum-free download
        pass
    finally:
        if own_client is not None:
            own_client.close()
    return {"url": FFMPEG_FALLBACK_URL, "sha256": "", "size": 0}


def _replace_directory(source_root: Path, target: Path) -> None:
    target_parent = target.parent
    target_parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        shutil.rmtree(target)
    shutil.copytree(source_root, target)


def _install_imagemagick(
    root: Path,
    *,
    client: Any = None,
    progress: Callable[[str], None] | None = None,
) -> Path:
    def report(message: str) -> None:
        if progress is not None:
            try:
                progress(message)
            except Exception:  # noqa: BLE001
                pass

    temp_dir = Path(tempfile.mkdtemp(prefix=".imagemagick-", dir=str(root)))
    try:
        archive = temp_dir / "imagemagick.7z"
        report("downloading ImageMagick portable (~12 MB)")
        _download_file(
            IMAGEMAGICK_URL,
            archive,
            expected_sha256=IMAGEMAGICK_SHA256,
            expected_size=IMAGEMAGICK_SIZE,
            client=client,
            progress=lambda done, total: report(
                f"ImageMagick: {done // (1024 * 1024)} / {max(total, IMAGEMAGICK_SIZE) // (1024 * 1024)} MB"
            ),
        )
        extract_dir = temp_dir / "extract"
        report("extracting ImageMagick portable")
        _extract_archive(archive, extract_dir)
        magick = next((p for p in extract_dir.rglob("magick.exe") if p.is_file()), None)
        if magick is None:
            raise RuntimeError("magick.exe not found after extracting ImageMagick")
        target = root / "imagemagick"
        _replace_directory(magick.parent, target)
        if not _valid_exe(target / "magick.exe"):
            raise RuntimeError(f"ImageMagick magick.exe was not placed in {target}")
        report("ImageMagick installed")
        return target / "magick.exe"
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


def _install_ffmpeg(
    root: Path,
    *,
    client: Any = None,
    progress: Callable[[str], None] | None = None,
) -> Path:
    def report(message: str) -> None:
        if progress is not None:
            try:
                progress(message)
            except Exception:  # noqa: BLE001
                pass

    temp_dir = Path(tempfile.mkdtemp(prefix=".ffmpeg-", dir=str(root)))
    try:
        info = ffmpeg_archive_info(client)
        archive = temp_dir / "ffmpeg.zip"
        report("downloading FFmpeg portable (~87 MB)")
        _download_file(
            info["url"],
            archive,
            expected_sha256=str(info.get("sha256") or ""),
            expected_size=int(info.get("size") or 0),
            client=client,
            progress=lambda done, total: report(
                f"FFmpeg: {done // (1024 * 1024)} / {max(total, 91 * 1024 * 1024) // (1024 * 1024)} MB"
            ),
        )
        extract_dir = temp_dir / "extract"
        report("extracting FFmpeg portable")
        _extract_archive(archive, extract_dir)
        ffmpeg = next((p for p in extract_dir.rglob("ffmpeg.exe") if p.is_file()), None)
        if ffmpeg is None:
            raise RuntimeError("ffmpeg.exe not found after extracting FFmpeg")
        package_root = ffmpeg.parent.parent
        target = root / "ffmpeg"
        _replace_directory(package_root, target)
        if not _valid_exe(target / "bin" / "ffmpeg.exe") or not _valid_exe(target / "bin" / "ffprobe.exe"):
            raise RuntimeError(f"FFmpeg bin/ffmpeg.exe and bin/ffprobe.exe were not placed in {target}")
        report("FFmpeg installed")
        return target / "bin" / "ffmpeg.exe"
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


def ensure_media_tools(
    root: str | Path,
    *,
    tools: tuple[str, ...] | list[str] = ("imagemagick", "ffmpeg"),
    client: Any = None,
    progress: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Ensure portable media tools exist under root, downloading only missing ones.

    Each tool is installed independently: failure of one does not prevent the
    other from being installed, and errors are reported per tool.
    """
    base = Path(root).expanduser()
    base.mkdir(parents=True, exist_ok=True)
    wanted = [str(name).strip().lower() for name in tools if str(name).strip()]
    result: dict[str, Any] = {"installed": [], "skipped": [], "errors": {}}
    with _INSTALL_LOCK:
        for name in wanted:
            if name not in {"imagemagick", "ffmpeg"}:
                result["errors"][name] = f"unknown media tool: {name}"
                continue
            status = media_tool_status(base)
            if name == "imagemagick" and status["imagemagick_ok"]:
                result["skipped"].append(name)
                continue
            if name == "ffmpeg" and status["ffmpeg_ok"]:
                result["skipped"].append(name)
                continue
            try:
                if name == "imagemagick":
                    _install_imagemagick(base, client=client, progress=progress)
                else:
                    _install_ffmpeg(base, client=client, progress=progress)
                result["installed"].append(name)
            except Exception as exc:  # noqa: BLE001 - surface per-tool errors
                result["errors"][name] = f"{type(exc).__name__}: {exc}"
    result["status"] = media_tool_status(base)
    return result
