import numpy as np

from mydive.agent import Agent
from mydive.audio.wav import AudioClip
from mydive.llm.base import LLMClient, LLMResponse
from mydive.runtime.voice import VoiceAssistant, ERROR_SPEECH
from mydive.tools.base import ToolRegistry


def chunk_bytes(amplitude: float, ms: int = 100, sr: int = 16000) -> bytes:
    n = int(sr * ms / 1000)
    pcm = np.full(n, amplitude, dtype=np.float32)
    return (np.clip(pcm, -1, 1) * 32767).astype("<i2").tobytes()


class FakeMic:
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
            return chunk_bytes(0.0)
        return self.chunks.pop(0)

    def stop(self):
        self.active = False
        self.stop_calls += 1


class FakeWake:
    def reset(self):
        pass

    def feed(self, pcm16):
        return True


class FakeSTT:
    def __init__(self, text, mic=None):
        self.text = text
        self.calls = 0
        self.mic = mic
        self.mic_active_during_transcribe = None

    def transcribe(self, clip, language=None):
        self.calls += 1
        if self.mic is not None:
            self.mic_active_during_transcribe = self.mic.active
        assert isinstance(clip, AudioClip)
        return self.text


class FakeLLM(LLMClient):
    def __init__(self, responses):
        self.responses = list(responses)
        self.prompts = []

    def complete(self, messages, tools=None, session_id=None):
        self.prompts.append(messages[-1]["content"])
        return self.responses.pop(0)


class FakeTTS:
    def __init__(self):
        self.texts = []

    def synthesize(self, text, voice=None):
        self.texts.append(text)
        return AudioClip(np.zeros(1600, dtype=np.float32), 16000).to_wav_bytes()


class FakePlayer:
    def __init__(self):
        self.played = []
        self.playing = False

    def play_wav_bytes(self, wav_bytes, blocking=True):
        self.playing = True
        self.played.append(wav_bytes)
        self.playing = False


def make_assistant(mic, stt, tts, player, llm, wake=None, **kwargs):
    agent = Agent(llm, ToolRegistry(), **kwargs)
    return VoiceAssistant(
        mic=mic,
        wake=wake or FakeWake(),
        stt=stt,
        tts=tts,
        player=player,
        agent=agent,
        audio_options={"silence_ms": 400, "min_command_ms": 200, "start_timeout_s": 1},
        speak_replies=kwargs.pop("speak_replies", True) if "speak_replies" in kwargs else True,
    )


def test_voice_run_once_full_flow():
    chunks = [chunk_bytes(0.0)] + [chunk_bytes(0.3)] * 4 + [chunk_bytes(0.0)] * 5
    mic = FakeMic(chunks)
    stt = FakeSTT("сделай потише", mic=mic)
    tts = FakeTTS()
    player = FakePlayer()
    llm = FakeLLM([LLMResponse(content="Готово, громкость 40%.")])
    assistant = VoiceAssistant(
        mic=mic,
        wake=FakeWake(),
        stt=stt,
        tts=tts,
        player=player,
        agent=Agent(llm, ToolRegistry()),
        audio_options={"silence_ms": 400, "min_command_ms": 200, "start_timeout_s": 1},
        speak_replies=True,
    )

    assert assistant.run_once() is True
    assert stt.mic_active_during_transcribe is False  # mic closed before STT/agent/TTS
    assert llm.prompts == ["сделай потише"]
    assert tts.texts == ["Готово, громкость 40%."]
    assert len(player.played) == 1
    assert player.played[0][:4] == b"RIFF"
    assert mic.start_calls == 1 and mic.stop_calls == 1
    assert mic.active is False


def test_voice_timeout_without_speech():
    mic = FakeMic([chunk_bytes(0.0)] * 20)
    stt = FakeSTT("не должно вызываться", mic=mic)
    tts = FakeTTS()
    player = FakePlayer()
    llm = FakeLLM([])
    assistant = VoiceAssistant(
        mic=mic,
        wake=FakeWake(),
        stt=stt,
        tts=tts,
        player=player,
        agent=Agent(llm, ToolRegistry()),
        audio_options={"start_timeout_s": 0.3},
    )
    assert assistant.run_once() is False
    assert stt.calls == 0
    assert tts.texts == []
    assert mic.stop_calls == 1


def test_voice_empty_transcription():
    chunks = [chunk_bytes(0.0)] + [chunk_bytes(0.3)] * 4 + [chunk_bytes(0.0)] * 5
    mic = FakeMic(chunks)
    stt = FakeSTT("   ")
    tts = FakeTTS()
    player = FakePlayer()
    llm = FakeLLM([])
    assistant = VoiceAssistant(
        mic=mic,
        wake=FakeWake(),
        stt=stt,
        tts=tts,
        player=player,
        agent=Agent(llm, ToolRegistry()),
        audio_options={"silence_ms": 400, "min_command_ms": 200},
    )
    assert assistant.run_once() is False
    assert llm.prompts == []
    assert tts.texts == []


def test_voice_agent_error_is_spoken():
    chunks = [chunk_bytes(0.0)] + [chunk_bytes(0.3)] * 4 + [chunk_bytes(0.0)] * 5
    mic = FakeMic(chunks)

    class BoomLLM(LLMClient):
        def complete(self, messages, tools=None, session_id=None):
            raise RuntimeError("boom")

    tts = FakeTTS()
    player = FakePlayer()
    assistant = VoiceAssistant(
        mic=mic,
        wake=FakeWake(),
        stt=FakeSTT("привет"),
        tts=tts,
        player=player,
        agent=Agent(BoomLLM(), ToolRegistry()),
        audio_options={"silence_ms": 400, "min_command_ms": 200},
    )
    assert assistant.run_once() is True
    assert tts.texts == [ERROR_SPEECH]


def test_voice_speak_disabled():
    chunks = [chunk_bytes(0.0)] + [chunk_bytes(0.3)] * 4 + [chunk_bytes(0.0)] * 5
    mic = FakeMic(chunks)
    tts = FakeTTS()
    player = FakePlayer()
    llm = FakeLLM([LLMResponse(content="ok")])
    assistant = VoiceAssistant(
        mic=mic,
        wake=FakeWake(),
        stt=FakeSTT("test"),
        tts=tts,
        player=player,
        agent=Agent(llm, ToolRegistry()),
        audio_options={"silence_ms": 400, "min_command_ms": 200},
        speak_replies=False,
    )
    assert assistant.run_once() is True
    assert tts.texts == []
    assert player.played == []


def test_voice_state_callbacks_flow():
    chunks = [chunk_bytes(0.0)] + [chunk_bytes(0.3)] * 4 + [chunk_bytes(0.0)] * 5
    mic = FakeMic(chunks)
    states: list[tuple[str, str]] = []
    transcripts: list[str] = []
    answers: list[str] = []
    notifications: list[str] = []
    tts = FakeTTS()
    player = FakePlayer()
    llm = FakeLLM([LLMResponse(content="Готово.")])
    assistant = VoiceAssistant(
        mic=mic,
        wake=FakeWake(),
        stt=FakeSTT("привет"),
        tts=tts,
        player=player,
        agent=Agent(llm, ToolRegistry()),
        audio_options={"silence_ms": 400, "min_command_ms": 200},
        on_state=lambda state, detail="": states.append((state, detail)),
        on_transcript=transcripts.append,
        on_answer=answers.append,
        on_notification=notifications.append,
    )
    assert assistant.run_once() is True
    names = [s for s, _d in states]
    assert names[:4] == ["waiting_wake", "listening", "thinking", "speaking"]
    assert names[-1] == "waiting_wake"
    assert transcripts == ["привет"]
    assert answers == ["Готово."]
    assistant.notify("Фоновая задача завершена")
    assert notifications == ["Фоновая задача завершена"]
    assert tts.texts[-1] == "Фоновая задача завершена"


def test_voice_should_continue_stops_listening():
    mic = FakeMic([chunk_bytes(0.0)] * 100)
    assistant = VoiceAssistant(
        mic=mic,
        wake=FakeWake(),
        stt=FakeSTT("x"),
        tts=FakeTTS(),
        player=FakePlayer(),
        agent=Agent(FakeLLM([]), ToolRegistry()),
        audio_options={"start_timeout_s": 5},
        should_continue=lambda: False,
    )
    assert assistant.run_once() is False
    assert mic.start_calls == 0
    assert mic.active is False


def test_voice_tool_states_acting_and_thinking():
    # Build a tiny agent-like flow: thinking -> tool call -> acting -> thinking -> speaking.
    chunks = [chunk_bytes(0.0)] + [chunk_bytes(0.3)] * 4 + [chunk_bytes(0.0)] * 5
    states: list[tuple[str, str]] = []

    class ToolLLM(LLMClient):
        def __init__(self):
            self.responses = [
                LLMResponse(tool_calls=[ToolCall(id="c1", name="nope", arguments={})]),
                LLMResponse(content="Готово."),
            ]

        def complete(self, messages, tools=None, session_id=None):
            return self.responses.pop(0)

    from mydive.llm.base import ToolCall

    def on_call(call):
        states.append(("acting", call.name))

    def on_result(call, result):
        states.append(("thinking", ""))

    agent = Agent(ToolLLM(), ToolRegistry(), on_tool_call=on_call, on_tool_result=on_result)
    assistant = VoiceAssistant(
        mic=FakeMic(chunks),
        wake=FakeWake(),
        stt=FakeSTT("сделай"),
        tts=FakeTTS(),
        player=FakePlayer(),
        agent=agent,
        audio_options={"silence_ms": 400, "min_command_ms": 200},
        on_state=lambda s, d="": states.append((s, d)),
    )
    assert assistant.run_once() is True
    assert ("acting", "nope") in states
    names = [s for s, _d in states]
    acting_index = names.index("acting")
    assert "thinking" in names[acting_index + 1 :]
    assert names[-2:] == ["speaking", "waiting_wake"]
