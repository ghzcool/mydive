import json
import sys
import types
import zipfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import numpy as np
import pytest

from mydive.audio.wav import AudioClip
from mydive.config import Config, ConfigError
from mydive.models import install_wake_model_from_zip
from mydive.stt import create_stt
from mydive.stt.base import STTClient
from mydive.stt.local_whisper import LocalWhisperSTT
from mydive.stt.openai_transcribe import OpenAITranscribeSTT
from mydive.tts import create_tts
from mydive.tts.macvox import HAZEL_VOICE_ID, MacVoxTTS
from mydive.tts.openai_speech import OpenAISpeechTTS
from mydive.tts.voxcpm2 import VoxCPM2TTS
from mydive.wake import create_wake
from mydive.wake.vosk_wake import VoskWakeDetector, normalize_text


def make_clip(ms=100):
    return AudioClip(np.zeros(int(16000 * ms / 1000), dtype=np.float32), 16000)


class CustomSTT(STTClient):
    def __init__(self, options):
        self.options = options

    def transcribe(self, clip, language=None):
        return "custom"


# --- STT ---------------------------------------------------------------

def test_stt_openai_http():
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["path"] = request.url.path
        captured["body"] = request.content
        captured["auth"] = request.headers.get("authorization")
        return httpx.Response(200, json={"text": " привет мир "})

    stt = OpenAITranscribeSTT(
        {"base_url": "https://stt.test/v1", "model": "whisper-1", "api_key_env": "", "language": "ru"}
    )
    stt._client = httpx.Client(transport=httpx.MockTransport(handler))
    text = stt.transcribe(make_clip())
    assert text == "привет мир"
    assert captured["path"] == "/v1/audio/transcriptions"
    assert b'name="model"' in captured["body"] and b"whisper-1" in captured["body"]
    assert b'name="language"' in captured["body"] and b"ru" in captured["body"]
    assert b"audio/wav" in captured["body"]
    assert captured["auth"] is None


def test_stt_openai_requires_key(monkeypatch):
    monkeypatch.delenv("MISSING_STT_KEY", raising=False)
    with pytest.raises(ConfigError):
        OpenAITranscribeSTT(
            {"base_url": "https://stt.test/v1", "model": "whisper-1", "api_key_env": "MISSING_STT_KEY"}
        )


def test_stt_local_whisper_with_fake_model(monkeypatch, tmp_path: Path):
    created = {}

    class FakeWhisperModel:
        def __init__(self, model_name, device, compute_type, download_root):
            created.update(
                model_name=model_name, device=device, compute_type=compute_type, download_root=download_root
            )

        def transcribe(self, pcm, language, beam_size, vad_filter):
            created.update(language=language, beam_size=beam_size, length=len(pcm))
            segments = [SimpleNamespace(text=" Привет "), SimpleNamespace(text=" мир ")]
            return iter(segments), SimpleNamespace(language=language)

    fake_fw = types.ModuleType("faster_whisper")
    fake_fw.WhisperModel = FakeWhisperModel
    fake_ct2 = types.ModuleType("ctranslate2")
    fake_ct2.get_cuda_device_count = lambda: 1
    monkeypatch.setitem(sys.modules, "faster_whisper", fake_fw)
    monkeypatch.setitem(sys.modules, "ctranslate2", fake_ct2)

    stt = LocalWhisperSTT(
        {
            "model": "small",
            "device": "auto",
            "compute_type": "auto",
            "language": "ru",
            "download_root": "models/whisper",
            "_root": str(tmp_path),
        }
    )
    assert stt.transcribe(make_clip()) == "Привет мир"
    assert created["device"] == "cuda"
    assert created["compute_type"] == "float16"
    assert Path(created["download_root"]) == tmp_path / "models" / "whisper"
    assert created["language"] == "ru"
    assert created["length"] == 1600


def test_tinyasr_catalog_and_language_resolution():
    from mydive.stt import tinyasr_models as tm

    assert "en-ru-uk" in tm.TINYASR_MODEL_IDS
    assert tm.model_languages("en-ru-uk") == ("en", "ru", "uk")
    assert tm.resolve_model_id("", "ru") == "en-ru-uk"
    assert tm.resolve_model_id("auto", "de") == "fr-de"
    assert tm.resolve_model_id("en-ru-uk", "ru") == "en-ru-uk"
    assert tm.resolve_model_language("en-ru-uk", "ru") == "ru"
    assert tm.resolve_model_language("zh", "zh") == "zh-Hans"
    assert tm.resolve_model_language("en-ru-uk", "") is None
    assert tm.resolve_model_language("en-ru-uk", "auto") is None
    with pytest.raises(ValueError):
        tm.resolve_model_id("unknown-model", "ru")
    with pytest.raises(ValueError):
        tm.resolve_model_language("en-ru-uk", "de")
    assert "Русский" in tm.model_label("en-ru-uk")


def test_tinyasr_model_download_and_state(tmp_path: Path, monkeypatch):
    import gzip
    import hashlib
    import time

    from mydive.stt import tinyasr_models as tm

    payloads = {
        "fake-model": gzip.compress(b"fake tzf model data " * 20),
        "silero_vad": gzip.compress(b"fake vad onnx data " * 20),
        "tinylid": gzip.compress(b"fake tinylid data " * 20),
    }
    assets = {
        name: {
            "languages": ["xx", "yy"] if name == "fake-model" else [name],
            "format": "TZF7",
            "url": f"https://example.invalid/{name}.gz",
            "size": len(data),
            "sha256": hashlib.sha256(data).hexdigest(),
        }
        for name, data in payloads.items()
    }
    monkeypatch.setattr(tm, "TINYASR_ASSETS", assets)
    monkeypatch.setattr(tm, "TINYASR_MODEL_IDS", ("fake-model",))
    monkeypatch.setattr(tm, "DEFAULT_MODEL", "fake-model")
    with tm._LOCK:
        tm._STATES.clear()
        tm._KEY_LOCKS.clear()

    def fake_stream(asset, destination, progress=None):
        data = payloads[next(name for name, entry in assets.items() if entry["url"] == asset["url"])]
        midpoint = max(1, len(data) // 2)
        with destination.open("wb") as fh:
            fh.write(data[:midpoint])
            if progress is not None:
                progress(midpoint)
            fh.write(data[midpoint:])
            if progress is not None:
                progress(len(data))

    monkeypatch.setattr(tm, "_stream_download", fake_stream)
    root = tmp_path / "tinyasr"
    missing = tm.get_state(root, "fake-model", "xx")
    assert missing["state"] == "missing" and missing["total"] > 0
    started = tm.start_download(root, "fake-model", "xx")
    assert started["state"] in {"downloading", "ready"}
    deadline = time.time() + 3.0
    while time.time() < deadline and tm.get_state(root, "fake-model", "xx")["state"] != "ready":
        time.sleep(0.01)
    ready = tm.get_state(root, "fake-model", "xx")
    assert ready["state"] == "ready" and ready["path"].endswith("fake-model.tzf")
    assert (root / "fake-model.tzf").read_bytes().startswith(b"fake tzf")
    assert (root / "silero_vad.onnx").is_file()
    assert not (root / "tinylid.bin").exists()
    paths = tm.installed_model_paths(root, "fake-model", "xx")
    assert paths and paths["asr"].endswith("fake-model.tzf")

    # Auto language needs tinylid as well.
    paths_auto = tm.ensure_downloaded(root, "fake-model", "")
    assert paths_auto["tinylid"].endswith("tinylid.bin")
    assert (root / "tinylid.bin").is_file()


def test_tinyasr_stt_uses_native_engine_and_auto_language(tmp_path: Path, monkeypatch):
    from mydive.stt import tinyasr_models as tm
    from mydive.stt import tinyasr_native as tn

    calls: list[dict[str, Any]] = []

    class FakeEngine:
        def __init__(self, library_path):
            calls.append({"library": str(library_path)})

        def load_model(self, asr, vad, *, threads=0, tinylid_path=None):
            calls[-1].update(asr=str(asr), vad=str(vad), threads=threads, tinylid=str(tinylid_path or ""))

        def transcribe(self, pcm, language=None, *, beam=0):
            calls[-1].update(pcm_len=len(pcm), language=language, beam=beam)
            return " привет   мир "

        def close(self):
            calls[-1]["closed"] = True

    monkeypatch.setattr(
        tm,
        "ensure_downloaded",
        lambda root, model, language=None: {
            "asr": str(tmp_path / "model.tzf"),
            "vad": str(tmp_path / "silero_vad.onnx"),
            "tinylid": str(tmp_path / "tinylid.bin"),
            "model": "en-ru-uk",
            "language": "ru" if language else "",
        },
    )
    monkeypatch.setattr(tn, "TinyAsrEngine", FakeEngine)
    monkeypatch.setattr(tn, "find_tinyasr_library", lambda root: tmp_path / "tinyasr.dll")
    (tmp_path / "tinyasr.dll").write_bytes(b"fake dll")

    cfg = Config(
        {
            "stt": {
                "active": "tinyasr",
                "tinyasr": {
                    "model": "en-ru-uk",
                    "language": "ru",
                    "threads": 2,
                    "download_root": "models/tinyasr",
                },
            }
        },
        tmp_path,
    )
    stt = create_stt(cfg)
    assert isinstance(stt, tn.TinyAsrSTT)
    assert stt.transcribe(make_clip()) == "привет мир"
    assert calls[-1]["library"] == str(tmp_path / "tinyasr.dll")
    assert calls[-1]["threads"] == 2
    assert calls[-1]["language"] == "ru"
    assert calls[-1]["tinylid"] == ""
    assert calls[-1]["pcm_len"] == 1600

    cfg_auto = Config(
        {
            "stt": {
                "active": "tinyasr",
                "tinyasr": {"model": "en-ru-uk", "language": "", "threads": 0},
            }
        },
        tmp_path,
    )
    stt_auto = create_stt(cfg_auto)
    assert stt_auto.transcribe(make_clip()) == "привет мир"
    assert calls[-1]["language"] is None
    assert calls[-1]["tinylid"].endswith("tinylid.bin")
    stt_auto.close()


def test_tinyasr_wake_detector_matches_phrase_and_auto_selects_with_tinyasr_stt(
    tmp_path: Path, monkeypatch
):
    import mydive.wake as wake_pkg
    import mydive.wake.tinyasr_wake as tw

    events_seq = [
        [{"type": "partial", "open": [{"text": "Компьютер."}], "tail": []}],
        [{"type": "partial", "open": [{"text": "Компьютер,"}, {"text": "открой"}], "tail": []}],
    ]

    class FakeEngine:
        def __init__(self, library_path):
            self.library_path = library_path
            self.loaded = None
            self.start_calls = 0
            self.closed = 0
            self.push_calls = 0

        def load_model(self, asr, vad, *, threads=0, tinylid_path=None):
            self.loaded = (str(asr), str(vad), threads)

        def _match_language(self, language):
            return language

        def start_stream(self, language=None, *, beam=0, low_cpu=False):
            self.start_calls += 1
            self.language = language

        def push_stream(self, pcm):
            self.push_calls += 1
            return events_seq.pop(0) if events_seq else []

        def close_stream(self):
            pass

        def close(self):
            self.closed += 1

    monkeypatch.setattr(tw, "TinyAsrEngine", FakeEngine)
    monkeypatch.setattr(tw, "find_tinyasr_library", lambda root: tmp_path / "tinyasr.dll")
    monkeypatch.setattr(
        tw.tm,
        "ensure_downloaded",
        lambda root, model, language=None: {
            "asr": str(tmp_path / "en-ru-uk.tzf"),
            "vad": str(tmp_path / "silero_vad.onnx"),
            "model": model,
            "language": language or "",
        },
    )
    detector = tw.TinyAsrWakeDetector(
        {
            "phrase": "компьютер",
            "aliases": ["комп"],
            "model": "en-ru-uk",
            "language": "ru",
            "threads": 2,
            "download_root": "models/tinyasr",
            "_root": str(tmp_path),
        }
    )
    assert detector.language == "ru"
    assert detector._engine.loaded[2] == 2
    pcm = b"\x00\x00" * 800
    assert detector.feed(pcm) is True
    assert detector._engine.start_calls == 2  # reset starts a fresh stream
    assert detector.feed(pcm) is True  # alias/partial with "компьютер" also matches
    detector.close()

    # create_wake picks TinyASR automatically when TinyASR is the active STT.
    chosen: list[dict[str, Any]] = []

    class FakeWake:
        def __init__(self, options):
            chosen.append(dict(options))

        def reset(self):
            pass

        def feed(self, pcm):
            return False

    monkeypatch.setitem(wake_pkg.BUILTINS, "tinyasr", FakeWake)
    cfg = Config(
        {
            "stt": {
                "active": "tinyasr",
                "tinyasr": {"model": "en-ru-uk", "language": "ru", "threads": 2},
            },
            "wake": {"vosk": {"phrase": "компьютер", "aliases": ["комп"], "model_path": "models/x"}},
        },
        tmp_path,
    )
    result = wake_pkg.create_wake(cfg)
    assert isinstance(result, FakeWake)
    assert chosen and chosen[-1]["model"] == "en-ru-uk"
    assert chosen[-1]["phrase"] == "компьютер"
    assert chosen[-1]["aliases"] == ["комп"]


def test_find_tinyasr_library_from_extracted_dependency_pack(tmp_path: Path, monkeypatch):
    from mydive.stt.tinyasr_native import find_tinyasr_library

    monkeypatch.delenv("MYDIVE_TINYASR_DLL", raising=False)
    pack = tmp_path / "deps" / "_extracted" / "tinyasr-1-2"
    pack.mkdir(parents=True)
    dll = pack / "tinyasr.dll"
    dll.write_bytes(b"fake")
    (pack / ".ready").write_text("ok", encoding="utf-8")
    assert find_tinyasr_library(tmp_path) == dll


def test_stt_factory_and_custom(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("MYDIVE_STT_TEST_KEY", "k")

    # Expose this test module under a stable importable name as a dotted target.
    monkeypatch.setitem(sys.modules, "mydive_test_custom_stt", sys.modules[__name__])
    module_path = "mydive_test_custom_stt:CustomSTT"
    cfg = Config(
        {
            "stt": {
                "active": "openai",
                "openai": {
                    "base_url": "https://stt.test/v1",
                    "model": "whisper-1",
                    "api_key_env": "MYDIVE_STT_TEST_KEY",
                },
                "local_whisper": {"model": "small"},
            }
        },
        tmp_path,
    )
    assert isinstance(create_stt(cfg), OpenAITranscribeSTT)
    assert isinstance(create_stt(cfg, "local_whisper"), LocalWhisperSTT)
    cfg_custom = Config({"stt": {"active": module_path, "custom": {"x": 1}}}, tmp_path)
    obj = create_stt(cfg_custom)
    assert isinstance(obj, CustomSTT) and obj.options["x"] == 1


# --- TTS ---------------------------------------------------------------

def test_macvox_synthesize_with_mock_transport(monkeypatch):
    monkeypatch.setenv("MYDIVE_MACVOX_KEY", "secret")
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path, request.headers.get("x-api-key")))
        if request.url.path == "/api/voices":
            return httpx.Response(200, json={"voices": [{"id": "v-1", "name": "hazel"}, {"id": "v-2", "name": "bob"}]})
        if request.url.path == "/api/tts":
            body = json.loads(request.content)
            assert body["text"] == "привет"
            assert body["voiceId"] == "v-1"
            assert body["mode"] == "clone"
            assert body["format"] == "wav"
            return httpx.Response(200, content=b"RIFFfakewav")
        return httpx.Response(404)

    tts = MacVoxTTS(
        {
            "base_url": "http://macvox.test",
            "voice": "hazel",
            "mode": "clone",
            "format": "wav",
            "api_key_env": "MYDIVE_MACVOX_KEY",
        }
    )
    tts._client = httpx.Client(transport=httpx.MockTransport(handler), headers=tts._headers())
    assert tts.synthesize("привет") == b"RIFFfakewav"
    assert ("GET", "/api/voices", "secret") in seen
    assert ("POST", "/api/tts", "secret") in seen
    # Voice resolution is cached.
    assert tts.synthesize("привет", voice="hazel") == b"RIFFfakewav"
    assert seen.count(("GET", "/api/voices", "secret")) == 1


def test_macvox_falls_back_to_known_hazel_id():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/voices":
            return httpx.Response(500)
        body = json.loads(request.content)
        assert body["voiceId"] == HAZEL_VOICE_ID
        return httpx.Response(200, content=b"RIFFok")

    tts = MacVoxTTS({"base_url": "http://macvox.test", "voice": "hazel", "api_key_env": ""})
    tts._client = httpx.Client(transport=httpx.MockTransport(handler))
    assert tts.synthesize("hi") == b"RIFFok"
    # Unknown voice with unreachable server raises.
    tts2 = MacVoxTTS({"base_url": "http://macvox.test", "voice": "unknown", "api_key_env": ""})
    tts2._client = httpx.Client(transport=httpx.MockTransport(handler))
    with pytest.raises(RuntimeError):
        tts2.synthesize("hi")


def test_macvox_http_error():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, text="bad request")

    tts = MacVoxTTS({"base_url": "http://macvox.test", "voice": "hazel", "api_key_env": ""})
    tts._voice_ids["hazel"] = HAZEL_VOICE_ID
    tts._client = httpx.Client(transport=httpx.MockTransport(handler))
    with pytest.raises(RuntimeError):
        tts.synthesize("hi")


def test_voxcpm2_uses_script_and_reads_wav(monkeypatch, tmp_path: Path):
    script = tmp_path / "fake speak.ps1"
    script.write_text("# fake", encoding="utf-8")
    wav = AudioClip(np.zeros(1600, dtype=np.float32), 16000).to_wav_bytes()
    captured = {}

    def fake_run(cmd, capture_output, timeout, **kwargs):
        captured["cmd"] = cmd
        text_path = Path(cmd[cmd.index("-Path") + 1])
        out_path = Path(cmd[cmd.index("-Out") + 1])
        captured["text"] = text_path.read_text(encoding="utf-8")
        out_path.write_bytes(wav)
        return SimpleNamespace(returncode=0, stdout=b"", stderr=b"")

    monkeypatch.setattr("mydive.tts.voxcpm2.subprocess.run", fake_run)
    tts = VoxCPM2TTS(
        {"script_path": str(script), "mode": "design", "description": "calm voice", "timeout_s": 30}
    )
    assert tts.synthesize("привет") == wav
    cmd = captured["cmd"]
    assert "-NoPlay" in cmd and "-Quiet" in cmd
    assert cmd[cmd.index("-Mode") + 1] == "design"
    assert cmd[cmd.index("-Description") + 1] == "calm voice"
    assert captured["text"] == "привет"


def test_voxcpm2_error_and_missing_script(tmp_path: Path, monkeypatch):
    script = tmp_path / "fake.ps1"
    script.write_text("# fake", encoding="utf-8")
    monkeypatch.setattr(
        "mydive.tts.voxcpm2.subprocess.run",
        lambda *a, **k: SimpleNamespace(returncode=1, stdout=b"", stderr=b"boom"),
    )
    tts = VoxCPM2TTS({"script_path": str(script)})
    with pytest.raises(RuntimeError, match="failed"):
        tts.synthesize("hi")
    missing = VoxCPM2TTS({"script_path": str(tmp_path / "missing.ps1")})
    with pytest.raises(RuntimeError, match="not found"):
        missing.synthesize("hi")


def test_openai_speech_http():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["path"] = request.url.path
        seen["auth"] = request.headers.get("authorization")
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, content=b"RIFFwav")

    tts = OpenAISpeechTTS(
        {
            "base_url": "https://tts.test/v1",
            "model": "tts-1",
            "voice": "alloy",
            "api_key_env": "",
            "response_format": "wav",
        }
    )
    tts._client = httpx.Client(transport=httpx.MockTransport(handler))
    assert tts.synthesize("hello") == b"RIFFwav"
    assert seen["path"] == "/v1/audio/speech"
    assert seen["body"] == {"model": "tts-1", "voice": "alloy", "input": "hello", "response_format": "wav"}
    assert seen["auth"] is None


def test_tts_factory_switching(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    cfg = Config(
        {
            "tts": {
                "active": "macvox",
                "macvox": {"base_url": "http://macvox.test", "voice": "hazel", "api_key_env": ""},
                "voxcpm2": {"script_path": "x.ps1"},
            }
        },
        tmp_path,
    )
    assert isinstance(create_tts(cfg), MacVoxTTS)
    cfg.data["tts"]["active"] = "voxcpm2"
    assert isinstance(create_tts(cfg), VoxCPM2TTS)
    with pytest.raises(ValueError):
        create_tts(cfg, "nope")


# --- Wake word ---------------------------------------------------------

def test_normalize_text():
    assert normalize_text("  Привет,  Ёжик! ") == "привет ежик"


def test_vosk_wake_detection(monkeypatch, tmp_path: Path):
    model_dir = tmp_path / "models" / "vosk-test"
    model_dir.mkdir(parents=True)
    (model_dir / "conf").mkdir()

    state = {"partials": []}

    class FakeRecognizer:
        def __init__(self, model, rate):
            self.last = ""

        def AcceptWaveform(self, chunk):
            self.last = state["partials"].pop(0) if state["partials"] else ""
            return False

        def PartialResult(self):
            return json.dumps({"partial": self.last})

        def Result(self):
            return json.dumps({"text": self.last})

    fake_vosk = types.ModuleType("vosk")
    fake_vosk.SetLogLevel = lambda level: None
    fake_vosk.Model = lambda path: object()
    fake_vosk.KaldiRecognizer = FakeRecognizer
    monkeypatch.setitem(sys.modules, "vosk", fake_vosk)

    detector = VoskWakeDetector(
        {"model_path": "models/vosk-test", "_root": str(tmp_path), "aliases": ["алиса", "алис"], "sample_rate": 16000}
    )
    assert detector._matches("Алиса, привет")
    # The configured phrase always matches even if aliases don't include it.
    detector2 = VoskWakeDetector(
        {"model_path": "models/vosk-test", "_root": str(tmp_path), "phrase": "джарвис", "aliases": ["алиса"], "sample_rate": 16000}
    )
    assert detector2._matches("Джарвис, открой ютуб")
    assert detector2._matches("алиса")
    state["partials"] = ["", "али", "алиса", "другое"]
    results = [detector.feed(b"\x00\x00") for _ in range(4)]
    assert results == [False, False, True, False]
    # After detection the recognizer was reset; a full Result phrase matches too.
    detector.reset()
    state["partials"] = ["привет алиса"]
    assert detector.feed(b"\x00\x00") is True
    assert detector._matches("Привет, Алиса!") is True
    assert detector._matches("привет") is False


def test_vosk_wake_multiword_fuzzy_vocab_grammar_and_unsupported_phrase(monkeypatch, tmp_path: Path):
    model_dir = tmp_path / "models" / "vosk-test"
    model_dir.mkdir(parents=True)
    (model_dir / "conf").mkdir()
    created: list[Any] = []

    class FakeModel:
        def vosk_model_find_word(self, word: str) -> int:
            return {"эй": 1, "алиса": 2, "компьютер": 3, "алис": 4}.get(word, -1)

    class FakeRecognizer:
        def __init__(self, model, rate, grammar=None):
            self.grammar = grammar
            self.last = ""
            created.append(self)

        def AcceptWaveform(self, chunk):
            return False

        def PartialResult(self):
            return json.dumps({"partial": self.last})

        def Result(self):
            return json.dumps({"text": self.last})

    fake_vosk = types.ModuleType("vosk")
    fake_vosk.SetLogLevel = lambda level: None
    fake_vosk.Model = lambda path: FakeModel()
    fake_vosk.KaldiRecognizer = FakeRecognizer
    monkeypatch.setitem(sys.modules, "vosk", fake_vosk)

    detector = VoskWakeDetector(
        {
            "model_path": "models/vosk-test",
            "_root": str(tmp_path),
            "phrase": "эй алиса",
            "aliases": ["компьютер", "алиса"],
            "sample_rate": 16000,
        }
    )
    assert detector.aliases == ["эй алиса", "компьютер", "алиса"]
    assert detector.unsupported_words == []
    assert detector._grammar == ["эй алиса", "компьютер", "алиса"]
    assert json.loads(created[-1].grammar) == ["эй алиса", "компьютер", "алиса", "[unk]"]
    assert detector._matches("эй, Алиса, открой ютуб") is True
    assert detector._matches("Алиса, включи музыку") is True
    assert detector._matches("Алисы, привет") is True  # one-edit fuzzy match
    assert detector._matches("эй привет") is False

    # If the new phrase contains a word unknown to the Vosk model, do not lock
    # the recognizer to the old supported alias (otherwise only it would work).
    detector2 = VoskWakeDetector(
        {
            "model_path": "models/vosk-test",
            "_root": str(tmp_path),
            "phrase": "джарвис",
            "aliases": ["компьютер"],
            "sample_rate": 16000,
        }
    )
    assert detector2.unsupported_words == ["джарвис"]
    assert detector2._grammar == []
    assert created[-1].grammar is None
    assert detector2._matches("Джарвис, открой ютуб") is True
    assert detector2._matches("компьютер") is True


def test_voice_strip_multiword_wake_prefix_and_first_letter_alias():
    from mydive.runtime.voice import VoiceAssistant

    class MultiWake:
        aliases = ["эй алиса", "компьютер"]

    helper = object.__new__(VoiceAssistant)
    helper.wake = MultiWake()
    assert helper._strip_wake_prefix("Эй, Алиса, открой ютуб") == "открой ютуб"
    assert helper._strip_wake_prefix("эй алиса стоп") == "стоп"
    assert helper._strip_wake_prefix("компьютер, стоп") == "стоп"
    assert helper._strip_wake_prefix("открой ютуб") == "открой ютуб"


def test_vosk_wake_missing_model(tmp_path: Path):
    with pytest.raises(RuntimeError, match="download-models"):
        VoskWakeDetector({"model_path": "models/missing", "_root": str(tmp_path)})


def test_wake_factory(tmp_path: Path, monkeypatch):
    cfg = Config.load(tmp_path / "missing.toml") if False else Config({"wake": {"active": "vosk", "vosk": {"model_path": "m"}}}, tmp_path)
    import mydive.wake as wake_pkg

    assert wake_pkg.create_wake is create_wake
    with pytest.raises(RuntimeError):
        create_wake(cfg)
    assert "vosk" in wake_pkg.BUILTINS


# --- Model install ------------------------------------------------------

def test_install_wake_model_from_zip(tmp_path: Path):
    zip_path = tmp_path / "model.zip"
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr("vosk-model-small-ru-0.22/conf/model.conf", "x")
        zf.writestr("vosk-model-small-ru-0.22/README", "readme")
    cfg = Config({"wake": {"vosk": {"model_path": "models/vosk-model-small-ru-0.22"}}}, tmp_path)
    dest = install_wake_model_from_zip(cfg, zip_path)
    assert dest == tmp_path / "models" / "vosk-model-small-ru-0.22"
    assert (dest / "conf" / "model.conf").is_file()
    # Second call is a no-op.
    assert install_wake_model_from_zip(cfg, zip_path) == dest


def test_wake_model_presets_download_and_state(tmp_path: Path, monkeypatch):
    import io

    from mydive import models as wake_models

    cfg = Config({"wake": {"vosk": {"model_path": "models/vosk-model-small-ru-0.22"}}}, tmp_path)
    # Presets expose both full Russian models alongside the fast default.
    paths = [item["path"] for item in wake_models.VOSK_WAKE_MODELS]
    assert "models/vosk-model-small-ru-0.22" in paths
    assert "models/vosk-model-ru-0.22" in paths
    assert "models/vosk-model-ru-0.42" in paths
    assert wake_models.wake_model_preset("models/vosk-model-ru-0.42")["name"] == "vosk-model-ru-0.42"
    assert wake_models.resolve_wake_model_path("ru-0.42") == "models/vosk-model-ru-0.42"
    assert wake_models.resolve_wake_model_path("small") == "models/vosk-model-small-ru-0.22"
    assert wake_models.wake_model_download_state(cfg, "models/vosk-model-ru-0.42")["state"] == "missing"

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zf:
        zf.writestr("vosk-model-ru-0.42/conf/model.conf", "x")
        zf.writestr("vosk-model-ru-0.42/am/final.mdl", "x")
    zip_bytes = buffer.getvalue()
    requested: list[str] = []

    class FakeResponse:
        status_code = 200

        def __init__(self, data: bytes):
            self.data = data
            self.headers = {"content-length": str(len(data))}

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def raise_for_status(self):
            return None

        def iter_bytes(self, chunk_size: int = 0):
            step = chunk_size or len(self.data)
            for offset in range(0, len(self.data), step):
                yield self.data[offset : offset + step]

    def fake_stream(method: str, url: str, **kwargs):
        requested.append(url)
        return FakeResponse(zip_bytes)

    monkeypatch.setattr(httpx, "stream", fake_stream)
    progress: list[tuple[int, int]] = []
    assert wake_models.download_wake_model(
        cfg,
        target="wake",
        model_path="models/vosk-model-ru-0.42",
        quiet=True,
        progress=lambda done, total: progress.append((done, total)),
    ) == 0
    assert requested == ["https://alphacephei.com/vosk/models/vosk-model-ru-0.42.zip"]
    assert progress[-1] == (len(zip_bytes), len(zip_bytes))
    installed = tmp_path / "models" / "vosk-model-ru-0.42"
    assert (installed / "conf" / "model.conf").is_file()
    state = wake_models.wake_model_download_state(cfg, "models/vosk-model-ru-0.42")
    assert state["state"] == "ready" and state["path"] == str(installed)
    # The existing default model stays untouched when downloading another preset.
    assert not (tmp_path / "models" / "vosk-model-small-ru-0.22").exists()
