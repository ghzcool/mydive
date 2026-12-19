"""Local automation scheduler: one-time, daily and interval tasks stored in .mydive/automations.json."""

from __future__ import annotations

import json
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable

SCHEDULE_TYPES = ("once", "daily", "interval")


def _parse_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).strip())
    except ValueError:
        return None


@dataclass
class AutomationTask:
    id: str
    title: str
    prompt: str
    schedule_type: str = "once"
    run_at: str | None = None
    time: str | None = None
    interval_minutes: int = 60
    speak: bool = True
    enabled: bool = True
    persist_session: bool = True
    last_run: str | None = None
    next_run: str | None = None
    created_at: str = field(default_factory=lambda: datetime.now().isoformat(timespec="seconds"))

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "AutomationTask":
        return cls(
            id=str(data.get("id") or uuid.uuid4().hex[:8]),
            title=str(data.get("title") or "").strip() or "Задача",
            prompt=str(data.get("prompt") or "").strip(),
            schedule_type=str(data.get("schedule_type") or "once"),
            run_at=(str(data["run_at"]) if data.get("run_at") else None),
            time=(str(data["time"]) if data.get("time") else None),
            interval_minutes=int(data.get("interval_minutes") or 60),
            speak=bool(data.get("speak", True)),
            enabled=bool(data.get("enabled", True)),
            persist_session=bool(data.get("persist_session", True)),
            last_run=(str(data["last_run"]) if data.get("last_run") else None),
            next_run=(str(data["next_run"]) if data.get("next_run") else None),
            created_at=str(data.get("created_at") or datetime.now().isoformat(timespec="seconds")),
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _parse_hhmm(value: str | None) -> tuple[int, int]:
    parts = str(value or "09:00").strip().split(":")
    hour = int(parts[0]) if parts and parts[0].isdigit() else 9
    minute = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 0
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValueError("time must be HH:MM (00:00-23:59)")
    return hour, minute


def compute_next_run(task: AutomationTask, now: datetime | None = None) -> datetime | None:
    now = now or datetime.now()
    if task.schedule_type == "once":
        return _parse_dt(task.run_at)
    if task.schedule_type == "daily":
        hour, minute = _parse_hhmm(task.time)
        candidate = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if candidate <= now:
            candidate += timedelta(days=1)
        return candidate
    if task.schedule_type == "interval":
        minutes = max(1, int(task.interval_minutes or 60))
        return now + timedelta(minutes=minutes)
    raise ValueError(f"unknown schedule_type: {task.schedule_type}")


def next_after_run(task: AutomationTask, now: datetime) -> tuple[datetime | None, bool]:
    """Return (next_run, still_enabled) after the task fired at ``now``."""
    if task.schedule_type == "once":
        return None, False
    if task.schedule_type == "daily":
        hour, minute = _parse_hhmm(task.time)
        candidate = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        while candidate <= now:
            candidate += timedelta(days=1)
        return candidate, True
    minutes = max(1, int(task.interval_minutes or 60))
    return now + timedelta(minutes=minutes), True


def describe_schedule(task: AutomationTask) -> str:
    if task.schedule_type == "once":
        run_at = _parse_dt(task.run_at)
        return "Один раз: " + (run_at.strftime("%d.%m.%Y %H:%M") if run_at else "—")
    if task.schedule_type == "daily":
        return f"Ежедневно в {task.time or '09:00'}"
    if task.schedule_type == "interval":
        return f"Каждые {int(task.interval_minutes or 60)} мин"
    return task.schedule_type


def describe_next(task: AutomationTask) -> str:
    if not task.enabled:
        return "Выполнено/выключено"
    dt = _parse_dt(task.next_run)
    return dt.strftime("%d.%m.%Y %H:%M:%S") if dt else "—"


_ACTIVE_RUNS_LOCK = threading.Lock()
_ACTIVE_RUNS: dict[tuple[str, str], "AutomationRun"] = {}


@dataclass
class AutomationRun:
    root: str
    task_id: str
    title: str
    started_at: str
    agent: Any = None
    cancelled: bool = False

    def request_cancel(self) -> None:
        self.cancelled = True
        agent = self.agent
        if agent is not None and hasattr(agent, "request_cancel"):
            try:
                agent.request_cancel()
            except Exception:  # noqa: BLE001
                pass

    def info(self) -> dict[str, Any]:
        return {
            "task_id": self.task_id,
            "title": self.title,
            "started_at": self.started_at,
            "cancelled": bool(self.cancelled),
        }


def _root_key(root: str | Path) -> str:
    try:
        return str(Path(root).expanduser().resolve())
    except OSError:
        return str(Path(root).expanduser())


def register_automation_run(root: str | Path, task_id: str, title: str) -> AutomationRun:
    run = AutomationRun(
        root=_root_key(root),
        task_id=str(task_id),
        title=str(title or ""),
        started_at=datetime.now().isoformat(timespec="seconds"),
    )
    with _ACTIVE_RUNS_LOCK:
        _ACTIVE_RUNS[(run.root, run.task_id)] = run
    return run


def unregister_automation_run(run: AutomationRun) -> None:
    with _ACTIVE_RUNS_LOCK:
        current = _ACTIVE_RUNS.get((run.root, run.task_id))
        if current is run:
            _ACTIVE_RUNS.pop((run.root, run.task_id), None)


def list_active_automation_runs(root: str | Path | None = None) -> list[dict[str, Any]]:
    wanted = _root_key(root) if root is not None else None
    with _ACTIVE_RUNS_LOCK:
        runs = [
            run
            for (run_root, _tid), run in _ACTIVE_RUNS.items()
            if wanted is None or run_root == wanted
        ]
    return [run.info() for run in sorted(runs, key=lambda r: (r.started_at, r.task_id))]


def cancel_automation_run(root: str | Path | None, task_id: str) -> bool:
    tid = str(task_id or "").strip()
    if not tid:
        return False
    key_root = _root_key(root) if root is not None else None
    found: list[AutomationRun] = []
    with _ACTIVE_RUNS_LOCK:
        for (run_root, run_id), run in _ACTIVE_RUNS.items():
            if run_id == tid and (key_root is None or run_root == key_root):
                found.append(run)
    for run in found:
        run.request_cancel()
    return bool(found)


def cancel_all_automation_runs(root: str | Path | None = None) -> list[str]:
    wanted = _root_key(root) if root is not None else None
    with _ACTIVE_RUNS_LOCK:
        runs = [
            run
            for (run_root, _tid), run in _ACTIVE_RUNS.items()
            if wanted is None or run_root == wanted
        ]
    for run in runs:
        run.request_cancel()
    return [run.task_id for run in runs]


def automation_session_dir(root: str | Path) -> Path:
    return Path(root).expanduser() / ".mydive" / "automations"


def automation_session_path(root: str | Path, task_id: str) -> Path:
    return automation_session_dir(root) / f"{task_id}.json"


def automation_session_info(
    root: str | Path,
    task_id: str,
    *,
    context_window_tokens: int = 1000000,
    compact_at_ratio: float = 0.7,
) -> dict[str, Any]:
    """Return status information for a per-automation persistent session."""
    from .context import estimate_context_tokens

    path = automation_session_path(root, task_id)
    limit = max(1, int(context_window_tokens or 1000000))
    base: dict[str, Any] = {
        "task_id": task_id,
        "exists": False,
        "path": str(path),
        "messages": 0,
        "tokens": 0,
        "limit": limit,
        "ratio": 0.0,
        "percent": 0.0,
        "compact_at_ratio": float(compact_at_ratio),
        "has_summary": False,
        "saved_at": "",
        "error": "",
    }
    if not path.is_file():
        return base
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        base["error"] = f"{type(exc).__name__}: {exc}"
        return base
    if not isinstance(data, dict):
        return base
    messages = data.get("messages") if isinstance(data.get("messages"), list) else []
    summary = str(data.get("compacted_summary") or "")
    estimate_messages: list[dict[str, Any]] = []
    if summary:
        estimate_messages.append({"role": "system", "content": summary})
    for message in messages:
        if isinstance(message, dict):
            estimate_messages.append(message)
    try:
        tokens = int(estimate_context_tokens(estimate_messages))
    except Exception:  # noqa: BLE001
        tokens = 0
    ratio = tokens / float(limit)
    base.update(
        {
            "exists": True,
            "messages": len(messages),
            "tokens": tokens,
            "ratio": ratio,
            "percent": round(min(ratio, 9.999) * 100.0, 1),
            "has_summary": bool(summary),
            "saved_at": str(data.get("saved_at") or ""),
        }
    )
    return base


def reset_automation_session(root: str | Path, task_id: str) -> bool:
    """Delete the saved session for an automation task; returns True if a file existed."""
    path = automation_session_path(root, task_id)
    removed = False
    for candidate in (path, path.with_name(path.name + ".tmp")):
        try:
            if candidate.is_file():
                candidate.unlink()
                removed = True
        except OSError:
            pass
    return removed


def compact_automation_session(cfg: Any, task_id: str) -> str:
    """Manually compact a saved automation session using the configured LLM."""
    path = automation_session_path(cfg.root, task_id)
    if not path.is_file():
        raise ValueError("У автоматизации ещё нет сохранённой сессии.")
    from .app import build_agent

    ratio = float(cfg.get("automation.compact_at_ratio", 0.7) or 0.7)
    agent = build_agent(
        cfg,
        persist_session=False,
        session_path=path,
        compact_at_ratio=ratio,
        main_session=False,
    )
    try:
        return str(agent.compact_context() or "Сессия сжата.")
    finally:
        try:
            agent.close()
        except Exception:  # noqa: BLE001
            pass


class AutomationStore:
    def __init__(self, path: str | Path):
        self.path = Path(path)

    def load(self) -> list[AutomationTask]:
        if not self.path.is_file():
            return []
        try:
            data = json.loads(self.path.read_text(encoding="utf-8-sig"))
        except Exception:  # noqa: BLE001
            return []
        items = data.get("tasks", []) if isinstance(data, dict) else data if isinstance(data, list) else []
        tasks: list[AutomationTask] = []
        for item in items:
            if isinstance(item, dict):
                try:
                    tasks.append(AutomationTask.from_dict(item))
                except Exception:  # noqa: BLE001
                    continue
        return tasks

    def save(self, tasks: list[AutomationTask]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"version": 1, "tasks": [t.to_dict() for t in tasks]}
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.path)

    def add(self, task: AutomationTask, now: datetime | None = None) -> AutomationTask:
        now = now or datetime.now()
        if not task.id:
            task.id = uuid.uuid4().hex[:8]
        if task.schedule_type not in SCHEDULE_TYPES:
            raise ValueError(f"schedule_type must be one of {SCHEDULE_TYPES}")
        if not task.prompt.strip():
            raise ValueError("prompt must not be empty")
        if task.schedule_type == "daily":
            _parse_hhmm(task.time)
            task.time = f"{_parse_hhmm(task.time)[0]:02d}:{_parse_hhmm(task.time)[1]:02d}"
        if task.schedule_type == "interval" and int(task.interval_minutes) < 1:
            raise ValueError("interval_minutes must be >= 1")
        if task.schedule_type == "once":
            run_at = _parse_dt(task.run_at)
            if run_at is None:
                raise ValueError("run_at (ISO local datetime, e.g. 2026-12-16T09:30:00) is required for once")
            task.run_at = run_at.isoformat(timespec="seconds")
        nxt = compute_next_run(task, now)
        task.next_run = nxt.isoformat(timespec="seconds") if nxt else None
        tasks = self.load()
        tasks.append(task)
        self.save(tasks)
        return task

    def update(self, task_id: str, changes: dict[str, Any], now: datetime | None = None) -> AutomationTask:
        now = now or datetime.now()
        tasks = self.load()
        target: AutomationTask | None = None
        for task in tasks:
            if task.id == task_id:
                target = task
                break
        if target is None:
            raise ValueError(f"unknown automation id: {task_id}")
        if "title" in changes and changes["title"] is not None:
            target.title = str(changes["title"]).strip() or target.title
        if "prompt" in changes and changes["prompt"] is not None:
            prompt = str(changes["prompt"]).strip()
            if not prompt:
                raise ValueError("prompt must not be empty")
            target.prompt = prompt
        if "schedule_type" in changes and changes["schedule_type"] is not None:
            st = str(changes["schedule_type"])
            if st not in SCHEDULE_TYPES:
                raise ValueError(f"schedule_type must be one of {SCHEDULE_TYPES}")
            target.schedule_type = st
        if "run_at" in changes and changes["run_at"] is not None:
            dt = _parse_dt(str(changes["run_at"]))
            if dt is None:
                raise ValueError("run_at must be ISO datetime")
            target.run_at = dt.isoformat(timespec="seconds")
        if "time" in changes and changes["time"] is not None:
            h, m = _parse_hhmm(str(changes["time"]))
            target.time = f"{h:02d}:{m:02d}"
        if "interval_minutes" in changes and changes["interval_minutes"] is not None:
            minutes = int(changes["interval_minutes"])
            if minutes < 1:
                raise ValueError("interval_minutes must be >= 1")
            target.interval_minutes = minutes
        if "speak" in changes and changes["speak"] is not None:
            target.speak = bool(changes["speak"])
        if "enabled" in changes and changes["enabled"] is not None:
            target.enabled = bool(changes["enabled"])
        if "persist_session" in changes and changes["persist_session"] is not None:
            target.persist_session = bool(changes["persist_session"])
        if target.schedule_type == "once" and _parse_dt(target.run_at) is None:
            raise ValueError("run_at is required for once tasks")
        nxt = compute_next_run(target, now)
        target.next_run = nxt.isoformat(timespec="seconds") if nxt else None
        self.save(tasks)
        return target

    def delete(self, task_id: str) -> bool:
        tasks = self.load()
        remaining = [t for t in tasks if t.id != task_id]
        if len(remaining) == len(tasks):
            return False
        self.save(remaining)
        return True

    def set_enabled(self, task_id: str, enabled: bool, now: datetime | None = None) -> AutomationTask:
        now = now or datetime.now()
        tasks = self.load()
        for task in tasks:
            if task.id == task_id:
                task.enabled = bool(enabled)
                if task.enabled:
                    nxt = compute_next_run(task, now)
                    task.next_run = nxt.isoformat(timespec="seconds") if nxt else None
                self.save(tasks)
                return task
        raise ValueError(f"unknown automation id: {task_id}")

    def mark_run(self, task_id: str, now: datetime | None = None) -> AutomationTask | None:
        now = now or datetime.now()
        tasks = self.load()
        for task in tasks:
            if task.id == task_id:
                task.last_run = now.isoformat(timespec="seconds")
                nxt, still_enabled = next_after_run(task, now)
                task.enabled = still_enabled
                task.next_run = nxt.isoformat(timespec="seconds") if nxt else None
                self.save(tasks)
                return task
        return None


class AutomationScheduler(threading.Thread):
    """Daemon thread that checks due tasks and calls on_due(task) in a worker thread."""

    def __init__(self, store_path: str | Path, on_due: Callable[[AutomationTask], None], interval_s: float = 5.0):
        super().__init__(daemon=True, name="mydive-automation-scheduler")
        self.store = AutomationStore(store_path)
        self.on_due = on_due
        self.interval_s = float(interval_s)
        self._stop = threading.Event()

    def stop(self) -> None:
        self._stop.set()

    def tick(self, now: datetime | None = None) -> list[AutomationTask]:
        now = now or datetime.now()
        fired: list[AutomationTask] = []
        for task in self.store.load():
            if not task.enabled:
                continue
            next_dt = _parse_dt(task.next_run)
            if next_dt is None:
                continue
            if next_dt <= now:
                updated = self.store.mark_run(task.id, now)
                if updated is not None:
                    fired.append(updated)
                    try:
                        threading.Thread(
                            target=self.on_due,
                            args=(updated,),
                            daemon=True,
                            name=f"mydive-automation-{updated.id}",
                        ).start()
                    except Exception:  # noqa: BLE001
                        pass
        return fired

    def run(self) -> None:
        while not self._stop.is_set():
            try:
                self.tick()
            except Exception:  # noqa: BLE001 - scheduler must survive bad task data
                pass
            self._stop.wait(self.interval_s)
