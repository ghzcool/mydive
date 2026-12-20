"""Tests for MCP client, security checks, manager, agent tool and settings UI."""

from __future__ import annotations

import json
import shutil
import sys
import time
from pathlib import Path
from typing import Any

import httpx
import pytest

from mydive.config import Config
from mydive.mcp import (
    MCPClient,
    MCPManager,
    MCPTrustError,
    check_server_trust,
    search_mcp_registry,
)
from mydive.agent import MAIN_SESSION_TOOLS
from mydive.tools import build_default_registry
from mydive.tools.mcp import MCPTool


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


FAKE_SERVER_SOURCE = r'''
import json
import sys

for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    try:
        msg = json.loads(line)
    except Exception:
        continue
    if "id" not in msg:
        continue
    method = msg.get("method")
    params = msg.get("params") or {}
    if method == "initialize":
        result = {
            "protocolVersion": "2024-11-05",
            "capabilities": {"tools": {}, "resources": {}, "prompts": {}},
            "serverInfo": {"name": "fake", "version": "1.0"},
        }
    elif method == "tools/list":
        result = {
            "tools": [
                {
                    "name": "echo",
                    "description": "Echo text back",
                    "inputSchema": {
                        "type": "object",
                        "properties": {"text": {"type": "string", "description": "text to echo"}},
                        "required": ["text"],
                    },
                }
            ]
        }
    elif method == "tools/call":
        args = params.get("arguments") or {}
        result = {
            "content": [{"type": "text", "text": "ECHO:" + str(args.get("text", ""))}],
            "isError": False,
        }
    elif method == "resources/list":
        result = {"resources": [{"uri": "mem://note", "name": "note", "mimeType": "text/plain"}]}
    elif method == "resources/read":
        result = {"contents": [{"uri": params.get("uri"), "mimeType": "text/plain", "text": "resource body"}]}
    elif method == "prompts/list":
        result = {"prompts": [{"name": "greet", "description": "Greeting prompt"}]}
    elif method == "prompts/get":
        result = {"messages": [{"role": "user", "content": {"type": "text", "text": "hello prompt"}}]}
    elif method == "ping":
        result = {"ok": True}
    else:
        print(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "error": {"code": -32601, "message": "unknown method"}}), flush=True)
        continue
    print(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": result}), flush=True)
'''


def _cfg(tmp_path: Path, **extra: Any) -> Config:
    data = {
        "llm": {"max_steps": 8, "context_window_tokens": 100000},
        "images": {"enabled": False},
        "memory": {"path": ".mydive/memory.md"},
        "skills": {"path": ".mydive/skills.md", "auto_learn": False},
        "mcp": {"path": ".mydive/mcp_servers.json", "timeout_s": 10},
    }
    data.update(extra)
    return Config(data, tmp_path)


def test_mcp_client_stdio_roundtrip(tmp_path: Path):
    script = tmp_path / "fake_mcp_server.py"
    script.write_text(FAKE_SERVER_SOURCE, encoding="utf-8")
    client = MCPClient(
        {
            "id": "fake",
            "transport": "stdio",
            "command": sys.executable,
            "args": ["-u", str(script)],
            "timeout_s": 10,
            "startup_timeout_s": 10,
        }
    )
    try:
        info = client.connect()
        assert info["connected"] is True and info["server_info"]["name"] == "fake"
        tools = client.list_tools()
        assert tools and tools[0]["name"] == "echo"
        result = client.call_tool("echo", {"text": "hello"})
        assert result["content"][0]["text"] == "ECHO:hello"
        resources = client.list_resources()
        assert resources[0]["uri"] == "mem://note"
        read = client.read_resource("mem://note")
        assert read["contents"][0]["text"] == "resource body"
        prompts = client.list_prompts()
        assert prompts[0]["name"] == "greet"
        prompt = client.get_prompt("greet", {})
        assert prompt["messages"][0]["content"]["text"] == "hello prompt"
        assert client.request("ping") == {"ok": True}
    finally:
        client.close()
    assert not client.connected


def test_mcp_client_http_streamable_roundtrip():
    seen_headers: list[dict[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_headers.append(dict(request.headers))
        if request.method == "DELETE":
            return httpx.Response(204)
        payload = json.loads(request.content.decode("utf-8"))
        if "id" not in payload:
            assert payload.get("method") == "notifications/initialized"
            return httpx.Response(202)
        method = payload.get("method")
        if method == "initialize":
            return httpx.Response(
                200,
                headers={"Mcp-Session-Id": "sess-123", "Content-Type": "application/json"},
                json={
                    "jsonrpc": "2.0",
                    "id": payload["id"],
                    "result": {
                        "protocolVersion": "2024-11-05",
                        "capabilities": {"tools": {}},
                        "serverInfo": {"name": "http-fake", "version": "1"},
                    },
                },
            )
        if method == "tools/list":
            body = (
                'event: message\n'
                'data: {"jsonrpc":"2.0","id":' + str(payload["id"]) + ',"result":{"tools":[{"name":"ping"}]}}\n\n'
            )
            return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, content=body.encode("utf-8"))
        if method == "tools/call":
            return httpx.Response(
                200,
                json={
                    "jsonrpc": "2.0",
                    "id": payload["id"],
                    "result": {"content": [{"type": "text", "text": "pong"}]},
                },
            )
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    client = MCPClient(
        {"id": "httpfake", "transport": "http", "url": "https://example.test/mcp", "timeout_s": 10},
        http_client_factory=lambda **kw: httpx.Client(transport=transport, **kw),
    )
    try:
        client.connect()
        tools = client.list_tools()
        assert tools[0]["name"] == "ping"
        result = client.call_tool("ping", {})
        assert result["content"][0]["text"] == "pong"
        assert any("sess-123" in h.get("mcp-session-id", "") for h in seen_headers[2:])
    finally:
        client.close()


def _trust_transport(handler):
    return httpx.Client(transport=httpx.MockTransport(handler))


def _trust_candidate() -> dict[str, Any]:
    return {
        "id": "filesystem",
        "name": "filesystem",
        "transport": "stdio",
        "command": "npx",
        "args": ["-y", "@acme/mcp-fs"],
        "source_url": "https://github.com/acme/mcp-fs",
    }


def test_trust_check_verifies_against_official_registry_npm_github_and_osv():
    seen_paths: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        seen_paths.append(path)
        if path.startswith("/v0/servers"):
            return httpx.Response(
                200,
                json={
                    "servers": [
                        {
                            "server": {
                                "name": "io.acme/filesystem",
                                "version": "1.0.0",
                                "repository": {"url": "https://github.com/acme/mcp-fs"},
                                "packages": [
                                    {"registry_name": "npm", "name": "@acme/mcp-fs", "version": "1.0.0"}
                                ],
                            }
                        }
                    ]
                },
            )
        if path.startswith("/@acme") and "mcp-fs" in path:
            return httpx.Response(
                200,
                json={
                    "name": "@acme/mcp-fs",
                    "dist-tags": {"latest": "1.0.0"},
                    "versions": {
                        "1.0.0": {
                            "repository": {"url": "https://github.com/acme/mcp-fs"},
                            "deprecated": "",
                        }
                    },
                },
            )
        if path.startswith("/repos/acme/mcp-fs"):
            return httpx.Response(
                200,
                json={
                    "full_name": "acme/mcp-fs",
                    "html_url": "https://github.com/acme/mcp-fs",
                    "archived": False,
                    "disabled": False,
                    "stargazers_count": 420,
                    "forks_count": 20,
                    "open_issues_count": 3,
                    "pushed_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                    "license": {"spdx_id": "MIT"},
                },
            )
        if path.startswith("/v1/query"):
            return httpx.Response(200, json={"vulns": []})
        return httpx.Response(404)

    client = _trust_transport(handler)
    try:
        report = check_server_trust(_trust_candidate(), cfg=_cfg(Path(".")), client=client)
    finally:
        client.close()
    assert report["verdict"] == "verified" and report["ok"] is True
    assert report["official"] is True and report["score"] >= 60
    assert any(item["source"] == "osv" and item["status"] == "ok" for item in report["findings"])
    assert any("/v0/servers" in path for path in seen_paths)
    assert any("/repos/acme/mcp-fs" in path for path in seen_paths)
    assert any(path == "/v1/query" for path in seen_paths)


def test_trust_check_blocks_known_vulnerability_and_insecure_http():
    def vuln_handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.startswith("/v0/servers"):
            return httpx.Response(200, json={"servers": []})
        if path.startswith("/repos/acme/mcp-fs"):
            return httpx.Response(
                200,
                json={
                    "full_name": "acme/mcp-fs",
                    "archived": False,
                    "disabled": False,
                    "stargazers_count": 200,
                    "pushed_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                    "license": {"spdx_id": "MIT"},
                },
            )
        if path.startswith("/v1/query"):
            return httpx.Response(200, json={"vulns": [{"id": "GHSA-test-1234", "summary": "bad"}]})
        return httpx.Response(
            200,
            json={
                "name": "@acme/mcp-fs",
                "dist-tags": {"latest": "1.0.0"},
                "versions": {"1.0.0": {"repository": {"url": "https://github.com/acme/mcp-fs"}}},
            },
        )

    client = _trust_transport(vuln_handler)
    try:
        report = check_server_trust(_trust_candidate(), cfg=_cfg(Path(".")), client=client)
    finally:
        client.close()
    assert report["verdict"] == "blocked" and report["ok"] is False
    assert any("GHSA-test-1234" in err for err in report["errors"])

    def no_network(request: httpx.Request) -> httpx.Response:  # pragma: no cover
        raise AssertionError(f"unexpected trust request: {request.url}")

    client2 = _trust_transport(no_network)
    try:
        report2 = check_server_trust(
            {"transport": "http", "url": "http://remote.example/mcp"},
            cfg=_cfg(Path(".")),
            client=client2,
        )
    finally:
        client2.close()
    assert report2["verdict"] == "blocked"
    assert any("plain HTTP" in err for err in report2["errors"])


def test_search_mcp_registry_normalizes_entries():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "servers": [
                    {
                        "server": {
                            "name": "io.acme/weather",
                            "title": "Weather",
                            "description": "Forecasts",
                            "version": "2.0",
                            "repository": {"url": "https://github.com/acme/weather"},
                            "packages": [{"registry_name": "npm", "name": "@acme/weather"}],
                            "remotes": [{"url": "https://weather.example/mcp"}],
                        }
                    }
                ]
            },
        )

    client = _trust_transport(handler)
    try:
        result = search_mcp_registry("weather", cfg=_cfg(Path(".")), client=client)
    finally:
        client.close()
    assert result["error"] == ""
    assert result["servers"][0]["name"] == "io.acme/weather"
    assert result["servers"][0]["official"] is True


class FakeMCPClient:
    def __init__(self, server: dict[str, Any]):
        self.server = dict(server)
        self.connected = False
        self.server_info = {"name": "fake", "version": "1"}
        self.server_capabilities = {"tools": {}, "resources": {}, "prompts": {}}
        self.closed = False
        self.calls: list[tuple[str, Any]] = []

    def connect(self):
        self.connected = True
        return {"connected": True, "server_info": self.server_info}

    def close(self):
        self.closed = True
        self.connected = False

    def list_tools(self):
        self.calls.append(("list_tools", None))
        return [
            {
                "name": "echo",
                "description": "Echo text",
                "inputSchema": {
                    "type": "object",
                    "properties": {"text": {"type": "string", "description": "Text"}},
                    "required": ["text"],
                },
            }
        ]

    def call_tool(self, name: str, arguments: dict[str, Any]):
        self.calls.append(("call_tool", (name, arguments)))
        return {"content": [{"type": "text", "text": f"{name}:{arguments.get('text', '')}"}]}

    def list_resources(self):
        return [{"uri": "memo://1", "name": "Note", "mimeType": "text/plain"}]

    def read_resource(self, uri: str):
        return {"contents": [{"uri": uri, "mimeType": "text/plain", "text": "body"}]}

    def list_prompts(self):
        return [{"name": "greet", "description": "Hi"}]

    def get_prompt(self, name: str, arguments: dict[str, Any]):
        return {"messages": [{"role": "user", "content": {"type": "text", "text": name}}]}

    def request(self, method: str, params: dict[str, Any] | None = None):
        return {"method": method, "params": params or {}}


def _verified_report() -> dict[str, Any]:
    return {
        "ok": True,
        "verdict": "verified",
        "risk": "low",
        "score": 85,
        "summary": "Verified by trusted sources",
        "checked_at": "2026-01-01T00:00:00+00:00",
        "checked_ts": time.time(),
        "findings": [
            {"source": "official_mcp_registry", "status": "ok", "message": "listed"}
        ],
        "warnings": [],
        "errors": [],
    }


def _manager(tmp_path: Path, monkeypatch, *, verdict: str = "verified", confirm_client: bool = True):
    created: list[FakeMCPClient] = []
    checks: list[dict[str, Any]] = []

    def check(server: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
        checks.append(dict(server))
        if verdict == "blocked":
            return {
                **_verified_report(),
                "ok": False,
                "verdict": "blocked",
                "risk": "high",
                "score": 0,
                "summary": "Blocked: known vulnerability",
                "errors": ["known vulnerability"],
                "findings": [
                    {"source": "osv", "status": "error", "message": "known vulnerability"}
                ],
            }
        return _verified_report()

    def factory(server: dict[str, Any]) -> FakeMCPClient:
        client = FakeMCPClient(server)
        created.append(client)
        return client

    manager = MCPManager(
        _cfg(tmp_path),
        client_factory=factory,
        trust_checker=check,
    )
    return manager, created, checks


def test_manager_requires_confirmation_and_trust(tmp_path: Path, monkeypatch):
    manager, created, checks = _manager(tmp_path, monkeypatch)
    candidate = _trust_candidate()
    with pytest.raises(PermissionError):
        manager.add_server(candidate)
    summary = manager.add_server(candidate, confirmed=True)
    assert summary["id"] == "filesystem" and summary["trust"]["verdict"] == "verified"
    assert checks and not created
    with pytest.raises(PermissionError):
        manager.connect_server("filesystem")
    # Connecting with confirmation works and caches tools.
    connected = manager.connect_server("filesystem", confirmed=True)
    assert connected["connected"] is True and connected["tool_count"] == 1
    assert created and created[0].connected is True
    tools = manager.list_tools("filesystem")
    assert tools[0]["name"] == "echo"
    result = manager.call_tool("filesystem", "echo", {"text": "hi"})
    assert result["content"][0]["text"] == "echo:hi"
    assert manager.read_resource("filesystem", "memo://1")["contents"][0]["text"] == "body"
    assert manager.get_prompt("filesystem", "greet", {})["messages"][0]["content"]["text"] == "greet"
    assert manager.request("filesystem", "ping", {})["method"] == "ping"
    manager.disconnect_server("filesystem")
    assert manager.server_status("filesystem")["connected"] is False
    manager.remove_server("filesystem", confirmed=True)
    assert manager.list_servers() == []
    manager.close()


def test_manager_blocks_unsafe_server(tmp_path: Path, monkeypatch):
    manager, _created, _checks = _manager(tmp_path, monkeypatch, verdict="blocked")
    with pytest.raises(MCPTrustError):
        manager.add_server(_trust_candidate(), confirmed=True)
    assert manager.list_servers() == []


def test_mcp_tool_checks_trust_then_confirms_install_connect_and_call(tmp_path: Path, monkeypatch):
    manager, created, checks = _manager(tmp_path, monkeypatch)
    events: list[str] = []
    confirm_reasons: list[str] = []

    def check(server: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
        events.append("check")
        checks.append(dict(server))
        return _verified_report()

    manager._trust_checker = check

    def confirm(reason: str) -> bool:
        events.append("confirm")
        confirm_reasons.append(reason)
        return True

    tool = MCPTool({"_manager": manager, "_cfg": _cfg(tmp_path), "_confirm": confirm})
    candidate = _trust_candidate()
    added = tool.run(action="install", server=candidate)
    assert not added.is_error
    assert events[:2] == ["check", "confirm"]
    assert "Проверка безопасности MCP: проверен" in confirm_reasons[0]
    assert '"id": "filesystem"' in added.text
    # call on a disconnected server triggers trust check + connect confirmation
    called = tool.run(action="call", server_id="filesystem", tool="echo", arguments={"text": "hi"})
    assert not called.is_error and "echo:hi" in called.text
    assert created and created[0].connected is True
    assert any("Подключить сервер" in reason for reason in confirm_reasons)
    # Already connected: tools listing uses cached schemas without another confirmation.
    count = len(confirm_reasons)
    listed = tool.run(action="tools", server_id="filesystem")
    assert not listed.is_error
    data = json.loads(listed.text)
    assert data["tools"][0]["name"] == "echo"
    assert data["tools"][0]["parameters"][0]["name"] == "text"
    full = tool.run(action="tools", server_id="filesystem", tool="echo")
    full_data = json.loads(full.text)
    assert full_data["tools"][0]["inputSchema"]["required"] == ["text"]
    assert len(confirm_reasons) == count
    # resources/resources prompt/raw request
    resources = tool.run(action="resources", server_id="filesystem")
    assert "memo://1" in resources.text
    read = tool.run(action="read_resource", server_id="filesystem", uri="memo://1")
    assert "body" in read.text
    prompt = tool.run(action="get_prompt", server_id="filesystem", name="greet")
    assert "greet" in prompt.text
    request = tool.run(action="request", server_id="filesystem", method="ping", params={"x": 1})
    assert '"method": "ping"' in request.text
    manager.close()


def test_mcp_tool_refuses_blocked_and_declined_confirmation(tmp_path: Path, monkeypatch):
    manager, created, _checks = _manager(tmp_path, monkeypatch, verdict="blocked")
    confirm_calls: list[str] = []
    tool = MCPTool(
        {
            "_manager": manager,
            "_cfg": _cfg(tmp_path),
            "_confirm": lambda reason: confirm_calls.append(reason) or True,
        }
    )
    blocked = tool.run(action="install", server=_trust_candidate())
    assert blocked.is_error and "blocked" in blocked.text.lower()
    assert confirm_calls == [] and manager.list_servers() == []

    manager2, created2, checks2 = _manager(tmp_path / "second", monkeypatch)
    tool2 = MCPTool(
        {
            "_manager": manager2,
            "_cfg": _cfg(tmp_path / "second"),
            "_confirm": lambda reason: False,
        }
    )
    declined = tool2.run(action="install", server=_trust_candidate())
    assert declined.is_error and "not confirm" in declined.text.lower()
    assert manager2.list_servers() == [] and not created2


def test_mcp_tool_formats_images_from_call_result(tmp_path: Path, monkeypatch):
    manager, created, _checks = _manager(tmp_path, monkeypatch)
    manager.add_server(_trust_candidate(), confirmed=True)
    manager.connect_server("filesystem", confirmed=True)

    def call_tool(name, arguments):
        return {
            "content": [
                {"type": "text", "text": "picture"},
                {"type": "image", "mimeType": "image/png", "data": "iVBORw0KGgo="},
            ]
        }

    created[0].call_tool = call_tool  # type: ignore[method-assign]
    tool = MCPTool({"_manager": manager, "_cfg": _cfg(tmp_path), "_confirm": lambda r: True})
    result = tool.run(action="call", server_id="filesystem", tool="shot", arguments={})
    assert not result.is_error and "picture" in result.text
    assert result.images and result.images[0].mime == "image/png"
    manager.close()


def test_mcp_tool_registry_wires_shared_manager_and_confirmation(tmp_path: Path):
    cfg = _cfg(tmp_path)
    manager, _created, _checks = _manager(tmp_path, lambda *a, **k: None)
    calls: list[str] = []

    def confirm(reason: str) -> bool:
        calls.append(reason)
        return True

    registry = build_default_registry(cfg, mcp_manager=manager, confirm=confirm)
    tool = registry.get("mcp")
    assert isinstance(tool, MCPTool)
    assert tool._manager is manager and callable(tool._confirm)
    assert "mcp" in MAIN_SESSION_TOOLS
    # Tool-owned manager is not closed when the shared manager was injected.
    tool.close()
    assert manager._servers == {}
    manager.close()


def test_mcp_server_edit_dialog_values_and_transport_switch(qapp, tmp_path: Path):
    from mydive.desktop.mcp_ui import MCPServerEditDialog

    cfg = _cfg(tmp_path)
    dialog = MCPServerEditDialog(cfg=cfg)
    try:
        dialog.name_edit.setText("Example MCP")
        dialog.id_edit.setText("example")
        dialog.command_edit.setText("npx")
        dialog.args_edit.setPlainText("-y\n@acme/mcp")
        dialog.env_edit.setPlainText("TOKEN=${TOKEN}\nMODE=test")
        dialog.source_url_edit.setText("https://github.com/acme/mcp")
        values = dialog.values()
        assert values["transport"] == "stdio" and values["command"] == "npx"
        assert values["args"] == ["-y", "@acme/mcp"]
        assert values["env"] == {"TOKEN": "${TOKEN}", "MODE": "test"}
        dialog.transport_combo.setCurrentIndex(dialog.transport_combo.findData("http"))
        dialog.url_edit.setText("https://example.test/mcp")
        dialog.headers_edit.setPlainText("Authorization=Bearer ${KEY}")
        http_values = dialog.values()
        assert http_values["transport"] == "http" and http_values["url"] == "https://example.test/mcp"
        assert http_values["headers"] == {"Authorization": "Bearer ${KEY}"}
        assert http_values["command"] == "" and http_values["args"] == []
    finally:
        dialog.close()


def test_settings_mcp_section_add_check_delete_and_blocked(qapp, tmp_path: Path, monkeypatch):
    config_path = tmp_path / "config.toml"
    source = Path(__file__).resolve().parents[1] / "config.toml"
    shutil.copy(source, config_path)
    monkeypatch.setattr("mydive.desktop.settings_dialog.is_autostart_enabled", lambda: False)
    monkeypatch.setattr(
        "mydive.desktop.settings_dialog.set_autostart",
        lambda enabled, config_path=None: None,
    )
    manager, created, checks = _manager(tmp_path, monkeypatch)
    from mydive.desktop.settings_dialog import SettingsDialog

    dialog = SettingsDialog(Config.load(config_path), config_path, mcp_manager=manager)
    try:
        dialog.select_tab("mcp")
        assert dialog._mcp_table.rowCount() == 0
        assert dialog._mcp_add_btn.text() == "Добавить сервер…"
        assert dialog._mcp_connect_btn.text() == "Подключить"
        confirm_reasons: list[str] = []
        dialog._confirm_mcp_action = lambda title, text: confirm_reasons.append(text) or True  # type: ignore[method-assign]
        candidate = _trust_candidate()
        assert dialog._save_mcp_candidate(candidate) is True
        assert dialog._mcp_table.rowCount() == 1
        assert "проверен" in dialog._mcp_status_label.text()
        assert confirm_reasons and "Проверка безопасности" in confirm_reasons[0]
        # Select server and connect via UI with confirmation.
        dialog._mcp_table.setCurrentCell(0, 0)
        before_tools = len(created)
        dialog._mcp_connect_clicked()
        assert len(created) == before_tools + 1
        assert manager.server_status("filesystem")["connected"] is True
        assert "подключён" in dialog._mcp_status_label.text()
        dialog._mcp_disconnect_clicked()
        assert manager.server_status("filesystem")["connected"] is False
        # Trust check button refreshes status without a modal dialog.
        dialog._mcp_check_clicked()
        assert "Проверка безопасности" in dialog._mcp_status_label.text()
        # Delete asks confirmation and removes.
        dialog._mcp_delete_clicked()
        assert dialog._mcp_table.rowCount() == 0
    finally:
        dialog.close()

    # Blocked server is refused before any confirmation and never appears in table.
    manager2, _created2, _checks2 = _manager(tmp_path / "blocked", monkeypatch, verdict="blocked")
    dialog2 = SettingsDialog(Config.load(config_path), config_path, mcp_manager=manager2)
    try:
        confirm_calls: list[str] = []
        dialog2._confirm_mcp_action = lambda title, text: confirm_calls.append(text) or True  # type: ignore[method-assign]
        monkeypatch.setattr(
            "mydive.desktop.settings_dialog.QMessageBox.warning",
            lambda *args, **kwargs: None,
        )
        assert dialog2._save_mcp_candidate(_trust_candidate()) is False
        assert confirm_calls == []
        assert dialog2._mcp_table.rowCount() == 0
    finally:
        dialog2.close()
        manager2.close()
