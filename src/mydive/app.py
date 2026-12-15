"""Application wiring: build agents and providers from configuration."""

from __future__ import annotations

from typing import Any, Callable

from .agent import Agent
from .config import Config
from .llm import create_llm
from .tools import ToolRegistry, build_default_registry


def build_agent(
    cfg: Config,
    *,
    confirm: Callable[[str], bool] | None = None,
    on_tool_call: Callable[[Any], None] | None = None,
    on_tool_result: Callable[[Any, Any], None] | None = None,
    notify: Callable[[str], None] | None = None,
    llm=None,
    registry: ToolRegistry | None = None,
) -> Agent:
    """Create an Agent using the active LLM provider and built-in tools."""
    llm = llm or create_llm(cfg)
    registry = registry or build_default_registry(cfg, notify=notify)
    extra_prompt = str(cfg.get("agent.system_prompt_extra", "") or "").strip()
    system_prompt = None
    if extra_prompt:
        from .agent import default_system_prompt

        system_prompt = default_system_prompt() + "\nAdditional user instructions:\n" + extra_prompt + "\n"
    return Agent(
        llm,
        registry,
        max_steps=int(cfg.get("llm.max_steps", 12)),
        max_history_messages=int(cfg.get("llm.max_history_messages", 60)),
        system_prompt=system_prompt,
        confirm=confirm,
        on_tool_call=on_tool_call,
        on_tool_result=on_tool_result,
    )
