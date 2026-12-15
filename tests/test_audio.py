import numpy as np

from mydive.audio.vad import Endpointer
from mydive.audio.wav import AudioClip, pcm16_to_float32


def make_chunk(amplitude: float, ms: int = 100, sr: int = 16000) -> np.ndarray:
    n = int(sr * ms / 1000)
    if amplitude == 0:
        return np.zeros(n, dtype=np.float32)
    return np.full(n, amplitude, dtype=np.float32)


def test_wav_roundtrip():
    t = np.arange(16000, dtype=np.float32) / 16000.0
    clip = AudioClip(0.5 * np.sin(2 * np.pi * 440 * t), 16000)
    wav = clip.to_wav_bytes()
    assert wav[:4] == b"RIFF"
    restored = AudioClip.from_wav_bytes(wav)
    assert restored.sample_rate == 16000
    assert len(restored.pcm) == len(clip.pcm)
    assert np.allclose(restored.pcm, clip.pcm, atol=2e-4)
    assert abs(restored.duration_s - 1.0) < 1e-6


def test_pcm16_conversion():
    raw = np.array([0, 16384, -16384, 32767, -32768], dtype="<i2").tobytes()
    arr = pcm16_to_float32(raw)
    assert arr.dtype == np.float32
    assert abs(arr[0]) < 1e-6
    assert abs(arr[1] - 0.5) < 1e-3
    assert abs(arr[2] + 0.5) < 1e-3
    assert arr[3] <= 1.0 and arr[4] >= -1.0
    assert pcm16_to_float32(b"").size == 0


def test_endpointer_records_until_silence():
    ep = Endpointer(silence_ms=500, min_speech_ms=200, pre_roll_ms=200, start_timeout_s=5)
    assert not ep.feed(make_chunk(0.0))  # before speech
    for _ in range(4):
        assert not ep.feed(make_chunk(0.3))
    assert ep.state == "speaking"
    for _ in range(4):
        assert not ep.feed(make_chunk(0.0))
    assert ep.state == "speaking"
    assert ep.feed(make_chunk(0.0)) is True
    assert ep.state == "done"
    clip = ep.clip()
    assert clip is not None
    assert clip.sample_rate == 16000
    assert clip.duration_s >= 0.8
    # pre-roll includes the leading silence chunk
    assert abs(float(clip.pcm[0])) < 1e-6


def test_endpointer_timeout_without_speech():
    ep = Endpointer(start_timeout_s=0.3, pre_roll_ms=100)
    finished = False
    for _ in range(4):
        finished = ep.feed(make_chunk(0.0)) or finished
    assert finished and ep.state == "timeout"
    assert ep.clip() is None


def test_endpointer_rejects_too_short_speech():
    ep = Endpointer(silence_ms=300, min_speech_ms=300)
    ep.feed(make_chunk(0.3))  # 100 ms of speech only
    for _ in range(3):
        ep.feed(make_chunk(0.0))
    assert ep.state == "done"
    assert ep.clip() is None


def test_endpointer_max_duration():
    ep = Endpointer(silence_ms=1000, min_speech_ms=100, max_duration_s=0.5)
    finished = False
    for _ in range(10):
        finished = ep.feed(make_chunk(0.3)) or finished
        if finished:
            break
    assert finished
    assert ep.state == "done"
    assert ep.clip() is not None
    assert ep.clip().duration_s <= 0.61


def test_endpointer_reset():
    ep = Endpointer(silence_ms=200, min_speech_ms=100)
    ep.feed(make_chunk(0.3))
    ep.feed(make_chunk(0.0))
    ep.feed(make_chunk(0.0))
    assert ep.finished
    ep.reset()
    assert not ep.finished
    assert ep.state == "waiting"
