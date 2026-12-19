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
        "way to ask questions or get confirmation: never call or ask for user-facing tools "
        "(ask_user, speak, announce, notify, emergency). "
        "action='ask' sends a concise question/confirmation request to the main session and "
        "WAITS for its reply (up to timeout_s); use it whenever you need a decision, permission, "
        "confirmation or clarification instead of guessing or giving up. If the request times out "
        "or is cancelled, continue with the most reasonable assumption or finish with a blocker "
        "report. action='send' sends a short progress update/status to the main session without "
        "waiting for a reply. The parent can also send you messages while you work; they arrive "
        "automatically as instructions in your conversation."
    )
    parameters = {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": ["ask", "send"],
                "description": "'ask' (default): send message and block until the main session replies. 'send': send without waiting.",
            },
            "message": {
                "type": "string",
                "description": "Concise question/confirmation request (action='ask') or status update (action='send') for the main session.",
            },
            "timeout_s": {
                "type": "number",
                "description": "For action='ask': maximum seconds to wait for the main session reply (default 300).",
            },
        },
        "required": ["message"],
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
        text = str(message or kwargs.get("question") or "").strip()
        if not text:
            raise ValueError("message is required for parent_session")
        op = str(action or "ask").strip().lower()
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
