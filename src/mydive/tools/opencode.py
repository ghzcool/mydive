"""OpenCode CLI integration tool: blocking runs, background jobs and session reuse."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable

from .base import Tool, ToolResult


@dataclass
class ParsedRun:
    session_id: str | None = None
    final_text: str = ""
    texts: list[str] = field(default_factory=list)
    tools: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    other: list[str] = field(default_factory=list)


def parse_opencode_output(output: str) -> ParsedRun:
    """Parse ``opencode run --format json`` NDJSON event lines."""
    parsed = ParsedRun()
    for raw in (output or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            parsed.other.append(line)
            continue
        if not isinstance(event, dict):
            continue
        sid = event.get("sessionID")
        if sid:
            parsed.session_id = str(sid)
        etype = str(event.get("type", ""))
        part = event.get("part") if isinstance(event.get("part"), dict) else {}
        if etype == "text":
            text = part.get("text")
            if isinstance(text, str) and text.strip():
                parsed.texts.append(text.strip())
        elif etype == "tool_use":
            tool = part.get("tool")
            state = part.get("state") if isinstance(part.get("state"), dict) else {}
            status = state.get("status")
            name = str(tool or "tool")
            parsed.tools.append(f"{name}:{status}" if status else name)
        elif "error" in etype or etype == "error":
            parsed.errors.append(json.dumps(event.get("error", event), ensure_ascii=False)[:500])
        elif etype == "step_finish" and part.get("reason") == "error":
            parsed.errors.append(json.dumps(part.get("error", part), ensure_ascii=False)[:500])
    if parsed.texts:
        parsed.final_text = parsed.texts[-1]
    return parsed


@dataclass
class Job:
    id: str
    prompt: str
    project_dir: str
    timeout_s: float
    status: str = "running"
    session_id: str | None = None
    result_text: str = ""
    error: str = ""
    tools: list[str] = field(default_factory=list)
    started_at: float = field(default_factory=time.time)
    finished_at: float | None = None

    @property
    def elapsed_s(self) -> float:
        end = self.finished_at if self.finished_at is not None else time.time()
        return max(0.0, end - self.started_at)

    def summary(self) -> str:
        lines = [
            f"job_id: {self.id}",
            f"status: {self.status}",
            f"elapsed_s: {self.elapsed_s:.1f}",
            f"project_dir: {self.project_dir}",
        ]
        if self.session_id:
            lines.append(f"session_id: {self.session_id}")
        if self.result_text:
            lines.append(f"result: {self.result_text}")
        if self.error:
            lines.append(f"error: {self.error}")
        return "\n".join(lines)


class OpenCodeManager:
    """Runs the OpenCode CLI synchronously or as tracked background jobs."""

    def __init__(
        self,
        *,
        root: Path,
        opencode_bin: str = "opencode",
        model: str = "",
        default_project_dir: str = "",
        projects_root: str = "",
        timeout_s: float = 600,
        auto_approve: bool = False,
        notify: Callable[[str], None] | None = None,
        runner: Callable[..., Any] | None = None,
    ):
        self.root = Path(root)
        self.opencode_bin = opencode_bin
        self.model = model
        self.default_project_dir = default_project_dir
        self.projects_root = projects_root
        self.default_timeout_s = float(timeout_s)
        self.auto_approve = bool(auto_approve)
        self.notify = notify
        self._custom_runner = runner
        self._runner = runner or self._default_runner
        self._jobs: dict[str, Job] = {}
        self._lock = threading.Lock()
        self._sessions_path = self.root / ".mydive" / "opencode_sessions.json"
        self._sessions: dict[str, str] = self._load_sessions()

    # --- sessions -------------------------------------------------------
    def _load_sessions(self) -> dict[str, str]:
        try:
            if self._sessions_path.is_file():
                data = json.loads(self._sessions_path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    return {str(k): str(v) for k, v in data.items() if isinstance(v, str)}
        except Exception:  # noqa: BLE001
            pass
        return {}

    def _save_sessions(self) -> None:
        try:
            self._sessions_path.parent.mkdir(parents=True, exist_ok=True)
            self._sessions_path.write_text(
                json.dumps(self._sessions, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        except Exception:  # noqa: BLE001 - persistence is best-effort
            pass

    def session_for(self, project_dir: str) -> str | None:
        return self._sessions.get(project_dir)

    def sessions(self) -> dict[str, str]:
        return dict(self._sessions)

    # --- command building -----------------------------------------------
    def resolve_project_dir(self, project_dir: str | None) -> Path:
        raw = (project_dir or "").strip()
        if not raw:
            raw = (self.default_project_dir or "").strip() or (self.projects_root or str(self.root))
        path = Path(raw).expanduser()
        if not path.is_absolute():
            base = Path(self.projects_root).expanduser() if self.projects_root else self.root
            base.mkdir(parents=True, exist_ok=True)
            path = base / path
        path = path.resolve()
        path.mkdir(parents=True, exist_ok=True)
        if not path.is_dir():
            raise ValueError(f"Project directory is not a directory: {path}")
        return path

    def _resolve_bin(self) -> str:
        resolved = shutil.which(self.opencode_bin)
        if not resolved:
            explicit = Path(self.opencode_bin).expanduser()
            if explicit.is_file():
                resolved = str(explicit)
            else:
                raise RuntimeError(f"OpenCode CLI not found on PATH: {self.opencode_bin}")
        path = Path(resolved)
        # Windows npm/pip shims are .cmd wrappers executed through cmd.exe, which
        # truncates arguments at embedded newlines and expands %/% variables. Resolve
        # the real executable when the wrapper points to one.
        if os.name == "nt" and path.suffix.lower() in {".cmd", ".bat", ".ps1"}:
            real = self._resolve_windows_shim(path)
            if real is not None:
                return str(real)
        return resolved

    @staticmethod
    def _resolve_windows_shim(shim: Path) -> Path | None:
        """Find the real .exe referenced by a cmd/bat/ps1 CLI wrapper."""
        try:
            text = shim.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return None
        base = shim.parent
        pattern = re.compile(r'"[^"\r\n]+\.exe"|[^\s"<>|&]+\.exe', re.IGNORECASE)
        for match in pattern.finditer(text):
            raw = match.group(0).strip('"')
            relative = False
            for token in ("%~dp0\\", "%~dp0/", "%dp0%\\", "%dp0%/", "%~dp0", "%dp0%"):
                if raw.lower().startswith(token.lower()):
                    raw = raw[len(token) :]
                    relative = True
                    break
            expanded = os.path.expandvars(raw.replace("/", os.sep))
            candidate = Path(expanded)
            if relative or not candidate.is_absolute():
                candidate = base / str(candidate).lstrip("\\/")
            try:
                candidate = candidate.resolve()
            except OSError:
                pass
            if candidate.is_file():
                return candidate
        return None

    def build_command(
        self,
        prompt: str,
        *,
        session_id: str | None = None,
        continue_last: bool = False,
    ) -> list[str]:
        cmd = [self._resolve_bin(), "run", "--format", "json"]
        if self.model:
            cmd += ["-m", self.model]
        if session_id:
            cmd += ["-s", session_id]
        elif continue_last:
            cmd += ["-c"]
        if self.auto_approve:
            cmd += ["--auto"]
        cmd.append(prompt)
        return cmd

    def _default_runner(self, cmd: list[str], cwd: str, timeout: float):
        from ..proc import hidden_process_kwargs

        return subprocess.run(
            cmd,
            cwd=cwd,
            capture_output=True,
            timeout=timeout,
            env=dict(os.environ),
            **hidden_process_kwargs(),
        )

    def _run_cancellable(self, cmd: list[str], cwd: str, timeout: float, cancel_event: Any):
        """Run the default opencode subprocess while allowing cancellation."""
        from ..proc import hidden_process_kwargs

        proc = subprocess.Popen(
            cmd,
            cwd=cwd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=dict(os.environ),
            **hidden_process_kwargs(),
        )
        deadline = time.monotonic() + timeout
        while True:
            if cancel_event is not None and cancel_event.is_set():
                if os.name == "nt":
                    try:
                        subprocess.run(
                            ["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                            capture_output=True,
                            timeout=5,
                            **hidden_process_kwargs(),
                        )
                    except Exception:  # noqa: BLE001
                        pass
                else:
                    proc.kill()
                try:
                    out, err = proc.communicate(timeout=2)
                except Exception:  # noqa: BLE001
                    out, err = b"", b""
                raise RuntimeError("OpenCode cancelled by user: " + (out or b"").decode("utf-8", "replace")[-200:])
            try:
                out, err = proc.communicate(timeout=0.1)
                return SimpleNamespace(stdout=out, stderr=err, returncode=proc.returncode)
            except subprocess.TimeoutExpired:
                if time.monotonic() >= deadline:
                    if os.name == "nt":
                        try:
                            subprocess.run(
                                ["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                                capture_output=True,
                                timeout=5,
                                **hidden_process_kwargs(),
                            )
                        except Exception:  # noqa: BLE001
                            pass
                    else:
                        proc.kill()
                    raise subprocess.TimeoutExpired(cmd, timeout) from None

    # --- synchronous run ------------------------------------------------
    def run(
        self,
        prompt: str,
        project_dir: str | None = None,
        *,
        session_id: str | None = None,
        new_session: bool = False,
        continue_last: bool = False,
        timeout_s: float | None = None,
        cancel_event: Any = None,
    ) -> ParsedRun:
        if not prompt or not prompt.strip():
            raise ValueError("prompt must not be empty")
        cwd = self.resolve_project_dir(project_dir)
        timeout = float(timeout_s) if timeout_s else self.default_timeout_s
        project_key = str(cwd)
        use_session = session_id
        use_continue = False
        if not use_session and not new_session:
            stored = self._sessions.get(project_key)
            if stored:
                use_session = stored
            elif continue_last:
                use_continue = True
        cmd = self.build_command(prompt, session_id=use_session, continue_last=use_continue)
        try:
            if cancel_event is not None and self._runner == self._default_runner:
                proc = self._run_cancellable(cmd, str(cwd), timeout, cancel_event)
            else:
                proc = self._runner(cmd, str(cwd), timeout)
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError(f"OpenCode timed out after {timeout:.0f}s") from exc
        stdout = _as_text(getattr(proc, "stdout", b""))
        stderr = _as_text(getattr(proc, "stderr", b""))
        returncode = int(getattr(proc, "returncode", 0) or 0)
        parsed = parse_opencode_output(stdout)
        if stderr.strip():
            parsed.other.append(stderr.strip()[:1000])
        if returncode != 0:
            detail = parsed.final_text or "; ".join(parsed.errors) or parsed.other[-1] if parsed.other else ""
            raise RuntimeError(f"OpenCode exited with code {returncode}: {detail[:500]}")
        if parsed.errors and not parsed.final_text:
            raise RuntimeError("OpenCode error: " + "; ".join(parsed.errors)[:500])
        if parsed.session_id:
            self._sessions[project_key] = parsed.session_id
            self._save_sessions()
        return parsed

    # --- background jobs ------------------------------------------------
    def start(
        self,
        prompt: str,
        project_dir: str | None = None,
        *,
        session_id: str | None = None,
        new_session: bool = False,
        continue_last: bool = False,
        timeout_s: float | None = None,
    ) -> Job:
        if not prompt or not prompt.strip():
            raise ValueError("prompt must not be empty")
        cwd = self.resolve_project_dir(project_dir)
        timeout = float(timeout_s) if timeout_s else self.default_timeout_s
        job = Job(
            id=f"job-{uuid.uuid4().hex[:8]}",
            prompt=prompt,
            project_dir=str(cwd),
            timeout_s=timeout,
        )
        with self._lock:
            self._jobs[job.id] = job
        thread = threading.Thread(
            target=self._job_worker,
            args=(job, session_id, new_session, continue_last),
            daemon=True,
            name=f"opencode-{job.id}",
        )
        thread.start()
        return job

    def _job_worker(self, job: Job, session_id: str | None, new_session: bool, continue_last: bool) -> None:
        try:
            result = self.run(
                job.prompt,
                job.project_dir,
                session_id=session_id,
                new_session=new_session,
                continue_last=continue_last,
                timeout_s=job.timeout_s,
            )
            job.session_id = result.session_id
            job.result_text = result.final_text or "(no final text)"
            job.tools = list(result.tools)
            job.status = "completed"
        except Exception as exc:  # noqa: BLE001
            job.error = f"{type(exc).__name__}: {exc}"
            job.status = "failed"
        finally:
            job.finished_at = time.time()
            if self.notify:
                try:
                    if job.status == "completed":
                        self.notify(f"OpenCode finished the task: {job.result_text}")
                    else:
                        self.notify(f"OpenCode task failed: {job.error}")
                except Exception:  # noqa: BLE001
                    pass

    def status(self, job_id: str) -> Job:
        with self._lock:
            job = self._jobs.get(job_id)
        if job is None:
            raise ValueError(f"Unknown job id: {job_id}")
        return job

    def result(self, job_id: str) -> Job:
        return self.status(job_id)


def _as_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return str(value)


class OpenCodeTool(Tool):
    name = "opencode"
    description = (
        "Delegate a software/coding task to OpenCode (an autonomous coding agent) in a project "
        "directory. Use action='run' to wait for the result, or action='start' to run in the "
        "background (the user is notified when it finishes). Subsequent calls for the same "
        "project continue its previous OpenCode session unless new_session=true, so follow-up "
        "requests like 'also support older Android versions' keep context. Use status/result "
        "with a job_id for background jobs, and 'sessions' to list remembered project sessions."
    )
    parameters = {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": ["run", "start", "status", "result", "sessions"],
                "description": "Operation to perform.",
            },
            "prompt": {
                "type": "string",
                "description": "Task description for OpenCode (required for run/start).",
            },
            "project_dir": {
                "type": "string",
                "description": "Project directory (absolute or relative to MyDive root). Defaults to configured project dir.",
            },
            "session_id": {
                "type": "string",
                "description": "Explicit OpenCode session id to continue.",
            },
            "new_session": {
                "type": "boolean",
                "description": "Start a fresh OpenCode session instead of continuing the stored one.",
            },
            "continue_last": {
                "type": "boolean",
                "description": "Use OpenCode's --continue flag when no stored session exists for the project.",
            },
            "timeout_s": {
                "type": "integer",
                "description": "Optional timeout in seconds (default from config, usually 600).",
            },
            "job_id": {
                "type": "string",
                "description": "Background job id for status/result.",
            },
        },
        "required": ["action"],
    }

    def __init__(self, options: dict[str, Any] | None = None):
        super().__init__(options)
        self._cancel_event = threading.Event()
        root = Path(str(self.options.get("_root", "."))).expanduser()
        notify = self.options.get("_notify")
        self.manager = OpenCodeManager(
            root=root,
            opencode_bin=str(self.options.get("opencode_bin", "opencode") or "opencode"),
            model=str(self.options.get("model", "") or ""),
            default_project_dir=str(self.options.get("default_project_dir", "") or ""),
            projects_root=str(self.options.get("projects_root", "") or ""),
            timeout_s=float(self.options.get("timeout_s", 600)),
            auto_approve=bool(self.options.get("auto_approve", False)),
            notify=notify if callable(notify) else None,
        )

    def cancel(self) -> None:
        self._cancel_event.set()

    def run(self, action: str, **kwargs: Any) -> ToolResult:
        action = str(action).lower()
        if action == "run":
            self._cancel_event.clear()
            parsed = self.manager.run(
                str(kwargs.get("prompt", "")),
                kwargs.get("project_dir"),
                session_id=kwargs.get("session_id") or None,
                new_session=bool(kwargs.get("new_session", False)),
                continue_last=bool(kwargs.get("continue_last", False)),
                timeout_s=kwargs.get("timeout_s"),
                cancel_event=self._cancel_event,
            )
            tools = ", ".join(parsed.tools[-8:]) if parsed.tools else "(none)"
            text = (
                f"OpenCode finished.\n"
                f"session_id: {parsed.session_id or '(unknown)'}\n"
                f"tools used: {tools}\n"
                f"result: {parsed.final_text or '(no final text)'}"
            )
            return ToolResult(text=text)
        if action == "start":
            job = self.manager.start(
                str(kwargs.get("prompt", "")),
                kwargs.get("project_dir"),
                session_id=kwargs.get("session_id") or None,
                new_session=bool(kwargs.get("new_session", False)),
                continue_last=bool(kwargs.get("continue_last", False)),
                timeout_s=kwargs.get("timeout_s"),
            )
            return ToolResult(
                text=(
                    f"Started background OpenCode job.\n{job.summary()}\n"
                    "The user will be notified when it finishes. Tell the user briefly that the task has started; "
                    "do not wait for it."
                )
            )
        if action in {"status", "result"}:
            job_id = str(kwargs.get("job_id", "") or "")
            if not job_id:
                raise ValueError("job_id is required for status/result")
            job = self.manager.status(job_id)
            if action == "result" and job.status == "running":
                return ToolResult(text=f"Job is still running.\n{job.summary()}")
            return ToolResult(text=job.summary())
        if action == "sessions":
            sessions = self.manager.sessions()
            if not sessions:
                return ToolResult(text="No OpenCode project sessions are stored yet.")
            lines = [f"- {project}: {sid}" for project, sid in sorted(sessions.items())]
            return ToolResult(text="Stored OpenCode sessions:\n" + "\n".join(lines))
        raise ValueError(f"Unsupported opencode action: {action}")
