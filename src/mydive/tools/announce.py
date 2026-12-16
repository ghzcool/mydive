"""Agent tool to speak a short status/progress update while continuing work."""

from __future__ import annotations

from typing import Any, Callable

from .base import Tool, ToolResult


class AnnounceTool(Tool):
    name = "announce"
    description = (
        "Speak a short status message aloud to the user while continuing the current task, so the user "
        "understands what is happening during long multi-step work. Use it proactively before slow steps or "
        "when switching to a new stage of a long task (one short natural sentence in the user's language). "
        "Do not spam: only when the update is genuinely useful."
    )
    parameters = {
        "type": "object",
        "properties": {
            "text": {
                "type": "string",
                "description": "Short status message to say aloud (in the user's language).",
            }
        },
        "required": ["text"],
    }

    def __init__(self, options: dict[str, Any] | None = None):
        super().__init__(options)
        announce = self.options.get("_announce")
        self._announce: Callable[[str], None] | None = announce if callable(announce) else None

    def run(self, text: str) -> ToolResult:
        message = " ".join(str(text or "").split()).strip()
        if not message:
            raise ValueError("text must not be empty")
        if self._announce is not None:
            try:
                self._announce(message)
            except Exception:  # noqa: BLE001 - announcement must never break the task
                pass
        else:
            print(f"[announce] {message}", flush=True)
        return ToolResult(text=f"Announced to user: {message}")
