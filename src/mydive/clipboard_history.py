"""Persistent clipboard text history and optional background change watcher."""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any, Callable

_LOCK = threading.RLock()


class ClipboardHistory:
    """Small persistent clipboard text history (newest first, deduplicated)."""

    def __init__(self, path: str | Path, max_items: int = 50):
        self.path = Path(path).expanduser()
        self.max_items = max(1, int(max_items))

    def load(self) -> list[str]:
        with _LOCK:
            if not self.path.is_file():
                return []
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
            except Exception:  # noqa: BLE001 - corrupted history is ignored
                return []
            items = data.get("items", []) if isinstance(data, dict) else data
            if not isinstance(items, list):
                return []
            return [str(item) for item in items if isinstance(item, str) and item][: self.max_items]

    def _save(self, items: list[str]) -> None:
        with _LOCK:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_name(self.path.name + ".tmp")
            payload = {"version": 1, "items": items}
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(self.path)

    def add(self, text: Any) -> list[str]:
        value = str(text or "").strip()
        if not value:
            return self.load()
        with _LOCK:
            items = self.load()
            if items and items[0] == value:
                return items
            items = [item for item in items if item != value]
            items.insert(0, value)
            items = items[: self.max_items]
            self._save(items)
            return items

    def search(self, query: str | None = None, limit: int = 20) -> list[dict[str, Any]]:
        items = self.load()
        needle = str(query or "").strip().lower()
        if needle:
            items = [item for item in items if needle in item.lower()]
        count = max(1, min(100, int(limit or 20)))
        return [
            {"index": index + 1, "text": item, "preview": " ".join(item.split())[:160]}
            for index, item in enumerate(items[:count])
        ]

    def pick(self, *, index: int | None = None, query: str | None = None) -> str:
        items = self.load()
        if not items:
            raise ValueError("clipboard history is empty")
        if index is not None:
            idx = int(index)
            if idx < 1 or idx > len(items):
                raise ValueError(f"clipboard history index {idx} is out of range (1..{len(items)})")
            return items[idx - 1]
        if query:
            needle = str(query).strip().lower()
            for item in items:
                if needle in item.lower():
                    return item
            raise ValueError(f"no clipboard history entry matches {query!r}")
        raise ValueError("index or query is required")

    def clear(self) -> int:
        with _LOCK:
            count = len(self.load())
            self._save([])
            return count


class ClipboardMonitor:
    """Polls the text clipboard in a daemon thread and records new values."""

    def __init__(
        self,
        history: ClipboardHistory,
        *,
        interval_s: float = 0.7,
        reader: Callable[[], str] | None = None,
    ):
        self.history = history
        self.interval_s = max(0.1, float(interval_s))
        self.reader = reader or self._read_clipboard
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._last = ""

    @staticmethod
    def _read_clipboard() -> str:
        import pyperclip

        return str(pyperclip.paste() or "")

    def start(self) -> "ClipboardMonitor":
        if self._thread is not None and self._thread.is_alive():
            return self
        self._stop.clear()
        try:
            self._last = str(self.reader() or "").strip()
        except Exception:  # noqa: BLE001
            self._last = ""
        self._thread = threading.Thread(target=self._loop, daemon=True, name="mydive-clipboard-monitor")
        self._thread.start()
        return self

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                value = str(self.reader() or "").strip()
            except Exception:  # noqa: BLE001 - clipboard may be busy/temporarily locked
                value = ""
            if value and value != self._last:
                self._last = value
                try:
                    self.history.add(value)
                except Exception:  # noqa: BLE001 - history must not crash the app
                    pass
            self._stop.wait(self.interval_s)

    def stop(self) -> None:
        self._stop.set()
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=0.5)
        self._thread = None
