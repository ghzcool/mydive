"""Terminal command execution tool with safety confirmation and background jobs."""

from __future__ import annotations

import locale
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from ..proc import hidden_process_kwargs
from ..temp_paths import tool_temp_root
from .base import Tool, ToolResult

SHELL_DEFAULT_MAX_OUTPUT_CHARS = 6000
SHELL_MAX_LINE_CHARS = 500


def _clip_long_lines(text: str, max_line_chars: int = SHELL_MAX_LINE_CHARS) -> str:
    limit = max(80, int(max_line_chars))
    lines: list[str] = []
    for line in str(text or "").splitlines():
        if len(line) > limit:
            omitted = len(line) - limit
            lines.append(line[: max(0, limit - 24)] + f" ...[line truncated: {omitted} chars]")
        else:
            lines.append(line)
    return "\n".join(lines)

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


def _tokenize_delete_args(text: str) -> list[str]:
    return re.findall(r'"[^"]*"|\'[^\']*\'|\S+', text)


def _expand_temp_target(token: str) -> str:
    temp = tempfile.gettempdir()
    value = token.strip().strip('"').strip("'")
    value = re.sub(r"(?i)\$env:(TEMP|TMP)", lambda _m: temp, value)
    value = re.sub(r"(?i)\$\{(?:env:)?(TEMP|TMP)\}", lambda _m: temp, value)
    value = re.sub(r"(?i)%(TEMP|TMP)%", lambda _m: temp, value)
    value = value.replace("$env:TEMP", temp).replace("$env:TMP", temp)
    value = os.path.expandvars(os.path.expanduser(value))
    if not value or any(mark in value for mark in ("%", "$")):
        return ""
    if not os.path.isabs(value):
        # Relative deletions are not obviously confined to temp; require confirmation.
        return ""
    return os.path.normcase(os.path.abspath(value))


def _delete_targets_only_temp(command: str) -> bool:
    """Return True when all delete commands target paths inside the system temp folder."""
    text = str(command or "")
    segments = re.split(r"(?:;|&&|\|\||\r?\n)", text)
    temp_roots = [
        os.path.normcase(os.path.abspath(tempfile.gettempdir())),
        os.path.normcase(os.path.abspath(tool_temp_root())),
    ]
    targets: list[str] = []
    found_delete = False
    for raw_segment in segments:
        segment = raw_segment.strip().strip("&").strip()
        if not segment:
            continue
        tokens = _tokenize_delete_args(segment)
        if not tokens:
            continue
        command_name = os.path.basename(tokens[0].strip('"').strip("'")).lower()
        if command_name in {"powershell", "pwsh", "cmd", "cmd.exe"}:
            continue
        is_ps_remove = command_name == "remove-item" or (
            command_name == "ri"
            and any(t.lower() in {"-recurse", "-path", "-literalpath"} for t in tokens[1:])
        )
        is_unix_rm = command_name == "rm"
        is_cmd_delete = command_name in {"del", "erase", "rd", "rmdir"}
        if not (is_ps_remove or is_unix_rm or is_cmd_delete):
            continue
        found_delete = True
        args = tokens[1:]
        if is_ps_remove:
            take_next_as_target = False
            take_next_as_value = False
            ps_path_flags = {"-path", "-literalpath"}
            ps_value_flags = {
                "-filter", "-include", "-exclude", "-erroraction", "-credential", "-stream", "-encoding",
            }
            for token in args:
                low = token.lower()
                if take_next_as_target:
                    targets.append(token)
                    take_next_as_target = False
                    continue
                if take_next_as_value:
                    take_next_as_value = False
                    continue
                if low in ps_path_flags:
                    take_next_as_target = True
                    continue
                if low in ps_value_flags:
                    take_next_as_value = True
                    continue
                if token.startswith("-"):
                    continue
                targets.append(token)
        else:
            end_flags = False
            for token in args:
                if token == "--" and is_unix_rm:
                    end_flags = True
                    continue
                if not end_flags and (token.startswith("-") or (is_cmd_delete and token.startswith("/"))):
                    continue
                if token.startswith("/") and is_cmd_delete:
                    continue
                targets.append(token)
    if not found_delete or not targets:
        return False
    for target in targets:
        normalized = _expand_temp_target(target)
        if not normalized:
            return False
        if not any(normalized == root or normalized.startswith(root + os.sep) for root in temp_roots):
            return False
        # Do not treat deleting the temp root itself as safe.
        if any(normalized == root for root in temp_roots):
            return False
    return True


def _decode(data: bytes, preferred: str = "utf-8") -> str:
    if not data:
        return ""
    candidates: list[str] = []
    for encoding in (preferred, "utf-8-sig", "utf-8", locale.getpreferredencoding(False), "cp1251", "cp866"):
        if encoding and encoding not in candidates:
            candidates.append(encoding)
    for encoding in candidates:
        try:
            return data.decode(encoding)
        except (UnicodeDecodeError, LookupError):
            continue
    return data.decode("utf-8", errors="replace")


class ShellTool(Tool):
    name = "shell"
    description = (
        "Execute a command in PowerShell (default) or cmd.exe. Returns exit code, stdout and stderr in UTF-8 "
        "with an explicit truncation notice when output exceeds max_output_chars. For long-running commands set "
        "background=true to start a job with a log file; use action='status'/'list'/'read_log' (tail/filter)/'stop' "
        "to inspect or stop it. Use read_file/write_file/edit_file/search_files for file work instead of shell quoting."
    )
    parameters = {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": ["run", "status", "list", "read_log", "stop"],
                "description": "Operation (default 'run'); status/list/read_log/stop manage background jobs.",
            },
            "command": {"type": "string", "description": "Command line to execute (required for action='run')."},
            "timeout_s": {
                "type": "integer",
                "description": "Timeout in seconds for foreground runs (default from config, usually 60).",
            },
            "cwd": {"type": "string", "description": "Optional working directory."},
            "shell": {
                "type": "string",
                "enum": ["powershell", "cmd"],
                "description": "Shell override for action='run' (default from config: powershell).",
            },
            "background": {
                "type": "boolean",
                "description": "Run the command in the background and return job_id/log_path (default false).",
            },
            "log_path": {"type": "string", "description": "Optional log file path for background jobs."},
            "job_id": {"type": "string", "description": "Background job id for status/read_log/stop."},
            "tail": {"type": "integer", "description": "Number of last log lines to return for action='read_log' (default 200; 0 = all)."},
            "filter": {"type": "string", "description": "Optional case-insensitive substring filter for action='read_log'."},
        },
        "required": [],
    }

    def __init__(self, options: dict[str, Any] | None = None):
        super().__init__(options)
        self.default_timeout = int(self.options.get("timeout_s", 60))
        self.max_output_chars = int(self.options.get("max_output_chars", SHELL_DEFAULT_MAX_OUTPUT_CHARS))
        self.max_line_chars = max(
            80, int(self.options.get("max_line_chars", SHELL_MAX_LINE_CHARS) or SHELL_MAX_LINE_CHARS)
        )
        self.default_shell = str(self.options.get("shell", "powershell") or "powershell").strip().lower()
        self.encoding = str(self.options.get("encoding", "utf-8") or "utf-8").strip() or "utf-8"
        self._root = Path(str(self.options.get("_root", "."))).expanduser()
        log_dir = str(self.options.get("log_dir", "") or "").strip()
        self._log_dir = Path(log_dir).expanduser() if log_dir else self._root / ".mydive" / "shell"
        if not self._log_dir.is_absolute():
            self._log_dir = self._root / self._log_dir
        self._cancel_event = threading.Event()
        self._proc_lock = threading.Lock()
        self._current_proc: subprocess.Popen[bytes] | None = None
        self._jobs_lock = threading.Lock()
        self._jobs: dict[str, dict[str, Any]] = {}

    def cancel(self) -> None:
        self._cancel_event.set()
        with self._proc_lock:
            proc = self._current_proc
        if proc is not None and proc.poll() is None:
            _kill_process_tree(proc)
        with self._jobs_lock:
            jobs = list(self._jobs.values())
        for job in jobs:
            proc = job.get("proc")
            if proc is not None and proc.poll() is None:
                _kill_process_tree(proc)
                job["status"] = "stopped"

    def close(self) -> None:
        self.cancel()

    def requires_confirmation(self, args: dict[str, Any]) -> str | None:
        if str(args.get("action") or "run").lower() != "run":
            return None
        command = str(args.get("command", ""))
        matched = [label for label, pattern in DANGEROUS_PATTERNS if pattern.search(command)]
        if not matched:
            return None
        deletion_labels = {
            "recursive/forced delete",
            "PowerShell recursive delete",
            "cmd forced delete",
            "cmd recursive delete",
        }
        if set(matched) <= deletion_labels and _delete_targets_only_temp(command):
            return None
        return f"{matched[0]}: {command[:160]}"

    def _build_argv(self, command: str, shell: str | None) -> tuple[list[str], str]:
        selected = str(shell or self.default_shell or "powershell").strip().lower()
        if selected in {"powershell", "pwsh", "ps"}:
            if selected == "pwsh" and shutil.which("pwsh"):
                exe = shutil.which("pwsh") or "pwsh"
            else:
                exe = shutil.which("powershell") or "powershell"
            prelude = (
                "$ProgressPreference='SilentlyContinue'; "
                "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8; "
                "$OutputEncoding=[System.Text.Encoding]::UTF8; "
                "[Console]::InputEncoding=[System.Text.Encoding]::UTF8; "
            )
            ps_command = re.sub(r"(?i)(\d?>|&>)\s*nul\b", lambda m: m.group(1) + " $null", command)
            script = prelude + ps_command + "\nif ($null -ne $LASTEXITCODE) { exit $LASTEXITCODE }"
            return [
                exe,
                "-NoLogo",
                "-NoProfile",
                "-NonInteractive",
                "-ExecutionPolicy",
                "Bypass",
                "-Command",
                script,
            ], "powershell"
        if selected in {"cmd", "cmd.exe"}:
            comspec = os.environ.get("COMSPEC", "cmd.exe")
            return [comspec, "/d", "/s", "/c", f"chcp 65001>nul & {command}"], "cmd"
        raise ValueError(f"Unsupported shell '{selected}'; use 'powershell' or 'cmd'")

    def _resolve_log_path(self, log_path: str | None, job_id: str) -> Path:
        raw = str(log_path or "").strip().strip('"')
        if not raw:
            return self._log_dir / f"{job_id}.log"
        expanded = os.path.expandvars(os.path.expanduser(raw))
        path = Path(expanded)
        if not path.is_absolute():
            path = self._root / path
        return path

    def _job_info(self, job_id: str) -> dict[str, Any]:
        with self._jobs_lock:
            job = self._jobs.get(job_id)
        if job is None:
            raise ValueError(f"unknown shell job_id: {job_id}")
        proc = job.get("proc")
        if proc is not None:
            code = proc.poll()
            if code is not None and job.get("status") == "running":
                job["status"] = "exited" if code == 0 else "failed"
                job["exit_code"] = int(code)
        return job

    @staticmethod
    def _format_job(job: dict[str, Any]) -> str:
        lines = [
            f"job_id: {job['job_id']}",
            f"status: {job.get('status', 'unknown')}",
            f"pid: {job.get('pid', '')}",
            f"exit_code: {job.get('exit_code') if job.get('exit_code') is not None else 'running'}",
            f"shell: {job.get('shell', '')}",
            f"log_path: {job.get('log_path', '')}",
            f"command: {job.get('command', '')}",
        ]
        return "\n".join(lines)

    def run(
        self,
        command: str | None = None,
        timeout_s: int | None = None,
        cwd: str | None = None,
        *,
        shell: str | None = None,
        background: bool = False,
        log_path: str | None = None,
        action: str = "run",
        job_id: str | None = None,
        tail: int | None = None,
        filter: str | None = None,
    ) -> ToolResult:
        op = str(action or "run").strip().lower()
        if op in {"status", "get"}:
            return ToolResult(text=self._format_job(self._job_info(str(job_id or "").strip())))
        if op == "list":
            with self._jobs_lock:
                jobs = list(self._jobs.values())
            if not jobs:
                return ToolResult(text="No shell jobs.")
            return ToolResult(text="\n\n".join(self._format_job(self._job_info(job["job_id"])) for job in jobs))
        if op in {"read_log", "log", "read"}:
            job = self._job_info(str(job_id or "").strip())
            path = Path(str(job.get("log_path") or ""))
            if not path.is_file():
                raise FileNotFoundError(f"shell log not found: {path}")
            raw = path.read_bytes()
            text = _decode(raw, self.encoding)
            lines = text.splitlines()
            total = len(lines)
            if filter:
                needle = str(filter).lower()
                lines = [line for line in lines if needle in line.lower()]
            matched = len(lines)
            tail_count = 200 if tail is None else int(tail)
            if tail_count > 0:
                lines = lines[-tail_count:]
            shown = len(lines)
            clipped = _clip_long_lines("\n".join(lines), self.max_line_chars) if lines else ""
            body, body_meta = _truncate(clipped, self.max_output_chars) if clipped else ("", {"truncated": False})
            header = [
                f"job_id: {job['job_id']}",
                f"status: {job.get('status', 'unknown')}",
                f"exit_code: {job.get('exit_code') if job.get('exit_code') is not None else 'running'}",
                f"log_path: {path}",
                f"lines_total: {total}; matched: {matched}; shown: {shown}"
                + (f"; filter={filter!r}" if filter else "")
                + (f"; tail={tail_count}" if tail_count > 0 else "; tail=all")
                + (f"; truncated={body_meta.get('original_chars', 0)}->{body_meta.get('shown_chars', 0)} chars" if body_meta.get("truncated") else ""),
            ]
            return ToolResult(text="\n".join(header + ["---"] + ([body] if body else [])))
        if op in {"stop", "kill"}:
            job = self._job_info(str(job_id or "").strip())
            proc = job.get("proc")
            if proc is not None and proc.poll() is None:
                _kill_process_tree(proc)
                job["status"] = "stopped"
                job["exit_code"] = proc.poll()
            return ToolResult(text=self._format_job(self._job_info(job["job_id"])))
        if op not in {"run", "start"}:
            raise ValueError(f"Unsupported shell action: {action}")

        if not command or not str(command).strip():
            raise ValueError("command must not be empty")
        timeout = int(timeout_s) if timeout_s else self.default_timeout
        workdir = None
        if cwd:
            workdir = os.path.expandvars(os.path.expanduser(cwd))
        argv, selected_shell = self._build_argv(str(command), shell)
        self._cancel_event.clear()

        if background:
            job_id_value = f"shell-{datetime.now().strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"
            path = self._resolve_log_path(log_path, job_id_value)
            path.parent.mkdir(parents=True, exist_ok=True)
            log_handle = open(path, "wb")
            try:
                proc = subprocess.Popen(
                    argv,
                    cwd=workdir,
                    stdin=subprocess.DEVNULL,
                    stdout=log_handle,
                    stderr=subprocess.STDOUT,
                    **hidden_process_kwargs(new_process_group=True),
                )
            finally:
                log_handle.close()
            job = {
                "job_id": job_id_value,
                "proc": proc,
                "pid": proc.pid,
                "command": str(command),
                "shell": selected_shell,
                "cwd": workdir or "",
                "log_path": str(path),
                "status": "running",
                "exit_code": None,
                "started_at": time.time(),
            }
            with self._jobs_lock:
                self._jobs[job_id_value] = job
            return ToolResult(text=self._format_job(job))

        proc = subprocess.Popen(
            argv,
            cwd=workdir,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            **hidden_process_kwargs(),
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
                            _decode(stdout_b, self.encoding),
                            _decode(stderr_b, self.encoding),
                            self.max_output_chars,
                            prefix="Cancelled by user.",
                            max_line_chars=self.max_line_chars,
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
                                _decode(stdout_b, self.encoding),
                                _decode(stderr_b, self.encoding),
                                self.max_output_chars,
                                prefix=f"Timed out after {timeout}s.",
                                max_line_chars=self.max_line_chars,
                            ),
                            is_error=True,
                        )
            return ToolResult(
                text=_format_result(
                    proc.returncode,
                    _decode(stdout_b, self.encoding),
                    _decode(stderr_b, self.encoding),
                    self.max_output_chars,
                    max_line_chars=self.max_line_chars,
                )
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
                **hidden_process_kwargs(),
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


def _truncate(text: str, limit: int) -> tuple[str, dict[str, Any]]:
    text = text.rstrip("\r\n")
    if len(text) <= limit:
        return text, {"truncated": False, "original_chars": len(text), "shown_chars": len(text)}
    half = max(0, limit // 2)
    omitted = len(text) - 2 * half
    marker = f"\n... [truncated: {omitted} chars omitted; original {len(text)} chars] ...\n"
    clipped = text[:half] + marker + text[-half:] if half else marker
    return clipped, {"truncated": True, "original_chars": len(text), "shown_chars": len(clipped), "omitted_chars": omitted}


def _format_result(
    code: int | None,
    stdout: str,
    stderr: str,
    limit: int,
    prefix: str = "",
    max_line_chars: int = SHELL_MAX_LINE_CHARS,
) -> str:
    lines: list[str] = []
    if prefix:
        lines.append(prefix)
    lines.append(f"exit_code: {code}")
    stdout = _clip_long_lines(stdout, max_line_chars)
    stderr = _clip_long_lines(stderr, max_line_chars)
    stdout_text, stdout_meta = _truncate(stdout, limit) if stdout.strip() else ("", {"truncated": False})
    stderr_text, stderr_meta = _truncate(stderr, limit) if stderr.strip() else ("", {"truncated": False})
    if stdout_meta.get("truncated") or stderr_meta.get("truncated"):
        flags = []
        if stdout_meta.get("truncated"):
            flags.append(
                f"stdout=yes (original {stdout_meta['original_chars']} chars, omitted {stdout_meta['omitted_chars']})"
            )
        if stderr_meta.get("truncated"):
            flags.append(
                f"stderr=yes (original {stderr_meta['original_chars']} chars, omitted {stderr_meta['omitted_chars']})"
            )
        lines.append("truncated: " + ", ".join(flags))
    lines.append("stdout:")
    lines.append(stdout_text if stdout.strip() else "(empty)")
    lines.append("stderr:")
    lines.append(stderr_text if stderr.strip() else "(empty)")
    return "\n".join(lines)
