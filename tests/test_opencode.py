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
