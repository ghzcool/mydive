"""Optional live checks. Skipped unless MYDIVE_LIVE_TESTS=1."""

import os
from pathlib import Path

import pytest

from mydive.audio.wav import AudioClip
from mydive.config import Config

pytestmark = pytest.mark.live
LIVE = os.environ.get("MYDIVE_LIVE_TESTS", "").strip().lower() in {"1", "true", "yes"}
skip_unless_live = pytest.mark.skipif(not LIVE, reason="set MYDIVE_LIVE_TESTS=1 to run live checks")


@skip_unless_live
def test_live_opencode_llm_answers():
    from mydive.llm import create_llm

    cfg = Config.load()
    llm = create_llm(cfg, "opencode")
    response = llm.complete(
        [{"role": "user", "content": "Reply with exactly one word: pong"}],
        session_id="mydive-live-test",
    )
    assert "pong" in response.content.lower()


@skip_unless_live
def test_live_macvox_tts():
    from mydive.tts import create_tts

    cfg = Config.load()
    wav = create_tts(cfg, "macvox").synthesize("Проверка связи.")
    assert wav[:4] == b"RIFF"
    clip = AudioClip.from_wav_bytes(wav)
    assert clip.duration_s > 0.3


@skip_unless_live
def test_live_piper_tts():
    from mydive.tts import create_tts

    cfg = Config.load()
    model_dir = cfg.resolve_path(cfg.get("tts.piper.model_dir", "models/piper"))
    voice = str(cfg.get("tts.piper.voice", "ru_RU-irina-medium"))
    if not (model_dir / f"{voice}.onnx").is_file():
        pytest.skip(f"Piper voice {voice} is not downloaded")
    wav = create_tts(cfg, "piper").synthesize("Привет. Это быстрый локальный голос.")
    assert wav[:4] == b"RIFF"
    clip = AudioClip.from_wav_bytes(wav)
    assert clip.duration_s > 0.3


@skip_unless_live
def test_live_browser_open(tmp_path: Path):
    from mydive.tools.browser import BrowserTool

    Config.load()  # load .env for consistency
    tool = BrowserTool(
        {
            "_root": str(tmp_path),
            "profile_dir": "profile",
            "headless": True,
            "channel": "",
            "timeout_ms": 30000,
        }
    )
    try:
        result = tool.run(action="open", url="https://example.com")
        assert not result.is_error
        assert "Example Domain" in result.text
    finally:
        tool.close()


@skip_unless_live
def test_live_opencode_tool(tmp_path: Path):
    from mydive.tools.opencode import OpenCodeTool

    Config.load()  # loads .env (OPENCODE_API_KEY) for the OpenCode subprocess
    tool = OpenCodeTool(
        {
            "_root": str(tmp_path / "state"),
            "projects_root": str(tmp_path),
            "opencode_bin": "opencode",
            "notify": None,
        }
    )
    result = tool.run(
        action="run",
        prompt="Reply with exactly one word: pong",
        project_dir="live-smoke",
        timeout_s=120,
    )
    assert not result.is_error
    assert "pong" in result.text.lower()
    assert "session_id:" in result.text
