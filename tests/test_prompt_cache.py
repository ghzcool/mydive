from __future__ import annotations

from pathlib import Path

from mydive.agent import Agent
from mydive.context import render_message_for_summary
from mydive.llm.base import LLMClient, LLMResponse, ToolCall
from mydive.memory import MemoryStore, SkillStore
from mydive.tools.base import ToolRegistry
from mydive.tools.memory import MemoryTool


class RecordingLLM(LLMClient):
    def __init__(self, responses: list[LLMResponse]):
        self.responses = list(responses)
        self.calls: list[list[dict]] = []
        self.sessions: list[str | None] = []

    def complete(self, messages, tools=None, session_id=None):
        self.calls.append([dict(m) if not isinstance(m.get("content"), list) else m for m in messages])
        self.sessions.append(session_id)
        return self.responses.pop(0) if self.responses else LLMResponse(content="ok")


def test_prompt_prefix_is_stable_and_context_updates_are_append_only(tmp_path: Path):
    memory = MemoryStore(tmp_path / "memory.md")
    memory.save("Initial memory")
    skills = SkillStore(tmp_path / "skills.md")
    registry = ToolRegistry()
    registry.register(MemoryTool({"_root": str(tmp_path), "path": "memory.md"}))
    llm = RecordingLLM(
        [
            LLMResponse(content="first answer"),
            LLMResponse(
                tool_calls=[
                    ToolCall(id="m1", name="memory", arguments={"action": "save", "content": "New memory fact"})
                ]
            ),
            LLMResponse(content="second answer"),
            LLMResponse(content="third answer"),
            LLMResponse(content="fourth answer"),
        ]
    )
    agent = Agent(llm, registry, memory_store=memory, skill_store=skills)
    first_system = agent.messages[0]["content"]
    session_id = agent.session_id
    assert agent.run("first question") == "first answer"

    # A later task must share the exact cached prefix (append-only history + same session key).
    assert agent.run("second question with memory save") == "second answer"
    first_call, second_call, third_call = llm.calls[0], llm.calls[1], llm.calls[2]
    assert first_call[0]["content"] == first_system
    assert second_call[0]["content"] == first_system
    assert third_call[0]["content"] == first_system
    assert second_call[: len(first_call)] == first_call
    assert third_call[: len(second_call)] == second_call
    assert any("New memory fact" in str(m.get("content") or "") for m in third_call[1:])
    assert all(s == session_id for s in llm.sessions)

    # Skills added later (auto-learn/sync) are appended after the already cached history.
    skill_text = "Use batch_files to inspect several related files in one action instead of repeated single reads"
    skills.save(skill_text)
    assert agent.run("third question") == "third answer"
    fourth_call = llm.calls[3]
    assert fourth_call[0]["content"] == first_system
    assert fourth_call[: len(third_call)] == third_call
    assert any(skill_text in str(m.get("content") or "") for m in fourth_call[1:])

    # Removing an entry also appends a replacement context update without touching the system prefix.
    memory.delete(content="New memory fact")
    assert agent.run("fourth question") == "fourth answer"
    fifth_call = llm.calls[4]
    assert fifth_call[0]["content"] == first_system
    assert fifth_call[: len(fourth_call)] == fourth_call
    updates = [
        str(m.get("content") or "")
        for m in fifth_call[1:]
        if "persistent memory/learned skills changed" in str(m.get("content") or "")
    ]
    assert updates
    assert "Saved memory removed" in updates[-1] and "New memory fact" in updates[-1]
    # The update is a compact delta: full unchanged memory/skills sections are not repeated.
    assert "Initial memory" not in updates[-1]
    assert skill_text not in updates[-1]


def test_session_id_and_system_prompt_survive_restart_and_adopt(tmp_path: Path):
    path = tmp_path / "session.json"
    llm1 = RecordingLLM([LLMResponse(content="stored answer")])
    agent = Agent(llm1, ToolRegistry(), session_path=path)
    assert agent.run("stored question") == "stored answer"
    sid = agent.session_id
    system_content = agent.messages[0]["content"]

    restored = Agent(RecordingLLM([LLMResponse(content="ok")]), ToolRegistry(), session_path=path)
    assert restored.session_id == sid
    assert restored.messages[0]["content"] == system_content
    assert any("stored question" in str(m.get("content") or "") for m in restored.messages[1:])

    adopted = Agent(RecordingLLM([LLMResponse(content="ok")]), ToolRegistry())
    adopted.adopt_session(restored)
    assert adopted.session_id == sid
    assert adopted.messages == restored.messages
    assert adopted.messages[0]["content"] == system_content


def test_compaction_keeps_full_transcript_without_char_truncation(tmp_path: Path):
    class SummaryLLM(LLMClient):
        def __init__(self):
            self.calls: list[list[dict]] = []
            self.session_ids: list[str | None] = []
            self.tools_calls: list[list[dict] | None] = []

        def complete(self, messages, tools=None, session_id=None):
            self.calls.append([dict(m) for m in messages])
            self.session_ids.append(session_id)
            self.tools_calls.append(tools)
            if len(self.calls) == 1:
                return LLMResponse(content="final answer")
            return LLMResponse(content="- concise summary")

    llm = SummaryLLM()
    agent = Agent(llm, ToolRegistry(), context_window_tokens=20000, compact_at_ratio=0.5, compact_keep_turns=1)
    marker_start = "IMPORTANT_START_MARKER"
    marker_mid = "IMPORTANT_MIDDLE_MARKER"
    marker_end = "IMPORTANT_END_MARKER"
    huge = "old context filler text " * 600
    agent.messages = [
        agent.messages[0],
        {"role": "user", "content": marker_start + " " + huge + " " + marker_mid + " " + huge + " " + marker_end},
        {"role": "assistant", "content": "older answer"},
        {"role": "user", "content": "recent question"},
    ]
    initial_system = agent.messages[0]["content"]
    assert agent.run("recent follow-up") == "final answer"
    assert agent.wait_for_idle_compaction(5.0)
    summary_call = llm.calls[1]
    summary_prompt = "\n".join(str(m.get("content") or "") for m in summary_call)
    for marker in (marker_start, marker_mid, marker_end):
        assert marker in summary_prompt
    assert "...[truncated]..." not in summary_prompt
    # Compaction reuses the main conversation session and the already cached prefix;
    # the final instruction itself does not duplicate the transcript.
    assert all(sid == agent.session_id for sid in llm.session_ids)
    assert summary_call[0]["content"] == initial_system
    instruction = summary_call[-1]["content"]
    assert marker_start not in instruction and "bullet points" in instruction
    assert llm.tools_calls[1] == []


def test_render_message_for_summary_keeps_full_tool_arguments():
    long_arg = "x" * 2000
    message = {
        "role": "assistant",
        "content": None,
        "tool_calls": [
            {"function": {"name": "shell", "arguments": '{"command": "' + long_arg + '"}'}}
        ],
    }
    rendered = render_message_for_summary(message)
    assert long_arg in rendered
    assert "...[truncated]..." not in rendered


def test_child_report_placeholder_answer_is_stored_as_empty_string(tmp_path: Path):
    from mydive.agent import is_silent_child_report_answer
    from mydive.llm.base import LLMClient, LLMResponse
    from mydive.tools.base import ToolRegistry

    class PlaceholderLLM(LLMClient):
        def complete(self, messages, tools=None, session_id=None):
            return LLMResponse(content="пусто.")

    agent = Agent(PlaceholderLLM(), ToolRegistry())
    report = "[Child session report]\nTask: test\nStatus: completed\nResult: ok"
    assert agent.run(report) == ""
    assert agent.messages[-1] == {"role": "assistant", "content": ""}
    assert is_silent_child_report_answer("пусто") and is_silent_child_report_answer("(empty)")
    assert not is_silent_child_report_answer("Файл сохранён.")


def test_child_report_keeps_long_result_without_cutting(tmp_path: Path):
    from mydive.child_sessions import ChildSession, ChildSessionManager
    from mydive.config import Config

    cfg = Config({"llm": {"max_steps": 2}}, tmp_path)
    manager = ChildSessionManager(cfg)
    try:
        session = ChildSession(
            id="child-1", name="worker", role="research", profile_key="x", allowed_tools=[]
        )
        session.last_task = "long task"
        long_result = "HEAD-" + ("r" * 9000) + "-TAIL"
        report = manager._format_parent_report(session, status="completed", result=long_result)
        assert long_result in report
        assert long_result.startswith("HEAD-") and long_result.endswith("-TAIL")
    finally:
        manager.close()
