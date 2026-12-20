"""Agent tool for MCP servers: trusted install/connect and full MCP capabilities."""

from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import Any

from ..config import Config
from ..mcp import MCPManager, MCPTrustError
from .base import ImageAttachment, Tool, ToolResult

_VERDICT_LABELS = {
    "verified": "проверен по доверенным источникам",
    "caution": "требует внимания",
    "unverified": "не подтверждён доверенными источниками",
    "blocked": "заблокирован проверкой безопасности",
}


class MCPTool(Tool):
    name = "mcp"
    description = (
        "Work with MCP (Model Context Protocol) servers and everything they expose. "
        "Manage/install: status/list configured servers; search(query) the official MCP catalog; "
        "check candidate/configured server trust; add/install or update a server (always runs a "
        "security/trust check against official MCP registry, npm/PyPI, GitHub and OSV, then asks "
        "the user for explicit confirmation; blocked servers are refused); remove/enable/disable/"
        "connect/disconnect. Use: tools(server_id) lists compact tool names/params (pass tool for "
        "full JSON schema), call(server_id, tool, arguments) invokes any MCP tool, resources/"
        "read_resource, prompts/get_prompt, request(method, params) for raw MCP JSON-RPC methods, "
        "refresh to reload cached capabilities. Before the first call/listing on a disconnected "
        "server it re-checks trust and asks confirmation before connecting. Server config fields: "
        "transport ('stdio' or 'http'), name, description, command, args, env, cwd, url, headers, "
        "package, package_registry, version, source_url, timeout_s, enabled."
    )
    parameters = {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": [
                    "status",
                    "list",
                    "search",
                    "check",
                    "add",
                    "install",
                    "update",
                    "remove",
                    "enable",
                    "disable",
                    "connect",
                    "disconnect",
                    "inspect",
                    "tools",
                    "call",
                    "resources",
                    "read_resource",
                    "prompts",
                    "get_prompt",
                    "request",
                    "refresh",
                ],
                "description": "Operation (default 'status').",
            },
            "server_id": {
                "type": "string",
                "description": "Configured server id or name (optional for status/list; auto when only one server exists).",
            },
            "query": {"type": "string", "description": "Search query for action='search' in the official MCP registry."},
            "limit": {"type": "integer", "description": "Max catalog search results (default 10, max 50)."},
            "server": {
                "type": "object",
                "description": "Server configuration object for add/install/update/check (transport, name, command/args/env or url/headers, package/source_url/version).",
                "additionalProperties": True,
            },
            "connect": {
                "type": "boolean",
                "description": "For add/install: connect immediately after saving (same confirmation covers trust check).",
            },
            "tool": {
                "type": "string",
                "description": "MCP tool name for action='call', or filter for action='tools' to show its full schema.",
            },
            "arguments": {
                "type": "object",
                "description": "Arguments object for action='call' or 'get_prompt'.",
                "additionalProperties": True,
            },
            "uri": {"type": "string", "description": "Resource URI for action='read_resource'."},
            "name": {"type": "string", "description": "Prompt name for action='get_prompt'."},
            "method": {"type": "string", "description": "Raw MCP JSON-RPC method for action='request'."},
            "params": {
                "type": "object",
                "description": "Params object for action='request'.",
                "additionalProperties": True,
            },
            "refresh": {"type": "boolean", "description": "Refresh cached tools/resources/prompts from the server."},
            "full": {"type": "boolean", "description": "For action='tools': return full schemas for all tools."},
        },
        "required": ["action"],
    }

    def __init__(self, options: dict[str, Any] | None = None):
        super().__init__(options)
        self._cfg = self.options.get("_cfg")
        self._manager = self.options.get("_manager")
        self._confirm = self.options.get("_confirm")
        self._on_log = self.options.get("_on_log")
        self._owns_manager = False
        if self._manager is None:
            cfg = self._cfg
            if cfg is None:
                root = Path(str(self.options.get("_root", "."))).expanduser()
                cfg = Config({}, root)
            self._manager = MCPManager(cfg, on_log=self._on_log)
            self._owns_manager = True

    def close(self) -> None:
        if self._owns_manager and self._manager is not None:
            try:
                self._manager.close()
            except Exception:  # noqa: BLE001
                pass
            self._owns_manager = False

    # --- formatting / helpers -------------------------------------------
    def _max_chars(self) -> int:
        try:
            if self._cfg is not None:
                return max(1000, int(self._cfg.get("mcp.max_output_chars", 12000) or 12000))
        except Exception:  # noqa: BLE001
            pass
        return 12000

    def _json(self, data: Any) -> str:
        text = json.dumps(data, ensure_ascii=False, indent=2, default=str)
        limit = self._max_chars()
        if len(text) > limit:
            text = text[:limit] + f"\n... [output truncated: {len(text) - limit} chars omitted]"
        return text

    @staticmethod
    def _target_text(server: dict[str, Any]) -> str:
        transport = str(server.get("transport") or "stdio").lower()
        if transport == "http":
            return str(server.get("url") or "")[:180]
        args = server.get("args") or []
        if not isinstance(args, (list, tuple)):
            args = [str(args)]
        command = " ".join([str(server.get("command") or ""), *[str(a) for a in args]]).strip()
        return command[:180]

    @staticmethod
    def _trust_brief(report: dict[str, Any]) -> str:
        verdict = str(report.get("verdict") or "unverified")
        label = _VERDICT_LABELS.get(verdict, verdict)
        summary = str(report.get("summary") or "").strip()
        warnings = list(report.get("warnings") or [])
        parts = [f"Проверка безопасности MCP: {label} (оценка {report.get('score', 0)})."]
        if summary and summary.lower() not in label.lower():
            parts.append(summary[:260])
        if warnings:
            parts.append("Предупреждения: " + "; ".join(str(w)[:120] for w in warnings[:3]))
        return " ".join(parts)[:520]

    def _confirm_result(self, reason: str) -> ToolResult | None:
        if not callable(self._confirm):
            return ToolResult(
                text=(
                    "Error: explicit user confirmation is required before this MCP action, "
                    f"but no confirmation UI is available: {reason}"
                ),
                is_error=True,
            )
        try:
            approved = bool(self._confirm(reason))
        except Exception as exc:  # noqa: BLE001
            return ToolResult(text=f"Error: confirmation failed: {exc}", is_error=True)
        if not approved:
            return ToolResult(text="Action cancelled: user did not confirm the MCP operation.", is_error=True)
        return None

    def _auto_server_id(self, server_id: Any) -> str:
        sid = str(server_id or "").strip()
        if sid:
            return sid
        servers = self._manager.list_servers()
        if len(servers) == 1:
            return str(servers[0]["id"])
        if not servers:
            raise ValueError("no MCP servers configured; add/install one first")
        ids = ", ".join(str(item["id"]) for item in servers[:20])
        raise ValueError(f"server_id is required; configured servers: {ids}")

    def _ensure_connected(self, server_id: str) -> ToolResult | None:
        status = self._manager.server_status(server_id)
        if status.get("connected"):
            return None
        if not bool(status.get("enabled", True)):
            return ToolResult(
                text=f"MCP server '{status.get('id', server_id)}' is disabled; enable it in Settings → MCP or with mcp action='enable'.",
                is_error=True,
            )
        report = self._manager.ensure_trust(server_id)
        if str(report.get("verdict")) == "blocked":
            return ToolResult(
                text="MCP server blocked by security check: "
                + str(report.get("summary") or "; ".join(report.get("errors") or [])),
                is_error=True,
            )
        target = self._target_text(status)
        reason = (
            f"MCP-сервер «{status.get('name') or status.get('id')}» ({target}). "
            f"{self._trust_brief(report)} Подключить сервер и разрешить вызовы его инструментов?"
        )
        denied = self._confirm_result(reason)
        if denied is not None:
            return denied
        try:
            self._manager.connect_server(
                server_id,
                trust_report=report,
                confirmed=True,
            )
        except Exception as exc:  # noqa: BLE001
            return ToolResult(
                text=f"Error connecting MCP server '{server_id}': {type(exc).__name__}: {exc}",
                is_error=True,
            )
        return None

    @staticmethod
    def _format_tools(tools: list[dict[str, Any]], *, full: bool = False) -> list[dict[str, Any]]:
        formatted: list[dict[str, Any]] = []
        for tool in tools:
            if not isinstance(tool, dict):
                continue
            if full:
                formatted.append(tool)
                continue
            schema = tool.get("inputSchema") if isinstance(tool.get("inputSchema"), dict) else {}
            props = schema.get("properties") if isinstance(schema.get("properties"), dict) else {}
            required = list(schema.get("required") or [])
            params = []
            for name, spec in props.items():
                spec = spec if isinstance(spec, dict) else {}
                param: dict[str, Any] = {
                    "name": str(name),
                    "type": str(spec.get("type") or "any"),
                    "required": name in required,
                }
                if spec.get("description"):
                    param["description"] = str(spec.get("description"))[:120]
                if spec.get("enum"):
                    param["enum"] = spec.get("enum")
                params.append(param)
            description = str(tool.get("description") or "")
            formatted.append(
                {
                    "name": str(tool.get("name") or ""),
                    "description": description[:240],
                    "parameters": params,
                }
            )
        return formatted

    def _format_content_result(self, result: dict[str, Any]) -> ToolResult:
        texts: list[str] = []
        images: list[ImageAttachment] = []
        content = result.get("content") if isinstance(result, dict) else None
        if isinstance(content, list):
            for item in content:
                if not isinstance(item, dict):
                    continue
                kind = str(item.get("type") or "")
                if kind == "text":
                    texts.append(str(item.get("text") or ""))
                elif kind == "image":
                    mime = str(item.get("mimeType") or item.get("mime_type") or "image/png")
                    raw = str(item.get("data") or "")
                    try:
                        data = base64.b64decode(raw)
                    except Exception:  # noqa: BLE001
                        data = b""
                    if data:
                        images.append(ImageAttachment(data=data, mime=mime, label="mcp-image"))
                        texts.append(f"[image: {mime}, {len(data)} bytes]")
                    else:
                        texts.append(f"[image: {mime}, empty/invalid base64]")
                elif kind == "audio":
                    mime = str(item.get("mimeType") or "audio")
                    raw = str(item.get("data") or "")
                    texts.append(f"[audio: {mime}, base64 {len(raw)} chars]")
                elif kind == "resource":
                    resource = item.get("resource") if isinstance(item.get("resource"), dict) else {}
                    uri = str(resource.get("uri") or "")
                    if resource.get("text") is not None:
                        texts.append(f"[resource {uri}]\n{resource.get('text')}")
                    elif resource.get("blob") is not None:
                        mime = str(resource.get("mimeType") or "application/octet-stream")
                        raw = str(resource.get("blob") or "")
                        if mime.lower().startswith("image/"):
                            try:
                                data = base64.b64decode(raw)
                            except Exception:  # noqa: BLE001
                                data = b""
                            if data:
                                images.append(ImageAttachment(data=data, mime=mime, label="mcp-resource"))
                                texts.append(f"[resource image {uri}: {mime}, {len(data)} bytes]")
                        else:
                            texts.append(f"[resource {uri}: {mime}, base64 {len(raw)} chars]")
                    else:
                        texts.append(f"[resource {uri}]")
                elif kind == "resource_link":
                    uri = str(item.get("uri") or "")
                    name = str(item.get("name") or "")
                    texts.append(f"[resource_link {name}: {uri}]")
                else:
                    texts.append(json.dumps(item, ensure_ascii=False, default=str))
        structured = result.get("structuredContent") if isinstance(result, dict) else None
        if structured is not None and not texts:
            texts.append(json.dumps(structured, ensure_ascii=False, indent=2, default=str))
        if not texts and not images:
            texts.append(json.dumps(result, ensure_ascii=False, indent=2, default=str))
        text = "\n".join(texts)
        limit = self._max_chars()
        if len(text) > limit:
            text = text[:limit] + f"\n... [MCP output truncated: {len(text) - limit} chars omitted]"
        return ToolResult(text=text, images=images, is_error=bool(result.get("isError")))

    def _format_resource_result(self, result: dict[str, Any]) -> ToolResult:
        texts: list[str] = []
        images: list[ImageAttachment] = []
        contents = result.get("contents") if isinstance(result, dict) else None
        if not isinstance(contents, list):
            return ToolResult(text=self._json(result))
        for item in contents:
            if not isinstance(item, dict):
                continue
            uri = str(item.get("uri") or "")
            mime = str(item.get("mimeType") or "")
            if item.get("text") is not None:
                texts.append(f"[{uri} ({mime})]\n{item.get('text')}")
            elif item.get("blob") is not None:
                raw = str(item.get("blob") or "")
                if mime.lower().startswith("image/") or mime.lower().startswith("audio/"):
                    try:
                        data = base64.b64decode(raw)
                    except Exception:  # noqa: BLE001
                        data = b""
                    if data and mime.lower().startswith("image/"):
                        images.append(ImageAttachment(data=data, mime=mime, label="mcp-resource"))
                        texts.append(f"[{uri}: {mime}, {len(data)} bytes]")
                    else:
                        texts.append(f"[{uri}: {mime}, base64 {len(raw)} chars]")
                else:
                    texts.append(f"[{uri}: {mime}, base64 {len(raw)} chars]")
            else:
                texts.append(json.dumps(item, ensure_ascii=False, default=str))
        text = "\n".join(texts) or self._json(result)
        limit = self._max_chars()
        if len(text) > limit:
            text = text[:limit] + f"\n... [MCP resource truncated: {len(text) - limit} chars omitted]"
        return ToolResult(text=text, images=images)

    @staticmethod
    def _suggested_server(entry: dict[str, Any]) -> dict[str, Any] | None:
        name = str(entry.get("title") or entry.get("name") or "").split("/")[-1] or "mcp"
        for remote in entry.get("remotes") or []:
            if isinstance(remote, str) and remote.startswith(("http://", "https://")):
                return {
                    "name": name,
                    "transport": "http",
                    "url": remote,
                    "source_url": entry.get("repository") or "",
                    "description": entry.get("description") or "",
                }
        for pkg in entry.get("packages") or []:
            if not isinstance(pkg, dict) or not pkg.get("name"):
                continue
            registry = str(pkg.get("registry") or "").lower()
            pkg_name = str(pkg["name"])
            if registry == "npm" or pkg_name.startswith("@"):
                return {
                    "name": name,
                    "transport": "stdio",
                    "command": "npx",
                    "args": ["-y", pkg_name],
                    "package": pkg_name,
                    "package_registry": "npm",
                    "version": str(pkg.get("version") or ""),
                    "source_url": entry.get("repository") or "",
                    "description": entry.get("description") or "",
                }
            return {
                "name": name,
                "transport": "stdio",
                "command": "uvx",
                "args": [pkg_name],
                "package": pkg_name,
                "package_registry": "pypi",
                "version": str(pkg.get("version") or ""),
                "source_url": entry.get("repository") or "",
                "description": entry.get("description") or "",
            }
        return None

    # --- main dispatch --------------------------------------------------
    def run(self, action: str = "status", **kwargs: Any) -> ToolResult:
        op = str(action or "status").strip().lower()
        manager: MCPManager = self._manager

        if op in {"status", "list"}:
            server_id = str(kwargs.get("server_id") or "").strip()
            if server_id:
                return ToolResult(text=self._json(manager.inspect_server(server_id)))
            return ToolResult(
                text=self._json(
                    {
                        "servers": manager.list_servers(),
                        "count": len(manager.list_servers()),
                    }
                )
            )

        if op in {"search", "catalog", "search_registry"}:
            query = str(kwargs.get("query") or "").strip()
            if not query:
                raise ValueError("query is required for mcp action='search'")
            result = manager.search_registry(query, limit=int(kwargs.get("limit") or 10))
            if isinstance(result, dict):
                for entry in result.get("servers") or []:
                    if isinstance(entry, dict):
                        suggested = self._suggested_server(entry)
                        if suggested is not None:
                            entry["suggested_server"] = suggested
            return ToolResult(text=self._json(result))

        if op == "check":
            server_arg = kwargs.get("server")
            if isinstance(server_arg, dict) and server_arg:
                report = manager.check_server(server_arg, force=True, persist=False)
            else:
                sid = self._auto_server_id(kwargs.get("server_id"))
                report = manager.check_server(sid, force=True, persist=True)
            return ToolResult(text=self._json(report))

        if op in {"add", "install", "register"}:
            server_arg = kwargs.get("server")
            if not isinstance(server_arg, dict) or not server_arg:
                raise ValueError("server object is required for mcp action='add'/'install'")
            candidate = dict(server_arg)
            report = manager.check_server(candidate, force=True, persist=False)
            if str(report.get("verdict")) == "blocked":
                return ToolResult(
                    text=self._json(
                        {
                            "error": "MCP server blocked by security check; not installed",
                            "trust": report,
                        }
                    ),
                    is_error=True,
                )
            server_name = str(candidate.get("name") or candidate.get("id") or candidate.get("command") or candidate.get("url") or "MCP")
            reason = (
                f"Установить MCP-сервер «{server_name}» ({self._target_text(candidate)}). "
                f"{self._trust_brief(report)} Подтвердить установку?"
            )
            denied = self._confirm_result(reason)
            if denied is not None:
                return denied
            try:
                saved = manager.add_server(candidate, trust_report=report, confirmed=True)
            except MCPTrustError as exc:
                return ToolResult(text=self._json({"error": str(exc), "trust": exc.report}), is_error=True)
            sid = str(saved["id"])
            result: dict[str, Any] = {"added": saved}
            if bool(kwargs.get("connect", False)):
                try:
                    connected = manager.connect_server(sid, trust_report=report, confirmed=True)
                    result["connected"] = connected
                except Exception as exc:  # noqa: BLE001
                    result["connect_error"] = f"{type(exc).__name__}: {exc}"
                    return ToolResult(text=self._json(result), is_error=True)
            return ToolResult(text=self._json(result))

        if op in {"update", "edit"}:
            sid = self._auto_server_id(kwargs.get("server_id"))
            changes = kwargs.get("server")
            if not isinstance(changes, dict) or not changes:
                raise ValueError("server object with fields to change is required for mcp action='update'")
            existing = manager.get_server(sid)
            candidate = {**existing, **changes, "id": existing["id"]}
            report = manager.check_server(candidate, force=True, persist=False)
            if str(report.get("verdict")) == "blocked":
                return ToolResult(
                    text=self._json({"error": "MCP server change blocked by security check", "trust": report}),
                    is_error=True,
                )
            reason = (
                f"Изменить MCP-сервер «{existing.get('name') or existing.get('id')}» ({self._target_text(candidate)}). "
                f"{self._trust_brief(report)} Подтвердить изменение?"
            )
            denied = self._confirm_result(reason)
            if denied is not None:
                return denied
            try:
                saved = manager.update_server(
                    sid, changes, trust_report=report, confirmed=True
                )
            except MCPTrustError as exc:
                return ToolResult(text=self._json({"error": str(exc), "trust": exc.report}), is_error=True)
            return ToolResult(text=self._json({"updated": saved}))

        if op in {"remove", "uninstall", "delete"}:
            sid = self._auto_server_id(kwargs.get("server_id"))
            info = manager.server_status(sid)
            reason = (
                f"Удалить MCP-сервер «{info.get('name') or info.get('id')}» "
                f"({self._target_text(info)}) из настроек MyDive?"
            )
            denied = self._confirm_result(reason)
            if denied is not None:
                return denied
            return ToolResult(text=self._json(manager.remove_server(sid, confirmed=True)))

        if op in {"enable", "disable"}:
            sid = self._auto_server_id(kwargs.get("server_id"))
            return ToolResult(
                text=self._json(manager.set_enabled(sid, op == "enable"))
            )

        if op == "disconnect":
            sid = self._auto_server_id(kwargs.get("server_id"))
            return ToolResult(text=self._json(manager.disconnect_server(sid)))

        if op == "connect":
            sid = self._auto_server_id(kwargs.get("server_id"))
            status = manager.server_status(sid)
            if status.get("connected"):
                return ToolResult(text=self._json({"connected": status}))
            report = manager.ensure_trust(sid)
            if str(report.get("verdict")) == "blocked":
                return ToolResult(
                    text=self._json({"error": "MCP server blocked by security check", "trust": report}),
                    is_error=True,
                )
            reason = (
                f"MCP-сервер «{status.get('name') or status.get('id')}» ({self._target_text(status)}). "
                f"{self._trust_brief(report)} Подключить сервер и разрешить вызовы его инструментов?"
            )
            denied = self._confirm_result(reason)
            if denied is not None:
                return denied
            try:
                connected = manager.connect_server(sid, trust_report=report, confirmed=True)
            except MCPTrustError as exc:
                return ToolResult(text=self._json({"error": str(exc), "trust": exc.report}), is_error=True)
            return ToolResult(text=self._json({"connected": connected}))

        if op == "inspect":
            sid = self._auto_server_id(kwargs.get("server_id"))
            return ToolResult(text=self._json(manager.inspect_server(sid)))

        if op in {"tools", "list_tools"}:
            sid = self._auto_server_id(kwargs.get("server_id"))
            error = self._ensure_connected(sid)
            if error is not None:
                return error
            tool_filter = str(kwargs.get("tool") or "").strip()
            full = bool(kwargs.get("full", False)) or bool(tool_filter)
            try:
                tools = manager.list_tools(sid, refresh=bool(kwargs.get("refresh", False)))
            except Exception as exc:  # noqa: BLE001
                return ToolResult(
                    text=f"Error listing MCP tools on '{sid}': {type(exc).__name__}: {exc}",
                    is_error=True,
                )
            if tool_filter:
                tools = [
                    item
                    for item in tools
                    if tool_filter.lower() in str(item.get("name") or "").lower()
                ]
            data = {
                "server_id": sid,
                "count": len(tools),
                "tools": self._format_tools(tools, full=full),
            }
            return ToolResult(text=self._json(data))

        if op in {"call", "call_tool"}:
            sid = self._auto_server_id(kwargs.get("server_id"))
            tool_name = str(kwargs.get("tool") or "").strip()
            if not tool_name:
                raise ValueError("tool is required for mcp action='call'")
            error = self._ensure_connected(sid)
            if error is not None:
                return error
            arguments = kwargs.get("arguments")
            if arguments is None:
                arguments = {}
            if not isinstance(arguments, dict):
                raise ValueError("arguments must be an object")
            try:
                result = manager.call_tool(sid, tool_name, arguments)
            except Exception as exc:  # noqa: BLE001
                return ToolResult(
                    text=f"Error calling MCP tool {sid}/{tool_name}: {type(exc).__name__}: {exc}",
                    is_error=True,
                )
            return self._format_content_result(result)

        if op in {"resources", "list_resources"}:
            sid = self._auto_server_id(kwargs.get("server_id"))
            error = self._ensure_connected(sid)
            if error is not None:
                return error
            try:
                resources = manager.list_resources(
                    sid, refresh=bool(kwargs.get("refresh", False))
                )
            except Exception as exc:  # noqa: BLE001
                return ToolResult(
                    text=f"Error listing MCP resources on '{sid}': {type(exc).__name__}: {exc}",
                    is_error=True,
                )
            return ToolResult(
                text=self._json({"server_id": sid, "count": len(resources), "resources": resources})
            )

        if op in {"read_resource", "resource"}:
            sid = self._auto_server_id(kwargs.get("server_id"))
            uri = str(kwargs.get("uri") or "").strip()
            if not uri:
                raise ValueError("uri is required for mcp action='read_resource'")
            error = self._ensure_connected(sid)
            if error is not None:
                return error
            try:
                result = manager.read_resource(sid, uri)
            except Exception as exc:  # noqa: BLE001
                return ToolResult(
                    text=f"Error reading MCP resource '{uri}': {type(exc).__name__}: {exc}",
                    is_error=True,
                )
            return self._format_resource_result(result)

        if op in {"prompts", "list_prompts"}:
            sid = self._auto_server_id(kwargs.get("server_id"))
            error = self._ensure_connected(sid)
            if error is not None:
                return error
            try:
                prompts = manager.list_prompts(
                    sid, refresh=bool(kwargs.get("refresh", False))
                )
            except Exception as exc:  # noqa: BLE001
                return ToolResult(
                    text=f"Error listing MCP prompts on '{sid}': {type(exc).__name__}: {exc}",
                    is_error=True,
                )
            return ToolResult(
                text=self._json({"server_id": sid, "count": len(prompts), "prompts": prompts})
            )

        if op in {"get_prompt", "prompt"}:
            sid = self._auto_server_id(kwargs.get("server_id"))
            prompt_name = str(kwargs.get("name") or kwargs.get("prompt") or "").strip()
            if not prompt_name:
                raise ValueError("name is required for mcp action='get_prompt'")
            error = self._ensure_connected(sid)
            if error is not None:
                return error
            arguments = kwargs.get("arguments") or {}
            if not isinstance(arguments, dict):
                raise ValueError("arguments must be an object")
            try:
                result = manager.get_prompt(sid, prompt_name, arguments)
            except Exception as exc:  # noqa: BLE001
                return ToolResult(
                    text=f"Error getting MCP prompt '{prompt_name}': {type(exc).__name__}: {exc}",
                    is_error=True,
                )
            return ToolResult(text=self._json(result))

        if op in {"request", "rpc"}:
            sid = self._auto_server_id(kwargs.get("server_id"))
            method = str(kwargs.get("method") or "").strip()
            if not method:
                raise ValueError("method is required for mcp action='request'")
            error = self._ensure_connected(sid)
            if error is not None:
                return error
            params = kwargs.get("params") or {}
            if not isinstance(params, dict):
                raise ValueError("params must be an object")
            try:
                result = manager.request(sid, method, params)
            except Exception as exc:  # noqa: BLE001
                return ToolResult(
                    text=f"Error sending MCP request '{method}': {type(exc).__name__}: {exc}",
                    is_error=True,
                )
            return ToolResult(text=self._json(result))

        if op == "refresh":
            sid = self._auto_server_id(kwargs.get("server_id"))
            error = self._ensure_connected(sid)
            if error is not None:
                return error
            try:
                status = manager.refresh_server(sid)
            except Exception as exc:  # noqa: BLE001
                return ToolResult(
                    text=f"Error refreshing MCP server '{sid}': {type(exc).__name__}: {exc}",
                    is_error=True,
                )
            return ToolResult(text=self._json(status))

        raise ValueError(f"Unsupported mcp action: {action}")
