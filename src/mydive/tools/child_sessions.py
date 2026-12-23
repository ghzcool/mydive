"""Agent tool for launching reusable background child sessions."""

from __future__ import annotations

import json
from typing import Any

from .base import Tool, ToolResult


class ChildSessionsTool(Tool):
    name = "child_sessions"
    description = (
        "Delegate background work to reusable child sessions. The main session only has standalone "
        "one-step tools plus `child_sessions`; tools for shell/files/OpenCode, browser, "
        "screenshots/mouse/keyboard/input_queue/windows, media, imagegen, web pages, processes and "
        "logs are NOT available to it but can be allocated by name via `tools`. REQUIRED ROUTING: "
        "any task needing unavailable tools or multiple/time-consuming steps MUST be delegated "
        "immediately with action='start' as your FIRST tool call. BEFORE creating the child think "
        "which tools the task needs and pass the complete minimal set in `tools` (or omit `tools` "
        "to let MyDive's tool planner pick them before the session is created). Examples: "
        "research: role='research', tools=['browser']; images: role='imagegen', "
        "tools=['imagegen','overlay']; media: tools=['ffmpeg','imagemagick']; coding: "
        "tools=['opencode']; GUI: screenshot/mouse/keyboard/input_queue/windows. Stable role+tools "
        "REUSED for idle sessions (history kept), so similar follow-up tasks continue in the same "
        "worker; busy same-profile tasks queue sequentially there; shared resource-heavy tools "
        "(imagegen/browser/media/opencode/GUI) serialize, while independent profiles including "
        "shell run in parallel (max child_sessions.max_concurrent=4). Keep `task` concise: Do NOT "
        "copy memory/skills entries, tool descriptions or exact steps (the child sees them); put "
        "extra facts in `context`. Children cannot listen to the user, ask or notify the user, or "
        "create children; they use `parent_session` to ask you, send updates, or request a missing "
        "tool with a justification (answer tool requests with action='grant_tool' or "
        "action='deny_tool'; deny unrelated/off-task requests). After starting, briefly confirm "
        "and end the turn (never wait/poll); reports/questions/confirmation/tool requests arrive "
        "as parent turns — answer immediately, redirect with action='send' only if needed "
        "(sending to an idle child wakes it with the message as a new task), and use "
        "`silent`/empty when nothing needs voicing. Actions: start/batch/list/list_active/status/"
        "send/reply/grant_tool/deny_tool/cancel/cancel_all/delete/clear; no blocking wait; batch "
        "starts parallel tasks and returns."
    )
    parameters = {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": [
                    "start",
                    "batch",
                    "list",
                    "list_active",
                    "status",
                    "send",
                    "reply",
                    "grant_tool",
                    "deny_tool",
                    "cancel",
                    "cancel_all",
                    "delete",
                    "clear",
                ],
                "description": "Operation (default 'start'). 'send' messages a child (waking an idle session with the message as a new task) or answers its pending question; 'reply' answers a child question/confirmation request; 'grant_tool'/'deny_tool' decide a [Child session tool request]."
            },
            "message": {
                "type": "string",
                "description": "For action='send'/'reply': message/answer to deliver to the child session.",
            },
            "request_id": {
                "type": "string",
                "description": "Parent request id (from a [Child session question]/[Child session confirmation request]/[Child session tool request] event) for reply/grant_tool/deny_tool.",
            },
            "tool": {
                "type": "string",
                "description": "For action='grant_tool': optional tool name confirmation (defaults to the tool requested in the pending request).",
            },
            "reason": {
                "type": "string",
                "description": "For action='deny_tool': concise reason sent to the child explaining why the requested tool was refused.",
            },
            "interrupt": {
                "type": "boolean",
                "description": "For action='send': also interrupt the child's current attempt before delivering the message (default false).",
            },
            "task": {
                "type": "string",
                "description": "Concise task-specific goal and essential constraints/desired result for the child (required for action='start'). Do NOT include memory/skills entries, tool descriptions, or exact step-by-step instructions — the child sees the system prompt, memory, skills and allocated tool descriptions itself.",
            },
            "tasks": {
                "type": "array",
                "description": "For action='batch': list of task objects {task, tools?, role?, name?, context?} started in parallel immediately; returns started sessions without waiting.",
                "items": {"type": "object"},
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
                "description": "Minimal complete tool names allocated to the child (e.g. ['browser'], ['imagegen','overlay'], ['shell']). If omitted for start/batch, MyDive first asks its tool planner which tools this task needs, then creates the session. Interactive/user-facing tools ask_user/announce/speak/notify/emergency/silent/child_sessions are not allowed; every child also gets the child-only parent_session tool automatically.",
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
                "description": "Optional extra task-specific facts from the parent not already in memory/prompt; do not duplicate memory/skills or tool descriptions.",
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
                "description": "Child session id for status/cancel/delete.",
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

    def _plan_tools(self, manager: Any, task: str, context: str = "") -> list[str]:
        cfg = self.options.get("_cfg") or getattr(manager, "cfg", None)
        if cfg is None:
            return []
        from ..child_sessions import plan_child_tools

        log = getattr(manager, "log", None)
        return plan_child_tools(cfg, task, context, log=log if callable(log) else None)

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
            task_text = str(kwargs.get("task") or "")
            context_text = str(kwargs.get("context") or "")
            tools = kwargs.get("tools")
            if tools is None:
                tools = self._plan_tools(manager, task_text, context_text)
            result = manager.start_task(
                task=task_text,
                tools=tools,
                role=str(kwargs.get("role") or ""),
                name=str(kwargs.get("name") or ""),
                context=context_text,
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
            default_notify_parent = bool(kwargs.get("notify_parent", True))
            started: list[dict[str, Any]] = []
            for index, item in enumerate(raw_tasks, start=1):
                if not isinstance(item, dict):
                    started.append({"index": index, "error": "task must be an object"})
                    continue
                task_text = item.get("task", item.get("prompt"))
                context = str(item.get("context") or "")
                if "tools" in item and item.get("tools") is not None:
                    tools_value = item.get("tools")
                elif shared_tools is not None:
                    tools_value = shared_tools
                else:
                    tools_value = self._plan_tools(manager, str(task_text or ""), context)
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
            # Never block: all tasks were started immediately; results arrive via parent reports.
            return ToolResult(
                text=json.dumps({"started": started, "count": len(started)}, ensure_ascii=False),
                is_error=bool(all("error" in s for s in started)),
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
        if op in {"grant_tool", "allow_tool", "grant"}:
            result = manager.grant_tool(
                session_id=str(kwargs.get("session_id") or kwargs.get("id") or "").strip(),
                request_id=str(kwargs.get("request_id") or "").strip(),
                tool=str(kwargs.get("tool") or "").strip(),
            )
            return ToolResult(text=json.dumps(result, ensure_ascii=False))
        if op in {"deny_tool", "reject_tool", "deny"}:
            result = manager.deny_tool(
                session_id=str(kwargs.get("session_id") or kwargs.get("id") or "").strip(),
                request_id=str(kwargs.get("request_id") or "").strip(),
                reason=str(kwargs.get("reason") or kwargs.get("message") or "").strip(),
            )
            return ToolResult(text=json.dumps(result, ensure_ascii=False))
        if op in {"send", "reply", "answer", "message"}:
            message = str(kwargs.get("message") or kwargs.get("text") or "").strip()
            if not message:
                raise ValueError(f"message is required for action='{op}'")
            sid = str(kwargs.get("session_id") or kwargs.get("id") or "").strip()
            rid = str(kwargs.get("request_id") or "").strip()
            if op in {"reply", "answer"} and not (sid or rid):
                raise ValueError("session_id or request_id is required for action='reply'")
            result = manager.send_to_child(
                session_id=sid,
                request_id=rid,
                message=message,
                interrupt=bool(kwargs.get("interrupt", False)),
            )
            return ToolResult(text=json.dumps(result, ensure_ascii=False))
        if op == "cancel_all":
            result = manager.cancel_all()
            return ToolResult(text=json.dumps(result, ensure_ascii=False))
        if op in {"status", "get"}:
            info = manager.get_session(str(kwargs.get("session_id") or kwargs.get("id") or ""))
            return ToolResult(text=json.dumps(info, ensure_ascii=False, indent=2))
        if op in {"wait", "poll"}:
            raise ValueError(
                "blocking wait was removed from child_sessions; child results arrive as "
                "[Child session report] parent events automatically"
            )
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
