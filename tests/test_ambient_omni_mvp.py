"""Unit tests for the standalone ambient audio-model MVP script (no model/GPU/mic)."""

from __future__ import annotations

import base64
import importlib.util
import io
import sys
import wave
from pathlib import Path

import numpy as np

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "ambient_omni_mvp.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("ambient_omni_mvp", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_parse_decision_accepts_json_and_fenced_json():
    mod = _load_module()
    raw = (
        '{"is_command": true, "command": "открой браузер", '
        '"transcript": "Компьютер, открой браузер", "confidence": 0.93, '
        '"reason": "прямая команда"}'
    )
    decision = mod.parse_decision(raw)
    assert decision["is_command"] is True
    assert decision["command"] == "открой браузер"
    assert decision["confidence"] == 0.93

    fenced = "```json\n" + raw + "\n```"
    assert mod.parse_decision(fenced)["is_command"] is True

    broken = mod.parse_decision("не json")
    assert broken["is_command"] is False
    assert broken["parse_error"] is True


def test_sanitize_command_strips_address_and_rejects_prompt_leak():
    mod = _load_module()
    assert (
        mod.sanitize_command("Компьютер, открой браузер", "Компьютер, открой браузер")
        == "открой браузер"
    )
    assert (
        mod.sanitize_command("MyDive, поставь таймер", "MyDive, поставь таймер")
        == "поставь таймер"
    )
    leaked = "готовая команда для Mydive без обращения (пустая строка, если is_command=false)"
    assert mod.sanitize_command(leaked, "Какая сегодня погода?") == "Какая сегодня погода?"
    assert mod.sanitize_command("", "запомни пароль") == "запомни пароль"


def test_encode_wav_base64_produces_16k_mono_pcm():
    mod = _load_module()
    samples = np.zeros(mod.SAMPLE_RATE // 2, dtype=np.float32)
    samples[100:200] = 0.25
    encoded = mod.encode_wav_base64(samples)
    raw = base64.b64decode(encoded)
    assert raw[:4] == b"RIFF"
    with wave.open(io.BytesIO(raw), "rb") as wf:
        assert wf.getnchannels() == 1
        assert wf.getsampwidth() == 2
        assert wf.getframerate() == 16000
        assert wf.getnframes() == samples.size


def test_energy_segmenter_emits_utterance_and_ignores_short_blip():
    mod = _load_module()
    block = mod.SAMPLE_RATE * mod.BLOCK_MS // 1000
    silence = np.zeros(block, dtype=np.float32)
    speech = np.full(block, 0.1, dtype=np.float32)

    seg = mod.EnergySegmenter(
        min_rms=0.012,
        silence_ms=200,
        min_speech_ms=120,
        pre_roll_ms=80,
        max_segment_s=5.0,
    )
    # Short blip below min_speech_ms must not emit anything.
    assert seg.feed(speech) is None
    assert seg.feed(silence) is None
    emitted = []
    for _ in range(10):
        result = seg.feed(silence)
        if result is not None:
            emitted.append(result)
    assert emitted == []

    # Real utterance followed by silence emits one segment.
    for _ in range(5):
        assert seg.feed(speech) is None
    result = None
    for _ in range(10):
        result = seg.feed(silence)
        if result is not None:
            break
    assert result is not None
    assert 0.15 <= result.duration_s <= 1.0
    assert np.max(np.abs(result.samples)) > 0.05
