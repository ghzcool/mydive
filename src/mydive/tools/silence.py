"""Agent tool that marks the current turn's final answer as not voiced."""

from __future__ import annotations

import threading
from typing import Any

from .base import Tool, ToolResult


class SilentTool(Tool):
    name = "silent"
    description = (
        "Mark this turn's final answer as NOT spoken aloud. Call this when the turn should not "
        "produce any TTS playback (for example a [Child session report] that adds nothing new or "
        "duplicates already spoken information, or an internal acknowledgement). You may still "
        "finish with brief text for the log/context; the flag suppresses voice playback for this "
        "turn only. Do not use it when the user needs a spoken reply."
    )
    parameters = {"type": "object", "properties": {}, "required": []}

    def __init__(self, options: dict[str, Any] | None = None):
        super().__init__(options)
        self._lock = threading.Lock()
        self._requested = False

    def reset(self) -> None:
        with self._lock:
            self._requested = False

    def consume(self) -> bool:
        with self._lock:
            value = self._requested
            self._requested = False
        return bool(value)

    def run(self, **kwargs: Any) -> ToolResult:
        with self._lock:
            self._requested = True
        return ToolResult(text="No-voice flag set for this turn; final answer text will not be spoken.")
