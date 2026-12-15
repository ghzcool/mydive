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
