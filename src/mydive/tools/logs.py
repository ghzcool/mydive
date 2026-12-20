"""Application log reading tool with tail and filter support."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ..log_files import tail_lines
from .base import Tool, ToolResult

LOG_TOOL_MAX_LINES = 5000
LOG_TOOL_MAX_CHARS = 12000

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
        # Read only the bounded tail so very large/external logs cannot slow the app.
        lines = tail_lines(target, LOG_TOOL_MAX_LINES + 1)
        file_truncated = len(lines) > LOG_TOOL_MAX_LINES
        if file_truncated:
            lines = lines[-LOG_TOOL_MAX_LINES:]
        total = len(lines)
        if filter:
            needle = str(filter) if case_sensitive else str(filter).lower()
            lines = [line for line in lines if (needle in line if case_sensitive else needle in line.lower())]
        matched = len(lines)
        tail_count = 100 if tail is None else int(tail)
        if tail_count > 0:
            lines = lines[-tail_count:]
        shown = lines[-tail_count:] if tail_count > 0 else lines
        # Bound the output characters too: long log lines must not flood the LLM context.
        char_budget = max(500, int(LOG_TOOL_MAX_CHARS))
        kept: list[str] = []
        used_chars = 0
        for line in reversed(shown):
            cost = len(line) + 1
            if used_chars + cost > char_budget:
                if not kept:
                    kept.append(line[-char_budget:])
                    used_chars = char_budget
                break
            kept.append(line)
            used_chars += cost
        kept.reverse()
        output_truncated = len(kept) < len(shown)
        header = [
            f"Log: {target}",
            f"Lines: total={total}, matched={matched}, shown={len(shown)}"
            + (f", tail={tail_count}" if tail_count > 0 else ", tail=all")
            + (f", file_truncated_to={LOG_TOOL_MAX_LINES}" if file_truncated else "")
            + (f", output_truncated={len(shown) - len(kept)} earlier lines/{char_budget} chars" if output_truncated else "")
            + (f", filter={filter!r}" if filter else ""),
        ]
        return ToolResult(text="\n".join(header + ["---"] + kept))
