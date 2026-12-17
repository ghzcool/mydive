from types import SimpleNamespace

import pytest

from mydive.config import Config, ConfigError
from mydive.llm import create_llm
from mydive.llm.builtin import LocalLLM, OpenCodeLLM, OpenRouterLLM


class FakeCompletions:
    def __init__(self, response):
        self.response = response
        self.kwargs = None

    def create(self, **kwargs):
        self.kwargs = kwargs
        return self.response


class FakeClient:
    def __init__(self, response):
        self.chat = SimpleNamespace(completions=FakeCompletions(response))


def _response(content="hi", tool_calls=None):
    message = SimpleNamespace(content=content, tool_calls=tool_calls or [])
    return SimpleNamespace(choices=[SimpleNamespace(message=message)])


def test_opencode_complete_parses_tool_calls(monkeypatch):
    monkeypatch.setenv("OPENCODE_TEST_KEY", "secret")
    llm = OpenCodeLLM(
        {
            "base_url": "https://example.invalid/v1",
            "model": "deepseek-v4.1-flash",
            "api_key_env": "OPENCODE_TEST_KEY",
            "temperature": 0.1,
        }
    )
    tc = SimpleNamespace(
        id="call_1",
        function=SimpleNamespace(name="shell", arguments='{"command": "echo hi"}'),
    )
    fake = FakeClient(_response(content=None, tool_calls=[tc]))
    llm.client = fake

    tools = [{"type": "function", "function": {"name": "shell", "parameters": {}}}]
    result = llm.complete([{"role": "user", "content": "run"}], tools=tools, session_id="sess-1")

    assert result.content == ""
    assert len(result.tool_calls) == 1
    call = result.tool_calls[0]
    assert (call.id, call.name, call.arguments) == ("call_1", "shell", {"command": "echo hi"})
    sent = fake.chat.completions.kwargs
    assert sent["model"] == "deepseek-v4.1-flash"
    assert sent["tools"] == tools
    assert sent["tool_choice"] == "auto"
    assert sent["extra_headers"] == {"x-opencode-session": "sess-1"}
    assert sent["temperature"] == pytest.approx(0.1)


def test_opencode_invalid_json_arguments():
    monkeypatch_key = "OPENCODE_TEST_KEY"
    import os

    os.environ[monkeypatch_key] = "secret"
    try:
        llm = OpenCodeLLM(
            {"base_url": "https://x.invalid/v1", "model": "m", "api_key_env": monkeypatch_key}
        )
    finally:
        os.environ.pop(monkeypatch_key, None)
    tc = SimpleNamespace(id="c", function=SimpleNamespace(name="t", arguments="not-json"))
    llm.client = FakeClient(_response(content="done", tool_calls=[tc]))
    res = llm.complete([{"role": "user", "content": "x"}])
    assert res.tool_calls[0].arguments == {"_raw": "not-json"}


def test_llm_requires_key(monkeypatch):
    monkeypatch.delenv("MISSING_KEY_MYDIVE", raising=False)
    with pytest.raises(ConfigError):
        OpenCodeLLM({"base_url": "https://x.invalid/v1", "model": "m", "api_key_env": "MISSING_KEY_MYDIVE"})
    with pytest.raises(ConfigError):
        OpenRouterLLM({"base_url": "https://x.invalid/v1", "model": "m", "api_key_env": "MISSING_KEY_MYDIVE"})
    # Local module does not require a key.
    local = LocalLLM({"base_url": "http://127.0.0.1:1234/v1", "model": "m", "api_key_env": "MISSING_KEY_MYDIVE"})
    assert local.model == "m"


def test_factory_builtins(monkeypatch):
    monkeypatch.setenv("OPENROUTER_TEST_KEY", "secret")
    monkeypatch.setenv("OPENCODE_TEST_KEY", "secret")
    cfg = Config(
        {
            "llm": {
                "active": "openrouter",
                "openrouter": {
                    "base_url": "https://openrouter.ai/api/v1",
                    "model": "deepseek/deepseek-v4.1-flash",
                    "api_key_env": "OPENROUTER_TEST_KEY",
                    "app_title": "MyDive",
                },
                "opencode": {
                    "base_url": "https://opencode.ai/inference/go/openai/v1",
                    "model": "deepseek-v4.1-flash",
                    "api_key_env": "OPENCODE_TEST_KEY",
                },
            }
        },
        __import__("pathlib").Path("."),
    )
    assert isinstance(create_llm(cfg), OpenRouterLLM)
    assert isinstance(create_llm(cfg, "opencode"), OpenCodeLLM)
    with pytest.raises(ValueError):
        create_llm(cfg, "does-not-exist")


def test_factory_dotted_custom(monkeypatch):
    cfg = Config(
        {"llm": {"active": "mydive.llm.builtin:LocalLLM", "custom": {"base_url": "http://localhost:1/v1", "model": "x"}}},
        __import__("pathlib").Path("."),
    )
    assert isinstance(create_llm(cfg), LocalLLM)


def test_opencode_usage_extracts_cached_tokens():
    import os

    os.environ["OPENCODE_TEST_KEY"] = "secret"
    try:
        llm = OpenCodeLLM(
            {"base_url": "https://x.invalid/v1", "model": "m", "api_key_env": "OPENCODE_TEST_KEY"}
        )
    finally:
        os.environ.pop("OPENCODE_TEST_KEY", None)
    usage = SimpleNamespace(
        model_dump=lambda: {
            "prompt_tokens": 3338,
            "completion_tokens": 5,
            "prompt_tokens_details": {"cached_tokens": 3200},
            "opencode": {"tokens": {"input": 138, "output": 5, "cache_read": 3200}},
        }
    )
    response = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content="ok", tool_calls=[]))],
        usage=usage,
    )
    llm.client = FakeClient(response)
    result = llm.complete([{"role": "user", "content": "hi"}], session_id="stable-session")
    assert result.content == "ok"
    assert result.usage["prompt_tokens"] == 3338
    assert result.usage["cached_tokens"] == 3200
    assert result.usage["completion_tokens"] == 5
    assert llm.client.chat.completions.kwargs["extra_headers"] == {"x-opencode-session": "stable-session"}
