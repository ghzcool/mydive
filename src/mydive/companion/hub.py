"""Thread-safe snapshot and append-only event stream for companion clients."""

from __future__ import annotations

import copy
import threading
import time
from collections import deque
from typing import Any

from .crypto import PROTOCOL_VERSION


class CompanionHub:
    """Stores the latest indicator-like snapshot and a bounded event history."""

    def __init__(self, *, max_events: int = 300):
        self.max_events = max(10, int(max_events))
        self._cond = threading.Condition(threading.RLock())
        self._seq = 0
        self._events: deque[dict[str, Any]] = deque(maxlen=self.max_events)
        self._snapshot: dict[str, Any] = {
            "protocol": PROTOCOL_VERSION,
            "state": "waiting_wake",
            "detail": "",
            "label": "",
            "context": {
                "used_tokens": 0,
                "limit_tokens": 0,
                "ratio": 0.0,
                "percent": 0,
            },
            "actions": None,
            "wait_progress": None,
            "transcript": "",
            "answer": "",
            "children": [],
            "speaking": False,
        }

    # --- snapshot updates -------------------------------------------------
    def snapshot(self) -> dict[str, Any]:
        with self._cond:
            data = copy.deepcopy(self._snapshot)
            data["seq"] = self._seq
            data["server_time"] = int(time.time())
            return data

    def current_seq(self) -> int:
        with self._cond:
            return self._seq

    def publish(self, event_type: str, data: dict[str, Any] | None = None) -> int:
        payload = copy.deepcopy(data) if isinstance(data, dict) else {}
        with self._cond:
            self._seq += 1
            event = {
                "seq": self._seq,
                "type": str(event_type),
                "ts": int(time.time()),
                "data": payload,
            }
            self._events.append(event)
            self._cond.notify_all()
            return self._seq

    def set_state(self, state: str, detail: str = "", label: str = "") -> None:
        clean_state = str(state or "waiting_wake")
        clean_detail = str(detail or "")
        clean_label = str(label or "")
        with self._cond:
            unchanged = (
                self._snapshot.get("state") == clean_state
                and self._snapshot.get("detail") == clean_detail
                and self._snapshot.get("label") == clean_label
            )
            if unchanged:
                return
            self._snapshot["state"] = clean_state
            self._snapshot["detail"] = clean_detail
            self._snapshot["label"] = clean_label
            self._snapshot["speaking"] = clean_state == "speaking"
        self.publish(
            "state",
            {"state": clean_state, "detail": clean_detail, "label": clean_label},
        )

    def set_context(
        self,
        used_tokens: int,
        limit_tokens: int,
        ratio: float,
        *,
        emit: bool = True,
    ) -> None:
        context = {
            "used_tokens": max(0, int(used_tokens)),
            "limit_tokens": max(0, int(limit_tokens)),
            "ratio": max(0.0, min(1.0, float(ratio))),
            "percent": int(round(max(0.0, min(1.0, float(ratio))) * 100.0)),
        }
        with self._cond:
            if self._snapshot.get("context") == context:
                return
            self._snapshot["context"] = context
        if emit:
            self.publish("context", context)

    def set_progress(
        self,
        used: int | None,
        total: int | None,
        *,
        tool: str = "",
        phase: str = "",
    ) -> None:
        progress = None
        if used is not None and total is not None:
            progress = {
                "used": int(used),
                "total": int(total),
                "tool": str(tool or ""),
                "phase": str(phase or ""),
            }
        with self._cond:
            if self._snapshot.get("actions") == progress:
                return
            self._snapshot["actions"] = progress
        self.publish("progress", {"actions": progress})

    def set_wait_progress(self, value: float | None) -> None:
        progress = None if value is None else max(0.0, min(1.0, float(value)))
        with self._cond:
            if self._snapshot.get("wait_progress") == progress:
                return
            self._snapshot["wait_progress"] = progress
        self.publish("wait_progress", {"value": progress})

    def set_transcript(self, text: str) -> None:
        content = str(text or "")
        with self._cond:
            if self._snapshot.get("transcript") == content:
                return
            self._snapshot["transcript"] = content
        self.publish("transcript", {"text": content})

    def set_answer(self, text: str) -> None:
        content = str(text or "")
        with self._cond:
            if self._snapshot.get("answer") == content:
                return
            self._snapshot["answer"] = content
        self.publish("answer", {"text": content})

    def set_children(self, sessions: list[dict[str, Any]]) -> None:
        cleaned = copy.deepcopy(list(sessions or []))
        with self._cond:
            if self._snapshot.get("children") == cleaned:
                return
            self._snapshot["children"] = cleaned
        self.publish("children", {"sessions": cleaned})

    # --- event stream -----------------------------------------------------
    def wait_events(self, since: int = 0, timeout_s: float = 25.0) -> dict[str, Any]:
        """Long-poll events after ``since``; returns a reset+snapshot if history is too old."""
        try:
            cursor = max(0, int(since))
        except (TypeError, ValueError):
            cursor = 0
        timeout = max(0.0, min(30.0, float(timeout_s)))
        deadline = time.monotonic() + timeout
        with self._cond:
            while True:
                oldest_seq = self._events[0]["seq"] if self._events else self._seq + 1
                if cursor + 1 < oldest_seq:
                    result = {
                        "reset": True,
                        "events": [],
                        "next": self._seq,
                        "snapshot": self.snapshot_locked(),
                    }
                    return result
                pending = [dict(item) for item in self._events if item["seq"] > cursor]
                if pending:
                    capped = pending[:100]
                    return {
                        "reset": False,
                        "events": capped,
                        "next": capped[-1]["seq"],
                    }
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return {"reset": False, "events": [], "next": cursor}
                self._cond.wait(min(remaining, 0.5))

    def snapshot_locked(self) -> dict[str, Any]:
        data = copy.deepcopy(self._snapshot)
        data["seq"] = self._seq
        data["server_time"] = int(time.time())
        return data


__all__ = ["CompanionHub"]
