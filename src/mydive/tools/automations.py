"""Agent tool for listing and editing scheduled automation tasks."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from ..automation import (
    AutomationStore,
    AutomationTask,
    cancel_all_automation_runs,
    cancel_automation_run,
    describe_next,
    describe_schedule,
    list_active_automation_runs,
)
from .base import Tool, ToolResult


class AutomationTool(Tool):
    name = "automations"
    description = (
        "Create and manage scheduled automation tasks that run automatically later or regularly. "
        "Actions: list, list_active (show currently running automation runs), cancel_active (cancel a running run by task_id), cancel_all (cancel all running runs), add, update, delete, enable, disable. Fields: title, prompt (what the assistant "
        "should do/ask when it fires), schedule_type ('once' one-time, 'daily' every day, 'interval' every "
        "N minutes), run_at (local ISO datetime e.g. '2026-12-16T09:30:00' for once), delay_minutes "
        "(alternative to run_at: run once after N minutes), time ('HH:MM' for daily), interval_minutes "
        "(for interval), speak (bool, speak the result), task_id (for update/delete/enable/disable). "
        "Examples: 'напомни через 20 минут позвонить маме' -> add schedule_type='once' delay_minutes=20; "
        "'каждый день в 9 утра скажи погоду' -> add schedule_type='daily' time='09:00'. "
        "Changes are saved in .mydive/automations.json and picked up by the scheduler automatically."
    )
    parameters = {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["list", "list_active", "cancel_active", "cancel_all", "add", "update", "delete", "enable", "disable"]},
            "task_id": {"type": "string"},
            "title": {"type": "string"},
            "prompt": {"type": "string"},
            "schedule_type": {"type": "string", "enum": ["once", "daily", "interval"]},
            "run_at": {"type": "string", "description": "Local ISO datetime for once, e.g. 2026-12-16T09:30:00"},
            "delay_minutes": {"type": "integer", "description": "For once: run after N minutes from now."},
            "time": {"type": "string", "description": "HH:MM local time for daily tasks."},
            "interval_minutes": {"type": "integer"},
            "speak": {"type": "boolean"},
            "persist_session": {"type": "boolean", "description": "Keep one reusable session per automation across firings (default true); false = no saved session."},
            "enabled": {"type": "boolean"},
        },
        "required": ["action"],
    }

    def __init__(self, options: dict[str, Any] | None = None):
        super().__init__(options)
        root = Path(str(self.options.get("_root", "."))).expanduser()
        self.root = root
        path = str(self.options.get("path", ".mydive/automations.json"))
        store_path = Path(path).expanduser()
        if not store_path.is_absolute():
            store_path = root / store_path
        self.store = AutomationStore(store_path)

    @staticmethod
    def _format(task: AutomationTask) -> str:
        status = "вкл" if task.enabled else "выкл"
        return (
            f"{task.id}: {task.title} | {describe_schedule(task)} | следующий: {describe_next(task)} | "
            f"голос: {'да' if task.speak else 'нет'} | {'сессия' if getattr(task, 'persist_session', True) else 'без сессии'} | {status} | prompt: {task.prompt}"
        )

    def run(self, action: str, **kwargs: Any) -> ToolResult:
        action = str(action).lower()
        if action == "list":
            tasks = self.store.load()
            if not tasks:
                return ToolResult(text="Автоматизации не настроены.")
            active_ids = {item["task_id"] for item in list_active_automation_runs(self.root)}
            lines = []
            for task in tasks:
                line = self._format(task)
                if task.id in active_ids:
                    line += " | ВЫПОЛНЯЕТСЯ"
                lines.append(line)
            return ToolResult(text="Автоматизации:\n" + "\n".join(lines))
        if action == "list_active":
            runs = list_active_automation_runs(self.root)
            if not runs:
                return ToolResult(text="Нет активных выполняющихся автоматизаций.")
            return ToolResult(
                text="Активные автоматизации:\n"
                + "\n".join(
                    f"{item['task_id']}: {item['title']} | запущено {item['started_at']}"
                    + (" | отмена запрошена" if item.get("cancelled") else "")
                    for item in runs
                )
            )
        if action in {"cancel_active", "cancel_all"}:
            task_id = str(kwargs.get("task_id") or "").strip()
            if action == "cancel_all":
                ids = cancel_all_automation_runs(self.root)
                if not ids:
                    return ToolResult(text="Нет активных выполняющихся автоматизаций.")
                return ToolResult(text="Остановлена(ы) активная(ые) автоматизация(и): " + ", ".join(ids))
            if not task_id:
                raise ValueError("task_id is required for cancel_active (or use action='cancel_all')")
            if cancel_automation_run(self.root, task_id):
                return ToolResult(text=f"Запрошена остановка активной автоматизации {task_id}.")
            return ToolResult(text=f"Автоматизация {task_id} сейчас не выполняется.")
        if action == "add":
            now = datetime.now()
            prompt = str(kwargs.get("prompt") or "").strip()
            if not prompt:
                raise ValueError("prompt is required")
            title = str(kwargs.get("title") or "").strip() or prompt[:60]
            schedule_type = str(kwargs.get("schedule_type") or "").strip().lower()
            run_at = kwargs.get("run_at")
            delay = kwargs.get("delay_minutes")
            time_value = kwargs.get("time")
            interval = kwargs.get("interval_minutes")
            if not schedule_type:
                if delay is not None or run_at:
                    schedule_type = "once"
                elif time_value:
                    schedule_type = "daily"
                elif interval is not None:
                    schedule_type = "interval"
                else:
                    raise ValueError("schedule_type or schedule fields are required")
            if schedule_type == "once" and not run_at:
                if delay is None:
                    raise ValueError("run_at or delay_minutes is required for once tasks")
                run_at = (now + timedelta(minutes=int(delay))).isoformat(timespec="seconds")
            if schedule_type == "interval" and interval is None:
                raise ValueError("interval_minutes is required for interval tasks")
            task = AutomationTask(
                id="",
                title=title,
                prompt=prompt,
                schedule_type=schedule_type,
                run_at=str(run_at) if run_at else None,
                time=str(time_value) if time_value else ("09:00" if schedule_type == "daily" else None),
                interval_minutes=int(interval) if interval is not None else 60,
                speak=bool(kwargs.get("speak", True)),
                enabled=bool(kwargs.get("enabled", True)),
                persist_session=bool(kwargs.get("persist_session", True)),
            )
            created = self.store.add(task, now)
            return ToolResult(text=f"Автоматизация создана: {self._format(created)}")
        if action in {"delete", "enable", "disable"}:
            task_id = str(kwargs.get("task_id") or "").strip()
            if not task_id:
                raise ValueError("task_id is required")
            if action == "delete":
                cancel_automation_run(self.root, task_id)
                if not self.store.delete(task_id):
                    raise ValueError(f"unknown automation id: {task_id}")
                return ToolResult(text=f"Автоматизация {task_id} удалена (активное выполнение остановлено, если было).")
            enabled = action == "enable"
            task = self.store.set_enabled(task_id, enabled)
            return ToolResult(text=f"Автоматизация обновлена: {self._format(task)}")
        if action == "update":
            task_id = str(kwargs.get("task_id") or "").strip()
            if not task_id:
                raise ValueError("task_id is required")
            changes = {k: v for k, v in kwargs.items() if k not in {"action", "task_id", "delay_minutes"} and v is not None}
            if kwargs.get("delay_minutes") is not None:
                changes["run_at"] = (datetime.now() + timedelta(minutes=int(kwargs["delay_minutes"]))).isoformat(timespec="seconds")
                changes.setdefault("schedule_type", "once")
            if not changes:
                raise ValueError("no fields to update")
            task = self.store.update(task_id, changes)
            return ToolResult(text=f"Автоматизация обновлена: {self._format(task)}")
        raise ValueError(f"Unsupported automations action: {action}")
