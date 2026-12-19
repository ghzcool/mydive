"""Agent tool for launching reusable background child sessions."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from .base import Tool, ToolResult


class ChildSessionsTool(Tool):
    name = "child_sessions"
    description = (
        "Delegate background work to reusable child sessions so the main session stays free. "
        "The main session only has standalone one-step tools plus child_sessions; tools for shell/"
        "files/OpenCode, browser/web, screenshots/mouse/keyboard/input_queue/windows, media, image "
        "generation, web pages, processes/logs are NOT available to it but CAN be allocated to a "
        "child session by name via the `tools` list. REQUIRED ROUTING: any task needing any of "
        "those unavailable tools, or any multi-step/time-consuming task (browser/web research, "
        "weather, image/video/media work, file processing, shell/OpenCode/coding, multi-step GUI "
        "automation), MUST be delegated immediately by calling action='start' as your FIRST tool "
        "call; the main session can take multiple actions but must not try to solve such tasks "
        "itself. The parent allocates ONLY the tools a child needs via the required `tools` list "
        "(e.g. research: tools=['browser'] with role='research'; images: "
        "tools=['imagegen','overlay'] with role='imagegen'; media: tools=['ffmpeg','imagemagick'] "
        "with role='media'; coding: tools=['opencode'] with role='coding'; files: "
        "tools=['shell','read_file','write_file','edit_file','search_files','batch_files']; GUI: "
        "needed screenshot/mouse/keyboard/input_queue/windows tools with role='gui'). Use a stable "
        "domain role and consistent tool bundle for similar tasks: child sessions are REUSED when an "
        "idle session with the same role and tool set exists (its conversation history is kept), so "
        "similar follow-up tasks continue in the same worker; if matching session is busy or none "
        "matches, a new child session is created. Children cannot listen to the user, ask questions, "
        "speak to the user or create other child sessions; they work autonomously and report only back "
        "to the parent session. After starting children, briefly tell the user work started and end "
        "the turn; do not wait/poll in the parent. Each child completion arrives later as its own "
        "[Child session report] parent turn; decide whether it adds new user-facing "
        "information. If the result is a duplicate or nothing needs to be voiced, finish with an "
        "empty string (no text at all; never write words like 'пусто' or 'empty'), otherwise "
        "briefly inform the user about the result in their language. Several children can run in "
        "parallel with action='batch', tasks=[...], wait=false and notify_parent=true. Use "
        "action='list' to inspect sessions, 'status' for one session (includes context usage), "
        "'list_active' for running sessions, 'cancel'/'stop' to interrupt one running task, "
        "'cancel_all' to stop every running child session, 'delete' to remove an idle session and "
        "'clear' to remove all idle sessions; 'status'/'wait' also work when explicitly needed."
    )
    parameters = {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": ["start", "batch", "list", "list_active", "status", "wait", "cancel", "cancel_all", "delete", "clear"],
                "description": "Operation (default 'start').",
            },
            "task": {
                "type": "string",
                "description": "Task description for the child session (required for action='start').",
            },
            "tasks": {
                "type": "array",
                "description": "For action='batch': list of task objects {task, tools?, role?, name?, context?} started in parallel; returns all reports when wait=true.",
                "items": {"type": "object"},
            },
            "wait": {
                "type": "boolean",
                "description": "For action='batch': wait until all started child sessions finish and return their reports (default true).",
            },
            "filter": {
                "type": "string",
                "description": "For action='list': filter sessions by state: 'active'/'running' (only active), 'idle', 'error' or 'all' (default all).",
            },
            "active_only": {
                "type": "boolean",
                "description": "For action='list': return only currently running/active child sessions (shortcut for filter='active').",
            },
            "tools": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Tool names allocated to the child (required for start; e.g. ['browser'], ['imagegen','overlay'], ['shell']). Interactive tools ask_user/announce/speak/child_sessions are not allowed.",
            },
            "role": {
                "type": "string",
                "description": "Stable domain role/profile for reusing an idle matching child session for similar tasks (e.g. 'research', 'imagegen', 'media', 'coding', 'weather'). Reuse requires the same role and the same tool set.",
            },
            "name": {
                "type": "string",
                "description": "Optional human-friendly display name for the session.",
            },
            "context": {
                "type": "string",
                "description": "Optional extra context from the parent session included in the child task prompt.",
            },
            "reuse": {
                "type": "boolean",
                "description": "Reuse an idle matching session when available (default true); false forces a new session.",
            },
            "notify_parent": {
                "type": "boolean",
                "description": "Report the result back to the parent session when finished (default true).",
            },
            "session_id": {
                "type": "string",
                "description": "Child session id for status/wait/cancel/delete.",
            },
            "timeout_s": {
                "type": "number",
                "description": "Timeout in seconds for action='wait' (default 60, max 300).",
            },
        },
        "required": ["action"],
    }

    def __init__(self, options: dict[str, Any] | None = None):
        super().__init__(options)
        self._manager = self.options.get("_child_manager")

    @staticmethod
    def _session_summary(info: dict[str, Any], *, include_reused: bool = False) -> dict[str, Any]:
        """Compact session status for tool output (no task/history payloads)."""
        keys = (
            "session_id",
            "id",
            "name",
            "role",
            "state",
            "running",
            "allowed_tools",
            "task_count",
            "current_tool",
            "phase",
            "used_tokens",
            "limit_tokens",
            "context_ratio",
            "context_percent",
            "compaction_pending",
            "last_error",
            "last_used_at",
            "messages",
        )
        summary = {key: info[key] for key in keys if key in info}
        if include_reused and "reused" in info:
            summary["reused"] = bool(info["reused"])
        if "cancelled" in info:
            summary["cancelled"] = bool(info["cancelled"])
        return summary

    def _get_manager(self):
        if self._manager is not None:
            return self._manager
        cfg = self.options.get("_cfg")
        if cfg is None:
            return None
        from ..child_sessions import ChildSessionManager

        manager = ChildSessionManager(
            cfg,
            overlay=self.options.get("_overlay"),
            on_log=lambda message: print(message, flush=True),
        )
        self._manager = manager
        return manager

    def run(self, action: str = "start", **kwargs: Any) -> ToolResult:
        manager = self._get_manager()
        if manager is None:
            return ToolResult(
                text="Child sessions are not available in this runtime (no session manager attached).",
                is_error=True,
            )
        op = str(action or "start").strip().lower()
        if op in {"start", "spawn", "create"}:
            tools = kwargs.get("tools")
            if tools is None:
                raise ValueError("tools is required for action='start' (list of tool names for the child)")
            result = manager.start_task(
                task=str(kwargs.get("task") or ""),
                tools=tools,
                role=str(kwargs.get("role") or ""),
                name=str(kwargs.get("name") or ""),
                context=str(kwargs.get("context") or ""),
                notify_parent=bool(kwargs.get("notify_parent", True)),
                reuse=bool(kwargs.get("reuse", True)),
            )
            return ToolResult(
                text=json.dumps(
                    self._session_summary(result, include_reused=True),
                    ensure_ascii=False,
                )
            )
        if op in {"batch", "start_batch", "start_many"}:
            raw_tasks = kwargs.get("tasks")
            if raw_tasks is None:
                raw_tasks = kwargs.get("items")
            if not isinstance(raw_tasks, list) or not raw_tasks:
                raise ValueError("tasks (non-empty list) is required for batch child sessions")
            if len(raw_tasks) > 50:
                raise ValueError("too many tasks in batch (max 50)")
            shared_tools = kwargs.get("tools")
            should_wait = bool(kwargs.get("wait", True))
            default_notify_parent = bool(kwargs.get("notify_parent", not should_wait))
            timeout_s = float(kwargs.get("timeout_s") or 60.0)
            started: list[dict[str, Any]] = []
            for index, item in enumerate(raw_tasks, start=1):
                if not isinstance(item, dict):
                    started.append({"index": index, "error": "task must be an object"})
                    continue
                task_text = item.get("task", item.get("prompt"))
                tools_value = item.get("tools", shared_tools if shared_tools is not None else [])
                role = str(item.get("role") or kwargs.get("role") or "").strip()
                name = str(item.get("name") or role or f"batch-{index}")
                context = str(item.get("context") or "")
                try:
                    result = manager.start_task(
                        task=str(task_text or ""),
                        tools=tools_value,
                        role=role,
                        name=name,
                        context=context,
                        notify_parent=bool(item.get("notify_parent", default_notify_parent)),
                        reuse=bool(item.get("reuse", kwargs.get("reuse", True))),
                    )
                    started.append(
                        {
                            "index": index,
                            "session_id": result.get("session_id") or result.get("id"),
                            "name": result.get("name"),
                            "role": result.get("role"),
                            "state": result.get("state"),
                            "reused": bool(result.get("reused", False)),
                        }
                    )
                except Exception as exc:  # noqa: BLE001
                    started.append({"index": index, "error": f"{type(exc).__name__}: {exc}"})
            if not should_wait:
                return ToolResult(
                    text=json.dumps({"started": started, "count": len(started)}, ensure_ascii=False),
                    is_error=bool(all("error" in s for s in started)),
                )
            deadline = time.monotonic() + max(0.1, min(3600.0, timeout_s))
            reports: list[dict[str, Any]] = []
            for item in started:
                if "error" in item:
                    reports.append(item)
                    continue
                sid = str(item["session_id"])
                remaining = max(0.1, deadline - time.monotonic())
                try:
                    info = manager.wait_session(sid, timeout_s=remaining)
                    reports.append(
                        {
                            "index": item.get("index"),
                            "session_id": sid,
                            "name": info.get("name"),
                            "role": info.get("role"),
                            "state": info.get("state"),
                            "timed_out": bool(info.get("timed_out", False)),
                            "result": info.get("last_result") or "",
                            "error": info.get("last_error") or "",
                            "task_count": info.get("task_count"),
                        }
                    )
                except Exception as exc:  # noqa: BLE001
                    reports.append(
                        {
                            "index": item.get("index"),
                            "session_id": sid,
                            "error": f"{type(exc).__name__}: {exc}",
                            "timed_out": True,
                        }
                    )
            errors = sum(1 for r in reports if r.get("error") or r.get("timed_out"))
            return ToolResult(
                text=json.dumps(
                    {
                        "count": len(reports),
                        "errors": errors,
                        "all_completed": all(
                            not r.get("timed_out") and r.get("state") != "running" for r in reports
                        ),
                        "reports": reports,
                    },
                    ensure_ascii=False,
                ),
                is_error=bool(errors and all(r.get("error") or r.get("timed_out") for r in reports)),
            )
        if op in {"list", "list_active"}:
            active_only = op == "list_active" or bool(kwargs.get("active_only", False))
            state_filter = str(kwargs.get("filter") or kwargs.get("state") or "").strip().lower()
            if state_filter in {"active", "running", "busy"}:
                active_only = True
            sessions = manager.list_active_sessions() if active_only else manager.list_sessions()
            if state_filter and not active_only:
                if state_filter in {"all", "*", ""}:
                    pass
                elif state_filter in {"idle", "error"}:
                    sessions = [s for s in sessions if str(s.get("state") or "").lower() == state_filter]
                else:
                    sessions = [
                        s
                        for s in sessions
                        if state_filter in str(s.get("state") or "").lower()
                    ]
            summaries = [self._session_summary(item) for item in sessions]
            return ToolResult(text=json.dumps(summaries, ensure_ascii=False, indent=2))
        if op == "cancel_all":
            result = manager.cancel_all()
            return ToolResult(text=json.dumps(result, ensure_ascii=False))
        if op in {"status", "get"}:
            info = manager.get_session(str(kwargs.get("session_id") or kwargs.get("id") or ""))
            return ToolResult(text=json.dumps(info, ensure_ascii=False, indent=2))
        if op == "wait":
            info = manager.wait_session(
                str(kwargs.get("session_id") or kwargs.get("id") or ""),
                timeout_s=float(kwargs.get("timeout_s", 60) or 60),
            )
            return ToolResult(text=json.dumps(info, ensure_ascii=False, indent=2))
        if op in {"cancel", "stop"}:
            info = manager.cancel_session(
                str(kwargs.get("session_id") or kwargs.get("id") or "")
            )
            return ToolResult(text=json.dumps(self._session_summary(info), ensure_ascii=False))
        if op in {"delete", "remove"}:
            result = manager.delete_session(
                str(kwargs.get("session_id") or kwargs.get("id") or "")
            )
            return ToolResult(text=json.dumps(result, ensure_ascii=False))
        if op == "clear":
            result = manager.clear_idle()
            return ToolResult(text=json.dumps(result, ensure_ascii=False))
        raise ValueError(f"Unsupported child_sessions action: {action}")
