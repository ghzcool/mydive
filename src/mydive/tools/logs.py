"""Application log reading tool with tail and filter support."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .base import Tool, ToolResult

_LOG_FILES = {
    "activity": "activity.log",
    "desktop": "desktop.log",
    "crash": "crash.log",
    "selfcheck": "selfcheck.json",
    "update": "update/update.log",
}


class LogsTool(Tool):
    name = "logs"
    description = (
        "Read MyDive application logs without using the terminal. Choose a log (activity, desktop, crash, "
        "selfcheck, update), return the last tail lines and/or filter lines by substring. Use this to diagnose "
        "voice/service errors, context/compaction messages, cache-hit logs and update/install issues."
    )
    parameters = {
        "type": "object",
        "properties": {
            "name": {
                "type": "string",
                "enum": sorted(_LOG_FILES.keys()),
                "description": "Log to read (default activity).",
            },
            "tail": {
                "type": "integer",
                "description": "Return only the last N lines after filtering (default 100; 0 = all lines).",
            },
            "filter": {
                "type": "string",
                "description": "Optional case-insensitive substring filter (only matching lines are returned).",
            },
            "case_sensitive": {
                "type": "boolean",
                "description": "Case-sensitive filtering (default false).",
            },
            "path": {
                "type": "string",
                "description": "Optional explicit log file path override.",
            },
        },
        "required": [],
    }

    def __init__(self, options: dict[str, Any] | None = None):
        super().__init__(options)
        self._root = Path(str(self.options.get("_root", "."))).expanduser()

    def run(
        self,
        name: str = "activity",
        tail: int | None = 100,
        filter: str | None = None,
        case_sensitive: bool = False,
        path: str | None = None,
    ) -> ToolResult:
        if path:
            raw = str(path).strip().strip('"')
            target = Path(raw).expanduser()
            if not target.is_absolute():
                target = self._root / target
        else:
            key = str(name or "activity").strip().lower()
            if key not in _LOG_FILES:
                raise ValueError(f"unknown log '{name}'; available: {', '.join(sorted(_LOG_FILES))}")
            target = self._root / "logs" / _LOG_FILES[key]
        if not target.is_file():
            raise FileNotFoundError(f"log file not found: {target}")
        text = target.read_bytes().decode("utf-8", errors="replace")
        lines = text.splitlines()
        total = len(lines)
        if filter:
            needle = str(filter) if case_sensitive else str(filter).lower()
            lines = [line for line in lines if (needle in line if case_sensitive else needle in line.lower())]
        matched = len(lines)
        tail_count = 100 if tail is None else int(tail)
        if tail_count > 0:
            lines = lines[-tail_count:]
        shown = lines[-tail_count:] if tail_count > 0 else lines
        header = [
            f"Log: {target}",
            f"Lines: total={total}, matched={matched}, shown={len(shown)}"
            + (f", tail={tail_count}" if tail_count > 0 else ", tail=all")
            + (f", filter={filter!r}" if filter else ""),
        ]
        return ToolResult(text="\n".join(header + ["---"] + shown))
