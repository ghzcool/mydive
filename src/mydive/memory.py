"""Persistent user memory and auto-learned general skills stored as small markdown lists."""

from __future__ import annotations

import difflib
import hashlib
import re
from pathlib import Path
from typing import Callable

HEADER = "# MyDive persistent memory"
SKILLS_HEADER = "# MyDive learned skills"


def entry_id(text: str) -> str:
    """Stable short id derived from normalized entry text (for list/search/delete/replace)."""
    norm = " ".join(str(text or "").lower().replace("ё", "е").split())
    return hashlib.sha1(norm.encode("utf-8")).hexdigest()[:8]


def _normalize_entry(text: str) -> str:
    return " ".join(str(text or "").split()).strip()


def _similar_entries(first: str, second: str) -> bool:
    a = " ".join(str(first or "").lower().replace("ё", "е").split())
    b = " ".join(str(second or "").lower().replace("ё", "е").split())
    if not a or not b:
        return False
    if a == b:
        return True
    if min(len(a), len(b)) < 12:
        return False
    return difflib.SequenceMatcher(None, a, b).ratio() >= 0.88


def _merge_duplicate_entries(items: list[str]) -> list[str]:
    """Deduplicate exact/near-duplicate entries, keeping the most complete wording."""
    merged: list[str] = []
    for raw in items:
        item = _normalize_entry(raw)
        if not item:
            continue
        match_index: int | None = None
        for index, existing in enumerate(merged):
            if _similar_entries(existing, item):
                match_index = index
                break
        if match_index is None:
            merged.append(item)
            continue
        existing = merged[match_index]
        # Merge duplicates into one complete entry (prefer the longer/more detailed text).
        if len(item) > len(existing):
            merged[match_index] = item
    return merged


class MemoryStore:
    """Read/write important facts and preferences that survive sessions and compaction."""

    def __init__(self, path: str | Path, header: str = HEADER, on_change: Callable[[], None] | None = None):
        self.path = Path(path).expanduser()
        self.header = header
        self.on_change = on_change

    def set_on_change(self, callback: Callable[[], None] | None) -> None:
        self.on_change = callback

    def _notify_change(self) -> None:
        if self.on_change is None:
            return
        try:
            self.on_change()
        except Exception:  # noqa: BLE001 - sync hooks must not break memory writes
            pass

    def load(self) -> list[str]:
        if not self.path.is_file():
            return []
        items: list[str] = []
        for raw in self.path.read_text(encoding="utf-8-sig").splitlines():
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith(("- ", "* ")):
                line = line[2:].strip()
            if line:
                items.append(line)
        return items

    def _write(self, items: list[str]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        lines = [self.header, ""]
        lines.extend(f"- {item}" for item in items)
        self.path.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")
        self._notify_change()

    def replace(self, items: list[str]) -> list[str]:
        """Replace the whole list with normalized unique/merged entries."""
        cleaned = _merge_duplicate_entries(items)
        self._write(cleaned)
        return cleaned

    def save(self, text: str) -> int:
        item = _normalize_entry(text)
        if not item:
            raise ValueError("memory content must not be empty")
        original = self.load()
        items = _merge_duplicate_entries(original)
        for index, existing in enumerate(items):
            if _similar_entries(existing, item):
                # Merge duplicates on save: keep the more detailed wording in place.
                if len(item) > len(existing):
                    items[index] = item
                if items != original:
                    self._write(items)
                return index + 1
        items.append(item)
        self._write(items)
        return len(items)

    def delete(self, index: int | None = None, content: str | None = None) -> str:
        items = self.load()
        if not items:
            raise ValueError("memory is empty")
        removed: str | None = None
        if index is not None:
            idx = int(index)
            if idx < 1 or idx > len(items):
                raise ValueError(f"memory index {idx} is out of range (1..{len(items)})")
            removed = items.pop(idx - 1)
        elif content:
            needle = " ".join(str(content).split()).strip().lower()
            for i, item in enumerate(items):
                if needle and (needle in item.lower() or item.lower() in needle):
                    removed = items.pop(i)
                    break
            if removed is None:
                raise ValueError(f"no memory entry matches {content!r}")
        else:
            raise ValueError("index or content is required for delete")
        self._write(items)
        return removed

    def clear(self) -> int:
        count = len(self.load())
        self._write([])
        return count

    def as_prompt(self) -> str:
        items = self.load()
        if not items:
            return ""
        lines = [
            "## Saved memory (persistent across sessions)",
            "The user saved the following facts and preferences. Remember and follow them in every reply "
            "(including name, persona, speaking style and grammatical gender/endings):",
        ]
        lines.extend(f"- {item}" for item in items)
        return "\n".join(lines)


class SkillStore(MemoryStore):
    """General, reusable, task-agnostic skills auto-learned while working."""

    def __init__(self, path: str | Path):
        super().__init__(path, header=SKILLS_HEADER)

    def save(self, text: str) -> int:
        item = _normalize_entry(text)
        if not item:
            raise ValueError("skill content must not be empty")
        return super().save(item)

    def as_prompt(self) -> str:
        items = self.load()
        if not items:
            return ""
        lines = [
            "## Learned general skills (reusable across tasks)",
            "These abstract skills were learned from earlier work. Apply them whenever they are relevant "
            "to a new task; they intentionally contain no task-specific details:",
        ]
        lines.extend(f"- {item}" for item in items)
        return "\n".join(lines)
