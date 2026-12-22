"""Tests for typed user commands from the log dialog (microphone-independent)."""

from __future__ import annotations

import os
import time
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")

from mydive.agent import Agent  # noqa: E402
from mydive.desktop.activity import ActivityLog, LogWindow  # noqa: E402
from mydive.desktop.service import AssistantService  # noqa: E402
from mydive.llm.base import LLMClient, LLMResponse  # noqa: E402
from mydive.runtime.voice import VoiceAssistant  # noqa: E402
from mydive.tools.base import ToolRegistry  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


class _BrokenMic:
    def __init__(self):
        self.start_calls = 0

    def start(self):
        self.start_calls += 1
        raise RuntimeError("no input device")

    def stop(self):
        pass

    def read_chunk(self):
        raise RuntimeError("no input device")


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
        return b"RIFF"


class _Player:
    def play_wav_bytes(self, wav, blocking=True):
        pass


class _TextLLM(LLMClient):
    def __init__(self):
        self.prompts: list[str] = []

    def complete(self, messages, tools=None, session_id=None):
        self.prompts.append(str(messages[-1].get("content") or ""))
        return LLMResponse(content="Ответ на текстовую команду.")


def test_log_window_command_field_emits_text_command(qapp, tmp_path: Path):
    window = LogWindow(ActivityLog(tmp_path / "activity.log"))
    try:
        received: list[str] = []
        window.text_command_requested.connect(received.append)
        window._command_edit.setText("  сделай звук потише  ")
        window._say_button.click()
        qapp.processEvents()
        assert received == ["сделай звук потише"]
        assert window._command_edit.text() == ""
        # Empty/whitespace input is ignored.
        window._command_edit.setText("   ")
        window._say_button.click()
        qapp.processEvents()
        assert len(received) == 1
        # Enter/Return in the line edit submits as well.
        window._command_edit.setText("открой блокнот")
        window._command_edit.returnPressed.emit()
        qapp.processEvents()
        assert received[-1] == "открой блокнот"
    finally:
        window.close()


def test_voice_text_command_works_when_microphone_unavailable():
    llm = _TextLLM()
    agent = Agent(llm, ToolRegistry())
    mic = _BrokenMic()
    transcripts: list[str] = []
    answers: list[str] = []
    assistant = VoiceAssistant(
        mic=mic,
        wake=_Wake(),
        stt=_STT(),
        tts=_TTS(),
        player=_Player(),
        agent=agent,
        speak_replies=False,
        on_transcript=transcripts.append,
        on_answer=answers.append,
    )
    try:
        assistant.enqueue_text_command("сделай что-то текстом")
        started = time.monotonic()
        assert assistant.run_once() is True
        assert time.monotonic() - started < 2.0
        assert llm.prompts and "сделай что-то текстом" in llm.prompts[0]
        assert transcripts == ["сделай что-то текстом"]
        assert answers == ["Ответ на текстовую команду."]
    finally:
        assistant.close()


def test_voice_text_command_works_while_screen_locked():
    llm = _TextLLM()
    agent = Agent(llm, ToolRegistry())
    assistant = VoiceAssistant(
        mic=_BrokenMic(),
        wake=_Wake(),
        stt=_STT(),
        tts=_TTS(),
        player=_Player(),
        agent=agent,
        speak_replies=False,
        is_locked=lambda: True,
        screen_lock_check_interval_s=0.0,
    )
    try:
        # Companion voice commands are transcribed on the desktop and queued as text
        # commands; they must still execute while the workstation is locked.
        assistant.enqueue_text_command("команда с телефона")
        assert assistant.run_once() is True
        assert llm.prompts and "команда с телефона" in llm.prompts[0]
    finally:
        assistant.close()


def test_voice_text_command_works_while_muted():
    llm = _TextLLM()
    agent = Agent(llm, ToolRegistry())
    assistant = VoiceAssistant(
        mic=_BrokenMic(),
        wake=_Wake(),
        stt=_STT(),
        tts=_TTS(),
        player=_Player(),
        agent=agent,
        speak_replies=False,
    )
    try:
        assistant.set_muted(True)
        assert assistant.is_muted() is True
        assistant.enqueue_text_command("команда при мьюте")
        assert assistant.run_once() is True
        assert llm.prompts and "команда при мьюте" in llm.prompts[0]
    finally:
        assistant.close()


def test_voice_typed_command_has_priority_over_parent_event():
    llm = _TextLLM()
    agent = Agent(llm, ToolRegistry())
    assistant = VoiceAssistant(
        mic=_BrokenMic(),
        wake=_Wake(),
        stt=_STT(),
        tts=_TTS(),
        player=_Player(),
        agent=agent,
        speak_replies=False,
    )
    try:
        assistant._parent_event_quiet_s = 0.01
        assistant.enqueue_parent_event("[Child session report]\nResult: done")
        assistant.enqueue_text_command("текстовая команда")
        assert assistant.run_once() is True
        assert "текстовая команда" in llm.prompts[0]
        assert assistant._has_parent_events() is True
    finally:
        assistant.close()


def test_service_submit_text_command_queues_for_current_assistant():
    service = AssistantService.__new__(AssistantService)
    import threading

    service._lock = threading.RLock()
    service._assistant = None
    service._thread = None
    service._pending_text_commands = []
    service._pending_lock = threading.Lock()

    class FakeAssistant:
        def __init__(self):
            self.commands: list[str] = []

        def enqueue_text_command(self, text):
            self.commands.append(text)

    fake = FakeAssistant()
    service._assistant = fake
    assert service.submit_text_command("  привет  ") is True
    assert fake.commands == ["привет"]
    assert service.submit_text_command("   ") is False
    service._assistant = None
    # Service is not running in this minimal object -> cannot queue.
    assert service.submit_text_command("никто не слушает") is False
