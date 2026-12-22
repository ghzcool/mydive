"""Application wiring: build agents and providers from configuration."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from .agent import (
    Agent,
    MAIN_SESSION_TOOLS,
    default_system_prompt,
    main_session_tool_prompt,
)
from .config import Config
from .llm import create_llm

from .memory import MemoryStore, SkillStore
from .memory_pages import DEFAULT_PAGES_DIR, MemoryPageStore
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
    child_manager: Any = None,
    webui_server: Any = None,
    mcp_manager: Any = None,
    compact_at_ratio: float | None = None,
    session_path: str | Path | None = None,
    emergency_callback: Any = None,
    state_provider: Callable[[], dict[str, Any]] | None = None,
    main_session: bool = True,
) -> Agent:
    """Create an Agent using the active LLM provider and built-in tools.

    The main session gets only standalone one-step tools plus child_sessions (see
    MAIN_SESSION_TOOLS); automations pass main_session=False for the full toolset.
    """
    llm = llm or create_llm(cfg)
    registry = registry or build_default_registry(
        cfg,
        notify=notify,
        on_settings_changed=on_settings_changed,
        ask_user=ask_user,
        announce=announce,
        overlay=overlay,
        child_manager=child_manager,
        webui_server=webui_server,
        emergency_callback=emergency_callback,
        state_provider=state_provider,
        mcp_manager=mcp_manager,
        confirm=confirm,
        only=set(MAIN_SESSION_TOOLS) if main_session else None,
    )
    images_enabled = bool(cfg.get("images.enabled", False))
    system_prompt = default_system_prompt(images_enabled=images_enabled)
    if main_session:
        system_prompt = system_prompt.rstrip() + "\n\n" + main_session_tool_prompt() + "\n"
    extra_prompt = str(cfg.get("agent.system_prompt_extra", "") or "").strip()
    if extra_prompt:
        system_prompt = system_prompt + "\nAdditional user instructions:\n" + extra_prompt + "\n"
    from .sync import resolve_store_paths, schedule_document_push, schedule_startup_sync

    paths = resolve_store_paths(cfg)

    def _sync_callback(doc: str) -> None:
        if bool(cfg.get("sync.on_change", True)):
            schedule_document_push(cfg, doc)

    if bool(cfg.get("sync.on_startup", True)):
        schedule_startup_sync(cfg)
    skill_store = SkillStore(paths["skills"])
    skill_store.set_on_change(lambda: _sync_callback("skills"))
    memory_store = MemoryStore(paths["memory"], on_change=lambda: _sync_callback("memory"))
    pages_dir = cfg.resolve_path(
        str(cfg.get("memory.pages_dir", DEFAULT_PAGES_DIR) or DEFAULT_PAGES_DIR)
    )
    pages_store = MemoryPageStore(pages_dir, memory_store=memory_store)
    if session_path is not None:
        resolved_session = Path(session_path).expanduser()
        if not resolved_session.is_absolute():
            resolved_session = cfg.resolve_path(resolved_session)
    else:
        resolved_session = cfg.resolve_path(".mydive/session.json") if persist_session else None
    return Agent(
        llm,
        registry,
        max_steps=int(cfg.get("llm.max_steps", 200)),
        system_prompt=system_prompt,
        confirm=confirm,
        on_tool_call=on_tool_call,
        on_tool_result=on_tool_result,
        on_progress=on_progress,
        memory_store=memory_store,
        skill_store=skill_store,
        pages_store=pages_store,
        auto_learn_skills=bool(cfg.get("skills.auto_learn", True)),
        context_window_tokens=int(cfg.get("llm.context_window_tokens", 250000)),
        compact_at_ratio=float(compact_at_ratio if compact_at_ratio is not None else cfg.get("llm.compact_at_ratio", 0.9)),
        compact_keep_turns=int(cfg.get("llm.compact_keep_turns", 2)),
        on_context=on_context,
        on_compaction=on_compaction,
        session_path=resolved_session,
    )
