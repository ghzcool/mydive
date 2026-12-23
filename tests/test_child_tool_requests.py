"""Tests for dynamic child tool requests, parallel shell access and tool planning."""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import pytest

from mydive.child_sessions import (
    CHILD_RESOURCE_GROUPS,
    ChildSessionManager,
    plan_child_tools,
)
from mydive.config import Config
from mydive.llm.base import LLMClient, LLMResponse, ToolCall
from mydive.tools.child_sessions import ChildSessionsTool


def _cfg(tmp_path: Path, **extra: object) -> Config:
    data = {
        "llm": {"max_steps": 10, "context_window_tokens": 100000},
        "images": {"enabled": False},
        "memory": {"path": ".mydive/memory.md"},
        "skills": {"path": ".mydive/skills.md", "auto_learn": False},
    }
    data.update(extra)
    return Config(data, tmp_path)


def _wait_until(predicate, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.02)
    raise AssertionError("condition was not met in time")


class RecordingLLM(LLMClient):
    def __init__(self, responses: list[LLMResponse]):
        self.responses = list(responses)
        self.calls: list[list[dict]] = []
        self.schemas: list[list[str]] = []

    def complete(self, messages, tools=None, session_id=None):
        self.calls.append([dict(message) for message in messages])
        self.schemas.append([str((tool.get("function") or {}).get("name") or "") for tool in (tools or [])])
        if self.responses:
            return self.responses.pop(0)
        return LLMResponse(content="done")


def test_child_requests_missing_tool_and_parent_grants_it(tmp_path: Path, monkeypatch):
    llm = RecordingLLM(
        [
            LLMResponse(
                tool_calls=[
                    ToolCall(
                        id="tr1",
                        name="parent_session",
                        arguments={
                            "action": "request_tool",
                            "tool": "view_image",
                            "reason": "Need to inspect the supplied screenshot.png to finish the task",
                            "timeout_s": 5,
                        },
                    )
                ]
            ),
            LLMResponse(content="Viewed the required image."),
        ]
    )
    monkeypatch.setattr("mydive.child_sessions.create_llm", lambda cfg: llm)
    events: list[tuple[str, dict]] = []
    request_ready = threading.Event()

    def on_report(text: str, info: dict) -> None:
        events.append((text, info))
        if info.get("kind") == "tool_request":
            request_ready.set()

    manager = ChildSessionManager(_cfg(tmp_path), on_report=on_report)
    parent_tool = ChildSessionsTool({"_child_manager": manager})
    try:
        started = manager.start_task(task="Inspect screenshot.png and report", tools=[], role="viewer")
        sid = started["session_id"]
        assert request_ready.wait(3), "child tool request was not delivered to parent"
        event_text, event_info = next(
            (text, info) for text, info in events if info.get("kind") == "tool_request"
        )
        assert event_text.startswith("[Child session tool request]")
        assert "Requested tool: view_image" in event_text
        assert "supplied screenshot.png" in event_text
        request_id = event_info["request_id"]
        assert request_id in event_text
        assert "view_image" not in llm.schemas[0]
        assert manager.get_session(sid)["state"] == "running"

        granted = json.loads(
            parent_tool.run(action="grant_tool", request_id=request_id).text
        )
        assert granted["granted"] is True and granted["status"] == "granted"
        assert granted["tool"] == "view_image" and granted["mode"] == "reply"

        info = manager.get_session(sid)
        _wait_until(lambda: manager.get_session(sid)["state"] == "idle")
        info = manager.get_session(sid)
        assert info["last_result"] == "Viewed the required image."
        assert "view_image" in info["allowed_tools"]
        assert "view_image" in llm.schemas[1]
        log = manager.get_session_log(sid)
        assert any("[parent] grant_tool view_image" in line for line in log)
        assert any("[session] tool granted: view_image" in line for line in log)
        assert any("не удалось" not in line for line in log)
    finally:
        manager.close()


def test_child_requests_tool_and_parent_denies_off_task_request(tmp_path: Path, monkeypatch):
    llm = RecordingLLM(
        [
            LLMResponse(
                tool_calls=[
                    ToolCall(
                        id="tr1",
                        name="parent_session",
                        arguments={
                            "action": "request_tool",
                            "tool": "shell",
                            "reason": "I want to run unrelated commands",
                            "timeout_s": 5,
                        },
                    )
                ]
            ),
            LLMResponse(content="Denied; continuing with the assigned task."),
        ]
    )
    monkeypatch.setattr("mydive.child_sessions.create_llm", lambda cfg: llm)
    events: list[tuple[str, dict]] = []
    request_ready = threading.Event()

    def on_report(text: str, info: dict) -> None:
        events.append((text, info))
        if info.get("kind") == "tool_request":
            request_ready.set()

    manager = ChildSessionManager(_cfg(tmp_path), on_report=on_report)
    parent_tool = ChildSessionsTool({"_child_manager": manager})
    try:
        started = manager.start_task(task="Summarize memory notes", tools=[], role="summarizer")
        sid = started["session_id"]
        assert request_ready.wait(3)
        request_id = next(info["request_id"] for _text, info in events if info.get("kind") == "tool_request")
        denied = json.loads(
            parent_tool.run(
                action="deny_tool",
                request_id=request_id,
                reason="Off-task: shell is not needed for summarizing notes",
            ).text
        )
        assert denied["granted"] is False and denied["status"] == "denied"
        assert denied["tool"] == "shell" and denied["reason"]
        _wait_until(lambda: manager.get_session(sid)["state"] == "idle")
        info = manager.get_session(sid)
        assert info["last_result"] == "Denied; continuing with the assigned task."
        assert "shell" not in info["allowed_tools"]
        assert "shell" not in llm.schemas[1]
        tool_result_text = "\n".join(
            str(message.get("content") or "") for message in llm.calls[1] if message.get("role") == "tool"
        )
        assert '"granted": false' in tool_result_text
        log = manager.get_session_log(sid)
        assert any("[parent] deny_tool shell" in line for line in log)
    finally:
        manager.close()


def test_tool_request_validation_and_already_allowed(tmp_path: Path, monkeypatch):
    manager = ChildSessionManager(_cfg(tmp_path))
    try:
        with pytest.raises(ValueError, match="unknown tool"):
            manager.request_tool("missing", "no_such_tool", "reason")
        with pytest.raises(ValueError, match="cannot be allocated"):
            manager.request_tool("missing", "ask_user", "reason")
        with pytest.raises(ValueError, match="disabled"):
            manager.request_tool("missing", "imagegen", "reason")
        with pytest.raises(ValueError, match="not found"):
            manager.request_tool("missing", "view_image", "reason")
        with pytest.raises(ValueError, match="no pending tool request"):
            ChildSessionsTool({"_child_manager": manager}).run(action="grant_tool", session_id="missing")
        assert "shell" not in CHILD_RESOURCE_GROUPS

        llm = RecordingLLM([LLMResponse(content="ok")])
        monkeypatch.setattr("mydive.child_sessions.create_llm", lambda cfg: llm)
        started = manager.start_task(task="use memory", tools=["view_image"], role="viewer")
        assert manager.request_tool(started["session_id"], "view_image", "already there")["status"] == "already_allowed"
        _wait_until(lambda: manager.get_session(started["session_id"])["state"] == "idle")
    finally:
        manager.close()


def test_dynamic_imagegen_grant_waits_for_exclusive_vram_resource(tmp_path: Path, monkeypatch):
    class RouterLLM(LLMClient):
        def __init__(self) -> None:
            self.a_entered = threading.Event()
            self.a_gate = threading.Event()
            self.b_second = threading.Event()
            self.b_schemas: list[str] = []
            self.calls: list[str] = []

        def complete(self, messages, tools=None, session_id=None):
            prompt = "\n".join(str(message.get("content") or "") for message in messages)
            names = [str((tool.get("function") or {}).get("name") or "") for tool in (tools or [])]
            if "GEN_TASK_MARKER" in prompt:
                self.calls.append("a")
                self.a_entered.set()
                self.a_gate.wait(5)
                return LLMResponse(content="gen finished")
            if "REQ_TASK_MARKER" in prompt:
                self.calls.append("b")
                if "imagegen" in names:
                    self.b_schemas = names
                    self.b_second.set()
                    return LLMResponse(content="imagegen task finished")
                return LLMResponse(
                    tool_calls=[
                        ToolCall(
                            id="tr-img",
                            name="parent_session",
                            arguments={
                                "action": "request_tool",
                                "tool": "imagegen",
                                "reason": "Need to generate the picture requested in this task",
                                "timeout_s": 8,
                            },
                        )
                    ]
                )
            raise AssertionError(f"unexpected prompt: {prompt[:200]}")

    router = RouterLLM()
    monkeypatch.setattr("mydive.child_sessions.create_llm", lambda cfg: router)
    cfg = _cfg(tmp_path, images={"enabled": True})
    events: list[tuple[str, dict]] = []
    request_ready = threading.Event()

    def on_report(text: str, info: dict) -> None:
        events.append((text, info))
        if info.get("kind") == "tool_request":
            request_ready.set()

    manager = ChildSessionManager(cfg, on_report=on_report)
    try:
        first = manager.start_task(task="GEN_TASK_MARKER", tools=["imagegen"], role="gen-a")
        assert router.a_entered.wait(3)
        second = manager.start_task(task="REQ_TASK_MARKER", tools=[], role="worker-b")
        assert second["session_id"] != first["session_id"]
        assert request_ready.wait(3)
        request_id = next(
            info["request_id"] for _text, info in events if info.get("kind") == "tool_request"
        )
        granted = manager.grant_tool(request_id=request_id)
        assert granted["granted"] is True
        # Session A holds the exclusive imagegen resource, so B must wait before
        # receiving the imagegen tool (no simultaneous VRAM access).
        time.sleep(0.25)
        assert manager.get_session(second["session_id"])["state"] == "running"
        assert not router.b_second.is_set()
        router.a_gate.set()
        _wait_until(
            lambda: manager.get_session(first["session_id"])["state"] == "idle"
            and manager.get_session(second["session_id"])["state"] == "idle",
            timeout=5.0,
        )
        assert router.b_second.is_set()
        assert "imagegen" in router.b_schemas
        assert "imagegen" in manager.get_session(second["session_id"])["allowed_tools"]
    finally:
        router.a_gate.set()
        manager.close()


def test_plan_child_tools_uses_llm_and_filters_catalog(tmp_path: Path):
    class PlanLLM(LLMClient):
        def __init__(self) -> None:
            self.calls: list[list[dict]] = []

        def complete(self, messages, tools=None, session_id=None):
            self.calls.append([dict(message) for message in messages])
            return LLMResponse(
                content='```json\n["shell", "read_file", "view_image", "ask_user", "bogus", "shell"]\n```'
            )

    planner = PlanLLM()
    cfg = _cfg(tmp_path, images={"enabled": False})
    result = plan_child_tools(cfg, "Read project files and run tests", "in project alpha", llm=planner)
    assert result == ["shell", "read_file", "view_image"]
    assert len(planner.calls) == 1
    system = str(planner.calls[0][0].get("content") or "")
    user = str(planner.calls[0][1].get("content") or "")
    assert "minimal complete set" in system and "JSON array" in system
    assert "Task:\nRead project files and run tests" in user
    assert "in project alpha" in user
    assert "- shell:" in user and "- read_file:" in user and "- view_image:" in user
    assert "- ask_user:" not in user and "- imagegen:" not in user and "- child_sessions:" not in user


def test_plan_child_tools_parses_dict_and_falls_back_on_errors(tmp_path: Path):
    class DictLLM(LLMClient):
        def complete(self, messages, tools=None, session_id=None):
            return LLMResponse(content='{"tools": ["browser", "not_a_tool"]}')

    cfg = _cfg(tmp_path)
    assert plan_child_tools(cfg, "find weather", llm=DictLLM()) == ["browser"]

    class FailingLLM(LLMClient):
        def complete(self, messages, tools=None, session_id=None):
            raise RuntimeError("planner offline")

    logs: list[str] = []
    assert plan_child_tools(cfg, "do work", llm=FailingLLM(), log=logs.append) == []
    assert logs and "planner failed" in logs[0]

    class PlainLLM(LLMClient):
        def complete(self, messages, tools=None, session_id=None):
            return LLMResponse(content="shell\nread_file\nunknown")

    assert plan_child_tools(cfg, "do work", llm=PlainLLM()) == ["shell", "read_file"]


def test_child_sessions_start_without_tools_runs_planner_first(tmp_path: Path, monkeypatch):
    cfg = _cfg(tmp_path)
    planned: list[tuple[str, str]] = []

    def fake_plan(cfg_arg, task, context="", **kwargs):
        planned.append((task, context))
        return ["memory"]

    llm = RecordingLLM([LLMResponse(content="remembered")])
    monkeypatch.setattr("mydive.child_sessions.plan_child_tools", fake_plan)
    monkeypatch.setattr("mydive.child_sessions.create_llm", lambda cfg_arg: llm)
    manager = ChildSessionManager(cfg)
    tool = ChildSessionsTool({"_child_manager": manager, "_cfg": cfg})
    try:
        started = json.loads(
            tool.run(action="start", task="Remember that the user likes tea", role="memory-worker").text
        )
        assert started["allowed_tools"] == ["memory"]
        assert planned == [("Remember that the user likes tea", "")]
        _wait_until(lambda: manager.get_session(started["session_id"])["state"] == "idle")
        assert "memory" in llm.schemas[0]
        assert manager.get_session(started["session_id"])["last_result"] == "remembered"
    finally:
        manager.close()
