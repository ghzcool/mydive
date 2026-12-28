"""Unit tests for the standalone Whisper + text-LLM ambient MVP (no model/GPU/mic)."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import numpy as np

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "ambient_whisper_mvp.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("ambient_whisper_mvp", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _frame(value: float = 0.05, size: int = 512) -> np.ndarray:
    return np.full(size, value, dtype=np.float32)


def test_parse_and_sanitize_command():
    mod = _load_module()
    raw = (
        '{"is_command": true, "command": "Компьютер, открой браузер", '
        '"confidence": 0.91, "reason": "команда"}'
    )
    decision = mod.parse_decision(raw)
    assert decision["is_command"] is True
    assert decision["confidence"] == 0.91
    assert mod.sanitize_command(decision["command"], "Компьютер, открой браузер") == "открой браузер"
    assert mod.sanitize_command("готовая команда для MyDive", "поставь таймер") == "поставь таймер"
    assert mod.parse_decision("not json")["is_command"] is False


def test_pause_segmenter_splits_only_after_configured_voice_pause():
    mod = _load_module()
    probs = iter(
        [
            0.0,  # pre-roll silence
            0.9,  # speech start
            0.8,  # speech continuation
            0.1,  # silence frame 1
            0.1,  # silence frame 2
            0.1,  # silence frame 3 -> pause reached (3 * 32 ms = 96 ms)
        ]
    )
    seg = mod.PauseSegmenter(
        prob_fn=lambda _frame: next(probs),
        pause_ms=96,
        min_speech_ms=64,
        pre_roll_ms=64,
        speech_pad_ms=0,
    )
    emitted = []
    for _ in range(5):
        assert seg.feed_frame(_frame()) is None
    result = seg.feed_frame(_frame())
    assert result is not None
    assert emitted == []
    # Includes pre-roll (1 frame) + two speech frames; trailing silence is trimmed.
    assert abs(result.duration_s - (3 * 512 / 16000)) < 0.02


def test_short_pause_does_not_split_and_no_timer_cut_for_long_speech():
    mod = _load_module()
    sequence = [0.9, 0.9, 0.1, 0.1, 0.9, 0.9, 0.1, 0.1, 0.1]
    probs = iter(sequence)
    seg = mod.PauseSegmenter(
        prob_fn=lambda _frame: next(probs),
        pause_ms=96,
        min_speech_ms=64,
        pre_roll_ms=32,
        speech_pad_ms=0,
    )
    results = [seg.feed_frame(_frame()) for _ in sequence]
    emitted = [r for r in results if r is not None]
    assert len(emitted) == 1

    # Continuous speech is never cut by a timer; it ends only when a pause arrives.
    state = {"mode": "speech", "count": 0}
    def prob(_frame):
        state["count"] += 1
        if state["count"] <= 200:
            return 0.95
        return 0.05

    seg2 = mod.PauseSegmenter(
        prob_fn=prob,
        pause_ms=96,
        min_speech_ms=64,
        pre_roll_ms=32,
        speech_pad_ms=0,
    )
    got = []
    for _ in range(200):
        got.extend([s for s in [seg2.feed_frame(_frame())] if s is not None])
    assert got == []
    for _ in range(3):
        s = seg2.feed_frame(_frame(0.0))
        if s is not None:
            got.append(s)
    assert len(got) == 1
    assert got[0].duration_s > 6.0


def test_load_dotenv_reads_without_overriding(tmp_path, monkeypatch):
    mod = _load_module()
    monkeypatch.delenv("AMBIENT_TEST_KEY", raising=False)
    env_file = tmp_path / ".env"
    env_file.write_text("# comment\nexport AMBIENT_TEST_KEY='abc123'\n", encoding="utf-8")
    mod.load_dotenv(env_file)
    assert __import__("os").environ["AMBIENT_TEST_KEY"] == "abc123"


def test_segmenter_flush_emits_pending_speech():
    mod = _load_module()
    probs = iter([0.9, 0.9, 0.9])
    seg = mod.PauseSegmenter(
        prob_fn=lambda _frame: next(probs),
        pause_ms=700,
        min_speech_ms=64,
        pre_roll_ms=32,
    )
    for _ in range(3):
        assert seg.feed_frame(_frame()) is None
    result = seg.flush()
    assert result is not None
    assert result.duration_s >= 3 * 512 / 16000 - 0.01
    assert seg.flush() is None
