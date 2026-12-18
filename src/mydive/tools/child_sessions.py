"""Agent tool for launching reusable background child sessions."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .base import Tool, ToolResult


class ChildSessionsTool(Tool):
    name = "child_sessions"
    description = (
        "Delegate background work to reusable child sessions so the main session stays free. "
        "REQUIRED ROUTING: any task with multiple steps or noticeable duration (browser/web research, "
        "weather, image/video/media work, file processing, shell/OpenCode/coding, multi-step GUI automation) "
        "MUST be delegated immediately by calling action='start' as your FIRST tool call, before announce "
        "or doing steps in the parent. Do only trivial one-step actions locally. The parent allocates ONLY "
        "the tools a child needs via the required `tools` list (e.g. research: tools=['browser'] with "
        "role='research'; images: tools=['imagegen','overlay'] with role='imagegen'; media: "
        "tools=['ffmpeg','imagemagick'] with role='media'; coding: tools=['opencode'] with role='coding'; GUI: needed screenshot/mouse/keyboard/input_queue/windows tools with role='gui'). "
        "Use a stable domain role and consistent tool bundle for similar tasks: child sessions are REUSED "
        "when an idle session with the same role and tool set exists (its conversation history is kept), "
        "so similar follow-up tasks continue in the same worker; if matching session is busy or none "
        "matches, a new child session is created. Children cannot listen to the user, ask questions, "
        "speak to the user or create other child sessions; they work autonomously and report only back "
        "to the parent session. After action='start', briefly tell the user work started (announce or "
        "short answer) and end the turn; do not wait/poll in the parent. When the child finishes, a "
        "[Child session report] arrives later as a new parent event; decide whether it adds new user-facing "
        "information. If the result is a duplicate or nothing needs to be voiced, finish with an empty string "
        "(no text at all; never write words like 'пусто' or 'empty'), otherwise briefly inform the user about "
        "the result in their language. Several children can run in parallel. Use action='list' to inspect sessions, "
        "'status' for one session, 'wait' to wait for a result (blocks up to timeout_s), 'list_active' "
        "for running sessions, 'cancel'/'stop' to interrupt one running task, 'cancel_all' to stop every "
        "running child session, 'delete' to remove an idle session and 'clear' to remove all idle sessions."
    )
    parameters = {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": ["start", "list", "list_active", "status", "wait", "cancel", "cancel_all", "delete", "clear"],
                "description": "Operation (default 'start').",
            },
            "task": {
                "type": "string",
                "description": "Task description for the child session (required for action='start').",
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
        if op in {"list", "list_active"}:
            sessions = manager.list_active_sessions() if op == "list_active" else manager.list_sessions()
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
