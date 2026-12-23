"""Built-in agent tools and default registry builder."""

from __future__ import annotations

from typing import Any, Callable

from ..config import Config
from .announce import AnnounceTool
from .ask_user import AskUserTool
from .automations import AutomationTool
from .base import ImageAttachment, Tool, ToolRegistry, ToolResult
from .browser import BrowserTool
from .child_sessions import ChildSessionsTool
from .emergency import EmergencyTool
from .file_tools import (
    BatchFilesTool,
    EditFileTool,
    ReadFileTool,
    SearchFilesTool,
    WriteFileTool,
)
from .notify import NotifyTool
from .processes import ProcessesTool
from .window_input import WindowInputTool
from .ffmpeg import FFmpegTool
from .imagegen import ImagegenTool
from .imagemagick import ImageMagickTool
from .input_queue import InputQueueTool
from .keyboard import KeyboardTool
from .logs import LogsTool
from .mcp import MCPTool
from .memory import MemoryTool
from .pages import PagesTool
from .mouse import MouseTool
from .opencode import OpenCodeTool
from .overlay import OverlayTool
from .file_tools import FileInfoTool, ListDirTool
from .screenshot import ScreenshotAreaTool, ScreenshotBatchTool, ScreenshotBurstTool, ScreenshotTool
from .settings import SettingsTool
from .shell import ShellTool
from .silence import SilentTool
from .skills import SkillsTool
from .speak import SpeakTool
from .state import StateTool
from .sync import SyncTool
from .tool_feedback import ToolFeedbackTool
from .system import SystemTool
from .view_image import ViewImageTool
from .webui import WebUITool
from .windows import WindowsTool

BUILTIN_TOOL_CLASSES: dict[str, type[Tool]] = {
    "screenshot": ScreenshotTool,
    "screenshot_area": ScreenshotAreaTool,
    "screenshot_batch": ScreenshotBatchTool,
    "screenshot_burst": ScreenshotBurstTool,
    "mouse": MouseTool,
    "keyboard": KeyboardTool,
    "windows": WindowsTool,
    "system": SystemTool,
    "shell": ShellTool,
    "opencode": OpenCodeTool,
    "browser": BrowserTool,
    "imagegen": ImagegenTool,
    "imagemagick": ImageMagickTool,
    "ffmpeg": FFmpegTool,
    "overlay": OverlayTool,
    "speak": SpeakTool,
    "state": StateTool,
    "memory": MemoryTool,
    "pages": PagesTool,
    "skills": SkillsTool,
    "tool_feedback": ToolFeedbackTool,
    "settings": SettingsTool,
    "automations": AutomationTool,
    "input_queue": InputQueueTool,
    "ask_user": AskUserTool,
    "announce": AnnounceTool,
    "child_sessions": ChildSessionsTool,
    "webui": WebUITool,
    "sync": SyncTool,
    "silent": SilentTool,
    "emergency": EmergencyTool,
    "read_file": ReadFileTool,
    "write_file": WriteFileTool,
    "edit_file": EditFileTool,
    "search_files": SearchFilesTool,
    "batch_files": BatchFilesTool,
    "view_image": ViewImageTool,
    "logs": LogsTool,
    "mcp": MCPTool,
    "processes": ProcessesTool,
    "notify": NotifyTool,
    "window_input": WindowInputTool,
}


def build_default_registry(
    cfg: Config,
    notify: Callable[[str], None] | None = None,
    on_settings_changed: Callable[[list[str]], None] | None = None,
    ask_user: Callable[[str], str] | None = None,
    announce: Callable[[str], None] | None = None,
    overlay: Any = None,
    only: set[str] | None = None,
    child_manager: Any = None,
    webui_server: Any = None,
    emergency_callback: Any = None,
    state_provider: Callable[[], dict[str, Any]] | None = None,
    mcp_manager: Any = None,
    confirm: Callable[[str], bool] | None = None,
) -> ToolRegistry:
    registry = ToolRegistry()
    disabled = {str(x).lower() for x in (cfg.get("tools.disabled", []) or [])}
    images_enabled = bool(cfg.get("images.enabled", False))
    if only is not None:
        only = {str(name).strip().lower() for name in only if str(name).strip()}
    for name, cls in BUILTIN_TOOL_CLASSES.items():
        if name in disabled:
            continue
        if only is not None and name not in only:
            continue
        if name == "imagegen" and not images_enabled:
            continue
        options = dict(cfg.section(f"tools.{name}"))
        if name in {"screenshot_area", "screenshot_batch"}:
            merged = dict(cfg.section("tools.screenshot"))
            merged.update(options)
            options = merged
        options.setdefault("_root", str(cfg.root))
        if name == "notify":
            options["_notifications_enabled"] = bool(cfg.get("desktop.notifications", True))
            if notify is not None:
                options["_notify"] = notify
        if name == "opencode" and notify is not None:
            options["_notify"] = notify
        if name in {"memory", "pages"}:
            from ..memory_pages import DEFAULT_PAGES_DIR
            from ..sync import resolve_store_paths

            store_paths = resolve_store_paths(cfg)
            pages_dir = cfg.resolve_path(
                str(cfg.get("memory.pages_dir", DEFAULT_PAGES_DIR) or DEFAULT_PAGES_DIR)
            )
            options["_cfg"] = cfg
            options["_pages_dir"] = str(pages_dir)
            if name == "memory":
                options["path"] = str(store_paths["memory"])
            else:
                options["_memory_path"] = str(store_paths["memory"])
        if name == "skills":
            from ..sync import resolve_store_paths

            options["path"] = str(resolve_store_paths(cfg)["skills"])
            options["_cfg"] = cfg
        if name == "child_sessions":
            options["_cfg"] = cfg
            if child_manager is not None:
                options["_child_manager"] = child_manager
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
        if name == "imagegen":
            options["_cfg"] = cfg
        if name in {"speak", "imagemagick", "ffmpeg", "webui", "sync", "view_image"}:
            options["_cfg"] = cfg
        if name == "sync":
            options["_config_path"] = str(cfg.path if cfg.path else cfg.root / "config.toml")
        if name in {"imagegen", "overlay", "child_sessions", "webui"} and overlay is not None:
            options["_overlay"] = overlay
        if name == "webui" and webui_server is not None:
            options["_webui_server"] = webui_server
        if name == "emergency":
            options["_cfg"] = cfg
            if emergency_callback is not None:
                options["_emergency_action"] = emergency_callback
        if name == "state" and state_provider is not None:
            options["_state_provider"] = state_provider
        if name == "mcp":
            options["_cfg"] = cfg
            if mcp_manager is not None:
                options["_manager"] = mcp_manager
            if confirm is not None:
                options["_confirm"] = confirm
        registry.register(cls(options))
    return registry


__all__ = [
    "ImageAttachment",
    "Tool",
    "ToolRegistry",
    "ToolResult",
    "build_default_registry",
]
