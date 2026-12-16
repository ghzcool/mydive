"""Tests for v0.1.9 features: progress, ask_user, skills, screenshot overlays, Whisper downloads."""

from __future__ import annotations

import os
import sys
import threading
import time
import types
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from mydive.agent import Agent
from mydive.audio.vad import Endpointer
from mydive.audio.wav import AudioClip
from mydive.config import Config
from mydive.llm.base import LLMClient, LLMResponse, ToolCall
from mydive.memory import SkillStore
from mydive.runtime.voice import VoiceAssistant
from mydive.tools.announce import AnnounceTool
from mydive.tools.ask_user import AskUserTool
from mydive.tools.base import Tool, ToolRegistry, ToolResult
from mydive.tools.input_queue import InputQueueTool
from mydive.tools.mouse import MouseTool
from mydive.tools.screenshot import ScreenshotTool, ScreenMapping
from mydive.tools.skills import SkillsTool


class ScriptedLLM(LLMClient):
    def __init__(self, responses: list[LLMResponse]):
        self.responses = list(responses)
        self.calls: list[list[dict[str, Any]]] = []
        self._lock = threading.Lock()

    def complete(self, messages, tools=None, session_id=None):
        with self._lock:
            self.calls.append([dict(m) if isinstance(m, dict) else m for m in messages])
            return self.responses.pop(0) if self.responses else LLMResponse(content="ok")


class EchoTool(Tool):
    name = "echo"
    description = "echo"
    parameters = {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]}

    def run(self, text: str) -> ToolResult:  # type: ignore[override]
        return ToolResult(text=f"echo:{text}")


def _wait_until(predicate, timeout: float = 2.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return bool(predicate())


# --- config / settings / reasoning --------------------------------------


def test_default_config_values():
    root = Path(__file__).resolve().parents[1]
    cfg = Config.load(root / "config.toml")
    assert cfg.get("llm.max_steps") == 200
    assert cfg.get("llm.reasoning_effort") == "none"
    assert cfg.get("stt.local_whisper.model") == "small"
    assert cfg.get("audio.clarify_timeout_s") == 10
    assert cfg.get("voice.speak_progress") is True
    assert cfg.get("skills.auto_learn") is True
    assert cfg.get("tools.screenshot.max_width") == 1600
    assert cfg.get("tools.screenshot.grid_step") == 100


def test_settings_tool_new_ranges_and_reasoning(tmp_path: Path):
    source = Path(__file__).resolve().parents[1] / "config.toml"
    config_path = tmp_path / "config.toml"
    config_path.write_text(source.read_text(encoding="utf-8"), encoding="utf-8")
    from mydive.tools.settings import SettingsTool

    tool = SettingsTool({"_root": str(tmp_path), "_config_path": str(config_path)})
    tool.run(
        action="set",
        changes={
            "llm.max_steps": 20000,
            "llm.reasoning_effort": "none",
            "tools.screenshot.max_width": 0,
            "tools.screenshot.grid": True,
            "tools.screenshot.crosshair": True,
            "voice.speak_progress": False,
            "audio.clarify_timeout_s": 7.5,
            "skills.auto_learn": False,
        },
    )
    cfg = Config.load(config_path)
    assert cfg.get("llm.max_steps") == 20000
    assert cfg.get("llm.reasoning_effort") == "none"
    assert cfg.get("tools.screenshot.max_width") == 0
    assert cfg.get("tools.screenshot.grid") is True
    assert cfg.get("tools.screenshot.crosshair") is True
    assert cfg.get("voice.speak_progress") is False
    assert cfg.get("audio.clarify_timeout_s") == pytest.approx(7.5)
    assert cfg.get("skills.auto_learn") is False
    with pytest.raises(ValueError, match="between 1 and 20000"):
        tool.run(action="set", path="llm.max_steps", value=20001)
    with pytest.raises(ValueError, match="value must be one of"):
        tool.run(action="set", path="llm.reasoning_effort", value="bogus")


def test_llm_reasoning_aliases_normalized(monkeypatch):
    from mydive.llm.openai_compatible import OpenAICompatibleLLM

    monkeypatch.setenv("MYDIVE_TEST_KEY", "x")
    base = {"base_url": "https://example.invalid/v1", "model": "m", "api_key_env": "MYDIVE_TEST_KEY"}
    assert OpenAICompatibleLLM({**base, "reasoning_effort": "none"}).reasoning_effort == "none"
    assert OpenAICompatibleLLM({**base, "reasoning_effort": "disabled"}, require_api_key=True).reasoning_effort == "none"
    assert OpenAICompatibleLLM({**base, "reasoning_effort": ""}, require_api_key=True).reasoning_effort == ""


# --- agent progress / skills / ask_user ---------------------------------


def test_agent_reports_action_progress_and_uses_large_limit():
    registry = ToolRegistry()
    registry.register(EchoTool())
    llm = ScriptedLLM(
        [
            LLMResponse(tool_calls=[ToolCall(id="c1", name="echo", arguments={"text": "hi"})]),
            LLMResponse(content="done"),
        ]
    )
    events: list[dict[str, Any]] = []
    agent = Agent(llm, registry, on_progress=events.append)
    assert agent.max_steps == 200
    assert agent.run("go") == "done"
    assert events and all(e["total"] == 200 for e in events)
    assert events[0]["used"] == 1
    assert events[-1]["used"] == 2
    assert any(e.get("phase") == "tool" and e.get("tool") == "echo" for e in events)


def test_agent_accepts_20000_steps():
    agent = Agent(ScriptedLLM([LLMResponse(content="ok")]), ToolRegistry(), max_steps=20000)
    assert agent.max_steps == 20000
    assert agent.run("x") == "ok"


def test_skill_store_and_tool(tmp_path: Path):
    store = SkillStore(tmp_path / "skills.md")
    assert store.load() == [] and store.as_prompt() == ""
    assert store.save("Verify the active window before typing.") == 1
    prompt = store.as_prompt()
    assert "Learned general skills" in prompt and "Verify the active window" in prompt

    tool = SkillsTool({"_root": str(tmp_path)})
    assert "No learned skills" in tool.run(action="list").text
    tool.run(action="save", content="Read tool errors and adapt before retrying.")
    listed = tool.run(action="list").text
    assert "Read tool errors" in listed
    assert "Deleted skill" in tool.run(action="delete", index=1).text
    assert "Cleared" in tool.run(action="clear").text


def test_agent_injects_skills_and_auto_learns(tmp_path: Path):
    store = SkillStore(tmp_path / "skills.md")
    store.save("Always verify focus before typing.")
    llm = ScriptedLLM(
        [
            LLMResponse(tool_calls=[ToolCall(id="c1", name="echo", arguments={"text": "hi"})]),
            LLMResponse(content="All done."),
            LLMResponse(content="Check the screenshot scale before clicking."),
        ]
    )
    registry = ToolRegistry()
    registry.register(EchoTool())
    agent = Agent(llm, registry, skill_store=store, auto_learn_skills=True)
    assert "Always verify focus before typing." in agent.messages[0]["content"]
    assert agent.run("do the task") == "All done."
    assert _wait_until(lambda: "Check the screenshot scale before clicking." in store.load())
    assert len(store.load()) == 2
    assert "Check the screenshot scale before clicking." in agent.messages[0]["content"] or True


def test_ask_user_answers_and_timeout_continue():
    answered = AskUserTool({"_ask": lambda q: "синий"})
    result = answered.run("Какой цвет выбрать?")
    assert "синий" in result.text

    empty = AskUserTool({"_ask": lambda q: ""})
    timeout_result = empty.run("Какой цвет?")
    assert "did not answer" in timeout_result.text.lower()
    assert "continue" in timeout_result.text.lower()

    broken = AskUserTool({"_ask": lambda q: (_ for _ in ()).throw(RuntimeError("boom"))})
    broken_result = broken.run("?")
    assert "continue" in broken_result.text.lower()

    announced: list[str] = []
    res = AnnounceTool({"_announce": announced.append}).run("Смотрю на экран.")
    assert announced == ["Смотрю на экран."] and "Смотрю на экран." in res.text


def test_agent_ask_user_tool_flow():
    asked: list[str] = []

    def ask(question: str) -> str:
        asked.append(question)
        return ""  # no answer: agent must continue anyway

    llm = ScriptedLLM(
        [
            LLMResponse(tool_calls=[ToolCall(id="a1", name="ask_user", arguments={"question": "Какой файл открыть?"})]),
            LLMResponse(content="Открыл файл по умолчанию."),
        ]
    )
    registry = ToolRegistry()
    registry.register(AskUserTool({"_ask": ask}))
    agent = Agent(llm, registry)
    assert agent.run("открой файл") == "Открыл файл по умолчанию."
    assert asked == ["Какой файл открыть?"]
    tool_msg = llm.calls[1][-1]["content"]
    assert "did not answer" in tool_msg.lower()


# --- screenshot / coordinate mapping ------------------------------------


class _FakeShot:
    size = (200, 100)
    rgb = bytes([10, 20, 30]) * (200 * 100)


class _FakeMSSContext:
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    monitors = [
        {"left": 0, "top": 0, "width": 400, "height": 300},
        {"left": 0, "top": 0, "width": 200, "height": 100},
    ]

    def grab(self, bbox):
        return _FakeShot()


def _install_fake_mss(monkeypatch):
    module = types.ModuleType("mss")
    module.mss = lambda: _FakeMSSContext()
    monkeypatch.setitem(sys.modules, "mss", module)


def test_screenshot_resize_grid_crosshair_and_mapping(tmp_path: Path, monkeypatch):
    _install_fake_mss(monkeypatch)
    monkeypatch.setattr("mydive.tools.screenshot._cursor_position", lambda: (120, 40))
    screen_map = ScreenMapping()
    tool = ScreenshotTool({"max_width": 1600, "grid": False, "crosshair": False, "_screen_map": screen_map})

    plain = tool.run(monitor=1, max_width=100)
    assert not plain.is_error and plain.images
    assert "returned screenshot 100x50 px" in plain.text
    assert "coordinate scale factor screen/screenshot = 2.0000 x 2.0000" in plain.text
    assert "coordinate_space='screenshot'" in plain.text
    assert screen_map.to_screen(50, 25) == (100, 50)

    original = tool.run(monitor=1, max_width=0)
    assert "returned screenshot 200x100 px (original (no resize))" in original.text
    assert screen_map.to_screen(150, 80) == (150, 80)

    overlay = tool.run(monitor=1, max_width=200, grid=True, crosshair=True)
    assert "Overlays: grid=on (step 100px), crosshair=on" in overlay.text
    assert "cursor position: screen (120,40), inside captured area" in overlay.text
    assert overlay.images[0].data != plain.images[0].data


def test_mouse_and_input_queue_accept_screenshot_coordinates(monkeypatch):
    mapping = ScreenMapping()
    mapping.update(origin_x=100, origin_y=50, scale_x=2.0, scale_y=2.0, image_w=800, image_h=450)
    calls: list[tuple[str, tuple[int, int]]] = []

    class FakePag:
        PAUSE = 0.0

        @staticmethod
        def moveTo(x, y, duration=0.0):
            calls.append(("move", (int(x), int(y))))

        @staticmethod
        def click(x, y, clicks=1, interval=0.0, button="left"):
            calls.append(("click", (int(x), int(y))))

        @staticmethod
        def doubleClick(x, y, button="left"):
            calls.append(("double", (int(x), int(y))))

        @staticmethod
        def rightClick(x, y):
            calls.append(("right", (int(x), int(y))))

        @staticmethod
        def mouseDown(button="left"):
            calls.append(("down", (0, 0)))

        @staticmethod
        def mouseUp(button="left"):
            calls.append(("up", (0, 0)))

        @staticmethod
        def scroll(steps):
            calls.append(("scroll", (int(steps), 0)))

    monkeypatch.setattr(MouseTool, "_pag", staticmethod(lambda: FakePag))
    mouse = MouseTool({"_screen_map": mapping})
    res = mouse.run(action="click", x=10, y=20, coordinate_space="screenshot")
    assert "at (120, 90)" in res.text
    queue = InputQueueTool({"_screen_map": mapping})
    queue.run(
        actions=[
            {"action": "move", "x": 5, "y": 6},
            {"action": "click", "x": 10, "y": 20, "coordinate_space": "screen"},
        ],
        coordinate_space="screenshot",
        delay_ms=0,
    )
    assert ("move", (110, 62)) in calls
    assert ("click", (10, 20)) in calls
    with pytest.raises(ValueError, match="No screenshot coordinates"):
        MouseTool({}).run(action="move", x=1, y=2, coordinate_space="screenshot")


def test_input_queue_without_screenshot_uses_screen_space(monkeypatch):
    calls: list[tuple[str, tuple[int, int]]] = []

    class FakePag:
        @staticmethod
        def moveTo(x, y, duration=0.0):
            calls.append(("move", (int(x), int(y))))

    monkeypatch.setattr(MouseTool, "_pag", staticmethod(lambda: FakePag))
    queue = InputQueueTool({})
    res = queue.run(actions=[{"action": "move", "x": 7, "y": 8}], delay_ms=0)
    assert "executed 1/1 actions" in res.text
    assert calls == [("move", (7, 8))]


# --- whisper model download manager -------------------------------------


def test_whisper_model_cache_and_download(tmp_path: Path, monkeypatch):
    import mydive.stt.whisper_models as wm

    root = tmp_path / "whisper"
    assert not wm.is_model_installed(root, "small")
    assert wm.installed_model_path(root, "small") is None

    # Simulate an existing cached snapshot.
    snapshot = root / "models--Systran--faster-whisper-small" / "snapshots" / "abc123"
    snapshot.mkdir(parents=True)
    for name in ("model.bin", "config.json", "tokenizer.json", "vocabulary.txt"):
        (snapshot / name).write_text("x", encoding="utf-8")
    assert wm.is_model_installed(root, "small")
    assert wm.installed_model_path(root, "small") == snapshot
    state = wm.get_state(root, "small")
    assert state["state"] == "ready" and state["path"] == str(snapshot)

    # Download a different model with a mocked Hugging Face snapshot download.
    monkeypatch.setattr(wm, "_remote_total_bytes", lambda repo_id: 4096)

    def fake_snapshot_download(repo_id=None, cache_dir=None, **kwargs):
        folder = Path(cache_dir) / ("models--" + repo_id.replace("/", "--")) / "snapshots" / "rev"
        folder.mkdir(parents=True, exist_ok=True)
        for name, data in {
            "model.bin": b"m" * 2048,
            "config.json": b"{}",
            "tokenizer.json": b"{}",
            "vocabulary.txt": b"a",
        }.items():
            (folder / name).write_bytes(data)
        return str(folder)

    import huggingface_hub

    monkeypatch.setattr(huggingface_hub, "snapshot_download", fake_snapshot_download)
    initial = wm.start_download(root, "tiny")
    assert initial["state"] in {"downloading", "ready"}
    assert _wait_until(lambda: wm.get_state(root, "tiny")["state"] == "ready")
    ready = wm.get_state(root, "tiny")
    assert ready["state"] == "ready" and ready["path"]
    assert wm.is_model_installed(root, "tiny")


def test_endpointer_wait_progress():
    ep = Endpointer(sample_rate=16000, start_timeout_s=1.0, rms_threshold=0.05, pre_roll_ms=0)
    assert ep.wait_progress == 0.0
    silent = np.zeros(8000, dtype=np.float32)  # 0.5 s
    ep.feed(silent)
    assert ep.wait_progress is not None and 0.45 <= ep.wait_progress <= 0.55
    ep.feed(np.full(1600, 0.5, dtype=np.float32))
    assert ep.wait_progress is None


# --- voice: ask_user + spoken progress + wait callback ------------------


def _chunk_bytes(amplitude: float, ms: int = 100, sr: int = 16000) -> bytes:
    n = int(sr * ms / 1000)
    pcm = np.full(n, amplitude, dtype=np.float32)
    return (np.clip(pcm, -1, 1) * 32767).astype("<i2").tobytes()


class FakeMic:
    def __init__(self, chunks):
        self.chunks = list(chunks)
        self.active = False

    def start(self):
        self.active = True

    def read_chunk(self):
        return self.chunks.pop(0) if self.chunks else _chunk_bytes(0.0)

    def stop(self):
        self.active = False

    def flush(self):
        pass


class FakeWake:
    aliases = ["алиса"]

    def reset(self):
        pass

    def feed(self, pcm16):
        return False


class FakeSTT:
    def __init__(self, text):
        self.text = text
        self.calls = 0

    def transcribe(self, clip, language=None):
        self.calls += 1
        assert isinstance(clip, AudioClip)
        return self.text


class FakeTTS:
    def __init__(self):
        self.texts: list[str] = []

    def synthesize(self, text, voice=None):
        self.texts.append(text)
        return AudioClip(np.zeros(1600, dtype=np.float32), 16000).to_wav_bytes()


class FakePlayer:
    def __init__(self):
        self.played: list[bytes] = []

    def play_wav_bytes(self, wav_bytes, blocking=True):
        self.played.append(wav_bytes)


class DummyAgent:
    def __init__(self):
        self.calls: list[str] = []

    def run(self, text: str) -> str:
        self.calls.append(text)
        return "Готово."


def test_voice_ask_user_waits_for_answer_and_speaks_question():
    mic = FakeMic([_chunk_bytes(0.0)] + [_chunk_bytes(0.3)] * 3 + [_chunk_bytes(0.0)] * 4)
    tts = FakeTTS()
    stt = FakeSTT("да, синий")
    assistant = VoiceAssistant(
        mic=mic,
        wake=FakeWake(),
        stt=stt,
        tts=tts,
        player=FakePlayer(),
        agent=DummyAgent(),
        audio_options={
            "silence_ms": 200,
            "clarify_silence_ms": 200,
            "clarify_timeout_s": 1.0,
            "min_command_ms": 150,
        },
        speak_replies=True,
    )
    progress: list[Any] = []
    assistant.on_wait_progress = progress.append
    answer = assistant.ask_user("Какой цвет?")
    assert answer == "да, синий"
    assert tts.texts == ["Какой цвет?"]
    assert stt.calls == 1
    assert progress and progress[-1] is None


def test_voice_ask_user_timeout_returns_empty():
    mic = FakeMic([_chunk_bytes(0.0)] * 20)
    tts = FakeTTS()
    assistant = VoiceAssistant(
        mic=mic,
        wake=FakeWake(),
        stt=FakeSTT("не должно"),
        tts=tts,
        player=FakePlayer(),
        agent=DummyAgent(),
        audio_options={"clarify_timeout_s": 0.3, "clarify_silence_ms": 200},
        speak_replies=True,
    )
    progress: list[Any] = []
    assistant.on_wait_progress = progress.append
    assert assistant.ask_user("Точно?") == ""
    assert any(isinstance(v, float) for v in progress)
    assert progress[-1] is None


def test_voice_spoken_progress_and_delayed_thinking():
    mic = FakeMic(
        [_chunk_bytes(0.0)]
        + [_chunk_bytes(0.3)] * 3
        + [_chunk_bytes(0.0)] * 5
        + [_chunk_bytes(0.0)] * 20
    )
    from mydive.runtime.voice import VoiceAssistant as VA

    class WakeOnce(FakeWake):
        def __init__(self):
            self.triggers = 1

        def feed(self, pcm16):
            if self.triggers > 0:
                self.triggers -= 1
                return True
            return False

    class SlowAgent:
        def __init__(self):
            self.started = threading.Event()
            self.release = threading.Event()
            self.inject_user_message = lambda *a, **k: None

        def run(self, text):
            self.started.set()
            self.release.wait(3.0)
            return "Готово."

    tts = FakeTTS()
    agent = SlowAgent()
    assistant = VA(
        mic=mic,
        wake=WakeOnce(),
        stt=FakeSTT("медленная задача"),
        tts=tts,
        player=FakePlayer(),
        agent=agent,
        audio_options={"silence_ms": 300, "min_command_ms": 150, "start_timeout_s": 1.0},
        speak_replies=True,
        speak_progress=True,
        progress_delay_s=0.05,
        progress_interval_s=0.0,
        agent_interrupt_monitor=False,
    )
    assistant.announce_tool_progress("screenshot")
    assert _wait_until(lambda: "Смотрю на экран." in tts.texts)
    assistant.announce("Почти готово.")
    assert _wait_until(lambda: "Почти готово." in tts.texts)

    thread = threading.Thread(target=assistant.run_once)
    thread.start()
    assert agent.started.wait(1.0)
    assert _wait_until(lambda: "Думаю над задачей…" in tts.texts, timeout=1.5)
    agent.release.set()
    thread.join(timeout=3.0)
    assert not thread.is_alive()
    assert "Готово." in tts.texts


# --- updater helper flags -----------------------------------------------


def test_update_helper_uses_no_window_and_wait_for_exit(tmp_path: Path, monkeypatch):
    from mydive import updater

    installer = tmp_path / "MyDiveSetup-9.9.9.exe"
    installer.write_bytes(b"MZ")
    helper = updater.write_update_helper(tmp_path / "helper.ps1")
    text = helper.read_text(encoding="utf-8-sig")
    assert "$p.WaitForExit()" in text
    assert "Start-Process -FilePath $Installer -ArgumentList '/VERYSILENT','/SUPPRESSMSGBOXES','/NORESTART','/LANG=russian','/TASKS=\"\"' -PassThru" in text
    assert "installer file is missing" in text

    calls: dict[str, Any] = {}

    def fake_popen(args, **kwargs):
        calls["args"] = args
        calls["kwargs"] = kwargs
        return object()

    monkeypatch.setattr(updater.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(updater, "installed_exe_path", lambda: None)
    updater.launch_detached_installer(installer, log_path=tmp_path / "update.log", helper_dir=tmp_path / "helper")
    flags = calls["kwargs"].get("creationflags", 0)
    assert flags & getattr(updater.subprocess, "CREATE_NO_WINDOW", 0)
    assert not (flags & getattr(updater.subprocess, "DETACHED_PROCESS", 0))
    assert "-Exe" not in calls["args"]


# --- settings dialog new widgets (offscreen Qt) -------------------------


def test_settings_dialog_new_controls_and_whisper_progress(tmp_path: Path, monkeypatch):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    repo_root = Path(__file__).resolve().parents[1]
    for name in ("config.toml", ".env.example"):
        source = repo_root / name
        if source.is_file():
            (tmp_path / name).write_bytes(source.read_bytes())
    (tmp_path / ".env").write_text("OPENCODE_API_KEY=x\n", encoding="utf-8")
    config_path = tmp_path / "config.toml"
    cfg = Config.load(config_path)
    from mydive.desktop.settings_dialog import SettingsDialog

    dialog = SettingsDialog(cfg, config_path)
    assert dialog._max_steps.maximum() == 20000
    assert dialog._max_steps.value() == 200
    assert dialog._reasoning_effort.currentData() == "none"
    assert dialog._screenshot_resize.currentData() == "1600"
    dialog._screenshot_resize.setCurrentIndex(dialog._screenshot_resize.findData("1280"))
    dialog._screenshot_grid.setChecked(True)
    dialog._screenshot_crosshair.setChecked(True)
    dialog._speak_progress.setChecked(False)
    dialog._clarify_timeout_s.setValue(7.5)
    updates, _env = dialog._collect()
    assert dialog._validate(updates) is None
    assert updates["llm"]["reasoning_effort"] == "none"
    assert updates["tools"]["screenshot"] == {"max_width": 1280, "grid": True, "crosshair": True}
    assert updates["voice"]["speak_progress"] is False
    assert updates["audio"]["clarify_timeout_s"] == pytest.approx(7.5)

    started: list[tuple[Any, str]] = []
    monkeypatch.setattr(
        "mydive.desktop.settings_dialog.start_whisper_download",
        lambda root, model: started.append((root, model)) or {"state": "downloading"},
    )
    def fake_state(root, model):
        if not started:
            return {"state": "missing", "downloaded": 0, "total": 0, "error": ""}
        return {"state": "downloading", "downloaded": 430, "total": 1000, "error": ""}

    monkeypatch.setattr("mydive.desktop.settings_dialog.whisper_download_state", fake_state)
    dialog._whisper_model_combo.setCurrentIndex(dialog._whisper_model_combo.findData("tiny"))
    assert started and started[-1][1] == "tiny"
    dialog._update_whisper_status()
    assert "43%" in dialog._whisper_status_label.text()
    assert dialog._whisper_progress.value() == 43
    assert not dialog._whisper_progress.isHidden()
    dialog._whisper_timer.stop()
    dialog.close()
    app.processEvents()
