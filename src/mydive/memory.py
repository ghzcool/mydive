"""Persistent user memory and auto-learned general skills stored as small markdown lists."""

from __future__ import annotations

import difflib
import hashlib
import re
from pathlib import Path
from typing import Callable

HEADER = "# MyDive persistent memory"
SKILLS_HEADER = "# MyDive learned skills"

_SKILL_PLACEHOLDERS = {
    "none",
    "n/a",
    "na",
    "null",
    "nothing",
    "no skill",
    "no skills",
    "skill",
    "skills",
    "new skill",
    "new learned skill",
    "example",
    "example skill",
    "test",
    "test skill",
    "todo",
    "нет",
    "ничего",
    "навык",
    "новый навык",
    "пример",
    "без навыка",
}

_SKILL_NAME_MAX = 80
_SKILL_NAME_PLACEHOLDERS = {
    "skill",
    "new skill",
    "unnamed",
    "name",
    "title",
    "general skill",
    "learned skill",
    "навык",
    "новый навык",
    "без названия",
    "название",
    "общий навык",
}
_SKILL_ENTRY_RE = re.compile(r"^\[([^\]\n]{2,120})\]\s+(.+)$", re.DOTALL)

_SKILL_LOW_VALUE_RE = re.compile(
    r"^(?:(?:always|never)\s+)?(?:"
    r"be careful|be attentive|double[- ]?check(?:\s+(?:the\s+)?(?:result|work|output|answer|changes?))?|"
    r"(?:verify|check)(?:\s+(?:the\s+)?(?:result|work|output|answer|changes?))|"
    r"read(?:\s+the)?\s+(?:file|docs?|documentation)\s+(?:first|before)|"
    r"think step by step|follow(?:\s+the)?\s+instructions|"
    r"use(?:\s+the)?\s+(?:right|appropriate|correct)\s+tools?|"
    r"test(?:\s+your)?\s+changes|try again|retry"
    r")\b"
    r"|^(?:всегда\s+)?(?:"
    r"быть\s+(?:осторожн(?:ым|ой)|внимательн(?:ым|ой))|"
    r"(?:проверяй(?:те)?|проверять|проверь(?:те)?)\s+(?:результат|работу|ответ|вывод|изменения)|"
    r"читать\s+(?:файл|документацию)\s+(?:перед|сначала)|"
    r"думать\s+шаг\s+за\s+шагом|следовать\s+инструкциям|"
    r"использовать\s+(?:подходящий|правильный|нужный)\s+инструмент|"
    r"повторить\s+попытку|попробовать\s+еще\s+раз"
    r")\b",
    re.IGNORECASE,
)


_SKILL_TOO_NARROW_RE = re.compile(
    r"\b(?:only\s+for|specifically\s+for|just\s+for|solely\s+for)\s+(?:an?\s+)?"
    r"(?:image|picture|text|video|web|website|block)s?\b"
    r"|\bfor\s+(?:an?\s+)?(?:image|picture|text|video|web|website)\s+blocks?\s+only\b"
    r"|\b(?:this|that|specific|particular|concrete|the\s+current)\s+"
    r"(?:image|picture|file|block|element|task|project|site|page|window|document)\b"
    r"|\b(?:только|именно|конкретно)\s+для\s+(?:картинки|изображения|текста|видео|сайта|блока)\b"
    r"|\b(?:эт(?:а|ой|ого|от|у|и)|конкретн\w*)\s+"
    r"(?:картинк|изображени|файл|блок|задач|проект|окн|страниц)",
    re.IGNORECASE,
)

_SKILL_SUBTYPE_BLOCK_RE = re.compile(
    r"\b(?:image|picture|text|video|web|website)\s+blocks?\b"
    r"|\b(?:картинк|изображени|текст|видео|сайт)\w*\s+блок\w*",
    re.IGNORECASE,
)
_SKILL_GENERAL_BLOCK_RE = re.compile(
    r"\b(?:all|any|every|overlay|working\s+with|general\w*)\s+blocks?\b"
    r"|\b(?:все|любые|кажд\w*|оверлейн\w*|общ\w*)\s+блок\w*",
    re.IGNORECASE,
)


def is_low_value_skill(text: str) -> bool:
    """Reject junk/obvious/generic or overly narrow skill entries that should not be stored."""
    item = _normalize_entry(text)
    if len(item) < 12:
        return True
    normalized = item.lower().replace("ё", "е").strip(" .!?:;")
    if normalized in _SKILL_PLACEHOLDERS:
        return True
    if not re.search(r"[0-9a-zа-я]", normalized):
        return True
    if _SKILL_LOW_VALUE_RE.search(item) or _SKILL_TOO_NARROW_RE.search(item):
        return True
    if _SKILL_SUBTYPE_BLOCK_RE.search(item) and not _SKILL_GENERAL_BLOCK_RE.search(item):
        return True
    return False


def entry_id(text: str) -> str:
    """Stable short id derived from normalized entry text (for list/search/delete/replace)."""
    norm = " ".join(str(text or "").lower().replace("ё", "е").split())
    return hashlib.sha1(norm.encode("utf-8")).hexdigest()[:8]


def _normalize_entry(text: str) -> str:
    return " ".join(str(text or "").split()).strip()


def validate_skill_name(name: str) -> str:
    """Validate and normalize a concise skill name that describes what the skill is for."""
    value = _normalize_entry(name)
    if not value:
        raise ValueError("skill name must not be empty")
    if "[" in value or "]" in value:
        raise ValueError("skill name must not contain brackets")
    if len(value) < 3:
        raise ValueError("skill name is too short")
    if value.lower().replace("ё", "е").strip(" .!?:;") in _SKILL_NAME_PLACEHOLDERS:
        raise ValueError("skill name must describe what the skill is for, not a placeholder")
    if not re.search(r"[0-9a-zа-я]", value.lower()):
        raise ValueError("skill name must contain letters or digits")
    if len(value) > _SKILL_NAME_MAX:
        trimmed = value[:_SKILL_NAME_MAX]
        if " " in trimmed:
            trimmed = trimmed.rsplit(" ", 1)[0]
        value = trimmed.rstrip(" -—:;,.!?")
    return value


def parse_skill_entry(entry: str) -> tuple[str, str]:
    """Split a stored skill line into (name, content); legacy unnamed lines return name=''."""
    text = _normalize_entry(entry)
    match = _SKILL_ENTRY_RE.match(text)
    if match:
        name = _normalize_entry(match.group(1))
        content = _normalize_entry(match.group(2))
        if name and content:
            return name, content
    return "", text


def format_skill_entry(name: str | None, content: str) -> str:
    clean_content = _normalize_entry(content)
    clean_name = _normalize_entry(name) if name else ""
    if clean_name:
        return f"[{clean_name}] {clean_content}"
    return clean_content


def derive_skill_name(content: str) -> str:
    """Derive a short purpose-descriptive name when a caller did not provide one."""
    text = _normalize_entry(content)
    clause = re.split(r"[.!?;:](?:\s|$)", text, maxsplit=1)[0].strip()
    words = clause.split()
    if len(words) > 9:
        clause = " ".join(words[:9])
    clause = clause.strip(" -—:;,.!?")
    if len(clause) < 3:
        clause = "General skill"
    return validate_skill_name(clause)


def skill_display_text(entry: str) -> str:
    name, content = parse_skill_entry(entry)
    return f"{name} — {content}" if name else content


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

    @staticmethod
    def validate(text: str, name: str | None = None) -> str:
        item = _normalize_entry(text)
        if not item:
            raise ValueError("skill content must not be empty")
        parsed_name, content = parse_skill_entry(item)
        if not content:
            raise ValueError("skill content must not be empty")
        if is_low_value_skill(content):
            raise ValueError(
                "skill rejected: too generic/obvious, junk, or overly narrow. Save only a non-obvious "
                "method that saves actions or clearly improves quality, found empirically or taught by the user, "
                "and expressed as a general approach for the reusable tool/block family (not one sub-type or task)."
            )
        provided_name = str(name or "").strip()
        if provided_name:
            clean_name = validate_skill_name(provided_name)
        elif parsed_name:
            clean_name = validate_skill_name(parsed_name)
        else:
            clean_name = ""
        return format_skill_entry(clean_name, content) if clean_name else content

    def save(self, text: str, name: str | None = None) -> int:
        item = self.validate(text, name=name)
        return super().save(item)

    def as_prompt(self) -> str:
        items = self.load()
        if not items:
            return ""
        lines = [
            "## Learned general skills (reusable across tasks)",
            "Each skill has a short purpose-descriptive name (bold) followed by the reusable method. "
            "Apply relevant skills to new tasks; they intentionally contain no task-specific details:",
        ]
        for item in items:
            name, content = parse_skill_entry(item)
            if name:
                lines.append(f"- **{name}** — {content}")
            else:
                lines.append(f"- {content}")
        return "\n".join(lines)
