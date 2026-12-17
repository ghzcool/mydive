"""Agent tool for auto-learned, reusable general skills."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ..memory import SkillStore
from .base import Tool, ToolResult


class SkillsTool(Tool):
    name = "skills"
    description = (
        "Store and manage general reusable skills learned while working. A skill is an abstract, "
        "task-independent technique, workflow rule or pitfall fix that will help with FUTURE different tasks "
        "(for example: 'when resizing a screenshot, use the reported scale factor', not task-specific facts). "
        "NEVER include concrete details such as names, paths, URLs, site/project specifics, user data or facts "
        "about the current task (use the memory tool for user facts/preferences). Use action='save' to record "
        "one concise general skill; action='list', 'delete' (index or substring), 'clear' to manage them. "
        "Learned skills are injected into the system prompt automatically."
    )
    parameters = {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": ["save", "list", "delete", "clear"],
                "description": "Skills operation.",
            },
            "content": {
                "type": "string",
                "description": "General reusable skill (action='save') or substring to remove (action='delete').",
            },
            "index": {
                "type": "integer",
                "description": "1-based skill entry index for action='delete'.",
            },
        },
        "required": ["action"],
    }

    def __init__(self, options: dict[str, Any] | None = None):
        super().__init__(options)
        root = Path(str(self.options.get("_root", "."))).expanduser()
        path = Path(str(self.options.get("path", ".mydive/skills.md"))).expanduser()
        if not path.is_absolute():
            path = root / path
        cfg = self.options.get("_cfg")

        def on_change() -> None:
            if cfg is not None and bool(cfg.get("sync.on_change", True)):
                try:
                    from ..sync import schedule_document_push

                    schedule_document_push(cfg, "skills")
                except Exception:  # noqa: BLE001
                    pass

        self.store = SkillStore(path)
        self.store.set_on_change(on_change if cfg is not None else None)

    def run(self, action: str, content: str | None = None, index: int | None = None) -> ToolResult:
        action = str(action).lower()
        if action == "save":
            if content is None or not str(content).strip():
                raise ValueError("content is required for action='save'")
            idx = self.store.save(str(content))
            return ToolResult(text=f"Saved general skill (#{idx}): {' '.join(str(content).split())}")
        if action == "list":
            items = self.store.load()
            if not items:
                return ToolResult(text="No learned skills yet.")
            lines = [f"{i}. {item}" for i, item in enumerate(items, start=1)]
            return ToolResult(text="Learned general skills:\n" + "\n".join(lines))
        if action == "delete":
            removed = self.store.delete(index=index, content=content)
            return ToolResult(text=f"Deleted skill: {removed}")
        if action == "clear":
            count = self.store.clear()
            return ToolResult(text=f"Cleared {count} learned skills.")
        raise ValueError(f"Unsupported skills action: {action}")
