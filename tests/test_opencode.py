import json
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from mydive.agent import Agent
from mydive.llm.base import LLMClient, LLMResponse, ToolCall
from mydive.tools.base import ToolRegistry
from mydive.tools.opencode import OpenCodeManager, OpenCodeTool, parse_opencode_output


def json_line(**obj):
    return json.dumps(obj, ensure_ascii=False)


def test_parse_opencode_output():
    output = "\n".join(
        [
            json_line(type="step_start", sessionID="ses_1", part={}),
            json_line(type="tool_use", sessionID="ses_1", part={"tool": "write", "state": {"status": "completed"}}),
            json_line(type="text", sessionID="ses_1", part={"text": "Intermediate"}),
            json_line(type="tool_use", sessionID="ses_1", part={"tool": "bash", "state": {"status": "completed"}}),
            json_line(type="text", sessionID="ses_1", part={"text": "Final answer"}),
            "not json noise",
        ]
    )
    parsed = parse_opencode_output(output)
    assert parsed.session_id == "ses_1"
    assert parsed.final_text == "Final answer"
    assert parsed.texts == ["Intermediate", "Final answer"]
    assert parsed.tools == ["write:completed", "bash:completed"]
    assert parsed.other == ["not json noise"]


def test_parse_opencode_errors():
    parsed = parse_opencode_output(json_line(type="error", error={"message": "bad"}) + "\n")
    assert parsed.errors
    assert parsed.final_text == ""


class FakeProc:
    def __init__(self, stdout="", stderr="", returncode=0):
        self.stdout = stdout
        self.stderr = stderr
        self.returncode = returncode


def test_manager_run_builds_command_and_reuses_session(tmp_path):
    calls = []
    events = "\n".join(
        [
            json_line(type="step_start", sessionID="ses_abc", part={}),
            json_line(type="text", sessionID="ses_abc", part={"text": "done"}),
        ]
    )

    def runner(cmd, cwd, timeout):
        calls.append({"cmd": cmd, "cwd": cwd, "timeout": timeout})
        return FakeProc(stdout=events)

    manager = OpenCodeManager(
        root=tmp_path,
        opencode_bin="opencode",
        model="opencode-go/deepseek-v4.1-flash",
        projects_root=str(tmp_path / "projects"),
        notify=None,
        runner=runner,
    )
    # Dotted path is missing on PATH? build_command resolves binary; monkeypatch which.
    manager._resolve_bin = lambda: "C:/fake/opencode.cmd"  # type: ignore[method-assign]

    result = manager.run("make app", "my-app", timeout_s=30)
    assert result.final_text == "done"
    assert result.session_id == "ses_abc"
    assert (tmp_path / "projects" / "my-app").is_dir()
    cmd = calls[0]["cmd"]
    assert cmd[:4] == ["C:/fake/opencode.cmd", "run", "--format", "json"]
    assert cmd[cmd.index("-m") + 1] == "opencode-go/deepseek-v4.1-flash"
    assert "-s" not in cmd and "-c" not in cmd
    assert cmd[-1] == "make app"
    assert calls[0]["timeout"] == 30
    # Stored for the project.
    project_path = str((tmp_path / "projects" / "my-app").resolve())
    assert manager.session_for(project_path) == "ses_abc"
    session_file = tmp_path / ".mydive" / "opencode_sessions.json"
    assert json.loads(session_file.read_text(encoding="utf-8"))[project_path] == "ses_abc"

    # Second call for the same project continues the stored session.
    manager.run("add older android support", "my-app")
    cmd2 = calls[1]["cmd"]
    assert cmd2[cmd2.index("-s") + 1] == "ses_abc"

    # new_session skips the stored session.
    manager.run("restart", "my-app", new_session=True)
    cmd3 = calls[2]["cmd"]
    assert "-s" not in cmd3 and "-c" not in cmd3

    # continue_last with unknown project uses -c.
    manager.run("continue", "another-app", continue_last=True)
    cmd4 = calls[3]["cmd"]
    assert "-c" in cmd4 and "-s" not in cmd4


def test_windows_cmd_shim_resolves_to_real_exe_and_keeps_multiline_prompt(tmp_path):
    import os

    if os.name != "nt":
        return
    exe = tmp_path / "node_modules" / "@opencode" / "cli" / "bin" / "opencode.exe"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"MZ" + b"0" * 64)
    shim = tmp_path / "opencode.cmd"
    shim.write_text(
        "@ECHO off\r\n"
        "SET dp0=%~dp0\r\n"
        '"%dp0%\\node_modules\\@opencode\\cli\\bin\\opencode.exe" %*\r\n',
        encoding="ascii",
    )
    manager = OpenCodeManager(root=tmp_path, opencode_bin=str(shim))
    assert Path(manager._resolve_bin()).resolve() == exe.resolve()
    prompt = "line 1\nline 2 with %PATH% & quotes \"x\"\nline 3"
    cmd = manager.build_command(prompt)
    assert cmd[0] == str(exe.resolve())
    assert cmd[-1] == prompt


def test_manager_run_error_and_timeout(tmp_path):
    manager = OpenCodeManager(root=tmp_path, runner=lambda cmd, cwd, timeout: FakeProc(returncode=2, stderr="boom"))
    manager._resolve_bin = lambda: "opencode"  # type: ignore[method-assign]
    with pytest.raises(RuntimeError, match="exited with code 2"):
        manager.run("x", "p")

    def timeout_runner(cmd, cwd, timeout):
        raise __import__("subprocess").TimeoutExpired(cmd, timeout)

    manager2 = OpenCodeManager(root=tmp_path, runner=timeout_runner)
    manager2._resolve_bin = lambda: "opencode"  # type: ignore[method-assign]
    with pytest.raises(RuntimeError, match="timed out"):
        manager2.run("x", "p", timeout_s=1)


def test_background_job_and_notification(tmp_path):
    done = threading.Event()
    notifications = []
    events = json_line(type="text", sessionID="ses_bg", part={"text": "app ready"})

    def runner(cmd, cwd, timeout):
        time.sleep(0.1)
        return FakeProc(stdout=events)

    manager = OpenCodeManager(
        root=tmp_path,
        runner=runner,
        notify=lambda text: (notifications.append(text), done.set()),
    )
    manager._resolve_bin = lambda: "opencode"  # type: ignore[method-assign]
    job = manager.start("build app", "bg-app")
    assert job.status == "running"
    assert done.wait(3.0)
    assert job.status == "completed"
    assert job.result_text == "app ready"
    assert job.session_id == "ses_bg"
    assert notifications == ["OpenCode finished the task: app ready"]


def test_background_job_failure(tmp_path):
    done = threading.Event()
    notifications = []
    manager = OpenCodeManager(
        root=tmp_path,
        runner=lambda cmd, cwd, timeout: FakeProc(returncode=1, stderr="failed hard"),
        notify=lambda text: (notifications.append(text), done.set()),
    )
    manager._resolve_bin = lambda: "opencode"  # type: ignore[method-assign]
    job = manager.start("x", "fail-app")
    assert done.wait(3.0)
    assert job.status == "failed"
    assert "failed hard" in job.error or "exited with code 1" in job.error
    assert notifications and notifications[0].startswith("OpenCode task failed")


def test_opencode_tool_actions(tmp_path):
    events = json_line(type="text", sessionID="ses_tool", part={"text": "ok"})
    tool = OpenCodeTool(
        {
            "_root": str(tmp_path),
            "_notify": lambda text: None,
            "opencode_bin": "opencode",
            "projects_root": str(tmp_path / "projects"),
        }
    )
    tool.manager._resolve_bin = lambda: "opencode"  # type: ignore[method-assign]
    tool.manager._runner = lambda cmd, cwd, timeout: FakeProc(stdout=events)

    res = tool.run(action="run", prompt="hello", project_dir="demo")
    assert "result: ok" in res.text and "ses_tool" in res.text
    assert tool.run(action="sessions").text.count("ses_tool") == 1
    started = tool.run(action="start", prompt="bg", project_dir="demo2")
    assert "job_id:" in started.text
    job_id = [line.split(": ")[1] for line in started.text.splitlines() if line.startswith("job_id:")][0]
    # Wait for background job to finish.
    for _ in range(100):
        st = tool.run(action="status", job_id=job_id)
        if "status: completed" in st.text:
            break
        time.sleep(0.02)
    assert "status: completed" in tool.run(action="result", job_id=job_id).text
    with pytest.raises(ValueError):
        tool.run(action="status", job_id="nope")
    with pytest.raises(ValueError):
        tool.run(action="unknown")


def test_open_code_tool_in_agent_loop(tmp_path):
    events = json_line(type="text", sessionID="ses_agent", part={"text": "created"})
    tool = OpenCodeTool(
        {"_root": str(tmp_path), "_notify": lambda text: None, "projects_root": str(tmp_path / "projects")}
    )
    tool.manager._resolve_bin = lambda: "opencode"  # type: ignore[method-assign]
    tool.manager._runner = lambda cmd, cwd, timeout: FakeProc(stdout=events)
    registry = ToolRegistry()
    registry.register(tool)

    class ScriptedLLM(LLMClient):
        def __init__(self):
            self.responses = [
                LLMResponse(tool_calls=[ToolCall(id="c1", name="opencode", arguments={"action": "run", "prompt": "make it", "project_dir": "app"})]),
                LLMResponse(content="Приложение создано."),
            ]

        def complete(self, messages, tools=None, session_id=None):
            return self.responses.pop(0)

    agent = Agent(ScriptedLLM(), registry)
    assert agent.run("сделай приложение") == "Приложение создано."


def _fake_control(responses):
    calls = []

    def runner(args, cwd, timeout):
        calls.append(list(args))
        if len(args) >= 4 and args[1] == "api" and args[2] == "GET":
            path = args[3]
            for key, value in responses.items():
                if path.startswith(key):
                    return SimpleNamespace(stdout=json.dumps(value, ensure_ascii=False), stderr="", returncode=0)
            return SimpleNamespace(stdout="", stderr="not found", returncode=1)
        if len(args) >= 2 and args[1] == "session" and args[2:4] == ["list", "--format"]:
            for key, value in responses.items():
                if key == f"cli:{cwd}":
                    return SimpleNamespace(stdout=json.dumps(value, ensure_ascii=False), stderr="", returncode=0)
            return SimpleNamespace(stdout="[]", stderr="", returncode=0)
        return SimpleNamespace(stdout="", stderr="unexpected command", returncode=1)

    return runner, calls


def test_manager_projects_sessions_current_and_session_resolution(tmp_path):
    project_a = tmp_path / "app-a"
    project_b = tmp_path / "app-b"
    project_a.mkdir()
    project_b.mkdir()
    sub_a = project_a / "sub"
    sub_a.mkdir()
    projects = [
        {
            "id": "proj-a",
            "canonical": str(project_a),
            "vcs": "git",
            "time": {"created": 1000, "updated": 2000, "active": 5000},
        },
        {
            "id": "proj-b",
            "canonical": str(project_b),
            "time": {"created": 1000, "updated": 9000, "active": 4000},
        },
    ]
    sessions = [
        {
            "id": "ses_active",
            "projectID": "proj-a",
            "title": "Current development",
            "time": {"created": 1000, "updated": 3000},
            "location": {"directory": str(project_a)},
            "agent": "build",
            "model": {"id": "deepseek-v4.1-flash", "providerID": "opencode-go"},
        },
        {
            "id": "ses_newer_idle",
            "projectID": "proj-b",
            "title": "Newer idle session",
            "time": {"created": 1000, "updated": 9000},
            "location": {"directory": str(project_b)},
        },
        {
            "id": "ses_sub",
            "projectID": "proj-a",
            "title": "Subdirectory session",
            "time": {"created": 1000, "updated": 7000},
            "location": {"directory": str(sub_a)},
        },
        {
            "id": "ses_child",
            "projectID": "proj-a",
            "parentID": "ses_active",
            "title": "Child exploration",
            "time": {"created": 1000, "updated": 9500},
            "location": {"directory": str(project_a)},
        },
        {
            "id": "ses_archived",
            "projectID": "proj-a",
            "title": "Old archived",
            "time": {"created": 1000, "updated": 8000, "archived": 8000},
            "location": {"directory": str(project_a)},
        },
        {
            "id": "ses_old",
            "projectID": "proj-a",
            "title": "Explicit old session",
            "time": {"created": 500, "updated": 600},
            "location": {"directory": str(project_a)},
        },
    ]
    control, calls = _fake_control(
        {
            "/api/project": projects,
            "/api/session/active": {"data": {"ses_active": {"type": "running"}}},
            "/api/session?": {"data": sessions},
            "/api/session/ses_old": {"data": sessions[-1]},
        }
    )
    manager = OpenCodeManager(root=tmp_path, projects_root=str(tmp_path), control_runner=control)
    manager._resolve_bin = lambda: "opencode"  # type: ignore[method-assign]

    listed_projects = manager.list_projects()
    assert [p["id"] for p in listed_projects] == ["proj-a", "proj-b"]
    assert listed_projects[0]["directory"] == str(project_a)
    assert listed_projects[0]["active_ms"] == 5000

    listed = manager.list_sessions(limit=10)
    assert [s["id"] for s in listed] == [
        "ses_newer_idle",
        "ses_sub",
        "ses_active",
        "ses_old",
    ]
    assert listed[2]["active"] is True
    assert listed[0]["active"] is False
    # project_dir filter includes sessions in subdirectories of the project.
    in_project_a = manager.list_sessions(project_dir=str(project_a), limit=10)
    assert [s["id"] for s in in_project_a] == ["ses_sub", "ses_active", "ses_old"]
    assert [s["id"] for s in manager.list_sessions(search="Newer", limit=10)] == ["ses_newer_idle"]
    assert [s["id"] for s in manager.list_sessions(include_children=True, include_archived=True, limit=10)] == [
        "ses_child",
        "ses_newer_idle",
        "ses_archived",
        "ses_sub",
        "ses_active",
        "ses_old",
    ]
    assert manager.current_session()["id"] == "ses_active"
    assert manager.current_session(project_dir=str(project_b))["id"] == "ses_newer_idle"
    assert manager.resolve_session("ses_old")["directory"] == str(project_a)

    # Explicit session_id without project_dir runs in the session's own directory.
    run_calls = []

    def runner(cmd, cwd, timeout):
        run_calls.append((cmd, cwd))
        sid = cmd[cmd.index("-s") + 1] if "-s" in cmd else "ses_new"
        events = json_line(type="text", sessionID=sid, part={"text": "continued"})
        return FakeProc(stdout=events)

    manager._runner = runner
    parsed = manager.run("continue work", session_id="ses_old")
    assert parsed.session_id == "ses_old"
    assert parsed.project_dir == str(project_a)
    assert run_calls[-1][1] == str(project_a)
    assert run_calls[-1][0][run_calls[-1][0].index("-s") + 1] == "ses_old"

    # current=true picks the active session and its directory automatically.
    parsed2 = manager.run("continue current", current=True)
    assert parsed2.session_id == "ses_active"
    assert run_calls[-1][1] == str(project_a)
    assert run_calls[-1][0][run_calls[-1][0].index("-s") + 1] == "ses_active"
    with pytest.raises(ValueError, match="either session_id or current"):
        manager.run("x", session_id="ses_old", current=True)


def test_manager_list_sessions_cli_fallback_and_fallback_projects(tmp_path):
    project = tmp_path / "local-project"
    project.mkdir()
    cli_sessions = [
        {
            "id": "ses_cli",
            "title": "Local session",
            "updated": 5000,
            "created": 1000,
            "projectId": "proj-local",
            "directory": str(project),
        }
    ]

    def control(args, cwd, timeout):
        if "api" in args:
            return SimpleNamespace(stdout="", stderr="api unsupported", returncode=1)
        if "session" in args and "list" in args:
            return SimpleNamespace(stdout=json.dumps(cli_sessions), stderr="", returncode=0)
        return SimpleNamespace(stdout="", stderr="unexpected", returncode=1)

    manager = OpenCodeManager(
        root=tmp_path,
        default_project_dir=str(project),
        control_runner=control,
    )
    manager._resolve_bin = lambda: "opencode"  # type: ignore[method-assign]
    sessions = manager.list_sessions(limit=5)
    assert [s["id"] for s in sessions] == ["ses_cli"]
    assert sessions[0]["directory"] == str(project)
    assert manager.current_session()["id"] == "ses_cli"
    projects = manager.list_projects()
    assert any(p["directory"] == str(project.resolve()) for p in projects)


def test_manager_parallel_batch_and_tool_inspection_actions(tmp_path):
    project_a = tmp_path / "p1"
    project_b = tmp_path / "p2"
    project_a.mkdir()
    project_b.mkdir()
    barrier = threading.Barrier(2, timeout=4.0)
    run_calls: list[tuple[list[str], str]] = []
    calls_lock = threading.Lock()

    def runner(cmd, cwd, timeout):
        with calls_lock:
            run_calls.append((cmd, cwd))
        barrier.wait()
        session_id = "ses_p1" if Path(cwd).name == "p1" else "ses_p2"
        return FakeProc(stdout=json_line(type="text", sessionID=session_id, part={"text": f"done {Path(cwd).name}"}))

    projects = [
        {"id": "proj-b", "canonical": str(project_b), "time": {"updated": 2000, "active": 4000}},
        {"id": "proj-a", "canonical": str(project_a), "time": {"updated": 1000, "active": 3000}},
    ]
    sessions = [
        {
            "id": "ses_p1",
            "projectID": "proj-a",
            "title": "Project One",
            "time": {"created": 1000, "updated": 3000},
            "location": {"directory": str(project_a)},
        },
        {
            "id": "ses_p2",
            "projectID": "proj-b",
            "title": "Project Two",
            "time": {"created": 1000, "updated": 4000},
            "location": {"directory": str(project_b)},
        },
    ]
    control, control_calls = _fake_control(
        {
            "/api/project": projects,
            "/api/session/active": {"data": {}},
            "/api/session?": {"data": sessions},
            "/api/session/ses_p1": {"data": sessions[0]},
        }
    )
    tool = OpenCodeTool(
        {
            "_root": str(tmp_path / "state"),
            "_notify": lambda text: None,
            "opencode_bin": "opencode",
            "projects_root": str(tmp_path),
            "_control_runner": control,
        }
    )
    tool.manager._resolve_bin = lambda: "opencode"  # type: ignore[method-assign]
    tool.manager._runner = runner

    projects_text = tool.run(action="projects").text
    assert "OpenCode projects (2)" in projects_text
    assert "proj-b" in projects_text and "proj-a" in projects_text
    sessions_text = tool.run(action="list_sessions", limit=5).text
    assert "ses_p2" in sessions_text and "Project One" in sessions_text
    current_text = tool.run(action="current").text
    assert "session_id: ses_p2" in current_text
    assert "Continue it with action='run' or 'start'" in current_text

    batch_text = tool.run(
        action="batch",
        tasks=[
            {"prompt": "task in project one", "project_dir": "p1", "session_id": "ses_p1"},
            {"prompt": "task in current project", "current": True},
        ],
    ).text
    assert "Started 2 background OpenCode jobs in parallel" in batch_text
    jobs_text = ""
    for _ in range(200):
        jobs_text = tool.run(action="jobs").text
        if jobs_text.count("status: completed") == 2:
            break
        time.sleep(0.02)
    assert jobs_text.count("status: completed") == 2
    assert len(run_calls) == 2
    assert {Path(cwd).name for _, cwd in run_calls} == {"p1", "p2"}
    # The second batch item resolved current=true to ses_p2 in project p2.
    p2_call = next(cmd for cmd, cwd in run_calls if Path(cwd).name == "p2")
    assert p2_call[p2_call.index("-s") + 1] == "ses_p2"
    p1_call = next(cmd for cmd, cwd in run_calls if Path(cwd).name == "p1")
    assert p1_call[p1_call.index("-s") + 1] == "ses_p1"

    with pytest.raises(ValueError, match="non-empty list"):
        tool.run(action="batch", tasks=[])
    with pytest.raises(ValueError, match="prompt is required"):
        tool.run(action="batch", tasks=[{"project_dir": "p1"}])
    with pytest.raises(ValueError, match="either session_id or current"):
        tool.run(action="run", prompt="x", session_id="ses_p1", current=True)
