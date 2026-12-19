"""Helpers for bounding log files so long sessions never load/slow on huge logs."""

from __future__ import annotations

import io
import os
import threading
from pathlib import Path

DEFAULT_MAX_LOG_LINES = 2000
TAIL_READ_BYTES = 512 * 1024


def tail_lines(path: Path, max_lines: int, *, max_bytes: int = TAIL_READ_BYTES) -> list[str]:
    """Return at most the last ``max_lines`` lines without reading the whole file."""
    if max_lines <= 0:
        return []
    path = Path(path)
    try:
        size = path.stat().st_size
        if size <= 0:
            return []
        read_bytes = min(int(size), max(1, int(max_bytes)))
        with path.open("rb") as fh:
            if read_bytes < size:
                fh.seek(size - read_bytes)
            raw = fh.read(read_bytes)
    except OSError:
        return []
    lines = raw.decode("utf-8", errors="replace").splitlines()
    if read_bytes < size and lines:
        # The first line was cut because we started reading mid-file.
        lines = lines[1:]
    if len(lines) > max_lines:
        lines = lines[-max_lines:]
    return lines


def _atomic_write_lines(path: Path, lines: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    payload = "\n".join(lines)
    if payload:
        payload += "\n"
    tmp.write_text(payload, encoding="utf-8")
    os.replace(tmp, path)


def trim_log_file(path: Path, max_lines: int, *, keep_lines: int | None = None) -> list[str]:
    """Trim a log file to its last ``keep_lines`` (default half of ``max_lines``)."""
    path = Path(path)
    if not path.is_file():
        return []
    max_lines = max(1, int(max_lines))
    keep = max(1, int(keep_lines)) if keep_lines is not None else max(1, max_lines // 2)
    keep = min(keep, max_lines)
    kept = tail_lines(path, max_lines)[-keep:]
    try:
        _atomic_write_lines(path, kept)
    except OSError:
        return tail_lines(path, max_lines)
    return kept


class BoundedLogStream(io.TextIOBase):
    """Line-bounded append-only text stream for redirected stdout/stderr logs."""

    def __init__(self, path: str | os.PathLike[str], max_lines: int = DEFAULT_MAX_LOG_LINES):
        super().__init__()
        self.path = Path(path)
        self.max_lines = max(1, int(max_lines))
        self._lock = threading.RLock()
        self._handle: object | None = None
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._line_count = self._prepare_file()
        self._handle = self.path.open("a", encoding="utf-8", buffering=1)

    def _prepare_file(self) -> int:
        existing = tail_lines(self.path, self.max_lines + 1)
        if len(existing) > self.max_lines:
            return len(trim_log_file(self.path, self.max_lines))
        return len(existing)

    @property
    def encoding(self) -> str:  # type: ignore[override]
        return "utf-8"

    def readable(self) -> bool:
        return False

    def writable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return False

    def isatty(self) -> bool:
        return False

    def fileno(self) -> int:
        with self._lock:
            handle = self._handle
            if handle is None or getattr(handle, "closed", True):
                raise ValueError("I/O operation on closed file")
            return int(handle.fileno())  # type: ignore[attr-defined]

    def write(self, text: str) -> int:  # type: ignore[override]
        if not isinstance(text, str):
            text = str(text)
        with self._lock:
            handle = self._handle
            if handle is None or getattr(handle, "closed", True):
                raise ValueError("I/O operation on closed file")
            handle.write(text)  # type: ignore[attr-defined]
            self._line_count += text.count("\n")
            if self._line_count > self.max_lines:
                self._trim_locked()
        return len(text)

    def _trim_locked(self) -> None:
        handle = self._handle
        self._handle = None
        if handle is not None:
            try:
                handle.flush()  # type: ignore[attr-defined]
            except Exception:  # noqa: BLE001
                pass
            try:
                handle.close()  # type: ignore[attr-defined]
            except Exception:  # noqa: BLE001
                pass
        try:
            kept = trim_log_file(self.path, self.max_lines)
            self._line_count = len(kept)
        except Exception:  # noqa: BLE001
            self._line_count = max(1, self.max_lines // 2)
        self._handle = self.path.open("a", encoding="utf-8", buffering=1)

    def flush(self) -> None:
        with self._lock:
            handle = self._handle
            if handle is not None and not getattr(handle, "closed", True):
                handle.flush()  # type: ignore[attr-defined]

    def close(self) -> None:
        with self._lock:
            handle, self._handle = self._handle, None
        if handle is not None and not getattr(handle, "closed", True):
            try:
                handle.close()  # type: ignore[attr-defined]
            except Exception:  # noqa: BLE001
                pass
        super().close()
