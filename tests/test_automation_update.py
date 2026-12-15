import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

import httpx
import pytest

from mydive.agent import Agent
from mydive.automation import (
    AutomationScheduler,
    AutomationStore,
    AutomationTask,
    compute_next_run,
    describe_schedule,
)
from mydive.llm.base import LLMClient, LLMResponse
from mydive.tools.automations import AutomationTool
from mydive.tools.base import ToolRegistry
from mydive.updater import UpdateInfo, check_for_update, download_update, parse_version, select_asset


def test_automation_store_lifecycle(tmp_path: Path):
    store = AutomationStore(tmp_path / "automations.json")
    now = datetime(2026, 12, 15, 10, 0, 0)
    once = store.add(AutomationTask("", "Напоминание", "позвонить маме", "once", run_at="2026-12-15T10:30:00"), now)
    assert once.id and once.next_run == "2026-12-15T10:30:00"
    daily = store.add(AutomationTask("", "Погода", "скажи погоду", "daily", time="09:00"), now)
    assert daily.next_run == "2026-12-16T09:00:00"
    interval = store.add(AutomationTask("", "Проверка", "проверь почту", "interval", interval_minutes=15), now)
    assert interval.next_run == "2026-12-15T10:15:00"
    assert len(store.load()) == 3

    # Mark once task as run -> disabled, no next run
    updated = store.mark_run(once.id, now)
    assert updated is not None and updated.enabled is False and updated.next_run is None and updated.last_run
    # Daily advances to next day
    updated_daily = store.mark_run(daily.id, datetime(2026, 12, 16, 9, 0, 5))
    assert updated_daily.next_run == "2026-12-17T09:00:00" and updated_daily.enabled is True
    # Interval advances by interval
    updated_interval = store.mark_run(interval.id, now)
    assert updated_interval.next_run == "2026-12-15T10:15:00"
    # Update & toggle & delete
    changed = store.update(daily.id, {"title": "Погода утром", "time": "08:30", "speak": False}, now)
    assert changed.title == "Погода утром" and changed.time == "08:30" and changed.speak is False
    store.set_enabled(daily.id, False, now)
    assert next(t for t in store.load() if t.id == daily.id).enabled is False
    assert store.delete(once.id) is True
    assert store.delete("no-such") is False
    with pytest.raises(ValueError):
        store.add(AutomationTask("", "Bad", "x", "once", run_at="not-a-date"), now)
    with pytest.raises(ValueError):
        store.add(AutomationTask("", "Bad", "", "interval", interval_minutes=5), now)
    assert "Один раз" in describe_schedule(once)


def test_automation_scheduler_fires_due_tasks(tmp_path: Path):
    store_path = tmp_path / "automations.json"
    store = AutomationStore(store_path)
    past = (datetime.now() - timedelta(seconds=5)).isoformat(timespec="seconds")
    task = store.add(AutomationTask("", "Due task", "do it", "once", run_at=past), datetime.now() - timedelta(minutes=1))
    fired = []
    event = threading.Event()

    def on_due(t):
        fired.append(t)
        event.set()

    scheduler = AutomationScheduler(store_path, on_due, interval_s=0.05)
    scheduler.tick(datetime.now())
    assert event.wait(2.0)
    assert fired and fired[0].id == task.id and fired[0].title == "Due task"
    remaining = AutomationStore(store_path).load()
    assert remaining[0].enabled is False and remaining[0].last_run is not None


def test_automation_tool_actions(tmp_path: Path):
    tool = AutomationTool({"_root": str(tmp_path)})
    assert "не настроены" in tool.run(action="list").text.lower()
    created = tool.run(action="add", prompt="напомни позвонить", delay_minutes=10, title="Звонок")
    assert "Автоматизация создана" in created.text
    tasks = tool.store.load()
    assert tasks and tasks[0].schedule_type == "once" and tasks[0].title == "Звонок"
    task_id = tasks[0].id
    upd = tool.run(action="update", task_id=task_id, title="Новое имя", interval_minutes=30, schedule_type="interval")
    assert "Новое имя" in upd.text and "30" in upd.text
    listed = tool.run(action="list").text
    assert "Новое имя" in listed and task_id in listed
    assert "выкл" in tool.run(action="disable", task_id=task_id).text
    assert "удалена" in tool.run(action="delete", task_id=task_id).text
    with pytest.raises(ValueError):
        tool.run(action="delete", task_id="missing")


def test_updater_version_and_release_check():
    assert parse_version("v0.1.4") > parse_version("0.1.3")
    assert parse_version("1.0") == (1, 0, 0)
    assets = [{"name": "notes.txt", "browser_download_url": "x"}, {"name": "MyDiveSetup-0.2.0.exe", "browser_download_url": "u"}]
    assert select_asset(assets, "0.2.0")["name"] == "MyDiveSetup-0.2.0.exe"
    assert select_asset([{"name": "a.zip"}], "0.2.0") is None

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/releases/latest")
        return httpx.Response(
            200,
            json={
                "tag_name": "v0.9.0",
                "html_url": "https://github.com/ghzcool/mydive/releases/tag/v0.9.0",
                "body": "notes",
                "assets": [{"name": "MyDiveSetup-0.9.0.exe", "browser_download_url": "https://example/MyDiveSetup-0.9.0.exe", "size": 5, "digest": ""}],
            },
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    info = check_for_update("0.1.3", "ghzcool/mydive", client=client)
    assert info is not None and info.version == "0.9.0" and info.tag == "v0.9.0"
    assert check_for_update("0.9.0", "ghzcool/mydive", client=client) is None


def test_updater_download(tmp_path: Path, monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"MZfakeinstaller")

    real_client = httpx.Client

    def fake_stream(*args, **kwargs):
        return real_client(transport=httpx.MockTransport(handler)).stream(*args, **kwargs)

    # download_update uses httpx.stream; patch module-level stream
    monkeypatch.setattr("httpx.stream", lambda *a, **k: httpx.Client(transport=httpx.MockTransport(handler)).stream(*a, **k))
    info = UpdateInfo(version="0.9.0", tag="v0.9.0", asset_name="MyDiveSetup-0.9.0.exe", asset_url="https://example/x.exe", html_url="", size=15)
    progress = []
    path = download_update(info, tmp_path, progress=lambda d, t: progress.append((d, t)))
    assert path.read_bytes() == b"MZfakeinstaller"
    assert progress and progress[-1][0] == 15


def test_update_helper_script_and_detached_launch(tmp_path: Path, monkeypatch):
    from mydive import updater

    installer = tmp_path / "MyDiveSetup-9.9.9.exe"
    installer.write_bytes(b"MZ")
    helper = updater.write_update_helper(tmp_path / "helper.ps1")
    text = helper.read_text(encoding="utf-8-sig")
    assert "Get-Process -Name \"MyDive\"" in text
    assert "/VERYSILENT" in text and "Start-Process -FilePath $Exe" in text
    calls = {}

    def fake_popen(args, **kwargs):
        calls["args"] = args
        calls["kwargs"] = kwargs
        return object()

    monkeypatch.setattr(updater.subprocess, "Popen", fake_popen)
    helper_path = updater.launch_detached_installer(
        installer,
        exe_path=tmp_path / "MyDive.exe",
        log_path=tmp_path / "logs" / "update.log",
        helper_dir=tmp_path / "helper",
    )
    assert helper_path.is_file()
    assert calls["args"][0] == "powershell.exe"
    assert "-Installer" in calls["args"] and str(installer.resolve()) in calls["args"]
    assert str(tmp_path / "logs" / "update.log") in calls["args"]
    assert str(tmp_path / "MyDive.exe") in calls["args"]


def test_agent_session_persists_and_restores(tmp_path: Path):
    class OneLLM(LLMClient):
        def __init__(self, text):
            self.text = text

        def complete(self, messages, tools=None, session_id=None):
            return LLMResponse(content=self.text)

    path = tmp_path / "session.json"
    agent = Agent(OneLLM("Запомнила, Павел."), ToolRegistry(), session_path=path)
    assert agent.run("Меня зовут Павел") == "Запомнила, Павел."
    assert path.is_file()
    restored = Agent(OneLLM("ok"), ToolRegistry(), session_path=path)
    history = [str(m.get("content")) for m in restored.messages[1:]]
    assert any("Меня зовут Павел" in h for h in history)
    assert any("Запомнила, Павел." in h for h in history)
