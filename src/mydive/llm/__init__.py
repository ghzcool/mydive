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


def create_llm(cfg: Config, name: str | None = None) -> LLMClient:
    """Create the active LLM provider from configuration."""
    active = name or str(cfg.get("llm.active", "opencode"))
    section = f"llm.{active}" if ":" not in active else "llm.custom"
    options = dict(cfg.section(section))
    options.setdefault("reasoning_effort", cfg.get("llm.reasoning_effort", "none"))
    return load_provider("llm", active, options, BUILTINS)


__all__ = [
    "BUILTINS",
    "LLMClient",
    "LLMResponse",
    "ToolCall",
    "create_llm",
]
