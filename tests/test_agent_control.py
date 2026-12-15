import threading
import time
from typing import Any

import pytest

from mydive.agent import Agent, TaskCancelled
from mydive.llm.base import LLMClient, LLMResponse, ToolCall
from mydive.tools.base import Tool, ToolRegistry, ToolResult


class BlockingLLM(LLMClient):
    def __init__(self):
        self.started = threading.Event()
        self.release = threading.Event()
        self.calls = 0

    def complete(self, messages, tools=None, session_id=None):
        self.calls += 1
        self.started.set()
        self.release.wait(timeout=5.0)
        return LLMResponse(content="done")


class BlockingTool(Tool):
    name = "blocking"
    description = "waits"
    parameters = {"type": "object", "properties": {}}

    def __init__(self):
        super().__init__()
        self.started = threading.Event()
        self.release = threading.Event()
        self.cancelled = False

    def run(self) -> ToolResult:  # type: ignore[override]
        self.started.set()
        self.release.wait(timeout=5.0)
        return ToolResult(text="tool finished")

    def cancel(self) -> None:
        self.cancelled = True
        self.release.set()


class ScriptedLLM(LLMClient):
    def __init__(self, responses, on_call=None):
        self.responses = list(responses)
        self.calls: list[list[dict[str, Any]]] = []
        self.on_call = on_call

    def complete(self, messages, tools=None, session_id=None):
        self.calls.append([dict(m) if isinstance(m.get("content"), str) else m for m in messages])
        if self.on_call:
            self.on_call(len(self.calls), messages)
        item = self.responses.pop(0) if self.responses else LLMResponse(content="final")
        return item


def _registry_with(tool: Tool) -> ToolRegistry:
    registry = ToolRegistry()
    registry.register(tool)
    return registry


def test_cancel_during_llm_call_raises_quickly():
    llm = BlockingLLM()
    agent = Agent(llm, ToolRegistry())
    outcome: dict[str, Any] = {}

    def run():
        try:
            agent.run("do something")
        except BaseException as exc:  # noqa: BLE001
            outcome["exc"] = exc

    thread = threading.Thread(target=run)
    thread.start()
    assert llm.started.wait(1.0)
    t0 = time.time()
    agent.request_cancel()
    thread.join(timeout=1.0)
    assert not thread.is_alive()
    assert isinstance(outcome.get("exc"), TaskCancelled)
    assert time.time() - t0 < 0.6
    llm.release.set()


def test_cancel_during_tool_calls_tool_cancel_and_keeps_history_valid():
    tool = BlockingTool()
    llm = ScriptedLLM([
        LLMResponse(tool_calls=[ToolCall(id="c1", name="blocking", arguments={})]),
        LLMResponse(content="should not happen"),
    ])
    agent = Agent(llm, _registry_with(tool))
    outcome: dict[str, Any] = {}

    def run():
        try:
            agent.run("long task")
        except BaseException as exc:  # noqa: BLE001
            outcome["exc"] = exc

    thread = threading.Thread(target=run)
    thread.start()
    assert tool.started.wait(1.0)
    agent.request_cancel()
    thread.join(timeout=2.0)
    assert isinstance(outcome.get("exc"), TaskCancelled)
    assert tool.cancelled is True
    assert len(llm.calls) == 1
    # The assistant tool_calls message must be followed by a matching tool result.
    roles = [m["role"] for m in agent.messages[-3:]]
    assert roles == ["user", "assistant", "tool"]
    assert "cancelled" in agent.messages[-1]["content"].lower()


def test_supplement_during_tool_is_incorporated_without_cancelling():
    tool = BlockingTool()
    llm = ScriptedLLM([
        LLMResponse(tool_calls=[ToolCall(id="c1", name="blocking", arguments={})]),
        LLMResponse(content="final with supplement"),
    ])
    agent = Agent(llm, _registry_with(tool))
    result: dict[str, Any] = {}

    def run():
        result["answer"] = agent.run("long task")

    thread = threading.Thread(target=run)
    thread.start()
    assert tool.started.wait(1.0)
    agent.inject_user_message("ещё нужно поправить цвет", interrupt=False)
    time.sleep(0.05)
    assert tool.cancelled is False
    tool.release.set()
    thread.join(timeout=2.0)
    assert result.get("answer") == "final with supplement"
    assert len(llm.calls) == 2
    second_call_users = [m["content"] for m in llm.calls[1] if m.get("role") == "user"]
    assert any("ещё нужно поправить цвет" in str(c) for c in second_call_users)


def test_redirect_during_tool_interrupts_tool_and_continues_with_correction():
    tool = BlockingTool()
    llm = ScriptedLLM([
        LLMResponse(tool_calls=[ToolCall(id="c1", name="blocking", arguments={})]),
        LLMResponse(content="final corrected"),
    ])
    agent = Agent(llm, _registry_with(tool))
    result: dict[str, Any] = {}

    def run():
        result["answer"] = agent.run("long task")

    thread = threading.Thread(target=run)
    thread.start()
    assert tool.started.wait(1.0)
    agent.inject_user_message("не надо так, вместо этого сделай иначе", interrupt=True)
    thread.join(timeout=2.0)
    assert not thread.is_alive()
    assert result.get("answer") == "final corrected"
    assert tool.cancelled is True
    assert len(llm.calls) == 2
    second_call_users = [str(m.get("content")) for m in llm.calls[1] if m.get("role") == "user"]
    assert any("вместо этого сделай иначе" in c for c in second_call_users)
    roles = [m["role"] for m in agent.messages]
    # Every assistant tool_call has a corresponding tool message.
    tool_ids = {m["tool_call_id"] for m in agent.messages if m["role"] == "tool"}
    assert "c1" in tool_ids


def test_supplement_during_llm_answer_forces_another_step():
    holder: dict[str, Any] = {}

    def on_call(call_number: int, messages):
        if call_number == 1:
            holder["agent"].inject_user_message("ещё добавь деталь", interrupt=False)

    llm = ScriptedLLM([LLMResponse(content="first final"), LLMResponse(content="second final")], on_call=on_call)
    agent = Agent(llm, ToolRegistry())
    holder["agent"] = agent
    assert agent.run("task") == "second final"
    assert len(llm.calls) == 2
    user_contents = [str(m.get("content")) for m in llm.calls[1] if m.get("role") == "user"]
    assert any("ещё добавь деталь" in c for c in user_contents)
