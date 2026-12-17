"""Sync engine: resolves store paths and keeps memory/skills in sync with a provider."""

from __future__ import annotations

import hashlib
import json
import shutil
import threading
import traceback
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from ..config import Config
from .base import (
    DOCUMENT_DEFAULTS,
    DOCUMENT_FILES,
    SyncClient,
    SyncReport,
    parse_document_list,
)

_STATE_LOCK = threading.Lock()
_PUSH_LOCKS: dict[tuple[str, str], threading.Lock] = {}
_PUSH_LOCKS_GUARD = threading.Lock()
_STARTUP_KEYS: set[tuple[str, str]] = set()
_STARTUP_GUARD = threading.Lock()


def _active_sync_name(cfg: Config) -> str:
    return str(cfg.get("sync.active", "local") or "local").strip()


def _is_local(active: str) -> bool:
    return active.lower() in {"", "local", "none"}


def _default_doc_path(cfg: Config, doc: str) -> Path:
    configured = cfg.get(f"{doc}.path", DOCUMENT_DEFAULTS[doc]) or DOCUMENT_DEFAULTS[doc]
    return cfg.resolve_path(str(configured))


def _client_from_config(cfg: Config, name: str | None = None) -> SyncClient:
    from . import create_sync_client

    return create_sync_client(cfg, name)


def resolve_store_paths(cfg: Config) -> dict[str, Path]:
    """Return effective local paths for memory/skills, honoring storage modules."""
    paths = {doc: _default_doc_path(cfg, doc) for doc in DOCUMENT_FILES}
    active = _active_sync_name(cfg)
    if _is_local(active):
        return paths
    client: SyncClient | None = None
    try:
        client = _client_from_config(cfg)
        if not client.local_overrides_paths():
            return paths
        for doc in client.files:
            if doc not in paths:
                continue
            try:
                override = client.storage_path(doc, paths[doc])
            except Exception:
                override = None
            if override is None:
                continue
            # First-time migration: copy an existing local document into the sync folder.
            if not override.exists() and paths[doc].is_file():
                try:
                    override.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(paths[doc], override)
                except OSError:
                    pass
            paths[doc] = override
    except Exception:
        pass
    finally:
        if client is not None:
            try:
                client.close()
            except Exception:  # noqa: BLE001
                pass
    return paths


def _state_path(cfg: Config) -> Path:
    return cfg.resolve_path(".mydive/sync_state.json")


def _load_state(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {"version": 1, "providers": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("providers"), dict):
            return data
    except Exception:  # noqa: BLE001
        pass
    return {"version": 1, "providers": {}}


def _save_state(path: Path, state: dict[str, Any]) -> None:
    with _STATE_LOCK:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_name(path.name + ".tmp")
            tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(path)
        except Exception:  # noqa: BLE001
            pass


def _hash_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _write_local_atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".sync-tmp")
    tmp.write_bytes(data)
    tmp.replace(path)


def _log(on_log: Callable[[str], None] | None, message: str) -> None:
    if on_log is not None:
        try:
            on_log(message)
        except Exception:  # noqa: BLE001
            pass


def _doc_state(state: dict[str, Any], provider: str) -> dict[str, Any]:
    providers = state.setdefault("providers", {})
    entry = providers.setdefault(provider, {})
    docs = entry.setdefault("docs", {})
    return docs


def _sync_one(
    cfg: Config,
    client: SyncClient,
    doc: str,
    state: dict[str, Any],
    *,
    pull: bool = True,
    push: bool = True,
    on_log: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    local_path = _default_doc_path(cfg, doc)
    previous = str(_doc_state(state, client.name).get(doc, {}).get("hash") or "")
    local_bytes = local_path.read_bytes() if local_path.is_file() else None
    entry: dict[str, Any] = {"name": doc, "action": "unchanged", "path": str(local_path)}

    if not pull and push:
        if local_bytes is None:
            entry["action"] = "missing"
            return entry
        client.upload(doc, local_bytes)
        final_hash = _hash_bytes(local_bytes)
        _doc_state(state, client.name)[doc] = {
            "hash": final_hash,
            "synced_at": datetime.now().isoformat(timespec="seconds"),
        }
        entry.update({"action": "pushed", "hash": final_hash})
        _log(on_log, f"[sync] {client.name}: pushed {doc} ({local_path.name})")
        return entry

    remote_bytes = client.pull(doc)
    if remote_bytes is None and local_bytes is None:
        entry["action"] = "empty"
        return entry
    if remote_bytes is None and local_bytes is not None:
        if not push:
            entry["action"] = "local-only"
            return entry
        client.upload(doc, local_bytes)
        final = local_bytes
        entry["action"] = "pushed"
    elif local_bytes is None and remote_bytes is not None:
        _write_local_atomic(local_path, remote_bytes)
        final = remote_bytes
        entry["action"] = "pulled"
    elif local_bytes == remote_bytes:
        final = local_bytes
        entry["action"] = "unchanged"
    else:
        local_hash = _hash_bytes(local_bytes or b"")
        remote_hash = _hash_bytes(remote_bytes or b"")
        local_changed = previous != local_hash
        remote_changed = previous != remote_hash
        if remote_changed and not local_changed:
            _write_local_atomic(local_path, remote_bytes)
            final = remote_bytes
            entry["action"] = "pulled"
        elif local_changed and not remote_changed:
            if not push:
                entry["action"] = "local-newer"
                return entry
            client.upload(doc, local_bytes)
            final = local_bytes
            entry["action"] = "pushed"
        else:
            # Both sides changed (or first sync with different content): keep local,
            # save the remote variant as a conflict copy and push local.
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            conflict_path = local_path.with_name(f"{local_path.stem}.sync-conflict-{stamp}{local_path.suffix}")
            _write_local_atomic(conflict_path, remote_bytes or b"")
            if push:
                client.upload(doc, local_bytes or b"")
                final = local_bytes or b""
                entry["action"] = "conflict"
                entry["conflict_path"] = str(conflict_path)
                _log(on_log, f"[sync] {client.name}: conflict for {doc}; saved {conflict_path.name}")
            else:
                final = local_bytes or b""
                entry["action"] = "conflict-local"
                entry["conflict_path"] = str(conflict_path)
    final_hash = _hash_bytes(final or b"")
    _doc_state(state, client.name)[doc] = {
        "hash": final_hash,
        "synced_at": datetime.now().isoformat(timespec="seconds"),
    }
    entry["hash"] = final_hash
    if entry["action"] in {"pushed", "pulled", "unchanged"}:
        _log(on_log, f"[sync] {client.name}: {doc} {entry['action']} ({local_path.name})")
    return entry


def sync_all(
    cfg: Config,
    *,
    on_log: Callable[[str], None] | None = None,
    client: SyncClient | None = None,
) -> dict[str, Any]:
    """Pull/push memory and skills with the active sync provider."""
    active = _active_sync_name(cfg)
    if _is_local(active):
        return SyncReport("local", True, [], "Sync is disabled (local storage).").as_dict()
    owned = client is None
    if client is None:
        try:
            client = _client_from_config(cfg)
        except Exception as exc:  # noqa: BLE001
            message = f"Sync provider '{active}' is not configured: {exc}"
            _log(on_log, "[sync] " + message)
            return SyncReport(active, False, [], message).as_dict()
    files: list[dict[str, Any]] = []
    ok = True
    try:
        if client.local_overrides_paths():
            paths = resolve_store_paths(cfg)
            for doc in client.files:
                files.append(
                    {
                        "name": doc,
                        "action": "folder-direct",
                        "path": str(paths.get(doc, "")),
                    }
                )
            return SyncReport(active, True, files, f"Stored directly in folder: {client.status().get('folder_path', '')}").as_dict()
        state_file = _state_path(cfg)
        state = _load_state(state_file)
        for doc in client.files:
            try:
                files.append(_sync_one(cfg, client, doc, state, on_log=on_log))
            except Exception as exc:  # noqa: BLE001 - one file failure should not abort others
                ok = False
                files.append({"name": doc, "action": "error", "error": f"{type(exc).__name__}: {exc}"})
                _log(on_log, f"[sync] {active}: {doc} error: {type(exc).__name__}: {exc}")
        _save_state(state_file, state)
    finally:
        if owned:
            try:
                client.close()
            except Exception:  # noqa: BLE001
                pass
    report = SyncReport(active, ok, files)
    _log(on_log, report.summary())
    return report.as_dict()


def sync_push_documents(
    cfg: Config,
    docs: list[str] | None = None,
    *,
    on_log: Callable[[str], None] | None = None,
    client: SyncClient | None = None,
) -> dict[str, Any]:
    """Push selected local documents to the active remote provider (no pull)."""
    active = _active_sync_name(cfg)
    if _is_local(active):
        return SyncReport("local", True, [], "Sync is disabled (local storage).").as_dict()
    owned = client is None
    try:
        if client is None:
            client = _client_from_config(cfg)
        if client.local_overrides_paths():
            return SyncReport(active, True, [], "Folder sync stores documents directly; nothing to push.").as_dict()
        wanted = parse_document_list(docs) if docs is not None else client.files
        state_file = _state_path(cfg)
        state = _load_state(state_file)
        files: list[dict[str, Any]] = []
        ok = True
        for doc in [d for d in wanted if d in client.files]:
            try:
                files.append(_sync_one(cfg, client, doc, state, pull=False, push=True, on_log=on_log))
            except Exception as exc:  # noqa: BLE001
                ok = False
                files.append({"name": doc, "action": "error", "error": f"{type(exc).__name__}: {exc}"})
                _log(on_log, f"[sync] {active}: push {doc} error: {type(exc).__name__}: {exc}")
        _save_state(state_file, state)
        return SyncReport(active, ok, files).as_dict()
    except Exception as exc:  # noqa: BLE001
        return SyncReport(active, False, [], f"Sync push failed: {exc}").as_dict()
    finally:
        if client is not None and owned:
            try:
                client.close()
            except Exception:  # noqa: BLE001
                pass


def _push_lock(cfg: Config, active: str) -> threading.Lock:
    key = (str(cfg.root), active)
    with _PUSH_LOCKS_GUARD:
        lock = _PUSH_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _PUSH_LOCKS[key] = lock
        return lock


def schedule_document_push(
    cfg: Config,
    doc: str,
    *,
    on_log: Callable[[str], None] | None = None,
) -> None:
    """Asynchronously push one changed document (used by memory/skills stores)."""
    active = _active_sync_name(cfg)
    if _is_local(active):
        return
    lock = _push_lock(cfg, active)

    def worker() -> None:
        with lock:
            try:
                sync_push_documents(cfg, [doc], on_log=on_log)
            except Exception:  # noqa: BLE001
                _log(on_log, "[sync] push worker error: " + traceback.format_exc().splitlines()[-1])

    threading.Thread(target=worker, daemon=True, name=f"mydive-sync-push-{doc}").start()


def schedule_startup_sync(
    cfg: Config,
    *,
    on_log: Callable[[str], None] | None = None,
    force: bool = False,
) -> None:
    """Run a background pull/push sync once at startup for remote providers."""
    active = _active_sync_name(cfg)
    if _is_local(active):
        return
    key = (str(cfg.root), active)
    with _STARTUP_GUARD:
        if not force and key in _STARTUP_KEYS:
            return
        _STARTUP_KEYS.add(key)

    def worker() -> None:
        try:
            sync_all(cfg, on_log=on_log)
        except Exception:  # noqa: BLE001
            _log(on_log, "[sync] startup sync error: " + traceback.format_exc().splitlines()[-1])

    threading.Thread(target=worker, daemon=True, name="mydive-sync-startup").start()


def sync_status(cfg: Config) -> dict[str, Any]:
    """Return a JSON-serializable description of the active sync configuration."""
    active = _active_sync_name(cfg)
    paths = resolve_store_paths(cfg)
    base = {
        "active": active,
        "local_paths": {doc: str(path) for doc, path in paths.items()},
        "on_startup": bool(cfg.get("sync.on_startup", True)),
        "on_change": bool(cfg.get("sync.on_change", True)),
        "interval_minutes": int(float(cfg.get("sync.interval_minutes", 10) or 10)),
        "files": parse_document_list(cfg.get("sync.files", list(DOCUMENT_FILES))),
    }
    if _is_local(active):
        base.update({"provider": "local", "label": "Локально (без синхронизации)"})
        return base
    try:
        client = _client_from_config(cfg)
        try:
            provider = client.status()
        finally:
            client.close()
        base.update({"provider": active, "provider_status": provider})
        if "label" in provider:
            base["label"] = provider["label"]
    except Exception as exc:  # noqa: BLE001
        base.update({"provider": active, "error": f"{type(exc).__name__}: {exc}"})
    return base


def sync_server_info() -> dict[str, Any]:
    """Static metadata for UI/tests (provider names and labels)."""
    from . import SYNC_CHOICES

    return {"choices": [{"value": value, "label": label} for value, label in SYNC_CHOICES]}
