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
    from .proc import hidden_process_kwargs

    proc = subprocess.run(args, timeout=timeout, capture_output=True, **hidden_process_kwargs())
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


def stop_sd_server_processes(timeout_s: float = 3.0) -> list[dict[str, Any]]:
    """Force-stop stable-diffusion.cpp runtime processes (sd-server/sd-cli).

    Called by the still-running app before launching the update installer so the
    server cannot keep runtime files or GPU/RAM locked during installation.
    Returns details for any processes that were found.
    """
    try:
        import psutil
    except Exception:  # noqa: BLE001
        return []
    targets = {"sd-server.exe", "sd-server", "sd-cli.exe", "sd-cli"}
    results: list[dict[str, Any]] = []
    own_pid = os.getpid()
    try:
        iterator = psutil.process_iter(["pid", "name", "exe"])
    except Exception:  # noqa: BLE001
        return []
    for proc in iterator:
        try:
            info = proc.info or {}
            name = os.path.basename(str(info.get("name") or "").strip()).lower()
            if name not in targets:
                continue
            pid = int(info.get("pid") or 0)
            if pid <= 0 or pid == own_pid:
                continue
            exe = str(info.get("exe") or "")
            status = "stopped"
            try:
                proc.terminate()
                try:
                    proc.wait(timeout=max(0.1, float(timeout_s)))
                except psutil.TimeoutExpired:
                    proc.kill()
                    try:
                        proc.wait(timeout=2.0)
                    except psutil.TimeoutExpired:
                        pass
                    status = "killed"
            except psutil.NoSuchProcess:
                status = "already_exited"
            except psutil.AccessDenied:
                status = "access_denied"
            except Exception as exc:  # noqa: BLE001
                status = f"error: {type(exc).__name__}: {exc}"
            results.append({"pid": pid, "name": name, "exe": exe, "status": status})
        except Exception:  # noqa: BLE001 - process may exit while enumerating
            continue
    return results


# Backwards-friendly alias for callers/tests using the alternate verb.
terminate_sd_server_processes = stop_sd_server_processes


UPDATE_HELPER_SCRIPT = r'''param(
    [Parameter(Mandatory=$true)][string]$Installer,
    [Parameter(Mandatory=$true)][string]$Log,
    [string]$Exe = "",
    [int]$WaitSeconds = 120
)
$ErrorActionPreference = "Continue"
function Write-Log([string]$Message) {
    try {
        $dir = Split-Path -Parent $Log
        if ($dir -and -not (Test-Path -LiteralPath $dir)) { New-Item -ItemType Directory -Path $dir -Force | Out-Null }
        $file = Get-Item -LiteralPath $Log -ErrorAction SilentlyContinue
        if ($file -and $file.Length -gt 65536) {
            $tail = @(Get-Content -LiteralPath $Log -Tail 500 -ErrorAction SilentlyContinue)
            Set-Content -LiteralPath $Log -Value $tail -Encoding UTF8 -ErrorAction SilentlyContinue
        }
        Add-Content -LiteralPath $Log -Value ("{0} {1}" -f (Get-Date -Format "yyyy-MM-dd HH:mm:ss"), $Message) -Encoding UTF8
    } catch { }
}
Write-Log "update helper started (installer=$Installer, exe=$Exe)"
if (-not (Test-Path -LiteralPath $Installer)) {
    Write-Log "installer file is missing: $Installer"
    exit 1
}
# Wait until the old MyDive process has fully exited so the installer does not kill it mid-update.
$deadline = (Get-Date).AddSeconds($WaitSeconds)
while ((Get-Date) -lt $deadline) {
    $procs = @(Get-Process -Name "MyDive" -ErrorAction SilentlyContinue)
    if ($procs.Count -eq 0) { break }
    Start-Sleep -Milliseconds 400
}
Start-Sleep -Milliseconds 700
# Stop stable-diffusion.cpp server/CLI processes left over so they cannot lock runtime files during install.
try {
    $sd = @(Get-Process -Name "sd-server","sd-cli" -ErrorAction SilentlyContinue)
    if ($sd.Count -gt 0) {
        Write-Log ("stopping sd-server/sd-cli processes: " + (($sd | ForEach-Object { "$($_.ProcessName)($($_.Id))" }) -join ", "))
        $sd | Stop-Process -Force -ErrorAction SilentlyContinue
        Start-Sleep -Milliseconds 600
    }
} catch {
    Write-Log ("sd-server cleanup failed: {0}" -f $_.Exception.Message)
}
Write-Log "running installer silently"
try {
    $p = Start-Process -FilePath $Installer -ArgumentList '/VERYSILENT','/SUPPRESSMSGBOXES','/NORESTART','/LANG=russian','/TASKS=""' -PassThru
    if (-not $p.WaitForExit(1800000)) {
        Write-Log "installer did not exit within 30 minutes; terminating it"
        try { $p.Kill() } catch { Write-Log ("installer kill failed: {0}" -f $_.Exception.Message) }
    } else {
        Write-Log ("installer exited with code {0}" -f $p.ExitCode)
    }
} catch {
    Write-Log ("installer launch failed: {0}" -f $_.Exception.Message)
}
Start-Sleep -Milliseconds 800
$running = @(Get-Process -Name "MyDive" -ErrorAction SilentlyContinue)
if ($running.Count -eq 0 -and $Exe -and (Test-Path -LiteralPath $Exe)) {
    try {
        Start-Process -FilePath $Exe | Out-Null
        Write-Log "launched new version: $Exe"
    } catch {
        Write-Log ("launch failed: {0}" -f $_.Exception.Message)
    }
} elseif ($running.Count -gt 0) {
    Write-Log "new MyDive process is already running (started by installer)"
} else {
    Write-Log "new executable not found: $Exe"
}
Write-Log "update helper finished"
'''


def write_update_helper(path: str | Path) -> Path:
    script = Path(path)
    script.parent.mkdir(parents=True, exist_ok=True)
    script.write_text(UPDATE_HELPER_SCRIPT, encoding="utf-8-sig")
    return script


def launch_detached_installer(
    installer_path: str | Path,
    *,
    exe_path: str | Path | None = None,
    log_path: str | Path | None = None,
    helper_dir: str | Path | None = None,
    wait_seconds: int = 120,
) -> Path:
    """Spawn a detached PowerShell helper that waits for this app to exit, installs the update and launches it.

    The helper is independent from the Qt application process, so it survives app exit and
    avoids the installer's CloseApplications step killing our own in-process update thread.
    """
    installer = Path(installer_path).resolve()
    if not installer.is_file():
        raise RuntimeError(f"Установщик не найден: {installer}")
    helper_log = Path(log_path) if log_path else None
    if log_path is None:
        local = os.environ.get("LOCALAPPDATA")
        base = Path(local) / "MyDive" / "logs" if local else Path.cwd() / "logs"
        log_path = base / "update.log"
    log_path = Path(log_path)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    if helper_dir is None:
        helper_dir = log_path.parent / "update"
    helper = write_update_helper(Path(helper_dir) / "mydive-update-helper.ps1")
    exe = str(Path(exe_path)) if exe_path else str(installed_exe_path() or "")
    args = [
        "powershell.exe",
        "-NoProfile",
        "-ExecutionPolicy",
        "Bypass",
        "-WindowStyle",
        "Hidden",
        "-File",
        str(helper),
        "-Installer",
        str(installer),
        "-Log",
        str(log_path),
        "-WaitSeconds",
        str(int(wait_seconds)),
    ]
    if exe:
        args += ["-Exe", exe]
    from .proc import hidden_process_kwargs

    # CREATE_NO_WINDOW keeps PowerShell hidden yet able to run; DETACHED_PROCESS makes
    # powershell.exe exit immediately without executing the script.
    subprocess.Popen(
        args,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
        **hidden_process_kwargs(new_process_group=True),
    )
    return helper
