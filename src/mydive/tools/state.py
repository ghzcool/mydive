"""Lightweight runtime state inspection tool."""

from __future__ import annotations

import json
from typing import Any

from ..speech import get_speech_coordinator
from .base import Tool, ToolResult


class StateTool(Tool):
    name = "state"
    description = (
        "Inspect the assistant runtime state before deciding whether to speak: current state "
        "(waiting_wake/listening/thinking/acting/speaking), is_speaking (actual TTS playback active), the current "
        "spoken text/owner, speech queue_length, remaining_s, recently spoken texts, whether the user's voice input is "
        "being recorded, current tool, and pending child-session reports/running child sessions. "
        "Use this to avoid starting a second narration or repeating something already voiced."
    )
    parameters = {
        "type": "object",
        "properties": {},
    }

    def __init__(self, options: dict[str, Any] | None = None):
        super().__init__(options)
        self._provider = self.options.get("_state_provider")

    def run(self, **kwargs: Any) -> ToolResult:
        info: dict[str, Any] = {}
        provider = self._provider
        if callable(provider):
            try:
                raw = provider()
                if isinstance(raw, dict):
                    info.update(raw)
            except Exception as exc:  # noqa: BLE001 - state must be resilient
                info["provider_error"] = f"{type(exc).__name__}: {exc}"
        coordinator = get_speech_coordinator()
        speech = coordinator.status()
        info["speech"] = speech
        info.setdefault("speaking", bool(speech.get("is_speaking")))
        info.setdefault("is_speaking", bool(speech.get("is_speaking")))
        info.setdefault("current_speech", str(speech.get("current_text") or ""))
        info.setdefault("speech_owner", str(speech.get("owner") or ""))
        info.setdefault("speech_queue", int(speech.get("queue") or 0))
        info.setdefault("speech_queue_length", int(speech.get("queue_length") or 0))
        info.setdefault("speech_remaining_s", speech.get("remaining_s"))
        info.setdefault("state", "unknown")
        info.setdefault("recording_voice_input", False)
        info.setdefault("pending_child_reports", 0)
        info.setdefault("child_sessions_running", 0)
        info.setdefault("current_tool", "")
        return ToolResult(text=json.dumps(info, ensure_ascii=False, indent=2))
