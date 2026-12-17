"""Application wiring: build agents and providers from configuration."""

from __future__ import annotations

from typing import Any, Callable

from .agent import Agent, default_system_prompt
from .config import Config
from .llm import create_llm
from .memory import MemoryStore, SkillStore
from .tools import ToolRegistry, build_default_registry


def build_agent(
    cfg: Config,
    *,
    confirm: Callable[[str], bool] | None = None,
    on_tool_call: Callable[[Any], None] | None = None,
    on_tool_result: Callable[[Any, Any], None] | None = None,
    on_progress: Callable[[dict[str, Any]], None] | None = None,
    ask_user: Callable[[str], str] | None = None,
    announce: Callable[[str], None] | None = None,
    notify: Callable[[str], None] | None = None,
    on_settings_changed: Callable[[list[str]], None] | None = None,
    on_context: Callable[[dict[str, Any]], None] | None = None,
    on_compaction: Callable[[str], None] | None = None,
    persist_session: bool = True,
    llm=None,
    registry: ToolRegistry | None = None,
    overlay: Any = None,
) -> Agent:
    """Create an Agent using the active LLM provider and built-in tools."""
    llm = llm or create_llm(cfg)
    registry = registry or build_default_registry(
        cfg,
        notify=notify,
        on_settings_changed=on_settings_changed,
        ask_user=ask_user,
        announce=announce,
        overlay=overlay,
    )
    images_enabled = bool(cfg.get("images.enabled", True))
    system_prompt = default_system_prompt(images_enabled=images_enabled)
    extra_prompt = str(cfg.get("agent.system_prompt_extra", "") or "").strip()
    if extra_prompt:
        system_prompt = system_prompt + "\nAdditional user instructions:\n" + extra_prompt + "\n"
    memory_path = cfg.resolve_path(cfg.get("memory.path", ".mydive/memory.md"))
    skill_path = cfg.resolve_path(cfg.get("skills.path", ".mydive/skills.md"))
    return Agent(
        llm,
        registry,
        max_steps=int(cfg.get("llm.max_steps", 200)),
        max_history_messages=int(cfg.get("llm.max_history_messages", 60)),
        system_prompt=system_prompt,
        confirm=confirm,
        on_tool_call=on_tool_call,
        on_tool_result=on_tool_result,
        on_progress=on_progress,
        memory_store=MemoryStore(memory_path),
        skill_store=SkillStore(skill_path),
        auto_learn_skills=bool(cfg.get("skills.auto_learn", True)),
        context_window_tokens=int(cfg.get("llm.context_window_tokens", 1000000)),
        compact_at_ratio=float(cfg.get("llm.compact_at_ratio", 0.7)),
        compact_keep_turns=int(cfg.get("llm.compact_keep_turns", 2)),
        on_context=on_context,
        on_compaction=on_compaction,
        session_path=cfg.resolve_path(".mydive/session.json") if persist_session else None,
    )
