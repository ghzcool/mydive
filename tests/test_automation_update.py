import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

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


def test_stop_sd_server_processes_kills_runtime_and_ignores_unrelated(monkeypatch):
    import psutil

    from mydive import updater

    calls: dict[int, list[str]] = {}

    class FakeProc:
        def __init__(self, pid: int, name: str, *, hang: bool = False):
            self.info = {"pid": pid, "name": name, "exe": rf"C:\MyDive\sdcpp\{name}"}
            self.hang = hang
            calls[pid] = []

        def terminate(self):
            calls[self.info["pid"]].append("terminate")

        def kill(self):
            calls[self.info["pid"]].append("kill")

        def wait(self, timeout=None):
            calls[self.info["pid"]].append("wait")
            if self.hang and "kill" not in calls[self.info["pid"]]:
                raise psutil.TimeoutExpired(timeout)

    procs = [
        FakeProc(101, "sd-server.exe", hang=True),
        FakeProc(102, "sd-server.exe"),
        FakeProc(103, "sd-cli.exe"),
        FakeProc(104, "notepad.exe"),
    ]
    monkeypatch.setattr(psutil, "process_iter", lambda attrs=None: procs)
    stopped = updater.stop_sd_server_processes(timeout_s=0.2)
    assert {(item["pid"], item["status"]) for item in stopped} == {
        (101, "killed"),
        (102, "stopped"),
        (103, "stopped"),
    }
    assert 104 not in {item["pid"] for item in stopped}
    assert "terminate" in calls[101] and "kill" in calls[101]
    assert "terminate" in calls[102] and "kill" not in calls[102]


def test_update_helper_and_installer_kill_sd_server_before_install(tmp_path: Path):
    from mydive import updater

    helper = updater.write_update_helper(tmp_path / "helper.ps1")
    text = helper.read_text(encoding="utf-8-sig")
    assert 'Get-Process -Name "sd-server","sd-cli"' in text
    assert "Stop-Process -Force" in text
    assert text.index("sd-server") < text.index("running installer silently")

    repo_root = Path(__file__).resolve().parents[1]
    iss = (repo_root / "installer" / "mydive.iss").read_text(encoding="utf-8")
    assert "function PrepareToInstall" in iss
    assert "taskkill.exe" in iss and "sd-server.exe" in iss


def test_update_flow_stops_sd_server_before_launching_installer(tmp_path: Path, monkeypatch):
    from types import SimpleNamespace

    from mydive.desktop import app as desktop_app

    installer = tmp_path / "MyDiveSetup-9.9.9.exe"
    installer.write_bytes(b"MZ")
    events: list[str] = []
    activity: list[str] = []
    order: list[str] = []

    def fake_stop_sd():
        order.append("stop_sd")
        return [{"pid": 42, "name": "sd-server.exe", "status": "stopped"}]

    def fake_launch(*args, **kwargs):
        order.append("launch")
        return tmp_path / "helper.ps1"

    monkeypatch.setattr(desktop_app, "stop_sd_server_processes", fake_stop_sd)
    monkeypatch.setattr(desktop_app, "launch_detached_installer", fake_launch)
    monkeypatch.setattr(desktop_app, "write_crash_log", lambda *a, **k: None)
    monkeypatch.setattr(desktop_app, "installed_exe_path", lambda: tmp_path / "MyDive.exe")
    controller = SimpleNamespace(
        _update_busy=True,
        update_action=SimpleNamespace(setEnabled=lambda _v: None, setText=lambda _t: None),
        activity=SimpleNamespace(add=activity.append),
        service=SimpleNamespace(stop=lambda timeout=0: events.append("service_stop") or True),
        cfg=SimpleNamespace(root=tmp_path),
        quit=lambda: events.append("quit"),
    )
    info = desktop_app.UpdateInfo(
        version="9.9.9",
        tag="v9.9.9",
        asset_name=installer.name,
        asset_url="https://example/x.exe",
        html_url="",
    )
    desktop_app.DesktopController._on_update_downloaded(
        controller, {"path": str(installer), "error": "", "info": info}
    )
    assert order == ["stop_sd", "launch"]
    assert events and events[0] == "service_stop"
    assert any("stopped sd-server" in line for line in activity)


def test_desktop_update_resources_ensures_missing_media_tools(tmp_path: Path, monkeypatch):
    import threading

    from mydive.config import Config
    from mydive.desktop import app as desktop_app

    cfg = Config({}, tmp_path)
    logs: list[str] = []
    payloads: list[dict] = []
    done = threading.Event()

    def emit(payload):
        payloads.append(payload)
        done.set()

    controller = SimpleNamespace(
        _resources_busy=False,
        cfg=cfg,
        activity=SimpleNamespace(add=logs.append),
        resources_action=SimpleNamespace(setEnabled=lambda _v: None, setText=lambda _t: None),
        bridge=SimpleNamespace(resources_result=SimpleNamespace(emit=emit)),
    )
    monkeypatch.setattr(desktop_app, "fetch_manifest", lambda url: {"version": "1", "base_url": "x", "files": []})
    monkeypatch.setattr(
        desktop_app,
        "resource_status",
        lambda manifest, root: {"total_files": 3, "update_count": 0},
    )
    media_calls: list[Path] = []
    monkeypatch.setattr(
        desktop_app,
        "media_tool_status",
        lambda root: {"missing": ["imagemagick", "ffmpeg"], "imagemagick_ok": False, "ffmpeg_ok": False},
    )

    def fake_ensure(root, progress=None):
        media_calls.append(Path(root))
        if callable(progress):
            progress("installing media tools")
        return {
            "installed": ["imagemagick", "ffmpeg"],
            "skipped": [],
            "errors": {},
            "status": {"missing": [], "imagemagick_ok": True, "ffmpeg_ok": True},
        }

    monkeypatch.setattr(desktop_app, "ensure_portable_media_tools", fake_ensure)
    import zipfile

    from mydive.images.sdcpp_runtime import RUNTIME_FILES, find_runtime_dir, sdcpp_runtime_status

    deps_dir = tmp_path / "deps"
    deps_dir.mkdir()
    with zipfile.ZipFile(deps_dir / "sdcpp.zip", "w") as archive:
        for name in RUNTIME_FILES:
            archive.writestr(name, b"MZ" + b"0" * 16)
    desktop_app.DesktopController.update_resources(controller, manual=False)
    assert done.wait(3.0)
    payload = payloads[0]
    assert payload["error"] == ""
    assert payload["result"]["media_installed"] == ["imagemagick", "ffmpeg"]
    assert media_calls == [tmp_path]
    runtime_dir = find_runtime_dir(tmp_path)
    assert runtime_dir is not None and runtime_dir.parent.name == "_extracted"
    assert sdcpp_runtime_status(tmp_path)["available"] is True
    assert payload["result"]["extracted_packs"]


def test_installer_resources_shows_download_progress(tmp_path: Path):
    repo_root = Path(__file__).resolve().parents[1]
    ps = (repo_root / "installer" / "install_resources.ps1").read_text(encoding="utf-8")
    assert "[string]$ProgressPath" in ps
    assert "Write-InstallProgress" in ps
    assert "GetResponseStream" in ps
    iss = (repo_root / "installer" / "mydive.iss").read_text(encoding="utf-8")
    assert "CreateOutputProgressPage" in iss
    assert "ResourcesProgressPage" in iss
    assert "ewNoWait" in iss
    assert "-ProgressPath" in iss
    assert "ResourcesProgressPage.SetProgress" in iss
    assert "install-resources.progress" in iss
    assert "DonePath" in iss and ".done" in iss
    assert "Write-DoneMarker" in ps
    assert "WriteAllText($ProgressPath" in ps
    # Media tool phases are isolated from manifest resource failures and retried.
    assert "Download-WithRetry" in ps
    assert "manifest resources:" in ps
    assert "ImageMagick portable:" in ps
    assert "FFmpeg portable:" in ps
    assert "InstallErrors" in ps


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
