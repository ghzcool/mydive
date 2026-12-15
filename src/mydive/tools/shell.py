"""Terminal command execution tool with safety confirmation."""

from __future__ import annotations

import locale
import os
import re
import subprocess
import threading
import time
from typing import Any

from .base import Tool, ToolResult

DANGEROUS_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("recursive/forced delete", re.compile(r"\brm\s+(-[a-z]*[rf][a-z]*\s+)+", re.IGNORECASE)),
    ("PowerShell recursive delete", re.compile(r"\bremove-item\b.*(?:\s)(-recurse|-r)\b", re.IGNORECASE)),
    ("cmd forced delete", re.compile(r"\b(del|erase)\s+/[a-z]*[fspq]", re.IGNORECASE)),
    ("cmd recursive delete", re.compile(r"\b(rd|rmdir)\s+/[a-z]*s", re.IGNORECASE)),
    ("disk format", re.compile(r"\bformat\s+[a-z]:", re.IGNORECASE)),
    ("diskpart", re.compile(r"\bdiskpart\b", re.IGNORECASE)),
    ("mkfs/dd", re.compile(r"\b(mkfs(\.\w+)?|dd\s+if=)", re.IGNORECASE)),
    ("shutdown/restart", re.compile(r"\b(shutdown|restart-computer|stop-computer)\b", re.IGNORECASE)),
    ("registry delete", re.compile(r"\breg\s+delete\b", re.IGNORECASE)),
    ("git force push", re.compile(r"\bgit\s+push\b[^\n]*(--force\b|--force-with-lease\b|\s-f\b)", re.IGNORECASE)),
    ("download piped to shell", re.compile(r"\b(curl|wget|iwr|irm|invoke-webrequest|invoke-restmethod)\b[^\n|]*\|\s*(sh|bash|zsh|pwsh|powershell|iex|invoke-expression)\b", re.IGNORECASE)),
    ("invoke-expression", re.compile(r"\b(invoke-expression|iex)\b", re.IGNORECASE)),
    ("clear-disk", re.compile(r"\b(clear-disk|format-volume)\b", re.IGNORECASE)),
]


def _decode(data: bytes) -> str:
    if not data:
        return ""
    for encoding in ("utf-8", locale.getpreferredencoding(False), "cp866"):
        try:
            return data.decode(encoding)
        except (UnicodeDecodeError, LookupError):
            continue
    return data.decode("utf-8", errors="replace")


class ShellTool(Tool):
    name = "shell"
    description = (
        "Execute a command in the Windows shell (cmd.exe) or another shell if configured. "
        "Returns exit code, stdout and stderr. Use for tasks that have no dedicated tool."
    )
    parameters = {
        "type": "object",
        "properties": {
            "command": {"type": "string", "description": "Command line to execute."},
            "timeout_s": {
                "type": "integer",
                "description": "Timeout in seconds (default from config, usually 60).",
            },
            "cwd": {"type": "string", "description": "Optional working directory."},
        },
        "required": ["command"],
    }

    def __init__(self, options: dict[str, Any] | None = None):
        super().__init__(options)
        self.default_timeout = int(self.options.get("timeout_s", 60))
        self.max_output_chars = int(self.options.get("max_output_chars", 8000))
        self._cancel_event = threading.Event()
        self._proc_lock = threading.Lock()
        self._current_proc: subprocess.Popen[bytes] | None = None

    def cancel(self) -> None:
        self._cancel_event.set()
        with self._proc_lock:
            proc = self._current_proc
        if proc is not None and proc.poll() is None:
            _kill_process_tree(proc)

    def requires_confirmation(self, args: dict[str, Any]) -> str | None:
        command = str(args.get("command", ""))
        for label, pattern in DANGEROUS_PATTERNS:
            if pattern.search(command):
                return f"{label}: {command[:160]}"
        return None

    def run(self, command: str, timeout_s: int | None = None, cwd: str | None = None) -> ToolResult:
        if not command or not str(command).strip():
            raise ValueError("command must not be empty")
        timeout = int(timeout_s) if timeout_s else self.default_timeout
        workdir = None
        if cwd:
            workdir = os.path.expandvars(os.path.expanduser(cwd))
        self._cancel_event.clear()
        proc = subprocess.Popen(
            command,
            shell=True,
            cwd=workdir,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        with self._proc_lock:
            self._current_proc = proc
        try:
            deadline = time.monotonic() + timeout
            while True:
                if self._cancel_event.is_set():
                    _kill_process_tree(proc)
                    stdout_b, stderr_b = _communicate_quiet(proc)
                    return ToolResult(
                        text=_format_result(
                            None,
                            _decode(stdout_b),
                            _decode(stderr_b),
                            self.max_output_chars,
                            prefix="Cancelled by user.",
                        ),
                        is_error=True,
                    )
                try:
                    stdout_b, stderr_b = proc.communicate(timeout=0.1)
                    break
                except subprocess.TimeoutExpired:
                    if time.monotonic() >= deadline:
                        _kill_process_tree(proc)
                        stdout_b, stderr_b = _communicate_quiet(proc)
                        return ToolResult(
                            text=_format_result(
                                None,
                                _decode(stdout_b),
                                _decode(stderr_b),
                                self.max_output_chars,
                                prefix=f"Timed out after {timeout}s.",
                            ),
                            is_error=True,
                        )
            return ToolResult(
                text=_format_result(proc.returncode, _decode(stdout_b), _decode(stderr_b), self.max_output_chars)
            )
        finally:
            with self._proc_lock:
                self._current_proc = None


def _kill_process_tree(proc: subprocess.Popen[bytes]) -> None:
    try:
        if proc.poll() is not None:
            return
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                capture_output=True,
                timeout=5,
            )
        else:
            proc.kill()
    except Exception:  # noqa: BLE001
        try:
            proc.kill()
        except Exception:  # noqa: BLE001
            pass


def _communicate_quiet(proc: subprocess.Popen[bytes]) -> tuple[bytes, bytes]:
    try:
        out, err = proc.communicate(timeout=2)
        return out or b"", err or b""
    except Exception:  # noqa: BLE001
        try:
            proc.kill()
        except Exception:  # noqa: BLE001
            pass
        return b"", b""


def _truncate(text: str, limit: int) -> str:
    text = text.rstrip("\r\n")
    if len(text) <= limit:
        return text
    half = max(0, limit // 2)
    return text[:half] + "\n... [truncated] ...\n" + text[-half:]


def _format_result(
    code: int | None,
    stdout: str,
    stderr: str,
    limit: int,
    prefix: str = "",
) -> str:
    lines: list[str] = []
    if prefix:
        lines.append(prefix)
    lines.append(f"exit_code: {code}")
    lines.append("stdout:")
    lines.append(_truncate(stdout, limit) if stdout.strip() else "(empty)")
    lines.append("stderr:")
    lines.append(_truncate(stderr, limit) if stderr.strip() else "(empty)")
    return "\n".join(lines)
