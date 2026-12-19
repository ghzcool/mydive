"""Hard main-session one-action-per-turn limit and child-report sequencing."""

from __future__ import annotations

from pathlib import Path

from mydive.agent import (
    MAIN_SESSION_MAX_ACTIONS,
    Agent,
    default_system_prompt,
)
from mydive.app import build_agent
from mydive.config import Config
from mydive.llm.base import LLMClient, LLMResponse, ToolCall
from mydive.runtime.voice import VoiceAssistant
from mydive.tools.base import Tool, ToolRegistry, ToolResult


class CountingTool(Tool):
    name = "count"
    description = "Count calls."
    parameters = {"type": "object", "properties": {}}

    def __init__(self):
        super().__init__()
        self.calls: list[dict] = []

    def run(self, **kwargs):
        self.calls.append(dict(kwargs))
        return ToolResult(text=f"counted {len(self.calls)}")


class ScriptedMainLLM(LLMClient):
    def __init__(self, responses: list[LLMResponse]):
        self.responses = list(responses)
        self.calls: list[tuple[list[dict], list[dict] | None]] = []

    def complete(self, messages, tools=None, session_id=None):
        self.calls.append((list(messages), tools))
        if self.responses:
            return self.responses.pop(0)
        return LLMResponse(content="final report")


def _registry(tool: CountingTool) -> ToolRegistry:
    registry = ToolRegistry()
    registry.register(tool)
    return registry


def test_main_agent_executes_at_most_one_action_then_reports_and_closes():
    tool = CountingTool()
    llm = ScriptedMainLLM(
        [
            LLMResponse(tool_calls=[ToolCall(id="c1", name="count", arguments={})]),
            LLMResponse(content="Готово, одно действие выполнено."),
        ]
    )
    agent = Agent(
        llm,
        _registry(tool),
        max_steps=20,
        max_actions_per_run=MAIN_SESSION_MAX_ACTIONS,
    )
    answer = agent.run("сделай задачу из двух шагов")
    assert answer == "Готово, одно действие выполнено."
    assert len(tool.calls) == 1
    # Second LLM call is the forced final-report call with tools disabled.
    assert len(llm.calls) == 2
    assert llm.calls[1][1] is None
    # History is valid for the next turn: assistant tool_calls have matching tool results.
    tool_call_msg = next(m for m in agent.messages if m.get("tool_calls"))
    call_ids = {c["id"] for c in tool_call_msg["tool_calls"]}
    result_ids = {m["tool_call_id"] for m in agent.messages if m.get("role") == "tool"}
    assert call_ids <= result_ids


def test_main_agent_rejects_extra_parallel_tool_calls_in_one_response():
    tool = CountingTool()
    llm = ScriptedMainLLM(
        [
            LLMResponse(
                tool_calls=[
                    ToolCall(id="c1", name="count", arguments={"n": 1}),
                    ToolCall(id="c2", name="count", arguments={"n": 2}),
                ]
            ),
            LLMResponse(content="Отчитался после одного действия."),
        ]
    )
    agent = Agent(
        llm,
        _registry(tool),
        max_actions_per_run=1,
    )
    answer = agent.run("два действия")
    assert answer == "Отчитался после одного действия."
    assert len(tool.calls) == 1 and tool.calls[0] == {"n": 1}
    tool_messages = [m for m in agent.messages if m.get("role") == "tool"]
    assert [m["tool_call_id"] for m in tool_messages] == ["c1", "c2"]
    assert "action limit" in tool_messages[1]["content"].lower()


def test_main_agent_ignores_tool_calls_in_forced_final_call():
    tool = CountingTool()
    llm = ScriptedMainLLM(
        [
            LLMResponse(tool_calls=[ToolCall(id="c1", name="count", arguments={})]),
            LLMResponse(
                content="Краткий отчёт.",
                tool_calls=[ToolCall(id="c2", name="count", arguments={})],
            ),
        ]
    )
    agent = Agent(llm, _registry(tool), max_actions_per_run=1)
    assert agent.run("нельзя продолжать") == "Краткий отчёт."
    assert len(tool.calls) == 1
    assert all(
        "c2" not in {c.get("id") for c in (m.get("tool_calls") or [])}
        for m in agent.messages
    )


def test_main_agent_rejects_blocking_child_wait_and_retries_delegation():
    class DelegateTool(Tool):
        name = "child_sessions"
        description = "Delegate."
        parameters = {"type": "object", "properties": {}}

        def __init__(self):
            super().__init__()
            self.calls: list[dict] = []

        def run(self, **kwargs):
            self.calls.append(dict(kwargs))
            return ToolResult(text="started")

    delegate = DelegateTool()
    registry = ToolRegistry()
    registry.register(delegate)
    llm = ScriptedMainLLM(
        [
            LLMResponse(
                tool_calls=[
                    ToolCall(
                        id="w1",
                        name="child_sessions",
                        arguments={"action": "wait", "session_id": "child-1"},
                    )
                ]
            ),
            LLMResponse(
                tool_calls=[
                    ToolCall(
                        id="s1",
                        name="child_sessions",
                        arguments={"action": "start", "task": "do work", "tools": []},
                    )
                ]
            ),
            LLMResponse(content="Запустил в фоне."),
        ]
    )
    agent = Agent(llm, registry, max_actions_per_run=1)
    assert agent.run("сделай в фоне") == "Запустил в фоне."
    assert delegate.calls == [{"action": "start", "task": "do work", "tools": []}]
    wait_result = next(m for m in agent.messages if m.get("tool_call_id") == "w1")
    assert "blocking waits" in wait_result["content"].lower()
    assert llm.calls[-1][1] is None


def test_parallel_child_delegation_calls_count_as_one_action():
    class DelegateTool(Tool):
        name = "child_sessions"
        description = "Delegate."
        parameters = {"type": "object", "properties": {}}

        def __init__(self):
            super().__init__()
            self.calls: list[dict] = []

        def run(self, **kwargs):
            self.calls.append(dict(kwargs))
            return ToolResult(text="started")

    delegate = DelegateTool()
    registry = ToolRegistry()
    registry.register(delegate)
    llm = ScriptedMainLLM(
        [
            LLMResponse(
                tool_calls=[
                    ToolCall(id="s1", name="child_sessions", arguments={"action": "start", "task": "a"}),
                    ToolCall(id="s2", name="child_sessions", arguments={"action": "start", "task": "b"}),
                ]
            ),
            LLMResponse(content="Запустил две дочерние сессии."),
        ]
    )
    agent = Agent(llm, registry, max_actions_per_run=1)
    assert agent.run("две задачи параллельно") == "Запустил две дочерние сессии."
    assert len(delegate.calls) == 2
    assert llm.calls[1][1] is None
    tool_messages = [m for m in agent.messages if m.get("role") == "tool"]
    assert [m["tool_call_id"] for m in tool_messages] == ["s1", "s2"]


def test_default_prompt_declares_hard_one_action_main_limit():
    prompt = default_system_prompt()
    assert "HARD MAIN-SESSION ACTION LIMIT" in prompt
    assert "at most ONE action" in prompt
    assert "wait=false" in prompt
    assert "Child reports are new main-session turns" in prompt


def test_build_agent_forwards_main_action_limit(tmp_path: Path, monkeypatch):
    class DummyLLM(LLMClient):
        def complete(self, messages, tools=None, session_id=None):
            return LLMResponse(content="ok")

    monkeypatch.setattr("mydive.app.create_llm", lambda cfg: DummyLLM())
    cfg = Config({"llm": {"max_steps": 10}, "images": {"enabled": False}}, tmp_path)
    agent = build_agent(cfg, max_actions_per_run=1, registry=ToolRegistry())
    assert agent.max_actions_per_run == 1
    # build_agent defaults to the main-session hard cap; automation passes None explicitly.
    assert build_agent(cfg, registry=ToolRegistry()).max_actions_per_run == 1
    agent.close()


def test_parent_events_are_delivered_one_at_a_time():
    from mydive.runtime.voice import VoiceAssistant

    class DummyAgent:
        def run(self, text):
            return ""

    assistant = VoiceAssistant(
        mic=object(),
        wake=object(),
        stt=object(),
        tts=object(),
        player=object(),
        agent=DummyAgent(),
    )
    try:
        assistant.enqueue_parent_event("[Child session report] first")
        assistant.enqueue_parent_event("[Child session report] second")
        assert assistant.parent_event_count() == 2
        assert assistant._take_parent_event() == "[Child session report] first"
        assert assistant.parent_event_count() == 1
        assert assistant._take_parent_event() == "[Child session report] second"
        assert assistant._take_parent_event() is None
    finally:
        assistant.close()
