"""Local filesystem tools: read_file, write_file, edit_file and search_files."""

from __future__ import annotations

import fnmatch
import locale
import os
import re
import tempfile
from pathlib import Path
from typing import Any

from .base import Tool, ToolResult

_TEXT_ENCODINGS = ("utf-8-sig", "utf-8", "cp1251", "cp866", "koi8-r")
_SKIP_DIRS = {".git", ".venv", "venv", "node_modules", "__pycache__", ".mypy_cache", ".pytest_cache"}


def _resolve(root: Path, path: str) -> Path:
    raw = str(path or "").strip().strip('"')
    if not raw:
        raise ValueError("path must not be empty")
    expanded = os.path.expandvars(os.path.expanduser(raw))
    candidate = Path(expanded)
    if not candidate.is_absolute():
        candidate = root / candidate
    return candidate


def _decode_bytes(data: bytes, encoding: str = "auto") -> tuple[str, str]:
    requested = str(encoding or "auto").strip().lower()
    if requested not in {"", "auto"}:
        try:
            return data.decode(requested), requested
        except (LookupError, UnicodeDecodeError) as exc:
            raise ValueError(f"cannot decode file as {encoding}: {exc}") from exc
    if data.startswith(b"\xef\xbb\xbf"):
        try:
            return data.decode("utf-8-sig"), "utf-8-sig"
        except UnicodeDecodeError:
            pass
    candidates: list[str] = []
    for enc in ("utf-8", "cp1251", "cp866", "koi8-r", locale.getpreferredencoding(False), "latin-1"):
        if enc and enc not in candidates:
            candidates.append(enc)
    for enc in candidates:
        try:
            return data.decode(enc), enc
        except (LookupError, UnicodeDecodeError):
            continue
    return data.decode("utf-8", errors="replace"), "utf-8-replace"


def _encode_text(text: str, encoding: str) -> bytes:
    enc = str(encoding or "utf-8").strip() or "utf-8"
    try:
        return text.encode(enc)
    except (LookupError, UnicodeEncodeError) as exc:
        raise ValueError(f"cannot encode content as {enc}: {exc}") from exc


def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            try:
                os.fsync(handle.fileno())
            except OSError:
                pass
        os.replace(tmp_path, path)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


class ReadFileTool(Tool):
    name = "read_file"
    description = (
        "Read a text file with encoding selection and optional line range (1-based inclusive). "
        "Use search_files first to locate the needed lines, then read_file with start_line/end_line instead of "
        "reading entire large files. Returns encoding, total line count and the selected content."
    )
    parameters = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "File path (absolute or relative to the MyDive root)."},
            "encoding": {
                "type": "string",
                "description": "Text encoding (default 'auto': BOM/UTF-8/CP1251/CP866 detection; e.g. 'utf-8', 'cp1251').",
            },
            "start_line": {"type": "integer", "description": "First line to return (1-based, optional)."},
            "end_line": {"type": "integer", "description": "Last line to return (1-based inclusive, optional)."},
            "line_numbers": {"type": "boolean", "description": "Prefix each line with its 1-based line number."},
        },
        "required": ["path"],
    }

    def __init__(self, options: dict[str, Any] | None = None):
        super().__init__(options)
        self._root = Path(str(self.options.get("_root", "."))).expanduser()

    def run(
        self,
        path: str,
        encoding: str = "auto",
        start_line: int | None = None,
        end_line: int | None = None,
        line_numbers: bool = False,
    ) -> ToolResult:
        target = _resolve(self._root, path)
        if not target.is_file():
            raise FileNotFoundError(f"file not found: {target}")
        raw = target.read_bytes()
        text, used_encoding = _decode_bytes(raw, encoding)
        lines = text.splitlines()
        total = len(lines)
        start = 1 if start_line is None else int(start_line)
        end = total if end_line is None else int(end_line)
        if start < 1:
            raise ValueError("start_line must be >= 1")
        if end < start:
            raise ValueError("end_line must be >= start_line")
        start = min(start, total + 1) if total else 1
        end = min(end, total)
        selected = lines[start - 1 : end] if total and start <= end else []
        if line_numbers:
            body = "\n".join(f"{start + index}: {line}" for index, line in enumerate(selected))
        else:
            body = "\n".join(selected)
        header = (
            f"File: {target}\n"
            f"Encoding: {used_encoding}\n"
            f"Lines: {begin_end_text(start, end, total, bool(selected))}\n"
            f"Size: {len(raw)} bytes"
        )
        return ToolResult(text=header + "\n---\n" + body)


def begin_end_text(start: int, end: int, total: int, has_selection: bool) -> str:
    if total == 0:
        return "0 of 0 (empty file)"
    if not has_selection:
        return f"no lines (file has {total} lines)"
    return f"{start}-{end} of {total}"


class WriteFileTool(Tool):
    name = "write_file"
    description = (
        "Write a text file atomically (temp file + replace), creating parent directories as needed. "
        "UTF-8 is used by default; specify encoding for other encodings. Use edit_file for small targeted changes."
    )
    parameters = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "File path (absolute or relative to the MyDive root)."},
            "content": {"type": "string", "description": "Full file content to write."},
            "encoding": {"type": "string", "description": "Text encoding (default utf-8)."},
            "append": {"type": "boolean", "description": "Append to existing content instead of replacing (default false)."},
        },
        "required": ["path", "content"],
    }

    def __init__(self, options: dict[str, Any] | None = None):
        super().__init__(options)
        self._root = Path(str(self.options.get("_root", "."))).expanduser()

    def run(self, path: str, content: str, encoding: str = "utf-8", append: bool = False) -> ToolResult:
        target = _resolve(self._root, path)
        if target.exists() and target.is_dir():
            raise IsADirectoryError(f"path is a directory: {target}")
        text = str(content)
        enc = str(encoding or "utf-8")
        if append and target.is_file():
            old = target.read_text(encoding=enc)
            text = old + text
        data = _encode_text(text, enc)
        _atomic_write(target, data)
        return ToolResult(
            text=f"Wrote {len(data)} bytes to {target} (encoding {enc}, atomic replace)."
        )


class EditFileTool(Tool):
    name = "edit_file"
    description = (
        "Replace an exact substring in a text file and write it atomically. By default the old substring must "
        "occur exactly once; pass replace_all=true to replace every occurrence. Preserves the detected file encoding "
        "unless encoding is given explicitly."
    )
    parameters = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "File path (absolute or relative to the MyDive root)."},
            "old": {"type": "string", "description": "Exact text to find (old_string alias accepted)."},
            "new": {"type": "string", "description": "Replacement text (new_string alias accepted)."},
            "replace_all": {"type": "boolean", "description": "Replace all occurrences (default false)."},
            "encoding": {"type": "string", "description": "Encoding override (default 'auto' detects file encoding)."},
        },
        "required": ["path", "old", "new"],
    }

    def __init__(self, options: dict[str, Any] | None = None):
        super().__init__(options)
        self._root = Path(str(self.options.get("_root", "."))).expanduser()

    def run(
        self,
        path: str,
        old: str | None = None,
        new: str | None = None,
        replace_all: bool = False,
        encoding: str = "auto",
        **kwargs: Any,
    ) -> ToolResult:
        if old is None:
            old = kwargs.get("old_string", kwargs.get("find"))
        if new is None:
            new = kwargs.get("new_string", kwargs.get("replace"))
        if old is None or new is None:
            raise ValueError("old and new strings are required")
        old_text = str(old)
        new_text = str(new)
        if old_text == "":
            raise ValueError("old string must not be empty")
        target = _resolve(self._root, path)
        if not target.is_file():
            raise FileNotFoundError(f"file not found: {target}")
        raw = target.read_bytes()
        text, used_encoding = _decode_bytes(raw, encoding)
        count = text.count(old_text)
        if count == 0:
            raise ValueError("old string not found in file")
        if count > 1 and not replace_all:
            raise ValueError(
                f"old string occurs {count} times; provide a more specific context or set replace_all=true"
            )
        updated = text.replace(old_text, new_text) if replace_all else text.replace(old_text, new_text, 1)
        _atomic_write(target, _encode_text(updated, used_encoding))
        replacements = count if replace_all else 1
        return ToolResult(
            text=(
                f"Edited {target}: {replacements} replacement(s) (old occurrences: {count}; "
                f"encoding {used_encoding}; atomic write)."
            )
        )


class SearchFilesTool(Tool):
    name = "search_files"
    description = (
        "Search files by filename mask (glob pattern) and/or by text content (substring or regex), returning "
        "file paths or matching line numbers without reading whole files. Use the returned line numbers with "
        "read_file start_line/end_line to read only the relevant fragment."
    )
    parameters = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "Root directory to search (default current MyDive root)."},
            "pattern": {"type": "string", "description": "Filename glob mask (e.g. '*.py', '*.txt'); default '*'."},
            "query": {"type": "string", "description": "Text/regex to search inside files (content alias accepted)."},
            "content": {"type": "string", "description": "Alias for query."},
            "regex": {"type": "boolean", "description": "Treat query as a regular expression (default false)."},
            "case_sensitive": {"type": "boolean", "description": "Case-sensitive search (default false)."},
            "max_results": {"type": "integer", "description": "Maximum number of paths/matches to return (default 200)."},
            "include_hidden": {"type": "boolean", "description": "Include hidden files/folders (default false)."},
        },
        "required": [],
    }

    def __init__(self, options: dict[str, Any] | None = None):
        super().__init__(options)
        self._root = Path(str(self.options.get("_root", "."))).expanduser()

    def run(
        self,
        path: str = ".",
        pattern: str = "*",
        query: str | None = None,
        content: str | None = None,
        regex: bool = False,
        case_sensitive: bool = False,
        max_results: int = 200,
        include_hidden: bool = False,
    ) -> ToolResult:
        root = _resolve(self._root, path or ".")
        if not root.exists():
            raise FileNotFoundError(f"search path not found: {root}")
        needle = query if query is not None else content
        glob_mask = str(pattern or "*").strip() or "*"
        limit = max(1, min(5000, int(max_results or 200)))
        flags = 0 if case_sensitive else re.IGNORECASE
        compiled = None
        if needle is not None and str(needle) != "":
            if regex:
                try:
                    compiled = re.compile(str(needle), flags)
                except re.error as exc:
                    raise ValueError(f"invalid regex: {exc}") from exc
            else:
                text_needle = str(needle)
                if not case_sensitive:
                    text_needle = text_needle.lower()
        else:
            text_needle = None
        files = []
        if root.is_file():
            candidates = [root]
        else:
            candidates = []
            for dirpath, dirnames, filenames in os.walk(root):
                current = Path(dirpath)
                dirnames[:] = [
                    d
                    for d in sorted(dirnames)
                    if (include_hidden or not d.startswith(".")) and d not in _SKIP_DIRS
                ]
                for filename in sorted(filenames):
                    if not include_hidden and filename.startswith("."):
                        continue
                    if fnmatch.fnmatch(filename.lower(), glob_mask.lower()):
                        candidates.append(current / filename)
        results: list[str] = []
        match_count = 0
        for candidate in candidates:
            if len(results) >= limit:
                break
            if needle is None or str(needle) == "":
                results.append(str(candidate))
                match_count += 1
                continue
            try:
                raw = candidate.read_bytes()
            except OSError:
                continue
            if b"\x00" in raw:
                continue
            text, _enc = _decode_bytes(raw, "auto")
            for line_no, line in enumerate(text.splitlines(), start=1):
                if compiled is not None:
                    found = bool(compiled.search(line))
                else:
                    haystack = line if case_sensitive else line.lower()
                    found = bool(text_needle) and text_needle in haystack
                if found:
                    results.append(f"{candidate}:{line_no}: {line.strip()}")
                    match_count += 1
                    if len(results) >= limit:
                        break
        header = [
            f"Search root: {root}",
            f"Mask: {glob_mask}",
            f"Query: {needle!r}" if needle is not None and str(needle) != "" else "Query: (filename mask only)",
            f"Results: {len(results)}" + (f" (limit {limit} reached)" if len(results) >= limit else ""),
        ]
        return ToolResult(text="\n".join(header + ["---"] + results))
