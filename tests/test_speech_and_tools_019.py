"""Tests for speech coordination/dedup, speak/state tools, file/log registry and memory IDs."""

from __future__ import annotations

import json
import re
import threading
import time
from pathlib import Path

import pytest

from mydive.agent import Agent
from mydive.audio.wav import AudioClip
from mydive.llm.base import LLMClient, LLMResponse
from mydive.memory import SkillStore
from mydive.runtime.voice import VoiceAssistant
from mydive.speech import get_speech_coordinator, normalize_speech_text, speech_texts_similar
from mydive.tools.base import ToolRegistry
from mydive.tools.memory import MemoryTool
from mydive.tools.skills import SkillsTool
from mydive.tools.speak import SpeakTool
from mydive.tools.state import StateTool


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


class _EmptyLLM(LLMClient):
    def complete(self, messages, tools=None, session_id=None):
        return LLMResponse(content="")


def test_speech_coordinator_serializes_and_dedups():
    coord = get_speech_coordinator()
    assert speech_texts_similar("Готово, файл сохранён!", "готово файл сохранен")
    assert normalize_speech_text(" Привет,  МИР! ") == "привет мир"
    lease, reason = coord.acquire("First narration line", owner="voice")
    assert lease is not None and reason == "acquired"
    reserved = coord.status()
    assert reserved["busy"] is True and reserved["is_speaking"] is False
    assert reserved["phase"] == "synthesizing"
    dup, reason = coord.acquire("first narration, line!", owner="speak_tool", wait=False)
    assert dup is None and reason == "duplicate_current"
    busy, reason = coord.acquire("Second different line", owner="speak_tool", wait=False)
    assert busy is None and reason == "busy"
    assert coord.mark_playing(lease, duration_s=3.0) is True
    status = coord.status()
    assert status["is_speaking"] is True and status["speaking"] is True
    assert status["phase"] == "playing"
    assert status["current_text"] == "First narration line"
    assert status["queue_length"] == 0
    assert status["duration_s"] == 3.0
    assert status["remaining_s"] is not None and 0 < status["remaining_s"] <= 3.0

    result: dict[str, object] = {}

    def waiter():
        result["lease"], result["reason"] = coord.acquire("Second different line", owner="worker", wait=True)

    thread = threading.Thread(target=waiter, daemon=True)
    thread.start()
    time.sleep(0.06)
    assert thread.is_alive()
    assert coord.status()["queue"] == 1
    assert coord.status()["queue_length"] == 1
    coord.release(lease, completed=True)
    thread.join(1.0)
    assert result["reason"] == "acquired" and result["lease"] is not None
    coord.release(result["lease"], completed=True)
    recent, reason = coord.acquire("First narration line.", owner="voice", wait=False)
    assert recent is None and reason == "duplicate_recent"
    forced, reason = coord.acquire("First narration line.", owner="voice", recent_window_s=0)
    assert forced is not None and reason == "acquired"
    coord.release(forced, completed=True)


def test_voice_speak_skips_duplicate_and_releases_slot():
    assistant = VoiceAssistant(
        mic=_Mic(),
        wake=_Wake(),
        stt=_STT(),
        tts=_TTS(),
        player=_Player(),
        agent=Agent(_EmptyLLM(), ToolRegistry()),
        speak_replies=True,
    )
    try:
        assert assistant._speak("Привет, мир.") is True
        assert len(assistant.player.played) == 1
        assert assistant._speak("привет мир") is False
        assert len(assistant.player.played) == 1
        assert assistant._speak("Другая фраза.") is True
        assert len(assistant.player.played) == 2
        assert get_speech_coordinator().status()["speaking"] is False
    finally:
        assistant.close()


def test_speak_tool_status_busy_and_duplicate_suppression(tmp_path):
    class FakeTTS:
        def synthesize_with_options(self, text, **options):
            return AudioClip([0.0] * 1600, 16000).to_wav_bytes()

        def close(self):
            pass

    class FakePlayer:
        def __init__(self):
            self.played: list[bytes] = []

        def begin(self):
            pass

        def play_wav_bytes(self, wav, blocking=True):
            self.played.append(wav)

        def stop(self):
            pass

    player = FakePlayer()
    tool = SpeakTool(
        {
            "_root": str(tmp_path),
            "_tts_factory": lambda name: FakeTTS(),
            "_player_factory": lambda: player,
        }
    )
    coord = get_speech_coordinator()
    lease, _ = coord.acquire("Existing speech line", owner="voice", playing=True, duration_s=5.0)
    assert lease is not None
    status = json.loads(tool.run(action="status").text)
    assert status["is_speaking"] is True and status["speaking"] is True
    assert status["current_text"] == "Existing speech line"
    assert status["queue_length"] == 0
    assert status["remaining_s"] is not None and 0 < status["remaining_s"] <= 5.0
    skipped = tool.run(text="New line")
    assert "skipped" in skipped.text.lower() and "busy" in skipped.text.lower()
    assert player.played == []
    dup = tool.run(text="existing, speech line!")
    assert "duplicate_current" in dup.text and player.played == []
    coord.release(lease, completed=True)
    played = tool.run(text="Brand new line.")
    assert "Played aloud." in played.text and len(player.played) == 1
    again = tool.run(text="Brand new line!")
    assert "duplicate_recent" in again.text and len(player.played) == 1
    tool.close()


def test_state_tool_reports_speech_and_pending_reports():
    coord = get_speech_coordinator()
    lease, _ = coord.acquire("Currently voiced text", owner="voice_answer", playing=True, duration_s=4.0)
    assert lease is not None
    provider_info = {
        "state": "speaking",
        "recording_voice_input": False,
        "pending_child_reports": 2,
        "child_sessions_running": 1,
        "current_tool": "browser",
    }
    result = StateTool({"_state_provider": lambda: provider_info}).run()
    info = json.loads(result.text)
    assert info["state"] == "speaking"
    assert info["speaking"] is True and info["is_speaking"] is True
    assert info["speech"]["is_speaking"] is True
    assert info["current_speech"] == "Currently voiced text"
    assert info["speech_owner"] == "voice_answer"
    assert info["speech_queue_length"] == 0
    assert info["speech_remaining_s"] is not None and 0 < info["speech_remaining_s"] <= 4.0
    assert info["pending_child_reports"] == 2
    assert info["child_sessions_running"] == 1
    coord.release(lease, completed=True)


def test_registry_exposes_new_tools(tmp_path):
    from mydive.config import Config
    from mydive.tools import build_default_registry

    cfg = Config({"llm": {"max_steps": 2}, "tools": {"disabled": []}}, tmp_path)
    registry = build_default_registry(cfg)
    names = set(registry.names())
    for name in (
        "state",
        "read_file",
        "write_file",
        "edit_file",
        "search_files",
        "batch_files",
        "screenshot_batch",
        "screenshot_burst",
        "record_audio",
        "processes",
        "notify",
        "window_input",
        "logs",
        "speak",
        "shell",
    ):
        assert name in names, name
    # Single duplicates with batch/general analogues were removed to keep tool schemas lean.
    for removed in ("list_dir", "file_info", "screenshot_window"):
        assert removed not in names, removed
    assert "window" in registry.get("screenshot_area").parameters["properties"]
    assert "targets" in registry.get("screenshot_batch").parameters["properties"]
    assert "frames" in registry.get("screenshot_burst").parameters["properties"]
    windows_props = registry.get("windows").parameters["properties"]
    assert "geometry" in windows_props["action"]["enum"] and "set_geometry" in windows_props["action"]["enum"]
    assert "batch" in windows_props["action"]["enum"] and "items" in windows_props
    overlay_props = registry.get("overlay").parameters["properties"]
    assert "auto_height" in overlay_props and "anchor" in overlay_props and "blocks" in overlay_props
    system_props = registry.get("system").parameters["properties"]
    for action in ("brightness", "bluetooth", "audio_devices", "clipboard_history", "clipboard_pick"):
        assert action in system_props["action"]["enum"], action


def test_memory_ids_search_replace_and_batch_delete(tmp_path):
    tool = MemoryTool({"_root": str(tmp_path)})
    tool.run(action="save", content="User likes tea")
    tool.run(action="save", content="User lives in Tallinn")
    tool.run(action="save", content="User works on MyDive")
    listed = tool.run(action="list").text
    ids = re.findall(r"\[id: ([0-9a-f]{8})\]", listed)
    assert len(ids) == 3
    found = tool.run(action="search", query="tea").text
    assert "User likes tea" in found and f"[id: {ids[0]}]" in found
    replaced = tool.run(action="replace", id=ids[0], new_content="User loves green tea").text
    assert "Replaced memory entry #1" in replaced
    store = tool.store.load()
    assert store[0] == "User loves green tea"
    deleted = tool.run(action="delete", contents=["Tallinn"]).text
    assert "Deleted 1 persistent memory entries" in deleted
    deleted_more = tool.run(action="delete", ids=[re.findall(r"\[id: ([0-9a-f]{8})\]", tool.run(action="list").text)[-1]]).text
    assert "Deleted 1" in deleted_more
    remaining = tool.store.load()
    assert remaining == ["User loves green tea"]


def test_skills_tool_ids_replace_search_and_near_duplicate_suppression(tmp_path):
    store = SkillStore(tmp_path / "skills.md")
    store.save("Check the screenshot scale before clicking.")
    store.save("Check the screenshot scale before clicking carefully.")
    assert len(store.load()) == 1
    tool = SkillsTool({"_root": str(tmp_path), "path": "skills.md"})
    tool.run(action="save", content="Verify active window title before typing.")
    listed = tool.run(action="list").text
    ids = re.findall(r"\[id: ([0-9a-f]{8})\]", listed)
    assert len(ids) == 2
    assert "Verify active window" in tool.run(action="search", query="active window").text
    replaced = tool.run(action="replace", id=ids[-1], new_content="Verify focus and window title before typing.").text
    assert "Replaced" in replaced
    assert "Verify focus and window title before typing." in store.load()
    assert "Deleted 1 learned skills" in tool.run(action="delete", ids=[re.findall(r"\[id: ([0-9a-f]{8})\]", tool.run(action="list").text)[0]]).text
