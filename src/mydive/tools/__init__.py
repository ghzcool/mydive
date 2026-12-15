"""Built-in agent tools and default registry builder."""

from __future__ import annotations

from ..config import Config
from .base import ImageAttachment, Tool, ToolRegistry, ToolResult
from .keyboard import KeyboardTool
from .mouse import MouseTool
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
}


def build_default_registry(cfg: Config) -> ToolRegistry:
    registry = ToolRegistry()
    disabled = {str(x).lower() for x in (cfg.get("tools.disabled", []) or [])}
    for name, cls in BUILTIN_TOOL_CLASSES.items():
        if name in disabled:
            continue
        registry.register(cls(cfg.section(f"tools.{name}")))
    return registry


__all__ = [
    "ImageAttachment",
    "Tool",
    "ToolRegistry",
    "ToolResult",
    "build_default_registry",
]
