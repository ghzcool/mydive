"""Tests for continuous Whisper listening, pause segmentation and LLM filter."""

from __future__ import annotations

import os
import time
from pathlib import Path

import numpy as np
import pytest

from mydive.audio.continuous import PauseSegmenter
from mydive.audio.wav import AudioClip
from mydive.config import Config
from mydive.desktop.state import display_text
from mydive.llm import create_llm
from mydive.llm.base import LLMClient, LLMResponse
from mydive.runtime.continuous import (
    ContinuousCommandFilter,
    DEFAULT_CONTINUOUS_FILTER_CRITERION,
    build_continuous_filter_prompt,
    parse_filter_response,
)
from mydive.runtime.voice import VoiceAssistant


def _frame(value: float = 0.05, size: int = 512) -> np.ndarray:
    return np.full(size, value, dtype=np.float32)


def test_pause_segmenter_splits_by_voice_pause_without_timer_cut():
    probs = iter([0.0, 0.9, 0.8, 0.1, 0.1, 0.1])
    seg = PauseSegmenter(
        prob_fn=lambda _frame: next(probs),
        pause_ms=96,
        min_speech_ms=64,
        pre_roll_ms=64,
        speech_pad_ms=0,
    )
    results = [seg.feed_frame(_frame()) for _ in range(5)]
    assert all(r is None for r in results)
    result = seg.feed_frame(_frame())
    assert result is not None
    assert abs(result.duration_s - 96 / 1000) < 0.02

    # Continuous speech longer than any short timer is never cut until a pause appears.
    seq = [0.95] * 120 + [0.05] * 3
    it = iter(seq)
    seg2 = PauseSegmenter(
        prob_fn=lambda _frame: next(it),
        pause_ms=96,
        min_speech_ms=64,
        pre_roll_ms=32,
        speech_pad_ms=0,
    )
    emitted = []
    for _ in range(120):
        emitted.extend([s for s in [seg2.feed_frame(_frame())] if s is not None])
    assert emitted == []
    for _ in range(3):
        s = seg2.feed_frame(_frame(0.0))
        if s is not None:
            emitted.append(s)
    assert len(emitted) == 1
    assert emitted[0].duration_s > 3.5


def test_pause_segmenter_reports_active_voice_state():
    probs = iter([0.0, 0.9, 0.8, 0.1, 0.1, 0.1])
    seg = PauseSegmenter(
        prob_fn=lambda _frame: next(probs),
        pause_ms=96,
        min_speech_ms=64,
        pre_roll_ms=64,
        speech_pad_ms=0,
    )
    assert seg.is_speaking is False
    assert seg.feed_frame(_frame()) is None
    assert seg.is_speaking is False
    seg.feed_frame(_frame())
    assert seg.is_speaking is True
    seg.reset()
    assert seg.is_speaking is False


def test_filter_prompt_includes_criterion_and_imperfect_audio_rules():
    prompt = build_continuous_filter_prompt("Только команды про браузер")
    assert "Только команды про браузер" in prompt
    assert "созвучными" in prompt
    assert '"clarify"' in prompt and '"ignore"' in prompt and '"command"' in prompt
    default_prompt = build_continuous_filter_prompt("")
    assert DEFAULT_CONTINUOUS_FILTER_CRITERION in default_prompt
    assert "переспросить" in default_prompt.lower() or "clarify" in default_prompt.lower()


def test_parse_filter_response_three_way_and_fallbacks():
    command = parse_filter_response(
        '```json\n{"decision":"command","command":"Компьютер, открой браузер",'
        '"clarify_question":"","confidence":0.9,"reason":"ok"}\n```',
        transcript="компьютер открой браузер",
    )
    assert command["decision"] == "command"
    assert command["command"] == "открой браузер"

    clarify = parse_filter_response(
        '{"decision":"clarify","clarify_question":"Вы просили закрыть Chrome?",'
        '"confidence":0.7,"reason":"похоже на команду"}'
    )
    assert clarify["decision"] == "clarify"
    assert clarify["clarify_question"] == "Вы просили закрыть Chrome?"
    assert clarify["command"] == ""

    ignore = parse_filter_response(
        '{"decision":"ignore","command":"", "confidence":0.95,"reason":"разговор"}'
    )
    assert ignore["decision"] == "ignore"

    fallback = parse_filter_response('{"decision":"command","command":""}', transcript="громче")
    assert fallback["command"] == "громче"
    broken = parse_filter_response("not json")
    assert broken["decision"] == "ignore" and broken.get("parse_error") is True


class _ScriptedLLM(LLMClient):
    def __init__(self, responses: list[str], *, fail: bool = False):
        self.responses = list(responses)
        self.fail = fail
        self.prompts: list[str] = []

    def complete(self, messages, tools=None, session_id=None):
        if self.fail:
            raise RuntimeError("reasoning_effort=none not supported")
        self.prompts.append("\n".join(str(m.get("content") or "") for m in messages))
        return LLMResponse(content=self.responses.pop(0))


def test_continuous_filter_uses_current_llm_with_none_reasoning_and_minimal_fallback(monkeypatch):
    monkeypatch.setenv("TEST_KEY", "test-value")
    cfg = Config(
        {
            "llm": {
                "active": "opencode",
                "reasoning_effort": "high",
                "opencode": {
                    "base_url": "https://example/v1",
                    "model": "test-model",
                    "api_key_env": "TEST_KEY",
                },
            },
            "audio": {"continuous": {"filter_criterion": "Только браузер"}},
        },
        Path("."),
    )
    llm = _ScriptedLLM(
        [
            '{"decision":"command","command":"открой браузер","confidence":0.9,"reason":"ok"}',
        ]
    )
    flt = ContinuousCommandFilter(cfg, llm=llm)
    result = flt.classify("открой бровзер")
    assert result["decision"] == "command" and result["command"] == "открой браузер"
    assert "Только браузер" in llm.prompts[0]

    # create_llm supports a per-client reasoning override while keeping active model.
    client = create_llm(cfg, reasoning_effort="none")
    assert client.model == "test-model"
    assert client.base_url == "https://example/v1"
    assert client.reasoning_effort == "none"

    # If "none" fails, the filter retries with "minimal".
    efforts: list[str] = []

    def factory(_cfg, *, reasoning_effort=None):
        efforts.append(str(reasoning_effort))
        if reasoning_effort == "none":
            return _ScriptedLLM([], fail=True)
        return _ScriptedLLM(
            ['{"decision":"ignore","command":"","confidence":0.9,"reason":"не команда"}']
        )

    flt2 = ContinuousCommandFilter(cfg, llm_factory=factory)
    res = flt2.classify("просто разговор")
    assert res["decision"] == "ignore"
    assert efforts == ["none", "minimal"]


def test_display_text_continuous_detail():
    assert display_text("waiting_wake", "continuous") == "Слушаю фон"
    assert display_text("waiting_wake", "", "компьютер") == "Жду «Компьютер»"


class _FakeMic:
    def __init__(self, chunks: list[bytes]):
        self.chunks = list(chunks)
        self.index = 0
        self.active = False
        self.stop_calls = 0

    def start(self):
        self.active = True

    def stop(self):
        self.active = False
        self.stop_calls += 1

    def flush(self):
        pass

    def read_chunk(self):
        if self.index >= len(self.chunks):
            return b"\x00" * 1600
        data = self.chunks[self.index]
        self.index += 1
        return data


class _FakeWake:
    aliases = ["компьютер"]

    def reset(self):
        pass

    def feed(self, pcm):
        return False


class _FakeSTT:
    def __init__(self, text: str):
        self.text = text
        self.calls = 0

    def transcribe(self, clip, language=None):
        self.calls += 1
        assert isinstance(clip, AudioClip)
        return self.text


class _FakeTTS:
    def __init__(self):
        self.texts: list[str] = []

    def synthesize(self, text, voice=None):
        self.texts.append(text)
        return AudioClip(np.zeros(1600, dtype=np.float32), 16000).to_wav_bytes()


class _FakePlayer:
    def __init__(self):
        self.played: list[bytes] = []

    def play_wav_bytes(self, wav_bytes, blocking=True):
        self.played.append(wav_bytes)

    def stop(self):
        pass


class _FakeAgent:
    def __init__(self, answer: str = "Готово."):
        self.answer = answer
        self.inputs: list[str] = []
        self.last_answer_silent = False

    def run(self, text):
        self.inputs.append(text)
        return self.answer


class _FakeSegmenter:
    def __init__(self, segments):
        self.segments = list(segments)
        self.resets = 0

    def feed_samples(self, samples):
        if self.segments:
            return [self.segments.pop(0)]
        return []

    def reset(self):
        self.resets += 1


class _FakeFilter:
    def __init__(self, results):
        self.results = list(results)
        self.calls: list[tuple[str, str]] = []

    def classify(self, transcript, *, context=""):
        self.calls.append((transcript, context))
        return dict(self.results.pop(0))


def _segment(duration_s: float = 1.0):
    from mydive.audio.continuous import SpeechSegment

    samples = np.zeros(int(16000 * duration_s), dtype=np.float32)
    return SpeechSegment(samples=samples, duration_s=duration_s, queued_at=0.0)


def _make_continuous_assistant(segmenter, stt, filter_obj, *, chunks=None, agent=None, **kwargs):
    mic = _FakeMic(chunks or [b"\x00" * 1600] * 4)
    tts = _FakeTTS()
    player = _FakePlayer()
    agent_obj = agent or _FakeAgent()
    assistant = VoiceAssistant(
        mic=mic,
        wake=_FakeWake(),
        stt=_FakeSTT(""),
        tts=tts,
        player=player,
        agent=agent_obj,
        audio_options={"rms_threshold": 0.02},
        continuous_mode=True,
        continuous_stt=stt,
        continuous_filter=filter_obj,
        continuous_segmenter=segmenter,
        continuous_options={"clarify_timeout_s": 10.0},
        should_continue=lambda: mic.index < len(mic.chunks),
        **kwargs,
    )
    return assistant, mic, tts, player, agent_obj


class _VoiceActivitySegmenter:
    """Segmenter double exposing is_speaking transitions before emitting a segment."""

    def __init__(self, steps):
        self.steps = list(steps)
        self.is_speaking = False
        self.resets = 0

    def feed_samples(self, samples):
        speaking, emit = self.steps.pop(0) if self.steps else (False, False)
        self.is_speaking = bool(speaking)
        return [_segment()] if emit else []

    def reset(self):
        self.resets += 1
        self.is_speaking = False


def test_continuous_mode_shows_indicator_as_soon_as_voice_is_detected():
    stt = _FakeSTT("передай соль")
    flt = _FakeFilter(
        [{"decision": "ignore", "command": "", "confidence": 0.9, "reason": "разговор"}]
    )
    seg = _VoiceActivitySegmenter([(True, False), (False, True)])
    states: list[tuple[str, str]] = []
    assistant, _mic, _tts, _player, agent = _make_continuous_assistant(
        seg,
        stt,
        flt,
        chunks=[b"\x00" * 1600] * 4,
        on_state=lambda state, detail="": states.append((state, detail)),
    )
    assert assistant.run_once() is False
    assert agent.inputs == []
    assert ("listening", "continuous") in states
    # Indicator shows immediately when VAD hears voice, before transcription starts.
    assert states.index(("listening", "continuous")) < states.index(("thinking", ""))
    # After speech ends/ignored ambient speech the loop returns to background listening.
    assert states[-1] == ("waiting_wake", "continuous")
    assistant.close()


def test_continuous_mode_ignored_short_voice_returns_to_background_listening():
    seg = _VoiceActivitySegmenter([(True, False), (False, False)])
    states: list[tuple[str, str]] = []
    assistant, _mic, _tts, _player, agent = _make_continuous_assistant(
        seg,
        _FakeSTT(""),
        _FakeFilter([]),
        chunks=[b"\x00" * 1600] * 4,
        on_state=lambda state, detail="": states.append((state, detail)),
    )
    assert assistant.run_once() is False
    assert agent.inputs == []
    assert ("listening", "continuous") in states
    assert states[-1] == ("waiting_wake", "continuous")
    assistant.close()


def test_continuous_mode_skips_audio_when_screen_locked():
    stt = _FakeSTT("закрой хром")
    flt = _FakeFilter(
        [{"decision": "command", "command": "закрой Chrome", "confidence": 0.9, "reason": "ok"}]
    )
    seg = _FakeSegmenter([_segment()])
    assistant, mic, _tts, _player, agent = _make_continuous_assistant(
        seg,
        stt,
        flt,
        chunks=[b"\x00" * 1600] * 4,
        is_locked=lambda: True,
    )
    # Stop after a short while: locked loop closes the microphone and never
    # feeds VAD/Whisper/LLM or the agent.
    deadline = time.monotonic() + 0.25
    assistant.should_continue = lambda: time.monotonic() < deadline
    assert assistant.run_once() is False
    assert agent.inputs == []
    assert stt.calls == 0
    assert flt.calls == []
    assert mic.stop_calls >= 1
    assistant.close()


def test_continuous_mode_command_goes_straight_to_agent():
    stt = _FakeSTT("закрой хром")
    flt = _FakeFilter(
        [{"decision": "command", "command": "закрой Chrome", "confidence": 0.93, "reason": "ok"}]
    )
    seg = _FakeSegmenter([_segment()])
    assistant, mic, tts, player, agent = _make_continuous_assistant(seg, stt, flt)
    assert assistant.run_once() is True
    assert agent.inputs == ["закрой Chrome"]
    assert stt.calls == 1
    assert tts.texts == ["Готово."]
    assert mic.active is True
    assistant.close()
    assert mic.active is False


def test_continuous_mode_ignores_ambient_speech():
    stt = _FakeSTT("передай мне соль пожалуйста")
    flt = _FakeFilter(
        [{"decision": "ignore", "command": "", "confidence": 0.95, "reason": "разговор"}]
    )
    seg = _FakeSegmenter([_segment()])
    assistant, _mic, tts, _player, agent = _make_continuous_assistant(seg, stt, flt)
    assert assistant.run_once() is False
    assert agent.inputs == []
    assert tts.texts == []
    assistant.close()


def test_continuous_mode_clarifies_then_executes_corrected_command():
    stt = _FakeSTT("закрой хром")
    flt = _FakeFilter(
        [
            {
                "decision": "clarify",
                "clarify_question": "Вы просили закрыть Chrome?",
                "confidence": 0.7,
                "reason": "возможна созвучная ошибка",
            },
            {
                "decision": "command",
                "command": "закрой Chrome",
                "confidence": 0.95,
                "reason": "подтверждено",
            },
        ]
    )
    seg = _FakeSegmenter([_segment(), _segment()])
    assistant, _mic, tts, _player, agent = _make_continuous_assistant(
        seg,
        stt,
        flt,
        chunks=[b"\x00" * 1600] * 4,
        on_answer=lambda _text: None,
    )
    assert assistant.run_once() is True
    assert agent.inputs == ["закрой Chrome"]
    assert tts.texts[0] == "Вы просили закрыть Chrome?"
    assert tts.texts[-1] == "Готово."
    assert len(flt.calls) == 2
    assert "закрой хром" in flt.calls[1][0]
    assert "Вы просили закрыть Chrome?" in flt.calls[1][1]
    assert "закрой хром" in flt.calls[1][1]
    assistant.close()


def test_streaming_silero_vad_installs_pyav_compat_before_faster_whisper_import(
    tmp_path: Path, monkeypatch
):
    """Frozen builds exclude PyAV; continuous mode must stub it before importing faster_whisper."""
    import sys
    import types

    from mydive.audio.continuous import StreamingSileroVad

    assets = tmp_path / "assets"
    assets.mkdir()
    (assets / "silero_vad_v6.onnx").write_bytes(b"fake-onnx")
    fake_fw = types.ModuleType("faster_whisper")
    fake_fw.__path__ = []  # type: ignore[attr-defined]
    fake_utils = types.ModuleType("faster_whisper.utils")

    def get_assets_path():
        if sys.modules.get("av") is None:
            raise ModuleNotFoundError("No module named 'av'")
        return str(assets)

    fake_utils.get_assets_path = get_assets_path  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "faster_whisper", fake_fw)
    monkeypatch.setitem(sys.modules, "faster_whisper.utils", fake_utils)
    # Simulate a frozen build without PyAV: importing av raises ModuleNotFoundError.
    monkeypatch.setitem(sys.modules, "av", None)

    class FakeSessionOptions:
        pass

    created: list[str] = []

    class FakeInferenceSession:
        def __init__(self, path, providers=None, sess_options=None):
            created.append(str(path))

        def run(self, *args, **kwargs):
            return None, self.h.shape, self.c.shape

    fake_ort = types.ModuleType("onnxruntime")
    fake_ort.SessionOptions = FakeSessionOptions  # type: ignore[attr-defined]
    fake_ort.InferenceSession = FakeInferenceSession  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "onnxruntime", fake_ort)

    vad = StreamingSileroVad()
    assert sys.modules["av"] is not None
    assert created == [str(assets / "silero_vad_v6.onnx")]
    assert vad.h.shape == (1, 1, 128)


def test_continuous_voice_startup_does_not_require_pyav(monkeypatch, tmp_path: Path):
    """Building the continuous assistant must succeed without the excluded av module."""
    import sys
    import types

    from mydive.runtime import voice as voice_mod

    assets = tmp_path / "assets"
    assets.mkdir()
    (assets / "silero_vad_v6.onnx").write_bytes(b"fake-onnx")
    fake_fw = types.ModuleType("faster_whisper")
    fake_fw.__path__ = []  # type: ignore[attr-defined]
    fake_utils = types.ModuleType("faster_whisper.utils")

    def get_assets_path():
        if sys.modules.get("av") is None:
            raise ModuleNotFoundError("No module named 'av'")
        return str(assets)

    fake_utils.get_assets_path = get_assets_path  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "faster_whisper", fake_fw)
    monkeypatch.setitem(sys.modules, "faster_whisper.utils", fake_utils)
    monkeypatch.setitem(sys.modules, "av", None)

    class FakeSessionOptions:
        pass

    class FakeInferenceSession:
        def __init__(self, path, providers=None, sess_options=None):
            self.path = str(path)

        def run(self, *args, **kwargs):
            return None, self.h.shape, self.c.shape

    fake_ort = types.ModuleType("onnxruntime")
    fake_ort.SessionOptions = FakeSessionOptions  # type: ignore[attr-defined]
    fake_ort.InferenceSession = FakeInferenceSession  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "onnxruntime", fake_ort)

    cfg = Config(
        {
            "llm": {"active": "opencode"},
            "audio": {"listening_mode": "continuous_whisper", "silence_ms": 900},
        },
        tmp_path,
    )
    captured: dict[str, object] = {}

    class FakeContinuousSTT:
        def __init__(self, options):
            captured["stt_options"] = dict(options)

    class FakeContinuousFilter:
        def __init__(self, _cfg, *, criterion=None):
            captured["criterion"] = criterion

    monkeypatch.setattr(voice_mod, "ContinuousCommandFilter", FakeContinuousFilter)
    monkeypatch.setattr(voice_mod, "Microphone", lambda _options: _FakeMic([]))
    monkeypatch.setattr(voice_mod, "create_wake", lambda _cfg: _FakeWake())
    active_stt = _FakeSTT("")
    monkeypatch.setattr(voice_mod, "create_stt", lambda _cfg: active_stt)
    monkeypatch.setattr(voice_mod, "create_tts", lambda _cfg: _FakeTTS())
    monkeypatch.setattr(voice_mod, "AudioPlayer", lambda _options: _FakePlayer())
    monkeypatch.setattr(voice_mod, "build_agent", lambda *_a, **_k: _FakeAgent())
    assistant = voice_mod.build_voice_assistant(cfg, should_continue=lambda: False)
    try:
        assert assistant.continuous_mode is True
        assert assistant.continuous_segmenter is not None
        assert assistant.continuous_stt is active_stt
        assert sys.modules["av"] is not None
    finally:
        assistant.close()


def test_build_voice_assistant_wires_continuous_configuration(monkeypatch):
    from mydive.runtime import voice as voice_mod

    cfg = Config(
        {
            "llm": {"active": "opencode"},
            "audio": {
                "listening_mode": "continuous_whisper",
                "silence_ms": 900,
                "continuous": {
                    "filter_criterion": "Только команды про файлы",
                    "clarify_timeout_s": 7,
                    "pause_ms": 700,
                },
            },
        },
        Path("."),
    )
    captured: dict[str, object] = {}

    class FakeContinuousFilter:
        def __init__(self, _cfg, *, criterion=None):
            captured["criterion"] = criterion

    class FakePauseSegmenter:
        def reset(self):
            pass

    active_stt = _FakeSTT("")

    def fake_create_stt(_cfg):
        captured["create_stt_calls"] = int(captured.get("create_stt_calls", 0)) + 1
        return active_stt

    monkeypatch.setattr(voice_mod, "ContinuousCommandFilter", FakeContinuousFilter)
    monkeypatch.setattr(voice_mod, "PauseSegmenter", lambda **_kw: FakePauseSegmenter())
    monkeypatch.setattr(voice_mod, "Microphone", lambda _options: _FakeMic([]))
    monkeypatch.setattr(voice_mod, "create_wake", lambda _cfg: _FakeWake())
    monkeypatch.setattr(voice_mod, "create_stt", fake_create_stt)
    monkeypatch.setattr(voice_mod, "create_tts", lambda _cfg: _FakeTTS())
    monkeypatch.setattr(voice_mod, "AudioPlayer", lambda _options: _FakePlayer())
    monkeypatch.setattr(voice_mod, "build_agent", lambda *_a, **_k: _FakeAgent())
    assistant = voice_mod.build_voice_assistant(cfg, should_continue=lambda: False)
    assert assistant.continuous_mode is True
    assert assistant.continuous_stt is active_stt
    assert assistant.stt is active_stt
    assert captured["create_stt_calls"] == 1
    assert captured["criterion"] == "Только команды про файлы"
    assert assistant.continuous_options["pause_ms"] == 900
    assert assistant.continuous_clarify_timeout_s == 7.0
    assistant.close()


def test_settings_tool_supports_continuous_paths(tmp_path: Path):
    from mydive.tools.settings import SettingsTool

    config_path = tmp_path / "config.toml"
    config_path.write_text('[audio]\nlistening_mode = "wake_word"\n', encoding="utf-8")
    tool = SettingsTool({"_root": str(tmp_path), "_config_path": "config.toml"})
    result = tool.run(
        action="set",
        changes={
            "audio.listening_mode": "continuous_whisper",
            "audio.continuous.filter_criterion": "Только файлы",
            "audio.silence_ms": 900,
        },
    )
    assert not result.is_error
    saved = Config.load(config_path)
    assert saved.get("audio.listening_mode") == "continuous_whisper"
    assert saved.get("audio.continuous.filter_criterion") == "Только файлы"
    assert saved.get("audio.silence_ms") == 900
    summary = tool.run(action="get").text
    assert "continuous_whisper" in summary
    # There is one STT model setting; the old separate continuous model path is gone.
    with pytest.raises(ValueError):
        tool.run(action="set", path="audio.continuous.model", value="tiny")


def test_settings_dialog_saves_continuous_mode_criterion_and_single_stt(tmp_path: Path, monkeypatch):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    from mydive.desktop.settings_dialog import SettingsDialog

    monkeypatch.setattr("mydive.desktop.settings_dialog.start_whisper_download", lambda *_a, **_k: None)
    monkeypatch.setattr("mydive.desktop.settings_dialog.start_tinyasr_download", lambda *_a, **_k: {"state": "downloading"})
    monkeypatch.setattr(
        "mydive.desktop.settings_dialog.tinyasr_download_state",
        lambda *_a, **_k: {"state": "missing", "downloaded": 0, "total": 100, "error": ""},
    )
    monkeypatch.setattr("mydive.desktop.settings_dialog.is_autostart_enabled", lambda: False)
    monkeypatch.setattr("mydive.desktop.settings_dialog.set_autostart", lambda *_a, **_k: None)
    (tmp_path / "config.toml").write_text(
        '[llm]\nactive = "opencode"\n[stt]\nactive = "local_whisper"\n[tts]\nactive = "sapi"\n',
        encoding="utf-8",
    )
    (tmp_path / ".env").write_text("OPENCODE_API_KEY=old\n", encoding="utf-8")
    config_path = tmp_path / "config.toml"
    dialog = SettingsDialog(Config.load(config_path), config_path)
    assert not hasattr(dialog, "_continuous_whisper_model")
    dialog._stt_combo.setCurrentIndex(dialog._stt_combo.findData("tinyasr"))
    dialog._listening_mode.setCurrentIndex(
        dialog._listening_mode.findData("continuous_whisper")
    )
    dialog._continuous_filter_criterion.setPlainText("Только команды про файлы")
    assert not dialog._wake_phrase.isEnabled()
    updates, _env = dialog._collect()
    assert updates["stt"]["active"] == "tinyasr"
    assert updates["stt"]["tinyasr"]["model"] == "en-ru-uk"
    assert updates["audio"]["listening_mode"] == "continuous_whisper"
    assert updates["audio"]["continuous"] == {"filter_criterion": "Только команды про файлы"}
    assert dialog._validate(updates) is None
    dialog._whisper_timer.stop()
    dialog._tinyasr_timer.stop()
    dialog.close()
    app.processEvents()
