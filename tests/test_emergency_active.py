"""Tests for emergency commands, active automation runs and child-session cancellation."""

from __future__ import annotations

import json
import threading
import time
from datetime import datetime
from pathlib import Path

import numpy as np
import pytest

from mydive.agent import Agent
from mydive.audio.wav import AudioClip
from mydive.automation import (
    AutomationRun,
    AutomationStore,
    AutomationTask,
    cancel_all_automation_runs,
    cancel_automation_run,
    list_active_automation_runs,
    register_automation_run,
    unregister_automation_run,
)
from mydive.config import Config
from mydive.desktop.service import AssistantService
from mydive.llm.base import LLMClient, LLMResponse
from mydive.runtime.voice import VoiceAssistant, detect_emergency_command
from mydive.tools.automations import AutomationTool
from mydive.tools.base import ToolRegistry
from mydive.tools.child_sessions import ChildSessionsTool
from mydive.tools.emergency import EmergencyTool


def test_detect_emergency_commands_and_paraphrases():
    assert detect_emergency_command("Аварийная остановка!") == "stop_all"
    assert detect_emergency_command("аварийный стоп") == "stop_all"
    assert detect_emergency_command("Аварийное выключение") == "shutdown"
    assert detect_emergency_command("аварийно выключи программу") == "shutdown"
    assert detect_emergency_command("Аварийная перезагрузка") == "restart"
    assert detect_emergency_command("аварийно перезагрузи") == "restart"
    # Situational descriptions implying an emergency command.
    assert detect_emergency_command("программа зависла, останови все задачи") == "stop_all"
    assert detect_emergency_command("всё зависло, перезагрузи программу") == "restart"
    assert detect_emergency_command("программа не отвечает, выключи её") == "shutdown"
    assert detect_emergency_command("останови музыку") is None
    assert detect_emergency_command("") is None


class _FakeMic:
    def __init__(self, chunks):
        self.chunks = list(chunks)
        self.active = False
        self.start_calls = 0
        self.stop_calls = 0

    def start(self):
        self.active = True
        self.start_calls += 1

    def read_chunk(self):
        if not self.chunks:
            return b"\x00" * 3200
        return self.chunks.pop(0)

    def stop(self):
        self.active = False
        self.stop_calls += 1


class _FakeWake:
    def __init__(self, triggers=1):
        self.triggers = triggers

    def reset(self):
        pass

    def feed(self, pcm):
        if self.triggers > 0:
            self.triggers -= 1
            return True
        return False


def _chunk(amplitude: float, ms: int = 100, sr: int = 16000) -> bytes:
    n = int(sr * ms / 1000)
    pcm = np.full(n, amplitude, dtype=np.float32)
    return (np.clip(pcm, -1, 1) * 32767).astype("<i2").tobytes()


def test_voice_exact_emergency_stop_does_not_call_llm():
    chunks = [_chunk(0.0), _chunk(0.3), _chunk(0.3), _chunk(0.3), _chunk(0.0), _chunk(0.0)]

    class FakeSTT:
        def transcribe(self, clip, language=None):
            return "аварийная остановка"

    class FakeTTS:
        def __init__(self):
            self.texts = []

        def synthesize(self, text, voice=None):
            self.texts.append(text)
            return AudioClip([0.0] * 1600, 16000).to_wav_bytes()

    class FakePlayer:
        def __init__(self):
            self.played = []

        def play_wav_bytes(self, wav, blocking=True):
            self.played.append(wav)

    class LLM(LLMClient):
        def __init__(self):
            self.calls = 0

        def complete(self, messages, tools=None, session_id=None):
            self.calls += 1
            return LLMResponse(content="не должен вызываться")

    llm = LLM()
    tts = FakeTTS()
    player = FakePlayer()
    actions: list[str] = []
    assistant = VoiceAssistant(
        mic=_FakeMic(chunks),
        wake=_FakeWake(triggers=1),
        stt=FakeSTT(),
        tts=tts,
        player=player,
        agent=Agent(llm, ToolRegistry()),
        audio_options={"silence_ms": 300, "min_command_ms": 200, "start_timeout_s": 1},
        speak_replies=True,
        emergency_callback=actions.append,
    )
    assert assistant.run_once() is True
    assert llm.calls == 0
    assert actions == ["stop_all"]
    assert tts.texts == ["Останавливаю все активные задачи."]
    assert len(player.played) == 1


def test_emergency_tool_actions():
    calls: list[str] = []
    tool = EmergencyTool({"_emergency_action": calls.append})
    assert "stop_all" in tool.run(action="stop_all").text
    assert "shutdown" in tool.run(action="shutdown").text
    assert "restart" in tool.run(action="restart").text
    assert calls == ["stop_all", "shutdown", "restart"]
    with pytest.raises(ValueError):
        tool.run(action="unknown")
    missing = EmergencyTool({})
    assert missing.run(action="stop_all").is_error


def test_active_automation_registry_tool_actions_and_delete_cancels(tmp_path: Path):
    root = tmp_path
    store = AutomationStore(root / ".mydive" / "automations.json")
    task = store.add(
        AutomationTask("", "Отчёт", "Сделай отчёт", "interval", interval_minutes=5),
        datetime(2026, 12, 17, 10, 0, 0),
    )

    class DummyAgent:
        def __init__(self):
            self.cancelled = False

        def request_cancel(self):
            self.cancelled = True

    agent = DummyAgent()
    run = register_automation_run(root, task.id, task.title)
    run.agent = agent
    try:
        active = list_active_automation_runs(root)
        assert len(active) == 1 and active[0]["task_id"] == task.id
        tool = AutomationTool({"_root": str(root)})
        listed = tool.run(action="list").text
        assert task.id in listed and "ВЫПОЛНЯЕТСЯ" in listed
        active_text = tool.run(action="list_active").text
        assert task.id in active_text and "Отчёт" in active_text
        assert "остановка" in tool.run(action="cancel_active", task_id=task.id).text.lower()
        assert agent.cancelled is True and run.cancelled is True
        # Deleting a task also cancels an active run and removes the task.
        run2 = register_automation_run(root, task.id, task.title)
        try:
            deleted = tool.run(action="delete", task_id=task.id).text
            assert "удалена" in deleted.lower()
            assert run2.cancelled is True
            assert store.load() == []
        finally:
            unregister_automation_run(run2)
        # cancel_all and empty responses
        assert "нет активных" in tool.run(action="cancel_all").text.lower()
        assert "не выполняется" in tool.run(action="cancel_active", task_id="missing").text.lower()
    finally:
        unregister_automation_run(run)


def test_child_sessions_tool_lists_active_and_cancels_all(tmp_path: Path, monkeypatch):
    from mydive.child_sessions import ChildSessionManager

    gate = threading.Event()
    started = threading.Event()

    class BlockingLLM(LLMClient):
        def complete(self, messages, tools=None, session_id=None):
            started.set()
            gate.wait(5)
            return LLMResponse(content="готово")

    monkeypatch.setattr("mydive.child_sessions.create_llm", lambda cfg: BlockingLLM())
    cfg = Config(
        {"llm": {"max_steps": 5}, "images": {"enabled": False}, "tools": {"disabled": []}},
        tmp_path,
    )
    manager = ChildSessionManager(cfg, on_report=lambda text, info: None)
    try:
        started_info = manager.start_task(task="долгая задача", tools=[], role="worker")
        assert started.wait(3)
        tool = ChildSessionsTool({"_child_manager": manager})
        active = json.loads(tool.run(action="list_active").text)
        assert len(active) == 1 and active[0]["session_id"] == started_info["session_id"]
        cancelled = json.loads(tool.run(action="cancel_all").text)
        assert cancelled["cancelled"] == 1 and started_info["session_id"] in cancelled["ids"]
        gate.set()
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            info = manager.get_session(started_info["session_id"])
            if info["state"] != "running":
                break
            time.sleep(0.02)
        info = manager.get_session(started_info["session_id"])
        assert info["state"] == "idle" and info["last_error"] == "cancelled"
        assert json.loads(tool.run(action="list_active").text) == []
    finally:
        manager.close()


def test_assistant_service_emergency_actions_stop_children_and_automations(tmp_path: Path):
    class FakeChildManager:
        def __init__(self):
            self.calls = 0

        def cancel_all(self):
            self.calls += 1
            return {"cancelled": 0, "ids": []}

    class FakeAssistant:
        def __init__(self):
            self.stop_calls = 0

        def _stop_playback(self):
            self.stop_calls += 1

    cfg = Config({}, tmp_path)
    children = FakeChildManager()
    actions: list[str] = []
    service = AssistantService(cfg, child_manager=children, on_emergency=actions.append)
    assistant = FakeAssistant()
    service._assistant = assistant
    run = register_automation_run(tmp_path, "task-x", "Task")
    try:
        service._handle_emergency("stop_all")
        assert children.calls == 1 and assistant.stop_calls == 1 and run.cancelled is True
        assert actions == []
        service._handle_emergency("shutdown")
        assert actions == ["shutdown"] and children.calls == 2
        service._handle_emergency("restart")
        assert actions == ["shutdown", "restart"] and children.calls == 3
    finally:
        unregister_automation_run(run)
