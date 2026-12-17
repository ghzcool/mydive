"""Tests for memory/skills sync modules (folder, WebDAV, S3, Git) and path resolution."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import httpx
import pytest

from mydive.config import Config
from mydive.memory import MemoryStore
from mydive.sync import resolve_store_paths, sync_all, sync_push_documents, sync_status
from mydive.sync.s3 import S3SyncClient, sign_s3_request
from mydive.sync.webdav import WebDAVSyncClient


def _cfg(tmp_path: Path, sync: dict) -> Config:
    return Config({"sync": sync}, tmp_path)


def test_folder_sync_stores_documents_directly_and_migrates(tmp_path: Path):
    local_memory = tmp_path / ".mydive" / "memory.md"
    MemoryStore(local_memory).save("Пользователя зовут Павел")
    cloud = tmp_path / "Google Drive" / "MyDive"
    cfg = _cfg(
        tmp_path,
        {
            "active": "folder",
            "files": ["memory", "skills"],
            "folder": {"folder_path": str(cloud)},
        },
    )
    paths = resolve_store_paths(cfg)
    assert paths["memory"] == cloud / "memory.md"
    assert paths["skills"] == cloud / "skills.md"
    assert "Павел" in (cloud / "memory.md").read_text(encoding="utf-8")
    # Writes go straight to the selected sync folder.
    MemoryStore(paths["memory"]).save("Отвечать кратко")
    assert "кратко" in (cloud / "memory.md").read_text(encoding="utf-8")
    report = sync_all(cfg)
    assert report["ok"] and report["provider"] == "folder"
    assert report["files"][0]["action"] == "folder-direct"
    status = sync_status(cfg)
    assert status["active"] == "folder"
    assert status["provider_status"]["folder_path"] == str(cloud)


def test_folder_sync_without_existing_local_does_not_fail(tmp_path: Path):
    cfg = _cfg(
        tmp_path,
        {"active": "folder", "files": ["memory"], "folder": {"folder_path": str(tmp_path / "cloud")}},
    )
    paths = resolve_store_paths(cfg)
    assert paths["memory"] == tmp_path / "cloud" / "memory.md"
    assert not paths["memory"].exists()


def test_webdav_sync_push_pull_and_conflict(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("TEST_WEBDAV_PW", "secret")
    storage: dict[str, bytes] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "MKCOL":
            return httpx.Response(201)
        if request.method == "PUT":
            storage[path] = request.content
            return httpx.Response(201)
        if request.method == "GET":
            if path in storage:
                return httpx.Response(200, content=storage[path])
            return httpx.Response(404)
        return httpx.Response(405)

    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    client = WebDAVSyncClient(
        {
            "_root": str(tmp_path),
            "base_url": "https://dav.example/remote",
            "remote_dir": "MyDive",
            "username": "user",
            "password_env": "TEST_WEBDAV_PW",
            "files": ["memory", "skills"],
            "_client": http_client,
        }
    )
    cfg = _cfg(
        tmp_path,
        {
            "active": "webdav",
            "files": ["memory", "skills"],
            "webdav": {
                "base_url": "https://dav.example/remote",
                "remote_dir": "MyDive",
                "username": "user",
                "password_env": "TEST_WEBDAV_PW",
            },
        },
    )
    memory_path = tmp_path / ".mydive" / "memory.md"
    MemoryStore(memory_path).save("Первая запись")

    report = sync_all(cfg, client=client)
    assert report["ok"] and report["provider"] == "webdav"
    by_name = {entry["name"]: entry for entry in report["files"]}
    assert by_name["memory"]["action"] == "pushed"
    remote_path = "/remote/MyDive/memory.md"
    assert remote_path in storage and "Первая" in storage[remote_path].decode("utf-8")

    # Remote changed while local did not: pull.
    storage[remote_path] = "# MyDive persistent memory\n\n- Удалённая запись\n".encode("utf-8")
    report = sync_all(cfg, client=client)
    by_name = {entry["name"]: entry for entry in report["files"]}
    assert by_name["memory"]["action"] == "pulled"
    assert "Удалённая запись" in memory_path.read_text(encoding="utf-8")

    # Local changed: push.
    MemoryStore(memory_path).save("Локальная запись")
    report = sync_all(cfg, client=client)
    by_name = {entry["name"]: entry for entry in report["files"]}
    assert by_name["memory"]["action"] == "pushed"
    assert "Локальная запись" in storage[remote_path].decode("utf-8")

    # Both changed: keep local, save remote conflict copy, push local.
    MemoryStore(memory_path).save("Локальная правка")
    storage[remote_path] = b"# MyDive persistent memory\n\n- Remote edit\n"
    report = sync_all(cfg, client=client)
    by_name = {entry["name"]: entry for entry in report["files"]}
    assert by_name["memory"]["action"] == "conflict"
    conflict_path = Path(by_name["memory"]["conflict_path"])
    assert conflict_path.is_file()
    assert "Remote edit" in conflict_path.read_text(encoding="utf-8")
    assert "Локальная правка" in memory_path.read_text(encoding="utf-8")
    assert "Локальная правка" in storage[remote_path].decode("utf-8")

    # Push-only call uploads local bytes without pulling.
    MemoryStore(memory_path).save("Только вперёд")
    report = sync_push_documents(cfg, ["memory"], on_log=None, client=client)
    assert report["ok"] and report["provider"] == "webdav"
    assert report["files"][0]["action"] == "pushed"
    assert "Только вперёд" in storage[remote_path].decode("utf-8")
    client.close()


def test_s3_signing_and_sync(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("TEST_S3_KEY", "AKIDEXAMPLE")
    monkeypatch.setenv("TEST_S3_SECRET", "SECRETEXAMPLE")
    headers = sign_s3_request(
        method="PUT",
        url="https://s3.example.com/mybucket/mydive/memory.md",
        region="us-east-1",
        service="s3",
        access_key="AKIDEXAMPLE",
        secret_key="SECRETEXAMPLE",
        payload_hash="e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
    )
    auth = headers["Authorization"]
    assert auth.startswith("AWS4-HMAC-SHA256 Credential=AKIDEXAMPLE/")
    assert "/us-east-1/s3/aws4_request" in auth
    assert "SignedHeaders=" in auth and "Signature=" in auth

    storage: dict[str, bytes] = {}
    seen_auth: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_auth.append(request.headers.get("Authorization", ""))
        if request.method == "PUT":
            storage[request.url.path] = request.content
            return httpx.Response(200)
        if request.method == "GET":
            if request.url.path in storage:
                return httpx.Response(200, content=storage[request.url.path])
            return httpx.Response(404)
        return httpx.Response(405)

    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    client = S3SyncClient(
        {
            "_root": str(tmp_path),
            "endpoint": "https://s3.example.com",
            "bucket": "mybucket",
            "prefix": "mydive",
            "region": "us-east-1",
            "access_key_env": "TEST_S3_KEY",
            "secret_key_env": "TEST_S3_SECRET",
            "files": ["memory"],
            "_client": http_client,
        }
    )
    cfg = _cfg(
        tmp_path,
        {
            "active": "s3",
            "files": ["memory"],
            "s3": {
                "endpoint": "https://s3.example.com",
                "bucket": "mybucket",
                "prefix": "mydive",
                "region": "us-east-1",
                "access_key_env": "TEST_S3_KEY",
                "secret_key_env": "TEST_S3_SECRET",
            },
        },
    )
    memory_path = tmp_path / ".mydive" / "memory.md"
    MemoryStore(memory_path).save("S3 запись")
    report = sync_all(cfg, client=client)
    entry = report["files"][0]
    assert report["ok"] and entry["action"] == "pushed"
    key = "/mybucket/mydive/memory.md"
    assert key in storage and "S3 запись" in storage[key].decode("utf-8")
    assert all(a.startswith("AWS4-HMAC-SHA256") for a in seen_auth)

    storage[key] = "# MyDive persistent memory\n\n- Из S3\n".encode("utf-8")
    report = sync_all(cfg, client=client)
    assert report["files"][0]["action"] == "pulled"
    assert "Из S3" in memory_path.read_text(encoding="utf-8")
    client.close()


@pytest.mark.skipif(shutil.which("git") is None, reason="git executable is required")
def test_git_sync_push_and_pull_between_two_computers(tmp_path: Path, monkeypatch):
    env = {"GIT_TERMINAL_PROMPT": "0", "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com"}
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    bare = tmp_path / "remote.git"
    subprocess.run(["git", "init", "--bare", str(bare)], check=True, capture_output=True)
    pc1 = tmp_path / "pc1"
    pc1.mkdir()
    cfg1 = Config(
        {
            "sync": {
                "active": "git",
                "files": ["memory"],
                "git": {
                    "repo_url": str(bare),
                    "repo_dir": ".mydive/sync-repo",
                    "remote": "origin",
                    "branch": "main",
                    "remote_dir": "mydive",
                },
            }
        },
        pc1,
    )
    mem1 = pc1 / ".mydive" / "memory.md"
    MemoryStore(mem1).save("Синхронизация через Git")
    report1 = sync_all(cfg1)
    assert report1["ok"], report1
    assert report1["files"][0]["action"] == "pushed"

    pc2 = tmp_path / "pc2"
    pc2.mkdir()
    cfg2 = Config(
        {
            "sync": {
                "active": "git",
                "files": ["memory"],
                "git": {
                    "repo_url": str(bare),
                    "repo_dir": ".mydive/sync-repo",
                    "remote": "origin",
                    "branch": "main",
                    "remote_dir": "mydive",
                },
            }
        },
        pc2,
    )
    report2 = sync_all(cfg2)
    assert report2["ok"], report2
    assert report2["files"][0]["action"] == "pulled"
    assert "Синхронизация через Git" in (pc2 / ".mydive" / "memory.md").read_text(encoding="utf-8")


def test_sync_tool_status_and_now_for_local(tmp_path: Path):
    from mydive.tools.sync import SyncTool

    cfg = Config({"sync": {"active": "local"}}, tmp_path)
    tool = SyncTool({"_cfg": cfg, "_root": str(tmp_path)})
    status = tool.run(action="status")
    data = json.loads(status.text)
    assert data["active"] == "local"
    now = tool.run(action="now")
    report = json.loads(now.text)
    assert report["provider"] == "local" and report["ok"] is True
