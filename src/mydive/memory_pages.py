"""Situational memory pages stored outside the main persistent memory.

Memory pages hold large thematic sections of memory that are only needed from
time to time, keeping the main memory (injected into every prompt) lean.  The
session only receives page titles/descriptions; full page content is read on
demand with the ``pages`` tool.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from .memory import MemoryStore, _merge_duplicate_entries, _normalize_entry, _similar_entries

DEFAULT_PAGES_DIR = ".mydive/memory_pages"
PAGE_INDEX_NAME = "index.json"
MIN_PAGE_CHARS = 160
MAX_PAGE_CHARS = 2_000_000


def _now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _slugify(value: Any) -> str:
    text = str(value or "").strip().lower().replace("ё", "е")
    slug = re.sub(r"[^\w]+", "-", text, flags=re.UNICODE).strip("-_")
    if not slug:
        slug = "page-" + hashlib.sha1(str(value or "").encode("utf-8")).hexdigest()[:8]
    return slug[:64]


def split_entries(content: Any) -> list[str]:
    """Split page text/content into normalized memory entries."""
    if content is None:
        return []
    raw_items: list[str] = []
    if isinstance(content, (list, tuple)):
        raw_items = [str(item) for item in content]
    else:
        raw_items = str(content).splitlines()
    entries: list[str] = []
    for raw in raw_items:
        line = str(raw).strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith(("- ", "* ")):
            line = line[2:].strip()
        item = _normalize_entry(line)
        if item:
            entries.append(item)
    return _merge_duplicate_entries(entries)


def _entries_chars(entries: list[str]) -> int:
    return sum(len(item) for item in entries)


class MemoryPageStore:
    """Persistent index + markdown files for situational memory pages."""

    def __init__(
        self,
        directory: str | Path,
        *,
        memory_store: MemoryStore | None = None,
        on_change: Callable[[], None] | None = None,
    ):
        self.directory = Path(directory).expanduser()
        self.index_path = self.directory / PAGE_INDEX_NAME
        self.memory_store = memory_store
        self.on_change = on_change

    def set_on_change(self, callback: Callable[[], None] | None) -> None:
        self.on_change = callback

    def _notify_change(self) -> None:
        if self.on_change is None:
            return
        try:
            self.on_change()
        except Exception:  # noqa: BLE001
            pass

    # --- index ----------------------------------------------------------
    def _load_pages(self) -> list[dict[str, Any]]:
        pages: list[dict[str, Any]] = []
        if self.index_path.is_file():
            try:
                data = json.loads(self.index_path.read_text(encoding="utf-8-sig"))
            except Exception:  # noqa: BLE001
                data = {}
            items = data.get("pages", []) if isinstance(data, dict) else data if isinstance(data, list) else []
            for item in items if isinstance(items, list) else []:
                if not isinstance(item, dict):
                    continue
                pid = _slugify(item.get("id") or item.get("title") or "")
                file_name = str(item.get("file") or f"{pid}.md")
                if not pid or not (self.directory / file_name).is_file():
                    continue
                meta = {
                    "id": pid,
                    "title": str(item.get("title") or pid).strip() or pid,
                    "description": str(item.get("description") or "").strip(),
                    "file": file_name,
                    "created_at": str(item.get("created_at") or ""),
                    "updated_at": str(item.get("updated_at") or ""),
                }
                if "entries" in item and "chars" in item:
                    try:
                        meta["entries"] = max(0, int(item.get("entries") or 0))
                        meta["chars"] = max(0, int(item.get("chars") or 0))
                    except (TypeError, ValueError):
                        meta.pop("entries", None)
                        meta.pop("chars", None)
                if "entries" not in meta:
                    entries = self._read_entries_by_meta(meta)
                    meta["entries"] = len(entries)
                    meta["chars"] = _entries_chars(entries)
                pages.append(meta)
        # Recover page files missing from a corrupted/removed index.
        known_files = {str(item.get("file") or "") for item in pages}
        if self.directory.is_dir():
            for file in sorted(self.directory.glob("*.md")):
                if file.name in known_files:
                    continue
                pid = _slugify(file.stem)
                title = pid
                first_line = ""
                try:
                    for line in file.read_text(encoding="utf-8-sig").splitlines():
                        if line.strip().startswith("# "):
                            first_line = line.strip()[2:].strip()
                            if first_line.lower().startswith("memory page:"):
                                first_line = first_line.split(":", 1)[1].strip()
                            break
                except OSError:
                    continue
                if first_line:
                    title = first_line
                recovered = {
                    "id": pid,
                    "title": title,
                    "description": "",
                    "file": file.name,
                    "created_at": "",
                    "updated_at": _now_iso(),
                }
                entries = self._read_entries_by_meta(recovered)
                recovered["entries"] = len(entries)
                recovered["chars"] = _entries_chars(entries)
                pages.append(recovered)
        return [dict(item) for item in pages]

    def _save_index(self, pages: list[dict[str, Any]]) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        payload = {"version": 1, "pages": pages}
        tmp = self.index_path.with_name(self.index_path.name + ".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.index_path)

    def _page_path(self, meta: dict[str, Any]) -> Path:
        return self.directory / str(meta.get("file") or f"{meta['id']}.md")

    def _read_entries_by_meta(self, meta: dict[str, Any]) -> list[str]:
        path = self._page_path(meta)
        if not path.is_file():
            return []
        entries: list[str] = []
        try:
            for raw in path.read_text(encoding="utf-8-sig").splitlines():
                line = raw.strip()
                if not line or line.startswith("#"):
                    continue
                if line.startswith(("- ", "* ")):
                    line = line[2:].strip()
                if line:
                    entries.append(line)
        except OSError:
            return []
        return entries

    def _write_page_entries(
        self,
        meta: dict[str, Any],
        entries: list[str],
        *,
        remove_from_main: bool = True,
    ) -> dict[str, Any]:
        cleaned = _merge_duplicate_entries(entries)
        self.directory.mkdir(parents=True, exist_ok=True)
        path = self._page_path(meta)
        title = str(meta.get("title") or meta["id"])
        lines = [f"# Memory page: {title}", ""]
        lines.extend(f"- {entry}" for entry in cleaned)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")
        os.replace(tmp, path)
        meta["entries"] = len(cleaned)
        meta["chars"] = _entries_chars(cleaned)
        removed_from_main = 0
        if remove_from_main and self.memory_store is not None and cleaned:
            removed_from_main = self._remove_from_memory(cleaned)
        return {
            "removed_from_main": removed_from_main,
            "entries": meta["entries"],
            "chars": meta["chars"],
        }

    def _remove_from_memory(self, entries: list[str]) -> int:
        store = self.memory_store
        if store is None:
            return 0
        try:
            items = store.load()
        except Exception:  # noqa: BLE001
            return 0
        kept = [
            item
            for item in items
            if not any(_similar_entries(item, entry) for entry in entries)
        ]
        removed = len(items) - len(kept)
        if removed:
            try:
                store.replace(kept)
            except Exception:  # noqa: BLE001
                return 0
        return removed

    def _metadata(self, meta: dict[str, Any], entries: list[str] | None = None) -> dict[str, Any]:
        if entries is not None:
            entry_count = len(entries)
            chars = _entries_chars(entries)
        else:
            entry_count = int(meta.get("entries") or 0)
            chars = int(meta.get("chars") or 0)
        return {
            "id": meta["id"],
            "title": meta.get("title") or meta["id"],
            "description": meta.get("description") or "",
            "entries": entry_count,
            "chars": chars,
            "created_at": meta.get("created_at") or "",
            "updated_at": meta.get("updated_at") or "",
        }

    def _find_page(self, page: str) -> tuple[int, dict[str, Any]] | None:
        needle = str(page or "").strip()
        if not needle:
            return None
        slug = _slugify(needle)
        lower = needle.lower()
        pages = self._load_pages()
        for index, meta in enumerate(pages):
            if meta["id"] == slug or meta["id"].lower() == lower:
                return index, meta
            if str(meta.get("title") or "").lower() == lower:
                return index, meta
        return None

    # --- public API -----------------------------------------------------
    def list_pages(self, query: str | None = None) -> list[dict[str, Any]]:
        needle = str(query or "").strip().lower()
        result: list[dict[str, Any]] = []
        for meta in self._load_pages():
            info = self._metadata(meta)
            if needle:
                haystack = f"{info['id']} {info['title']} {info['description']}".lower()
                if needle not in haystack:
                    continue
            result.append(info)
        return result

    def index_entries(self) -> list[str]:
        """Compact, content-free metadata lines used in the prompt/context updates."""
        lines: list[str] = []
        for meta in self._load_pages():
            desc = str(meta.get("description") or "").strip()
            title = str(meta.get("title") or meta["id"]).strip()
            label = title if title.lower() == meta["id"].lower() else f"{title} (`{meta['id']}`)"
            lines.append(
                f"- {label} — {desc} "
                f"({int(meta.get('entries') or 0)} facts, {int(meta.get('chars') or 0)} chars)"
            )
        return lines

    def as_prompt(self) -> str:
        lines = self.index_entries()
        if not lines:
            return ""
        header = [
            "## Memory pages (situational memory; titles/descriptions only, content NOT included)",
            "Pages hold large thematic memory kept out of main memory to save context. "
            "When a task or request relates to a page description, use `pages` action='read' to read that page fully. "
            "Never duplicate page content in main memory.",
        ]
        return "\n".join(header + lines)

    def read_page(self, page: str) -> dict[str, Any]:
        found = self._find_page(page)
        if found is None:
            raise ValueError(f"memory page {page!r} not found")
        _index, meta = found
        entries = self._read_entries_by_meta(meta)
        info = self._metadata(meta, entries)
        info["content"] = "\n".join(entries)
        return info

    def save_page(
        self,
        *,
        page: str | None = None,
        title: str | None = None,
        description: str | None = None,
        content: Any = None,
        remove_from_main: bool = True,
    ) -> dict[str, Any]:
        existing_found = self._find_page(page or title or "")
        pages = self._load_pages()
        entries = split_entries(content)
        if not entries and existing_found is not None:
            # Allow updating page metadata (title/description) without resending content.
            entries = _merge_duplicate_entries(self._read_entries_by_meta(existing_found[1]))
        if not entries:
            raise ValueError("page content must not be empty")
        chars = _entries_chars(entries)
        if chars > MAX_PAGE_CHARS:
            raise ValueError(f"page content is too large ({chars} chars; max {MAX_PAGE_CHARS})")
        if existing_found is not None:
            index, meta = existing_found
            if title is not None and str(title).strip():
                meta["title"] = " ".join(str(title).split()).strip()[:120]
            if description is not None and str(description).strip():
                meta["description"] = " ".join(str(description).split()).strip()[:400]
            if not meta.get("description"):
                raise ValueError("description is required for a memory page")
            pages[index] = meta
        else:
            raw_id = page or title
            pid = _slugify(raw_id)
            if any(item["id"] == pid for item in pages):
                raise ValueError(f"memory page id '{pid}' already exists")
            if not str(title or "").strip():
                raise ValueError("title is required for a new memory page")
            if not str(description or "").strip():
                raise ValueError("description is required for a new memory page")
            meta = {
                "id": pid,
                "title": " ".join(str(title).split()).strip()[:120],
                "description": " ".join(str(description).split()).strip()[:400],
                "file": f"{pid}.md",
                "created_at": _now_iso(),
                "updated_at": _now_iso(),
            }
            pages.append(meta)
        # Enforce substantial thematic pages; more entries can be added later.
        if chars < MIN_PAGE_CHARS:
            raise ValueError(
                f"memory page is too small ({chars} chars; minimum {MIN_PAGE_CHARS}); "
                "keep small facts in main memory or combine a larger thematic section into the page"
            )
        result = self._write_page_entries(meta, entries, remove_from_main=remove_from_main)
        meta["updated_at"] = _now_iso()
        self._save_index(pages)
        self._notify_change()
        info = self._metadata(meta, entries)
        info.update(result)
        return info

    def append_page(
        self,
        page: str,
        content: Any,
        *,
        description: str | None = None,
        remove_from_main: bool = True,
    ) -> dict[str, Any]:
        found = self._find_page(page)
        if found is None:
            raise ValueError(f"memory page {page!r} not found")
        index, meta = found
        entries = split_entries(content)
        if not entries:
            raise ValueError("content must not be empty")
        combined = _merge_duplicate_entries(self._read_entries_by_meta(meta) + entries)
        if _entries_chars(combined) > MAX_PAGE_CHARS:
            raise ValueError(f"page content is too large ({_entries_chars(combined)} chars; max {MAX_PAGE_CHARS})")
        if description is not None and str(description).strip():
            meta["description"] = " ".join(str(description).split()).strip()[:400]
        pages = self._load_pages()
        pages[index] = meta
        result = self._write_page_entries(meta, combined, remove_from_main=remove_from_main)
        meta["updated_at"] = _now_iso()
        self._save_index(pages)
        self._notify_change()
        info = self._metadata(meta, combined)
        info.update(result)
        return info

    def delete_page(self, page: str) -> dict[str, Any]:
        found = self._find_page(page)
        if found is None:
            raise ValueError(f"memory page {page!r} not found")
        index, meta = found
        pages = self._load_pages()
        pages.pop(index)
        try:
            self._page_path(meta).unlink(missing_ok=True)
        except OSError:
            pass
        self._save_index(pages)
        self._notify_change()
        return {"deleted": meta["id"], "title": meta.get("title") or meta["id"]}

    def move_entries_to_page(
        self,
        page: str | None,
        entries: list[str],
        *,
        title: str | None = None,
        description: str | None = None,
    ) -> dict[str, Any]:
        cleaned = split_entries(entries)
        if not cleaned:
            raise ValueError("no entries selected to move")
        found = self._find_page(page or title or "")
        pages = self._load_pages()
        if found is None:
            pid = _slugify(page or title)
            if any(item["id"] == pid for item in pages):
                raise ValueError(f"memory page id '{pid}' already exists")
            if not str(title or page or "").strip():
                raise ValueError("page or title is required")
            if not str(description or "").strip():
                raise ValueError("description is required for a new memory page")
            meta = {
                "id": pid,
                "title": " ".join(str(title or page).split()).strip()[:120],
                "description": " ".join(str(description).split()).strip()[:400],
                "file": f"{pid}.md",
                "created_at": _now_iso(),
                "updated_at": _now_iso(),
            }
            pages.append(meta)
            existing_entries: list[str] = []
        else:
            index, meta = found
            if title is not None and str(title).strip():
                meta["title"] = " ".join(str(title).split()).strip()[:120]
            if description is not None and str(description).strip():
                meta["description"] = " ".join(str(description).split()).strip()[:400]
            pages[index] = meta
            existing_entries = self._read_entries_by_meta(meta)
        combined = _merge_duplicate_entries(existing_entries + cleaned)
        if _entries_chars(combined) > MAX_PAGE_CHARS:
            raise ValueError(f"page content is too large ({_entries_chars(combined)} chars; max {MAX_PAGE_CHARS})")
        if _entries_chars(combined) < MIN_PAGE_CHARS:
            # Roll back a newly appended page metadata entry before failing.
            if found is None and pages and pages[-1]["id"] == meta["id"]:
                pages.pop()
            raise ValueError(
                f"memory page would be too small ({_entries_chars(combined)} chars; minimum {MIN_PAGE_CHARS}); "
                "keep small facts in main memory or combine a larger thematic section"
            )
        result = self._write_page_entries(meta, combined, remove_from_main=True)
        meta["updated_at"] = _now_iso()
        self._save_index(pages)
        self._notify_change()
        info = self._metadata(meta, combined)
        info.update(result)
        return info

    def move_from_memory(
        self,
        page: str | None,
        *,
        ids: list[str] | None = None,
        indices: list[int] | None = None,
        contents: list[str] | None = None,
        title: str | None = None,
        description: str | None = None,
    ) -> dict[str, Any]:
        if self.memory_store is None:
            raise RuntimeError("main memory store is not attached")
        from .memory import entry_id

        items = self.memory_store.load()
        selected: list[str] = []
        selected_indices: set[int] = set()
        for wanted_id in ids or []:
            wanted = str(wanted_id).strip().lower()
            for i, item in enumerate(items):
                if entry_id(item) == wanted:
                    selected_indices.add(i)
                    break
            else:
                raise ValueError(f"no memory entry with id '{wanted_id}'")
        for raw_index in indices or []:
            idx = int(raw_index) - 1
            if idx < 0 or idx >= len(items):
                raise ValueError(f"memory index {raw_index} is out of range")
            selected_indices.add(idx)
        for needle_value in contents or []:
            needle = _normalize_entry(needle_value).lower()
            for i, item in enumerate(items):
                if needle and (needle in item.lower() or item.lower() in needle):
                    selected_indices.add(i)
                    break
            else:
                raise ValueError(f"no memory entry matches {needle_value!r}")
        if not selected_indices:
            raise ValueError("ids, indices or contents is required to move main-memory entries")
        for i in sorted(selected_indices):
            selected.append(items[i])
        result = self.move_entries_to_page(
            page,
            selected,
            title=title,
            description=description,
        )
        # move_entries_to_page already removed all matching page entries (including
        # the selected ones) from main memory; avoid re-writing stale memory items.
        result["moved_from_memory"] = selected
        return result

    def move_from_page(
        self,
        from_page: str,
        to_page: str,
        *,
        indices: list[int] | None = None,
        contents: list[str] | None = None,
        description: str | None = None,
    ) -> dict[str, Any]:
        source_found = self._find_page(from_page)
        if source_found is None:
            raise ValueError(f"memory page {from_page!r} not found")
        source_index, source_meta = source_found
        entries = self._read_entries_by_meta(source_meta)
        target_found = self._find_page(to_page)
        if target_found is not None and target_found[0] == source_index:
            raise ValueError("source and target memory page must be different")
        selected: list[str] = []
        remaining: list[str] = []
        for i, entry in enumerate(entries, start=1):
            take = not indices and not contents
            if indices and i in {int(x) for x in indices}:
                take = True
            if contents:
                for needle_value in contents:
                    needle = _normalize_entry(needle_value).lower()
                    if needle and (needle in entry.lower() or entry.lower() in needle):
                        take = True
                        break
            if take:
                selected.append(entry)
            else:
                remaining.append(entry)
        if not selected:
            raise ValueError("no matching entries selected to move between pages")
        moved = self.move_entries_to_page(
            to_page,
            selected,
            description=description,
        )
        if remaining:
            pages = self._load_pages()
            # Re-resolve source metadata in case the target page was newly appended.
            source_now = next((p for p in pages if p["id"] == source_meta["id"]), None)
            if source_now is not None:
                self._write_page_entries(source_now, remaining, remove_from_main=False)
                source_now["updated_at"] = _now_iso()
                self._save_index(pages)
                self._notify_change()
        else:
            self.delete_page(source_meta["id"])
        moved["source_page"] = source_meta["id"]
        moved["source_remaining"] = len(remaining)
        return moved

    def remove_entries_from_pages(self, entries: list[str]) -> dict[str, Any]:
        """Remove matching entries from all pages (used when main memory save wins)."""
        cleaned = split_entries(entries)
        if not cleaned:
            return {"removed_entries": 0, "pages": []}
        pages = self._load_pages()
        removed_entries = 0
        changed_pages: list[str] = []
        kept_pages: list[dict[str, Any]] = []
        for meta in pages:
            existing = self._read_entries_by_meta(meta)
            kept = [
                item
                for item in existing
                if not any(_similar_entries(item, entry) for entry in cleaned)
            ]
            if len(kept) == len(existing):
                kept_pages.append(meta)
                continue
            removed_entries += len(existing) - len(kept)
            changed_pages.append(meta["id"])
            if not kept:
                try:
                    self._page_path(meta).unlink(missing_ok=True)
                except OSError:
                    pass
                continue
            self._write_page_entries(meta, kept, remove_from_main=False)
            meta["updated_at"] = _now_iso()
            kept_pages.append(meta)
        if removed_entries:
            self._save_index(kept_pages)
            self._notify_change()
        return {"removed_entries": removed_entries, "pages": changed_pages}

    def defragment_deterministic(self) -> dict[str, Any]:
        """Deduplicate/merge main memory and pages without dropping unique facts."""
        pages = self._load_pages()
        page_entries: list[tuple[dict[str, Any], list[str]]] = []
        all_page_entries: list[str] = []
        kept_pages: list[dict[str, Any]] = []
        released_to_memory: list[str] = []
        removed_page_duplicates = 0
        removed_pages = 0
        for meta in pages:
            entries = _merge_duplicate_entries(self._read_entries_by_meta(meta))
            unique: list[str] = []
            for entry in entries:
                if any(_similar_entries(entry, other) for other in all_page_entries):
                    removed_page_duplicates += 1
                    continue
                unique.append(entry)
                all_page_entries.append(entry)
            if not unique:
                try:
                    self._page_path(meta).unlink(missing_ok=True)
                except OSError:
                    pass
                removed_pages += 1
                continue
            if self.memory_store is not None and _entries_chars(unique) < MIN_PAGE_CHARS:
                # Avoid tiny pages: keep their facts in main memory instead of a page.
                released_to_memory.extend(unique)
                try:
                    self._page_path(meta).unlink(missing_ok=True)
                except OSError:
                    pass
                removed_pages += 1
                continue
            page_entries.append((meta, unique))
            kept_pages.append(meta)

        memory_items: list[str] = []
        removed_from_main = 0
        if self.memory_store is not None:
            memory_items = self.memory_store.load()
            kept_memory: list[str] = []
            merged_memory = _merge_duplicate_entries(memory_items + released_to_memory)
            removed_from_main += max(0, len(memory_items) - len(_merge_duplicate_entries(memory_items)))
            page_facts = [entry for _meta, entries in page_entries for entry in entries]
            for item in merged_memory:
                if any(_similar_entries(item, page_item) for page_item in page_facts):
                    removed_from_main += 1
                    continue
                kept_memory.append(item)
            if kept_memory != memory_items:
                self.memory_store.replace(kept_memory)
            memory_items = kept_memory

        pages_changed = bool(removed_pages)
        for meta, entries in page_entries:
            original = self._read_entries_by_meta(meta)
            if entries != original:
                self._write_page_entries(meta, entries, remove_from_main=False)
                meta["updated_at"] = _now_iso()
                pages_changed = True
        if kept_pages != pages or pages_changed:
            self._save_index(kept_pages)
        if removed_from_main or removed_page_duplicates or removed_pages:
            self._notify_change()
        return {
            "mode": "deterministic",
            "removed_from_main": removed_from_main,
            "removed_page_duplicates": removed_page_duplicates,
            "removed_pages": removed_pages,
            "released_to_memory": len(released_to_memory),
            "memory_count": len(memory_items),
            "pages": [
                self._metadata(meta, entries)
                for meta, entries in page_entries
            ],
        }

    def replace_all(self, memory_entries: list[str], pages: list[dict[str, Any]]) -> dict[str, Any]:
        """Apply a full defragmented layout (used by LLM summarization/defragmentation)."""
        old_pages = self._load_pages()
        old_files = {str(meta.get("file") or "") for meta in old_pages}
        cleaned_pages: list[dict[str, Any]] = []
        used_ids: set[str] = set()
        page_entries_all: list[str] = []
        for raw in pages if isinstance(pages, list) else []:
            if not isinstance(raw, dict):
                continue
            entries = _merge_duplicate_entries(split_entries(raw.get("entries") or raw.get("content") or ""))
            if not entries:
                continue
            pid = _slugify(raw.get("id") or raw.get("title") or "page")
            base = pid
            counter = 2
            while pid in used_ids:
                pid = f"{base}-{counter}"
                counter += 1
            used_ids.add(pid)
            title = " ".join(str(raw.get("title") or pid).split()).strip()[:120] or pid
            description = " ".join(str(raw.get("description") or "").split()).strip()[:400]
            chars = _entries_chars(entries)
            if chars < MIN_PAGE_CHARS:
                # Do not create tiny pages: move their facts back into main memory.
                memory_entries = list(memory_entries) + entries
                continue
            if not description:
                description = title
            meta = {
                "id": pid,
                "title": title,
                "description": description,
                "file": f"{pid}.md",
                "created_at": _now_iso(),
                "updated_at": _now_iso(),
            }
            # Remove content duplicated across pages.
            unique_entries: list[str] = []
            for entry in entries:
                if any(_similar_entries(entry, existing) for existing in page_entries_all):
                    continue
                unique_entries.append(entry)
                page_entries_all.append(entry)
            if not unique_entries:
                continue
            if _entries_chars(unique_entries) < MIN_PAGE_CHARS:
                memory_entries = list(memory_entries) + unique_entries
                continue
            cleaned_pages.append(meta)
            self._write_page_entries(meta, unique_entries, remove_from_main=False)

        # Deduplicate main memory: pages win when the same fact is duplicated.
        merged_memory = _merge_duplicate_entries(split_entries(memory_entries))
        final_memory: list[str] = []
        removed_duplicates = 0
        for item in merged_memory:
            if any(_similar_entries(item, page_item) for page_item in page_entries_all):
                removed_duplicates += 1
                continue
            final_memory.append(item)
        if self.memory_store is not None:
            self.memory_store.replace(final_memory)
        self._save_index(cleaned_pages)
        new_files = {str(meta.get("file") or "") for meta in cleaned_pages}
        for file_name in old_files - new_files:
            try:
                (self.directory / file_name).unlink(missing_ok=True)
            except OSError:
                pass
        self._notify_change()
        return {
            "mode": "llm",
            "removed_duplicates": removed_duplicates,
            "removed_page_duplicates": 0,
            "removed_pages": max(0, len(old_pages) - len(cleaned_pages)),
            "memory_count": len(final_memory),
            "pages": [
                self._metadata(meta, self._read_entries_by_meta(meta))
                for meta in cleaned_pages
            ],
        }
