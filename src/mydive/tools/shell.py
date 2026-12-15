"""Terminal command execution tool with safety confirmation."""

from __future__ import annotations

import locale
import os
import re
import subprocess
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
        try:
            proc = subprocess.run(
                command,
                shell=True,
                cwd=workdir,
                capture_output=True,
                timeout=timeout,
            )
            code = proc.returncode
            stdout = _decode(proc.stdout)
            stderr = _decode(proc.stderr)
        except subprocess.TimeoutExpired as exc:
            stdout = _decode(exc.stdout or b"")
            stderr = _decode(exc.stderr or b"")
            return ToolResult(
                text=_format_result(None, stdout, stderr, self.max_output_chars, prefix=f"Timed out after {timeout}s."),
                is_error=True,
            )
        return ToolResult(text=_format_result(code, stdout, stderr, self.max_output_chars))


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
