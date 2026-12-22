"""OpenCode CLI integration tool: projects/sessions, blocking runs, parallel background jobs."""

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
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable
from urllib.parse import quote, urlencode

from .base import Tool, ToolResult


@dataclass
class ParsedRun:
    session_id: str | None = None
    project_dir: str = ""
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


def _ms(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _same_or_under(directory: str, root: str) -> bool:
    if not directory or not root:
        return False
    a = os.path.normcase(os.path.abspath(os.path.expanduser(directory)))
    b = os.path.normcase(os.path.abspath(os.path.expanduser(root)))
    return a == b or a.startswith(b.rstrip("\\/") + os.sep)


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
        control_runner: Callable[..., Any] | None = None,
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
        self._control_runner = control_runner
        self._jobs: dict[str, Job] = {}
        self._lock = threading.Lock()
        self._sessions_path = self.root / ".mydive" / "opencode_sessions.json"
        self._sessions_lock = threading.Lock()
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
        with self._sessions_lock:
            return self._sessions.get(project_dir)

    def sessions(self) -> dict[str, str]:
        with self._sessions_lock:
            return dict(self._sessions)

    # --- OpenCode project/session inspection ---------------------------
    def _control_command(self, args: list[str], cwd: str | None = None, timeout: float = 20.0):
        if self._control_runner is not None:
            return self._control_runner(args, cwd or str(self.root), timeout)
        from ..proc import hidden_process_kwargs

        return subprocess.run(
            args,
            cwd=cwd or str(self.root),
            capture_output=True,
            timeout=timeout,
            env=dict(os.environ),
            **hidden_process_kwargs(),
        )

    def _control_json(self, args: list[str], cwd: str | None = None, timeout: float = 20.0) -> Any:
        proc = self._control_command(args, cwd, timeout)
        stdout = _as_text(getattr(proc, "stdout", b""))
        stderr = _as_text(getattr(proc, "stderr", b""))
        returncode = int(getattr(proc, "returncode", 0) or 0)
        if returncode != 0:
            detail = (stderr or stdout).strip()
            raise RuntimeError(f"OpenCode command failed ({returncode}): {detail[:400]}")
        text = stdout.strip()
        if not text:
            raise RuntimeError("OpenCode returned empty output")
        try:
            return json.loads(text)
        except json.JSONDecodeError as first_exc:
            for index, char in enumerate(text):
                if char in "[{":
                    try:
                        return json.loads(text[index:])
                    except json.JSONDecodeError:
                        break
            raise RuntimeError(f"OpenCode returned non-JSON output: {text[:300]}") from first_exc

    def _api_get(self, path: str, *, cwd: str | None = None, timeout: float = 20.0) -> Any:
        cmd = [self._resolve_bin(), "api", "GET", path]
        return self._control_json(cmd, cwd or str(self.root), timeout)

    @staticmethod
    def _normalize_project(raw: dict[str, Any]) -> dict[str, Any]:
        time_info = raw.get("time") if isinstance(raw.get("time"), dict) else {}
        directory = str(
            raw.get("canonical")
            or raw.get("directory")
            or raw.get("worktree")
            or raw.get("path")
            or ""
        )
        name = str(raw.get("name") or "").strip()
        if not name and directory:
            name = Path(directory).name or directory
        return {
            "id": str(raw.get("id") or ""),
            "name": name or directory,
            "directory": directory,
            "vcs": str(raw.get("vcs") or ""),
            "created_ms": _ms(time_info.get("created") or raw.get("created")),
            "updated_ms": _ms(time_info.get("updated") or raw.get("updated")),
            "active_ms": _ms(time_info.get("active") or raw.get("active")),
        }

    @staticmethod
    def _normalize_session(
        raw: dict[str, Any],
        *,
        active_ids: set[str] | None = None,
        source: str = "api",
    ) -> dict[str, Any]:
        time_info = raw.get("time") if isinstance(raw.get("time"), dict) else {}
        location = raw.get("location") if isinstance(raw.get("location"), dict) else {}
        model = raw.get("model") if isinstance(raw.get("model"), dict) else {}
        model_name = ""
        if model:
            provider = str(model.get("providerID") or "")
            model_id = str(model.get("id") or "")
            model_name = f"{provider}/{model_id}" if provider and model_id else (model_id or provider)
        archived_raw = raw.get("time_archived")
        if archived_raw is None:
            archived_raw = time_info.get("archived")
        session_id = str(raw.get("id") or "")
        updated = _ms(time_info.get("updated") or raw.get("updated"))
        created = _ms(time_info.get("created") or raw.get("created"))
        parent_id = str(
            raw.get("parentID") or raw.get("parentId") or raw.get("parent_id") or ""
        ).strip() or None
        return {
            "id": session_id,
            "project_id": str(
                raw.get("projectID") or raw.get("projectId") or raw.get("project_id") or ""
            ),
            "directory": str(location.get("directory") or raw.get("directory") or ""),
            "title": str(raw.get("title") or ""),
            "parent_id": parent_id,
            "subpath": str(raw.get("subpath") or ""),
            "updated_ms": updated,
            "created_ms": created,
            "agent": str(raw.get("agent") or ""),
            "model": model_name,
            "outcome": str(raw.get("outcome") or ""),
            "archived": bool(archived_raw) if archived_raw is not None else False,
            "active": bool(active_ids and session_id in active_ids),
            "source": source,
        }

    def _resolve_project_path(self, project_dir: str) -> str:
        raw = str(project_dir or "").strip()
        if not raw:
            return ""
        path = Path(raw).expanduser()
        if not path.is_absolute():
            base = Path(self.projects_root).expanduser() if self.projects_root else self.root
            path = base / path
        return str(path.resolve())

    def _known_project_dirs(self) -> list[str]:
        candidates: list[str] = []
        with self._sessions_lock:
            candidates.extend(self._sessions.keys())
        for raw in (self.default_project_dir, str(self.root), self.projects_root):
            value = str(raw or "").strip()
            if not value:
                continue
            resolved = self._resolve_project_path(value)
            if resolved:
                candidates.append(resolved)
        result: list[str] = []
        seen: set[str] = set()
        for item in candidates:
            key = os.path.normcase(os.path.abspath(item))
            if key in seen:
                continue
            seen.add(key)
            if Path(item).is_dir():
                result.append(item)
        return result

    def active_session_ids(self) -> set[str]:
        try:
            payload = self._api_get("/api/session/active")
        except Exception:  # noqa: BLE001 - listing remains usable without active state
            return set()
        data = payload.get("data") if isinstance(payload, dict) else payload
        if isinstance(data, dict):
            return {
                str(key)
                for key, value in data.items()
                if not isinstance(value, dict) or value.get("type", "running") == "running"
            }
        if isinstance(data, list):
            return {str(item) for item in data if item}
        return set()

    def list_projects(self) -> list[dict[str, Any]]:
        """List OpenCode projects (live v2 API first, local fallback otherwise)."""
        try:
            payload = self._api_get("/api/project")
            items = payload if isinstance(payload, list) else (payload.get("data", []) if isinstance(payload, dict) else [])
            projects = [
                self._normalize_project(item)
                for item in items
                if isinstance(item, dict) and (item.get("canonical") or item.get("directory") or item.get("id"))
            ]
            if projects:
                projects.sort(
                    key=lambda p: (p["active_ms"] or p["updated_ms"] or p["created_ms"], p["directory"].casefold()),
                    reverse=True,
                )
                return projects
        except Exception:  # noqa: BLE001 - fall back to locally known projects
            pass
        fallback: list[dict[str, Any]] = []
        for directory in self._known_project_dirs():
            fallback.append(
                {
                    "id": "",
                    "name": Path(directory).name or directory,
                    "directory": directory,
                    "vcs": "",
                    "created_ms": 0,
                    "updated_ms": 0,
                    "active_ms": 0,
                }
            )
        fallback.sort(key=lambda p: p["directory"].casefold())
        return fallback

    def _list_sessions_cli_fallback(
        self,
        *,
        project_dir_filter: str,
        limit: int,
    ) -> tuple[list[dict[str, Any]], bool]:
        if project_dir_filter:
            dirs = [project_dir_filter] if Path(project_dir_filter).is_dir() else []
        else:
            dirs = self._known_project_dirs()
        sessions: list[dict[str, Any]] = []
        any_success = False
        for directory in dirs:
            cmd = [
                self._resolve_bin(),
                "session",
                "list",
                "--format",
                "json",
                "-n",
                str(max(limit, 100)),
            ]
            try:
                payload = self._control_json(cmd, directory, 20.0)
            except Exception:  # noqa: BLE001 - try the next known project directory
                continue
            any_success = True
            items = payload if isinstance(payload, list) else []
            for item in items:
                if isinstance(item, dict):
                    sessions.append(self._normalize_session(item, source="cli"))
        return sessions, any_success

    def list_sessions(
        self,
        *,
        project_dir: str | None = None,
        project_id: str | None = None,
        search: str | None = None,
        limit: int = 20,
        include_children: bool = False,
        include_archived: bool = False,
    ) -> list[dict[str, Any]]:
        """List existing OpenCode sessions across projects, newest first."""
        limit = max(1, min(100, int(limit or 20)))
        project_dir_filter = self._resolve_project_path(project_dir) if project_dir else ""
        project_id_filter = str(project_id or "").strip()
        search_text = str(search or "").strip().casefold()
        active_ids = self.active_session_ids()
        api_error: Exception | None = None
        sessions: list[dict[str, Any]] = []
        params: dict[str, Any] = {
            "limit": 100,
            "order": "desc",
        }
        if not include_children:
            params["parentID"] = "null"
        if not include_archived:
            params["archived"] = "false"
        if search_text:
            params["search"] = str(search or "").strip()
        query = urlencode(params)
        try:
            payload = self._api_get(f"/api/session?{query}")
            items = payload.get("data", []) if isinstance(payload, dict) else []
            if not isinstance(items, list):
                items = []
            for item in items:
                if isinstance(item, dict):
                    sessions.append(self._normalize_session(item, active_ids=active_ids, source="api"))
        except Exception as exc:  # noqa: BLE001 - fall back to per-project CLI session list
            api_error = exc
            sessions, any_success = self._list_sessions_cli_fallback(
                project_dir_filter=project_dir_filter,
                limit=limit,
            )
            if not sessions and not any_success:
                raise RuntimeError(f"Could not list OpenCode sessions: {api_error}") from api_error
        filtered: list[dict[str, Any]] = []
        seen: set[str] = set()
        for session in sessions:
            if not session.get("id") or session["id"] in seen:
                continue
            if session["parent_id"] and not include_children:
                continue
            if session["archived"] and not include_archived:
                continue
            if project_id_filter and session["project_id"].casefold() != project_id_filter.casefold():
                continue
            if project_dir_filter and not _same_or_under(session["directory"], project_dir_filter):
                continue
            if search_text:
                haystack = f"{session['title']} {session['id']} {session['directory']}".casefold()
                if search_text not in haystack:
                    continue
            seen.add(session["id"])
            filtered.append(session)
        filtered.sort(key=lambda s: (s["updated_ms"], s["created_ms"]), reverse=True)
        return filtered[:limit]

    def resolve_session(self, session_id: str | None) -> dict[str, Any] | None:
        sid = str(session_id or "").strip()
        if not sid:
            return None
        try:
            payload = self._api_get(f"/api/session/{quote(sid, safe='')}")
            raw = payload.get("data") if isinstance(payload, dict) else payload
            if isinstance(raw, dict) and (raw.get("id") or raw.get("location")):
                return self._normalize_session(
                    raw,
                    active_ids=self.active_session_ids(),
                    source="api",
                )
        except Exception:  # noqa: BLE001 - try searching the session list
            pass
        try:
            for session in self.list_sessions(
                limit=100,
                include_children=True,
                include_archived=True,
            ):
                if session["id"] == sid:
                    return session
        except Exception:  # noqa: BLE001
            pass
        return None

    def current_session(
        self,
        *,
        project_dir: str | None = None,
        project_id: str | None = None,
        search: str | None = None,
    ) -> dict[str, Any] | None:
        """Return the running OpenCode session if any, else the most recently updated one."""
        sessions = self.list_sessions(
            project_dir=project_dir,
            project_id=project_id,
            search=search,
            limit=100,
        )
        if not sessions:
            return None
        active = [session for session in sessions if session["active"]]
        pool = active or sessions
        return max(pool, key=lambda s: (s["updated_ms"], s["created_ms"]))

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

    def _prepare_run(
        self,
        project_dir: str | None,
        session_id: str | None,
        *,
        new_session: bool,
        continue_last: bool,
        current: bool,
    ) -> tuple[Path, str | None, bool]:
        chosen_session = str(session_id or "").strip() or None
        chosen_dir = project_dir
        if current and chosen_session:
            raise ValueError("Use either session_id or current=true, not both")
        if current and not chosen_session:
            info = self.current_session(project_dir=project_dir)
            if info is None:
                raise RuntimeError(
                    "No OpenCode sessions found for current=true"
                    + (f" in {project_dir}" if project_dir else "")
                )
            chosen_session = info["id"]
            if not chosen_dir:
                chosen_dir = info["directory"]
        elif chosen_session and not chosen_dir:
            info = self.resolve_session(chosen_session)
            if info is not None and info.get("directory"):
                chosen_dir = info["directory"]
        cwd = self.resolve_project_dir(chosen_dir)
        use_session = chosen_session
        use_continue = False
        if not use_session and not new_session:
            with self._sessions_lock:
                stored = self._sessions.get(str(cwd))
            if stored:
                use_session = stored
            elif continue_last:
                use_continue = True
        return cwd, use_session, use_continue

    # --- synchronous run ------------------------------------------------
    def run(
        self,
        prompt: str,
        project_dir: str | None = None,
        *,
        session_id: str | None = None,
        new_session: bool = False,
        continue_last: bool = False,
        current: bool = False,
        timeout_s: float | None = None,
        cancel_event: Any = None,
    ) -> ParsedRun:
        if not prompt or not prompt.strip():
            raise ValueError("prompt must not be empty")
        cwd, use_session, use_continue = self._prepare_run(
            project_dir,
            session_id,
            new_session=new_session,
            continue_last=continue_last,
            current=current,
        )
        timeout = float(timeout_s) if timeout_s else self.default_timeout_s
        project_key = str(cwd)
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
        parsed.project_dir = project_key
        if stderr.strip():
            parsed.other.append(stderr.strip()[:1000])
        if returncode != 0:
            detail = parsed.final_text or "; ".join(parsed.errors) or parsed.other[-1] if parsed.other else ""
            raise RuntimeError(f"OpenCode exited with code {returncode}: {detail[:500]}")
        if parsed.errors and not parsed.final_text:
            raise RuntimeError("OpenCode error: " + "; ".join(parsed.errors)[:500])
        if parsed.session_id:
            with self._sessions_lock:
                self._sessions[project_key] = parsed.session_id
                self._save_sessions()
        return parsed

    # --- background jobs ------------------------------------------------
    def _create_job(
        self,
        prompt: str,
        cwd: Path,
        *,
        session_id: str | None,
        continue_last: bool,
        new_session: bool,
        timeout_s: float | None,
    ) -> Job:
        timeout = float(timeout_s) if timeout_s else self.default_timeout_s
        job = Job(
            id=f"job-{uuid.uuid4().hex[:8]}",
            prompt=prompt,
            project_dir=str(cwd),
            timeout_s=timeout,
            session_id=session_id,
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

    def start(
        self,
        prompt: str,
        project_dir: str | None = None,
        *,
        session_id: str | None = None,
        new_session: bool = False,
        continue_last: bool = False,
        current: bool = False,
        timeout_s: float | None = None,
    ) -> Job:
        if not prompt or not prompt.strip():
            raise ValueError("prompt must not be empty")
        cwd, use_session, use_continue = self._prepare_run(
            project_dir,
            session_id,
            new_session=new_session,
            continue_last=continue_last,
            current=current,
        )
        return self._create_job(
            prompt,
            cwd,
            session_id=use_session,
            continue_last=use_continue,
            new_session=new_session,
            timeout_s=timeout_s,
        )

    def start_many(self, tasks: list[dict[str, Any]]) -> list[Job]:
        """Start several background jobs in parallel across projects/sessions."""
        if not isinstance(tasks, list) or not tasks:
            raise ValueError("tasks must be a non-empty list of objects")
        if len(tasks) > 20:
            raise ValueError("tasks cannot contain more than 20 items")
        prepared: list[tuple[str, Path, str | None, bool, bool, float | None]] = []
        for index, item in enumerate(tasks):
            if not isinstance(item, dict):
                raise ValueError(f"tasks[{index}] must be an object")
            prompt = str(item.get("prompt") or item.get("task") or "").strip()
            if not prompt:
                raise ValueError(f"tasks[{index}].prompt is required")
            new_session = bool(item.get("new_session", False))
            continue_last = bool(item.get("continue_last", False))
            current = bool(item.get("current", False))
            cwd, use_session, use_continue = self._prepare_run(
                item.get("project_dir"),
                item.get("session_id"),
                new_session=new_session,
                continue_last=continue_last,
                current=current,
            )
            prepared.append(
                (prompt, cwd, use_session, use_continue, new_session, item.get("timeout_s"))
            )
        jobs: list[Job] = []
        for prompt, cwd, use_session, use_continue, new_session, timeout_s in prepared:
            jobs.append(
                self._create_job(
                    prompt,
                    cwd,
                    session_id=use_session,
                    continue_last=use_continue,
                    new_session=new_session,
                    timeout_s=timeout_s,
                )
            )
        return jobs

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

    def list_jobs(self, limit: int = 20) -> list[Job]:
        limit = max(1, min(100, int(limit or 20)))
        with self._lock:
            jobs = sorted(self._jobs.values(), key=lambda j: j.started_at, reverse=True)
        return jobs[:limit]


def _as_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return str(value)


def _format_time(ms: int) -> str:
    if not ms:
        return "?"
    try:
        return datetime.fromtimestamp(ms / 1000.0).strftime("%Y-%m-%d %H:%M")
    except (OverflowError, OSError, ValueError):
        return str(ms)


class OpenCodeTool(Tool):
    name = "opencode"
    description = (
        "Work with OpenCode (autonomous coding agent). Inspect existing projects/sessions: "
        "action='projects' lists OpenCode projects; action='list_sessions' lists existing OpenCode "
        "sessions across projects (filter by project_dir, project_id, search); action='current' "
        "returns the running or most recently updated session. Continue a specific existing "
        "session with action='run' or 'start' plus session_id (project_dir is inferred when "
        "omitted), or pass current=true to pick up the user's current OpenCode session and "
        "continue it automatically. Run in a project directory, or use action='batch' with "
        "tasks=[{prompt, project_dir|session_id|current}, ...] to work on multiple projects/"
        "sessions in parallel in the background. run waits for the result; start runs in the "
        "background (the user is notified when it finishes); status/result/jobs query background "
        "jobs. Subsequent runs for the same project continue its remembered session unless "
        "new_session=true. action='sessions' lists remembered project->session mappings."
    )
    parameters = {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": [
                    "run",
                    "start",
                    "batch",
                    "status",
                    "result",
                    "jobs",
                    "projects",
                    "list_sessions",
                    "current",
                    "sessions",
                ],
                "description": "Operation to perform.",
            },
            "prompt": {
                "type": "string",
                "description": "Task description for OpenCode (required for run/start).",
            },
            "tasks": {
                "type": "array",
                "description": (
                    "For action='batch': parallel background jobs. Each item is an object with "
                    "prompt (required) and optional project_dir, session_id, current, new_session, "
                    "continue_last, timeout_s."
                ),
                "items": {
                    "type": "object",
                    "properties": {
                        "prompt": {"type": "string"},
                        "project_dir": {"type": "string"},
                        "session_id": {"type": "string"},
                        "current": {"type": "boolean"},
                        "new_session": {"type": "boolean"},
                        "continue_last": {"type": "boolean"},
                        "timeout_s": {"type": "integer"},
                    },
                    "required": ["prompt"],
                },
            },
            "project_dir": {
                "type": "string",
                "description": (
                    "Project directory (absolute or relative to projects_root). For list_sessions/"
                    "current it filters sessions under this directory. When session_id or "
                    "current=true is used it may be omitted (the session directory is used)."
                ),
            },
            "session_id": {
                "type": "string",
                "description": (
                    "Existing OpenCode session id to continue. If project_dir is omitted, the "
                    "session's own directory is resolved automatically."
                ),
            },
            "current": {
                "type": "boolean",
                "description": (
                    "Use the running or most recently updated OpenCode session (project_dir may "
                    "filter it). Mutually exclusive with session_id."
                ),
            },
            "new_session": {
                "type": "boolean",
                "description": "Start a fresh OpenCode session instead of continuing the stored one.",
            },
            "continue_last": {
                "type": "boolean",
                "description": "Use OpenCode's --continue flag when no stored session exists for the project.",
            },
            "project_id": {
                "type": "string",
                "description": "For list_sessions/current: filter by OpenCode project id.",
            },
            "search": {
                "type": "string",
                "description": "For list_sessions/current: filter sessions by title/id/directory text.",
            },
            "limit": {
                "type": "integer",
                "description": "For list_sessions/jobs: maximum items to return (default 20, max 100).",
            },
            "include_children": {
                "type": "boolean",
                "description": "For list_sessions: include child/subagent sessions (default false).",
            },
            "include_archived": {
                "type": "boolean",
                "description": "For list_sessions: include archived sessions (default false).",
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
        control_runner = self.options.get("_control_runner")
        self.manager = OpenCodeManager(
            root=root,
            opencode_bin=str(self.options.get("opencode_bin", "opencode") or "opencode"),
            model=str(self.options.get("model", "") or ""),
            default_project_dir=str(self.options.get("default_project_dir", "") or ""),
            projects_root=str(self.options.get("projects_root", "") or ""),
            timeout_s=float(self.options.get("timeout_s", 600)),
            auto_approve=bool(self.options.get("auto_approve", False)),
            notify=notify if callable(notify) else None,
            control_runner=control_runner if callable(control_runner) else None,
        )

    def cancel(self) -> None:
        self._cancel_event.set()

    def run(self, action: str, **kwargs: Any) -> ToolResult:
        action = str(action).lower()
        if action == "run":
            self._cancel_event.clear()
            use_current = bool(kwargs.get("current", False))
            if kwargs.get("session_id") and use_current:
                raise ValueError("Use either session_id or current=true, not both")
            parsed = self.manager.run(
                str(kwargs.get("prompt", "")),
                kwargs.get("project_dir"),
                session_id=kwargs.get("session_id") or None,
                new_session=bool(kwargs.get("new_session", False)),
                continue_last=bool(kwargs.get("continue_last", False)),
                current=use_current,
                timeout_s=kwargs.get("timeout_s"),
                cancel_event=self._cancel_event,
            )
            tools = ", ".join(parsed.tools[-8:]) if parsed.tools else "(none)"
            text = (
                f"OpenCode finished.\n"
                f"session_id: {parsed.session_id or '(unknown)'}\n"
                f"project_dir: {parsed.project_dir}\n"
                f"tools used: {tools}\n"
                f"result: {parsed.final_text or '(no final text)'}"
            )
            return ToolResult(text=text)
        if action == "start":
            use_current = bool(kwargs.get("current", False))
            if kwargs.get("session_id") and use_current:
                raise ValueError("Use either session_id or current=true, not both")
            job = self.manager.start(
                str(kwargs.get("prompt", "")),
                kwargs.get("project_dir"),
                session_id=kwargs.get("session_id") or None,
                new_session=bool(kwargs.get("new_session", False)),
                continue_last=bool(kwargs.get("continue_last", False)),
                current=use_current,
                timeout_s=kwargs.get("timeout_s"),
            )
            return ToolResult(
                text=(
                    f"Started background OpenCode job.\n{job.summary()}\n"
                    "The user will be notified when it finishes. Tell the user briefly that the task has started; "
                    "do not wait for it."
                )
            )
        if action in {"batch", "parallel"}:
            tasks = kwargs.get("tasks")
            if isinstance(tasks, str):
                try:
                    tasks = json.loads(tasks)
                except json.JSONDecodeError as exc:
                    raise ValueError("tasks must be a list of objects") from exc
            jobs = self.manager.start_many(tasks)  # type: ignore[arg-type]
            lines = [f"Started {len(jobs)} background OpenCode jobs in parallel."]
            for job in jobs:
                lines.append("---")
                lines.append(job.summary())
            lines.append(
                "The user will be notified as each job finishes. Tell the user briefly what was started "
                "in which projects; do not wait for them."
            )
            return ToolResult(text="\n".join(lines))
        if action in {"status", "result"}:
            job_id = str(kwargs.get("job_id", "") or "")
            if not job_id:
                raise ValueError("job_id is required for status/result")
            job = self.manager.status(job_id)
            if action == "result" and job.status == "running":
                return ToolResult(text=f"Job is still running.\n{job.summary()}")
            return ToolResult(text=job.summary())
        if action == "jobs":
            jobs = self.manager.list_jobs(limit=int(kwargs.get("limit") or 20))
            if not jobs:
                return ToolResult(text="No OpenCode background jobs.")
            lines = [f"OpenCode background jobs ({len(jobs)}):"]
            for job in jobs:
                lines.append("- " + job.summary().replace("\n", " | "))
            return ToolResult(text="\n".join(lines))
        if action in {"projects", "list_projects"}:
            projects = self.manager.list_projects()
            if not projects:
                return ToolResult(text="No OpenCode projects found.")
            lines = [f"OpenCode projects ({len(projects)}):"]
            for project in projects:
                parts = [
                    project["id"] or "(no id)",
                    project["name"] or "(unnamed)",
                    project["directory"],
                ]
                if project.get("vcs"):
                    parts.append(f"vcs={project['vcs']}")
                stamp = project.get("active_ms") or project.get("updated_ms")
                if stamp:
                    parts.append(f"last_active={_format_time(stamp)}")
                lines.append("- " + " | ".join(parts))
            return ToolResult(text="\n".join(lines))
        if action in {"list_sessions", "all_sessions"}:
            sessions = self.manager.list_sessions(
                project_dir=kwargs.get("project_dir") or None,
                project_id=kwargs.get("project_id") or None,
                search=kwargs.get("search") or None,
                limit=int(kwargs.get("limit") or 20),
                include_children=bool(kwargs.get("include_children", False)),
                include_archived=bool(kwargs.get("include_archived", False)),
            )
            if not sessions:
                return ToolResult(text="No OpenCode sessions found.")
            lines = [f"OpenCode sessions ({len(sessions)}):"]
            for session in sessions:
                parts = [
                    session["id"],
                    session["title"] or "(untitled)",
                    f"dir={session['directory'] or '?'}",
                    f"project={session['project_id'] or '?'}",
                    f"updated={_format_time(session['updated_ms'])}",
                ]
                if session["active"]:
                    parts.append("state=running")
                if session["parent_id"]:
                    parts.append(f"parent={session['parent_id']}")
                if session["agent"]:
                    parts.append(f"agent={session['agent']}")
                if session["model"]:
                    parts.append(f"model={session['model']}")
                lines.append("- " + " | ".join(parts))
            return ToolResult(text="\n".join(lines))
        if action == "current":
            session = self.manager.current_session(
                project_dir=kwargs.get("project_dir") or None,
                project_id=kwargs.get("project_id") or None,
                search=kwargs.get("search") or None,
            )
            if session is None:
                return ToolResult(text="No OpenCode sessions found.")
            lines = [
                "Current OpenCode session:",
                f"session_id: {session['id']}",
                f"title: {session['title'] or '(untitled)'}",
                f"directory: {session['directory']}",
                f"project_id: {session['project_id']}",
                f"state: {'running' if session['active'] else 'idle'}",
                f"updated: {_format_time(session['updated_ms'])}",
            ]
            if session["agent"]:
                lines.append(f"agent: {session['agent']}")
            if session["model"]:
                lines.append(f"model: {session['model']}")
            lines.append(
                "Continue it with action='run' or 'start' plus current=true (or session_id=...) and prompt."
            )
            return ToolResult(text="\n".join(lines))
        if action == "sessions":
            sessions = self.manager.sessions()
            if not sessions:
                return ToolResult(text="No OpenCode project sessions are stored yet.")
            lines = [f"- {project}: {sid}" for project, sid in sorted(sessions.items())]
            return ToolResult(text="Stored OpenCode sessions:\n" + "\n".join(lines))
        raise ValueError(f"Unsupported opencode action: {action}")
