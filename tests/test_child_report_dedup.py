"""Child progress updates must not be repeated by the main session in a final report."""

from __future__ import annotations

from typing import Any

from mydive.agent import Agent
from mydive.audio.wav import AudioClip
from mydive.llm.base import LLMClient, LLMResponse
from mydive.runtime.voice import VoiceAssistant
from mydive.speech import speech_texts_restatement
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


class _ScriptedLLM(LLMClient):
    def __init__(self, answers: list[str]):
        self.answers = list(answers)
        self.calls: list[list[dict[str, Any]]] = []

    def complete(self, messages, tools=None, session_id=None):
        self.calls.append([dict(message) for message in messages])
        content = self.answers.pop(0) if self.answers else ""
        return LLMResponse(content=content)


def _assistant(answers: list[str]):
    llm = _ScriptedLLM(answers)
    tts = _TTS()
    player = _Player()
    emitted: list[str] = []
    assistant = VoiceAssistant(
        mic=_Mic(),
        wake=_Wake(),
        stt=_STT(),
        tts=tts,
        player=player,
        agent=Agent(llm, ToolRegistry()),
        speak_replies=True,
        on_answer=emitted.append,
    )
    return assistant, llm, tts, player, emitted


def _message_event(session_id: str, task: str, content: str) -> str:
    return (
        "[Child session message]\n"
        f"Session: worker ({session_id}); role: worker\n"
        f"Task: {task}\n"
        f"From child:\n{content}\n"
        "The child sent this update without waiting for a reply."
    )


def _report_event(session_id: str, task: str, result: str) -> str:
    return (
        "[Child session report]\n"
        f"Session: worker ({session_id}); role: worker\n"
        f"Task: {task}\n"
        "Status: completed\n"
        f"Result:\n{result}\n"
        "Decide whether the user needs a spoken reply."
    )


def test_speech_texts_restatement_detects_paraphrase_without_false_positives():
    assert speech_texts_restatement(
        "Котик увеличен в два раза.",
        "Готово, котик увеличен и показан на экране.",
    )
    assert speech_texts_restatement(
        "Нашёл: ответ дочерней сессии.",
        "Готово: ответ найден в дочерней сессии.",
    )
    assert not speech_texts_restatement(
        "Начинаю обработку файла.",
        "Файл обработан, 42 строки.",
    )
    assert not speech_texts_restatement(
        "Обрабатываю файл.",
        "Файл обработан, 42 строки.",
    )


def test_final_report_repeating_voiced_child_update_is_not_voiced_again():
    assistant, llm, tts, player, emitted = _assistant(
        [
            "Котик увеличен в два раза.",
            "Готово, котик увеличен и показан на экране.",
        ]
    )
    try:
        assistant.enqueue_parent_event(
            _message_event("child-1", "нарисовать котика", "Котик увеличен в два раза.")
        )
        assert assistant.run_once() is True
        assert tts.texts == ["Котик увеличен в два раза."]
        assert len(player.played) == 1

        assistant.enqueue_parent_event(
            _report_event("child-1", "нарисовать котика", "котик увеличен в два раза и показан")
        )
        assert assistant.run_once() is True
        # The final report is delivered to the agent with the parent note, but its
        # restatement is silently suppressed instead of being spoken a second time.
        final_prompt = "\n".join(str(m.get("content") or "") for m in llm.calls[-1])
        assert "[Parent note:" in final_prompt
        assert "already told the user about this child task earlier" in final_prompt
        assert "Котик увеличен в два раза." in final_prompt
        assert tts.texts == ["Котик увеличен в два раза."]
        assert len(player.played) == 1
        assert emitted == [
            "Котик увеличен в два раза.",
            "Готово, котик увеличен и показан на экране.",
        ]
    finally:
        assistant.close()


def test_final_report_for_different_task_or_genuinely_new_info_is_voiced():
    assistant, llm, tts, player, _emitted = _assistant(
        [
            "Котик увеличен в два раза.",
            "Готово, котик увеличен и показан на экране.",
            "Начинаю обработку файла.",
            "Файл обработан, 42 строки.",
        ]
    )
    try:
        assistant.enqueue_parent_event(
            _message_event("child-1", "нарисовать котика", "Котик увеличен в два раза.")
        )
        assert assistant.run_once() is True

        # Same session but a different task key: not a duplicate of the previous task.
        assistant.enqueue_parent_event(
            _report_event("child-1", "другая задача", "результат")
        )
        assert assistant.run_once() is True
        second_prompt = "\n".join(str(m.get("content") or "") for m in llm.calls[-1])
        assert "[Parent note:" not in second_prompt
        assert len(tts.texts) == 2
        assert tts.texts[-1] == "Готово, котик увеличен и показан на экране."

        # Same task where the final report adds genuinely new information.
        assistant.enqueue_parent_event(
            _message_event("child-2", "обработка файла", "Начинаю обработку файла.")
        )
        assert assistant.run_once() is True
        assert tts.texts[-1] == "Начинаю обработку файла."
        assistant.enqueue_parent_event(
            _report_event("child-2", "обработка файла", "файл обработан")
        )
        assert assistant.run_once() is True
        assert tts.texts[-1] == "Файл обработан, 42 строки."
        assert len(tts.texts) == 4
        assert len(player.played) == 4
    finally:
        assistant.close()
