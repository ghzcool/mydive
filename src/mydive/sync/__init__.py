"""Sync provider registry and factory (memory/skills cloud sync modules)."""

from __future__ import annotations

from typing import Any, Callable

from ..config import Config
from ..plugins import load_provider
from .base import (
    DOCUMENT_DEFAULTS,
    DOCUMENT_FILES,
    LocalSyncClient,
    SyncClient,
    SyncReport,
    parse_document_list,
)
from .folder import FolderSyncClient
from .git import GitSyncClient
from .s3 import S3SyncClient
from .webdav import WebDAVSyncClient

BUILTINS: dict[str, Callable[[dict[str, Any]], SyncClient]] = {
    "local": LocalSyncClient,
    "folder": FolderSyncClient,
    "webdav": WebDAVSyncClient,
    "s3": S3SyncClient,
    "git": GitSyncClient,
}

SYNC_CHOICES: list[tuple[str, str]] = [
    ("local", "Локально (без синхронизации)"),
    ("folder", "Папка на диске (Google Drive, OneDrive, Dropbox, Yandex.Disk, сеть)"),
    ("webdav", "WebDAV (Nextcloud, ownCloud, Yandex.Disk, Synology)"),
    ("s3", "S3-совместимое хранилище (AWS S3, MinIO, Cloudflare R2)"),
    ("git", "Git-репозиторий (GitHub, GitLab, Gitea)"),
]


def create_sync_client(cfg: Config, name: str | None = None) -> SyncClient:
    """Create a sync provider from configuration (built-ins, entry points or dotted path)."""
    active = str(name or cfg.get("sync.active", "local") or "local").strip()
    section = f"sync.{active}" if ":" not in active else "sync.custom"
    options = dict(cfg.section(section))
    options["_root"] = str(cfg.root)
    options["files"] = parse_document_list(cfg.get("sync.files", list(DOCUMENT_FILES)))
    return load_provider("sync", active, options, BUILTINS)


from .manager import (  # noqa: E402
    resolve_store_paths,
    schedule_document_push,
    schedule_startup_sync,
    sync_all,
    sync_push_documents,
    sync_status,
)

__all__ = [
    "BUILTINS",
    "DOCUMENT_DEFAULTS",
    "DOCUMENT_FILES",
    "LocalSyncClient",
    "SYNC_CHOICES",
    "SyncClient",
    "SyncReport",
    "create_sync_client",
    "parse_document_list",
    "resolve_store_paths",
    "schedule_document_push",
    "schedule_startup_sync",
    "sync_all",
    "sync_push_documents",
    "sync_status",
]
