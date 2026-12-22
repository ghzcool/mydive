"""Tests for two-way communication between the main session and child sessions."""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

from mydive.agent import Agent
from mydive.child_sessions import ChildSessionManager, _reply_confirms
from mydive.config import Config
from mydive.llm.base import LLMClient, LLMResponse, ToolCall
from mydive.tools.base import Tool, ToolRegistry, ToolResult
from mydive.tools.child_sessions import ChildSessionsTool


def _cfg(tmp_path: Path) -> Config:
    return Config(
        {
            "llm": {"max_steps": 8, "context_window_tokens": 100000},
            "images": {"enabled": False},
            "memory": {"path": ".mydive/memory.md"},
            "skills": {"path": ".mydive/skills.md", "auto_learn": False},
        },
        tmp_path,
    )


def _wait_idle(manager: ChildSessionManager, sid: str, timeout: float = 5.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        info = manager.get_session(sid)
        if info["state"] != "running":
            return info
        time.sleep(0.02)
    raise AssertionError(f"child session {sid} did not finish")


class ScriptedLLM(LLMClient):
    def __init__(self, responses: list[LLMResponse]):
        self.responses = list(responses)
        self.calls: list[list[dict]] = []

    def complete(self, messages, tools=None, session_id=None):
        self.calls.append([dict(message) for message in messages])
        if self.responses:
            return self.responses.pop(0)
        return LLMResponse(content="ok")


def test_child_asks_parent_and_waits_for_reply(tmp_path: Path, monkeypatch):
    llm = ScriptedLLM(
        [
            LLMResponse(
                tool_calls=[
                    ToolCall(
                        id="ask1",
                        name="parent_session",
                        arguments={
                            "action": "ask",
                            "message": "Подтверди удаление файла X?",
                            "timeout_s": 5,
                        },
                    )
                ]
            ),
            LLMResponse(content="Подтверждение получено."),
        ]
    )
    monkeypatch.setattr("mydive.child_sessions.create_llm", lambda cfg: llm)
    events: list[tuple[str, dict]] = []
    question_seen = threading.Event()

    def on_event(text: str, info: dict) -> None:
        events.append((text, info))
        if info.get("kind") == "question":
            question_seen.set()

    manager = ChildSessionManager(_cfg(tmp_path), on_report=on_event)
    tool = ChildSessionsTool({"_child_manager": manager})
    try:
        started = manager.start_task(task="Удали файл X", tools=[], role="cleaner")
        sid = started["session_id"]
        assert question_seen.wait(3), "child question was not delivered to parent"
        question = next((text, info) for text, info in events if info.get("kind") == "question")
        assert question[0].startswith("[Child session question]")
        assert "Подтверди удаление файла X?" in question[0]
        request_id = question[1]["request_id"]
        assert request_id in question[0]
        # The child is blocked in parent_session ask until the parent replies.
        assert manager.get_session(sid)["state"] == "running"
        time.sleep(0.15)
        assert manager.get_session(sid)["state"] == "running"

        reply = json.loads(tool.run(action="reply", request_id=request_id, message="Да, можно").text)
        assert reply["mode"] == "reply" and reply["delivered"] is True
        info = _wait_idle(manager, sid)
        assert info["state"] == "idle"
        assert info["last_result"] == "Подтверждение получено."
        # The parent's reply was returned as the parent_session tool result.
        tool_messages = [str(m.get("content") or "") for m in llm.calls[1]]
        assert any("Да, можно" in content and "replied" in content for content in tool_messages)
        report_events = [text for text, info in events if info.get("kind") == "report"]
        assert any("[Child session report]" in text for text in report_events)
        log = manager.get_session_log(sid)
        assert any("[parent] question" in line for line in log)
        assert any("[parent] reply" in line and "Да, можно" in line for line in log)
    finally:
        manager.close()


def test_parent_sends_message_to_running_child_and_child_sends_update(tmp_path: Path, monkeypatch):
    class ParentMessageLLM(LLMClient):
        def __init__(self):
            self.calls: list[list[dict]] = []
            self.first_started = threading.Event()
            self.gate = threading.Event()

        def complete(self, messages, tools=None, session_id=None):
            self.calls.append([dict(message) for message in messages])
            if len(self.calls) == 1:
                self.first_started.set()
                assert self.gate.wait(3), "test gate was not released"
                return LLMResponse(
                    tool_calls=[
                        ToolCall(
                            id="upd1",
                            name="parent_session",
                            arguments={"action": "send", "message": "Начал работу"},
                        )
                    ]
                )
            return LLMResponse(content="Готово с учётом сообщения родителя.")

    llm = ParentMessageLLM()
    monkeypatch.setattr("mydive.child_sessions.create_llm", lambda cfg: llm)
    events: list[tuple[str, dict]] = []
    manager = ChildSessionManager(_cfg(tmp_path), on_report=lambda text, info: events.append((text, info)))
    tool = ChildSessionsTool({"_child_manager": manager})
    try:
        started = manager.start_task(task="Обработай файл", tools=[], role="worker")
        sid = started["session_id"]
        assert llm.first_started.wait(3)
        sent = json.loads(
            tool.run(
                action="send",
                session_id=sid,
                message="Новые инструкции: используй файл B",
            ).text
        )
        assert sent["delivered"] is True and sent["mode"] == "delivered"
        llm.gate.set()
        info = _wait_idle(manager, sid)
        assert info["last_result"] == "Готово с учётом сообщения родителя."
        assert len(llm.calls) >= 2
        second_call_text = "\n".join(str(m.get("content") or "") for m in llm.calls[1])
        assert "Message from the main (parent) session" in second_call_text
        assert "используй файл B" in second_call_text
        update_events = [text for text, info in events if info.get("kind") == "message"]
        assert any("[Child session message]" in text and "Начал работу" in text for text in update_events)
    finally:
        manager.close()


def test_child_tool_confirmation_asks_parent_and_waits(tmp_path: Path, monkeypatch):
    executed: list[dict] = []

    class RiskyTool(Tool):
        name = "risky"
        description = "Test tool that requires confirmation."
        parameters = {"type": "object", "properties": {}, "required": []}

        def requires_confirmation(self, args):
            return "run risky test action"

        def run(self, **kwargs):
            executed.append(dict(kwargs))
            return ToolResult(text="risky done")

    registry = ToolRegistry()
    registry.register(RiskyTool())

    def fake_build_registry(cfg, **kwargs):
        return registry

    monkeypatch.setattr("mydive.child_sessions.build_default_registry", fake_build_registry)
    llm = ScriptedLLM(
        [
            LLMResponse(tool_calls=[ToolCall(id="r1", name="risky", arguments={})]),
            LLMResponse(content="Выполнено после подтверждения."),
        ]
    )
    monkeypatch.setattr("mydive.child_sessions.create_llm", lambda cfg: llm)
    events: list[tuple[str, dict]] = []
    confirm_seen = threading.Event()

    def on_event(text: str, info: dict) -> None:
        events.append((text, info))
        if info.get("kind") == "confirmation_request":
            confirm_seen.set()

    manager = ChildSessionManager(_cfg(tmp_path), on_report=on_event)
    tool = ChildSessionsTool({"_child_manager": manager})
    try:
        started = manager.start_task(task="Выполни рискованное действие", tools=[], role="worker")
        sid = started["session_id"]
        assert confirm_seen.wait(3), "confirmation request was not delivered to parent"
        event_text, event_info = next(
            (text, info) for text, info in events if info.get("kind") == "confirmation_request"
        )
        assert event_text.startswith("[Child session confirmation request]")
        assert "run risky test action" in event_text
        # The tool must not execute before the parent confirms, and the child waits.
        assert executed == []
        time.sleep(0.15)
        assert executed == []
        assert manager.get_session(sid)["state"] == "running"
        sent = json.loads(
            tool.run(
                action="send",
                session_id=sid,
                message="Да, разрешаю выполнить.",
            ).text
        )
        assert sent["mode"] == "reply" and sent["request_id"] == event_info["request_id"]
        info = _wait_idle(manager, sid)
        assert info["last_result"] == "Выполнено после подтверждения."
        assert executed == [{}]
        assert any("risky done" in str(m.get("content") or "") for m in llm.calls[-1])
    finally:
        manager.close()


def test_reply_confirms_parsing():
    assert _reply_confirms("Да")
    assert _reply_confirms("да, можно")
    assert _reply_confirms("Yes, proceed")
    assert _reply_confirms("Подтверждаю")
    assert not _reply_confirms("нет")
    assert not _reply_confirms("No, cannot")
    assert not _reply_confirms("Нельзя")
    assert not _reply_confirms("")


def test_agent_external_parent_message_survives_run_start():
    llm = ScriptedLLM([LLMResponse(content="done")])
    agent = Agent(llm, ToolRegistry())
    agent.inject_external_message("родитель: продолжай с шага 2", source="parent")
    assert agent.run("task") == "done"
    first_call = "\n".join(str(m.get("content") or "") for m in llm.calls[0])
    assert "Message from the main (parent) session" in first_call
    assert "родитель: продолжай с шага 2" in first_call


def test_parent_send_wakes_idle_child_with_message_as_new_task(tmp_path: Path, monkeypatch):
    llm = ScriptedLLM(
        [
            LLMResponse(content="first result"),
            LLMResponse(content="woken result"),
        ]
    )
    monkeypatch.setattr("mydive.child_sessions.create_llm", lambda cfg: llm)
    events: list[tuple[str, dict]] = []
    manager = ChildSessionManager(
        _cfg(tmp_path), on_report=lambda text, info: events.append((text, info))
    )
    tool = ChildSessionsTool({"_child_manager": manager})
    try:
        started = manager.start_task(task="first task", tools=[], role="worker")
        sid = started["session_id"]
        assert _wait_idle(manager, sid)["last_result"] == "first result"
        assert manager.get_session(sid)["state"] == "idle"

        sent = json.loads(
            tool.run(action="send", session_id=sid, message="follow up task").text
        )
        assert sent["delivered"] is True
        assert sent["mode"] == "woken" and sent.get("woken") is True
        assert manager.get_session(sid)["state"] == "running"

        info = _wait_idle(manager, sid)
        assert info["state"] == "idle"
        assert info["last_result"] == "woken result"
        assert len(llm.calls) >= 2
        second_call = "\n".join(str(m.get("content") or "") for m in llm.calls[1])
        assert "follow up task" in second_call
        assert "first result" in second_call  # previous history preserved
        reports = [text for text, info in events if info.get("kind") == "report"]
        assert any("woken result" in text for text in reports)
    finally:
        manager.close()


def test_parent_send_wakes_restored_idle_child_without_agent(tmp_path: Path, monkeypatch):
    first_llm = ScriptedLLM([LLMResponse(content="original result")])
    monkeypatch.setattr("mydive.child_sessions.create_llm", lambda cfg: first_llm)
    manager = ChildSessionManager(_cfg(tmp_path))
    started = manager.start_task(task="original task", tools=["ffmpeg"], role="media")
    sid = started["session_id"]
    assert _wait_idle(manager, sid)["last_result"] == "original result"
    manager.close()

    second_llm = ScriptedLLM([LLMResponse(content="restored result")])
    monkeypatch.setattr("mydive.child_sessions.create_llm", lambda cfg: second_llm)
    events: list[tuple[str, dict]] = []
    restored = ChildSessionManager(
        _cfg(tmp_path), on_report=lambda text, info: events.append((text, info))
    )
    try:
        assert restored.get_session(sid)["state"] == "idle"
        result = restored.send_to_child(session_id=sid, message="continue restored")
        assert result["mode"] == "woken" and result.get("woken") is True
        info = _wait_idle(restored, sid)
        assert info["last_result"] == "restored result"
        assert "continue restored" in "\n".join(
            str(m.get("content") or "") for m in second_llm.calls[0]
        )
        assert any(
            info.get("kind") == "report" and "restored result" in text
            for text, info in events
        )
    finally:
        restored.close()


def test_cancel_wakes_child_waiting_for_parent_reply(tmp_path: Path, monkeypatch):
    llm = ScriptedLLM(
        [
            LLMResponse(
                tool_calls=[
                    ToolCall(
                        id="ask1",
                        name="parent_session",
                        arguments={"action": "ask", "message": "Жду ответа", "timeout_s": 60},
                    )
                ]
            )
        ]
    )
    monkeypatch.setattr("mydive.child_sessions.create_llm", lambda cfg: llm)
    question_seen = threading.Event()
    manager = ChildSessionManager(
        _cfg(tmp_path),
        on_report=lambda text, info: question_seen.set() if info.get("kind") == "question" else None,
    )
    tool = ChildSessionsTool({"_child_manager": manager})
    try:
        started = manager.start_task(task="Спроси родителя и жди", tools=[], role="worker")
        sid = started["session_id"]
        assert question_seen.wait(3)
        assert manager.get_session(sid)["state"] == "running"
        manager.cancel_session(sid)
        info = _wait_idle(manager, sid, timeout=3.0)
        assert info["state"] == "idle"
        # Unknown request ids are rejected instead of silently ignored.
        import pytest

        with pytest.raises(ValueError):
            tool.run(action="reply", request_id="missing-request", message="ответ")
    finally:
        manager.close()
