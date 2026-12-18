"""Local VoxCPM2 text-to-speech via the speak-text-vox skill script."""

from __future__ import annotations

import logging
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from ..proc import hidden_process_kwargs
from .base import TTSClient

logger = logging.getLogger(__name__)

DEFAULT_SCRIPT = "~/.config/opencode/skills/speak-text-vox/scripts/speak.ps1"


class VoxCPM2TTS(TTSClient):
    context_name = "TTS module 'voxcpm2'"

    def __init__(self, options: dict[str, Any]):
        self.options = dict(options)
        script = str(options.get("script_path", DEFAULT_SCRIPT) or DEFAULT_SCRIPT)
        script_path = Path(script).expanduser()
        if not script_path.is_absolute():
            root = Path(str(options.get("_root", "."))).expanduser()
            script_path = root / script_path
        self.script_path = script_path
        self.mode = str(options.get("mode", "") or "")
        self.device = str(options.get("device", "") or "")
        self.description = str(options.get("description", "") or "")
        self.reference = str(options.get("reference", "") or "")
        self.style = str(options.get("style", "") or "")
        self.timeout = float(options.get("timeout_s", 300))
        self.quiet = bool(options.get("quiet", True))

    def build_command(self, text_path: Path, out_path: Path) -> list[str]:
        if sys.platform == "win32":
            cmd = [
                "powershell",
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(self.script_path),
                "-Path",
                str(text_path),
                "-Out",
                str(out_path),
                "-NoPlay",
            ]
        else:
            cmd = [
                "pwsh",
                "-NoProfile",
                "-File",
                str(self.script_path),
                "-Path",
                str(text_path),
                "-Out",
                str(out_path),
                "-NoPlay",
            ]
        if self.mode:
            cmd += ["-Mode", self.mode]
        if self.device:
            cmd += ["-Device", self.device]
        if self.description:
            cmd += ["-Description", self.description]
        if self.reference:
            cmd += ["-Reference", self.reference]
        if self.style:
            cmd += ["-Style", self.style]
        if self.quiet:
            cmd += ["-Quiet"]
        return cmd

    def synthesize(self, text: str, voice: str | None = None) -> bytes:
        text = str(text).strip()
        if not text:
            raise ValueError("Text to speak must not be empty")
        if not self.script_path.is_file():
            raise RuntimeError(f"VoxCPM2 script not found: {self.script_path}")
        with tempfile.TemporaryDirectory(prefix="mydive-vox-") as tmp:
            tmp_dir = Path(tmp)
            text_path = tmp_dir / "text.txt"
            out_path = tmp_dir / "out.wav"
            text_path.write_text(text, encoding="utf-8")
            cmd = self.build_command(text_path, out_path)
            try:
                proc = subprocess.run(
                    cmd,
                    capture_output=True,
                    timeout=self.timeout,
                    **hidden_process_kwargs(),
                )
            except subprocess.TimeoutExpired as exc:
                raise RuntimeError(f"VoxCPM2 timed out after {self.timeout}s") from exc
            if proc.returncode != 0:
                detail = (proc.stderr or proc.stdout or b"").decode("utf-8", errors="replace")[-500:]
                raise RuntimeError(f"VoxCPM2 script failed (exit {proc.returncode}): {detail.strip()}")
            if not out_path.is_file() or out_path.stat().st_size == 0:
                detail = (proc.stderr or proc.stdout or b"").decode("utf-8", errors="replace")[-500:]
                raise RuntimeError(f"VoxCPM2 produced no audio: {detail.strip()}")
            return out_path.read_bytes()
