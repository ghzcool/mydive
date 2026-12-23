"""Tool for child sessions to communicate with the main (parent) session."""

from __future__ import annotations

import json
import threading
from typing import Any

from .base import Tool, ToolResult

DEFAULT_PARENT_TIMEOUT_S = 300.0


class ParentSessionTool(Tool):
    name = "parent_session"
    description = (
        "Communicate with the main (parent) session that delegated this task. This is the ONLY "
        "way to ask questions, request confirmation or request a missing tool: never call or ask "
        "for user-facing tools (ask_user, speak, announce, notify, emergency). "
        "action='ask' sends a concise question/confirmation request to the main session and "
        "WAITS for its reply (up to timeout_s); use it whenever you need a decision, permission, "
        "confirmation or clarification instead of guessing or giving up. If the request times out "
        "or is cancelled, continue with the most reasonable assumption or finish with a blocker "
        "report. action='request_tool' asks the main session to grant a tool that was not "
        "allocated: pass `tool` and a concise `reason` tying it to the delegated task, and WAIT "
        "for the decision (`granted=true/false`). Ask only for tools genuinely needed for the "
        "assigned task, never for unrelated off-task work; if granted, the tool appears on your "
        "next step; if denied/timed out, continue with available tools or report the blocker. "
        "action='send' sends a short progress update/status to the main session without waiting. "
        "The parent can also send you messages while you work; they arrive automatically as "
        "instructions in your conversation."
    )
    parameters = {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": ["ask", "send", "request_tool"],
                "description": "'ask' (default): question/confirmation and wait. 'request_tool': ask the parent to grant a missing tool (provide tool + reason) and wait. 'send': non-blocking update.",
            },
            "message": {
                "type": "string",
                "description": "Concise question/confirmation request (action='ask') or status update (action='send') for the main session (optional alias for reason with request_tool).",
            },
            "tool": {
                "type": "string",
                "description": "For action='request_tool': tool name needed for the assigned task.",
            },
            "reason": {
                "type": "string",
                "description": "For action='request_tool': concise justification explaining why this tool is required to complete the delegated task.",
            },
            "timeout_s": {
                "type": "number",
                "description": "For action='ask'/'request_tool': maximum seconds to wait for the main session reply (default 300).",
            },
        },
        "required": [],
    }

    def __init__(self, options: dict[str, Any] | None = None):
        super().__init__(options)
        self._manager = self.options.get("_manager")
        self._session_id = str(self.options.get("_session_id") or "").strip()
        self._cancel_event = threading.Event()
        self._run_lock = threading.Lock()

    def cancel(self) -> None:
        self._cancel_event.set()

    def run(
        self,
        action: str = "ask",
        message: str = "",
        timeout_s: float | None = None,
        **kwargs: Any,
    ) -> ToolResult:
        if self._manager is None:
            return ToolResult(
                text="Parent session communication is not available in this runtime.",
                is_error=True,
            )
        op = str(action or "ask").strip().lower()
        if op in {"request_tool", "tool_request", "need_tool"}:
            tool_name = str(kwargs.get("tool") or kwargs.get("tool_name") or "").strip()
            reason = str(kwargs.get("reason") or message or kwargs.get("question") or "").strip()
            if not tool_name:
                raise ValueError("tool is required for action='request_tool'")
            if not reason:
                raise ValueError("reason is required for action='request_tool'")
            self._cancel_event.clear()
            timeout = (
                DEFAULT_PARENT_TIMEOUT_S
                if timeout_s is None
                else max(1.0, min(float(timeout_s), 900.0))
            )
            result = self._manager.request_tool(
                self._session_id,
                tool_name,
                reason,
                timeout_s=timeout,
                cancel_event=self._cancel_event,
            )
            return ToolResult(text=json.dumps(result, ensure_ascii=False))
        text = str(message or kwargs.get("question") or "").strip()
        if not text:
            raise ValueError("message is required for parent_session")
        if op in {"ask", "question", "request", "confirm", "confirmation"}:
            self._cancel_event.clear()
            timeout = (
                DEFAULT_PARENT_TIMEOUT_S
                if timeout_s is None
                else max(1.0, min(float(timeout_s), 900.0))
            )
            kind = "confirmation_request" if op in {"confirm", "confirmation"} else "question"
            result = self._manager.request_parent(
                self._session_id,
                text,
                kind=kind,
                timeout_s=timeout,
                cancel_event=self._cancel_event,
            )
            return ToolResult(text=json.dumps(result, ensure_ascii=False))
        if op in {"send", "update", "notify_parent", "message"}:
            result = self._manager.notify_parent(self._session_id, text)
            return ToolResult(text=json.dumps(result, ensure_ascii=False))
        raise ValueError(f"Unsupported parent_session action: {action}")
