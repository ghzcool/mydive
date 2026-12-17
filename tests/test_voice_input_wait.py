"""Tests for empty final answers and waiting for voice input without interrupting it."""

from __future__ import annotations

import threading
import time
from pathlib import Path

from mydive.agent import Agent, TaskCancelled
from mydive.audio.wav import AudioClip
from mydive.llm.base import LLMClient, LLMResponse
from mydive.runtime.voice import VoiceAssistant
from mydive.tools.base import ToolRegistry


class _Mic:
    def __init__(self):
        self.active = False
        self.calls = 0

    def start(self):
        self.active = True
        self.calls += 1

    def read_chunk(self):
        time.sleep(0.005)
        return b"\x00" * 3200

    def stop(self):
        self.active = False


class _Wake:
    def __init__(self):
        self.triggers = 0

    def reset(self):
        pass

    def feed(self, pcm):
        if self.triggers > 0:
            self.triggers -= 1
            return True
        return False


class _STT:
    def transcribe(self, clip, language=None):
        return ""


class _TTS:
    def __init__(self):
        self.texts: list[str] = []

    def synthesize(self, text, voice=None):
        self.texts.append(text)
        return AudioClip([0.0] * 400, 16000).to_wav_bytes()


class _Player:
    def __init__(self):
        self.played: list[bytes] = []

    def play_wav_bytes(self, wav, blocking=True):
        self.played.append(wav)


class _EmptyLLM(LLMClient):
    def complete(self, messages, tools=None, session_id=None):
        return LLMResponse(content="")


def _assistant(agent, *, speak=True):
    return VoiceAssistant(
        mic=_Mic(),
        wake=_Wake(),
        stt=_STT(),
        tts=_TTS(),
        player=_Player(),
        agent=agent,
        speak_replies=speak,
        audio_options={"silence_ms": 200, "min_command_ms": 100, "start_timeout_s": 1},
    )


def test_empty_final_answer_is_allowed_and_not_spoken(monkeypatch):
    assistant = _assistant(Agent(_EmptyLLM(), ToolRegistry()))
    monkeypatch.setattr(assistant, "_listen_command", lambda: "сделай что-то")
    assert assistant.run_once() is True
    assert assistant.tts.texts == []
    assert assistant.player.played == []
    # Direct agent call returns empty final content without fallback text.
    assert assistant.agent.run("ещё раз") == ""
    assistant.close()


def test_agent_empty_final_after_tool_output():
    class SpeakLikeLLM(LLMClient):
        def __init__(self):
            self.calls = 0

        def complete(self, messages, tools=None, session_id=None):
            self.calls += 1
            if self.calls == 1:
                from mydive.llm.base import ToolCall

                return LLMResponse(tool_calls=[ToolCall(id="c", name="missing", arguments={})])
            return LLMResponse(content="")

    # No tools registry item -> error result, then empty final still returned as "".
    agent = Agent(SpeakLikeLLM(), ToolRegistry())
    assert agent.run("делегируй") == ""
    assert agent.messages[-1]["content"] == ""


def test_stop_agent_monitor_waits_for_voice_input_and_keeps_text():
    assistant = _assistant(Agent(_EmptyLLM(), ToolRegistry()))
    monitor = {
        "stop": threading.Event(),
        "draining": threading.Event(),
        "capturing": threading.Event(),
        "capture_text": "",
        "thread": None,
    }

    def fake_monitor():
        monitor["capturing"].set()
        time.sleep(0.25)
        monitor["capture_text"] = "открой сайт"
        monitor["capturing"].clear()

    thread = threading.Thread(target=fake_monitor, daemon=True)
    monitor["thread"] = thread
    thread.start()
    started = time.monotonic()
    text = assistant._stop_agent_monitor(monitor)
    elapsed = time.monotonic() - started
    assert text == "открой сайт"
    assert elapsed >= 0.18
    assert monitor["stop"].is_set() is False  # in-progress input was not cancelled
    assert monitor["draining"].is_set() is True
    assistant.close()


def test_run_once_processes_voice_input_captured_at_task_finish(monkeypatch):
    agent = Agent(_EmptyLLM(), ToolRegistry())
    assistant = _assistant(agent)
    assistant.agent_interrupt_monitor = True
    processed: list[str] = []
    injected: list[tuple[str, bool]] = []
    original_run = agent.run

    def fake_run(text):
        processed.append(text)
        if len(processed) == 1:
            return "Старый ответ, не должен перебивать ввод."
        return "Открываю сайт."

    monkeypatch.setattr(agent, "run", fake_run)
    monkeypatch.setattr(agent, "inject_user_message", lambda text, interrupt=False: injected.append((text, interrupt)))
    monkeypatch.setattr(assistant, "_listen_command", lambda: "сделай задачу")
    monkeypatch.setattr(assistant, "_start_agent_monitor", lambda a: {"marker": True})
    stop_calls: list[str] = []

    def fake_stop(m, cancel=False):
        stop_calls.append("stop")
        return "открой сайт" if len(stop_calls) == 1 else ""

    monkeypatch.setattr(assistant, "_stop_agent_monitor", fake_stop)
    assert assistant.run_once() is True
    assert processed == ["сделай задачу", "открой сайт"]
    assert injected == []
    assert assistant.tts.texts == ["Открываю сайт."]
    assert len(assistant.player.played) == 1
    assistant.close()


def test_notify_waits_while_voice_input_is_active():
    assistant = _assistant(Agent(_EmptyLLM(), ToolRegistry()))
    assistant._begin_voice_input()
    done = threading.Event()

    def notify():
        assistant.notify("Фоновая задача завершена.")
        done.set()

    thread = threading.Thread(target=notify, daemon=True)
    thread.start()
    time.sleep(0.1)
    assert assistant.tts.texts == []
    assistant._end_voice_input()
    assert done.wait(2.0)
    assert assistant.tts.texts == ["Фоновая задача завершена."]
    assistant.close()


def test_progress_speech_waits_while_voice_input_is_active(monkeypatch):
    assistant = _assistant(Agent(_EmptyLLM(), ToolRegistry()))
    spoken: list[str] = []
    monkeypatch.setattr(
        assistant,
        "_speak",
        lambda text, cancel_event=None: spoken.append(text),
    )
    assistant._begin_voice_input()
    assistant._speak_progress_async("working", force=True)
    time.sleep(0.1)
    assert spoken == []
    assistant._end_voice_input()
    deadline = time.monotonic() + 2.0
    while not spoken and time.monotonic() < deadline:
        time.sleep(0.02)
    assert spoken == ["working"]
    assistant.close()


def test_interrupt_monitor_keeps_recording_when_task_finishes(monkeypatch):
    assistant = _assistant(Agent(_EmptyLLM(), ToolRegistry()))
    started = threading.Event()
    release = threading.Event()

    def fake_capture(extra_continue=None):
        started.set()
        release.wait(2.0)
        return "open site"

    monkeypatch.setattr(assistant, "_capture_command_after_wake", fake_capture)
    assistant.wake.triggers = 1
    monitor = assistant._start_agent_monitor(assistant.agent)
    assert started.wait(2.0)

    def finish_capture():
        time.sleep(0.15)
        release.set()

    threading.Thread(target=finish_capture, daemon=True).start()
    text = assistant._stop_agent_monitor(monitor)
    assert text == "open site"
    assert monitor["stop"].is_set() is False
    assert monitor["draining"].is_set() is True
    assistant.close()
