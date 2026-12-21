from typing import Any

from mydive.agent import Agent, MAX_TOOL_RESULT_CHARS
from mydive.llm.base import LLMClient, LLMResponse, ToolCall
from mydive.tools.base import ImageAttachment, Tool, ToolRegistry, ToolResult


class FakeLLM(LLMClient):
    def __init__(self, responses: list[LLMResponse]):
        self.responses = list(responses)
        self.seen_messages: list[list[dict[str, Any]]] = []
        self.seen_tools: list[Any] = []
        self.sessions: list[str | None] = []

    def complete(self, messages, tools=None, session_id=None):
        self.seen_messages.append([dict(m) if isinstance(m, dict) else m for m in messages])
        self.seen_tools.append(tools)
        self.sessions.append(session_id)
        return self.responses.pop(0)


class EchoTool(Tool):
    name = "echo"
    description = "echo"
    parameters = {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]}

    def __init__(self):
        super().__init__()
        self.calls: list[dict[str, Any]] = []

    def run(self, text: str) -> ToolResult:  # type: ignore[override]
        self.calls.append({"text": text})
        return ToolResult(text=f"echo:{text}")


class ImageTool(Tool):
    name = "shot"
    description = "image"
    parameters = {"type": "object", "properties": {}}

    def run(self) -> ToolResult:  # type: ignore[override]
        return ToolResult(text="captured", images=[ImageAttachment(data=b"\xff\xd8\xff", mime="image/jpeg")])


class ConfirmTool(Tool):
    name = "danger"
    description = "danger"
    parameters = {"type": "object", "properties": {}}

    def __init__(self):
        super().__init__()
        self.ran = False

    def requires_confirmation(self, args):
        return "dangerous operation"

    def run(self) -> ToolResult:  # type: ignore[override]
        self.ran = True
        return ToolResult(text="done")


def test_agent_executes_tools_and_returns_final():
    tool = EchoTool()
    registry = ToolRegistry()
    registry.register(tool)
    llm = FakeLLM(
        [
            LLMResponse(
                content="",
                tool_calls=[ToolCall(id="c1", name="echo", arguments={"text": "hello"})],
            ),
            LLMResponse(content="All done."),
        ]
    )
    agent = Agent(llm, registry, max_steps=5)
    answer = agent.run("say hello")

    assert answer == "All done."
    assert tool.calls == [{"text": "hello"}]
    assert len(llm.seen_messages) == 2
    assert llm.seen_tools[0] and llm.seen_tools[0][0]["function"]["name"] == "echo"
    # Second call must contain the tool result message.
    roles = [m["role"] for m in llm.seen_messages[1]]
    assert roles == ["system", "user", "assistant", "tool"]
    assert llm.seen_messages[1][-1]["content"] == "echo:hello"
    # Final assistant message is remembered.
    assert agent.messages[-1] == {"role": "assistant", "content": "All done."}


def test_agent_attaches_images_as_user_message():
    registry = ToolRegistry()
    registry.register(ImageTool())
    llm = FakeLLM(
        [
            LLMResponse(tool_calls=[ToolCall(id="c1", name="shot", arguments={})]),
            LLMResponse(content="I see it."),
        ]
    )
    agent = Agent(llm, registry)
    assert agent.run("look") == "I see it."
    second_call_messages = llm.seen_messages[1]
    image_msg = second_call_messages[-1]
    assert image_msg["role"] == "user"
    assert isinstance(image_msg["content"], list)
    assert image_msg["content"][1]["type"] == "image_url"
    assert image_msg["content"][1]["image_url"]["url"].startswith("data:image/jpeg;base64,")


def test_agent_caps_giant_tool_result_before_context_and_blocks_repeated_empty_searches():
    class HugeTool(Tool):
        name = "huge"
        description = "huge"

        def run(self) -> ToolResult:  # type: ignore[override]
            return ToolResult(text="start " + ("Z" * 100000) + " end")

    class EmptySearchTool(Tool):
        name = "search_files"
        description = "search"
        parameters = {"type": "object", "properties": {}}

        def __init__(self):
            super().__init__()
            self.calls = 0

        def run(self) -> ToolResult:  # type: ignore[override]
            self.calls += 1
            return ToolResult(text="Search root: .\nResults: 0 shown of 0 found\n---")

    registry = ToolRegistry()
    registry.register(HugeTool())
    search = EmptySearchTool()
    registry.register(search)
    registry.register(EchoTool())
    llm = FakeLLM(
        [
            LLMResponse(tool_calls=[ToolCall(id="h1", name="huge", arguments={})]),
            LLMResponse(tool_calls=[ToolCall(id="s1", name="search_files", arguments={})]),
            LLMResponse(tool_calls=[ToolCall(id="s2", name="search_files", arguments={})]),
            LLMResponse(tool_calls=[ToolCall(id="s3", name="search_files", arguments={})]),
            LLMResponse(tool_calls=[ToolCall(id="e1", name="echo", arguments={"text": "reset"})]),
            LLMResponse(tool_calls=[ToolCall(id="s4", name="search_files", arguments={})]),
            LLMResponse(content="done"),
        ]
    )
    agent = Agent(llm, registry, max_steps=10)
    assert agent.run("work") == "done"
    # Giant result is capped at runtime before entering the conversation.
    tool_messages = [
        m for messages in llm.seen_messages for m in messages if m.get("role") == "tool"
    ]
    huge = next(m for m in tool_messages if m.get("tool_call_id") == "h1")
    assert len(huge["content"]) <= MAX_TOOL_RESULT_CHARS
    assert "tool result truncated" in huge["content"]
    # Third consecutive empty search is refused; another tool resets the guard.
    assert search.calls == 3  # s1, s2, s4; s3 blocked
    refused = next(m for m in tool_messages if m.get("tool_call_id") == "s3")
    assert "two consecutive search_files calls returned no matches" in refused["content"]
    second = next(m for m in tool_messages if m.get("tool_call_id") == "s2")
    assert "two consecutive search_files calls returned no matches" in second["content"]


def test_unknown_tool_reports_error_to_model():
    registry = ToolRegistry()
    llm = FakeLLM(
        [
            LLMResponse(tool_calls=[ToolCall(id="c1", name="nope", arguments={})]),
            LLMResponse(content="Recovered."),
        ]
    )
    agent = Agent(llm, registry)
    assert agent.run("x") == "Recovered."
    tool_msg = llm.seen_messages[1][-1]
    assert tool_msg["role"] == "tool"
    assert "unknown tool" in tool_msg["content"]


def test_step_limit():
    tool = EchoTool()
    registry = ToolRegistry()
    registry.register(tool)
    responses = [
        LLMResponse(tool_calls=[ToolCall(id=f"c{i}", name="echo", arguments={"text": "x"})])
        for i in range(5)
    ]
    agent = Agent(FakeLLM(responses), registry, max_steps=2)
    answer = agent.run("loop")
    assert "step limit" in answer
    assert len(tool.calls) == 2


def test_confirmation_flow():
    for decision, expect_ran, expected in [(True, True, "done"), (False, False, "cancelled")]:
        registry = ToolRegistry()
        tool = ConfirmTool()
        registry.register(tool)
        llm = FakeLLM(
            [
                LLMResponse(tool_calls=[ToolCall(id="c1", name="danger", arguments={})]),
                LLMResponse(content="finished"),
            ]
        )
        prompts: list[str] = []

        def confirm(reason: str) -> bool:
            prompts.append(reason)
            return decision

        agent = Agent(llm, registry, confirm=confirm)
        assert agent.run("do it") == "finished"
        assert tool.ran is expect_ran
        assert prompts == ["dangerous operation"]
        tool_msg = llm.seen_messages[1][-1]
        if decision:
            assert tool_msg["content"] == "done"
        else:
            assert "cancelled" in tool_msg["content"].lower()

    # Without a confirmation callback the dangerous tool is refused.
    registry = ToolRegistry()
    tool = ConfirmTool()
    registry.register(tool)
    llm = FakeLLM(
        [
            LLMResponse(tool_calls=[ToolCall(id="c1", name="danger", arguments={})]),
            LLMResponse(content="ok"),
        ]
    )
    agent = Agent(llm, registry, confirm=None)
    assert agent.run("do it") == "ok"
    assert tool.ran is False
    assert "confirmation" in llm.seen_messages[1][-1]["content"]


def test_history_keeps_complete_turns_without_early_message_count_trimming():
    registry = ToolRegistry()
    registry.register(EchoTool())
    responses = []
    for i in range(6):
        responses.append(LLMResponse(tool_calls=[ToolCall(id=f"c{i}", name="echo", arguments={"text": str(i)})]))
        responses.append(LLMResponse(content=f"answer {i}"))
    llm = FakeLLM(responses)
    # Legacy constructor argument must not silently drop context before token compaction.
    agent = Agent(llm, registry, max_history_messages=6)
    for i in range(6):
        assert agent.run(f"q{i}") == f"answer {i}"
    # System message is always kept, all turns remain, and no orphan tool messages exist.
    assert agent.messages[0]["role"] == "system"
    assert agent.messages[1]["role"] == "user"
    assert isinstance(agent.messages[1]["content"], str)
    user_texts = [m.get("content") for m in agent.messages if m.get("role") == "user"]
    for i in range(6):
        assert f"q{i}" in user_texts
    assert len(agent.messages) > 20
    call_ids = set()
    for msg in agent.messages:
        if msg["role"] == "assistant":
            for tc in msg.get("tool_calls", []) or []:
                call_ids.add(tc["id"])
        if msg["role"] == "tool":
            assert msg["tool_call_id"] in call_ids
