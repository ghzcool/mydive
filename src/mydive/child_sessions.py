"""Reusable background child sessions (parallel workers reporting back to the parent)."""

from __future__ import annotations

import json
import re
import threading
import time
import traceback
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from .agent import Agent, TaskCancelled, default_system_prompt
from .config import Config
from .llm import create_llm
from .memory import MemoryStore, SkillStore
from .memory_pages import DEFAULT_PAGES_DIR, MemoryPageStore
from .sync import resolve_store_paths
from .tools import BUILTIN_TOOL_CLASSES, ToolRegistry, build_default_registry
from .tools.parent_session import ParentSessionTool

# Child sessions must never talk to, listen to or directly notify the user.
# They work autonomously and report only back to the parent session.
FORBIDDEN_CHILD_TOOLS = {
    "ask_user",
    "announce",
    "speak",
    "notify",
    "emergency",
    "silent",
    "child_sessions",
}

CHILD_SYSTEM_PROMPT = """
You are a background child worker session created by the main MyDive assistant.
Rules for child sessions:
- You cannot listen, speak, ask the user questions or send messages/notifications to the user.
  The tools `ask_user`, `announce`, `speak`, `notify`, `emergency`, `silent` and `child_sessions`
  are unavailable to you and cannot be allocated; never try to call them.
- You have no speech or text output visible to the user. Your only output is the final report
  returned to the parent session when you finish; the parent decides what (if anything) to say.
- You communicate with the main (parent) session in both directions using the `parent_session` tool:
  * action='ask' sends a question or confirmation/permission request and WAITS for the parent's
    reply (up to timeout_s). Use it when a decision, confirmation or clarification is needed,
    instead of guessing, refusing silently or not waiting. If the request times out, continue with
    the most reasonable assumption or finish with a clear blocker report.
  * action='send' sends a concise progress update/status to the parent without waiting.
  * action='request_tool' asks the parent to add a missing tool to your session: pass the
    `tool` name and a concise `reason` tying it directly to the delegated task, and WAIT for
    the parent's decision (`granted=true/false`). Ask only for tools genuinely required to
    complete the task; do not request unrelated tools to wander off-task. When granted, the
    tool appears on your next step. If denied or it times out, continue with the tools you
    have or report the blocker.
  * Parent messages may arrive at any time while you work; follow them.
  * If a tool needs confirmation, the runtime automatically asks the parent and waits for its
    decision before running it.
- Use only the tools allocated to you for this task. Work autonomously and efficiently.
- Search discipline: never run recursive content searches over broad roots (whole drives, `C:\\`,
  `C:\\fun`, user profile/home, Program Files). Search only narrow project folders for the task,
  prefer filename/extension masks first and content second, and read only targeted line ranges.
- If two searches/searches with the same approach return no results, stop repeating them: change
  approach (narrower folder, filename mask, list_dir/read_file) or report the blocker. If a tool
  returns a truncated-output notice, narrow the request instead of retrying it unchanged.
- You may be reused for similar follow-up tasks; use your earlier history when relevant, but focus on the current task.
- If something is ambiguous, choose the most reasonable assumption and state it in your report
  (ask the parent first only when the choice matters or is risky).
- When finished, reply with a concise factual report for the parent session: only what was
  done, concrete results (URLs, file paths, answers, numbers) and real errors/assumptions/blockers.
  Do not restate the task, obvious steps, tool descriptions, memory/skills entries or generic
  instructions — the parent already knows them. No greetings, filler or user-facing chatter.
- Do not address the user directly and do not produce a final conversational answer for the user;
  the parent session will decide how to report the result.
"""

from .log_files import tail_lines, trim_log_file

CHILD_LOG_MAX_LINES = 2000
DEFAULT_PARENT_REQUEST_TIMEOUT_S = 300.0
CHILD_ALLOWED_IMPLICIT_TOOLS = {"parent_session"}
DEFAULT_MAX_CONCURRENT_CHILDREN = 4
# Tools that share an exclusive machine resource. Sessions using overlapping
# resource groups never run in parallel; independent groups may.
CHILD_RESOURCE_GROUPS: dict[str, str] = {
    "imagegen": "imagegen",
    "browser": "browser",
    "ffmpeg": "media",
    "imagemagick": "media",
    "opencode": "opencode",
    # shell is intentionally NOT exclusive: multiple child sessions may run shell commands concurrently.
    "screenshot": "desktop",
    "screenshot_area": "desktop",
    "screenshot_batch": "desktop",
    "screenshot_burst": "desktop",
    "mouse": "desktop",
    "keyboard": "desktop",
    "input_queue": "desktop",
    "windows": "desktop",
    "window_input": "desktop",
    "overlay": "desktop",
    "mcp": "mcp",
}


def _reply_confirms(text: str) -> bool:
    """Interpret a parent session reply to a confirmation request."""
    normalized = re.sub(r"[^\w\s]+", " ", str(text or "").lower(), flags=re.UNICODE)
    tokens = [token for token in normalized.split() if token]
    if not tokens:
        return False
    negatives = {
        "no", "n", "nope", "not", "deny", "denied", "reject", "rejected", "refuse", "refused",
        "cancel", "cancelled", "canceled", "stop", "never",
        "нет", "не", "нельзя", "запрещено", "запретил", "запретила", "запретить",
        "отмена", "отмени", "отменено", "отклонил", "отклонила", "отклонено", "откажи",
        "отказать", "отказ", "стоп",
    }
    positives = {
        "yes", "y", "yeah", "yep", "ok", "okay", "sure", "allow", "allowed", "approve",
        "approved", "confirm", "confirmed", "proceed", "go", "do", "grant", "granted",
        "да", "ага", "угу", "ок", "окей", "можно", "разрешаю", "разрешил", "разрешила",
        "разрешено", "подтверждаю", "подтвердил", "подтвердила", "подтверждено",
        "согласен", "согласна", "давай", "конечно", "выполняй", "продолжай",
        "выдать", "выдай",
    }
    for token in tokens:
        if token in negatives:
            return False
    return any(token in positives for token in tokens)


@dataclass
class _ChildTask:
    task_text: str
    prompt: str
    notify_parent: bool = True


@dataclass
class _ParentRequest:
    id: str
    session_id: str
    kind: str
    message: str
    event: threading.Event = field(default_factory=threading.Event)
    reply: str = ""
    answered: bool = False
    cancelled: bool = False
    requested_tool: str = ""
    granted: bool | None = None
    created_at: float = field(default_factory=time.monotonic)


def _now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _normalize_tools(tools: Any) -> list[str]:
    if isinstance(tools, str):
        parts = [part.strip() for part in tools.replace(";", ",").split(",")]
    elif isinstance(tools, (list, tuple, set)):
        parts = [str(part).strip() for part in tools]
    else:
        raise ValueError("tools must be a list of tool names")
    result: list[str] = []
    for part in parts:
        item = str(part or "").strip().lower()
        if item and item not in result:
            result.append(item)
    return result


def _available_child_tool_names(cfg: Config) -> list[str]:
    disabled = {str(x).lower() for x in (cfg.get("tools.disabled", []) or [])}
    images_enabled = bool(cfg.get("images.enabled", False))
    names: list[str] = []
    for name in sorted(BUILTIN_TOOL_CLASSES):
        if name in FORBIDDEN_CHILD_TOOLS or name in CHILD_ALLOWED_IMPLICIT_TOOLS or name == "child_sessions":
            continue
        if name in disabled:
            continue
        if name == "imagegen" and not images_enabled:
            continue
        names.append(name)
    return names


def _parse_tool_plan(content: str, allowed: list[str]) -> list[str]:
    """Parse a planner response into a de-duplicated list of allowed child tool names."""
    text = str(content or "").strip()
    if not text:
        return []
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.IGNORECASE | re.MULTILINE).strip()
    allowed_set = set(allowed)
    raw_items: list[Any] | None = None
    try:
        parsed = json.loads(cleaned)
    except Exception:  # noqa: BLE001
        match = re.search(r"\[[\s\S]*?\]", cleaned)
        parsed = None
        if match:
            try:
                parsed = json.loads(match.group(0))
            except Exception:  # noqa: BLE001
                parsed = None
    if isinstance(parsed, dict):
        parsed = parsed.get("tools")
    if isinstance(parsed, list):
        raw_items = parsed
    elif isinstance(cleaned, str):
        # Fallback for a plain comma/space/newline separated tool list.
        raw_items = [part for part in re.split(r"[,\n;]+", cleaned) if part.strip()]
    result: list[str] = []
    for item in raw_items or []:
        name = str(item or "").strip().strip("-*`'\"").lower()
        if name in allowed_set and name not in result:
            result.append(name)
    return result


def plan_child_tools(
    cfg: Config,
    task: str,
    context: str = "",
    *,
    llm: Any = None,
    log: Callable[[str], None] | None = None,
) -> list[str]:
    """Ask the LLM which tools a new child session needs before creating it."""
    task_text = " ".join(str(task or "").split()).strip()
    if not task_text:
        return []
    allowed = _available_child_tool_names(cfg)
    if not allowed:
        return []
    catalog_lines: list[str] = []
    for name in allowed:
        cls = BUILTIN_TOOL_CLASSES.get(name)
        desc = ""
        if cls is not None:
            desc = " ".join(str(getattr(cls, "description", "") or "").splitlines()[0].split())[:150]
        catalog_lines.append(f"- {name}: {desc}" if desc else f"- {name}")
    context_text = str(context or "").strip()
    user = "Task:\n" + task_text
    if context_text:
        user += "\n\nAdditional context:\n" + context_text
    user += "\n\nAVAILABLE TOOLS:\n" + "\n".join(catalog_lines)
    system = (
        "You plan which tools a background child session needs to complete one task autonomously. "
        "Choose the minimal complete set of tool names from AVAILABLE TOOLS that are genuinely "
        "required for the task (including helper tools needed to finish it). Never choose "
        "user-facing/interactive tools. Reply with ONLY a JSON array of tool names, e.g. "
        '["shell", "read_file"], or [] when no tools are needed.'
    )
    client = llm
    try:
        if client is None:
            client = create_llm(cfg)
        response = client.complete(
            [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            tools=None,
            session_id="mydive-child-tool-planner",
        )
        return _parse_tool_plan(str(getattr(response, "content", "") or ""), allowed)
    except Exception as exc:  # noqa: BLE001 - planner failure falls back to [] (child can request tools)
        if log is not None:
            try:
                log(f"[child] tool planner failed: {type(exc).__name__}: {exc}")
            except Exception:  # noqa: BLE001
                pass
        return []


@dataclass
class ChildSession:
    id: str
    name: str
    role: str
    profile_key: str
    allowed_tools: list[str]
    state: str = "idle"
    created_at: str = field(default_factory=_now_iso)
    last_used_at: str = field(default_factory=_now_iso)
    current_task: str = ""
    current_tool: str = ""
    last_task: str = ""
    last_prompt: str = ""
    last_result: str = ""
    last_error: str = ""
    task_count: int = 0
    phase: str = ""
    context_used_tokens: int = 0
    context_limit_tokens: int = 0
    context_ratio: float = 0.0
    context_percent: float = 0.0
    compaction_pending: bool = False
    compacted: bool = False
    agent: Any = None
    thread: threading.Thread | None = None
    done_event: threading.Event = field(default_factory=threading.Event)
    cancel_requested: bool = False
    pending_parent_messages: list[str] = field(default_factory=list)
    pending_tasks: deque[_ChildTask] = field(default_factory=deque)
    current_task_spec: _ChildTask | None = None
    active_resources: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        self.done_event.set()

    def to_metadata(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "role": self.role,
            "profile_key": self.profile_key,
            "allowed_tools": list(self.allowed_tools),
            "created_at": self.created_at,
            "last_used_at": self.last_used_at,
            "last_task": self.last_task,
            "last_prompt": self.last_prompt,
            "last_result": self.last_result,
            "last_error": self.last_error,
            "task_count": int(self.task_count),
            "phase": self.phase,
            "context": {
                "used_tokens": int(self.context_used_tokens),
                "limit_tokens": int(self.context_limit_tokens),
                "ratio": float(self.context_ratio),
                "percent": float(self.context_percent),
                "compaction_pending": bool(self.compaction_pending),
                "compacted": bool(self.compacted),
            },
        }

    def info(self) -> dict[str, Any]:
        messages_count = len(getattr(self.agent, "messages", []) or []) if self.agent is not None else 0
        pending = bool(self.compaction_pending)
        compacted = bool(self.compacted)
        if self.agent is not None:
            pending = bool(getattr(self.agent, "_pending_compaction", pending))
            compacted = compacted or bool(getattr(self.agent, "_compacted_summary", ""))
        context = {
            "used_tokens": int(self.context_used_tokens),
            "limit_tokens": int(self.context_limit_tokens),
            "ratio": float(self.context_ratio),
            "percent": float(self.context_percent),
            "messages": messages_count,
            "compaction_pending": pending,
            "compacted": compacted,
        }
        return {
            "session_id": self.id,
            "id": self.id,
            "name": self.name,
            "role": self.role,
            "state": self.state,
            "running": self.state == "running",
            "allowed_tools": list(self.allowed_tools),
            "created_at": self.created_at,
            "last_used_at": self.last_used_at,
            "current_task": self.current_task,
            "current_tool": self.current_tool,
            "phase": self.phase,
            "last_task": self.last_task,
            "last_result": self.last_result,
            "last_error": self.last_error,
            "task_count": int(self.task_count),
            "messages": messages_count,
            "queue_length": len(self.pending_tasks),
            "queued": self.state == "queued",
            "used_tokens": int(self.context_used_tokens),
            "limit_tokens": int(self.context_limit_tokens),
            "context_ratio": float(self.context_ratio),
            "context_percent": float(self.context_percent),
            "compaction_pending": pending,
            "compacted": compacted,
            "context": context,
        }


class ChildSessionManager:
    """Owns reusable child worker sessions and their background runs."""

    def __init__(
        self,
        cfg: Config,
        *,
        overlay: Any = None,
        on_report: Callable[[str, dict[str, Any]], None] | None = None,
        on_log: Callable[[str], None] | None = None,
        on_state_changed: Callable[[], None] | None = None,
        state_path: str | Path | None = None,
        mcp_manager: Any = None,
    ):
        self.cfg = cfg
        self.root = cfg.root
        self.overlay = overlay
        self.mcp_manager = mcp_manager
        self.on_report = on_report
        self.on_log = on_log
        self.on_state_changed = on_state_changed
        self._lock = threading.RLock()
        self._resource_cond = threading.Condition(self._lock)
        self._sessions: dict[str, ChildSession] = {}
        self._closed = False
        self._state_path = cfg.resolve_path(state_path or ".mydive/child_sessions.json")
        self._sessions_dir = cfg.resolve_path(".mydive/child_sessions")
        self._logs_dir = cfg.resolve_path("logs/child_sessions")
        self._session_logs: dict[str, deque[str]] = {}
        self._session_log_counts: dict[str, int] = {}
        self._parent_requests: dict[str, _ParentRequest] = {}
        self._parent_request_seq = 0
        self._active_resource_owners: dict[str, str] = {}
        self._running_session_ids: set[str] = set()
        self._log_lock = threading.RLock()
        self._metadata_lock = threading.Lock()
        self._load_metadata()

    # --- metadata ------------------------------------------------------
    def _load_metadata(self) -> None:
        if not self._state_path.is_file():
            return
        try:
            data = json.loads(self._state_path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            return
        entries = data.get("sessions", []) if isinstance(data, dict) else []
        if not isinstance(entries, list):
            return
        for raw in entries:
            if not isinstance(raw, dict):
                continue
            sid = str(raw.get("id") or "").strip()
            if not sid or sid in self._sessions:
                continue
            tools = _normalize_tools(raw.get("allowed_tools", []))
            role = str(raw.get("role") or "").strip()
            profile_key = str(raw.get("profile_key") or "").strip() or self._make_profile_key(role, tools)
            ctx = raw.get("context") if isinstance(raw.get("context"), dict) else {}
            session = ChildSession(
                id=sid,
                name=str(raw.get("name") or sid),
                role=role,
                profile_key=profile_key,
                allowed_tools=tools,
                created_at=str(raw.get("created_at") or _now_iso()),
                last_used_at=str(raw.get("last_used_at") or _now_iso()),
                last_task=str(raw.get("last_task") or ""),
                last_prompt=str(raw.get("last_prompt") or raw.get("last_task") or ""),
                last_result=str(raw.get("last_result") or ""),
                last_error=str(raw.get("last_error") or ""),
                task_count=int(raw.get("task_count") or 0),
                phase=str(raw.get("phase") or ""),
                context_used_tokens=int(ctx.get("used_tokens") or 0),
                context_limit_tokens=int(ctx.get("limit_tokens") or 0),
                context_ratio=float(ctx.get("ratio") or 0.0),
                context_percent=float(ctx.get("percent") or 0.0),
                compaction_pending=bool(ctx.get("compaction_pending", False)),
                compacted=bool(ctx.get("compacted", False)),
            )
            self._sessions[sid] = session

    def _save_metadata(self) -> None:
        with self._lock:
            payload = {
                "version": 1,
                "saved_at": _now_iso(),
                "sessions": [
                    session.to_metadata()
                    for session in sorted(self._sessions.values(), key=lambda s: s.id)
                ],
            }
        try:
            with self._metadata_lock:
                self._state_path.parent.mkdir(parents=True, exist_ok=True)
                tmp = self._state_path.with_name(self._state_path.name + ".tmp")
                tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
                tmp.replace(self._state_path)
        except Exception:  # noqa: BLE001
            pass

    # --- helpers -------------------------------------------------------
    def log(self, message: str) -> None:
        if self.on_log is not None:
            try:
                self.on_log(message)
            except Exception:  # noqa: BLE001
                pass

    # --- per-child logs ------------------------------------------------
    def _session_log_path(self, session_id: str) -> Path:
        return self._logs_dir / f"{session_id}.log"

    def _ensure_log_count_locked(self, sid: str, path: Path) -> int:
        count = self._session_log_counts.get(sid)
        if count is not None:
            return count
        existing = tail_lines(path, CHILD_LOG_MAX_LINES + 1)
        if len(existing) > CHILD_LOG_MAX_LINES:
            count = len(trim_log_file(path, CHILD_LOG_MAX_LINES))
        else:
            count = len(existing)
        self._session_log_counts[sid] = count
        return count

    def _add_session_log(
        self,
        session_id: str,
        message: str,
        *,
        mirror_global: bool = False,
    ) -> None:
        """Append a timestamped line to one child session's own journal log."""
        sid = str(session_id or "").strip()
        text = str(message or "").rstrip()
        if not sid or not text:
            return
        stamp = datetime.now().strftime("%H:%M:%S")
        path = self._session_log_path(sid)
        with self._log_lock:
            buf = self._session_logs.get(sid)
            if buf is None:
                buf = deque(maxlen=CHILD_LOG_MAX_LINES)
                self._session_logs[sid] = buf
            count = self._ensure_log_count_locked(sid, path)
            for raw_line in text.splitlines():
                line = raw_line.rstrip()
                if not line.strip():
                    continue
                stamped = f"{stamp} {line}"
                buf.append(stamped)
                try:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    with path.open("a", encoding="utf-8") as fh:
                        fh.write(stamped + "\n")
                    count += 1
                    if count > CHILD_LOG_MAX_LINES:
                        kept = trim_log_file(path, CHILD_LOG_MAX_LINES)
                        count = len(kept)
                        buf.clear()
                        buf.extend(kept[-CHILD_LOG_MAX_LINES:])
                except OSError:
                    pass
            self._session_log_counts[sid] = count
        if mirror_global:
            self.log(f"[{sid}] {text}")

    def get_session_log(self, session_id: str) -> list[str]:
        """Return the timestamped log lines recorded for one child session only."""
        sid = str(session_id or "").strip()
        if not sid:
            return []
        with self._log_lock:
            buf = self._session_logs.get(sid)
            if buf is None:
                lines: list[str] = []
                path = self._session_log_path(sid)
                if path.is_file():
                    try:
                        existing = tail_lines(path, CHILD_LOG_MAX_LINES + 1)
                        if len(existing) > CHILD_LOG_MAX_LINES:
                            lines = trim_log_file(path, CHILD_LOG_MAX_LINES)
                        else:
                            lines = existing[-CHILD_LOG_MAX_LINES:]
                    except OSError:
                        lines = []
                buf = deque(lines, maxlen=CHILD_LOG_MAX_LINES)
                self._session_logs[sid] = buf
                self._session_log_counts[sid] = len(lines)
            return list(buf)

    def clear_session_log(self, session_id: str) -> None:
        sid = str(session_id or "").strip()
        if not sid:
            return
        with self._log_lock:
            buf = self._session_logs.get(sid)
            if buf is not None:
                buf.clear()
            self._session_log_counts[sid] = 0
            try:
                self._session_log_path(sid).write_text("", encoding="utf-8")
            except OSError:
                pass

    def _forget_session_log(self, session_id: str, *, remove_file: bool = True) -> None:
        sid = str(session_id or "").strip()
        if not sid:
            return
        with self._log_lock:
            self._session_logs.pop(sid, None)
            self._session_log_counts.pop(sid, None)
            if remove_file:
                try:
                    self._session_log_path(sid).unlink(missing_ok=True)
                except OSError:
                    pass

    def _emit_state_changed(self) -> None:
        if self.on_state_changed is not None:
            try:
                self.on_state_changed()
            except Exception:  # noqa: BLE001
                pass

    @staticmethod
    def _make_profile_key(role: str, tools: list[str]) -> str:
        role_norm = " ".join(str(role or "").split()).strip().lower()
        tool_key = ",".join(sorted(tools))
        if role_norm:
            return f"role:{role_norm}|tools:{tool_key}"
        return f"tools:{tool_key}"

    def _next_id(self) -> str:
        existing = set(self._sessions)
        index = 1
        while f"child-{index}" in existing:
            index += 1
        return f"child-{index}"

    def _validate_tools(self, tools: list[str]) -> None:
        if not tools:
            return
        disabled = {str(x).lower() for x in (self.cfg.get("tools.disabled", []) or [])}
        forbidden = sorted(set(tools) & FORBIDDEN_CHILD_TOOLS)
        if forbidden:
            raise ValueError(
                "child sessions cannot use interactive/user-facing tools: " + ", ".join(forbidden)
            )
        unknown = [
            name
            for name in tools
            if name not in BUILTIN_TOOL_CLASSES and name not in CHILD_ALLOWED_IMPLICIT_TOOLS
        ]
        if unknown:
            raise ValueError(
                "unknown tool(s) for child session: "
                + ", ".join(unknown)
                + "; available: "
                + ", ".join(sorted(BUILTIN_TOOL_CLASSES))
            )
        disabled_used = [name for name in tools if name in disabled]
        if disabled_used:
            raise ValueError("tool(s) disabled in settings: " + ", ".join(disabled_used))

    def _build_agent(self, session: ChildSession) -> Agent:
        cfg = self.cfg
        llm = create_llm(cfg)
        only = {
            name
            for name in session.allowed_tools
            if name not in FORBIDDEN_CHILD_TOOLS and name not in CHILD_ALLOWED_IMPLICIT_TOOLS
        }
        def confirm_child(reason: str) -> bool:
            return self._confirm_child_action(session, reason)

        registry = build_default_registry(
            cfg,
            overlay=self.overlay,
            only=only,
            mcp_manager=self.mcp_manager,
            confirm=confirm_child,
        )
        registry.register(
            ParentSessionTool({"_manager": self, "_session_id": session.id})
        )
        context_limit = int(cfg.get("llm.context_window_tokens", 250000))
        compact_ratio = float(cfg.get("llm.compact_at_ratio", 0.9))
        compact_keep = int(cfg.get("llm.compact_keep_turns", 2))

        def on_progress(info: dict[str, Any]) -> None:
            phase_name = str(info.get("phase") or "thinking").strip() or "thinking"
            tool = str(info.get("tool") or "").strip()
            with self._lock:
                session.phase = "tool" if tool else ("thinking" if phase_name == "thinking" else phase_name)
                if tool:
                    session.current_tool = tool
                elif phase_name != "tool":
                    session.current_tool = ""
            self._emit_state_changed()

        def on_tool_call(call: Any) -> None:
            name = str(getattr(call, "name", "") or "")
            arguments = getattr(call, "arguments", {}) or {}
            with self._lock:
                session.current_tool = name
                session.phase = "tool"
            self.log(f"[{session.id}] tool {name}")
            self._add_session_log(
                session.id,
                f"[tool] {name} {repr(arguments)[:300]}",
            )
            self._emit_state_changed()

        def on_tool_result(call: Any, result: Any) -> None:
            name = str(getattr(call, "name", "tool") or "tool")
            with self._lock:
                session.current_tool = ""
                session.phase = "thinking"
            note = "error" if getattr(result, "is_error", False) else "ok"
            self.log(f"[{session.id}] {name} -> {note}")
            preview = str(getattr(result, "text", "") or "").replace("\n", " | ")[:300]
            self._add_session_log(
                session.id,
                f"[{note}] {name}: {preview}" if preview else f"[{note}] {name}",
            )
            self._emit_state_changed()

        def on_context(info: dict[str, Any]) -> None:
            used = int(info.get("used_tokens", 0) or 0)
            limit = int(info.get("limit_tokens", context_limit) or context_limit)
            ratio = float(info.get("ratio", 0.0) or 0.0)
            percent = info.get("percent")
            if percent is None:
                percent = round(max(0.0, min(ratio, 1.0)) * 100.0, 1)
            pending = bool(info.get("compaction_pending", False))
            with self._lock:
                changed = (
                    used != session.context_used_tokens
                    or limit != session.context_limit_tokens
                    or abs(ratio - session.context_ratio) > 1e-9
                    or pending != session.compaction_pending
                )
                session.context_used_tokens = used
                session.context_limit_tokens = limit
                session.context_ratio = ratio
                session.context_percent = float(percent)
                session.compaction_pending = pending
            if changed:
                self._add_session_log(
                    session.id,
                    f"[context] {float(percent):.1f}% ({used}/{limit} tokens)",
                )
            self._emit_state_changed()

        def on_compaction(message: str) -> None:
            with self._lock:
                session.compacted = True
                session.compaction_pending = False
            self._add_session_log(session.id, f"[context] {message}")
            self._save_metadata()
            self._emit_state_changed()

        paths = resolve_store_paths(cfg)
        memory_store = MemoryStore(paths["memory"])
        skill_store = SkillStore(paths["skills"])
        pages_dir = cfg.resolve_path(
            str(cfg.get("memory.pages_dir", DEFAULT_PAGES_DIR) or DEFAULT_PAGES_DIR)
        )
        pages_store = MemoryPageStore(pages_dir, memory_store=memory_store)
        system_prompt = (
            default_system_prompt(images_enabled=bool(cfg.get("images.enabled", False)))
            + "\n"
            + CHILD_SYSTEM_PROMPT
        )
        session_file = self._sessions_dir / f"{session.id}.json"
        with self._lock:
            if session.context_limit_tokens <= 0:
                session.context_limit_tokens = context_limit
        return Agent(
            llm,
            registry,
            max_steps=int(cfg.get("llm.max_steps", 200)),
            system_prompt=system_prompt,
            confirm=confirm_child,
            on_tool_call=on_tool_call,
            on_tool_result=on_tool_result,
            on_progress=on_progress,
            on_context=on_context,
            on_compaction=on_compaction,
            memory_store=memory_store,
            skill_store=skill_store,
            pages_store=pages_store,
            auto_learn_skills=False,
            context_window_tokens=context_limit,
            compact_at_ratio=compact_ratio,
            compact_keep_turns=compact_keep,
            session_path=session_file,
        )

    def _format_parent_report(
        self,
        session: ChildSession,
        *,
        status: str,
        result: str,
        error: str = "",
    ) -> str:
        lines = [
            "[Child session report]",
            f"Session: {session.name} ({session.id}); role: {session.role or 'general'}",
            f"Task: {session.last_task}",
            f"Status: {status}",
        ]
        if result:
            lines.append(f"Result:\n{result}")
        if error:
            lines.append(f"Error: {error}")
        lines.append(
            "Decide whether the user needs a spoken reply. If this result adds nothing new, duplicates an "
            "answer or announcement already spoken, or no user-facing voice output is needed, finish with an "
            "empty string (no text at all; never write words like 'пусто' or 'empty') so nothing is voiced. "
            "If you already told the user about this child task's progress/result earlier, do NOT repeat it "
            "in different words: finish with an empty string instead. Otherwise briefly inform the user "
            "about the outcome in their language without repeating the task, and never start a second "
            "narration while another speech is active."
        )
        return "\n".join(lines)

    def _deliver_report(self, session: ChildSession, text: str, final_state: str = "") -> None:
        lines = text.splitlines()
        preview = lines[3][:160] if len(lines) > 3 else text[:160]
        self.log(f"[{session.id}] report: {preview}")
        self._add_session_log(session.id, f"[report] {preview}")
        if self.on_report is not None:
            try:
                info = session.info()
                if final_state:
                    info["state"] = final_state
                    info["running"] = final_state == "running"
                info["kind"] = "report"
                self.on_report(text, info)
            except Exception as exc:  # noqa: BLE001
                self.log(f"[{session.id}] report callback failed: {type(exc).__name__}: {exc}")
        else:
            print(f"[child] {text}", flush=True)

    # --- two-way parent <-> child communication ------------------------
    def _next_parent_request_id_locked(self) -> str:
        self._parent_request_seq += 1
        return f"parent-req-{self._parent_request_seq}"

    def _cancel_parent_requests_locked(self, session_id: str | None = None) -> None:
        for request in list(self._parent_requests.values()):
            if session_id is not None and request.session_id != session_id:
                continue
            if not request.answered:
                request.cancelled = True
            request.event.set()

    def _format_parent_question(
        self,
        session: ChildSession,
        request: _ParentRequest,
        timeout_s: float,
    ) -> str:
        if request.kind == "tool_request":
            header = "[Child session tool request]"
            allowed_tools = ", ".join(session.allowed_tools) or "none"
            instruction = (
                "The child is blocked waiting for your decision on adding a tool. Decide from the "
                "delegated task and the child's justification: grant it when the tool is genuinely "
                "required to complete this task (including a tool you forgot to allocate or a "
                "necessary helper), deny it when the request is unnecessary or the child is drifting "
                "off the assigned task. To allow, call child_sessions action=\"grant_tool\" "
                f"request_id=\"{request.id}\" (or session_id=\"{session.id}\"); to refuse, call "
                f"action=\"deny_tool\" request_id=\"{request.id}\" reason=\"...\". Do not finish your "
                "turn without deciding."
            )
            lines = [
                header,
                f"Session: {session.name} ({session.id}); role: {session.role or 'general'}",
                f"Request: {request.id}",
                f"Task: {session.current_task or session.last_task}",
                f"Allowed tools: {allowed_tools}",
                f"Requested tool: {request.requested_tool}",
                f"Child's justification:\n{request.message}",
                instruction,
                f"The child waits up to {int(timeout_s)}s; if it times out, it continues without your reply.",
            ]
            return "\n".join(lines)
        if request.kind == "confirmation_request":
            header = "[Child session confirmation request]"
            instruction = (
                "The child is blocked waiting for your confirmation decision. Reply using "
                f"child_sessions action=\"reply\" request_id=\"{request.id}\" "
                f"(or session_id=\"{session.id}\") with message starting with yes/да to allow or "
                "no/нет to refuse. If user confirmation is needed, ask the user with ask_user first, "
                "then send their answer. Do not finish your turn without replying via child_sessions."
            )
        else:
            header = "[Child session question]"
            instruction = (
                "The child is blocked waiting for your answer. Reply using "
                f"child_sessions action=\"reply\" request_id=\"{request.id}\" "
                f"(or session_id=\"{session.id}\") with message=\"...\". If the answer requires user "
                "input/confirmation, ask the user with ask_user first, then reply to the child. "
                "Do not finish your turn without replying via child_sessions."
            )
        lines = [
            header,
            f"Session: {session.name} ({session.id}); role: {session.role or 'general'}",
            f"Request: {request.id}",
            f"Task: {session.current_task or session.last_task}",
            f"From child:\n{request.message}",
            instruction,
            f"The child waits up to {int(timeout_s)}s; if it times out, it continues without your reply.",
        ]
        return "\n".join(lines)

    def _format_parent_update(self, session: ChildSession, message: str) -> str:
        lines = [
            "[Child session message]",
            f"Session: {session.name} ({session.id}); role: {session.role or 'general'}",
            f"Task: {session.current_task or session.last_task}",
            f"From child:\n{message}",
            (
                "The child sent this update without waiting for a reply. If it needs new instructions "
                f"or an answer, send them with child_sessions action=\"send\" session_id=\"{session.id}\" "
                "message=\"...\". If no user-facing update is needed, do not voice anything (use `silent` "
                "or finish with an empty answer). If you do voice an update, never repeat the same "
                "information in different words when the child's final report arrives."
            ),
        ]
        return "\n".join(lines)

    def _deliver_parent_event(
        self,
        session: ChildSession,
        text: str,
        *,
        kind: str,
        request_id: str = "",
    ) -> None:
        preview = " ".join(text.split())[:200]
        self.log(f"[{session.id}] {kind}: {preview}")
        if kind == "message":
            self._add_session_log(session.id, f"[parent] sent message to parent")
        else:
            self._add_session_log(session.id, f"[parent] {kind} ({request_id})")
        if self.on_report is not None:
            try:
                info = session.info()
                info["kind"] = kind
                if request_id:
                    info["request_id"] = request_id
                self.on_report(text, info)
            except Exception as exc:  # noqa: BLE001
                self.log(f"[{session.id}] parent event callback failed: {type(exc).__name__}: {exc}")
        else:
            print(f"[child] {text}", flush=True)

    def request_parent(
        self,
        session_id: str,
        message: str,
        *,
        kind: str = "question",
        timeout_s: float = DEFAULT_PARENT_REQUEST_TIMEOUT_S,
        cancel_event: threading.Event | None = None,
        requested_tool: str = "",
    ) -> dict[str, Any]:
        """Send a question/confirmation/tool request to the parent session and wait for its reply."""
        sid = str(session_id or "").strip()
        text = str(message or "").strip()
        if not sid:
            raise ValueError("session_id is required")
        if not text:
            raise ValueError("message must not be empty")
        timeout = max(1.0, float(timeout_s))
        with self._lock:
            if self._closed:
                return {"status": "cancelled", "request_id": "", "session_id": sid, "reply": ""}
            session = self._sessions.get(sid)
            if session is None:
                raise ValueError(f"child session '{sid}' not found")
            request = _ParentRequest(
                id=self._next_parent_request_id_locked(),
                session_id=sid,
                kind=str(kind or "question"),
                message=text,
                requested_tool=str(requested_tool or "").strip().lower(),
            )
            self._parent_requests[request.id] = request
        try:
            event_text = self._format_parent_question(session, request, timeout)
            self._deliver_parent_event(
                session,
                event_text,
                kind=request.kind,
                request_id=request.id,
            )
            status = "timeout"
            while True:
                if cancel_event is not None and cancel_event.is_set():
                    status = "cancelled"
                    break
                remaining = timeout - (time.monotonic() - request.created_at)
                if remaining <= 0:
                    status = "timeout"
                    break
                if request.event.wait(min(0.05, remaining)):
                    with self._lock:
                        if request.answered:
                            status = "replied"
                        elif request.cancelled:
                            status = "cancelled"
                        else:
                            status = "timeout"
                    break
        finally:
            with self._lock:
                self._parent_requests.pop(request.id, None)
        reply = request.reply if status == "replied" else ""
        granted = bool(request.granted) if status == "replied" and request.kind == "tool_request" else False
        if status == "replied":
            self._add_session_log(sid, f"[parent] reply ({request.id}): {reply[:500]}")
        elif status == "timeout":
            self._add_session_log(
                sid, f"[parent] request {request.id} timed out after {int(timeout)}s"
            )
        elif status == "cancelled":
            self._add_session_log(sid, f"[parent] request {request.id} cancelled")
        if status == "replied" and request.kind == "tool_request":
            if granted:
                activated = self._activate_granted_tool(
                    sid, request.requested_tool, cancel_event=cancel_event
                )
                if not activated:
                    status = "cancelled"
                    granted = False
            else:
                self._add_session_log(
                    sid, f"[parent] tool request denied: {request.requested_tool}"
                )
        result: dict[str, Any] = {
            "status": status,
            "request_id": request.id,
            "session_id": sid,
            "reply": reply,
        }
        if request.requested_tool:
            result["tool"] = request.requested_tool
            result["granted"] = bool(granted and status == "replied")
        return result

    # --- dynamic tool requests -----------------------------------------
    def _validate_grantable_tool(self, tool: str) -> str:
        name = str(tool or "").strip().lower()
        if not name:
            raise ValueError("tool name must not be empty")
        if name in FORBIDDEN_CHILD_TOOLS or name in CHILD_ALLOWED_IMPLICIT_TOOLS or name == "child_sessions":
            raise ValueError(f"tool '{name}' cannot be allocated to child sessions")
        if name not in BUILTIN_TOOL_CLASSES:
            raise ValueError(
                f"unknown tool '{name}'; available: {', '.join(sorted(BUILTIN_TOOL_CLASSES))}"
            )
        disabled = {str(x).lower() for x in (self.cfg.get("tools.disabled", []) or [])}
        if name in disabled:
            raise ValueError(f"tool '{name}' is disabled in settings")
        if name == "imagegen" and not bool(self.cfg.get("images.enabled", False)):
            raise ValueError("tool 'imagegen' is disabled in settings (images.enabled=false)")
        return name

    @staticmethod
    def _tool_resource_key(tool_name: str) -> str:
        group = CHILD_RESOURCE_GROUPS.get(str(tool_name or "").strip().lower())
        return f"resource:{group}" if group else ""

    def request_tool(
        self,
        session_id: str,
        tool: str,
        reason: str,
        *,
        timeout_s: float = DEFAULT_PARENT_REQUEST_TIMEOUT_S,
        cancel_event: threading.Event | None = None,
    ) -> dict[str, Any]:
        """Ask the parent session to grant an extra tool to this child, with justification."""
        sid = str(session_id or "").strip()
        if not sid:
            raise ValueError("session_id is required")
        name = self._validate_grantable_tool(tool)
        text = str(reason or "").strip()
        if not text:
            raise ValueError("reason is required for request_tool")
        with self._lock:
            session = self._sessions.get(sid)
            if session is None:
                raise ValueError(f"child session '{sid}' not found")
            if name in session.allowed_tools:
                return {
                    "status": "already_allowed",
                    "request_id": "",
                    "session_id": sid,
                    "reply": "",
                    "tool": name,
                    "granted": True,
                }
        return self.request_parent(
            sid,
            text,
            kind="tool_request",
            timeout_s=timeout_s,
            cancel_event=cancel_event,
            requested_tool=name,
        )

    def _find_tool_request_locked(
        self, session_id: str = "", request_id: str = ""
    ) -> _ParentRequest:
        rid = str(request_id or "").strip()
        sid = str(session_id or "").strip()
        if rid:
            request = self._parent_requests.get(rid)
            if (
                request is None
                or request.kind != "tool_request"
                or request.answered
                or request.cancelled
            ):
                raise ValueError(f"pending tool request '{rid}' not found or already answered")
            if sid and sid != request.session_id:
                raise ValueError("session_id does not match request_id")
            return request
        if not sid:
            raise ValueError("request_id or session_id is required for a tool request decision")
        candidates = [
            request
            for request in self._parent_requests.values()
            if request.session_id == sid
            and request.kind == "tool_request"
            and not request.answered
            and not request.cancelled
        ]
        if not candidates:
            raise ValueError(f"no pending tool request for child session '{sid}'")
        return max(candidates, key=lambda item: item.created_at)

    def grant_tool(
        self,
        *,
        session_id: str = "",
        request_id: str = "",
        tool: str = "",
    ) -> dict[str, Any]:
        """Grant a child's pending tool request (optionally validating the expected tool name)."""
        requested = str(tool or "").strip().lower()
        with self._lock:
            if self._closed:
                raise RuntimeError("child session manager is closed")
            request = self._find_tool_request_locked(session_id, request_id)
            if requested and requested != request.requested_tool:
                raise ValueError(
                    f"request {request.id} asks for tool '{request.requested_tool}', not '{requested}'"
                )
            tool_name = self._validate_grantable_tool(request.requested_tool)
            session = self._sessions.get(request.session_id)
            if session is None:
                raise ValueError(f"child session '{request.session_id}' not found")
            request.granted = True
            request.reply = "granted"
            request.answered = True
            request.event.set()
            self.log(f"[{request.session_id}] tool request {request.id} granted: {tool_name}")
            self._add_session_log(
                request.session_id,
                f"[parent] grant_tool {tool_name} ({request.id})",
            )
            return {
                "granted": True,
                "status": "granted",
                "tool": tool_name,
                "session_id": request.session_id,
                "request_id": request.id,
                "mode": "reply",
            }

    def deny_tool(
        self,
        *,
        session_id: str = "",
        request_id: str = "",
        reason: str = "",
    ) -> dict[str, Any]:
        """Deny a child's pending tool request."""
        reason_text = str(reason or "").strip() or "denied"
        with self._lock:
            request = self._find_tool_request_locked(session_id, request_id)
            request.granted = False
            request.reply = reason_text
            request.answered = True
            request.event.set()
            self.log(
                f"[{request.session_id}] tool request {request.id} denied: "
                f"{request.requested_tool} ({reason_text[:120]})"
            )
            self._add_session_log(
                request.session_id,
                f"[parent] deny_tool {request.requested_tool} ({request.id}): {reason_text[:200]}",
            )
            return {
                "granted": False,
                "status": "denied",
                "tool": request.requested_tool,
                "session_id": request.session_id,
                "request_id": request.id,
                "reason": reason_text,
                "mode": "reply",
            }

    def _activate_granted_tool(
        self,
        session_id: str,
        tool_name: str,
        *,
        cancel_event: threading.Event | None = None,
    ) -> bool:
        """Add a granted tool to the child session, waiting for any exclusive resource group."""
        name = self._validate_grantable_tool(tool_name)
        resource_key = self._tool_resource_key(name)
        with self._resource_cond:
            while True:
                if self._closed:
                    return False
                if cancel_event is not None and cancel_event.is_set():
                    return False
                session = self._sessions.get(session_id)
                if session is None:
                    return False
                if resource_key:
                    owner = self._active_resource_owners.get(resource_key)
                    if owner not in (None, session_id):
                        self._resource_cond.wait(0.1)
                        continue
                    self._active_resource_owners[resource_key] = session_id
                    if resource_key not in session.active_resources:
                        session.active_resources = tuple(
                            sorted(set(session.active_resources) | {resource_key})
                        )
                if name not in session.allowed_tools:
                    session.allowed_tools.append(name)
                agent = session.agent
                break
        try:
            if agent is not None and agent.registry.get(name) is None:
                tool_registry = build_default_registry(
                    self.cfg,
                    overlay=self.overlay,
                    only={name},
                    mcp_manager=self.mcp_manager,
                    confirm=lambda reason: self._confirm_child_action(session, reason),
                )
                tool = tool_registry.get(name)
                if tool is None:
                    raise RuntimeError(f"tool '{name}' is not available in this configuration")
                agent.registry.register(tool)
        except Exception:
            with self._resource_cond:
                current = self._sessions.get(session_id)
                if current is not None:
                    if current.agent is None or current.agent.registry.get(name) is None:
                        if name in current.allowed_tools:
                            current.allowed_tools.remove(name)
                    if resource_key and self._active_resource_owners.get(resource_key) == session_id:
                        self._active_resource_owners.pop(resource_key, None)
                        current.active_resources = tuple(
                            key for key in current.active_resources if key != resource_key
                        )
                    self._resource_cond.notify_all()
            raise
        self._save_metadata()
        self._add_session_log(session_id, f"[session] tool granted: {name}")
        self._emit_state_changed()
        return True

    def notify_parent(self, session_id: str, message: str) -> dict[str, Any]:
        """Send a non-blocking update/message from a child session to the parent session."""
        sid = str(session_id or "").strip()
        text = str(message or "").strip()
        if not sid:
            raise ValueError("session_id is required")
        if not text:
            raise ValueError("message must not be empty")
        with self._lock:
            session = self._sessions.get(sid)
        if session is None:
            raise ValueError(f"child session '{sid}' not found")
        self._deliver_parent_event(
            session,
            self._format_parent_update(session, text),
            kind="message",
        )
        return {"status": "sent", "session_id": sid}

    def send_to_child(
        self,
        *,
        session_id: str = "",
        request_id: str = "",
        message: str = "",
        interrupt: bool = False,
    ) -> dict[str, Any]:
        """Answer a waiting parent request or send a message from the parent to a child session."""
        sid = str(session_id or "").strip()
        rid = str(request_id or "").strip()
        text = str(message or "").strip()
        if not text:
            raise ValueError("message must not be empty")
        if not sid and not rid:
            raise ValueError("session_id or request_id is required")
        fulfilled: _ParentRequest | None = None
        mode = ""
        state = ""
        woken = False
        queued_wake = False
        with self._lock:
            request: _ParentRequest | None = None
            if rid:
                request = self._parent_requests.get(rid)
                if request is None or request.answered or request.cancelled:
                    raise ValueError(f"parent request '{rid}' not found or already answered")
                if sid and sid != request.session_id:
                    raise ValueError("session_id does not match request_id")
                sid = request.session_id
            else:
                session = self._sessions.get(sid)
                if session is None:
                    raise ValueError(f"child session '{sid}' not found")
                candidates = [
                    pending
                    for pending in self._parent_requests.values()
                    if pending.session_id == sid and not pending.answered and not pending.cancelled
                ]
                if candidates:
                    request = max(candidates, key=lambda item: item.created_at)
            if request is not None:
                session = self._sessions.get(request.session_id)
                if session is None:
                    raise ValueError(f"child session '{request.session_id}' not found")
                request.reply = text
                if request.kind == "tool_request":
                    request.granted = bool(_reply_confirms(text))
                request.answered = True
                request.event.set()
                fulfilled = request
            else:
                session = self._sessions.get(sid)
                if session is None:
                    raise ValueError(f"child session '{sid}' not found")
                active = (
                    session.thread is not None
                    or session.state in {"running", "queued"}
                    or bool(session.pending_tasks)
                    or session.current_task_spec is not None
                )
                if active:
                    agent = session.agent
                    if agent is not None and hasattr(agent, "inject_external_message"):
                        agent.inject_external_message(
                            text, source="parent", interrupt=bool(interrupt)
                        )
                        mode = "delivered"
                    else:
                        session.pending_parent_messages.append(text)
                        mode = "queued"
                else:
                    if self._closed:
                        raise RuntimeError("child session manager is closed")
                    # Sending to an idle/restored session wakes it with the message
                    # as a new task (keeping its previous conversation history).
                    session.cancel_requested = False
                    task = _ChildTask(
                        task_text=text,
                        prompt=(
                            "Message from the main (parent) session. Act on this message "
                            "(use your earlier conversation history when relevant) and "
                            "reply with a concise report for the parent:\n"
                            + text
                        ),
                        notify_parent=True,
                    )
                    queued_wake = self._enqueue_task_locked(session, task)
                    woken = True
                    mode = "woken"
                state = session.state
        if fulfilled is not None:
            self._add_session_log(
                fulfilled.session_id,
                f"[parent] reply ({fulfilled.id}): {text[:500]}",
            )
            self.log(f"[{fulfilled.session_id}] reply sent to parent request {fulfilled.id}")
            return {
                "delivered": True,
                "session_id": fulfilled.session_id,
                "request_id": fulfilled.id,
                "mode": "reply",
            }
        self._add_session_log(sid, f"[parent] message: {text[:500]}")
        if woken:
            self._add_session_log(sid, f"[session] woken by parent message: {text[:500]}")
            self._save_metadata()
            self._emit_state_changed()
        self.log(f"[{sid}] parent message {mode}")
        result: dict[str, Any] = {
            "delivered": True,
            "session_id": sid,
            "mode": mode,
            "state": state,
        }
        if woken:
            result["woken"] = True
            result["queued"] = bool(queued_wake)
        return result

    def _confirm_child_action(self, session: ChildSession, reason: str) -> bool:
        timeout = float(
            self.cfg.get("child_sessions.confirm_timeout_s", DEFAULT_PARENT_REQUEST_TIMEOUT_S)
            or DEFAULT_PARENT_REQUEST_TIMEOUT_S
        )
        result = self.request_parent(
            session.id,
            (
                f"Confirmation required before proceeding: {reason}\n"
                "Reply with yes/да to allow this action or no/нет to refuse it."
            ),
            kind="confirmation_request",
            timeout_s=timeout,
        )
        if result.get("status") != "replied":
            return False
        return _reply_confirms(str(result.get("reply") or ""))

    # --- scheduling / worker lifecycle ---------------------------------
    def _session_resource_keys(self, session: ChildSession) -> tuple[str, ...]:
        keys = {f"profile:{session.profile_key}"}
        for tool in session.allowed_tools:
            group = CHILD_RESOURCE_GROUPS.get(str(tool).strip().lower())
            if group:
                keys.add(f"resource:{group}")
        return tuple(sorted(keys))

    def _max_concurrent_children(self) -> int:
        try:
            value = int(
                self.cfg.get("child_sessions.max_concurrent", DEFAULT_MAX_CONCURRENT_CHILDREN)
                or DEFAULT_MAX_CONCURRENT_CHILDREN
            )
        except (TypeError, ValueError):
            value = DEFAULT_MAX_CONCURRENT_CHILDREN
        return max(1, value)

    def _can_start_session_locked(self, session: ChildSession) -> bool:
        if self._closed or session.thread is not None:
            return False
        if session.cancel_requested:
            return False
        if not session.pending_tasks and session.current_task_spec is None:
            return False
        if len(self._running_session_ids) >= self._max_concurrent_children():
            return False
        for key in self._session_resource_keys(session):
            owner = self._active_resource_owners.get(key)
            if owner is not None and owner != session.id:
                return False
        return True

    def _start_session_locked(self, session: ChildSession) -> None:
        keys = self._session_resource_keys(session)
        for key in keys:
            self._active_resource_owners[key] = session.id
        session.active_resources = keys
        self._running_session_ids.add(session.id)
        session.state = "running"
        if session.current_task_spec is None and session.pending_tasks:
            session.current_task_spec = session.pending_tasks.popleft()
            if not session.current_task:
                session.current_task = session.current_task_spec.task_text
        thread = threading.Thread(
            target=self._session_worker_loop,
            args=(session.id,),
            daemon=True,
            name=f"mydive-child-{session.id}",
        )
        session.thread = thread
        thread.start()

    def _release_session_resources_locked(self, session_id: str) -> None:
        self._running_session_ids.discard(session_id)
        session = self._sessions.get(session_id)
        if session is not None:
            for key in session.active_resources:
                if self._active_resource_owners.get(key) == session_id:
                    self._active_resource_owners.pop(key, None)
            session.active_resources = ()
        for key, owner in list(self._active_resource_owners.items()):
            if owner == session_id:
                self._active_resource_owners.pop(key, None)
        self._resource_cond.notify_all()

    def _schedule_pending_locked(self) -> None:
        if self._closed:
            return
        for session in list(self._sessions.values()):
            if session.thread is not None or session.cancel_requested:
                continue
            if not session.pending_tasks and session.current_task_spec is None:
                continue
            if self._can_start_session_locked(session):
                self._start_session_locked(session)
            elif session.state != "queued":
                session.state = "queued"
                if session.pending_tasks and not session.current_task:
                    session.current_task = session.pending_tasks[0].task_text

    def _begin_task_locked(self, session: ChildSession, task: _ChildTask) -> None:
        session.current_task = task.task_text
        session.current_tool = ""
        session.phase = "thinking"
        session.last_task = task.task_text
        session.last_prompt = task.prompt
        session.last_result = ""
        session.last_error = ""
        session.last_used_at = _now_iso()
        session.task_count += 1
        session.done_event.clear()

    def _enqueue_task_locked(self, session: ChildSession, task: _ChildTask) -> bool:
        """Queue a task in the session; return True when it must wait for the running task."""
        session.last_used_at = _now_iso()
        session.done_event.clear()
        if session.thread is None:
            if session.current_task_spec is None and not session.pending_tasks:
                if self._can_start_session_locked_with_task(session, task):
                    session.current_task_spec = task
                    self._start_session_locked(session)
                    return False
            session.pending_tasks.append(task)
            if session.current_task_spec is None and self._can_start_session_locked(session):
                self._start_session_locked(session)
                return False
            session.state = "queued"
            if not session.current_task:
                session.current_task = task.task_text
            return True
        session.pending_tasks.append(task)
        return True

    def _can_start_session_locked_with_task(self, session: ChildSession, task: _ChildTask) -> bool:
        if self._closed or session.cancel_requested or session.thread is not None:
            return False
        if len(self._running_session_ids) >= self._max_concurrent_children():
            return False
        for key in self._session_resource_keys(session):
            owner = self._active_resource_owners.get(key)
            if owner is not None and owner != session.id:
                return False
        return True

    def _finalize_session_locked(self, session: ChildSession, final_state: str) -> None:
        session.phase = ""
        session.current_tool = ""
        session.current_task = ""
        session.current_task_spec = None
        session.thread = None
        session.done_event.set()
        self._release_session_resources_locked(session.id)
        # Persist before publishing the idle state so a reader that sees "idle"
        # can immediately restart the manager and still load the latest prompt/result.
        self._save_metadata()
        session.state = final_state

    def _session_worker_loop(self, session_id: str) -> None:
        session = self._sessions.get(session_id)
        if session is None:
            return
        last_final_state = "idle"
        while True:
            with self._lock:
                if self._closed or session.cancel_requested:
                    dropped = len(session.pending_tasks)
                    session.pending_tasks.clear()
                    session.current_task_spec = None
                    if dropped:
                        self._add_session_log(
                            session.id, f"[session] dropped {dropped} queued task(s)"
                        )
                    self._finalize_session_locked(session, "idle")
                    break
                if session.current_task_spec is None and session.pending_tasks:
                    session.current_task_spec = session.pending_tasks.popleft()
                task = session.current_task_spec
                if task is None:
                    self._finalize_session_locked(session, last_final_state)
                    break
                self._begin_task_locked(session, task)
                agent = session.agent

            status = "completed"
            result_text = ""
            error_text = ""
            final_state = "idle"
            try:
                if agent is None:
                    agent = self._build_agent(session)
                    with self._lock:
                        if session.agent is None:
                            session.agent = agent
                        else:
                            agent = session.agent
                with self._lock:
                    queued_parent = list(session.pending_parent_messages)
                    session.pending_parent_messages.clear()
                for queued_text in queued_parent:
                    try:
                        agent.inject_external_message(queued_text, source="parent")
                    except Exception:  # noqa: BLE001
                        pass
                with self._lock:
                    cancelled_now = session.cancel_requested
                if cancelled_now:
                    raise TaskCancelled()
                answer = agent.run(task.prompt)
                with self._lock:
                    cancelled_now = session.cancel_requested
                if cancelled_now:
                    raise TaskCancelled()
                result_text = str(answer or "").strip()
                if not result_text:
                    result_text = "(child session returned an empty answer)"
                with self._lock:
                    session.last_result = result_text
                    session.last_error = ""
                    session.current_tool = ""
                    session.phase = ""
                    session.current_task = ""
                self._add_session_log(
                    session.id,
                    f"[result] {result_text[:500]}",
                )
            except TaskCancelled:
                status = "cancelled"
                result_text = ""
                error_text = "cancelled"
                with self._lock:
                    session.last_error = "cancelled"
                    session.last_result = ""
                    session.current_tool = ""
                    session.phase = ""
                    session.current_task = ""
                    session.pending_tasks.clear()
                self._add_session_log(session.id, "[session] cancelled")
            except Exception as exc:  # noqa: BLE001
                status = "error"
                final_state = "error"
                error_text = f"{type(exc).__name__}: {exc}"
                result_text = ""
                with self._lock:
                    session.last_error = error_text
                    session.last_result = ""
                    session.current_tool = ""
                    session.phase = ""
                    session.current_task = ""
                self.log(f"[{session.id}] failed: {error_text}\n{traceback.format_exc()}")
                self._add_session_log(session.id, f"[error] {error_text}")
                for line in traceback.format_exc().splitlines():
                    self._add_session_log(session.id, f"[traceback] {line}")
            finally:
                try:
                    if agent is not None and hasattr(agent, "save_session"):
                        agent.save_session()
                except Exception:  # noqa: BLE001
                    pass
                try:
                    registry = getattr(agent, "registry", None)
                    tools = registry.all() if registry is not None and hasattr(registry, "all") else []
                    for tool in tools:
                        release_browser = getattr(tool, "release_browser", None)
                        if callable(release_browser):
                            release_browser()
                except Exception:  # noqa: BLE001
                    pass
                with self._lock:
                    session.phase = ""
                    session.current_tool = ""
                    session.current_task_spec = None
                    self._cancel_parent_requests_locked(session.id)
                    has_more = (
                        bool(session.pending_tasks)
                        and not session.cancel_requested
                        and not self._closed
                    )
                if task.notify_parent:
                    report = self._format_parent_report(
                        session, status=status, result=result_text, error=error_text
                    )
                    self._deliver_report(
                        session,
                        report,
                        final_state="running" if has_more else final_state,
                    )
                self._add_session_log(
                    session.id,
                    f"[session] {status}",
                )
                last_final_state = final_state
        self._save_metadata()
        self._emit_state_changed()
        with self._lock:
            self._schedule_pending_locked()

    # --- public API ----------------------------------------------------
    def start_task(
        self,
        *,
        task: str,
        tools: Any,
        role: str = "",
        name: str = "",
        context: str = "",
        notify_parent: bool = True,
        reuse: bool = True,
    ) -> dict[str, Any]:
        task_text = " ".join(str(task or "").split()).strip()
        if not task_text:
            raise ValueError("task must not be empty")
        tool_list = _normalize_tools(tools)
        self._validate_tools(tool_list)
        role_text = " ".join(str(role or "").split()).strip()
        profile_key = self._make_profile_key(role_text, tool_list)
        context_text = str(context or "").strip()
        prompt = task_text
        if context_text:
            prompt = f"{task_text}\n\nAdditional context from the parent session:\n{context_text}"
        task_spec = _ChildTask(
            task_text=task_text,
            prompt=prompt,
            notify_parent=bool(notify_parent),
        )
        chosen: ChildSession | None = None
        reused = False
        queued = False
        with self._lock:
            if self._closed:
                raise RuntimeError("child session manager is closed")
            if reuse:
                candidates = [
                    s
                    for s in self._sessions.values()
                    if s.profile_key == profile_key and not s.cancel_requested
                ]
                active = [s for s in candidates if s.thread is not None or s.state == "queued"]
                idle = [s for s in candidates if s.thread is None and s.state == "idle"]
                if active:
                    active.sort(key=lambda s: s.last_used_at, reverse=True)
                    chosen = active[0]
                elif idle:
                    idle.sort(key=lambda s: s.last_used_at, reverse=True)
                    chosen = idle[0]
            if chosen is None:
                session_id = self._next_id()
                display_name = " ".join(str(name or "").split()).strip() or role_text or (
                    ", ".join(tool_list[:2]) if tool_list else "worker"
                )
                chosen = ChildSession(
                    id=session_id,
                    name=display_name,
                    role=role_text,
                    profile_key=profile_key,
                    allowed_tools=tool_list,
                )
                self._sessions[session_id] = chosen
            else:
                reused = True
                if name and str(name).strip():
                    chosen.name = " ".join(str(name).split()).strip()[:80]
            chosen.cancel_requested = False
            queued = self._enqueue_task_locked(chosen, task_spec)
            session = chosen
            self._add_session_log(
                session.id,
                f"[session] {'queued' if queued else 'started'} task "
                f"({session.role or 'general'}; tools={', '.join(session.allowed_tools) or 'none'}): "
                f"{task_text[:500]}",
            )
            info_snapshot = session.info()
        self._save_metadata()
        self._emit_state_changed()
        info = dict(info_snapshot)
        info["reused"] = reused
        info["queued"] = bool(queued)
        return info

    def list_sessions(self) -> list[dict[str, Any]]:
        with self._lock:
            sessions = sorted(self._sessions.values(), key=lambda s: s.id)
            return [session.info() for session in sessions]

    def get_session(self, session_id: str) -> dict[str, Any]:
        sid = str(session_id or "").strip()
        if not sid:
            raise ValueError("session_id is required")
        with self._lock:
            session = self._sessions.get(sid)
        if session is None:
            raise ValueError(f"child session '{sid}' not found")
        return session.info()

    def _load_saved_messages(self, session_id: str) -> list[dict[str, Any]]:
        """Load persisted conversation messages for a restored idle session without an Agent."""
        path = self._sessions_dir / f"{session_id}.json"
        if not path.is_file():
            return []
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001 - corrupted session details must not break the UI
            return []
        if not isinstance(data, dict):
            return []
        raw_messages = data.get("messages")
        if not isinstance(raw_messages, list):
            return []
        return [
            m
            for m in raw_messages
            if isinstance(m, dict) and m.get("role") in {"user", "assistant", "tool"}
        ]

    def get_session_details(self, session_id: str) -> dict[str, Any]:
        """Return session info plus prompt and recent activity for the UI details dialog."""
        sid = str(session_id or "").strip()
        info = self.get_session(sid)
        with self._lock:
            session = self._sessions.get(sid)
            agent = session.agent if session is not None else None
            prompt = (
                (session.last_prompt or session.current_task or session.last_task)
                if session is not None
                else ""
            )
        info = dict(info)
        info["prompt"] = prompt
        recent: list[dict[str, Any]] = []
        if agent is not None:
            messages = list(getattr(agent, "messages", []) or [])
        else:
            messages = self._load_saved_messages(sid)
        for message in messages[-16:]:
            if not isinstance(message, dict):
                continue
            role = str(message.get("role") or "")
            if role == "system":
                continue
            content = message.get("content")
            if isinstance(content, list):
                parts = []
                for part in content:
                    if isinstance(part, dict):
                        if part.get("type") == "text":
                            parts.append(str(part.get("text") or ""))
                        elif part.get("type") in {"image_url", "image", "input_image"}:
                            parts.append("[image]")
                    elif isinstance(part, str):
                        parts.append(part)
                text = " ".join(parts)
            else:
                text = str(content or "")
            calls: list[str] = []
            for call in message.get("tool_calls") or []:
                fn = call.get("function") if isinstance(call, dict) else None
                if isinstance(fn, dict):
                    calls.append(f"{fn.get('name', 'tool')}({str(fn.get('arguments', ''))[:500]})")
            if text or calls:
                recent.append({"role": role, "content": text, "tool_calls": calls})
        info["recent_messages"] = recent
        info["log"] = self.get_session_log(sid)
        return info

    def _ensure_session_agent(self, session: ChildSession) -> Any:
        with self._lock:
            agent = session.agent
        if agent is None:
            agent = self._build_agent(session)
            with self._lock:
                if session.agent is None:
                    session.agent = agent
                else:
                    agent = session.agent
        return agent

    def compact_session_context(self, session_id: str) -> str:
        """Manually compact one child session's own context (independent of the main session)."""
        sid = str(session_id or "").strip()
        with self._lock:
            session = self._sessions.get(sid)
        if session is None:
            raise ValueError(f"child session '{sid}' not found")
        agent = self._ensure_session_agent(session)
        message = str(agent.compact_context() or "")
        self._add_session_log(sid, f"[context] {message}")
        self._save_metadata()
        self._emit_state_changed()
        return message

    def clear_session_context(self, session_id: str) -> str:
        """Clear one child session's context/history independently of other sessions."""
        sid = str(session_id or "").strip()
        with self._lock:
            session = self._sessions.get(sid)
        if session is None:
            raise ValueError(f"child session '{sid}' not found")
        agent = self._ensure_session_agent(session)
        message = str(agent.clear_context() or "")
        with self._lock:
            session.compacted = False
            session.compaction_pending = False
        self._add_session_log(sid, f"[context] {message}")
        self._save_metadata()
        self._emit_state_changed()
        return message

    def cancel_session(self, session_id: str) -> dict[str, Any]:
        sid = str(session_id or "").strip()
        cancelled = False
        queued_only = False
        with self._lock:
            session = self._sessions.get(sid)
            if session is None:
                raise ValueError(f"child session '{sid}' not found")
            running = session.thread is not None or session.state == "running"
            active = running or session.state == "queued" or bool(session.pending_tasks)
            if active:
                session.cancel_requested = True
                cancelled = True
                dropped = len(session.pending_tasks)
                session.pending_tasks.clear()
                self._cancel_parent_requests_locked(sid)
                if session.thread is None:
                    queued_only = True
                    self._finalize_session_locked(session, "idle")
                elif dropped:
                    self._add_session_log(
                        sid, f"[session] dropped {dropped} queued task(s)"
                    )
            agent = session.agent if running else None
        if agent is not None and hasattr(agent, "request_cancel"):
            try:
                agent.request_cancel()
            except Exception:  # noqa: BLE001
                pass
        if cancelled:
            self.log(f"[{sid}] cancel requested")
            if queued_only:
                self._add_session_log(sid, "[session] cancelled before start")
                self._save_metadata()
                self._emit_state_changed()
            else:
                self._add_session_log(sid, "[session] cancel requested")
        info = self.get_session(sid)
        info["cancelled"] = bool(cancelled)
        return info

    def list_active_sessions(self) -> list[dict[str, Any]]:
        with self._lock:
            sessions = [
                s
                for s in self._sessions.values()
                if s.state in {"running", "queued"} or s.thread is not None or bool(s.pending_tasks)
            ]
            return [session.info() for session in sorted(sessions, key=lambda s: s.id)]

    def cancel_all(self) -> dict[str, Any]:
        """Request cancellation of every running child session."""
        with self._lock:
            running = [s for s in self._sessions.values() if s.state == "running"]
        ids: list[str] = []
        for session in running:
            try:
                self.cancel_session(session.id)
                ids.append(session.id)
            except Exception:  # noqa: BLE001
                pass
        return {"cancelled": len(ids), "ids": sorted(ids)}

    def delete_session(self, session_id: str, *, cancel_running: bool = False) -> dict[str, Any]:
        sid = str(session_id or "").strip()
        with self._lock:
            session = self._sessions.get(sid)
            if session is None:
                raise ValueError(f"child session '{sid}' not found")
            active = (
                session.state in {"running", "queued"}
                or session.thread is not None
                or bool(session.pending_tasks)
            )
            if active:
                if not cancel_running:
                    raise ValueError(f"child session '{sid}' is running; stop it first")
                session.cancel_requested = True
                session.pending_tasks.clear()
                if session.agent is not None:
                    try:
                        session.agent.request_cancel()
                    except Exception:  # noqa: BLE001
                        pass
                # leave it registered until its worker finishes; mark for deletion via thread join impossible
                # to guarantee immediate; raise a clear error unless the caller waits.
                raise ValueError(f"child session '{sid}' is stopping; wait for it to stop, then delete")
            agent = session.agent
            self._sessions.pop(sid, None)
        if agent is not None:
            try:
                agent.close()
            except Exception:  # noqa: BLE001
                pass
        try:
            session_file = self._sessions_dir / f"{sid}.json"
            if session_file.is_file():
                session_file.unlink()
        except Exception:  # noqa: BLE001
            pass
        self._save_metadata()
        self._emit_state_changed()
        self.log(f"[{sid}] deleted")
        self._forget_session_log(sid)
        return {"deleted": sid}

    def clear_idle(self) -> dict[str, Any]:
        removed: list[str] = []
        with self._lock:
            targets = [
                s
                for s in self._sessions.values()
                if s.state not in {"running", "queued"}
                and s.thread is None
                and not s.pending_tasks
            ]
            for session in targets:
                self._sessions.pop(session.id, None)
                removed.append(session.id)
        for sid in removed:
            try:
                f = self._sessions_dir / f"{sid}.json"
                if f.is_file():
                    f.unlink()
            except Exception:  # noqa: BLE001
                pass
            self._forget_session_log(sid)
        if removed:
            self._save_metadata()
            self._emit_state_changed()
            self.log(f"[child] cleared {len(removed)} idle session(s)")
        return {"removed": len(removed), "ids": removed}

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self._cancel_parent_requests_locked(None)
            for session in list(self._sessions.values()):
                session.cancel_requested = True
                session.pending_tasks.clear()
                if session.thread is None:
                    self._finalize_session_locked(session, "idle")
            agents = [s.agent for s in self._sessions.values() if s.agent is not None]
        for agent in agents:
            if hasattr(agent, "request_cancel"):
                try:
                    agent.request_cancel()
                except Exception:  # noqa: BLE001
                    pass
        for agent in agents:
            if hasattr(agent, "close"):
                try:
                    agent.close()
                except Exception:  # noqa: BLE001
                    pass
