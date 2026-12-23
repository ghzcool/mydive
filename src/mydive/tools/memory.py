"""Agent tool for persistent user memory."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ..memory import MemoryStore
from .base import Tool, ToolResult


class MemoryTool(Tool):
    name = "memory"
    description = (
        "Persistent main memory (small core permanent facts) that survives sessions and compaction. "
        "When saving memory, decide where it belongs: permanent/always-needed facts (name, preferences, "
        "persona/style, grammar/gender, frequent facts) -> main memory action='save'; situational or "
        "topic-specific facts -> appropriate memory page via `pages` action='save'/'append' (create a page "
        "with title + purpose description when none fits). Only durable future-useful facts, not transient "
        "task state. Actions: save, list, search(query), delete(id/index/content or batch ids/contents/indices), "
        "replace(id/index/content + new_content), clear, batch. Duplicates/near-duplicates merge."
    )
    parameters = {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": ["save", "list", "delete", "clear", "replace", "search", "batch"],
                "description": "Operation (use 'batch' with operations list for several save/delete/replace calls).",
            },
            "operations": {
                "type": "array",
                "description": "For action='batch': list of operations {action:'save'|'delete'|'replace'|'search'|'list', content?, new_content?, id?, index?, ids?, contents?, indices?, query?}.",
                "items": {"type": "object"},
            },
            "content": {
                "type": "string",
                "description": "Fact/preference to remember (save) or substring to match (delete/replace).",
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
        self._page_store = None
        pages_dir_value = str(self.options.get("_pages_dir") or "").strip()
        if pages_dir_value:
            from ..memory_pages import MemoryPageStore

            pages_dir = Path(pages_dir_value).expanduser()
            if not pages_dir.is_absolute():
                pages_dir = root / pages_dir
            self._page_store = MemoryPageStore(pages_dir)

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
        operations: list[dict[str, Any]] | None = None,
    ) -> ToolResult:
        from ..memory import entry_id

        action = str(action).lower()
        if action == "batch":
            if not isinstance(operations, list) or not operations:
                raise ValueError("operations must be a non-empty list for action='batch'")
            if len(operations) > 100:
                raise ValueError("too many batch operations (max 100)")
            lines: list[str] = []
            errors = 0
            for index, op in enumerate(operations, start=1):
                if not isinstance(op, dict):
                    errors += 1
                    lines.append(f"{index}. invalid operation (expected object)")
                    continue
                op_action = str(op.get("action") or "").strip().lower()
                if op_action not in {"save", "delete", "replace", "search", "list"}:
                    errors += 1
                    lines.append(f"{index}. {op_action or '?'}: Error: unsupported batch action")
                    continue
                try:
                    result = self.run(
                        action=op_action,
                        content=op.get("content"),
                        new_content=op.get("new_content"),
                        index=op.get("index"),
                        id=op.get("id"),
                        ids=op.get("ids"),
                        contents=op.get("contents"),
                        indices=op.get("indices"),
                        query=op.get("query"),
                    )
                    if result.is_error:
                        errors += 1
                    lines.append(f"{index}. {op_action}: {result.text}")
                except Exception as exc:  # noqa: BLE001
                    errors += 1
                    lines.append(f"{index}. {op_action}: Error: {type(exc).__name__}: {exc}")
            header = f"Batch memory operations: {len(operations)} executed, errors={errors}."
            return ToolResult(text=header + "\n" + "\n".join(lines), is_error=bool(errors))
        if action == "save":
            if content is None or not str(content).strip():
                raise ValueError("content is required for action='save'")
            idx = self.store.save(str(content))
            items = self.store.load()
            stored = items[idx - 1] if 0 < idx <= len(items) else self._normalize(content)
            note = ""
            if self._page_store is not None:
                dedup = self._page_store.remove_entries_from_pages([stored])
                if dedup.get("removed_entries"):
                    note = " (removed duplicate from page(s): " + ", ".join(dedup.get("pages") or []) + ")"
            return ToolResult(text=f"Saved to persistent memory (#{idx}): {stored}{note}")
        items = self.store.load()
        if action == "list":
            if not items:
                return ToolResult(text="Persistent memory is empty.")
            return ToolResult(text="Persistent memory:\n" + "\n".join(self._format_items(items)))
        if action == "search":
            needle = self._normalize(query if query is not None else content).lower()
            if not needle:
                raise ValueError("query is required for action='search'")
            matches = [item for item in items if needle in item.lower()]
            if not matches:
                return ToolResult(text=f"No persistent memory entries match {query or content!r}.")
            return ToolResult(text="Matching persistent memory:\n" + "\n".join(self._format_items(matches)))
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
                    raise ValueError("no matching memory entries to delete")
                removed = [items[i] for i in sorted(targets)]
                self.store.replace([item for i, item in enumerate(items) if i not in targets])
                return ToolResult(
                    text=f"Deleted {len(removed)} persistent memory entries: "
                    + "; ".join(f"{item} [id: {entry_id(item)}]" for item in removed)
                )
            if id:
                target_index = self._find_index(items, id=id)
                removed = self.store.delete(index=target_index + 1)
            else:
                removed = self.store.delete(index=index, content=content)
            return ToolResult(text=f"Deleted memory entry: {removed}")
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
            if self._page_store is not None:
                self._page_store.remove_entries_from_pages([old_text, updated_text])
            return ToolResult(
                text=(
                    f"Replaced memory entry #{target_index + 1} [id: {entry_id(old_text)}] "
                    f"with [id: {entry_id(updated_text)}]: {updated_text}"
                )
            )
        if action == "clear":
            count = self.store.clear()
            return ToolResult(text=f"Cleared {count} persistent memory entries.")
        raise ValueError(f"Unsupported memory action: {action}")
