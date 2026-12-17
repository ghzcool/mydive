"""Agent tool for memory/skills sync status and manual synchronization."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ..config import Config
from .base import Tool, ToolResult


class SyncTool(Tool):
    name = "sync"
    description = (
        "Inspect and run synchronization of persistent memory and learned skills with the configured "
        "sync module (local, folder, webdav, s3, git). Use action='status' to see the active provider and "
        "effective file paths, action='sync'/'now' to pull and push documents now, or action='push' to send "
        "local changes only. Use the settings tool to change sync.active and provider settings."
    )
    parameters = {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": ["status", "sync", "now", "pull", "push"],
                "description": "Operation (default 'status').",
            },
            "files": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Optional subset of documents: memory, skills.",
            },
        },
        "required": ["action"],
    }

    def __init__(self, options: dict[str, Any] | None = None):
        super().__init__(options)
        self._cfg = self.options.get("_cfg")
        self._config_path = self.options.get("_config_path")
        self._root = Path(str(self.options.get("_root", "."))).expanduser()

    def _load_cfg(self) -> Config:
        if self._cfg is not None:
            return self._cfg
        config_path = Path(str(self._config_path or (self._root / "config.toml"))).expanduser()
        if config_path.is_file():
            return Config.load(config_path)
        return Config.load()

    def run(self, action: str = "status", **kwargs: Any) -> ToolResult:
        from ..sync import sync_all, sync_push_documents, sync_status

        cfg = self._load_cfg()
        op = str(action or "status").strip().lower()
        if op == "status":
            return ToolResult(text=json.dumps(sync_status(cfg), ensure_ascii=False, indent=2))
        files = kwargs.get("files")
        if files is not None and not isinstance(files, (list, tuple, str)):
            raise ValueError("files must be a list of memory/skills")
        if op == "push":
            report = sync_push_documents(cfg, list(files) if isinstance(files, (list, tuple)) else None, on_log=lambda m: None)
            return ToolResult(text=json.dumps(report, ensure_ascii=False, indent=2))
        if op in {"sync", "now", "pull"}:
            report = sync_all(cfg, on_log=lambda m: None)
            return ToolResult(text=json.dumps(report, ensure_ascii=False, indent=2))
        raise ValueError(f"Unsupported sync action: {action}")
