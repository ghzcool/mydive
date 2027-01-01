"""Tests for v0.1.9 features: progress, ask_user, skills, screenshot overlays, Whisper downloads."""

from __future__ import annotations

import json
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
from mydive.tools.screenshot import ScreenshotTool, choose_grid_step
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
    assert cfg.get("llm.reasoning_effort") == "high"
    assert cfg.get("llm.context_window_tokens") == 250000
    assert cfg.get("llm.compact_at_ratio") == pytest.approx(0.9)
    assert cfg.get("automation.compact_at_ratio") == pytest.approx(0.9)
    assert cfg.get("images.enabled") is False
    assert cfg.get("audio.silence_ms") == 2000
    assert cfg.get("stt.local_whisper.model") == "small"
    assert cfg.get("stt.tinyasr.model") == "en-ru-uk"
    assert cfg.get("stt.tinyasr.language") == "ru"
    assert cfg.get("audio.clarify_timeout_s") == 10
    assert cfg.get("voice.speak_progress") is True
    assert cfg.get("skills.auto_learn") is True
    assert cfg.get("tools.screenshot.max_width") == 1600
    assert cfg.get("tools.screenshot.grid_step") == 0
    assert cfg.get("tools.screenshot.label_font_px") == 12
    assert cfg.get("tools.view_image.max_width") == 1600
    assert cfg.get("tools.view_image.max_height") == 1600
    assert cfg.get("tools.view_image.jpeg_quality") == 85
    assert cfg.get("tools.screenshot.grid") is True
    assert cfg.get("desktop.indicator_ready_delay_ms") == 1800
    assert cfg.get("desktop.indicator_enabled") is True
    assert cfg.get("desktop.indicator_auto_hide") is True
    assert cfg.get("tools.browser.headless") is True
    assert cfg.get("tools.browser.bridge_port") == 39217
    assert cfg.get("wake.vosk.control_words") is None
    manifest = root / "chrome-extension" / "manifest.json"
    assert manifest.is_file()
    manifest_data = __import__("json").loads(manifest.read_text(encoding="utf-8"))
    assert manifest_data["name"] == "MyDive Browser Bridge"
    assert "debugger" in manifest_data["permissions"] and "tabs" in manifest_data["permissions"]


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
            "tools.screenshot.grid_step": 150,
            "tools.screenshot.label_font_px": 16,
            "voice.speak_progress": False,
            "audio.clarify_timeout_s": 7.5,
            "audio.input_device": "USB Mic",
            "skills.auto_learn": False,
        },
    )
    cfg = Config.load(config_path)
    assert cfg.get("llm.max_steps") == 20000
    assert cfg.get("llm.reasoning_effort") == "none"
    assert cfg.get("tools.screenshot.max_width") == 0
    assert cfg.get("tools.screenshot.grid") is True
    assert cfg.get("tools.screenshot.crosshair") is True
    assert cfg.get("tools.screenshot.grid_step") == 150
    assert cfg.get("tools.screenshot.label_font_px") == 16
    assert cfg.get("voice.speak_progress") is False
    assert cfg.get("audio.clarify_timeout_s") == pytest.approx(7.5)
    assert cfg.get("audio.input_device") == "USB Mic"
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
    from mydive.memory import parse_skill_entry

    store = SkillStore(tmp_path / "skills.md")
    store.save("Always verify focus before typing.")
    learned = "Use block anchor and auto_height together when positioning blocks to avoid manual resize corrections."
    learned_name = "Anchor overlay blocks with auto_height"
    llm = ScriptedLLM(
        [
            LLMResponse(tool_calls=[ToolCall(id="c1", name="echo", arguments={"text": "hi"})]),
            LLMResponse(content="All done."),
            LLMResponse(content=json.dumps({"name": learned_name, "content": learned})),
        ]
    )
    registry = ToolRegistry()
    registry.register(EchoTool())
    agent = Agent(llm, registry, skill_store=store, auto_learn_skills=True)
    assert "Always verify focus before typing." in agent.messages[0]["content"]
    assert agent.run("do the task") == "All done."
    assert _wait_until(lambda: len(store.load()) == 2)
    entries = store.load()
    assert any(parse_skill_entry(item) == (learned_name, learned) for item in entries)
    assert f"**{learned_name}**" in store.as_prompt() and learned in store.as_prompt()
    extraction_prompt = str(llm.calls[-1][0].get("content") or "")
    assert "generalize" in extraction_prompt.lower()
    assert "action" in extraction_prompt.lower() and "user" in extraction_prompt.lower()
    assert "name" in extraction_prompt.lower() and "what the skill is for" in extraction_prompt.lower()


def test_skill_names_describe_purpose_in_store_prompt_and_tool(tmp_path: Path):
    from mydive.memory import parse_skill_entry, validate_skill_name

    store = SkillStore(tmp_path / "skills.md")
    content = "Use block anchor and auto_height together when positioning blocks to avoid manual resize corrections."
    name = "Anchor overlay blocks with auto_height"
    store.save(content, name=name)
    stored = store.load()
    assert stored == [f"[{name}] {content}"]
    assert parse_skill_entry(stored[0]) == (name, content)
    prompt = store.as_prompt()
    assert f"- **{name}** — {content}" in prompt

    with pytest.raises(ValueError, match="placeholder"):
        store.save(content, name="skill")
    with pytest.raises(ValueError, match="brackets"):
        validate_skill_name("bad [name]")
    long_name = " ".join(["descriptive"] * 12)
    assert len(validate_skill_name(long_name)) <= 80

    tool = SkillsTool({"_root": str(tmp_path), "path": "skills.md"})
    tool_name = "Batch independent file reads in one call"
    tool.run(action="save", name=tool_name, content="Use batch_files for several related reads instead of repeated single reads.")
    listed = tool.run(action="list").text
    assert tool_name in listed and "batch_files" in listed
    replaced = tool.run(
        action="replace",
        content="batch_files",
        new_content="Use batch_files to read several related files in one call and reduce round trips.",
    ).text
    assert "Replaced" in replaced
    renamed = tool.run(
        action="replace",
        content="round trips",
        name="Batch related file operations",
        new_content="Use batch_files to read several related files in one call and reduce round trips.",
    ).text
    assert "Batch related file operations" in renamed
    assert "name" in json.dumps(tool.schema(), ensure_ascii=False)


def test_skill_quality_guard_rejects_junk_obvious_and_overly_narrow(tmp_path: Path):
    from mydive.memory import is_low_value_skill

    store = SkillStore(tmp_path / "skills.md")
    rejected = [
        "Be careful and verify the result.",
        "Read the file before editing.",
        "Only for image blocks: position with anchor=middle in one action.",
        "Position image blocks with anchor=middle in one action.",
        "Эта конкретная картинка ставится по центру блока.",
        "новый навык",
    ]
    for text in rejected:
        assert is_low_value_skill(text) is True, text
        with pytest.raises(ValueError, match="rejected"):
            store.save(text)
    assert store.load() == []
    general = "Use block anchor and auto_height together when positioning blocks to avoid manual resize corrections."
    assert is_low_value_skill(general) is False
    store.save(general)
    assert store.load() == [general]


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


def test_screenshot_grid_auto_step_screen_labels_negative_origin_and_crosshair(tmp_path: Path, monkeypatch):
    from PIL import Image

    from mydive.tools.screenshot import _draw_overlays

    # Auto step keeps grid lines about 40-60 image px apart.
    assert choose_grid_step(2.5, 2.5, 0) == 100  # 0.4x image: 100 screen px -> 40 image px
    assert choose_grid_step(4.0, 4.0, 0) == 200  # 0.25x image: 200 screen px -> 50 image px
    assert choose_grid_step(2.0, 2.0, 0) == 100
    assert choose_grid_step(2.5, 2.5, 150) == 150

    _install_fake_mss(monkeypatch)
    monkeypatch.setattr("mydive.tools.screenshot._cursor_position", lambda: (120, 40))
    tool = ScreenshotTool({"max_width": 1600, "grid": False, "crosshair": False})

    plain = tool.run(monitor=1, max_width=100)
    assert not plain.is_error and plain.images
    assert "returned screenshot 100x50 px" in plain.text
    assert "coordinate scale factor screen/screenshot = 2.0000 x 2.0000" in plain.text
    assert "Grid OFF" in plain.text and "no coordinate_space" in plain.text

    original = tool.run(monitor=1, max_width=0)
    assert "returned screenshot 200x100 px (original (no resize))" in original.text

    overlay = tool.run(monitor=1, max_width=100, grid=True, crosshair=True)
    assert "Overlays: grid=on (step 100px), crosshair=on" in overlay.text
    assert "grid labeled in screen pixels" in overlay.text
    assert "scale=2.0000x2.0000" in overlay.text and "origin=(0,0)" in overlay.text
    assert "no recalc" in overlay.text
    assert "cursor position: screen (120,40), inside captured area" in overlay.text
    assert overlay.images[0].data != plain.images[0].data

    # Resized screenshot (0.4x) of a monitor with negative screen origin: labels
    # are screen coordinates and include negative values on all four edges.
    base = Image.new("RGB", (100, 50), (15, 25, 35))
    rendered, meta = _draw_overlays(
        base,
        origin_x=-1920,
        origin_y=-100,
        orig_w=250,
        orig_h=125,
        scale_x=2.5,
        scale_y=2.5,
        grid=True,
        crosshair=False,
        cursor=None,
        grid_step=choose_grid_step(2.5, 2.5, 0),
        label_font_px=12,
    )
    assert rendered.size == (100, 50)
    x_values = [entry["screen"] for entry in meta["x_labels"]]
    y_values = [entry["screen"] for entry in meta["y_labels"]]
    assert x_values == [-1900, -1800, -1700]
    assert y_values == [-100, 0]
    assert meta["grid_step"] == 100 and meta["label_font_px"] == 12
    # Grid lines/labels differ from the flat base image.
    assert rendered.tobytes() != base.tobytes()

    # Negative origin via the actual tool response.
    class NegativeMSS(_FakeMSSContext):
        monitors = [
            {"left": -1920, "top": -100, "width": 200, "height": 100},
            {"left": -1920, "top": -100, "width": 200, "height": 100},
        ]

        def grab(self, bbox):
            return _FakeShot()

    monkeypatch.setitem(sys.modules, "mss", types.SimpleNamespace(mss=lambda: NegativeMSS()))
    neg = tool.run(monitor=1, max_width=100, grid=True)
    assert "origin=(-1920,-100)" in neg.text
    assert "grid labeled in screen pixels" in neg.text
    assert "step=100 screen px" in neg.text


def test_mouse_and_input_queue_use_screen_pixels_and_warn_for_legacy_coordinate_space(monkeypatch):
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
    mouse = MouseTool({})
    res = mouse.run(action="click", x=10, y=20)
    assert "at (10, 20) [screen]" in res.text
    assert "Deprecation" not in res.text
    assert "coordinate_space" not in mouse.schema()["function"]["parameters"]["properties"]
    # Removed coordinate_space is ignored predictably with a deprecation warning.
    legacy = mouse.run(action="click", x=10, y=20, coordinate_space="screenshot")
    assert "Deprecation warning" in legacy.text and "always screen pixels" in legacy.text
    assert ("click", (10, 20)) in calls

    queue = InputQueueTool({})
    assert "coordinate_space" not in queue.schema()["function"]["parameters"]["properties"]
    qres = queue.run(
        actions=[
            {"action": "move", "x": 5, "y": 6, "coordinate_space": "screen"},
            {"action": "click", "x": 10, "y": 20},
        ],
        delay_ms=0,
    )
    assert "executed 2/2 actions" in qres.text
    assert ("move", (5, 6)) in calls and ("click", (10, 20)) in calls
    qlegacy = queue.run(
        actions=[{"action": "move", "x": 7, "y": 8}],
        coordinate_space="screenshot",
        delay_ms=0,
    )
    assert "Deprecation warning" in qlegacy.text
    assert ("move", (7, 8)) in calls
    qlegacy_item = queue.run(
        actions=[{"action": "move", "x": 9, "y": 10, "coordinate_space": "screenshot"}],
        delay_ms=0,
    )
    assert "Deprecation warning" in qlegacy_item.text
    assert ("move", (9, 10)) in calls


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
    assert "$p.WaitForExit(1800000)" in text
    assert "installer did not exit within 30 minutes" in text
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
    assert dialog._reasoning_effort.currentData() == "high"
    assert dialog._context_window.value() == 250000
    assert dialog._compact_ratio.value() == 90
    assert dialog._images_enabled.isChecked() is False
    assert dialog._silence_ms.value() == 2000
    assert dialog._screenshot_resize.currentData() == "1600"
    dialog._screenshot_resize.setCurrentIndex(dialog._screenshot_resize.findData("1280"))
    dialog._screenshot_grid.setChecked(True)
    dialog._screenshot_crosshair.setChecked(True)
    dialog._speak_progress.setChecked(False)
    dialog._clarify_timeout_s.setValue(7.5)
    updates, _env = dialog._collect()
    assert dialog._validate(updates) is None
    assert updates["llm"]["reasoning_effort"] == "high"
    assert updates["tools"]["screenshot"] == {
        "max_width": 1280,
        "grid": True,
        "crosshair": True,
        "grid_step": 0,
        "label_font_px": 12,
    }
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


# --- v0.1.10 fixes: voice reliability, stop button, context actions, browser modes ---


def test_voice_monitor_requires_wake_phrase_before_stop():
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
            return LLMResponse(content="Готово.")

    class WakeOnly(FakeWake):
        def __init__(self):
            self.triggers = 1

        def reset(self):
            pass

        def feed(self, pcm16):
            if self.triggers > 0:
                self.triggers -= 1
                return True
            return False

        def feed_control(self, pcm16):
            raise AssertionError("standalone control words must not be used without the wake phrase")

    class TimedMic(FakeMic):
        def read_chunk(self):
            time.sleep(0.01)
            return super().read_chunk()

    slow = SlowTool()
    registry = ToolRegistry()
    registry.register(slow)
    llm = TwoLLM()
    speech = _chunk_bytes(0.3)
    zero = _chunk_bytes(0.0)
    chunks = [zero] + [speech] * 4 + [zero] * 4 + [zero] * 100
    assistant = VoiceAssistant(
        mic=TimedMic(chunks),
        wake=WakeOnly(),
        stt=FakeSTT("запусти задачу"),
        tts=FakeTTS(),
        player=FakePlayer(),
        agent=Agent(llm, registry),
        audio_options={"silence_ms": 400, "min_command_ms": 200, "start_timeout_s": 1},
        agent_interrupt_monitor=True,
    )
    outcome: dict[str, Any] = {}

    def run() -> None:
        outcome["result"] = assistant.run_once()

    thread = threading.Thread(target=run)
    thread.start()
    assert slow.started.wait(1.5)
    time.sleep(0.15)
    assert slow.cancelled is False  # a lone "стоп" without wake phrase must not cancel
    slow.release.set()
    thread.join(timeout=3.0)
    assert not thread.is_alive()
    assert outcome.get("result") is True
    assert llm.calls == 2
    assistant.close()


def test_voice_read_chunk_reopens_microphone_after_error_and_stop_interrupts_ask_user():
    class FlakyMic(FakeMic):
        def __init__(self, chunks):
            super().__init__(chunks)
            self.start_calls = 0
            self.stop_calls = 0
            self.fail_next = True

        def start(self):
            self.start_calls += 1
            super().start()

        def stop(self):
            self.stop_calls += 1
            super().stop()

        def read_chunk(self):
            if self.fail_next:
                self.fail_next = False
                raise RuntimeError("PortAudio stream broken")
            return super().read_chunk()

    mic = FlakyMic([_chunk_bytes(0.0)] * 100)
    tts = FakeTTS()
    assistant = VoiceAssistant(
        mic=mic,
        wake=FakeWake(),
        stt=FakeSTT("x"),
        tts=tts,
        player=FakePlayer(),
        agent=DummyAgent(),
        audio_options={"clarify_timeout_s": 5.0, "clarify_silence_ms": 200},
        speak_replies=True,
    )
    assistant._open_mic()
    chunk = assistant._read_chunk()
    assert isinstance(chunk, bytes)
    assert mic.start_calls >= 2 and mic.stop_calls >= 1

    outcome: dict[str, Any] = {}

    def ask() -> None:
        t0 = time.time()
        outcome["answer"] = assistant.ask_user("Какой вариант?")
        outcome["elapsed"] = time.time() - t0

    assistant._stop_task_event.clear()
    thread = threading.Thread(target=ask)
    thread.start()
    assert _wait_until(lambda: "Какой вариант?" in tts.texts)
    time.sleep(0.05)
    assistant.request_cancel()
    thread.join(timeout=1.5)
    assert not thread.is_alive()
    assert outcome.get("answer") == ""
    assert outcome.get("elapsed", 9) < 1.0


def test_voice_stop_button_cancels_current_task_and_speaking():
    class BlockingAgent:
        def __init__(self):
            self.cancelled = False
            self.started = threading.Event()
            self.release = threading.Event()

        def run(self, text):
            self.started.set()
            self.release.wait(timeout=2.0)
            raise TaskCancelled()

        def request_cancel(self):
            self.cancelled = True
            self.release.set()

        def inject_user_message(self, *a, **k):
            pass

    from mydive.agent import TaskCancelled  # local import used by run

    class SlowAgent(BlockingAgent):
        def run(self, text):
            self.started.set()
            while not self.cancelled:
                time.sleep(0.01)
            raise TaskCancelled()

    agent = SlowAgent()
    speech = _chunk_bytes(0.3)
    zero = _chunk_bytes(0.0)
    mic = FakeMic([zero] + [speech] * 4 + [zero] * 4 + [zero] * 200)
    wake = FakeWake()
    wake.triggers = 1

    class WakeOnce(FakeWake):
        def __init__(self):
            self.triggers = 1

        def feed(self, pcm16):
            if self.triggers > 0:
                self.triggers -= 1
                return True
            return False

    assistant = VoiceAssistant(
        mic=mic,
        wake=WakeOnce(),
        stt=FakeSTT("долгая задача"),
        tts=FakeTTS(),
        player=FakePlayer(),
        agent=agent,
        audio_options={"silence_ms": 400, "min_command_ms": 200, "start_timeout_s": 1},
        agent_interrupt_monitor=True,
    )
    thread = threading.Thread(target=assistant.run_once)
    thread.start()
    assert agent.started.wait(1.5)
    assistant.request_cancel()
    thread.join(timeout=2.5)
    assert not thread.is_alive()
    assert agent.cancelled is True
    assistant.close()


def test_log_window_context_buttons_and_settings_without_console(tmp_path: Path):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    from mydive.desktop.activity import ActivityLog, LogWindow

    window = LogWindow(ActivityLog(tmp_path / "activity.log"))
    events: list[str] = []
    window.clear_context_requested.connect(lambda: events.append("clear"))
    window.compact_context_requested.connect(lambda: events.append("compact"))
    assert "Очистить контекст" in window._clear_context_button.text()
    assert "Сжать контекст" in window._compact_context_button.text()
    window._clear_context_button.click()
    window._compact_context_button.click()
    assert events == ["clear", "compact"]
    window.close()

    repo_root = Path(__file__).resolve().parents[1]
    for name in ("config.toml", ".env.example"):
        source = repo_root / name
        if source.is_file():
            (tmp_path / name).write_bytes(source.read_bytes())
    (tmp_path / ".env").write_text("OPENCODE_API_KEY=x\n", encoding="utf-8")
    config_path = tmp_path / "config.toml"
    from mydive.desktop.settings_dialog import SettingsDialog

    dialog = SettingsDialog(Config.load(config_path), config_path)
    tab_names = [dialog.tabs.tabText(i) for i in range(dialog.tabs.count())]
    assert "Консоль" not in tab_names
    assert "Автоматизация" not in tab_names
    dialog.close()
    app.processEvents()


def test_indicator_stop_and_log_buttons_and_paint(tmp_path: Path):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6")
    from PySide6.QtCore import QPointF, Qt
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    from mydive.desktop.indicator import IndicatorWindow

    class FakeMouseEvent:
        def __init__(self, pos: QPointF, button=Qt.MouseButton.LeftButton):
            self._pos = pos
            self._button = button
            self.accepted = False

        def button(self):
            return self._button

        def position(self):
            return self._pos

        def globalPosition(self):
            return self._pos

        def accept(self):
            self.accepted = True

    window = IndicatorWindow()
    window.set_state("acting", "browser")
    assert window.actions_badge_rect() is None
    window.set_actions(3, 200)
    assert not window.grab().isNull()
    stops: list[bool] = []
    logs: list[bool] = []
    mutes: list[bool] = []
    window.stop_requested.connect(lambda: stops.append(True))
    window.log_requested.connect(lambda: logs.append(True))
    window.mute_requested.connect(lambda: mutes.append(True))
    assert not hasattr(window, "log_button_rect")
    assert not window.muted()
    mute_event = FakeMouseEvent(window.mute_button_rect().center())
    window.mousePressEvent(mute_event)
    assert mutes == [True] and window._drag_offset is None
    window.set_muted(True)
    assert window.muted() is True
    assert "мьют" in window.toolTip().lower()
    assert not window.grab().isNull()
    window.mouseDoubleClickEvent(mute_event)
    assert window._drag_offset is None
    window.set_muted(False)
    assert window.muted() is False
    assert "левый кружок" in window.toolTip().lower()
    badge = window.actions_badge_rect()
    assert badge is not None
    stop_event = FakeMouseEvent(window.stop_button_rect().center())
    window.mousePressEvent(stop_event)
    badge_event = FakeMouseEvent(badge.center())
    window.mousePressEvent(badge_event)
    assert stops == [True] and logs == [True]
    assert window._drag_offset is None
    window.close()
    app.processEvents()


def test_agent_clear_and_compact_context(tmp_path: Path):
    from mydive.agent import Agent
    from mydive.context import estimate_context_tokens

    session = tmp_path / "session.json"
    llm = ScriptedLLM(
        [
            LLMResponse(content="Первый ответ"),
            LLMResponse(content="- User discussed task A; decision: B"),
        ]
    )
    compactions: list[str] = []
    agent = Agent(llm, ToolRegistry(), session_path=session, on_compaction=compactions.append)
    assert agent.run("первая задача") == "Первый ответ"
    assert len(agent.messages) > 1
    compacted = agent.compact_context()
    assert "Context compacted" in compacted
    assert "User discussed task A" in agent._compacted_summary
    assert any("User discussed task A" in m.get("content", "") for m in agent.messages[:1])
    assert compactions and "Context compacted" in compactions[-1]
    assert session.is_file()

    cleared = agent.clear_context()
    assert "очищен" in cleared.lower()
    assert len(agent.messages) == 1 and agent.messages[0]["role"] == "system"
    assert agent._compacted_summary == ""
    payload = __import__("json").loads(session.read_text(encoding="utf-8"))
    assert payload["messages"] == [] and payload["compacted_summary"] == ""
    assert agent.compact_context().lower().startswith("контекст пуст") or "нечего" in agent.compact_context().lower()


def test_service_cancel_clear_and_compact_actions(tmp_path: Path):
    from mydive.config import Config
    from mydive.desktop.service import AssistantService

    class FakeAgent:
        def __init__(self):
            self.cleared = threading.Event()
            self.compacted = threading.Event()
            self.cancelled = False

        def clear_context(self):
            self.cleared.set()
            return "Контекст сессии очищен."

        def compact_context(self):
            self.compacted.set()
            return "Context compacted: 100 -> 20 tokens"

        def request_cancel(self):
            self.cancelled = True

    class FakeAssistant:
        def __init__(self, kwargs):
            self.agent = FakeAgent()
            self.cancelled = False
            self.should_continue = kwargs["should_continue"]

        def run_once(self):
            while self.should_continue():
                time.sleep(0.01)
            return False

        def request_cancel(self):
            self.cancelled = True
            self.agent.request_cancel()

        def close(self):
            pass

    created: list[FakeAssistant] = []
    messages: list[str] = []
    ready_events: list[bool] = []

    def factory(cfg, **kwargs):
        assistant = FakeAssistant(kwargs)
        created.append(assistant)
        if callable(kwargs.get("on_ready")):
            kwargs["on_ready"]()
        return assistant

    service = AssistantService(
        Config({}, tmp_path),
        on_context_action=messages.append,
        on_ready=lambda: ready_events.append(True),
        assistant_factory=factory,
    )
    service.start()
    try:
        assert _wait_until(lambda: bool(created))
        assert ready_events == [True]
        assert service.request_cancel() is True
        assert created[0].cancelled is True and created[0].agent.cancelled is True
        assert service.clear_context() is True
        assert created[0].agent.cleared.wait(1.0)
        assert service.compact_context() is True
        assert created[0].agent.compacted.wait(1.0)
        assert _wait_until(lambda: any("очищен" in m.lower() for m in messages))
        assert _wait_until(lambda: any("compacted" in m.lower() for m in messages))
    finally:
        service.stop()


def test_microphone_default_follow_and_voice_reopens_on_default_change(monkeypatch):
    from mydive.audio.capture import Microphone
    import mydive.audio.capture as capture_mod

    keys = [(1, "Old Mic", "WASAPI")]
    monkeypatch.setattr(capture_mod, "system_default_input_key", lambda: keys[0])
    mic = Microphone({"input_device": ""})
    mic._using_default = True
    mic._opened_default_key = keys[0]
    mic._last_default_check = 0.0
    assert mic.default_input_changed(min_interval_s=0) is False
    keys[0] = (2, "New USB Mic", "WASAPI")
    assert mic.default_input_changed(min_interval_s=0) is True

    selected = Microphone({"input_device": "New USB Mic"})
    selected._using_default = False
    keys[0] = (3, "Other Mic", "WASAPI")
    assert selected.default_input_changed(min_interval_s=0) is False

    class DefaultChangeMic(FakeMic):
        def __init__(self, chunks):
            super().__init__(chunks)
            self.start_calls = 0
            self.stop_calls = 0
            self.changes = [True, False]

        def start(self):
            self.start_calls += 1
            super().start()

        def stop(self):
            self.stop_calls += 1
            super().stop()

        def default_input_changed(self):
            return self.changes.pop(0) if self.changes else False

    class CountingWake(FakeWake):
        def __init__(self):
            self.reset_calls = 0

        def reset(self):
            self.reset_calls += 1

        def feed(self, pcm16):
            return False

    wake = CountingWake()
    audio_mic = DefaultChangeMic([_chunk_bytes(0.0)] * 5)
    assistant = VoiceAssistant(
        mic=audio_mic,
        wake=wake,
        stt=FakeSTT("x"),
        tts=FakeTTS(),
        player=FakePlayer(),
        agent=DummyAgent(),
        audio_options={},
    )
    assistant._open_mic()
    chunk = assistant._read_chunk()
    assert isinstance(chunk, bytes)
    assert audio_mic.start_calls == 2 and audio_mic.stop_calls == 1
    assert wake.reset_calls >= 1
    assistant.close()


def test_settings_dialog_microphone_selection(tmp_path: Path, monkeypatch):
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
    devices = [
        {"index": 2, "name": "USB Mic", "hostapi": "WASAPI", "channels": 1},
        {"index": 0, "name": "Built-in Mic", "hostapi": "MME", "channels": 2},
    ]
    monkeypatch.setattr("mydive.desktop.settings_dialog.list_input_devices", lambda: devices)
    monkeypatch.setattr(
        "mydive.desktop.settings_dialog.system_default_input_key",
        lambda: (0, "Built-in Mic", "MME"),
    )
    from mydive.desktop.settings_dialog import SettingsDialog

    dialog = SettingsDialog(Config.load(config_path), config_path)
    dialog.select_tab("system")
    system_tab = dialog.tabs.currentWidget().widget()
    dialog.select_tab("voice")
    voice_tab = dialog.tabs.currentWidget().widget()
    assert system_tab.isAncestorOf(dialog._input_device)
    assert not voice_tab.isAncestorOf(dialog._input_device)
    combo = dialog._input_device
    assert combo.itemData(0) == "" and "Системный по умолчанию" in combo.itemText(0)
    assert combo.findData("USB Mic") >= 0
    builtin_index = combo.findData("Built-in Mic")
    assert builtin_index >= 0 and "системный по умолчанию" in combo.itemText(builtin_index).lower()
    combo.setCurrentIndex(combo.findData("USB Mic"))
    updates, _env = dialog._collect()
    assert dialog._validate(updates) is None
    assert updates["audio"]["input_device"] == "USB Mic"
    monkeypatch.setattr(
        "mydive.desktop.settings_dialog.start_whisper_download",
        lambda root, model: {"state": "downloading"},
    )
    dialog.accept()
    assert Config.load(config_path).get("audio.input_device") == "USB Mic"
    dialog._whisper_timer.stop()
    app.processEvents()


def test_voice_on_ready_emitted_once_when_listening_starts():
    class ReadyWake(FakeWake):
        def __init__(self):
            self.triggers = 2

        def reset(self):
            pass

        def feed(self, pcm16):
            if self.triggers > 0:
                self.triggers -= 1
                return True
            return False

    ready: list[bool] = []
    assistant = VoiceAssistant(
        mic=FakeMic([_chunk_bytes(0.0)] * 50),
        wake=ReadyWake(),
        stt=FakeSTT("x"),
        tts=FakeTTS(),
        player=FakePlayer(),
        agent=DummyAgent(),
        audio_options={"start_timeout_s": 0.1, "min_command_ms": 10, "silence_ms": 100},
        on_ready=lambda: ready.append(True),
    )
    assert assistant._listen_command() == ""
    assert ready == [True]
    assert assistant._listen_command() == ""
    assert ready == [True]  # once per assistant start, not on every listen loop
    assistant.close()


def test_desktop_ready_notice_shows_and_auto_hide_waits_for_ready(monkeypatch, tmp_path: Path):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    from mydive.desktop.app import DesktopController
    from mydive.desktop.indicator import IndicatorWindow

    window = IndicatorWindow()
    window.set_state("waiting_wake", "")
    assert not window.grab().isNull()
    window.set_notice("Готов слушать")
    assert window.notice_text() == "Готов слушать"
    assert not window.grab().isNull()
    window.set_state("listening", "")
    assert window.notice_text() == ""

    scheduled: list[tuple[int, Any]] = []
    import mydive.desktop.app as app_mod

    class FakeTimer:
        @staticmethod
        def singleShot(ms, cb):
            scheduled.append((ms, cb))

    monkeypatch.setattr(app_mod, "QTimer", FakeTimer)

    class FakeIndicator:
        def __init__(self):
            self.calls: list[tuple[Any, ...]] = []

        def set_notice(self, text):
            self.calls.append(("notice", text))

        def cancel_fade(self):
            self.calls.append(("cancel_fade",))

        def show_with_fade(self, duration=180):
            self.calls.append(("show", duration))

        def fade_out(self, delay=0, duration=450):
            self.calls.append(("fade_out", delay, duration))

        def hide_now(self):
            self.calls.append(("hide_now",))

    class FakeActivity:
        def __init__(self):
            self.lines: list[str] = []

        def add(self, line):
            self.lines.append(line)

    class FakeController:
        def __init__(self):
            self.activity = FakeActivity()
            self.indicator = FakeIndicator()
            self._indicator_enabled = True
            self._indicator_auto_hide = True
            self._indicator_ready_delay_ms = 1800
            self._indicator_fade_ms = 450
            self._indicator_hide_delay_ms = 1200

        def _clear_ready_notice(self):
            DesktopController._clear_ready_notice(self)

    controller = FakeController()
    # On initial startup placeholder state, auto-hide keeps indicator hidden until ready.
    DesktopController._sync_indicator(controller, "waiting_wake", initial=True)
    assert ("hide_now",) in controller.indicator.calls
    assert not any(call[0] == "show" for call in controller.indicator.calls)

    DesktopController._on_ready_to_listen(controller)
    assert ("notice", "Готов слушать") in controller.indicator.calls
    assert ("show", 180) in controller.indicator.calls
    assert ("fade_out", 1800, 450) in controller.indicator.calls
    assert scheduled and scheduled[-1][0] == 1800 + 450 + 120
    scheduled[-1][1]()
    assert ("notice", "") in controller.indicator.calls
    assert any("ready to listen" in line for line in controller.activity.lines)
    window.close()
    app.processEvents()


def test_indicator_stays_visible_while_child_sessions_active(monkeypatch):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    import mydive.desktop.app as app_mod
    from mydive.desktop.app import DesktopController

    scheduled: list[tuple[int, Any]] = []

    class FakeTimer:
        @staticmethod
        def singleShot(ms, cb):
            scheduled.append((ms, cb))

    monkeypatch.setattr(app_mod, "QTimer", FakeTimer)

    class FakeIndicator:
        def __init__(self):
            self.calls: list[tuple[Any, ...]] = []
            self._state = "waiting_wake"

        def state(self):
            return self._state

        def set_notice(self, text):
            self.calls.append(("notice", text))

        def cancel_fade(self):
            self.calls.append(("cancel_fade",))

        def show_with_fade(self, duration=180):
            self.calls.append(("show", duration))

        def fade_out(self, delay=0, duration=450):
            self.calls.append(("fade_out", delay, duration))

        def hide_now(self):
            self.calls.append(("hide_now",))

        def isVisible(self):
            return True

        def is_fading_out(self):
            return False

    class FakeManager:
        def __init__(self):
            self.active = [{"session_id": "child-1", "state": "running"}]

        def list_active_sessions(self):
            return list(self.active)

    class FakeActivity:
        def __init__(self):
            self.lines: list[str] = []

        def add(self, line):
            self.lines.append(line)

    class FakeController:
        def __init__(self):
            self.activity = FakeActivity()
            self.indicator = FakeIndicator()
            self.child_manager = FakeManager()
            self._indicator_enabled = True
            self._indicator_auto_hide = True
            self._indicator_ready_delay_ms = 1800
            self._indicator_fade_ms = 450
            self._indicator_hide_delay_ms = 1200

        def _clear_ready_notice(self):
            DesktopController._clear_ready_notice(self)

    controller = FakeController()
    DesktopController._sync_indicator(controller, "waiting_wake", initial=False)
    assert ("cancel_fade",) in controller.indicator.calls
    assert ("show", 180) in controller.indicator.calls
    assert not any(call[0] in {"fade_out", "hide_now"} for call in controller.indicator.calls)

    # Ready notice must not schedule auto-hide while a child session is active.
    controller.indicator.calls.clear()
    DesktopController._on_ready_to_listen(controller)
    assert not any(call[0] == "fade_out" for call in controller.indicator.calls)
    assert scheduled and scheduled[-1][0] == 1800

    # Once all child sessions finished, waiting_wake may fade out again.
    controller.indicator.calls.clear()
    controller.child_manager.active.clear()
    DesktopController._sync_indicator(controller, "waiting_wake", initial=False)
    assert ("fade_out", 1200, 450) in controller.indicator.calls
    app.processEvents()


def test_screen_lock_detection_and_voice_ignores_wake_word_when_locked(monkeypatch):
    from mydive.desktop import screen_lock

    monkeypatch.setattr(screen_lock, "_wts_session_locked", lambda: None)
    monkeypatch.setattr(screen_lock, "_input_desktop_name", lambda: "Default")
    assert screen_lock.is_screen_locked() is False
    monkeypatch.setattr(screen_lock, "_input_desktop_name", lambda: "Winlogon")
    assert screen_lock.is_screen_locked() is True
    monkeypatch.setattr(screen_lock, "_input_desktop_name", lambda: None)
    assert screen_lock.is_screen_locked() is True
    # WTS session lock flag catches lock screens where the input desktop still reports Default.
    monkeypatch.setattr(screen_lock, "_input_desktop_name", lambda: "Default")
    monkeypatch.setattr(screen_lock, "_wts_session_locked", lambda: True)
    assert screen_lock.is_screen_locked() is True
    monkeypatch.setattr(screen_lock, "_wts_session_locked", lambda: False)
    assert screen_lock.is_screen_locked() is False
    info = screen_lock.screen_lock_info()
    assert info["locked"] is False and info["desktop"] == "Default" and info["wts_locked"] is False

    state = {"locked": True}
    feeds = {"count": 0}

    class CountingWake(FakeWake):
        def reset(self):
            pass

        def feed(self, pcm16):
            feeds["count"] += 1
            return True

    assistant = VoiceAssistant(
        mic=FakeMic([_chunk_bytes(0.0)]),
        wake=CountingWake(),
        stt=FakeSTT(""),
        tts=FakeTTS(),
        player=FakePlayer(),
        agent=DummyAgent(),
        audio_options={"start_timeout_s": 0.05, "min_command_ms": 10, "silence_ms": 50},
        is_locked=lambda: state["locked"],
        screen_lock_check_interval_s=0.0,
    )
    checks: list[bool] = []
    original_lock_check = assistant._is_screen_locked

    def spy_lock_check(force: bool = False) -> bool:
        checks.append(bool(force))
        return original_lock_check(force=force)

    monkeypatch.setattr(assistant, "_is_screen_locked", spy_lock_check)
    outcome: dict[str, Any] = {}
    thread = threading.Thread(target=lambda: outcome.setdefault("text", assistant._listen_command()))
    thread.start()
    time.sleep(0.08)
    assert thread.is_alive()
    assert feeds["count"] == 0  # wake word is not fed/recognized while screen is locked
    state["locked"] = False
    thread.join(timeout=2.0)
    assert not thread.is_alive()
    assert feeds["count"] >= 1
    assert True in checks  # wake detection re-checks the lock state with force=True
    assert outcome.get("text") == ""
    assistant.close()


def test_voice_mute_toggle_ignores_wake_word_and_keeps_text_commands():
    from mydive.llm.base import LLMClient, LLMResponse
    from mydive.runtime.voice import TEXT_COMMAND_MARK

    state = {"feeds": 0}

    class CountingWake(FakeWake):
        def feed(self, pcm16):
            state["feeds"] += 1
            return True

    class TextLLM(LLMClient):
        def __init__(self):
            self.prompts: list[str] = []

        def complete(self, messages, tools=None, session_id=None):
            self.prompts.append(str(messages[-1].get("content") or ""))
            return LLMResponse(content="Ответ.")

    llm = TextLLM()
    agent = DummyAgent()
    assistant = VoiceAssistant(
        mic=FakeMic([_chunk_bytes(0.0)]),
        wake=CountingWake(),
        stt=FakeSTT(""),
        tts=FakeTTS(),
        player=FakePlayer(),
        agent=agent,
        audio_options={"start_timeout_s": 0.05, "min_command_ms": 10, "silence_ms": 50},
    )
    assert assistant.is_muted() is False
    assistant.set_muted(True)
    assert assistant.is_muted() is True
    feeds_before = state["feeds"]
    outcome: dict[str, Any] = {}
    thread = threading.Thread(target=lambda: outcome.setdefault("text", assistant._listen_command()))
    thread.start()
    time.sleep(0.1)
    assert thread.is_alive()
    assert state["feeds"] == feeds_before  # muted: wake word is never fed/recognized
    assistant.enqueue_text_command("команда текстом")
    thread.join(timeout=2.0)
    assert not thread.is_alive()
    assert outcome.get("text") == TEXT_COMMAND_MARK + "команда текстом"
    assistant.set_muted(False)
    assert assistant.is_muted() is False
    thread2 = threading.Thread(target=lambda: outcome.setdefault("text2", assistant._listen_command()))
    thread2.start()
    thread2.join(timeout=2.0)
    assert not thread2.is_alive()
    assert state["feeds"] >= feeds_before + 1
    assistant.close()


def test_muted_indicator_stays_visible_with_auto_hide_and_fade_deadline_not_restarted(monkeypatch):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    QApplication.instance() or QApplication([])
    from mydive.desktop.app import DesktopController

    calls: list[tuple[Any, ...]] = []

    class FakeIndicator:
        def __init__(self):
            self._visible = True
            self._fading = False
            self._ratio = 0.85

        def isVisible(self):
            return self._visible

        def is_fading_out(self):
            return self._fading

        def windowOpacity(self):
            return self._ratio

        def opacity_level(self):
            return self._ratio

        def cancel_fade(self):
            self._fading = False
            calls.append(("cancel_fade",))

        def show_with_fade(self, duration=180):
            self._visible = True
            self._fading = False
            calls.append(("show", duration))

        def fade_out(self, delay=0, duration=450):
            self._fading = True
            calls.append(("fade_out", delay, duration))

        def hide_now(self):
            self._visible = False
            self._fading = False
            calls.append(("hide_now",))

    controller = types.SimpleNamespace(
        activity=types.SimpleNamespace(add=lambda line: None),
        indicator=FakeIndicator(),
        child_manager=types.SimpleNamespace(list_active_sessions=lambda: []),
        _indicator_enabled=True,
        _indicator_auto_hide=True,
        _indicator_hide_delay_ms=1200,
        _indicator_fade_ms=450,
        _muted=True,
    )
    # Mute keeps the indicator visible (no auto-hide fade); if it was hidden it
    # is shown again and never faded out.
    calls.clear()
    controller.indicator._visible = False
    DesktopController._sync_indicator(controller, "waiting_wake", initial=False)
    assert ("show", 180) in calls
    assert not any(call[0] in {"fade_out", "hide_now"} for call in calls)
    calls.clear()
    controller.indicator._visible = True
    DesktopController._sync_indicator(controller, "waiting_wake", initial=False)
    assert not any(call[0] in {"fade_out", "hide_now"} for call in calls)
    # Unmuting restores auto-hide; repeated waiting_wake updates do not restart its deadline.
    calls.clear()
    controller._muted = False
    controller.indicator._visible = True
    controller.indicator._fading = False
    DesktopController._sync_indicator(controller, "waiting_wake", initial=False)
    assert ("fade_out", 1200, 450) in calls
    calls.clear()
    DesktopController._sync_indicator(controller, "waiting_wake", initial=False)
    assert calls == []
    # A different state cancels the fade and shows the indicator again.
    DesktopController._sync_indicator(controller, "thinking", initial=False)
    assert ("cancel_fade",) in calls and ("show", 180) in calls


def test_unmuted_indicator_autohide_watchdog_reapplies_fade_and_respects_mute(monkeypatch):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    QApplication.instance() or QApplication([])
    from mydive.desktop.app import DesktopController

    calls: list[tuple[Any, ...]] = []

    class FakeTimer:
        def __init__(self):
            self.active = False

        def start(self):
            self.active = True

        def stop(self):
            self.active = False

        def isActive(self):
            return self.active

    class FakeIndicator:
        def __init__(self):
            self._visible = True
            self._fading = False
            self._ratio = 0.85

        def state(self):
            return "waiting_wake"

        def isVisible(self):
            return self._visible

        def is_fading_out(self):
            return self._fading

        def windowOpacity(self):
            return self._ratio

        def opacity_level(self):
            return self._ratio

        def cancel_fade(self):
            self._fading = False
            calls.append(("cancel_fade",))

        def show_with_fade(self, duration=180):
            self._visible = True
            self._fading = False
            calls.append(("show", duration))

        def fade_out(self, delay=0, duration=450):
            self._fading = True
            calls.append(("fade_out", delay, duration))

        def hide_now(self):
            self._visible = False
            self._fading = False
            calls.append(("hide_now",))

    children: list[dict[str, Any]] = []
    timer = FakeTimer()
    controller = types.SimpleNamespace(
        activity=types.SimpleNamespace(add=lambda line: None),
        indicator=FakeIndicator(),
        child_manager=types.SimpleNamespace(list_active_sessions=lambda: list(children)),
        _indicator_enabled=True,
        _indicator_auto_hide=True,
        _indicator_hide_delay_ms=1200,
        _indicator_fade_ms=450,
        _indicator_autohide_timer=timer,
        _muted=False,
    )
    DesktopController._sync_indicator(controller, "waiting_wake", initial=False)
    assert ("fade_out", 1200, 450) in calls
    assert timer.isActive() is True

    # Even if something re-shows the idle indicator without a state change,
    # the watchdog re-applies the configured fade-out.
    calls.clear()
    controller.indicator._visible = True
    controller.indicator._fading = False
    DesktopController._enforce_indicator_autohide(controller)
    assert ("fade_out", 1200, 450) in calls

    # Muted state keeps the indicator visible and stops the auto-hide watchdog.
    calls.clear()
    controller._muted = True
    controller.indicator._visible = True
    controller.indicator._fading = False
    DesktopController._sync_indicator(controller, "waiting_wake", initial=False)
    assert not any(call[0] in {"fade_out", "hide_now"} for call in calls)
    assert timer.isActive() is False
    DesktopController._enforce_indicator_autohide(controller)
    assert not any(call[0] == "fade_out" for call in calls)

    # Active child sessions also suppress auto-hide and the watchdog.
    calls.clear()
    controller._muted = False
    children.append({"session_id": "child-1", "state": "running"})
    DesktopController._sync_indicator(controller, "waiting_wake", initial=False)
    assert not any(call[0] == "fade_out" for call in calls)
    assert timer.isActive() is False


def test_indicator_show_and_smooth_fade_options_are_independent():
    from mydive.desktop.app import DesktopController

    calls: list[tuple[Any, ...]] = []

    class FakeIndicator:
        def __init__(self):
            self._state = "waiting_wake"
            self._visible = False
            self._fading = False
            self._ratio = 0.85

        def state(self):
            return self._state

        def isVisible(self):
            return self._visible

        def is_fading_out(self):
            return self._fading

        def windowOpacity(self):
            return self._ratio

        def opacity_level(self):
            return self._ratio

        def cancel_fade(self):
            self._fading = False
            calls.append(("cancel_fade",))

        def show_with_fade(self, duration=180):
            self._visible = True
            self._fading = False
            calls.append(("show", duration))

        def fade_out(self, delay=0, duration=450):
            self._fading = True
            calls.append(("fade_out", delay, duration))

        def hide_now(self):
            self._visible = False
            self._fading = False
            calls.append(("hide_now",))

    controller = types.SimpleNamespace(
        activity=types.SimpleNamespace(add=lambda line: None),
        indicator=FakeIndicator(),
        child_manager=types.SimpleNamespace(list_active_sessions=lambda: []),
        _indicator_enabled=False,
        _indicator_auto_hide=True,
        _indicator_hide_delay_ms=1200,
        _indicator_fade_ms=450,
        _muted=False,
    )
    # Master visibility off: hidden in every state.
    for state in ("waiting_wake", "thinking", "speaking"):
        calls.clear()
        DesktopController._sync_indicator(controller, state, initial=False)
        assert ("hide_now",) in calls
        assert not any(call[0] in {"show", "fade_out"} for call in calls)

    # Visible with smooth auto-hide disabled: shown on state changes and stays visible.
    controller._indicator_enabled = True
    controller._indicator_auto_hide = False
    calls.clear()
    DesktopController._sync_indicator(controller, "thinking", initial=False)
    assert ("show", 180) in calls
    calls.clear()
    DesktopController._sync_indicator(controller, "waiting_wake", initial=False)
    assert not any(call[0] == "fade_out" for call in calls)

    # Smooth auto-hide enabled: fades out only while waiting.
    controller._indicator_auto_hide = True
    calls.clear()
    controller.indicator._visible = True
    controller.indicator._fading = False
    DesktopController._sync_indicator(controller, "waiting_wake", initial=False)
    assert ("fade_out", 1200, 450) in calls
    calls.clear()
    controller.indicator._fading = False
    controller.indicator._visible = True
    DesktopController._sync_indicator(controller, "thinking", initial=False)
    assert not any(call[0] == "fade_out" for call in calls)


def test_desktop_controller_mute_toggle_updates_indicator_and_service():
    from mydive.desktop.app import DesktopController

    events: list[Any] = []

    def indicator_set_muted(value):
        events.append(("indicator_mute", value))

    controller = types.SimpleNamespace(
        _muted=False,
        _indicator_enabled=True,
        _context_percent=0,
        _wake_phrase="Алиса",
        service=types.SimpleNamespace(
            set_muted=lambda value: events.append(("service_mute", value)) or value
        ),
        activity=types.SimpleNamespace(add=events.append),
        mute_action=types.SimpleNamespace(
            blockSignals=lambda value: None,
            setChecked=lambda value: events.append(("action", value)),
        ),
        indicator=types.SimpleNamespace(
            set_muted=indicator_set_muted,
            cancel_fade=lambda: events.append(("cancel_fade",)),
            set_notice=lambda text: events.append(("notice", text)),
            show_with_fade=lambda duration=180: events.append(("show", duration)),
            state=lambda: "waiting_wake",
            detail=lambda: "",
            actions_text=lambda: "",
        ),
        tray=types.SimpleNamespace(setToolTip=lambda text: events.append(("tooltip", text))),
        header_action=types.SimpleNamespace(setText=lambda text: events.append(("header", text))),
        companion=types.SimpleNamespace(
            publish_state=lambda state, detail, label: events.append(("companion", state, detail, label))
        ),
        _sync_indicator=lambda state, initial=False: events.append(("sync", state, initial)),
    )
    controller._state_display_label = lambda state, detail="": DesktopController._state_display_label(
        controller, state, detail
    )
    DesktopController._set_muted(controller, True)
    assert controller._muted is True
    assert ("service_mute", True) in events
    assert ("indicator_mute", True) in events
    assert ("action", True) in events
    assert ("cancel_fade",) in events
    assert ("show", 180) in events
    assert ("companion", "waiting_wake", "", "Мьют — не слушаю") in events
    assert any(call[0] == "tooltip" and "Мьют — не слушаю" in call[1] for call in events)
    events.clear()
    DesktopController._set_muted(controller, False)
    assert controller._muted is False
    assert ("service_mute", False) in events
    assert ("indicator_mute", False) in events
    assert ("action", False) in events
    assert ("companion", "waiting_wake", "", "Жду «Алиса»") in events
    assert any(call == "[desktop] unmuted; wake word enabled" for call in events)


def test_dependency_packs_extract_and_add_to_sys_path(tmp_path: Path, monkeypatch):
    import sys as _sys
    import zipfile

    from mydive.deps import extract_dependency_packs

    deps_dir = tmp_path / "deps"
    deps_dir.mkdir()
    pack = deps_dir / "fake_pack.zip"
    with zipfile.ZipFile(pack, "w") as zf:
        zf.writestr("mydive_fake_dep/__init__.py", "VALUE = 42\n")
    paths = extract_dependency_packs(deps_dir)
    assert len(paths) == 1 and (paths[0] / ".ready").is_file()
    old_path = list(_sys.path)
    old_mod = _sys.modules.pop("mydive_fake_dep", None)
    try:
        import mydive_fake_dep

        assert mydive_fake_dep.VALUE == 42
    finally:
        for p in paths:
            if str(p) in _sys.path:
                _sys.path.remove(str(p))
        _sys.path[:] = old_path
        _sys.modules.pop("mydive_fake_dep", None)
        if old_mod is not None:
            _sys.modules["mydive_fake_dep"] = old_mod

    # A zip with a path traversal entry is rejected and does not get extracted.
    bad = deps_dir / "bad_pack.zip"
    with zipfile.ZipFile(bad, "w") as zf:
        zf.writestr("../evil.txt", "bad")
    first_count = len(extract_dependency_packs(deps_dir))
    assert first_count == 1
    assert not (tmp_path / "evil.txt").exists()


def test_screenshot_area_native_resolution_and_shared_coordinates(tmp_path: Path, monkeypatch):
    import io
    import sys
    import types
    from PIL import Image

    from mydive.tools.screenshot import ScreenshotAreaTool, _draw_overlays

    class FakeShot:
        def __init__(self, bbox):
            self.size = (int(bbox["width"]), int(bbox["height"]))
            self.rgb = bytes([10, 20, 30]) * (self.size[0] * self.size[1])

    class FakeMssContext:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        monitors = [
            {"left": 0, "top": 0, "width": 400, "height": 300},
            {"left": 0, "top": 0, "width": 400, "height": 300},
        ]

        def grab(self, bbox):
            return FakeShot(bbox)

    module = types.ModuleType("mss")
    module.mss = lambda: FakeMssContext()
    monkeypatch.setitem(sys.modules, "mss", module)
    monkeypatch.setattr("mydive.tools.screenshot._cursor_position", lambda: (35, 45))

    tool = ScreenshotAreaTool({"grid": False, "crosshair": False, "jpeg_quality": 92})
    result = tool.run(x=10, y=20, width=60, height=40)
    assert not result.is_error and result.images
    assert "captured area 60x40 px at screen origin (10,20)" in result.text
    assert "returned screenshot 60x40 px at native 1:1 resolution (no resize)" in result.text
    assert "coordinate scale factor screen/screenshot = 1.0000 x 1.0000" in result.text
    assert "screen_x = image_x + 10, screen_y = image_y + 20" in result.text
    assert "inside captured area at image (25,25)" in result.text
    assert "no coordinate_space" in result.text
    img = Image.open(io.BytesIO(result.images[0].data))
    assert img.size == (60, 40)

    # Grid labels include the capture origin in screen pixels (origin + image).
    grid_shot = tool.run(x=10, y=20, width=60, height=40, grid=True)
    assert "Grid ON: labeled in screen pixels" in grid_shot.text
    assert "origin=(10,20)" in grid_shot.text
    assert "no coordinate_space" in grid_shot.text
    base = Image.new("RGB", (60, 40), (10, 20, 30))
    rendered, meta = _draw_overlays(
        base,
        origin_x=10,
        origin_y=20,
        orig_w=60,
        orig_h=40,
        scale_x=1.0,
        scale_y=1.0,
        grid=True,
        crosshair=False,
        cursor=None,
        grid_step=20,
        label_font_px=12,
    )
    assert [entry["screen"] for entry in meta["x_labels"]] == [20, 40, 60]
    assert [entry["screen"] for entry in meta["y_labels"]] == [20, 40]
    assert rendered.size == (60, 40) and rendered.tobytes() != base.tobytes()

    with pytest.raises(ValueError, match="outside screen bounds"):
        tool.run(x=390, y=10, width=20, height=20)
    with pytest.raises(ValueError, match="width and height must be positive"):
        tool.run(x=10, y=10, width=0, height=10)

    from mydive.tools import build_default_registry

    repo_root = Path(__file__).resolve().parents[1]
    cfg = Config.load(repo_root / "config.toml")
    registry = build_default_registry(cfg)
    assert "screenshot_area" in registry.names()
    for name in ("mouse", "input_queue"):
        schema = registry.get(name).schema()["function"]["parameters"]["properties"]
        assert "coordinate_space" not in schema
        assert "coordinate_space" not in str(schema)
    assert "screen pixels" in registry.get("mouse").description.lower()
    assert "screen pixels" in registry.get("screenshot").description.lower()
