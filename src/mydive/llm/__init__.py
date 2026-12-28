"""LLM provider registry and factory."""

from __future__ import annotations

from typing import Any, Callable

from ..config import Config
from ..plugins import load_provider
from .base import LLMClient, LLMResponse, ToolCall
from .builtin import LocalLLM, OpenCodeLLM, OpenRouterLLM

BUILTINS: dict[str, Callable[[dict[str, Any]], LLMClient]] = {
    "opencode": OpenCodeLLM,
    "openrouter": OpenRouterLLM,
    "local": LocalLLM,
}


def create_llm(
    cfg: Config,
    name: str | None = None,
    *,
    reasoning_effort: str | None = None,
) -> LLMClient:
    """Create the active LLM provider from configuration.

    ``reasoning_effort`` overrides the global ``llm.reasoning_effort`` for this
    client only (used by the continuous-listening filter with ``none``/``minimal``).
    """
    active = name or str(cfg.get("llm.active", "opencode"))
    section = f"llm.{active}" if ":" not in active else "llm.custom"
    options = dict(cfg.section(section))
    if reasoning_effort is not None:
        options["reasoning_effort"] = reasoning_effort
    else:
        options.setdefault("reasoning_effort", cfg.get("llm.reasoning_effort", "high"))
    return load_provider("llm", active, options, BUILTINS)


__all__ = [
    "BUILTINS",
    "LLMClient",
    "LLMResponse",
    "ToolCall",
    "create_llm",
]
