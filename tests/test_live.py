"""Optional live checks. Skipped unless MYDIVE_LIVE_TESTS=1."""

import os

import pytest

from mydive.config import Config

pytestmark = pytest.mark.live
LIVE = os.environ.get("MYDIVE_LIVE_TESTS", "").strip().lower() in {"1", "true", "yes"}


@pytest.mark.skipif(not LIVE, reason="set MYDIVE_LIVE_TESTS=1 to run live checks")
def test_live_opencode_llm_answers():
    from mydive.llm import create_llm

    cfg = Config.load()
    llm = create_llm(cfg, "opencode")
    response = llm.complete(
        [{"role": "user", "content": "Reply with exactly one word: pong"}],
        session_id="mydive-live-test",
    )
    assert "pong" in response.content.lower()
