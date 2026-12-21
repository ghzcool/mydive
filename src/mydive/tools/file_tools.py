"""Local filesystem tools: read_file, write_file, edit_file and search_files."""

from __future__ import annotations

import fnmatch
import locale
import os
import re
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any

from .base import Tool, ToolResult

_TEXT_ENCODINGS = ("utf-8-sig", "utf-8", "cp1251", "cp866", "koi8-r")
_SKIP_DIRS = {
    ".git",
    ".venv",
    "venv",
    "node_modules",
    "__pycache__",
    ".mypy_cache",
    ".pytest_cache",
    ".gradle",
    ".idea",
    "build",
    "dist",
    "target",
    "out",
}
SEARCH_DEFAULT_MAX_FILE_BYTES = 2 * 1024 * 1024
SEARCH_DEFAULT_MAX_LINE_CHARS = 300
SEARCH_DEFAULT_MAX_OUTPUT_CHARS = 24000
SEARCH_OUTPUT_HEADER_RESERVE = 900


def _clip_search_line(value: str, limit: int) -> str:
    text = str(value or "")
    if len(text) <= limit:
        return text
    omitted = len(text) - limit
    return text[: max(0, limit - 24)] + f" ...[+{omitted} chars]"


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


def _looks_binary(raw: bytes) -> bool:
    sample = raw[:4096]
    if not sample:
        return False
    if b"\x00" in sample:
        return True
    control = sum(1 for byte in sample if byte < 9 or 13 < byte < 32)
    return control / float(len(sample)) > 0.1


def _detect_file_details(path: Path, encoding: str = "auto") -> tuple[str, int | None]:
    raw = path.read_bytes()
    requested = str(encoding or "auto").strip().lower()
    if _looks_binary(raw) and requested in {"", "auto"}:
        return "binary", None
    try:
        text, used = _decode_bytes(raw, encoding)
    except ValueError:
        return "binary", None
    if _looks_binary(raw):
        return "binary", None
    return used, len(text.splitlines())


class ListDirTool(Tool):
    name = "list_dir"
    description = (
        "List the immediate contents of a directory (folders and files) without shell commands. "
        "Shows entry type and file size; hidden dot-entries are skipped unless include_hidden=true."
    )
    parameters = {
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": "Directory path (absolute or relative to the MyDive root; default current root).",
            },
            "include_hidden": {
                "type": "boolean",
                "description": "Include hidden dot-files and dot-folders (default false).",
            },
        },
        "required": [],
    }

    def __init__(self, options: dict[str, Any] | None = None):
        super().__init__(options)
        self._root = Path(str(self.options.get("_root", "."))).expanduser()

    def run(self, path: str = ".", include_hidden: bool = False, details: bool = False) -> ToolResult:
        target = _resolve(self._root, path or ".")
        if not target.exists():
            raise FileNotFoundError(f"directory not found: {target}")
        if not target.is_dir():
            raise ValueError(f"path is not a directory: {target}")
        entries: list[Path] = []
        for child in target.iterdir():
            if not include_hidden and child.name.startswith("."):
                continue
            entries.append(child)
        entries.sort(key=lambda item: (not item.is_dir(), item.name.lower()))
        lines = [f"Directory: {target}", f"Entries: {len(entries)}", "---"]
        for child in entries:
            if child.is_dir():
                lines.append(f"[DIR]  {child.name}")
            else:
                try:
                    size = child.stat().st_size
                except OSError:
                    size = 0
                if details:
                    try:
                        enc, line_count = _detect_file_details(child)
                    except OSError:
                        enc, line_count = "?", None
                    suffix = f" {enc or '?'}"
                    if line_count is not None:
                        suffix += f" lines={line_count}"
                    lines.append(f"[FILE] {size:>10}{suffix} {child.name}")
                else:
                    lines.append(f"[FILE] {size:>10} {child.name}")
        return ToolResult(text="\n".join(lines))


class FileInfoTool(Tool):
    name = "file_info"
    description = (
        "Report a file's size in bytes, detected text encoding, line count and modification time "
        "(without reading/printing full content), or basic directory info."
    )
    parameters = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "File or directory path."},
            "encoding": {
                "type": "string",
                "description": "Optional explicit encoding instead of automatic detection.",
            },
        },
        "required": ["path"],
    }

    def __init__(self, options: dict[str, Any] | None = None):
        super().__init__(options)
        self._root = Path(str(self.options.get("_root", "."))).expanduser()

    def run(self, path: str, encoding: str = "auto") -> ToolResult:
        target = _resolve(self._root, path)
        if not target.exists():
            raise FileNotFoundError(f"path not found: {target}")
        stat = target.stat()
        modified = datetime.fromtimestamp(stat.st_mtime).isoformat(timespec="seconds")
        if target.is_dir():
            try:
                count = sum(1 for _ in target.iterdir())
            except OSError:
                count = 0
            return ToolResult(
                text=f"Path: {target}\nType: directory\nEntries: {count}\nSize: {stat.st_size} bytes\nModified: {modified}"
            )
        raw = target.read_bytes()
        used_encoding, lines_count = _detect_file_details(target, encoding)
        lines = [
            f"Path: {target}",
            "Type: file",
            f"Size: {len(raw)} bytes",
            f"Encoding: {used_encoding}",
            f"Lines: {lines_count if lines_count is not None else 'n/a'}",
            f"Modified: {modified}",
        ]
        return ToolResult(text="\n".join(lines))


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
        "read_file start_line/end_line to read only the relevant fragment. Search only narrow project folders "
        "(never entire drives or broad multi-project roots); prefer filename masks/extensions first, then content. "
        "Large/binary files are skipped and each line/output is clipped to a small budget with an explicit "
        "truncation notice."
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
        self.max_file_bytes = max(
            1024, int(self.options.get("max_file_bytes", SEARCH_DEFAULT_MAX_FILE_BYTES) or SEARCH_DEFAULT_MAX_FILE_BYTES)
        )
        self.max_line_chars = max(
            80, int(self.options.get("max_line_chars", SEARCH_DEFAULT_MAX_LINE_CHARS) or SEARCH_DEFAULT_MAX_LINE_CHARS)
        )
        self.max_output_chars = max(
            1000,
            int(self.options.get("max_output_chars", SEARCH_DEFAULT_MAX_OUTPUT_CHARS) or SEARCH_DEFAULT_MAX_OUTPUT_CHARS),
        )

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
        text_needle: str | None = None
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
        stored_chars = 0
        body_budget = max(500, self.max_output_chars - SEARCH_OUTPUT_HEADER_RESERVE)
        found_total = 0
        output_truncated = False
        skipped_large = 0
        skipped_binary = 0
        files_scanned = 0

        def store_result(candidate: Path, line_no: int | None, line_text: str | None) -> None:
            nonlocal stored_chars, output_truncated
            if len(results) >= limit or output_truncated:
                return
            if line_no is None:
                entry = str(candidate)
            else:
                clean = " ".join(str(line_text or "").strip().split())
                clean = _clip_search_line(clean, self.max_line_chars)
                entry = f"{candidate}:{line_no}: {clean}"
            entry = _clip_search_line(entry, max(self.max_line_chars + 80, 400))
            cost = len(entry) + 1
            if stored_chars + cost > body_budget:
                output_truncated = True
                return
            results.append(entry)
            stored_chars += cost

        for candidate in candidates:
            if needle is None or str(needle) == "":
                found_total += 1
                store_result(candidate, None, None)
                continue
            try:
                size = candidate.stat().st_size
            except OSError:
                continue
            if size > self.max_file_bytes:
                skipped_large += 1
                continue
            files_scanned += 1
            try:
                raw = candidate.read_bytes()
            except OSError:
                continue
            if b"\x00" in raw:
                skipped_binary += 1
                continue
            text, _enc = _decode_bytes(raw, "auto")
            for line_no, line in enumerate(text.splitlines(), start=1):
                if compiled is not None:
                    found = bool(compiled.search(line))
                else:
                    haystack = line if case_sensitive else line.lower()
                    found = bool(text_needle) and text_needle in haystack
                if found:
                    found_total += 1
                    store_result(candidate, line_no, line)

        truncated_limit = found_total > len(results)
        limit_hit = len(results) >= limit and found_total >= limit and not output_truncated
        header = [
            f"Search root: {root}",
            f"Mask: {glob_mask}",
            f"Query: {needle!r}" if needle is not None and str(needle) != "" else "Query: (filename mask only)",
            f"Results: {len(results)} shown of {found_total} found"
            + (f" (max_results {limit} reached)" if limit_hit else "")
            + (f" (output budget {self.max_output_chars} chars reached)" if output_truncated else ""),
            f"Limits: files <= {self.max_file_bytes} bytes, lines <= {self.max_line_chars} chars, output <= {self.max_output_chars} chars; "
            f"skipped_large_files={skipped_large}, skipped_binary_files={skipped_binary}, files_scanned={files_scanned}",
        ]
        if truncated_limit or output_truncated:
            header.append(
                "Hint: narrow the folder/extension mask or use read_file on a specific found path; do not run broad recursive searches."
            )
        text = "\n".join(header + ["---"] + results)
        if len(text) > self.max_output_chars:
            marker = "\n... [search output truncated]"
            text = text[: max(0, self.max_output_chars - len(marker))] + marker
        return ToolResult(text=text)



class BatchFilesTool(Tool):
    name = "batch_files"
    description = (
        "Run several file operations in one call. Args: operations list of objects (or action + paths shortcut "
        "for read/list_dir/file_info). Operation actions: read (ReadFileTool args), write (write_file), edit "
        "(edit_file), search (search_files), list_dir (directory listing; includes file sizes and detected "
        "encodings when details=true, default true), file_info (size/encoding/lines/modified). Returns a "
        "captioned result block per operation and a summary. Prefer single read_file/write_file/edit_file/"
        "search_files for one file; use batch_files for multiple files/directories."
    )
    parameters = {
        "type": "object",
        "properties": {
            "operations": {
                "type": "array",
                "description": "Ordered file operations; each object has action and path plus action-specific args.",
                "items": {
                    "type": "object",
                    "properties": {
                        "action": {
                            "type": "string",
                            "enum": ["read", "write", "edit", "search", "list_dir", "file_info"],
                        },
                        "path": {"type": "string"},
                        "paths": {"type": "array", "items": {"type": "string"}},
                        "content": {"type": "string"},
                        "old": {"type": "string"},
                        "new": {"type": "string"},
                        "old_string": {"type": "string"},
                        "new_string": {"type": "string"},
                        "replace_all": {"type": "boolean"},
                        "encoding": {"type": "string"},
                        "start_line": {"type": "integer"},
                        "end_line": {"type": "integer"},
                        "line_numbers": {"type": "boolean"},
                        "append": {"type": "boolean"},
                        "query": {"type": "string"},
                        "pattern": {"type": "string"},
                        "regex": {"type": "boolean"},
                        "case_sensitive": {"type": "boolean"},
                        "max_results": {"type": "integer"},
                        "include_hidden": {"type": "boolean"},
                        "details": {"type": "boolean"},
                    },
                    "required": ["action"],
                },
            },
            "action": {
                "type": "string",
                "enum": ["read", "list_dir", "file_info"],
                "description": "Shortcut action for use with top-level paths.",
            },
            "paths": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Shortcut list of paths for action read/list_dir/file_info.",
            },
            "stop_on_error": {
                "type": "boolean",
                "description": "Stop after the first failed operation (default false; all are attempted).",
            },
            "encoding": {"type": "string", "description": "Optional encoding shortcut for read/file_info."},
            "include_hidden": {"type": "boolean", "description": "Shortcut for list_dir."},
            "details": {"type": "boolean", "description": "Shortcut for list_dir details (default true in batch)."},
        },
        "required": [],
    }

    def __init__(self, options: dict[str, Any] | None = None):
        super().__init__(options)
        self._root = Path(str(self.options.get("_root", "."))).expanduser()

    def _tool_options(self, name: str, path_value: str | None) -> dict[str, Any]:
        options = {"_root": str(self._root)}
        if path_value and not Path(path_value).expanduser().is_absolute():
            # read/write/edit/search resolve relative paths under root already; list/info too.
            pass
        return options

    def _dispatch(self, op: dict[str, Any]) -> ToolResult:
        action = str(op.get("action") or "").strip().lower()
        aliases = {
            "read_file": "read",
            "write_file": "write",
            "edit_file": "edit",
            "search_files": "search",
            "list_dir": "list_dir",
            "list_directory": "list_dir",
            "ls": "list_dir",
            "dir": "list_dir",
            "file_info": "file_info",
            "stat": "file_info",
            "info": "file_info",
        }
        action = aliases.get(action, action)
        path_value = str(op.get("path") or "").strip()
        options = self._tool_options(action, path_value)
        if action == "read":
            return ReadFileTool(options).run(
                path=str(op.get("path") or ""),
                encoding=str(op.get("encoding") or "auto"),
                start_line=op.get("start_line"),
                end_line=op.get("end_line"),
                line_numbers=bool(op.get("line_numbers", False)),
            )
        if action == "write":
            return WriteFileTool(options).run(
                path=str(op.get("path") or ""),
                content=str(op.get("content") if op.get("content") is not None else ""),
                encoding=str(op.get("encoding") or "utf-8"),
                append=bool(op.get("append", False)),
            )
        if action == "edit":
            old = op.get("old", op.get("old_string", op.get("find")))
            new = op.get("new", op.get("new_string", op.get("replace")))
            return EditFileTool(options).run(
                path=str(op.get("path") or ""),
                old=old,
                new=new,
                replace_all=bool(op.get("replace_all", False)),
                encoding=str(op.get("encoding") or "auto"),
            )
        if action == "search":
            return SearchFilesTool(options).run(
                path=str(op.get("path") or "."),
                pattern=str(op.get("pattern") or "*"),
                query=op.get("query", op.get("content")),
                regex=bool(op.get("regex", False)),
                case_sensitive=bool(op.get("case_sensitive", False)),
                max_results=int(op.get("max_results") or 200),
                include_hidden=bool(op.get("include_hidden", False)),
            )
        if action == "list_dir":
            result = ListDirTool(options).run(
                path=str(op.get("path") or "."),
                include_hidden=bool(op.get("include_hidden", False)),
                details=bool(op.get("details", True)),
            )
            return result
        if action == "file_info":
            return FileInfoTool(options).run(
                path=str(op.get("path") or ""),
                encoding=str(op.get("encoding") or "auto"),
            )
        raise ValueError(f"Unsupported batch_files operation: {action}")

    def run(
        self,
        operations: list[dict[str, Any]] | None = None,
        action: str | None = None,
        paths: list[str] | str | None = None,
        stop_on_error: bool = False,
        encoding: str | None = None,
        include_hidden: bool | None = None,
        details: bool | None = None,
        **kwargs: Any,
    ) -> ToolResult:
        ops: list[dict[str, Any]] = []
        if operations is None:
            operations = kwargs.get("items")
        if operations is not None:
            if not isinstance(operations, list) or not operations:
                raise ValueError("operations must be a non-empty list")
            for item in operations:
                if not isinstance(item, dict):
                    raise ValueError("each operation must be an object")
                ops.append(dict(item))
        elif action and paths is not None:
            tl_action = str(action).strip().lower()
            if tl_action not in {"read", "read_file", "list_dir", "list_directory", "ls", "file_info", "stat"}:
                raise ValueError("shortcut action+paths supports read, list_dir or file_info; use operations for write/edit")
            path_list = [paths] if isinstance(paths, str) else list(paths)
            if not path_list:
                raise ValueError("paths must be non-empty")
            for path_value in path_list:
                op = {"action": tl_action, "path": str(path_value)}
                if encoding:
                    op["encoding"] = encoding
                if include_hidden is not None:
                    op["include_hidden"] = bool(include_hidden)
                if details is not None:
                    op["details"] = bool(details)
                ops.append(op)
        else:
            raise ValueError("provide operations list or action + paths")
        if len(ops) > 100:
            raise ValueError("too many operations (max 100)")
        blocks: list[str] = []
        errors = 0
        for index, op in enumerate(ops, start=1):
            act = str(op.get("action") or "?")
            path_hint = str(op.get("path") or op.get("paths") or "")
            try:
                result = self._dispatch(op)
                if result.is_error:
                    errors += 1
                blocks.append(f"[{index}] {act} {path_hint}\n{result.text}")
                if result.is_error and stop_on_error:
                    break
            except Exception as exc:  # noqa: BLE001
                errors += 1
                blocks.append(f"[{index}] {act} {path_hint}\nError: {type(exc).__name__}: {exc}")
                if stop_on_error:
                    break
        header = f"Batch files: {len(ops)} operation(s), errors={errors}."
        return ToolResult(text=header + "\n---\n" + "\n\n---\n\n".join(blocks), is_error=bool(errors))
