"""Agent tool for persistent user memory."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ..memory import MemoryStore
from .base import Tool, ToolResult


class MemoryTool(Tool):
    name = "memory"
    description = (
        "Persistent memory that survives sessions and context compaction. Use action='save' whenever "
        "the user asks to remember something: their name, preferences, persona/role-play style, "
        "how to address them, grammar/gender preferences, etc. Use action='list' to review, "
        "action='delete' (index or content substring) to remove an entry, action='clear' to erase all. "
        "Saved entries are automatically injected into the system prompt at the start of a session "
        "and after compaction, so always follow them (e.g. use the saved name, and if a female persona "
        "was requested, use feminine grammatical forms such as 'я запомнила'/'я рада')."
    )
    parameters = {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": ["save", "list", "delete", "clear"],
                "description": "Memory operation.",
            },
            "content": {
                "type": "string",
                "description": "Fact/preference to remember (action='save') or substring to remove (action='delete').",
            },
            "index": {
                "type": "integer",
                "description": "1-based memory entry index for action='delete'.",
            },
        },
        "required": ["action"],
    }

    def __init__(self, options: dict[str, Any] | None = None):
        super().__init__(options)
        root = Path(str(self.options.get("_root", "."))).expanduser()
        path = Path(str(self.options.get("path", ".mydive/memory.md"))).expanduser()
        if not path.is_absolute():
            path = root / path
        cfg = self.options.get("_cfg")

        def on_change() -> None:
            if cfg is not None and bool(cfg.get("sync.on_change", True)):
                try:
                    from ..sync import schedule_document_push

                    schedule_document_push(cfg, "memory")
                except Exception:  # noqa: BLE001
                    pass

        self.store = MemoryStore(path, on_change=on_change if cfg is not None else None)

    def run(self, action: str, content: str | None = None, index: int | None = None) -> ToolResult:
        action = str(action).lower()
        if action == "save":
            if content is None or not str(content).strip():
                raise ValueError("content is required for action='save'")
            idx = self.store.save(str(content))
            return ToolResult(text=f"Saved to persistent memory (#{idx}): {' '.join(str(content).split())}")
        if action == "list":
            items = self.store.load()
            if not items:
                return ToolResult(text="Persistent memory is empty.")
            lines = [f"{i}. {item}" for i, item in enumerate(items, start=1)]
            return ToolResult(text="Persistent memory:\n" + "\n".join(lines))
        if action == "delete":
            removed = self.store.delete(index=index, content=content)
            return ToolResult(text=f"Deleted memory entry: {removed}")
        if action == "clear":
            count = self.store.clear()
            return ToolResult(text=f"Cleared {count} persistent memory entries.")
        raise ValueError(f"Unsupported memory action: {action}")
