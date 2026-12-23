"""Tool feedback reporting tool: append-only records for tool observations/improvements."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from mydive.agent import MAIN_SESSION_TOOLS, default_system_prompt, main_session_tool_prompt
from mydive.app import build_agent
from mydive.config import Config
from mydive.llm.base import LLMClient, LLMResponse
from mydive.tools import BUILTIN_TOOL_CLASSES, build_default_registry
from mydive.tools.tool_feedback import ToolFeedbackTool


class DummyLLM(LLMClient):
    def complete(self, messages, tools=None, session_id=None):
        return LLMResponse(content="ok")


def test_tool_feedback_appends_jsonl_records_with_validation(tmp_path: Path):
    tool = ToolFeedbackTool({"_root": str(tmp_path)})
    assert tool.path == tmp_path / ".mydive" / "tool_feedback.jsonl"
    result = tool.run(
        tool="shell",
        observation="Background job output was hard to locate without the job id.",
        suggestion="Include the log path in the job status output.",
        category="friction",
        context="Reading a long-running command log.",
    )
    assert "Recorded tool feedback" in result.text
    assert "shell" in result.text and "friction" in result.text
    second = tool.run(tool=" general ", observation="Tool planner often picks too many tools.", suggestion="Keep sets minimal.", category="improvement")
    assert "general" in second.text

    lines = tool.path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    first = json.loads(lines[0])
    assert first["tool"] == "shell" and first["category"] == "friction"
    assert first["observation"].startswith("Background job output")
    assert first["suggestion"] == "Include the log path in the job status output."
    assert first["context"] == "Reading a long-running command log."
    assert first["id"] and first["timestamp"]
    assert json.loads(lines[1])["tool"] == "general"

    with pytest.raises(ValueError, match="tool is required"):
        tool.run(tool="", observation="x")
    with pytest.raises(ValueError, match="observation is required"):
        tool.run(tool="shell", observation="   ")
    with pytest.raises(ValueError, match="unsupported category"):
        tool.run(tool="shell", observation="x", category="rant")


def test_tool_feedback_is_builtin_main_session_tool_and_prompted(tmp_path: Path, monkeypatch):
    assert "tool_feedback" in BUILTIN_TOOL_CLASSES
    assert "tool_feedback" in MAIN_SESSION_TOOLS
    cfg = Config(
        {
            "llm": {"max_steps": 10},
            "images": {"enabled": False},
            "sync": {"on_startup": False, "on_change": False},
        },
        tmp_path,
    )
    registry = build_default_registry(cfg, only=set(MAIN_SESSION_TOOLS))
    assert "tool_feedback" in registry.names()
    feedback = registry.get("tool_feedback")
    assert feedback is not None and feedback.path == tmp_path / ".mydive" / "tool_feedback.jsonl"
    schema_text = json.dumps(feedback.schema(), ensure_ascii=False)
    assert "tool" in schema_text and "observation" in schema_text and "suggestion" in schema_text

    prompt = default_system_prompt()
    assert "tool_feedback" in prompt and "tool is buggy" in prompt
    main_prompt = main_session_tool_prompt()
    assert "Memory requests are one-step actions" in main_prompt
    assert "permanent/always-needed facts" in main_prompt
    assert "situational/topic-specific facts" in main_prompt
    assert "creating one with title + purpose description" in main_prompt

    monkeypatch.setattr("mydive.app.create_llm", lambda cfg: DummyLLM())
    agent = build_agent(cfg, llm=DummyLLM(), persist_session=False)
    try:
        assert "tool_feedback" in agent.registry.names()
        assert "tool_feedback" in agent.base_system_prompt
    finally:
        agent.close()


def test_tool_feedback_registry_path_can_be_configured(tmp_path: Path):
    cfg = Config(
        {
            "tools": {"tool_feedback": {"path": "records/feedback.jsonl"}},
            "sync": {"on_startup": False, "on_change": False},
        },
        tmp_path,
    )
    registry = build_default_registry(cfg, only={"tool_feedback"})
    assert registry.get("tool_feedback").path == tmp_path / "records" / "feedback.jsonl"
