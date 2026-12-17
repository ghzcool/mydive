"""Built-in agent tools and default registry builder."""

from __future__ import annotations

from typing import Callable

from ..config import Config
from .announce import AnnounceTool
from .ask_user import AskUserTool
from .automations import AutomationTool
from .base import ImageAttachment, Tool, ToolRegistry, ToolResult
from .browser import BrowserTool
from .input_queue import InputQueueTool
from .keyboard import KeyboardTool
from .memory import MemoryTool
from .mouse import MouseTool
from .opencode import OpenCodeTool
from .screenshot import ScreenshotAreaTool, ScreenshotTool, ScreenMapping
from .settings import SettingsTool
from .shell import ShellTool
from .skills import SkillsTool
from .system import SystemTool
from .windows import WindowsTool

BUILTIN_TOOL_CLASSES: dict[str, type[Tool]] = {
    "screenshot": ScreenshotTool,
    "screenshot_area": ScreenshotAreaTool,
    "mouse": MouseTool,
    "keyboard": KeyboardTool,
    "windows": WindowsTool,
    "system": SystemTool,
    "shell": ShellTool,
    "opencode": OpenCodeTool,
    "browser": BrowserTool,
    "memory": MemoryTool,
    "skills": SkillsTool,
    "settings": SettingsTool,
    "automations": AutomationTool,
    "input_queue": InputQueueTool,
    "ask_user": AskUserTool,
    "announce": AnnounceTool,
}


def build_default_registry(
    cfg: Config,
    notify: Callable[[str], None] | None = None,
    on_settings_changed: Callable[[list[str]], None] | None = None,
    ask_user: Callable[[str], str] | None = None,
    announce: Callable[[str], None] | None = None,
) -> ToolRegistry:
    registry = ToolRegistry()
    screen_map = ScreenMapping()
    disabled = {str(x).lower() for x in (cfg.get("tools.disabled", []) or [])}
    for name, cls in BUILTIN_TOOL_CLASSES.items():
        if name in disabled:
            continue
        options = dict(cfg.section(f"tools.{name}"))
        if name == "screenshot_area":
            merged = dict(cfg.section("tools.screenshot"))
            merged.update(options)
            options = merged
        options.setdefault("_root", str(cfg.root))
        if name in {"screenshot", "screenshot_area", "mouse", "input_queue"}:
            options["_screen_map"] = screen_map
        if name == "opencode" and notify is not None:
            options["_notify"] = notify
        if name == "memory":
            options["path"] = str(cfg.get("memory.path", ".mydive/memory.md"))
        if name == "skills":
            options["path"] = str(cfg.get("skills.path", ".mydive/skills.md"))
        if name == "automations":
            options["path"] = str(cfg.get("automation.path", ".mydive/automations.json"))
        if name == "settings":
            options["_config_path"] = str(cfg.path if cfg.path else cfg.root / "config.toml")
            if on_settings_changed is not None:
                options["_on_changed"] = on_settings_changed
        if name == "ask_user" and ask_user is not None:
            options["_ask"] = ask_user
        if name == "announce" and announce is not None:
            options["_announce"] = announce
        registry.register(cls(options))
    return registry


__all__ = [
    "ImageAttachment",
    "ScreenMapping",
    "Tool",
    "ToolRegistry",
    "ToolResult",
    "build_default_registry",
]
