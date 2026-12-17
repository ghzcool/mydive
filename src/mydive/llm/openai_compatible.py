"""Shared implementation for OpenAI-compatible LLM providers."""

from __future__ import annotations

import json
from typing import Any

from ..config import ConfigError, optional_env, require_env
from .base import LLMClient, LLMResponse, ToolCall


def _content_to_text(content: Any) -> str:
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                text = item.get("text")
                if isinstance(text, str):
                    parts.append(text)
        return "".join(parts)
    return str(content)


def _extract_usage(usage: Any) -> dict[str, Any]:
    """Normalize prompt-cache usage fields from OpenAI-compatible providers."""
    if usage is None:
        return {}
    data: dict[str, Any] = {}
    if isinstance(usage, dict):
        data = dict(usage)
    elif hasattr(usage, "model_dump"):
        try:
            dumped = usage.model_dump()
            if isinstance(dumped, dict):
                data = dict(dumped)
        except Exception:  # noqa: BLE001 - usage parsing must not break completions
            data = {}
    if not data:
        return {}
    prompt = data.get("prompt_tokens")
    if prompt is None:
        prompt = data.get("input_tokens")
    completion = data.get("completion_tokens")
    if completion is None:
        completion = data.get("output_tokens")
    details = data.get("prompt_tokens_details")
    cached = details.get("cached_tokens") if isinstance(details, dict) else None
    if cached is None:
        cached = data.get("cache_read_input_tokens")
    opencode = data.get("opencode")
    if isinstance(opencode, dict):
        tokens = opencode.get("tokens")
        if isinstance(tokens, dict):
            if cached is None:
                cached = tokens.get("cache_read")
            if prompt is None:
                prompt = int(tokens.get("input") or 0) + int(tokens.get("cache_read") or 0)
    normalized = dict(data)
    if prompt is not None:
        normalized["prompt_tokens"] = int(prompt or 0)
    if completion is not None:
        normalized["completion_tokens"] = int(completion or 0)
    normalized["cached_tokens"] = int(cached or 0)
    return normalized


class OpenAICompatibleLLM(LLMClient):
    """LLM client backed by the OpenAI SDK and any Chat Completions endpoint."""

    context_name = "LLM"

    def __init__(
        self,
        options: dict[str, Any],
        *,
        require_api_key: bool = True,
        default_headers: dict[str, str] | None = None,
        session_header: str | None = None,
    ):
        from openai import OpenAI

        self.options = dict(options)
        self.base_url = str(options.get("base_url", "")).rstrip("/")
        self.model = str(options.get("model", ""))
        if not self.base_url or not self.model:
            raise ConfigError(f"{self.context_name} module requires 'base_url' and 'model'")

        env_name = str(options.get("api_key_env", ""))
        if require_api_key:
            api_key = require_env(env_name, self.context_name)
        else:
            api_key = optional_env(env_name) or "not-needed"

        self.temperature = options.get("temperature")
        if self.temperature is not None:
            self.temperature = float(self.temperature)
        effort = str(options.get("reasoning_effort", "") or "").strip().lower()
        if effort in {"off", "disabled", "disable", "false"}:
            effort = "none"
        self.reasoning_effort = effort
        timeout = float(options.get("timeout_s", 120))
        max_retries = int(options.get("max_retries", 2))
        self.session_header = session_header

        self.client = OpenAI(
            base_url=self.base_url,
            api_key=api_key,
            timeout=timeout,
            max_retries=max_retries,
            default_headers=default_headers or None,
        )

    def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        session_id: str | None = None,
    ) -> LLMResponse:
        kwargs: dict[str, Any] = {"model": self.model, "messages": messages}
        if self.temperature is not None:
            kwargs["temperature"] = self.temperature
        if self.reasoning_effort:
            kwargs["reasoning_effort"] = self.reasoning_effort
        if tools:
            kwargs["tools"] = tools
            kwargs["tool_choice"] = "auto"
        if session_id and self.session_header:
            kwargs["extra_headers"] = {self.session_header: session_id}

        response = self.client.chat.completions.create(**kwargs)
        usage = _extract_usage(getattr(response, "usage", None))
        if not response.choices:
            return LLMResponse(content="", tool_calls=[], raw=response, usage=usage)
        message = response.choices[0].message
        content = _content_to_text(getattr(message, "content", None))

        calls: list[ToolCall] = []
        for tc in getattr(message, "tool_calls", None) or []:
            raw_args = tc.function.arguments if tc.function else "{}"
            if isinstance(raw_args, str):
                try:
                    args = json.loads(raw_args) if raw_args.strip() else {}
                except json.JSONDecodeError:
                    args = {"_raw": raw_args}
            elif isinstance(raw_args, dict):
                args = dict(raw_args)
            else:
                args = {"_raw": str(raw_args)}
            if not isinstance(args, dict):
                args = {"value": args}
            calls.append(ToolCall(id=str(tc.id), name=str(tc.function.name), arguments=args))

        return LLMResponse(content=content, tool_calls=calls, raw=response, usage=usage)
