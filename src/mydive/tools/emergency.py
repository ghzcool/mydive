"""Agent tool for emergency application control (stop all, shutdown, restart)."""

from __future__ import annotations

import json
from typing import Any

from .base import Tool, ToolResult


class EmergencyTool(Tool):
    name = "emergency"
    description = (
        "Emergency control for MyDive. Use when the user asks for an emergency action or describes a "
        "critical situation implying it (e.g. «аварийная остановка», «останови всё, всё зависло», "
        "«аварийное выключение», «программа зависла, выключи её», «аварийная перезагрузка», "
        "«перезагрузи программу, она зависла»). Actions: 'stop_all' — stop all active processes (current "
        "task/speech, all background child sessions and all running automations); 'shutdown' — stop "
        "everything and quit the MyDive desktop app; 'restart' — stop everything and restart the app. "
        "Before calling shutdown/restart with a spoken reply, briefly tell the user what you are doing "
        "(e.g. announce «Выключаю программу»)."
    )
    parameters = {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": ["stop_all", "shutdown", "restart"],
                "description": "Emergency operation to perform.",
            },
        },
        "required": ["action"],
    }

    def __init__(self, options: dict[str, Any] | None = None):
        super().__init__(options)
        self._callback = self.options.get("_emergency_action")

    def run(self, action: str = "stop_all", **kwargs: Any) -> ToolResult:
        op = str(action or "stop_all").strip().lower()
        mapping = {
            "stop": "stop_all",
            "stop_all": "stop_all",
            "emergency_stop": "stop_all",
            "shutdown": "shutdown",
            "quit": "shutdown",
            "exit": "shutdown",
            "restart": "restart",
            "reboot": "restart",
        }
        resolved = mapping.get(op)
        if resolved is None:
            raise ValueError("emergency action must be stop_all, shutdown or restart")
        callback = self._callback
        if not callable(callback):
            return ToolResult(
                text="Emergency actions are only available in the running MyDive desktop app.",
                is_error=True,
            )
        try:
            callback(resolved)
        except Exception as exc:  # noqa: BLE001
            return ToolResult(text=f"Emergency action '{resolved}' failed: {exc}", is_error=True)
        messages = {
            "stop_all": "Emergency stop requested: all active tasks/child sessions/automations are stopping.",
            "shutdown": "Emergency shutdown requested: MyDive is stopping and closing.",
            "restart": "Emergency restart requested: MyDive is stopping and will restart.",
        }
        return ToolResult(text=json.dumps({"action": resolved, "message": messages[resolved]}, ensure_ascii=False))
