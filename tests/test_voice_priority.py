"""Regression tests: completed tasks/reports must never interrupt active user voice input."""

from __future__ import annotations

import struct
import threading
import time
from pathlib import Path

from mydive.agent import Agent
from mydive.audio.wav import AudioClip
from mydive.llm.base import LLMClient, LLMResponse
from mydive.runtime.voice import VoiceAssistant
from mydive.tools.base import ToolRegistry


class _Mic:
    def __init__(self, loud_until: float = 0.0):
        self.loud_until = loud_until
        self.active = False

    def start(self):
        self.active = True

    def read_chunk(self):
        time.sleep(0.005)
        if time.monotonic() < self.loud_until:
            return struct.pack("<h", 5000) * 1600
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


def _assistant(agent, *, mic=None, speak=False, **kwargs):
    return VoiceAssistant(
        mic=mic or _Mic(),
        wake=_Wake(),
        stt=_STT(),
        tts=_TTS(),
        player=_Player(),
        agent=agent,
        speak_replies=speak,
        audio_options={"silence_ms": 200, "min_command_ms": 100, "start_timeout_s": 1},
        **kwargs,
    )


def test_queued_parent_report_does_not_preempt_new_voice_command(monkeypatch):
    agent = Agent(_EmptyLLM(), ToolRegistry())
    assistant = _assistant(agent)
    assistant._voice_activity_quiet_s = 0.05
    assistant._parent_event_quiet_s = 0.05
    processed: list[str] = []
    monkeypatch.setattr(agent, "run", lambda text: processed.append(text) or "ok")
    monkeypatch.setattr(assistant, "_capture_command_after_wake", lambda extra_continue=None: "new voice command")
    assistant.wake.triggers = 1
    assistant.enqueue_parent_event("[Child session report]\nResult: finished")
    assert assistant.run_once() is True
    assert processed == ["new voice command"]
    assert assistant._has_parent_events() is True  # report waits; user command has priority
    assistant.close()


def test_queued_parent_report_waits_for_user_speech_to_end(monkeypatch):
    loud_until = time.monotonic() + 0.18
    agent = Agent(_EmptyLLM(), ToolRegistry())
    assistant = _assistant(agent, mic=_Mic(loud_until=loud_until))
    assistant._voice_activity_quiet_s = 0.12
    assistant._parent_event_quiet_s = 0.12
    processed_at: list[float] = []
    monkeypatch.setattr(agent, "run", lambda text: processed_at.append(time.monotonic()) or "")
    report = "[Child session report]\nResult: done"
    assistant.enqueue_parent_event(report)
    assert assistant.run_once() is True
    assert len(processed_at) == 1
    # The report was delivered only after the user's speech ended plus the quiet grace window.
    assert processed_at[0] >= loud_until + 0.08
    assistant.close()


def test_speak_when_idle_waits_for_active_voice_input():
    assistant = _assistant(Agent(_EmptyLLM(), ToolRegistry()))
    assistant._voice_activity_quiet_s = 0.05
    assistant._begin_voice_input()
    done = threading.Event()
    result: list[bool] = []

    def speak():
        result.append(assistant.speak_when_idle("Background task finished.", force=True))
        done.set()

    thread = threading.Thread(target=speak, daemon=True)
    thread.start()
    time.sleep(0.1)
    assert assistant.tts.texts == []
    assistant._end_voice_input()
    assert done.wait(2.0)
    assert result == [True]
    assert assistant.tts.texts == ["Background task finished."]
    assistant.close()


def test_automation_speech_goes_through_voice_service_wait():
    from mydive.desktop.service import AssistantService
    from mydive.config import Config

    calls: list[tuple[str, bool]] = []
    done = threading.Event()

    class FakeAssistant:
        def speak_when_idle(self, text, *, force=False):
            calls.append((text, force))
            done.set()
            return True

    service = AssistantService(Config({"llm": {"max_steps": 2}}, Path(".")))
    service._assistant = FakeAssistant()
    assert service.speak_async("Automation result", force=True) is True
    assert done.wait(1.0)
    assert calls == [("Automation result", True)]
