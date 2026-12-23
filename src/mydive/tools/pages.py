"""Agent tool for situational long-term memory pages (memory outside the prompt)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ..config import Config
from ..memory import MemoryStore
from ..memory_pages import DEFAULT_PAGES_DIR, MemoryPageStore
from .base import Tool, ToolResult

DEFAULT_LLM_SESSION_ID = "mydive-pages-defrag"


class PagesTool(Tool):
    name = "pages"
    description = (
        "Situational/topic-specific memory pages kept outside main memory to save context. "
        "When saving memory, route permanent/always-needed facts to `memory` and situational/topic-specific "
        "facts here: use a matching page or create one as needed (`save` with page/title, a short purpose "
        "description and content; tiny pages are allowed; matching facts are removed from main memory). "
        "list/search show only titles/descriptions; read loads one page fully. "
        "append adds entries, move transfers main-memory entries (ids/indices/contents) or from_page "
        "entries into a page and removes them from the source, delete removes a page, defragment "
        "merges/deduplicates/compresses main memory and pages without losing facts (summarize=true "
        "uses the LLM). Store only durable future-useful facts; never duplicate page content in main memory."
    )
    parameters = {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": ["list", "read", "search", "save", "append", "move", "delete", "defragment"],
                "description": "Operation (default 'list').",
            },
            "page": {
                "type": "string",
                "description": "Page id or title (for read/append/move/delete; optional new id for save).",
            },
            "title": {"type": "string", "description": "Human-friendly page title (save/move; required for a new page)."},
            "description": {
                "type": "string",
                "description": "Short page description shown in the session index (required for a new page).",
            },
            "content": {
                "type": "string",
                "description": "Page facts/text for save/append (one entry per line; bullets accepted).",
            },
            "query": {"type": "string", "description": "Filter pages by id/title/description (action='search')."},
            "ids": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Main-memory entry ids to move into a page (action='move').",
            },
            "indices": {
                "type": "array",
                "items": {"type": "integer"},
                "description": "1-based main-memory entry indices to move into a page (action='move').",
            },
            "contents": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Substrings matching main-memory entries to move into a page (action='move').",
            },
            "from_page": {
                "type": "string",
                "description": "For action='move': move entries (or the whole page) from this memory page into `page`.",
            },
            "summarize": {
                "type": "boolean",
                "description": "For defragment: compress/reorganize with the LLM without losing facts (default false).",
            },
        },
        "required": ["action"],
    }

    def __init__(self, options: dict[str, Any] | None = None):
        super().__init__(options)
        self._cfg = self.options.get("_cfg")
        self._llm_factory = self.options.get("_llm_factory")
        self._llm_session_id = (
            str(self.options.get("_session_id") or DEFAULT_LLM_SESSION_ID).strip()
            or DEFAULT_LLM_SESSION_ID
        )
        root = Path(str(self.options.get("_root", "."))).expanduser()
        cfg = self._cfg
        memory_path = str(self.options.get("_memory_path") or "").strip()
        if memory_path:
            memory_file = Path(memory_path).expanduser()
            if not memory_file.is_absolute():
                memory_file = root / memory_file
        elif cfg is not None:
            from ..sync import resolve_store_paths

            memory_file = resolve_store_paths(cfg)["memory"]
        else:
            memory_file = root / ".mydive" / "memory.md"
        pages_dir_value = str(self.options.get("_pages_dir") or "").strip()
        if pages_dir_value:
            pages_dir = Path(pages_dir_value).expanduser()
            if not pages_dir.is_absolute():
                pages_dir = root / pages_dir
        elif cfg is not None:
            pages_dir = cfg.resolve_path(str(cfg.get("memory.pages_dir", DEFAULT_PAGES_DIR) or DEFAULT_PAGES_DIR))
        else:
            pages_dir = root / DEFAULT_PAGES_DIR

        def memory_changed() -> None:
            if cfg is not None and bool(cfg.get("sync.on_change", True)):
                try:
                    from ..sync import schedule_document_push

                    schedule_document_push(cfg, "memory")
                except Exception:  # noqa: BLE001
                    pass

        self.memory_store = MemoryStore(memory_file, on_change=memory_changed if cfg is not None else None)
        self.store = MemoryPageStore(pages_dir, memory_store=self.memory_store)

    def _format_pages(self, pages: list[dict[str, Any]]) -> str:
        if not pages:
            return "Memory pages: none."
        lines = [f"Memory pages ({len(pages)}):"]
        for info in pages:
            title = str(info.get("title") or info.get("id") or "")
            desc = str(info.get("description") or "")
            lines.append(
                f"- {info['id']} — {title}: {desc} ({info.get('entries', 0)} facts, {info.get('chars', 0)} chars)"
            )
        return "\n".join(lines)

    def _defragment_llm(self) -> dict[str, Any]:
        cfg = self._cfg
        if cfg is None and not callable(self._llm_factory):
            raise RuntimeError("LLM is not configured for summarized defragmentation")
        llm = self._llm_factory(cfg) if callable(self._llm_factory) else None
        if llm is None:
            from ..llm import create_llm

            llm = create_llm(cfg)
        memory_items = self.memory_store.load()
        pages_payload: list[dict[str, Any]] = []
        for info in self.store.list_pages():
            read = self.store.read_page(info["id"])
            pages_payload.append(
                {
                    "id": info["id"],
                    "title": info["title"],
                    "description": info["description"],
                    "entries": [line for line in str(read.get("content") or "").splitlines() if line.strip()],
                }
            )
        system_prompt = (
            "You defragment the assistant's persistent memory and separate memory pages without losing any "
            "information. Preserve every distinct fact, name, preference, number, path, rule and instruction; "
            "only merge duplicates, compress wording, reorder logically and group related facts. Keep core "
            "identity/preferences/constantly needed facts in 'memory'. Keep situational/topic-specific sections "
            "in 'pages' (create a page as needed; any page size including small focused pages is allowed; "
            "description required; do not duplicate page facts in 'memory'). Return ONLY valid JSON: "
            '{"memory":["..."],"pages":[{"id":"...","title":"...","description":"...","entries":["..."]}]}'
        )
        payload = json.dumps({"memory": memory_items, "pages": pages_payload}, ensure_ascii=False)
        response = llm.complete(
            [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": payload},
            ],
            tools=[],
            session_id=self._llm_session_id,
        )
        content = str(getattr(response, "content", "") or "").strip()
        if content.startswith("```"):
            content = content.strip("`")
            if content.lower().startswith("json"):
                content = content[4:].strip()
        try:
            data = json.loads(content)
        except Exception:
            start = content.find("{")
            end = content.rfind("}")
            if start < 0 or end <= start:
                raise ValueError("LLM returned no JSON object for memory defragmentation")
            data = json.loads(content[start : end + 1])
        if not isinstance(data, dict):
            raise ValueError("LLM defragmentation response must be a JSON object")
        from ..memory_pages import split_entries

        memory_raw = data.get("memory")
        memory_entries = (
            split_entries(memory_raw)
            if isinstance(memory_raw, str)
            else list(memory_raw or [])
        )
        pages_raw = data.get("pages")
        return self.store.replace_all(
            memory_entries,
            pages_raw if isinstance(pages_raw, list) else [],
        )

    def run(
        self,
        action: str = "list",
        page: str | None = None,
        title: str | None = None,
        description: str | None = None,
        content: str | None = None,
        query: str | None = None,
        ids: list[str] | None = None,
        indices: list[int] | None = None,
        contents: list[str] | None = None,
        from_page: str | None = None,
        summarize: bool = False,
    ) -> ToolResult:
        op = str(action or "list").strip().lower()
        if op in {"list", "ls"}:
            query_filter = str(query or "").strip() or None
            return ToolResult(text=self._format_pages(self.store.list_pages(query_filter)))
        if op in {"search", "find"}:
            needle = str(query or "").strip()
            if not needle:
                raise ValueError("query is required for pages action='search'")
            pages = self.store.list_pages(needle)
            if not pages:
                return ToolResult(text=f"No memory pages match {needle!r}.")
            return ToolResult(text=self._format_pages(pages))
        if op in {"read", "get", "show"}:
            if not str(page or "").strip():
                raise ValueError("page is required for pages action='read'")
            info = self.store.read_page(str(page))
            header = (
                f"Memory page: {info['id']} — {info['title']}\n"
                f"Description: {info['description']}\n"
                f"Facts: {info['entries']}, chars: {info['chars']}, updated: {info['updated_at']}"
            )
            return ToolResult(text=header + "\n---\n" + str(info.get("content") or ""))
        if op in {"save", "create", "replace", "write", "update"}:
            if not str(content or "").strip() and not str(page or "").strip():
                raise ValueError("content is required for pages action='save'")
            info = self.store.save_page(
                page=page,
                title=title,
                description=description,
                content=content,
            )
            return ToolResult(text=json.dumps({"saved": info}, ensure_ascii=False, indent=2))
        if op in {"append", "add"}:
            if not str(page or "").strip():
                raise ValueError("page is required for pages action='append'")
            if not str(content or "").strip():
                raise ValueError("content is required for pages action='append'")
            info = self.store.append_page(str(page), content, description=description)
            return ToolResult(text=json.dumps({"appended": info}, ensure_ascii=False, indent=2))
        if op in {"move", "transfer"}:
            target = str(page or "").strip()
            if not target:
                raise ValueError("page is required for pages action='move'")
            source_page = str(from_page or "").strip()
            if source_page:
                # Moving the whole page or selected entries from one page to another.
                page_indices = [int(x) for x in (indices or [])]
                page_contents = [str(x) for x in (contents or [])]
                if ids:
                    source_info = self.store.read_page(source_page)
                    entries = [line for line in str(source_info.get("content") or "").splitlines() if line]
                    from ..memory import entry_id

                    wanted = {str(x).strip().lower() for x in ids}
                    id_indices = [i + 1 for i, entry in enumerate(entries) if entry_id(entry) in wanted]
                    if not id_indices:
                        raise ValueError("no source page entries match the given ids")
                    page_indices = sorted(set(page_indices + id_indices))
                info = self.store.move_from_page(
                    source_page,
                    target,
                    indices=page_indices or None,
                    contents=page_contents or None,
                    description=description,
                )
                return ToolResult(text=json.dumps({"moved": info}, ensure_ascii=False, indent=2))
            info = self.store.move_from_memory(
                target,
                ids=ids,
                indices=indices,
                contents=contents,
                title=title,
                description=description,
            )
            return ToolResult(text=json.dumps({"moved": info}, ensure_ascii=False, indent=2))
        if op in {"delete", "remove"}:
            if not str(page or "").strip():
                raise ValueError("page is required for pages action='delete'")
            return ToolResult(text=json.dumps(self.store.delete_page(str(page)), ensure_ascii=False))
        if op in {"defragment", "defrag", "compress", "compact", "summarize", "organize"}:
            if bool(summarize):
                try:
                    result = self._defragment_llm()
                except Exception as exc:  # noqa: BLE001 - fall back to safe deterministic defrag
                    result = self.store.defragment_deterministic()
                    result["llm_error"] = f"{type(exc).__name__}: {exc}"
            else:
                result = self.store.defragment_deterministic()
            return ToolResult(text=json.dumps({"defragmented": result}, ensure_ascii=False, indent=2))
        raise ValueError(f"Unsupported pages action: {action}")
