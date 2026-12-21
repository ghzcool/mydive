"""Tests for reusable background child sessions and parent event delivery."""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import pytest

from mydive.child_sessions import ChildSessionManager, FORBIDDEN_CHILD_TOOLS
from mydive.config import Config
from mydive.llm.base import LLMClient, LLMResponse
from mydive.tools.child_sessions import ChildSessionsTool


@pytest.fixture(scope="module")
def qapp():
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


class EchoLLM(LLMClient):
    def __init__(self):
        self.calls: list[list[dict]] = []

    def complete(self, messages, tools=None, session_id=None):
        self.calls.append(list(messages))
        last = str(messages[-1].get("content") or "")
        return LLMResponse(content=f"Готово: {last[:60]}")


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


def _wait_idle(manager: ChildSessionManager, sid: str) -> dict:
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        info = manager.get_session(sid)
        if info["state"] != "running":
            return info
        time.sleep(0.02)
    raise AssertionError(f"child session {sid} did not finish")


def test_child_session_reuse_parallel_and_tool_restriction(tmp_path: Path, monkeypatch):
    llm = EchoLLM()
    monkeypatch.setattr("mydive.child_sessions.create_llm", lambda cfg: llm)
    reports: list[tuple[str, dict]] = []
    logs: list[str] = []
    manager = ChildSessionManager(
        _cfg(tmp_path),
        on_report=lambda text, info: reports.append((text, info)),
        on_log=logs.append,
    )
    try:
        first = manager.start_task(
            task="Запомни, что пользователь любит чай",
            tools=["memory"],
            role="memory-worker",
        )
        assert first["session_id"] == "child-1" and first["reused"] is False
        info1 = _wait_idle(manager, "child-1")
        assert info1["state"] == "idle" and "Готово" in info1["last_result"]
        assert len(reports) == 1
        assert "[Child session report]" in reports[0][0]
        assert "memory-worker" in reports[0][0]
        # Child agent only has the allocated tool and no interactive tools.
        agent = manager._sessions["child-1"].agent
        assert agent is not None
        names = set(agent.registry.names())
        assert names == {"memory", "parent_session"}
        assert not (names & FORBIDDEN_CHILD_TOOLS)
        assert not set(FORBIDDEN_CHILD_TOOLS) & {"parent_session"}

        # Same role + tools reuses the idle child session (history is kept).
        second = manager.start_task(
            task="Перечисли, что ты помнишь о пользователе",
            tools=["memory"],
            role="memory-worker",
        )
        assert second["session_id"] == "child-1" and second["reused"] is True
        _wait_idle(manager, "child-1")
        assert len(reports) == 2
        assert len(agent.messages) > 3
        assert any("любит чай" in str(m.get("content")) for m in llm.calls[-1][1:])

        # Different role or different tool set creates a new session.
        other = manager.start_task(task="Просто ответь", tools=[], role="thinker")
        assert other["session_id"] == "child-2" and other["reused"] is False
        _wait_idle(manager, "child-2")
    finally:
        manager.close()


def test_child_session_busy_queues_same_profile_and_tool_actions(tmp_path: Path, monkeypatch):
    gate = threading.Event()
    started = threading.Event()
    calls: list[str] = []

    class BlockingLLM(LLMClient):
        def complete(self, messages, tools=None, session_id=None):
            started.set()
            calls.append(str(messages[-1].get("content") or ""))
            gate.wait(5)
            return LLMResponse(content="Результат фоновой задачи")

    monkeypatch.setattr("mydive.child_sessions.create_llm", lambda cfg: BlockingLLM())
    reports: list[str] = []
    manager = ChildSessionManager(_cfg(tmp_path), on_report=lambda text, info: reports.append(text))
    try:
        one = manager.start_task(task="Долгая задача 1", tools=[], role="worker")
        assert started.wait(3)
        # Same role+tool bundle is busy: the second task is queued in the SAME session,
        # never run in a second parallel child; different profiles can run in parallel.
        two = manager.start_task(task="Долгая задача 2", tools=[], role="worker")
        assert two["session_id"] == one["session_id"]
        assert two["reused"] is True and two["queued"] is True
        assert manager.get_session(one["session_id"])["queue_length"] == 1
        gate.set()
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if len(reports) >= 2 and manager.get_session(one["session_id"])["state"] == "idle":
                break
            time.sleep(0.02)
        assert len(reports) == 2
        assert "Долгая задача 1" in reports[0] and "Долгая задача 2" in reports[1]
        assert len(calls) == 2
        assert manager.get_session(one["session_id"])["state"] == "idle"
        assert [s["session_id"] for s in manager.list_sessions()] == [one["session_id"]]

        tool = ChildSessionsTool({"_child_manager": manager})
        listed = json.loads(tool.run(action="list").text)
        assert {s["session_id"] for s in listed} == {one["session_id"]}
        status = json.loads(tool.run(action="status", session_id=one["session_id"]).text)
        assert status["last_result"] == "Результат фоновой задачи"
        # Blocking wait action was removed (it hung the app); reports arrive automatically.
        with pytest.raises(ValueError):
            tool.run(action="wait", session_id=one["session_id"], timeout_s=1)
        props = ChildSessionsTool.parameters["properties"]
        assert "wait" not in props and "timeout_s" not in props
        assert "wait" not in props["action"]["enum"]
        assert "send" in props["action"]["enum"] and "reply" in props["action"]["enum"]
        assert "message" in props and "request_id" in props and "interrupt" in props
        deleted = json.loads(tool.run(action="delete", session_id=one["session_id"]).text)
        assert deleted["deleted"] == one["session_id"]
        cleared = json.loads(tool.run(action="clear").text)
        assert cleared["removed"] == 0
        assert manager.list_sessions() == []

        # Tool validation: forbidden / unknown tools are rejected.
        for bad in ("ask_user", "announce", "speak", "notify", "emergency", "silent", "child_sessions"):
            assert bad in FORBIDDEN_CHILD_TOOLS
            with pytest.raises(ValueError):
                manager.start_task(task="x", tools=[bad])
        with pytest.raises(ValueError):
            manager.start_task(task="x", tools=["no_such_tool"])
        with pytest.raises(ValueError):
            manager.start_task(task="   ", tools=[])
    finally:
        gate.set()
        manager.close()


def test_child_session_metadata_and_log_window_sessions_tab(qapp, tmp_path: Path, monkeypatch):
    from mydive.desktop.activity import ActivityLog, LogWindow

    monkeypatch.setattr("mydive.child_sessions.create_llm", lambda cfg: EchoLLM())
    cfg = _cfg(tmp_path)
    manager = ChildSessionManager(cfg)
    try:
        started = manager.start_task(task="Сделай что-то", tools=[], role="helper")
        sid = started["session_id"]
        _wait_idle(manager, sid)
    finally:
        manager.close()
    # Metadata survives manager restart; an idle session is available for reuse.
    manager2 = ChildSessionManager(cfg)
    try:
        listed = manager2.list_sessions()
        assert listed and listed[0]["session_id"] == sid and listed[0]["state"] == "idle"
        window = LogWindow(ActivityLog(tmp_path / "activity.log"), child_manager=manager2)
        try:
            assert window.tabs.tabText(2) == "Активные сессии"
            assert window._sessions_table.rowCount() == 1
            assert window._sessions_table.item(0, 0).text() == sid
            details = manager2.get_session_details(sid)
            assert details["prompt"] == "Сделай что-то"
            assert any("Готово" in str(m.get("content")) for m in details["recent_messages"])
            window._sessions_table.selectRow(0)
            window._open_selected_session_details()
            qapp.processEvents()
            dialog = window._details_dialog
            assert dialog is not None and dialog.isVisible()
            assert "Сделай что-то" in dialog._prompt_view.toPlainText()
            assert sid in dialog._summary_label.text()
            assert "helper" in dialog._summary_label.text()
            # Current-activity / recent-messages block was removed; the session log is enough.
            assert not hasattr(dialog, "_activity_view")
            assert "Готово" in dialog._log_view.toPlainText()
            dialog.close()
            # Double-click on a session row also opens the details dialog.
            window._details_dialog = None
            window._sessions_table.cellDoubleClicked.emit(0, 0)
            qapp.processEvents()
            assert window._details_dialog is not None and window._details_dialog.isVisible()
            window._details_dialog.close()
            window._delete_selected_session()
            assert manager2.list_sessions() == []
        finally:
            window.close()
    finally:
        manager2.close()


def test_voice_parent_event_reactivates_without_mic(tmp_path: Path):
    from mydive.agent import Agent
    from mydive.audio.wav import AudioClip
    from mydive.runtime.voice import VoiceAssistant
    from mydive.tools.base import ToolRegistry

    class FakeMic:
        def __init__(self):
            self.active = False
            self.start_calls = 0
            self.stop_calls = 0

        def start(self):
            self.active = True
            self.start_calls += 1

        def read_chunk(self):
            return b"\x00" * 3200

        def stop(self):
            self.active = False
            self.stop_calls += 1

    class FakeWake:
        def reset(self):
            pass

        def feed(self, pcm):
            return False

    class FakeSTT:
        def transcribe(self, clip, language=None):
            return ""

    class FakeTTS:
        def __init__(self):
            self.texts = []

        def synthesize(self, text, voice=None):
            self.texts.append(text)
            return AudioClip([0.0] * 800, 16000).to_wav_bytes()

    class FakePlayer:
        def __init__(self):
            self.played = []

        def play_wav_bytes(self, wav, blocking=True):
            self.played.append(wav)

    class ScriptedLLM(LLMClient):
        def __init__(self):
            self.prompts = []

        def complete(self, messages, tools=None, session_id=None):
            self.prompts.append(messages[-1]["content"])
            return LLMResponse(content="Нашёл: ответ дочерней сессии.")

    llm = ScriptedLLM()
    tts = FakeTTS()
    player = FakePlayer()
    transcripts: list[str] = []
    assistant = VoiceAssistant(
        mic=FakeMic(),
        wake=FakeWake(),
        stt=FakeSTT(),
        tts=tts,
        player=player,
        agent=Agent(llm, ToolRegistry()),
        speak_replies=True,
        on_transcript=transcripts.append,
    )
    report = "[Child session report]\nTask: найти факт\nStatus: completed\nResult: факт найден"
    assistant.enqueue_parent_event(report)
    assert assistant.run_once() is True
    assert llm.prompts and "Child session report" in llm.prompts[0] and "факт найден" in llm.prompts[0]
    assert transcripts == []
    assert tts.texts == ["Нашёл: ответ дочерней сессии."]
    assert len(player.played) == 1
    assert assistant._take_parent_events() is None


def test_voice_parent_event_placeholder_word_is_not_spoken(tmp_path: Path):
    from mydive.agent import Agent
    from mydive.audio.wav import AudioClip
    from mydive.runtime.voice import VoiceAssistant
    from mydive.tools.base import ToolRegistry

    class FakeMic:
        def start(self):
            pass

        def read_chunk(self):
            return b"\x00" * 3200

        def stop(self):
            pass

    class FakeWake:
        def reset(self):
            pass

        def feed(self, pcm):
            return False

    class FakeSTT:
        def transcribe(self, clip, language=None):
            return ""

    class FakeTTS:
        def __init__(self):
            self.texts = []

        def synthesize(self, text, voice=None):
            self.texts.append(text)
            return AudioClip([0.0] * 800, 16000).to_wav_bytes()

    class FakePlayer:
        def __init__(self):
            self.played = []

        def play_wav_bytes(self, wav, blocking=True):
            self.played.append(wav)

    class PlaceholderLLM(LLMClient):
        def complete(self, messages, tools=None, session_id=None):
            return LLMResponse(content="пусто")

    tts = FakeTTS()
    player = FakePlayer()
    assistant = VoiceAssistant(
        mic=FakeMic(),
        wake=FakeWake(),
        stt=FakeSTT(),
        tts=tts,
        player=player,
        agent=Agent(PlaceholderLLM(), ToolRegistry()),
        speak_replies=True,
    )
    try:
        assistant.enqueue_parent_event("[Child session report]\nResult: всё уже сказано")
        assert assistant.run_once() is True
        assert tts.texts == []
        assert player.played == []
    finally:
        assistant.close()


def test_prompt_and_tool_require_immediate_reusable_child_delegation():
    from mydive.agent import default_system_prompt
    from mydive.child_sessions import CHILD_SYSTEM_PROMPT

    prompt = default_system_prompt()
    assert "Immediate delegation" in prompt
    assert "multi-step or time-consuming tasks" in prompt
    assert "FIRST tool call" in prompt
    assert "child_sessions" in prompt
    assert "Similar tasks reuse an idle child with the same role+tools" in prompt
    assert "start the child first" in prompt
    assert "Do only trivial one-step actions locally" in prompt

    desc = ChildSessionsTool().description
    assert "REQUIRED ROUTING" in desc
    assert "FIRST tool call" in desc
    assert "similar follow-up tasks continue in the same worker" in desc
    assert "REUSED" in desc
    assert "Keep `task` concise" in desc
    assert "Do NOT copy memory/skills entries" in desc or "do NOT copy memory/skills entries" in desc
    assert "notify the user" in desc
    assert "`silent`" in CHILD_SYSTEM_PROMPT
    assert "reused" in CHILD_SYSTEM_PROMPT
    assert "concise factual report" in CHILD_SYSTEM_PROMPT
    assert "Do not restate the task" in CHILD_SYSTEM_PROMPT
    assert "never run recursive content searches over broad roots" in CHILD_SYSTEM_PROMPT
    assert "narrow project folders" in CHILD_SYSTEM_PROMPT
    assert "two searches/searches with the same approach return no results" in CHILD_SYSTEM_PROMPT
    task_schema = ChildSessionsTool().parameters["properties"]["task"]["description"]
    assert "Do NOT include memory/skills entries" in task_schema


def test_child_sessions_tool_responses_are_compact(tmp_path: Path, monkeypatch):
    llm = EchoLLM()
    monkeypatch.setattr("mydive.child_sessions.create_llm", lambda cfg: llm)
    manager = ChildSessionManager(_cfg(tmp_path))
    tool = ChildSessionsTool({"_child_manager": manager})
    long_task = "\n".join(f"step {i}: do something detailed" for i in range(80))
    try:
        started = json.loads(tool.run(action="start", task=long_task, tools=["memory"], role="memory-worker").text)
        assert started["session_id"] == "child-1" and started["state"] == "running"
        assert started["reused"] is False
        for forbidden in ("last_task", "last_result", "current_task", "step 1:"):
            assert forbidden not in started
            assert forbidden not in json.dumps(started)
        _wait_idle(manager, "child-1")
        listed = json.loads(tool.run(action="list").text)
        assert listed and listed[0]["session_id"] == "child-1"
        serialized = json.dumps(listed)
        assert "last_task" not in serialized and "last_result" not in serialized and "step 1:" not in serialized
    finally:
        manager.close()



def test_child_sessions_batch_starts_immediately_and_reports(tmp_path: Path, monkeypatch):
    llm = EchoLLM()
    monkeypatch.setattr("mydive.child_sessions.create_llm", lambda cfg: llm)
    reports: list[str] = []
    manager = ChildSessionManager(_cfg(tmp_path), on_report=lambda text, info: reports.append(text))
    tool = ChildSessionsTool({"_child_manager": manager})
    try:
        result = tool.run(
            action="batch",
            tasks=[
                {"task": "Первая задача", "role": "worker-a"},
                {"task": "Вторая задача", "role": "worker-b"},
                {"task": "Третья задача", "role": "worker-c"},
            ],
        )
        assert not result.is_error
        data = json.loads(result.text)
        assert set(data) == {"started", "count"}
        assert data["count"] == 3
        assert len(data["started"]) == 3
        assert all("session_id" in item for item in data["started"])
        assert "reports" not in data
        for item in data["started"]:
            _wait_idle(manager, item["session_id"])
        # Results arrive asynchronously as separate reports instead of blocking start.
        assert len(reports) == 3
        assert all("Готово" in report for report in reports)
        started = json.loads(tool.run(action="batch", tasks=[{"task": "Без ожидания"}]).text)
        assert started["count"] == 1 and "session_id" in started["started"][0]
        _wait_idle(manager, started["started"][0]["session_id"])
    finally:
        manager.close()



def test_child_sessions_list_filter_is_optional(tmp_path: Path, monkeypatch):
    gate = threading.Event()
    started = threading.Event()

    class BlockingLLM(LLMClient):
        def complete(self, messages, tools=None, session_id=None):
            started.set()
            gate.wait(5)
            return LLMResponse(content="Готово")

    monkeypatch.setattr("mydive.child_sessions.create_llm", lambda cfg: BlockingLLM())
    manager = ChildSessionManager(_cfg(tmp_path))
    tool = ChildSessionsTool({"_child_manager": manager})
    try:
        first = manager.start_task(task="active task", tools=[], role="active-worker")
        assert started.wait(2)
        gate.set()
        _wait_idle(manager, first["session_id"])
        gate.clear()
        started.clear()
        second = manager.start_task(task="long task", tools=[], role="long-worker", reuse=False)
        assert started.wait(2)
        all_default = json.loads(tool.run(action="list").text)
        assert {item["session_id"] for item in all_default} == {first["session_id"], second["session_id"]}
        active = json.loads(tool.run(action="list", filter="active").text)
        assert [item["session_id"] for item in active] == [second["session_id"]]
        active2 = json.loads(tool.run(action="list", active_only=True).text)
        assert [item["session_id"] for item in active2] == [second["session_id"]]
        idle = json.loads(tool.run(action="list", filter="idle").text)
        assert [item["session_id"] for item in idle] == [first["session_id"]]
        gate.set()
        _wait_idle(manager, second["session_id"])
    finally:
        gate.set()
        manager.close()


def test_child_session_log_context_usage_and_independent_compaction(tmp_path: Path, monkeypatch):
    class CompactionLLM(LLMClient):
        def __init__(self):
            self.calls = 0

        def complete(self, messages, tools=None, session_id=None):
            self.calls += 1
            joined = "\n".join(str(m.get("content") or "") for m in messages)
            if "Compress the conversation above" in joined:
                return LLMResponse(content="- compacted child summary")
            return LLMResponse(content="короткий ответ ребёнка")

    llm = CompactionLLM()
    monkeypatch.setattr("mydive.child_sessions.create_llm", lambda cfg: llm)
    cfg = _cfg(tmp_path)
    manager = ChildSessionManager(cfg)
    try:
        first = manager.start_task(task="LONG_CHILD_TASK", tools=[], role="long-child")
        sid1 = first["session_id"]
        info1 = _wait_idle(manager, sid1)
        second = manager.start_task(task="SHORT_CHILD_TASK", tools=[], role="short-child")
        sid2 = second["session_id"]
        info2 = _wait_idle(manager, sid2)
        assert sid1 != sid2
        # Child sessions expose their own context usage information.
        assert info1["limit_tokens"] == 100000
        assert info1["used_tokens"] > 0 and info1["context_ratio"] > 0
        assert info1["context"]["limit_tokens"] == 100000
        assert info1["context"]["used_tokens"] == info1["used_tokens"]

        # Each child has its own log/context state; records are not mixed.
        log1 = manager.get_session_log(sid1)
        log2 = manager.get_session_log(sid2)
        assert any("LONG_CHILD_TASK" in line for line in log1)
        assert not any("SHORT_CHILD_TASK" in line for line in log1)
        assert any("SHORT_CHILD_TASK" in line for line in log2)
        assert not any("LONG_CHILD_TASK" in line for line in log2)
        assert any("[result]" in line for line in log1)
        details1 = manager.get_session_details(sid1)
        assert details1["log"] == log1
        assert details1["context"]["limit_tokens"] == 100000

        # Compaction of one child works independently with the same logic as the main
        # session (idle background summary, saved session updated, context info refreshed).
        agent1 = manager._sessions[sid1].agent
        agent2 = manager._sessions[sid2].agent
        assert agent1 is not None and agent2 is not None and agent1 is not agent2
        agent1.context_window_tokens = 1000
        agent1.compact_at_ratio = 0.5
        agent1.messages.append({"role": "user", "content": "подробности " * 400})
        agent1.messages.append({"role": "assistant", "content": "ответ " * 300})
        agent1._note_context_usage()
        assert agent1._pending_compaction is True
        assert agent1._schedule_idle_compaction() is True
        assert agent1.wait_for_idle_compaction(5.0)
        assert agent1._compacted_summary == "- compacted child summary"
        compacted_info = manager.get_session(sid1)
        assert compacted_info["compacted"] is True
        assert any("compacted" in line or "Context compacted" in line for line in manager.get_session_log(sid1))
        # The other child session and its context/log are untouched.
        assert agent2._compacted_summary == ""
        untouched = manager.get_session(sid2)
        assert untouched["compacted"] is False
        assert any("SHORT_CHILD_TASK" in line for line in manager.get_session_log(sid2))
        assert not any("LONG_CHILD_TASK" in line for line in manager.get_session_log(sid2))
    finally:
        manager.close()


def test_child_details_dialog_shows_context_and_only_own_log(qapp, tmp_path: Path, monkeypatch):
    from mydive.desktop.activity import ActivityLog, ChildSessionDetailsDialog
    from mydive.desktop.indicator import ChildSessionDotsWindow
    from mydive.desktop.state import child_activity_info

    llm = EchoLLM()
    monkeypatch.setattr("mydive.child_sessions.create_llm", lambda cfg: llm)
    manager = ChildSessionManager(_cfg(tmp_path))
    try:
        one = manager.start_task(task="ONLY_MARKER_ONE", tools=[], role="one-worker")
        two = manager.start_task(task="ONLY_MARKER_TWO", tools=[], role="two-worker")
        _wait_idle(manager, one["session_id"])
        _wait_idle(manager, two["session_id"])
        dialog = ChildSessionDetailsDialog(manager, one["session_id"])
        try:
            assert "ONLY_MARKER_ONE" in dialog._log_view.toPlainText()
            assert "ONLY_MARKER_TWO" not in dialog._log_view.toPlainText()
            assert "ONLY_MARKER_ONE" in dialog._prompt_view.toPlainText()
            assert "100000" in dialog._context_label.text()
            assert dialog._context_bar.value() >= 0
        finally:
            dialog.close()

        # Active-child circles use activity-dependent colors and report the clicked child id.
        from PySide6.QtCore import QPointF, Qt

        dots = ChildSessionDotsWindow()
        active_browser = {
            "session_id": "child-browser",
            "name": "research",
            "role": "research",
            "state": "running",
            "current_tool": "browser",
            "phase": "tool",
            "context_percent": 12,
        }
        active_memory = {
            "session_id": "child-memory",
            "name": "memory",
            "role": "memory",
            "state": "running",
            "current_tool": "memory",
            "phase": "tool",
            "context_percent": 3,
        }
        dots.set_sessions([active_browser, active_memory])
        assert len(dots.circle_rects()) == 2
        assert child_activity_info(active_browser)["color"] != child_activity_info(active_memory)["color"]
        rects = dots.circle_rects()
        assert dots.session_at(rects[0].center()) == "child-browser"
        assert dots.session_at(rects[1].center()) == "child-memory"
        picked: list[str] = []
        dots.session_selected.connect(picked.append)

        class FakeMouseEvent:
            def __init__(self, pos):
                self._pos = pos
                self.accepted = False

            def button(self):
                return Qt.MouseButton.LeftButton

            def position(self):
                return self._pos

            def accept(self):
                self.accepted = True

        event = FakeMouseEvent(QPointF(rects[1].center()))
        dots.mousePressEvent(event)
        assert picked == ["child-memory"] and event.accepted is True
        assert not dots.grab().isNull()
        dots.set_sessions([])
        assert dots.isVisible() is False
        dots.close()
    finally:
        manager.close()
