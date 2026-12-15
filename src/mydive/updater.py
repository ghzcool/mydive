"""GitHub release updater: version check, download, silent install and relaunch."""

from __future__ import annotations

import hashlib
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

API_ROOT = "https://api.github.com"


@dataclass
class UpdateInfo:
    version: str
    tag: str
    asset_name: str
    asset_url: str
    html_url: str
    notes: str = ""
    digest: str = ""
    size: int = 0


def parse_version(value: str) -> tuple[int, ...]:
    text = str(value or "").strip().lstrip("vV")
    match = re.match(r"^(\d+(?:\.\d+)*)", text)
    if not match:
        return (0,)
    parts = tuple(int(p) for p in match.group(1).split("."))
    return parts + (0,) * max(0, 3 - len(parts))


def _headers() -> dict[str, str]:
    from . import __version__

    headers = {"User-Agent": f"mydive-updater/{__version__}", "Accept": "application/vnd.github+json"}
    token = os.environ.get("MYDIVE_GITHUB_TOKEN") or os.environ.get("GITHUB_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def select_asset(assets: list[dict[str, Any]], version: str) -> dict[str, Any] | None:
    exe_assets = [a for a in assets if str(a.get("name", "")).lower().endswith(".exe")]
    if not exe_assets:
        return None
    preferred = f"MyDiveSetup-{version}.exe".lower()
    for asset in exe_assets:
        if str(asset.get("name", "")).lower() == preferred:
            return asset
    return exe_assets[0]


def check_for_update(
    current_version: str,
    repo: str = "ghzcool/mydive",
    *,
    client: Any = None,
    timeout: float = 15.0,
) -> UpdateInfo | None:
    """Return UpdateInfo when a newer GitHub release with an .exe asset exists."""
    import httpx

    url = f"{API_ROOT}/repos/{repo}/releases/latest"
    headers = _headers()
    if client is not None:
        response = client.get(url, headers=headers)
    else:
        response = httpx.get(url, headers=headers, follow_redirects=True, timeout=timeout)
    if response.status_code == 404:
        raise RuntimeError(f"Репозиторий или релизы не найдены: {repo}")
    if response.status_code in {401, 403}:
        raise RuntimeError("GitHub API недоступен без авторизации (приватный репозиторий или лимит запросов).")
    response.raise_for_status()
    release = response.json()
    if not isinstance(release, dict):
        return None
    tag = str(release.get("tag_name", ""))
    version = tag.lstrip("vV")
    if not version:
        return None
    if parse_version(version) <= parse_version(current_version):
        return None
    asset = select_asset(list(release.get("assets") or []), version)
    if asset is None:
        raise RuntimeError(f"В релизе {tag} нет установочного .exe файла.")
    return UpdateInfo(
        version=version,
        tag=tag,
        asset_name=str(asset.get("name", f"MyDiveSetup-{version}.exe")),
        asset_url=str(asset.get("browser_download_url", "")),
        html_url=str(release.get("html_url", "")),
        notes=str(release.get("body", "") or ""),
        digest=str(asset.get("digest", "") or ""),
        size=int(asset.get("size", 0) or 0),
    )


def download_update(
    info: UpdateInfo,
    dest_dir: str | Path,
    *,
    progress: Callable[[int, int], None] | None = None,
    timeout: float = 300.0,
) -> Path:
    """Download the installer into dest_dir, verifying GitHub sha256 digest when present."""
    import httpx

    dest = Path(dest_dir) / info.asset_name
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    total = int(info.size or 0)
    done = 0
    with httpx.stream(
        "GET", info.asset_url, headers=_headers(), follow_redirects=True, timeout=timeout
    ) as response:
        response.raise_for_status()
        total = int(response.headers.get("content-length") or total or 0)
        with tmp.open("wb") as fh:
            for chunk in response.iter_bytes(chunk_size=1024 * 256):
                if not chunk:
                    continue
                fh.write(chunk)
                done += len(chunk)
                if progress is not None:
                    try:
                        progress(done, total)
                    except Exception:  # noqa: BLE001
                        pass
    os.replace(tmp, dest)
    digest = info.digest.strip().lower()
    if digest.startswith("sha256:"):
        expected = digest.split(":", 1)[1]
        actual = hashlib.sha256(dest.read_bytes()).hexdigest()
        if actual != expected:
            try:
                dest.unlink()
            except OSError:
                pass
            raise RuntimeError("Загруженный установщик не прошёл проверку SHA-256.")
    return dest


def install_update(installer_path: str | Path, timeout: float = 900.0) -> int:
    """Run the installer silently; existing config/.env/models/.mydive are preserved by the installer."""
    installer_path = str(installer_path)
    args = [
        installer_path,
        "/VERYSILENT",
        "/SUPPRESSMSGBOXES",
        "/NORESTART",
        "/LANG=russian",
        '/TASKS=""',
    ]
    proc = subprocess.run(args, timeout=timeout, capture_output=True)
    return int(proc.returncode)


def installed_exe_path() -> Path | None:
    local = os.environ.get("LOCALAPPDATA")
    if local:
        candidate = Path(local) / "Programs" / "MyDive" / "MyDive.exe"
        if candidate.is_file():
            return candidate
    if getattr(sys, "frozen", False):
        current = Path(sys.executable)
        if current.is_file():
            return current
    return None


def launch_installed(exe_path: str | Path | None = None) -> None:
    exe = Path(exe_path) if exe_path else installed_exe_path()
    if exe is None or not exe.is_file():
        return
    subprocess.Popen([str(exe)], close_fds=True)
