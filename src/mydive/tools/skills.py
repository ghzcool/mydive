"""Agent tool for learned general skills."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ..memory import SkillStore
from .base import Tool, ToolResult


class SkillsTool(Tool):
    name = "skills"
    description = (
        "Store and manage general reusable skills learned while working. A skill is an abstract, "
        "task-independent technique, workflow rule or pitfall fix that helps with FUTURE different tasks "
        "(e.g. 'when resizing a screenshot, use the reported scale factor', not task-specific facts). "
        "NEVER include concrete names, paths, URLs, site/project specifics, user data or facts about the current task "
        "(use the memory tool for user facts/preferences). Use action='list' to review (stable [id] shown), "
        "action='search' with query, action='delete' by index/id/content (or batch ids/contents/indices), "
        "action='replace' by id/index/content with new_content, and action='clear' to erase all. "
        "Learned skills are included in the system prompt; near-duplicate skills are ignored."
    )
    parameters = {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": ["save", "list", "delete", "clear", "replace", "search"],
                "description": "Memory operation.",
            },
            "content": {
                "type": "string",
                "description": "General reusable skill text (save) or substring to match (delete/replace).",
            },
            "new_content": {
                "type": "string",
                "description": "New entry text for action='replace'.",
            },
            "index": {
                "type": "integer",
                "description": "1-based entry index for action='delete'/'replace'.",
            },
            "id": {
                "type": "string",
                "description": "Stable entry id from list/search for action='delete'/'replace'.",
            },
            "ids": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Batch delete entry ids.",
            },
            "contents": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Batch delete entries by substring matches.",
            },
            "indices": {
                "type": "array",
                "items": {"type": "integer"},
                "description": "Batch delete 1-based entry indices.",
            },
            "query": {
                "type": "string",
                "description": "Substring to search entries (action='search').",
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

    @staticmethod
    def _normalize(text: Any) -> str:
        return " ".join(str(text or "").split()).strip()

    def _find_index(self, items: list[str], *, id: str | None = None, index: int | None = None, content: str | None = None) -> int:
        from ..memory import entry_id

        if id:
            wanted = str(id).strip().lower()
            matches = [i for i, item in enumerate(items) if entry_id(item) == wanted]
            if not matches:
                raise ValueError(f"no entry with id '{id}'")
            return matches[0]
        if index is not None:
            idx = int(index)
            if idx < 1 or idx > len(items):
                raise ValueError(f"index {idx} is out of range (1..{len(items)})")
            return idx - 1
        if content:
            needle = self._normalize(content).lower()
            for i, item in enumerate(items):
                if needle and (needle in item.lower() or item.lower() in needle):
                    return i
            raise ValueError(f"no entry matches {content!r}")
        raise ValueError("index, id or content is required")

    def _format_items(self, items: list[str]) -> list[str]:
        from ..memory import entry_id

        return [f"{i}. {item}  [id: {entry_id(item)}]" for i, item in enumerate(items, start=1)]

    def run(
        self,
        action: str,
        content: str | None = None,
        index: int | None = None,
        id: str | None = None,  # noqa: A002 - tool schema name
        new_content: str | None = None,
        ids: list[str] | None = None,
        contents: list[str] | None = None,
        indices: list[int] | None = None,
        query: str | None = None,
    ) -> ToolResult:
        from ..memory import entry_id

        action = str(action).lower()
        if action == "save":
            if content is None or not str(content).strip():
                raise ValueError("content is required for action='save'")
            idx = self.store.save(str(content))
            return ToolResult(text=f"Saved general skill (#{idx}): {' '.join(str(content).split())}")
        items = self.store.load()
        if action == "list":
            if not items:
                return ToolResult(text="No learned skills yet.")
            return ToolResult(text="Learned general skills:\n" + "\n".join(self._format_items(items)))
        if action == "search":
            needle = self._normalize(query if query is not None else content).lower()
            if not needle:
                raise ValueError("query is required for action='search'")
            matches = [item for item in items if needle in item.lower()]
            if not matches:
                return ToolResult(text=f"No learned skills match {query or content!r}.")
            return ToolResult(text="Matching learned skills:\n" + "\n".join(self._format_items(matches)))
        if action == "delete":
            batch_requested = bool(ids or contents or indices)
            if batch_requested:
                targets: set[int] = set()
                for id_value in ids or []:
                    targets.add(self._find_index(items, id=str(id_value)))
                for text_value in contents or []:
                    targets.add(self._find_index(items, content=str(text_value)))
                for index_value in indices or []:
                    targets.add(self._find_index(items, index=int(index_value)))
                if not targets:
                    raise ValueError("no matching skills to delete")
                removed = [items[i] for i in sorted(targets)]
                self.store.replace([item for i, item in enumerate(items) if i not in targets])
                return ToolResult(
                    text=f"Deleted {len(removed)} learned skills: "
                    + "; ".join(f"{item} [id: {entry_id(item)}]" for item in removed)
                )
            if id:
                target_index = self._find_index(items, id=id)
                removed = self.store.delete(index=target_index + 1)
            else:
                removed = self.store.delete(index=index, content=content)
            return ToolResult(text=f"Deleted skill: {removed}")
        if action == "replace":
            if id is not None and str(id).strip():
                target_index = self._find_index(items, id=str(id))
            elif index is not None:
                target_index = self._find_index(items, index=index)
            else:
                target_index = self._find_index(items, content=content)
            updated_text = self._normalize(new_content)
            if not updated_text:
                raise ValueError("new_content is required for action='replace'")
            old_text = items[target_index]
            items[target_index] = updated_text
            self.store.replace(items)
            return ToolResult(
                text=(
                    f"Replaced skill #{target_index + 1} [id: {entry_id(old_text)}] "
                    f"with [id: {entry_id(updated_text)}]: {updated_text}"
                )
            )
        if action == "clear":
            count = self.store.clear()
            return ToolResult(text=f"Cleared {count} learned skills entries.")
        raise ValueError(f"Unsupported skills action: {action}")
