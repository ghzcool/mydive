"""Tests for the OpenRouter TTS provider and the on-the-fly `speak` tool."""

from __future__ import annotations

import io
import os
import shutil
import wave
from pathlib import Path
from typing import Any

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image

from mydive.config import Config
from mydive.tools.base import ToolRegistry
from mydive.tools.settings import SettingsTool
from mydive.tools.speak import SpeakTool
from mydive.tts.openrouter import OpenRouterTTS


def _wav_bytes(frames: int = 400, rate: int = 16000) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        wav.writeframes(b"\x00\x00" * frames)
    return buffer.getvalue()


def _png_bytes(width: int = 16, height: int = 16) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (width, height), "blue").save(buffer, format="PNG")
    return buffer.getvalue()


def _write_sample_refs(tmp_path: Path) -> tuple[Path, Path]:
    audio = tmp_path / "sample.wav"
    audio.write_bytes(_wav_bytes(200, 16000))
    image = tmp_path / "face.png"
    image.write_bytes(_png_bytes())
    return audio, image


def test_openrouter_tts_payload_pcm_wrapped_as_wav(monkeypatch, tmp_path: Path):
    import httpx

    monkeypatch.setenv("MYDIVE_TEST_OPENROUTER_KEY", "secret-key")
    audio_ref, image_ref = _write_sample_refs(tmp_path)
    raw_pcm = b"\x01\x00\x02\x00\x03\x00\x04\x00"
    recorded: dict[str, Any] = {}

    class FakeResponse:
        status_code = 200
        content = raw_pcm
        headers = {"content-type": "audio/pcm", "X-Generation-Id": "gen-tts-1"}
        text = ""

    class FakeClient:
        def __init__(self, **kwargs):
            recorded["client_kwargs"] = kwargs

        def post(self, url, json=None):
            recorded["post"] = (url, dict(json or {}))
            return FakeResponse()

        def close(self):
            recorded["closed"] = True

    monkeypatch.setattr(httpx, "Client", FakeClient)
    client = OpenRouterTTS(
        {
            "_root": str(tmp_path),
            "base_url": "https://example.test/api/v1/",
            "model": "fish-audio/s3-pro:free",
            "api_key_env": "MYDIVE_TEST_OPENROUTER_KEY",
            "voice": "ready-voice",
            "instructions": "говори тепло",
            "reference_audio": str(audio_ref),
            "reference_text": "привет это образец",
            "reference_image": str(image_ref),
            "speed": 1.25,
            "sample_rate": 44100,
            "timeout_s": 30,
        }
    )
    wav_bytes = client.synthesize("Привет, мир!")
    assert wav_bytes[:4] == b"RIFF"
    with wave.open(io.BytesIO(wav_bytes), "rb") as wav:
        assert wav.getnchannels() == 1
        assert wav.getsampwidth() == 2
        assert wav.getframerate() == 44100
        assert wav.getnframes() == 4
        assert wav.readframes(4) == raw_pcm
    url, payload = recorded["post"]
    assert url == "https://example.test/api/v1/audio/speech"
    assert payload["model"] == "fish-audio/s3-pro:free"
    assert payload["input"] == "Привет, мир!"
    assert payload["response_format"] == "pcm"
    assert payload["voice"] == "ready-voice"
    assert payload["instructions"] == "говори тепло"
    assert payload["speed"] == 1.25
    refs = payload["input_references"]
    assert len(refs) == 3
    assert refs[0]["type"] == "input_audio"
    assert refs[0]["input_audio"]["data"].startswith("data:audio/wav;base64,")
    assert refs[1] == {"type": "text", "text": "привет это образец"}
    assert refs[2]["type"] == "image_url"
    assert refs[2]["image_url"]["url"].startswith("data:image/png;base64,")
    assert client.last_generation_id == "gen-tts-1"
    client.close()
    assert recorded.get("closed") is True


def test_openrouter_tts_per_call_overrides_urls_turns_and_errors(monkeypatch, tmp_path: Path):
    import httpx

    monkeypatch.setenv("MYDIVE_TEST_OPENROUTER_KEY", "secret-key")
    raw_pcm = b"\x00\x00\x01\x00" * 10
    posts: list[dict[str, Any]] = []
    response_state: dict[str, Any] = {"status": 200, "content": raw_pcm, "headers": {"content-type": "audio/pcm"}}

    class FakeResponse:
        def __init__(self):
            self.status_code = response_state["status"]
            self.content = response_state.get("content", b"")
            self.headers = dict(response_state.get("headers", {}))
            self.text = response_state.get("text", "")

        def json(self):
            return response_state.get("json", {})

    class FakeClient:
        def __init__(self, **kwargs):
            pass

        def post(self, url, json=None):
            posts.append(dict(json or {}))
            return FakeResponse()

        def close(self):
            pass

    monkeypatch.setattr(httpx, "Client", FakeClient)
    client = OpenRouterTTS(
        {
            "_root": str(tmp_path),
            "model": "fish-audio/s2.1-pro-free:free",
            "api_key_env": "MYDIVE_TEST_OPENROUTER_KEY",
            "voice": "",
        }
    )
    # URL references and a custom model for this call.
    client.synthesize_with_options(
        "Hello",
        model="heygen/heygen-voice-1-turbo:free",
        voice="nadine",
        reference_audio="https://example.com/ref.mp3",
        reference_image="https://example.com/scene.jpg",
    )
    payload = posts[-1]
    assert payload["model"] == "heygen/heygen-voice-1-turbo:free"
    assert payload["voice"] == "nadine"
    assert payload["input_references"] == [
        {"type": "input_audio", "input_audio": {"url": "https://example.com/ref.mp3"}},
        {"type": "image_url", "image_url": {"url": "https://example.com/scene.jpg"}},
    ]
    assert "speed" not in payload and "instructions" not in payload

    # Multi-speaker turns for Fish Audio.
    client.synthesize_with_options(
        "",
        model="fish-audio/s3-pro:free",
        turns=[
            {"text": "Привет!", "voice": "ann", "instructions": "радостно"},
            {"text": "Здравствуйте.", "instructions": "спокойно"},
        ],
    )
    payload = posts[-1]
    assert payload["input"] == [
        {"text": "Привет!", "voice": "ann", "instructions": "радостно"},
        {"text": "Здравствуйте.", "instructions": "спокойно"},
    ]
    assert "input_references" not in payload

    with pytest.raises(ValueError, match="HeyGen"):
        client.synthesize_with_options("hi", model="heygen/heygen-voice-1-turbo:free", speed=1.3)
    with pytest.raises(ValueError, match="empty"):
        client.synthesize_with_options("   ")

    response_state.update(
        {
            "status": 400,
            "content": b"",
            "text": '{"error":{"message":"invalid reference"}}',
            "json": {"error": {"message": "invalid reference"}},
        }
    )
    with pytest.raises(RuntimeError, match="invalid reference"):
        client.synthesize("broken")

    monkeypatch.delenv("MYDIVE_MISSING_OPENROUTER_KEY", raising=False)
    with pytest.raises(Exception):
        OpenRouterTTS({"model": "fish-audio/s3-pro:free", "api_key_env": "MYDIVE_MISSING_OPENROUTER_KEY"})


class _FakeTTS:
    def __init__(self, name: str = "openrouter"):
        self.name = name
        self.model = "fish-audio/s3-pro:free"
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.closed = False

    def synthesize_with_options(self, text: str, **options: Any) -> bytes:
        self.calls.append((text, dict(options)))
        return _wav_bytes(800, 16000)

    def synthesize(self, text: str, voice: str | None = None) -> bytes:
        return self.synthesize_with_options(text, voice=voice)

    def close(self) -> None:
        self.closed = True


class _FakePlayer:
    def __init__(self):
        self.played: list[bytes] = []
        self.begins = 0
        self.stopped = 0

    def begin(self) -> None:
        self.begins += 1

    def play_wav_bytes(self, wav: bytes) -> None:
        self.played.append(wav)

    def stop(self) -> None:
        self.stopped += 1


def test_speak_tool_on_the_fly_options_playback_and_saving(tmp_path: Path):
    fake = _FakeTTS()
    player = _FakePlayer()
    factory_names: list[str] = []

    def factory(name: str):
        factory_names.append(name)
        return fake

    tool = SpeakTool(
        {
            "_root": str(tmp_path),
            "_tts_factory": factory,
            "_player_factory": lambda: player,
        }
    )
    result = tool.run(
        text="Привет, я персонаж!",
        provider="openrouter",
        voice="nadine",
        instructions="говори радостно и быстро",
        model="heygen/heygen-voice-1-turbo:free",
        reference_audio="refs/sample.wav",
        reference_text="привет",
        reference_image="refs/face.png",
        speed=1.1,
        output_path=str(tmp_path / "out" / "line.wav"),
    )
    assert not result.is_error
    assert factory_names == ["openrouter"]
    text, options = fake.calls[-1]
    assert text == "Привет, я персонаж!"
    assert options["voice"] == "nadine"
    assert options["instructions"] == "говори радостно и быстро"
    assert options["model"] == "heygen/heygen-voice-1-turbo:free"
    assert options["reference_audio"] == "refs/sample.wav"
    assert options["reference_text"] == "привет"
    assert options["reference_image"] == "refs/face.png"
    assert options["speed"] == 1.1
    assert player.begins == 1 and len(player.played) == 1
    assert (tmp_path / "out" / "line.wav").is_file()
    assert "Played aloud." in result.text and "Saved:" in result.text
    assert "openrouter" in result.text

    # Multi-speaker turns, no playback, auto-saved WAV.
    turns_result = tool.run(
        turns=[
            {"text": "Привет!", "voice": "ann"},
            {"text": "Пока!", "instructions": "грустно"},
        ],
        provider="openrouter",
        play=False,
    )
    assert not turns_result.is_error
    text, options = fake.calls[-1]
    assert text == ""
    assert options["turns"][0]["voice"] == "ann"
    assert "Playback skipped." in turns_result.text and "Saved:" in turns_result.text
    assert len(list((tmp_path / "artifacts" / "audio").glob("*.wav"))) == 1
    assert len(player.played) == 1

    with pytest.raises(ValueError, match="either text or turns"):
        tool.run(text="a", turns=[{"text": "b"}])
    with pytest.raises(ValueError, match="text or turns is required"):
        tool.run(text="  ")
    tool.close()
    assert fake.closed is True


def test_speak_tool_registered_and_settings_openrouter_tts(tmp_path: Path):
    from mydive.tools import build_default_registry

    cfg = Config(
        {
            "images": {"enabled": True},
            "tools": {
                "disabled": [
                    "browser",
                    "opencode",
                    "shell",
                    "screenshot",
                    "screenshot_area",
                    "mouse",
                    "keyboard",
                    "windows",
                    "system",
                    "input_queue",
                    "automations",
                ]
            },
        },
        tmp_path,
    )
    registry = build_default_registry(cfg)
    assert isinstance(registry.get("speak"), SpeakTool)

    source = Path(__file__).resolve().parents[1] / "config.toml"
    config_path = tmp_path / "config.toml"
    config_path.write_text(source.read_text(encoding="utf-8"), encoding="utf-8")
    default_cfg = Config.load(config_path)
    assert default_cfg.get("tts.openrouter.model") == "fish-audio/s3-pro:free"
    tool = SettingsTool({"_root": str(tmp_path), "_config_path": str(config_path)})
    result = tool.run(
        action="set",
        changes={
            "tts.active": "openrouter",
            "tts.openrouter.model": "heygen/heygen-voice-1-turbo:free",
            "tts.openrouter.voice": "nadine",
            "tts.openrouter.instructions": "говори шёпотом",
            "tts.openrouter.reference_audio": "refs/sample.wav",
            "tts.openrouter.reference_text": "привет",
            "tts.openrouter.reference_image": "refs/face.png",
            "tts.openrouter.speed": 1.25,
            "tts.openrouter.sample_rate": 24000,
        },
    )
    assert not result.is_error
    saved = Config.load(config_path)
    assert saved.get("tts.active") == "openrouter"
    assert saved.get("tts.openrouter.model") == "heygen/heygen-voice-1-turbo:free"
    assert saved.get("tts.openrouter.voice") == "nadine"
    assert saved.get("tts.openrouter.instructions") == "говори шёпотом"
    assert saved.get("tts.openrouter.reference_audio") == "refs/sample.wav"
    assert saved.get("tts.openrouter.reference_text") == "привет"
    assert saved.get("tts.openrouter.reference_image") == "refs/face.png"
    assert saved.get("tts.openrouter.speed") == pytest.approx(1.25)
    assert saved.get("tts.openrouter.sample_rate") == 24000
    summary = tool.run(action="get").text
    assert "openrouter.model" in summary and "openrouter.reference_audio" in summary
    with pytest.raises(ValueError):
        tool.run(action="set", path="tts.openrouter.speed", value=5.0)


def test_settings_dialog_openrouter_tts_tab(tmp_path: Path, monkeypatch):
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    assert app is not None
    monkeypatch.setattr("mydive.desktop.settings_dialog.is_autostart_enabled", lambda: False)
    monkeypatch.setattr(
        "mydive.desktop.settings_dialog.set_autostart",
        lambda enabled, config_path=None: None,
    )
    from mydive.desktop.settings_dialog import SettingsDialog

    source = Path(__file__).resolve().parents[1] / "config.toml"
    config_path = tmp_path / "config.toml"
    shutil.copy(source, config_path)
    dialog = SettingsDialog(Config.load(config_path), config_path)
    try:
        assert dialog._tts_combo.findData("openrouter") >= 0
        dialog._tts_combo.setCurrentIndex(dialog._tts_combo.findData("openrouter"))
        page = dialog._tts_pages["openrouter"]
        page["model"].setCurrentText("my/custom-tts-model")
        page["voice"].setCurrentText("nadine")
        page["instructions"].setText("говори взволнованно")
        page["reference_audio"].setCurrentText("refs/sample.wav")
        page["reference_text"].setText("привет")
        page["reference_image"].setCurrentText("refs/face.png")
        page["speed"].setValue(1.25)
        rate = page["sample_rate"]
        rate.setCurrentIndex(rate.findData("24000"))
        updates, _env = dialog._collect()
        assert dialog._validate(updates) is None
        section = updates["tts"]["openrouter"]
        assert section["model"] == "my/custom-tts-model"
        assert section["voice"] == "nadine"
        assert section["instructions"] == "говори взволнованно"
        assert section["reference_audio"] == "refs/sample.wav"
        assert section["reference_text"] == "привет"
        assert section["reference_image"] == "refs/face.png"
        assert section["speed"] == pytest.approx(1.25)
        assert section["sample_rate"] == 24000
        dialog.accept()
        saved = Config.load(config_path)
        assert saved.get("tts.active") == "openrouter"
        assert saved.get("tts.openrouter.model") == "my/custom-tts-model"
        assert saved.get("tts.openrouter.voice") == "nadine"
        assert saved.get("tts.openrouter.sample_rate") == 24000
    finally:
        dialog.close()
