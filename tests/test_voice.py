import threading
import time

import numpy as np

from mydive.agent import Agent
from mydive.audio.wav import AudioClip
from mydive.llm.base import LLMClient, LLMResponse, ToolCall
from mydive.runtime.voice import VoiceAssistant, ERROR_SPEECH, split_speech_chunks
from mydive.tools.base import ToolRegistry, ToolResult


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
    def __init__(self, triggers=1):
        self.triggers = triggers
        self.aliases = ["алиса", "алис"]

    def reset(self):
        pass

    def feed(self, pcm16):
        if self.triggers > 0:
            self.triggers -= 1
            return True
        return False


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
    assert llm.prompts == ["сделай потише"]
    assert tts.texts == ["Готово, громкость 40%."]
    assert len(player.played) == 1
    assert player.played[0][:4] == b"RIFF"
    # Microphone stream is opened once and kept open across command/agent/speaking phases.
    assert mic.start_calls == 1 and mic.stop_calls == 0
    assert mic.active is True
    assistant.close()
    assert mic.stop_calls == 1 and mic.active is False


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
    assert mic.start_calls == 1
    assistant.close()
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


def test_notify_respects_disabled_notifications():
    notifications: list[str] = []
    tts = FakeTTS()
    assistant = VoiceAssistant(
        mic=object(),
        wake=object(),
        stt=object(),
        tts=tts,
        player=object(),
        agent=object(),
        audio_options={},
        on_notification=notifications.append,
        notifications_enabled=False,
    )
    assistant.notify("Фоновая задача завершена")
    assert notifications == []
    assert tts.texts == []


class BlockingPlayer:
    """Fake player that blocks on the first playback until stop() is called."""

    def __init__(self):
        self.released = threading.Event()
        self.started = False
        self.stopped = False
        self.playing = False
        self.block_next = True
        self.played: list[bytes] = []

    def play_wav_bytes(self, wav, blocking=True):
        self.started = True
        self.played.append(wav)
        self.playing = True
        try:
            if self.block_next:
                self.block_next = False
                self.released.clear()
                self.released.wait(timeout=5.0)
        finally:
            self.playing = False

    def stop(self):
        self.stopped = True
        if self.playing:
            self.released.set()


class SequenceSTT:
    def __init__(self, answers):
        self.answers = list(answers)
        self.calls = 0

    def transcribe(self, clip, language=None):
        self.calls += 1
        return self.answers.pop(0)


def _barge_in_chunks():
    speech = chunk_bytes(0.3)
    zero = chunk_bytes(0.0)
    # initial wake chunk + command speech + trailing silence
    initial = [zero] + [speech] * 4 + [zero] * 4
    # during playback: one chunk triggers the wake word, then command speech + silence
    barge = [zero] + [speech] * 3 + [zero] * 4
    return initial, barge


def test_voice_barge_in_stop_command():
    initial, barge = _barge_in_chunks()
    mic = FakeMic(initial + barge)
    player = BlockingPlayer()
    llm = FakeLLM([LLMResponse(content="Длинный ответ, который сейчас прервётся.")])
    transcripts: list[str] = []
    states: list[str] = []
    assistant = VoiceAssistant(
        mic=mic,
        wake=FakeWake(triggers=2),
        stt=SequenceSTT(["открой сайт", "стоп"]),
        tts=FakeTTS(),
        player=player,
        agent=Agent(llm, ToolRegistry()),
        audio_options={"silence_ms": 400, "min_command_ms": 200, "start_timeout_s": 1},
        on_transcript=transcripts.append,
        on_state=lambda s, d="": states.append(s),
    )
    assert assistant.run_once() is True
    assert player.started is True and player.stopped is True
    assert llm.prompts == ["открой сайт"]  # "стоп" is handled locally, not by the LLM
    assert transcripts == ["открой сайт", "стоп"]
    assert states[-1] == "waiting_wake"
    assert "speaking" in states and "listening" in states


def test_voice_barge_in_next_command_without_waiting():
    initial, barge = _barge_in_chunks()
    mic = FakeMic(initial + barge)
    player = BlockingPlayer()
    llm = FakeLLM([LLMResponse(content="Первый ответ."), LLMResponse(content="Второй ответ.")])
    transcripts: list[str] = []
    tts = FakeTTS()
    assistant = VoiceAssistant(
        mic=mic,
        wake=FakeWake(triggers=2),
        stt=SequenceSTT(["открой сайт", "сделай потише"]),
        tts=tts,
        player=player,
        agent=Agent(llm, ToolRegistry()),
        audio_options={"silence_ms": 400, "min_command_ms": 200, "start_timeout_s": 1},
        on_transcript=transcripts.append,
    )
    assert assistant.run_once() is True
    assert player.stopped is True
    assert llm.prompts == ["открой сайт", "сделай потише"]
    assert transcripts == ["открой сайт", "сделай потише"]
    assert tts.texts == ["Первый ответ.", "Второй ответ."]


def test_voice_barge_in_wake_word_alone_stops_playback():
    speech = chunk_bytes(0.3)
    zero = chunk_bytes(0.0)
    chunks = [zero] + [speech] * 4 + [zero] * 4 + [zero] + [zero] * 10
    mic = FakeMic(chunks)
    player = BlockingPlayer()
    llm = FakeLLM([LLMResponse(content="Длинный ответ.")])
    assistant = VoiceAssistant(
        mic=mic,
        wake=FakeWake(triggers=2),
        stt=SequenceSTT(["скажи что-нибудь"]),
        tts=FakeTTS(),
        player=player,
        agent=Agent(llm, ToolRegistry()),
        audio_options={"silence_ms": 400, "min_command_ms": 200, "start_timeout_s": 0.3},
    )
    assert assistant.run_once() is True
    assert player.stopped is True
    assert llm.prompts == ["скажи что-нибудь"]


def test_voice_stop_command_while_idle():
    speech = chunk_bytes(0.3)
    zero = chunk_bytes(0.0)
    chunks = [zero] + [speech] * 4 + [zero] * 4
    llm = FakeLLM([])
    transcripts: list[str] = []
    assistant = VoiceAssistant(
        mic=FakeMic(chunks),
        wake=FakeWake(triggers=1),
        stt=SequenceSTT(["Алиса, стоп"]),
        tts=FakeTTS(),
        player=BlockingPlayer(),
        agent=Agent(llm, ToolRegistry()),
        audio_options={"silence_ms": 400, "min_command_ms": 200},
        on_transcript=transcripts.append,
    )
    assert assistant.run_once() is True
    assert llm.prompts == []
    assert transcripts == ["стоп"]


def test_voice_state_locked_during_input_and_mic_level_indication():
    states: list[tuple[str, str]] = []
    levels: list[float | None] = []
    assistant = VoiceAssistant(
        mic=None,
        wake=FakeWake(triggers=0),
        stt=FakeSTT(""),
        tts=FakeTTS(),
        player=FakePlayer(),
        agent=None,
        on_state=lambda state, detail: states.append((state, detail)),
        on_mic_level=levels.append,
    )
    assistant._set_state("listening")
    assistant._begin_voice_input()
    levels.clear()
    assistant._note_mic_chunk(chunk_bytes(0.3))
    assert levels and isinstance(levels[-1], float) and 0.0 < levels[-1] <= 1.0
    # A state change while the user is still speaking/recording is deferred.
    assistant._set_state("thinking")
    assert states[-1] == ("listening", "")
    # Nested input (e.g. capture wrapper + record window) must not end input early.
    assistant._begin_voice_input()
    assistant._end_voice_input()
    assert states[-1] == ("listening", "")
    assert levels[-1] is not None
    assistant._end_voice_input()
    assert levels[-1] is None
    assert states[-1] == ("thinking", "")
    # Outside voice input, state changes and meter updates are not shown.
    assistant._set_state("acting", "browser")
    assert states[-1] == ("acting", "browser")
    levels.clear()
    assistant._note_mic_chunk(chunk_bytes(0.3))
    assert levels == []


def test_voice_strip_wake_prefix():
    helper = object.__new__(VoiceAssistant)
    helper.wake = FakeWake(triggers=0)
    assert helper._strip_wake_prefix("Алиса, стоп") == "стоп"
    assert helper._strip_wake_prefix("алис открой ютуб") == "открой ютуб"
    assert helper._strip_wake_prefix("стоп") == "стоп"
    assert helper._strip_wake_prefix("Алиса") == ""
    # Multi-word aliases strip all of their tokens, not only the first one.
    class MultiWake:
        aliases = ["эй алиса", "алиса"]
    helper.wake = MultiWake()
    assert helper._strip_wake_prefix("Эй, Алиса, открой ютуб") == "открой ютуб"
    assert helper._strip_wake_prefix("эй алиса стоп") == "стоп"
    assert helper._strip_wake_prefix("Алиса, стоп") == "стоп"
    assert helper._is_stop_command("Стоп!") is True
    assert helper._is_stop_command("остановись") is True
    assert helper._is_stop_command("а стоп") is True
    assert helper._is_stop_command("сделай потише") is False


def test_voice_wake_tail_too_short_then_command_is_captured():
    speech = chunk_bytes(0.3)
    zero = chunk_bytes(0.0)
    # 100 ms wake-word tail (too short), pause, then the real command.
    chunks = [zero] + [speech] * 1 + [zero] * 5 + [speech] * 4 + [zero] * 4
    stt = SequenceSTT(["открой ютуб"])
    llm = FakeLLM([LLMResponse(content="Открываю.")])
    assistant = VoiceAssistant(
        mic=FakeMic(chunks),
        wake=FakeWake(triggers=1),
        stt=stt,
        tts=FakeTTS(),
        player=FakePlayer(),
        agent=Agent(llm, ToolRegistry()),
        audio_options={"silence_ms": 400, "min_command_ms": 300, "start_timeout_s": 1},
    )
    assert assistant.run_once() is True
    assert llm.prompts == ["открой ютуб"]
    assert stt.calls == 1


def test_voice_wake_word_only_transcript_keeps_listening():
    speech = chunk_bytes(0.3)
    zero = chunk_bytes(0.0)
    chunks = [zero] + [speech] * 4 + [zero] * 4 + [speech] * 4 + [zero] * 4
    stt = SequenceSTT(["Алиса", "сделай потише"])
    llm = FakeLLM([LLMResponse(content="Сделала.")])
    assistant = VoiceAssistant(
        mic=FakeMic(chunks),
        wake=FakeWake(triggers=1),
        stt=stt,
        tts=FakeTTS(),
        player=FakePlayer(),
        agent=Agent(llm, ToolRegistry()),
        audio_options={"silence_ms": 400, "min_command_ms": 200, "start_timeout_s": 1},
    )
    assert assistant.run_once() is True
    assert stt.calls == 2
    assert llm.prompts == ["сделай потише"]


def test_voice_wake_word_plus_command_in_one_clip():
    speech = chunk_bytes(0.3)
    zero = chunk_bytes(0.0)
    chunks = [zero] + [speech] * 4 + [zero] * 4
    llm = FakeLLM([LLMResponse(content="Готово.")])
    assistant = VoiceAssistant(
        mic=FakeMic(chunks),
        wake=FakeWake(triggers=1),
        stt=SequenceSTT(["Алиса, открой ютуб"]),
        tts=FakeTTS(),
        player=FakePlayer(),
        agent=Agent(llm, ToolRegistry()),
        audio_options={"silence_ms": 400, "min_command_ms": 200, "start_timeout_s": 1},
    )
    assert assistant.run_once() is True
    assert llm.prompts == ["открой ютуб"]


def test_voice_redirect_and_stop_classification():
    helper = object.__new__(VoiceAssistant)
    helper.wake = FakeWake(triggers=0)
    assert helper._is_stop_command("стоп") is True
    assert helper._is_stop_command("стоп, сделай другое") is False
    assert helper._is_redirect_command("не надо X, вместо этого сделай Y") is True
    assert helper._is_redirect_command("вместо этого сделай Y") is True
    assert helper._is_redirect_command("ещё нужно поправить цвет") is False

    class FakeAgent:
        def __init__(self):
            self.cancelled = False
            self.injected: list[tuple[str, bool]] = []

        def request_cancel(self):
            self.cancelled = True

        def inject_user_message(self, text, interrupt=False):
            self.injected.append((text, interrupt))

    agent = FakeAgent()
    assert helper._submit_agent_interrupt(agent, "Алиса, стоп") == "stop"
    assert agent.cancelled is True and agent.injected == []
    assert helper._submit_agent_interrupt(agent, "Алиса, ещё нужно поправить цвет") == "supplement"
    assert agent.injected[-1] == ("ещё нужно поправить цвет", False)
    assert helper._submit_agent_interrupt(agent, "Алиса, не надо так, вместо этого сделай иначе") == "redirect"
    assert agent.injected[-1] == ("не надо так, вместо этого сделай иначе", True)


def test_voice_monitor_cancels_running_tool():
    from mydive.tools.base import Tool

    class SlowTool(Tool):
        name = "slow"
        description = "slow"
        parameters = {"type": "object", "properties": {}}

        def __init__(self):
            super().__init__()
            self.started = threading.Event()
            self.release = threading.Event()
            self.cancelled = False

        def run(self):
            self.started.set()
            self.release.wait(timeout=3.0)
            return ToolResult(text="slow done")

        def cancel(self):
            self.cancelled = True
            self.release.set()

    class TwoLLM(LLMClient):
        def __init__(self):
            self.calls = 0

        def complete(self, messages, tools=None, session_id=None):
            self.calls += 1
            if self.calls == 1:
                return LLMResponse(tool_calls=[ToolCall(id="c1", name="slow", arguments={})])
            return LLMResponse(content="should not happen")

    class TimedMic(FakeMic):
        def read_chunk(self):
            time.sleep(0.015)
            return super().read_chunk()

    slow = SlowTool()
    registry = ToolRegistry()
    registry.register(slow)
    llm = TwoLLM()
    tts = FakeTTS()
    player = FakePlayer()
    speech = chunk_bytes(0.3)
    zero = chunk_bytes(0.0)
    chunks = (
        [zero] + [speech] * 4 + [zero] * 4            # initial command
        + [zero]                                  # monitor wake trigger
        + [speech] * 3 + [zero] * 4               # monitor command "стоп"
    )
    assistant = VoiceAssistant(
        mic=TimedMic(chunks),
        wake=FakeWake(triggers=2),
        stt=SequenceSTT(["запусти долгую задачу", "стоп"]),
        tts=tts,
        player=player,
        agent=Agent(llm, registry),
        audio_options={"silence_ms": 400, "min_command_ms": 200, "start_timeout_s": 1},
        agent_interrupt_monitor=True,
    )
    assert assistant.run_once() is True
    assert slow.cancelled is True
    assert slow.started.is_set()
    assert llm.calls == 1
    assert tts.texts == []
    assert player.played == []
    # The single persistent microphone stream stays open for the next listening cycle.
    assert assistant.mic.start_calls == 1 and assistant.mic.active is True
    assistant.close()
    assert assistant.mic.active is False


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


def test_voice_confirm_yes_no_timeout():
    # "да" confirms, "нет" rejects, silence cancels.
    for transcript, expected in [("да", True), ("Нет, не надо", False), ("yes", True), ("конечно, выполняй", True)]:
        chunks = [chunk_bytes(0.0)] + [chunk_bytes(0.3)] * 3 + [chunk_bytes(0.0)] * 3
        mic = FakeMic(chunks)
        tts = FakeTTS()
        assistant = VoiceAssistant(
            mic=mic,
            wake=FakeWake(),
            stt=FakeSTT(transcript),
            tts=tts,
            player=FakePlayer(),
            agent=Agent(FakeLLM([]), ToolRegistry()),
            audio_options={"confirm_silence_ms": 200, "confirm_start_timeout_s": 1},
            on_state=lambda s, d="": None,
        )
        assert assistant.confirm("удалить файл") is expected
        assert tts.texts and "Подтверди" in tts.texts[0]
        assert mic.start_calls == 1 and mic.active is True
        assistant.close()
        assert mic.stop_calls == 1 and mic.active is False

    # Silence -> cancelled without calling STT meaningfully.
    mic = FakeMic([chunk_bytes(0.0)] * 20)
    stt = FakeSTT("да", mic=mic)
    assistant = VoiceAssistant(
        mic=mic,
        wake=FakeWake(),
        stt=stt,
        tts=FakeTTS(),
        player=FakePlayer(),
        agent=Agent(FakeLLM([]), ToolRegistry()),
        audio_options={"confirm_silence_ms": 200, "confirm_start_timeout_s": 0.3},
    )
    assert assistant.confirm("опасно") is False
    assert stt.calls == 0


def test_voice_dangerous_tool_confirmed_by_voice():
    from mydive.tools.base import Tool

    class DangerTool(Tool):
        name = "danger"
        description = "danger"
        parameters = {"type": "object", "properties": {}}

        def __init__(self):
            super().__init__()
            self.ran = False

        def requires_confirmation(self, args):
            return "удалить важный файл"

        def run(self):
            self.ran = True
            return ToolResult(text="deleted")

    from mydive.tools.base import ToolRegistry

    danger = DangerTool()
    registry = ToolRegistry()
    registry.register(danger)  # type: ignore[arg-type]

    class TwoAnswerSTT:
        def __init__(self):
            self.answers = ["удали файл", "да"]

        def transcribe(self, clip, language=None):
            return self.answers.pop(0)

    class ScriptedLLM(LLMClient):
        def __init__(self):
            self.responses = [
                LLMResponse(tool_calls=[ToolCall(id="c1", name="danger", arguments={})]),
                LLMResponse(content="Готово."),
            ]

        def complete(self, messages, tools=None, session_id=None):
            return self.responses.pop(0)

    # First command: wake -> speech -> silence. Then confirmation question -> "да" -> silence.
    chunks = (
        [chunk_bytes(0.0)] + [chunk_bytes(0.3)] * 4 + [chunk_bytes(0.0)] * 5
        + [chunk_bytes(0.3)] * 3 + [chunk_bytes(0.0)] * 3
    )
    holder = {}
    tts = FakeTTS()
    player = FakePlayer()

    def confirm(reason):
        return holder["assistant"].confirm(reason)

    agent = Agent(ScriptedLLM(), registry, confirm=confirm)
    assistant = VoiceAssistant(
        mic=FakeMic(chunks),
        wake=FakeWake(),
        stt=TwoAnswerSTT(),
        tts=tts,
        player=player,
        agent=agent,
        audio_options={"silence_ms": 400, "min_command_ms": 200, "confirm_silence_ms": 200},
    )
    holder["assistant"] = assistant
    assert assistant.run_once() is True
    assert danger.ran is True
    assert tts.texts[0].startswith("Опасное действие:")
    assert tts.texts[-1] == "Готово."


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


class RecordingPlayer:
    """Player that blocks on the first chunk until released, recording playback order."""

    def __init__(self):
        self.started = []
        self.finished = []
        self.first_started = threading.Event()
        self.second_started = threading.Event()
        self.release_first = threading.Event()

    def play_wav_bytes(self, wav_bytes, blocking=True):
        index = len(self.started)
        self.started.append(wav_bytes)
        if index == 0:
            self.first_started.set()
            self.release_first.wait(5)
        elif index == 1:
            self.second_started.set()
        self.finished.append(index)


class PipelinedTTS:
    """TTS whose second synthesis blocks until the first chunk is being played."""

    def __init__(self, delay_second: bool = True):
        self.texts = []
        self.second_started = threading.Event()
        self.release_second = threading.Event()
        self.delay_second = delay_second

    def synthesize(self, text, voice=None):
        index = len(self.texts)
        self.texts.append(text)
        if self.delay_second and index == 1:
            self.second_started.set()
            self.release_second.wait(5)
        return AudioClip(np.zeros(800 + index * 100, dtype=np.float32), 16000).to_wav_bytes()


LONG_ANSWER = (
    "Первая часть готова. Вторая часть ответа должна синтезироваться, "
    "пока звучит первая, и затем проиграться после её окончания."
)


def test_split_speech_chunks_keeps_short_first_sentence():
    text = (
        "Первая фраза короткая. Вторая фраза длиннее и содержит несколько слов, "
        "чтобы её разбили на части при необходимости."
    )
    chunks = split_speech_chunks(text, first_max_chars=30, max_chars=50)
    assert chunks[0] == "Первая фраза короткая."
    assert " ".join(chunks) == text
    assert len(chunks) >= 2
    assert all(len(chunk) <= 50 for chunk in chunks[1:])


def test_speak_pipelines_synthesis_while_playing_and_waits_for_each_chunk():
    expected = split_speech_chunks(LONG_ANSWER, first_max_chars=30, max_chars=50)
    assert len(expected) >= 2
    tts = PipelinedTTS()
    player = RecordingPlayer()
    assistant = VoiceAssistant(
        mic=FakeMic([]),
        wake=FakeWake(triggers=0),
        stt=FakeSTT(""),
        tts=tts,
        player=player,
        agent=Agent(FakeLLM([]), ToolRegistry()),
        chunk_first_max_chars=30,
        chunk_max_chars=50,
    )
    errors = []

    def run():
        try:
            assistant._speak(LONG_ANSWER)
        except Exception as exc:  # pragma: no cover - assertion aid
            errors.append(exc)

    thread = threading.Thread(target=run)
    thread.start()
    assert player.first_started.wait(5)
    # The second chunk is synthesized while the first one is still playing.
    assert tts.second_started.wait(5)
    tts.release_second.set()
    # Playback of the next chunk must wait until the first chunk has finished.
    assert not player.second_started.wait(0.2)
    assert len(player.finished) == 0
    player.release_first.set()
    thread.join(5)
    assert not thread.is_alive()
    assert errors == []
    assert tts.texts == expected
    assert len(player.started) == len(expected)
    assert player.finished == list(range(len(expected)))
    # Chunks were synthesized/played in order with distinct audio lengths.
    assert [len(wav) for wav in player.started] == sorted(len(wav) for wav in player.started)


def test_speak_chunking_can_be_disabled():
    tts = FakeTTS()
    player = FakePlayer()
    assistant = VoiceAssistant(
        mic=FakeMic([]),
        wake=FakeWake(triggers=0),
        stt=FakeSTT(""),
        tts=tts,
        player=player,
        agent=Agent(FakeLLM([]), ToolRegistry()),
        chunked_speech=False,
    )
    assistant._speak(LONG_ANSWER)
    assert tts.texts == [LONG_ANSWER]
    assert len(player.played) == 1


def test_indicator_stop_interrupts_answer_playback_immediately():
    """The indicator Stop button cancels the current turn and cuts off the spoken answer."""
    class BlockingChunkPlayer:
        def __init__(self):
            self.started = threading.Event()
            self.release = threading.Event()
            self.stopped = False
            self.played = 0

        def begin(self):
            self.stopped = False
            self.release.clear()

        def play_wav_bytes(self, wav_bytes, blocking=True):
            if self.stopped:
                return
            self.played += 1
            self.started.set()
            self.release.wait(timeout=5.0)

        def stop(self):
            self.stopped = True
            self.release.set()

    long_answer = " ".join(f"Предложение номер {i} для проверки прерывания ответа." for i in range(12))
    mic = FakeMic([chunk_bytes(0.0)] + [chunk_bytes(0.3)] * 4 + [chunk_bytes(0.0)] * 4)
    player = BlockingChunkPlayer()
    llm = FakeLLM([LLMResponse(content=long_answer)])
    states: list[tuple[str, str]] = []
    assistant = VoiceAssistant(
        mic=mic,
        wake=FakeWake(triggers=1),
        stt=FakeSTT("расскажи длинную историю"),
        tts=FakeTTS(),
        player=player,
        agent=Agent(llm, ToolRegistry()),
        audio_options={"silence_ms": 400, "min_command_ms": 200, "start_timeout_s": 1},
        speak_replies=True,
        on_state=lambda state, detail="": states.append((state, detail)),
    )
    outcome: dict[str, object] = {}
    thread = threading.Thread(target=lambda: outcome.setdefault("result", assistant.run_once()))
    thread.start()
    assert player.started.wait(2.0)
    t0 = time.monotonic()
    assistant.request_cancel()
    thread.join(timeout=2.0)
    elapsed = time.monotonic() - t0
    assert not thread.is_alive()
    assert elapsed < 1.0
    assert player.played == 1  # no further answer chunks start after Stop
    assert states[-1] == ("waiting_wake", "")
    assert assistant._stop_task_event.is_set() is False
    assistant.close()


def test_stop_playback_stops_all_registered_audio_players():
    from mydive.audio.player import AudioPlayer, stop_all_playback

    first = AudioPlayer({})
    second = AudioPlayer({})
    first._stop_event.clear()
    second._stop_event.clear()
    stop_all_playback()
    assert first._stop_event.is_set() is True
    assert second._stop_event.is_set() is True

    assistant = VoiceAssistant(
        mic=FakeMic([]),
        wake=FakeWake(triggers=0),
        stt=FakeSTT(""),
        tts=FakeTTS(),
        player=BlockingPlayer(),
        agent=Agent(FakeLLM([]), ToolRegistry()),
    )
    third = AudioPlayer({})
    third._stop_event.clear()
    assistant._stop_playback()
    assert third._stop_event.is_set() is True


def test_speak_interruptible_uses_chunked_pipeline():
    expected = split_speech_chunks(LONG_ANSWER, first_max_chars=30, max_chars=50)
    tts = PipelinedTTS(delay_second=False)
    player = FakePlayer()
    assistant = VoiceAssistant(
        mic=FakeMic([]),
        wake=FakeWake(triggers=0),
        stt=FakeSTT(""),
        tts=tts,
        player=player,
        agent=Agent(FakeLLM([]), ToolRegistry()),
        chunk_first_max_chars=30,
        chunk_max_chars=50,
    )
    outcome, next_text = assistant._speak_interruptible(LONG_ANSWER)
    assert outcome == "finished"
    assert next_text is None
    assert tts.texts == expected
    assert len(player.played) == len(expected)
