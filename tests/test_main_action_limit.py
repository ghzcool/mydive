"""Main-session restricted toolset, full tool catalog knowledge and unrestricted action loop."""

from __future__ import annotations

from pathlib import Path

from mydive.agent import (
    MAIN_SESSION_TOOLS,
    MAIN_SESSION_UNAVAILABLE_DESCRIPTIONS,
    Agent,
    default_system_prompt,
    main_session_tool_prompt,
)
from mydive.app import build_agent
from mydive.child_sessions import FORBIDDEN_CHILD_TOOLS
from mydive.config import Config
from mydive.llm.base import LLMClient, LLMResponse, ToolCall
from mydive.tools import BUILTIN_TOOL_CLASSES, ToolRegistry
from mydive.tools.base import Tool, ToolResult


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


class ScriptedLLM(LLMClient):
    def __init__(self, responses: list[LLMResponse]):
        self.responses = list(responses)
        self.calls: list[tuple[list[dict], list[dict] | None]] = []

    def complete(self, messages, tools=None, session_id=None):
        self.calls.append((list(messages), tools))
        if self.responses:
            return self.responses.pop(0)
        return LLMResponse(content="done")


class DummyLLM(LLMClient):
    def complete(self, messages, tools=None, session_id=None):
        return LLMResponse(content="ok")


def _registry(tool: CountingTool) -> ToolRegistry:
    registry = ToolRegistry()
    registry.register(tool)
    return registry


def test_main_session_toolset_is_limited_to_standalone_and_child_tools():
    allowed = set(MAIN_SESSION_TOOLS)
    assert {
        "child_sessions",
        "silent",
        "system",
        "notify",
        "memory",
        "skills",
        "settings",
        "automations",
        "sync",
        "speak",
        "announce",
        "ask_user",
        "state",
        "emergency",
        "overlay",
    } <= allowed
    unavailable = {
        "shell",
        "opencode",
        "read_file",
        "write_file",
        "edit_file",
        "search_files",
        "batch_files",
        "browser",
        "screenshot",
        "screenshot_area",
        "screenshot_batch",
        "screenshot_burst",
        "mouse",
        "keyboard",
        "input_queue",
        "windows",
        "window_input",
        "imagegen",
        "imagemagick",
        "ffmpeg",
        "webui",
        "processes",
        "logs",
    }
    assert not (allowed & unavailable)
    assert set(MAIN_SESSION_UNAVAILABLE_DESCRIPTIONS) == set(BUILTIN_TOOL_CLASSES) - allowed
    assert unavailable <= set(MAIN_SESSION_UNAVAILABLE_DESCRIPTIONS)
    # Everything hidden from the main session can still be allocated to a child session.
    assert not (set(MAIN_SESSION_UNAVAILABLE_DESCRIPTIONS) & FORBIDDEN_CHILD_TOOLS)
    # Main keeps the interactive tools it is allowed to call; children still cannot.
    assert {"child_sessions", "ask_user", "announce", "speak"} <= allowed
    assert set(BUILTIN_TOOL_CLASSES) == set(MAIN_SESSION_TOOLS) | set(MAIN_SESSION_UNAVAILABLE_DESCRIPTIONS)


def test_main_session_prompt_catalogs_all_tools_and_unavailable_ones():
    prompt = main_session_tool_prompt()
    assert "MAIN-SESSION TOOL SET" in prompt
    for name in MAIN_SESSION_TOOLS:
        assert f"`{name}`" in prompt
    for name, description in MAIN_SESSION_UNAVAILABLE_DESCRIPTIONS.items():
        assert f"`{name}`" in prompt
        assert description in prompt
    assert "child_sessions" in prompt and "tools" in prompt
    assert "NOT available to the main session" in prompt

    default = default_system_prompt()
    assert "HARD MAIN-SESSION ACTION LIMIT" not in default
    assert "Immediate delegation" in default
    assert "multi-step or time-consuming tasks" in default
    assert "FIRST tool call" in default
    assert "actually store it" in default
    assert "You have no action-count cap" in prompt
    assert "Never allocate main-only/interactive tools" in prompt
    assert "`notify`" in prompt and "`emergency`" in prompt and "`silent`" in prompt
    assert "Do NOT paste memory/skills entries" in prompt
    assert "child reports concise" in prompt.lower()
    assert "[silent]" in default
    assert "`silent`" in default


def test_build_agent_filters_main_registry_but_keeps_full_automation_registry(tmp_path: Path, monkeypatch):
    monkeypatch.setattr("mydive.app.create_llm", lambda cfg: DummyLLM())
    cfg = Config(
        {
            "llm": {"max_steps": 10},
            "images": {"enabled": True},
            "sync": {"on_startup": False, "on_change": False},
        },
        tmp_path,
    )
    main_agent = build_agent(cfg, llm=DummyLLM(), persist_session=False)
    assert set(main_agent.registry.names()) == set(MAIN_SESSION_TOOLS)
    assert "shell" not in main_agent.registry.names()
    assert "write_file" not in main_agent.registry.names()
    assert "browser" not in main_agent.registry.names()
    assert "MAIN-SESSION TOOL SET" in main_agent.base_system_prompt
    assert "`shell`" in main_agent.base_system_prompt
    assert not hasattr(main_agent, "max_actions_per_run")
    main_agent.close()

    auto_agent = build_agent(cfg, llm=DummyLLM(), persist_session=False, main_session=False)
    auto_names = set(auto_agent.registry.names())
    assert {"shell", "write_file", "read_file", "browser", "screenshot", "opencode"} <= auto_names
    assert "MAIN-SESSION TOOL SET" not in auto_agent.base_system_prompt
    auto_agent.close()


def test_main_session_can_run_multiple_actions_without_forced_stop():
    tool = CountingTool()
    llm = ScriptedLLM(
        [
            LLMResponse(tool_calls=[ToolCall(id="c1", name="count", arguments={"n": 1})]),
            LLMResponse(tool_calls=[ToolCall(id="c2", name="count", arguments={"n": 2})]),
            LLMResponse(tool_calls=[ToolCall(id="c3", name="count", arguments={"n": 3})]),
            LLMResponse(content="All three actions done."),
        ]
    )
    agent = Agent(llm, _registry(tool), max_steps=10)
    assert agent.run("do three steps") == "All three actions done."
    assert [call["n"] for call in tool.calls] == [1, 2, 3]
    assert len(llm.calls) == 4
    assert all(tools is not None for _messages, tools in llm.calls)
    assert any("c3" in str(m.get("tool_calls") or "") for m in agent.messages)
