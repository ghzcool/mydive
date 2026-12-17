"""Folder sync module: store documents in a chosen folder (e.g. a Google Drive folder)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .base import SyncClient


class FolderSyncClient(SyncClient):
    """Store memory/skills directly in a user-selected folder.

    This works with any third-party folder synchronization client: Google Drive
    for desktop, OneDrive, Dropbox, Yandex.Disk, Syncthing, network shares, etc.
    No extra credentials are needed; the folder client handles the cloud side.
    """

    name = "folder"
    label = "Папка на диске (Google Drive, OneDrive, Dropbox, Yandex.Disk, сеть)"

    def __init__(self, options: dict[str, Any] | None = None):
        super().__init__(options)
        raw = str(self.options.get("folder_path", "") or "").strip()
        if not raw:
            raise ValueError("sync.folder.folder_path is not configured")
        self.folder = self.resolve_path(raw)
        self._create = bool(self.options.get("create", True))

    def local_overrides_paths(self) -> bool:
        return True

    def storage_path(self, doc: str, default_path: Path) -> Path:
        if self._create:
            self.folder.mkdir(parents=True, exist_ok=True)
        return self.folder / self.document_filename(doc)

    def pull(self, doc: str) -> bytes | None:
        path = self.storage_path(doc, Path())
        return path.read_bytes() if path.is_file() else None

    def upload(self, doc: str, data: bytes) -> None:
        path = self.storage_path(doc, Path())
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_bytes(data)
        tmp.replace(path)

    def status(self) -> dict[str, Any]:
        info = super().status()
        info.update({"folder_path": str(self.folder), "exists": self.folder.is_dir()})
        return info
