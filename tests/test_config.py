from pathlib import Path

import pytest

from mydive.config import Config, ConfigError, load_dotenv, require_env


def test_dotenv_and_expansion(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    (tmp_path / ".env").write_text("MYDIVE_TEST_SECRET=abc123\nexport OTHER=hello\n", encoding="utf-8")
    (tmp_path / "config.toml").write_text(
        '[llm]\nactive = "${OTHER}"\nmodel = "m"\napi_key_env = "MYDIVE_TEST_SECRET"\n',
        encoding="utf-8",
    )
    monkeypatch.delenv("MYDIVE_TEST_SECRET", raising=False)
    monkeypatch.delenv("OTHER", raising=False)
    monkeypatch.chdir(tmp_path)

    cfg = Config.load()
    assert cfg.get("llm.active") == "hello"
    assert cfg.get("llm.model") == "m"
    assert cfg.section("llm")["api_key_env"] == "MYDIVE_TEST_SECRET"
    assert cfg.get("missing.path", "fallback") == "fallback"
    assert require_env("MYDIVE_TEST_SECRET", "test") == "abc123"


def test_env_expansion_missing_becomes_empty(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("NO_SUCH_VAR_MYDIVE", raising=False)
    (tmp := __import__("pathlib").Path(__import__("tempfile").mkdtemp()))
    (tmp / "config.toml").write_text('x = "${NO_SUCH_VAR_MYDIVE}"\n', encoding="utf-8")
    cfg = Config.load(tmp / "config.toml")
    assert cfg.get("x") == ""


def test_require_env_raises(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("EMPTY_MYDIVE_KEY", raising=False)
    with pytest.raises(ConfigError):
        require_env("EMPTY_MYDIVE_KEY", "unit test")
    with pytest.raises(ConfigError):
        require_env("", "unit test")


def test_load_dotenv_does_not_override_by_default(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("X_VAR", "from-env")
    (tmp_path / "e.env").write_text("X_VAR=from-file\n", encoding="utf-8")
    load_dotenv(tmp_path / "e.env")
    assert __import__("os").environ["X_VAR"] == "from-env"
    load_dotenv(tmp_path / "e.env", override=True)
    assert __import__("os").environ["X_VAR"] == "from-file"


def test_config_with_utf8_bom(tmp_path: Path):
    path = tmp_path / "config.toml"
    path.write_bytes(b"\xef\xbb\xbf[llm]\nactive = \"local\"\n")
    cfg = Config.load(path)
    assert cfg.get("llm.active") == "local"


def test_resolve_path(tmp_path: Path):
    cfg = Config({}, tmp_path)
    assert cfg.resolve_path("models/x") == tmp_path / "models" / "x"
    assert cfg.resolve_path(tmp_path / "abs").is_absolute()
