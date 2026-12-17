"""Cloud sync provider interface and shared document helpers."""

from __future__ import annotations

import os
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

DOCUMENT_FILES = ("memory", "skills")
DOCUMENT_DEFAULTS = {
    "memory": ".mydive/memory.md",
    "skills": ".mydive/skills.md",
}
DOCUMENT_FILENAMES = {
    "memory": "memory.md",
    "skills": "skills.md",
}


def parse_document_list(value: Any) -> list[str]:
    """Normalize a config value (list or comma-separated string) to document keys."""
    if value is None or value == "":
        return list(DOCUMENT_FILES)
    if isinstance(value, str):
        items = [part.strip() for part in value.split(",") if part.strip()]
    elif isinstance(value, (list, tuple)):
        items = [str(part).strip() for part in value if str(part).strip()]
    else:
        raise ValueError("sync files must be a list or comma-separated string of memory, skills")
    result: list[str] = []
    for item in items:
        key = item.lower()
        if key not in DOCUMENT_FILES:
            raise ValueError(f"unsupported sync document '{item}'; allowed: memory, skills")
        if key not in result:
            result.append(key)
    return result or list(DOCUMENT_FILES)


def secret_from_env(env_name: str, context: str) -> str:
    """Read a required secret from an environment variable with a clear error."""
    name = str(env_name or "").strip()
    if not name:
        raise RuntimeError(f"{context}: no secret environment variable configured")
    value = os.environ.get(name, "").strip()
    if not value:
        raise RuntimeError(
            f"{context}: environment variable {name} is not set (add it to the local .env file)"
        )
    return value


def optional_secret(env_name: str) -> str:
    name = str(env_name or "").strip()
    return os.environ.get(name, "").strip() if name else ""


@dataclass
class SyncReport:
    provider: str
    ok: bool = True
    files: list[dict[str, Any]] = field(default_factory=list)
    message: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "ok": bool(self.ok),
            "files": list(self.files),
            "message": self.message,
        }

    def summary(self) -> str:
        if self.message:
            return self.message
        parts: list[str] = []
        for item in self.files:
            action = str(item.get("action") or "")
            name = str(item.get("name") or "")
            error = str(item.get("error") or "")
            if error:
                parts.append(f"{name}: error ({error})")
            else:
                parts.append(f"{name}: {action}")
        return f"Sync '{self.provider}': " + (", ".join(parts) if parts else "no changes")


class SyncClient(ABC):
    """A document sync/storage backend used by the MyDive sync engine."""

    name = ""
    label = ""

    def __init__(self, options: dict[str, Any] | None = None):
        self.options = dict(options or {})
        self.root = Path(str(self.options.get("_root", "."))).expanduser()

    def resolve_path(self, value: str | Path) -> Path:
        path = Path(str(value)).expanduser()
        return path if path.is_absolute() else (self.root / path)

    @property
    def files(self) -> list[str]:
        return parse_document_list(self.options.get("files"))

    def document_filename(self, doc: str) -> str:
        key = str(doc or "").strip().lower()
        return DOCUMENT_FILENAMES.get(key, f"{key}.md")

    def local_overrides_paths(self) -> bool:
        """True for storage modules that keep documents directly at another local path."""
        return False

    def storage_path(self, doc: str, default_path: Path) -> Path | None:
        """Optional local storage path override (used by the folder module)."""
        return None

    @abstractmethod
    def pull(self, doc: str) -> bytes | None:
        """Fetch remote bytes for a document or return None when it does not exist."""

    @abstractmethod
    def upload(self, doc: str, data: bytes) -> None:
        """Upload local bytes for a document."""

    def status(self) -> dict[str, Any]:
        return {"provider": self.name, "label": self.label, "files": self.files}

    def close(self) -> None:
        pass


class LocalSyncClient(SyncClient):
    """No-op provider: documents stay only in the local .mydive folder."""

    name = "local"
    label = "Локально (без синхронизации)"

    def pull(self, doc: str) -> bytes | None:
        return None

    def upload(self, doc: str, data: bytes) -> None:
        raise RuntimeError("local sync provider does not upload documents")
