"""Built-in agent tools and default registry builder."""

from __future__ import annotations

from typing import Callable

from ..config import Config
from .base import ImageAttachment, Tool, ToolRegistry, ToolResult
from .keyboard import KeyboardTool
from .mouse import MouseTool
from .opencode import OpenCodeTool
from .screenshot import ScreenshotTool
from .shell import ShellTool
from .system import SystemTool
from .windows import WindowsTool

BUILTIN_TOOL_CLASSES: dict[str, type[Tool]] = {
    "screenshot": ScreenshotTool,
    "mouse": MouseTool,
    "keyboard": KeyboardTool,
    "windows": WindowsTool,
    "system": SystemTool,
    "shell": ShellTool,
    "opencode": OpenCodeTool,
}


def build_default_registry(
    cfg: Config,
    notify: Callable[[str], None] | None = None,
) -> ToolRegistry:
    registry = ToolRegistry()
    disabled = {str(x).lower() for x in (cfg.get("tools.disabled", []) or [])}
    for name, cls in BUILTIN_TOOL_CLASSES.items():
        if name in disabled:
            continue
        options = dict(cfg.section(f"tools.{name}"))
        options.setdefault("_root", str(cfg.root))
        if name == "opencode" and notify is not None:
            options["_notify"] = notify
        registry.register(cls(options))
    return registry


__all__ = [
    "ImageAttachment",
    "Tool",
    "ToolRegistry",
    "ToolResult",
    "build_default_registry",
]
