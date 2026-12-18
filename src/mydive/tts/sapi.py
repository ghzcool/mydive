"""Local Windows SAPI text-to-speech via PowerShell System.Speech."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from ..proc import hidden_process_kwargs
from .base import TTSClient


class SapiTTS(TTSClient):
    context_name = "TTS module 'sapi'"

    def __init__(self, options: dict[str, Any]):
        self.options = dict(options)
        self.voice = str(options.get("voice", "") or "")
        self.timeout = float(options.get("timeout_s", 60))

    def synthesize(self, text: str, voice: str | None = None) -> bytes:
        text = str(text).strip()
        if not text:
            raise ValueError("Text to speak must not be empty")
        if sys.platform != "win32":
            raise RuntimeError("SAPI TTS is available on Windows only")
        selected_voice = voice or self.voice
        with tempfile.TemporaryDirectory(prefix="mydive-sapi-") as tmp:
            tmp_dir = Path(tmp)
            text_path = tmp_dir / "text.txt"
            out_path = tmp_dir / "out.wav"
            text_path.write_text(text, encoding="utf-8")
            has_cyrillic = any("\u0400" <= ch <= "\u04ff" for ch in text)
            script = (
                "$ErrorActionPreference='Stop'; "
                "Add-Type -AssemblyName System.Speech; "
                "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
                "if ($env:MYDIVE_SAPI_VOICE) { try { $s.SelectVoice($env:MYDIVE_SAPI_VOICE) } catch {} } "
                "elseif ($env:MYDIVE_SAPI_LANG) { "
                "$v = $s.GetInstalledVoices() | Where-Object { $_.VoiceInfo.Culture.Name -like ($env:MYDIVE_SAPI_LANG + '*') } | Select-Object -First 1; "
                "if ($v) { $s.SelectVoice($v.VoiceInfo.Name) } }; "
                f"$s.SetOutputToWaveFile('{str(out_path).replace(chr(39), chr(39) * 2)}'); "
                f"$s.Speak([IO.File]::ReadAllText('{str(text_path).replace(chr(39), chr(39) * 2)}', [Text.Encoding]::UTF8)); "
                "$s.SetOutputToNull(); "
                "$s.Dispose()"
            )
            env = dict(os.environ)
            env["MYDIVE_SAPI_VOICE"] = selected_voice
            env["MYDIVE_SAPI_LANG"] = "ru" if has_cyrillic else ""
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", script],
                capture_output=True,
                timeout=self.timeout,
                env=env,
                **hidden_process_kwargs(),
            )
            if proc.returncode != 0:
                detail = (proc.stderr or proc.stdout or b"").decode("utf-8", errors="replace")[-500:]
                raise RuntimeError(f"SAPI synthesis failed (exit {proc.returncode}): {detail.strip()}")
            if not out_path.is_file() or out_path.stat().st_size == 0:
                raise RuntimeError("SAPI synthesis produced no audio")
            return out_path.read_bytes()
