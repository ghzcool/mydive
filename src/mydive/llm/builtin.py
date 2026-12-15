"""Built-in LLM provider adapters: OpenCode Go, OpenRouter and local OpenAI-compatible."""

from __future__ import annotations

from typing import Any

from .openai_compatible import OpenAICompatibleLLM


class OpenCodeLLM(OpenAICompatibleLLM):
    """OpenCode Go subscription endpoint (OpenAI-compatible Chat Completions)."""

    context_name = "LLM module 'opencode'"

    def __init__(self, options: dict[str, Any]):
        super().__init__(
            options,
            require_api_key=True,
            default_headers={"User-Agent": "mydive/0.1"},
            session_header="x-opencode-session",
        )


class OpenRouterLLM(OpenAICompatibleLLM):
    """OpenRouter chat completions with attribution headers."""

    context_name = "LLM module 'openrouter'"

    def __init__(self, options: dict[str, Any]):
        headers: dict[str, str] = {}
        referer = str(options.get("http_referer", "")).strip()
        title = str(options.get("app_title", "")).strip()
        if referer:
            headers["HTTP-Referer"] = referer
        if title:
            headers["X-Title"] = title
        super().__init__(options, require_api_key=True, default_headers=headers)


class LocalLLM(OpenAICompatibleLLM):
    """Local OpenAI-compatible server (LM Studio, vLLM, Ollama, etc.). API key optional."""

    context_name = "LLM module 'local'"

    def __init__(self, options: dict[str, Any]):
        super().__init__(options, require_api_key=False)
