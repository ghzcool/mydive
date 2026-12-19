"""Tests for the per-turn silent/no-voice flag (tool and final-answer marker)."""

from __future__ import annotations

from mydive.agent import Agent
from mydive.audio.wav import AudioClip
from mydive.llm.base import LLMClient, LLMResponse, ToolCall
from mydive.runtime.voice import VoiceAssistant
from mydive.tools.base import ToolRegistry
from mydive.tools.silence import SilentTool


class ScriptedLLM(LLMClient):
    def __init__(self, responses: list[LLMResponse]):
        self.responses = list(responses)
        self.calls: list[list[dict]] = []

    def complete(self, messages, tools=None, session_id=None):
        self.calls.append(list(messages))
        if self.responses:
            return self.responses.pop(0)
        return LLMResponse(content="ok")


def _silent_registry() -> ToolRegistry:
    registry = ToolRegistry()
    registry.register(SilentTool())
    return registry


def test_silent_tool_sets_no_voice_flag_for_the_turn_only():
    llm = ScriptedLLM(
        [
            LLMResponse(tool_calls=[ToolCall(id="s1", name="silent", arguments={})]),
            LLMResponse(content="Текст для журнала без озвучки."),
            LLMResponse(content="Обычный ответ."),
        ]
    )
    agent = Agent(llm, _silent_registry())
    assert agent.run("сделай тихо") == "Текст для журнала без озвучки."
    assert agent.last_answer_silent is True
    assert agent.messages[-1] == {"role": "assistant", "content": "Текст для журнала без озвучки."}
    # The flag is per-turn: the next turn speaks normally unless marked again.
    assert agent.run("ответь вслух") == "Обычный ответ."
    assert agent.last_answer_silent is False


def test_silent_marker_prefix_sets_flag_and_is_removed_from_answer():
    llm = ScriptedLLM(
        [
            LLMResponse(content="[silent] Служебный ответ."),
            LLMResponse(content="[silent]"),
            LLMResponse(content="Обычный ответ."),
        ]
    )
    agent = Agent(llm, ToolRegistry())
    assert agent.run("первый") == "Служебный ответ."
    assert agent.last_answer_silent is True
    assert agent.messages[-1] == {"role": "assistant", "content": "Служебный ответ."}
    assert agent.run("второй") == ""
    assert agent.last_answer_silent is True
    assert agent.run("третий") == "Обычный ответ."
    assert agent.last_answer_silent is False


def test_child_report_placeholder_answer_is_silent_flag_too():
    llm = ScriptedLLM([LLMResponse(content="[silent] Уже сообщено.")])
    agent = Agent(llm, ToolRegistry())
    answer = agent.run("[Child session report]\nResult: duplicate")
    assert answer == "Уже сообщено."
    assert agent.last_answer_silent is True


def test_voice_skips_tts_when_agent_marks_answer_silent(monkeypatch):
    class SilentAgent:
        last_answer_silent = True

        def run(self, text):
            return "Служебный ответ не для озвучки."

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
            self.texts: list[str] = []

        def synthesize(self, text, voice=None):
            self.texts.append(text)
            return AudioClip([0.0] * 400, 16000).to_wav_bytes()

    class FakePlayer:
        def __init__(self):
            self.played: list[bytes] = []

        def play_wav_bytes(self, wav, blocking=True):
            self.played.append(wav)

    tts = FakeTTS()
    player = FakePlayer()
    answers: list[str] = []
    assistant = VoiceAssistant(
        mic=object(),
        wake=FakeWake(),
        stt=FakeSTT(),
        tts=tts,
        player=player,
        agent=SilentAgent(),
        speak_replies=True,
        on_answer=answers.append,
    )
    try:
        monkeypatch.setattr(assistant, "_listen_command", lambda: "команда")
        assert assistant.run_once() is True
        assert answers == ["Служебный ответ не для озвучки."]
        assert tts.texts == []
        assert player.played == []
        assert assistant._state_name == "waiting_wake"
    finally:
        assistant.close()
