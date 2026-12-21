"""Optional Cloudflare quick-tunnel manager exposing the local companion server."""

from __future__ import annotations

import hashlib
import re
import shutil
import subprocess
import threading
from pathlib import Path
from typing import Any, Callable

CLOUDFLARED_DOWNLOAD_URL = (
    "https://github.com/cloudflare/cloudflared/releases/latest/download/"
    "cloudflared-windows-amd64.exe"
)
CLOUDFLARED_RELEASE_API = "https://api.github.com/repos/cloudflare/cloudflared/releases/latest"
_TRYCLOUDFLARE_RE = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com")


class TunnelManager:
    """Downloads (on demand) and runs cloudflared for a public HTTPS quick tunnel."""

    def __init__(
        self,
        root: Path,
        *,
        local_url: str = "",
        cloudflared_path: str = "",
        on_log: Callable[[str], None] | None = None,
        on_change: Callable[[], None] | None = None,
    ):
        self.root = Path(root).expanduser()
        self.local_url = str(local_url or "").strip()
        self.cloudflared_path = str(cloudflared_path or "").strip()
        self.on_log = on_log
        self.on_change = on_change
        self.status = "idle"
        self.public_url = ""
        self.error = ""
        self._progress_percent = 0
        self._process: subprocess.Popen[str] | None = None
        self._worker: threading.Thread | None = None
        self._reader: threading.Thread | None = None
        self._stop_event = threading.Event()
        self._lock = threading.RLock()

    def set_local_url(self, local_url: str) -> None:
        self.local_url = str(local_url or "").strip()

    def _notify(self) -> None:
        if self.on_change is not None:
            try:
                self.on_change()
            except Exception:  # noqa: BLE001
                pass

    def _log(self, message: str) -> None:
        if self.on_log is not None:
            try:
                self.on_log(message)
            except Exception:  # noqa: BLE001
                pass

    def resolve_executable(self) -> Path | None:
        if self.cloudflared_path:
            path = Path(self.cloudflared_path).expanduser()
            if not path.is_absolute():
                path = self.root / path
            return path if path.is_file() else None
        candidates = [
            self.root / ".mydive" / "bin" / "cloudflared.exe",
            self.root / "bin" / "cloudflared.exe",
        ]
        for path in candidates:
            if path.is_file():
                return path
        which = shutil.which("cloudflared")
        return Path(which) if which else None

    def _download_target(self) -> Path:
        if self.cloudflared_path:
            path = Path(self.cloudflared_path).expanduser()
            if not path.is_absolute():
                path = self.root / path
            return path
        return self.root / ".mydive" / "bin" / "cloudflared.exe"

    def _remote_digest(self) -> str:
        """Try to read the official asset SHA-256 digest from the GitHub API (best effort)."""
        try:
            import httpx

            with httpx.Client(
                timeout=httpx.Timeout(10.0, connect=5.0),
                follow_redirects=True,
                headers={"User-Agent": "MyDive-Companion"},
            ) as client:
                response = client.get(CLOUDFLARED_RELEASE_API)
                response.raise_for_status()
                data = response.json()
            for asset in data.get("assets") or []:
                if isinstance(asset, dict) and asset.get("name") == "cloudflared-windows-amd64.exe":
                    digest = str(asset.get("digest") or "").strip().lower()
                    if digest.startswith("sha256:"):
                        value = digest.split(":", 1)[1]
                        if len(value) == 64 and all(ch in "0123456789abcdef" for ch in value):
                            return value
        except Exception:  # noqa: BLE001 - optional integrity metadata
            pass
        return ""

    def ensure_executable(self) -> Path:
        existing = self.resolve_executable()
        if existing is not None and existing.is_file() and existing.stat().st_size > 1_000_000:
            return existing
        if self.cloudflared_path and not self.resolve_executable():
            # Explicit path missing: download there if it has no parent? create parent.
            pass
        target = self._download_target()
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(target.name + ".download")
        self._log("[companion] downloading cloudflared from the official GitHub release...")
        import httpx

        expected_digest = self._remote_digest()
        hasher = hashlib.sha256()
        total = 0
        last_percent = -1
        with httpx.Client(
            timeout=httpx.Timeout(120.0, connect=15.0),
            follow_redirects=True,
            headers={"User-Agent": "MyDive-Companion"},
        ) as client:
            with client.stream("GET", CLOUDFLARED_DOWNLOAD_URL) as response:
                response.raise_for_status()
                length_header = response.headers.get("Content-Length", "")
                try:
                    expected_total = int(length_header)
                except (TypeError, ValueError):
                    expected_total = 0
                with tmp.open("wb") as handle:
                    for chunk in response.iter_bytes(64 * 1024):
                        if not chunk:
                            continue
                        handle.write(chunk)
                        hasher.update(chunk)
                        total += len(chunk)
                        if expected_total > 0:
                            percent = int(total * 100 / expected_total)
                            if percent >= last_percent + 10:
                                last_percent = percent
                                self._progress_percent = percent
                                self._log(f"[companion] cloudflared download {percent}%")
                                self._notify()
        if total < 1_000_000:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            raise RuntimeError("cloudflared download was too small")
        actual_digest = hasher.hexdigest().lower()
        if expected_digest and actual_digest != expected_digest:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            raise RuntimeError("cloudflared download failed SHA-256 verification")
        with tmp.open("rb") as handle:
            if handle.read(2) != b"MZ":
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:
                    pass
                raise RuntimeError("downloaded cloudflared is not a Windows executable")
        tmp.replace(target)
        self._log(f"[companion] cloudflared ready ({total} bytes)")
        return target

    def start_async(self) -> None:
        with self._lock:
            if self._worker is not None and self._worker.is_alive():
                return
            if self._process is not None and self._process.poll() is None:
                return
            self._stop_event.clear()
            self.status = "starting"
            self.error = ""
            self.public_url = ""
            self._notify()
            worker = threading.Thread(
                target=self._start_worker,
                daemon=True,
                name="mydive-companion-tunnel",
            )
            self._worker = worker
            worker.start()

    def _start_worker(self) -> None:
        try:
            executable = self.ensure_executable()
            if self._stop_event.is_set():
                return
            self.status = "starting"
            self._notify()
            from ..proc import hidden_process_kwargs

            self._log("[companion] starting cloudflared quick tunnel...")
            command = [
                str(executable),
                "tunnel",
                "--no-autoupdate",
                "--url",
                self.local_url,
            ]
            process = subprocess.Popen(
                command,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                **hidden_process_kwargs(),
            )
            self._process = process
            reader = threading.Thread(
                target=self._read_tunnel_output,
                args=(process,),
                daemon=True,
                name="mydive-companion-tunnel-reader",
            )
            self._reader = reader
            reader.start()
        except Exception as exc:  # noqa: BLE001
            if not self._stop_event.is_set():
                self.status = "error"
                self.error = f"{type(exc).__name__}: {exc}"
                self._log(f"[companion] tunnel failed: {self.error}")
                self._notify()

    def _read_tunnel_output(self, process: subprocess.Popen[str]) -> None:
        last_lines: list[str] = []
        try:
            stream = process.stdout
            if stream is not None:
                for raw_line in stream:
                    line = str(raw_line or "").strip()
                    if not line:
                        continue
                    last_lines.append(line[:300])
                    if len(last_lines) > 8:
                        last_lines.pop(0)
                    match = _TRYCLOUDFLARE_RE.search(line)
                    if match and not self.public_url:
                        with self._lock:
                            self.public_url = match.group(0).rstrip("/")
                            self.status = "ready"
                            self.error = ""
                        self._log(f"[companion] public tunnel ready: {self.public_url}")
                        self._notify()
        except Exception as exc:  # noqa: BLE001
            if not self._stop_event.is_set():
                self._log(f"[companion] tunnel output read error: {exc}")
        finally:
            try:
                code = process.wait(timeout=3.0)
            except Exception:  # noqa: BLE001
                code = None
            with self._lock:
                if self._process is process:
                    self._process = None
                stopped = self._stop_event.is_set()
                if not stopped:
                    self.status = "error" if self.status != "ready" else "error"
                    self.error = f"cloudflared exited (code {code})"
                    if last_lines:
                        self.error += ": " + last_lines[-1]
                    self._log(f"[companion] tunnel stopped: {self.error}")
            if not stopped:
                self.public_url = ""
                self._notify()

    def stop(self) -> None:
        with self._lock:
            self._stop_event.set()
            process = self._process
            self._process = None
            worker = self._worker
            reader = self._reader
            self._worker = None
            self._reader = None
        if process is not None:
            try:
                if process.poll() is None:
                    process.terminate()
                    try:
                        process.wait(timeout=3.0)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait(timeout=2.0)
            except Exception:  # noqa: BLE001
                pass
        current = threading.current_thread()
        for thread in (reader, worker):
            if thread is not None and thread is not current and thread.is_alive():
                thread.join(timeout=2.0)
        with self._lock:
            self.public_url = ""
            self.status = "idle"
            self.error = ""
        self._notify()

    def status_dict(self) -> dict[str, Any]:
        with self._lock:
            return {
                "status": self.status,
                "public_url": self.public_url,
                "error": self.error,
                "progress": self._progress_percent,
            }


__all__ = [
    "CLOUDFLARED_DOWNLOAD_URL",
    "CLOUDFLARED_RELEASE_API",
    "TunnelManager",
]
