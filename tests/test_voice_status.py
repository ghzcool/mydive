"""Tests for mid-task status answers and non-blocking speak tool playback."""

from __future__ import annotations

import threading
import time
from pathlib import Path

from mydive.audio.wav import AudioClip
from mydive.llm.base import LLMClient, LLMResponse
from mydive.runtime.voice import VoiceAssistant, is_status_question
from mydive.tools.base import ToolRegistry


class _Mic:
    def start(self):
        pass

    def read_chunk(self):
        return b"\x00" * 3200

    def stop(self):
        pass


class _Wake:
    def reset(self):
        pass

    def feed(self, pcm):
        return False


class _STT:
    def transcribe(self, clip, language=None):
        return ""


class _TTS:
    def synthesize(self, text, voice=None):
        return AudioClip([0.0] * 800, 16000).to_wav_bytes()


class _Player:
    def play_wav_bytes(self, wav, blocking=True):
        pass


class _LLM(LLMClient):
    def complete(self, messages, tools=None, session_id=None):
        return LLMResponse(content="ok")


class _Agent:
    current_tool_name = ""


def _assistant(agent: _Agent, *, speak: bool = True) -> VoiceAssistant:
    from mydive.agent import Agent

    return VoiceAssistant(
        mic=_Mic(),
        wake=_Wake(),
        stt=_STT(),
        tts=_TTS(),
        player=_Player(),
        agent=Agent(_LLM(), ToolRegistry()),
        speak_replies=speak,
    )


def test_status_question_detection():
    assert is_status_question("что ты делаешь?") is True
    assert is_status_question("Чем занимаешься?") is True
    assert is_status_question("как продвигается задача") is True
    assert is_status_question("долго ещё?") is True
    assert is_status_question("открой браузер") is False
    assert is_status_question("") is False


def test_status_answer_uses_tool_or_announcement_without_interrupting(monkeypatch):
    agent = _Agent()
    assistant = _assistant(agent, speak=True)
    spoken: list[str] = []
    monkeypatch.setattr(assistant, "_speak_progress_async", lambda text, force=False: spoken.append(text))
    # Current tool from Agent while it is running.
    agent.current_tool_name = "imagegen"
    assert assistant._answer_status_question(agent) == "Сейчас генерирую изображение."
    assert spoken[-1] == "Сейчас генерирую изображение."
    # Explicit announce message has priority and is stored for later status questions.
    assistant.announce("Сейчас проверю найденные страницы.")
    assert assistant._status_answer_text(agent) == "Сейчас проверю найденные страницы."
    # State fallback.
    assistant._last_activity_message = ""
    agent.current_tool_name = ""
    assistant._set_state("thinking")
    assert "думаю" in assistant._status_answer_text(agent).lower()
    # Agent is not cancelled by answering a status question.
    assert assistant._stop_task_event.is_set() is False
    assistant.close()


def test_speak_tool_background_playback_does_not_block(tmp_path: Path):
    from mydive.tools.speak import SpeakTool

    release = threading.Event()
    began = threading.Event()
    played: list[bytes] = []

    class FakeTTS:
        def synthesize_with_options(self, text, **options):
            return AudioClip([0.0] * 1600, 16000).to_wav_bytes()

        def close(self):
            pass

    class BlockingPlayer:
        def begin(self):
            pass

        def play_wav_bytes(self, wav, blocking=True):
            played.append(wav)
            began.set()
            release.wait(3)

        def stop(self):
            release.set()

    tool = SpeakTool(
        {
            "_root": str(tmp_path),
            "_tts_factory": lambda name: FakeTTS(),
            "_player_factory": lambda: BlockingPlayer(),
        }
    )
    started = time.monotonic()
    result = tool.run(text="Сейчас проверю.", play=True, background=True)
    elapsed = time.monotonic() - started
    assert not result.is_error
    assert elapsed < 1.5
    assert "background" in result.text.lower()
    assert began.wait(2)
    assert len(played) == 1
    release.set()
    tool.close()


def test_agent_current_tool_name_set_during_tool_call(tmp_path: Path):
    from mydive.agent import Agent
    from mydive.llm.base import ToolCall
    from mydive.tools.base import Tool, ToolResult

    observed: list[str] = []

    class ProbeTool(Tool):
        name = "probe"
        description = "probe"
        parameters = {"type": "object", "properties": {}}

        def run(self):
            return ToolResult(text="done")

    class ProbeLLM(LLMClient):
        def __init__(self):
            self.n = 0

        def complete(self, messages, tools=None, session_id=None):
            self.n += 1
            if self.n == 1:
                return LLMResponse(tool_calls=[ToolCall(id="1", name="probe", arguments={})])
            return LLMResponse(content="finished")

    from mydive.tools.base import ToolRegistry

    registry = ToolRegistry()
    registry.register(ProbeTool())
    agent = Agent(ProbeLLM(), registry)
    original = agent._execute_interruptible

    def wrapped(call):
        observed.append(agent.current_tool_name)
        return original(call)

    agent._execute_interruptible = wrapped  # type: ignore[method-assign]
    assert agent.run("go") == "finished"
    assert observed == ["probe"]
    assert agent.current_tool_name == ""
