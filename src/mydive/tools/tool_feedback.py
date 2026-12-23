"""Agent tool for recording feedback about how tools work and how they could improve."""

from __future__ import annotations

import json
import threading
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from .base import Tool, ToolResult

DEFAULT_FEEDBACK_PATH = ".mydive/tool_feedback.jsonl"
_FEEDBACK_LOCK = threading.Lock()
_CATEGORIES = ("bug", "friction", "improvement", "idea", "praise", "other")


def _clean(value: Any, limit: int) -> str:
    return " ".join(str(value or "").split()).strip()[:limit]


class ToolFeedbackTool(Tool):
    name = "tool_feedback"
    description = (
        "Record feedback about how one of your tools works and how it could be improved. "
        "Use when a tool misbehaves, is confusing, lacks a needed capability, feels slow/awkward, "
        "works especially well, or when the user asks to report/improve tools. Each call appends "
        "one JSON record (timestamp, tool, category, observation, suggestion, context) to the "
        "local tool feedback file (.mydive/tool_feedback.jsonl by default); it does not change "
        "tool behavior immediately and is not for saving task results or user facts."
    )
    parameters = {
        "type": "object",
        "properties": {
            "tool": {
                "type": "string",
                "description": "Affected tool name (e.g. 'shell', 'browser', 'pages'), or 'general' for overall workflow.",
            },
            "observation": {
                "type": "string",
                "description": "How the tool behaved and what was notable, wrong, confusing or could be better.",
            },
            "suggestion": {
                "type": "string",
                "description": "Concrete improvement idea (optional but recommended).",
            },
            "category": {
                "type": "string",
                "enum": list(_CATEGORIES),
                "description": "Feedback type (default 'improvement').",
            },
            "context": {
                "type": "string",
                "description": "Optional task, arguments, error text or environment context.",
            },
        },
        "required": ["tool", "observation"],
    }

    def __init__(self, options: dict[str, Any] | None = None):
        super().__init__(options)
        root = Path(str(self.options.get("_root", "."))).expanduser()
        path = Path(str(self.options.get("path", DEFAULT_FEEDBACK_PATH))).expanduser()
        if not path.is_absolute():
            path = root / path
        self.path = path

    def run(
        self,
        tool: str,
        observation: str,
        suggestion: str = "",
        category: str = "improvement",
        context: str = "",
    ) -> ToolResult:
        tool_name = _clean(tool, 80).lower()
        if not tool_name:
            raise ValueError("tool is required")
        observation_text = _clean(observation, 4000)
        if not observation_text:
            raise ValueError("observation is required")
        category_name = _clean(category, 32).lower() or "improvement"
        if category_name not in _CATEGORIES:
            raise ValueError(
                f"unsupported category '{category_name}'; use one of: {', '.join(_CATEGORIES)}"
            )
        record = {
            "id": uuid.uuid4().hex[:12],
            "timestamp": datetime.now().isoformat(timespec="seconds"),
            "tool": tool_name,
            "category": category_name,
            "observation": observation_text,
            "suggestion": _clean(suggestion, 2000),
            "context": _clean(context, 2000),
        }
        line = json.dumps(record, ensure_ascii=False)
        with _FEEDBACK_LOCK:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8", newline="\n") as handle:
                handle.write(line + "\n")
        return ToolResult(
            text=(
                f"Recorded tool feedback #{record['id']} for '{tool_name}' ({category_name}) "
                f"in {self.path}"
            )
        )
