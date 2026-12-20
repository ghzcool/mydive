"""Manage configured MCP servers, trust checks and live client connections."""

from __future__ import annotations

import copy
import json
import os
import re
import shlex
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from .client import MCPClient, MCPError
from .trust import check_server_trust, search_mcp_registry

DEFAULT_SERVERS_PATH = ".mydive/mcp_servers.json"
_ENV_PATTERN = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")
_PERCENT_ENV_PATTERN = re.compile(r"%([A-Za-z_][A-Za-z0-9_]*)%")


class MCPTrustError(RuntimeError):
    """Raised when a trust check blocks an MCP server operation."""

    def __init__(self, message: str, report: dict[str, Any] | None = None):
        super().__init__(message)
        self.report = dict(report or {})


class MCPServerNotFound(LookupError):
    """Raised when a configured MCP server does not exist."""


class MCPServerNotConnected(RuntimeError):
    """Raised when an MCP operation needs an active connection."""


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _slugify(value: Any) -> str:
    text = re.sub(r"[^a-zA-Z0-9_-]+", "-", str(value or "").strip().lower()).strip("-")
    return text[:64]


def _as_bool(value: Any, default: bool = True) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    low = str(value).strip().lower()
    if low in {"1", "true", "yes", "on", "да", "вкл"}:
        return True
    if low in {"0", "false", "no", "off", "нет", "выкл"}:
        return False
    return bool(value)


def _clamp_float(value: Any, default: float, minimum: float, maximum: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        number = default
    return max(minimum, min(maximum, number))


def _expand_env_text(value: Any) -> str:
    text = str(value if value is not None else "")
    text = _ENV_PATTERN.sub(lambda m: os.environ.get(m.group(1), ""), text)
    text = _PERCENT_ENV_PATTERN.sub(lambda m: os.environ.get(m.group(1), ""), text)
    return text


def _expand_env_mapping(value: Any) -> dict[str, str]:
    if not isinstance(value, dict):
        return {}
    return {
        str(key): _expand_env_text(item)
        for key, item in value.items()
        if str(key).strip()
    }


def _parse_string_map(value: Any) -> dict[str, str]:
    if isinstance(value, dict):
        return {str(key): str(item) for key, item in value.items() if str(key).strip()}
    if isinstance(value, str) and value.strip():
        result: dict[str, str] = {}
        for line in value.splitlines():
            if "=" in line:
                key, item = line.split("=", 1)
                if key.strip():
                    result[key.strip()] = item.strip()
        return result
    return {}


def _trust_summary(report: Any) -> dict[str, Any]:
    if not isinstance(report, dict) or not report:
        return {}
    return {
        "verdict": str(report.get("verdict") or "unverified"),
        "risk": str(report.get("risk") or "medium"),
        "score": int(report.get("score") or 0),
        "summary": str(report.get("summary") or ""),
        "checked_at": str(report.get("checked_at") or ""),
        "warnings": list(report.get("warnings") or [])[:5],
    }


class MCPManager:
    """Persistent MCP server registry + connection/cache lifecycle."""

    def __init__(
        self,
        cfg: Any,
        *,
        path: str | Path | None = None,
        client_factory: Callable[[dict[str, Any]], Any] | None = None,
        trust_checker: Callable[..., dict[str, Any]] | None = None,
        on_log: Callable[[str], None] | None = None,
    ):
        self.cfg = cfg
        self._root = Path(str(getattr(cfg, "root", "."))).expanduser()
        raw_path = path if path is not None else cfg.get("mcp.path", DEFAULT_SERVERS_PATH)
        resolved = Path(str(raw_path or DEFAULT_SERVERS_PATH)).expanduser()
        self.path = resolved if resolved.is_absolute() else self._root / resolved
        self._client_factory = client_factory
        self._trust_checker = trust_checker or check_server_trust
        self._on_log = on_log
        self._lock = threading.RLock()
        self._servers: dict[str, dict[str, Any]] = {}
        self._clients: dict[str, Any] = {}
        self._status: dict[str, dict[str, Any]] = {}
        self._cache: dict[str, dict[str, Any]] = {}
        self._load()

    # --- logging / persistence -----------------------------------------
    def _log(self, message: str) -> None:
        if self._on_log is not None:
            try:
                self._on_log(message)
            except Exception:  # noqa: BLE001
                pass

    def _load(self) -> None:
        servers: dict[str, dict[str, Any]] = {}
        if self.path.is_file():
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8-sig"))
            except Exception as exc:  # noqa: BLE001
                self._log(f"[mcp] failed to load {self.path}: {exc}")
                raw = {}
            items = raw.get("servers", []) if isinstance(raw, dict) else raw if isinstance(raw, list) else []
            for item in items if isinstance(items, list) else []:
                if not isinstance(item, dict):
                    continue
                try:
                    server = self._normalize_server(item)
                except Exception as exc:  # noqa: BLE001
                    self._log(f"[mcp] ignored invalid saved server: {exc}")
                    continue
                servers[server["id"]] = server
        with self._lock:
            self._servers = servers
            for sid in servers:
                self._status.setdefault(
                    sid,
                    {
                        "state": "disconnected",
                        "connected": False,
                        "last_error": "",
                        "connected_at": 0.0,
                    },
                )

    def _save_locked(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"version": 1, "servers": list(self._servers.values())}
        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self.path)

    def reload(self) -> None:
        with self._lock:
            self._load()

    # --- normalization --------------------------------------------------
    def _normalize_server(
        self,
        raw: dict[str, Any],
        *,
        existing_id: str | None = None,
        existing: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if not isinstance(raw, dict):
            raise ValueError("MCP server must be an object")
        prev = existing or {}
        transport = str(raw.get("transport") or raw.get("type") or "stdio").strip().lower()
        if transport in {"streamable-http", "streamable_http", "streamablehttp", "http"}:
            transport = "http"
        elif transport in {"stdio", "local"}:
            transport = "stdio"
        else:
            raise ValueError("transport must be 'stdio' or 'http'")
        candidate_id = _slugify(
            existing_id or raw.get("id") or raw.get("name") or f"mcp-{len(self._servers) + 1}"
        )
        if not candidate_id:
            candidate_id = _slugify(f"mcp-{len(self._servers) + 1}")
        name = " ".join(str(raw.get("name") or prev.get("name") or candidate_id).split()).strip()
        args_raw = raw.get("args", prev.get("args", []))
        if args_raw is None:
            args: list[str] = []
        elif isinstance(args_raw, str):
            try:
                args = shlex.split(args_raw)
            except Exception:  # noqa: BLE001
                args = args_raw.split()
        elif isinstance(args_raw, (list, tuple)):
            args = [str(item) for item in args_raw]
        else:
            raise ValueError("args must be a list of strings or a quoted string")
        command = str(raw.get("command", prev.get("command", "")) or "").strip()
        url = str(raw.get("url", prev.get("url", "")) or "").strip()
        if transport == "stdio" and not command:
            raise ValueError("command is required for a stdio MCP server")
        if transport == "http" and not url:
            raise ValueError("url is required for an HTTP MCP server")
        env = _parse_string_map(raw.get("env", prev.get("env", {})))
        headers = _parse_string_map(raw.get("headers", prev.get("headers", {})))
        cwd = str(raw.get("cwd", prev.get("cwd", "")) or "").strip()
        trust = raw.get("trust") if isinstance(raw.get("trust"), dict) else prev.get("trust")
        if not isinstance(trust, dict):
            trust = {}
        enabled = _as_bool(raw.get("enabled", prev.get("enabled", True)), True)
        server: dict[str, Any] = {
            "id": candidate_id,
            "name": name,
            "description": str(raw.get("description", prev.get("description", "")) or "").strip(),
            "transport": transport,
            "enabled": enabled,
            "command": command,
            "args": args,
            "cwd": cwd,
            "env": env,
            "url": url,
            "headers": headers,
            "package": str(raw.get("package", prev.get("package", "")) or "").strip(),
            "package_registry": str(
                raw.get("package_registry", prev.get("package_registry", "")) or ""
            ).strip().lower(),
            "version": str(raw.get("version", prev.get("version", "")) or "").strip(),
            "source_url": str(raw.get("source_url", prev.get("source_url", "")) or "").strip(),
            "timeout_s": _clamp_float(
                raw.get("timeout_s", prev.get("timeout_s")), 60.0, 1.0, 600.0
            ),
            "startup_timeout_s": _clamp_float(
                raw.get("startup_timeout_s", prev.get("startup_timeout_s")), 30.0, 1.0, 120.0
            ),
            "trust": copy.deepcopy(trust),
            "added_at": str(prev.get("added_at") or raw.get("added_at") or _now_iso()),
            "updated_at": _now_iso(),
            "last_connected_at": str(prev.get("last_connected_at") or raw.get("last_connected_at") or ""),
            "last_confirmed_at": str(prev.get("last_confirmed_at") or raw.get("last_confirmed_at") or ""),
            "last_error": str(prev.get("last_error") or ""),
        }
        return server

    def _runtime_server(self, server: dict[str, Any]) -> dict[str, Any]:
        runtime = copy.deepcopy(server)
        runtime["args"] = [_expand_env_text(item) for item in runtime.get("args") or []]
        runtime["env"] = _expand_env_mapping(runtime.get("env") or {})
        runtime["headers"] = _expand_env_mapping(runtime.get("headers") or {})
        runtime["url"] = _expand_env_text(runtime.get("url") or "")
        runtime["command"] = _expand_env_text(runtime.get("command") or "")
        cwd = str(runtime.get("cwd") or "").strip()
        if cwd:
            cwd_path = Path(_expand_env_text(cwd)).expanduser()
            if not cwd_path.is_absolute():
                cwd_path = self._root / cwd_path
            runtime["cwd"] = str(cwd_path)
        try:
            default_timeout = float(self.cfg.get("mcp.timeout_s", 60.0) or 60.0)
        except (TypeError, ValueError):
            default_timeout = 60.0
        try:
            default_startup = float(self.cfg.get("mcp.startup_timeout_s", 30.0) or 30.0)
        except (TypeError, ValueError):
            default_startup = 30.0
        if not server.get("timeout_s"):
            runtime["timeout_s"] = default_timeout
        if not server.get("startup_timeout_s"):
            runtime["startup_timeout_s"] = default_startup
        return runtime

    # --- queries --------------------------------------------------------
    def _find_server_locked(self, server_id: str) -> dict[str, Any]:
        sid = str(server_id or "").strip()
        if sid in self._servers:
            return self._servers[sid]
        lower = sid.lower()
        for key, server in self._servers.items():
            if key.lower() == lower or str(server.get("name") or "").lower() == lower:
                return server
        raise MCPServerNotFound(f"MCP server '{sid}' not found")

    def get_server(self, server_id: str) -> dict[str, Any]:
        with self._lock:
            return copy.deepcopy(self._find_server_locked(server_id))

    def _public_config(self, server: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": server.get("id", ""),
            "name": server.get("name", ""),
            "description": server.get("description", ""),
            "transport": server.get("transport", "stdio"),
            "enabled": bool(server.get("enabled", True)),
            "command": server.get("command", ""),
            "args": list(server.get("args") or []),
            "cwd": server.get("cwd", ""),
            "url": server.get("url", ""),
            "env_keys": sorted((server.get("env") or {}).keys()),
            "header_keys": sorted((server.get("headers") or {}).keys()),
            "package": server.get("package", ""),
            "package_registry": server.get("package_registry", ""),
            "version": server.get("version", ""),
            "source_url": server.get("source_url", ""),
            "timeout_s": server.get("timeout_s"),
            "startup_timeout_s": server.get("startup_timeout_s"),
            "added_at": server.get("added_at", ""),
            "updated_at": server.get("updated_at", ""),
            "last_connected_at": server.get("last_connected_at", ""),
            "last_confirmed_at": server.get("last_confirmed_at", ""),
            "last_error": server.get("last_error", ""),
        }

    def _status_locked(self, server: dict[str, Any]) -> dict[str, Any]:
        sid = str(server["id"])
        client = self._clients.get(sid)
        connected = bool(client is not None and getattr(client, "connected", False))
        info = self._status.setdefault(
            sid,
            {"state": "disconnected", "connected": False, "last_error": "", "connected_at": 0.0},
        )
        if client is not None and not connected:
            info["state"] = "error" if info.get("state") == "connected" else info.get("state", "disconnected")
            info["connected"] = False
            info["last_error"] = info.get("last_error") or "MCP server process is not running"
        else:
            info["connected"] = connected
            if connected and info.get("state") != "connected":
                info["state"] = "connected"
        cache = self._cache.get(sid, {})
        tools = cache.get("tools") or []
        resources = cache.get("resources") or []
        prompts = cache.get("prompts") or []
        return {
            **self._public_config(server),
            "connected": bool(info.get("connected")),
            "state": str(info.get("state") or ("connected" if connected else "disconnected")),
            "last_error": str(info.get("last_error") or server.get("last_error") or ""),
            "connected_at": float(info.get("connected_at") or 0.0),
            "tool_count": len(tools),
            "resource_count": len(resources),
            "prompt_count": len(prompts),
            "capabilities": dict(getattr(client, "server_capabilities", {}) or {}) if client else {},
            "server_info": dict(getattr(client, "server_info", {}) or {}) if client else {},
            "trust": _trust_summary(server.get("trust")),
        }

    def server_status(self, server_id: str) -> dict[str, Any]:
        with self._lock:
            return self._status_locked(self._find_server_locked(server_id))

    def list_servers(self) -> list[dict[str, Any]]:
        with self._lock:
            return [self._status_locked(server) for server in self._servers.values()]

    def inspect_server(self, server_id: str) -> dict[str, Any]:
        with self._lock:
            server = self._find_server_locked(server_id)
            status = self._status_locked(server)
            status["trust"] = copy.deepcopy(server.get("trust") or {})
            return status

    # --- trust checks ---------------------------------------------------
    def check_server(
        self,
        server_or_id: dict[str, Any] | str,
        *,
        force: bool = True,
        client: Any = None,
        persist: bool = True,
    ) -> dict[str, Any]:
        with self._lock:
            if isinstance(server_or_id, str):
                existing = copy.deepcopy(self._find_server_locked(server_or_id))
                server_id = str(existing["id"])
                candidate = existing
            else:
                candidate = copy.deepcopy(dict(server_or_id or {}))
                server_id = _slugify(candidate.get("id") or candidate.get("name") or "")
                existing = self._servers.get(server_id) if server_id else None
                if existing is None:
                    try:
                        candidate = self._normalize_server(candidate, existing_id=server_id or None)
                    except Exception:  # noqa: BLE001 - report trust for the raw candidate
                        pass
        if not force:
            cached = candidate.get("trust") if isinstance(candidate, dict) else None
            if isinstance(cached, dict) and self._trust_fresh(cached):
                return copy.deepcopy(cached)
        kwargs: dict[str, Any] = {"cfg": self.cfg}
        if client is not None:
            kwargs["client"] = client
        try:
            report = self._trust_checker(candidate, **kwargs)
        except TypeError:
            # Custom checkers in tests/simple integrations may accept only the candidate.
            report = self._trust_checker(candidate)
        if not isinstance(report, dict):
            report = {
                "ok": False,
                "verdict": "unverified",
                "risk": "medium",
                "score": 0,
                "summary": "Trust check returned no report",
                "checked_at": _now_iso(),
                "checked_ts": time.time(),
                "findings": [],
                "warnings": [],
                "errors": [],
            }
        report.setdefault("verdict", "unverified")
        report.setdefault("risk", "medium")
        report.setdefault("score", 0)
        report.setdefault("summary", "")
        report.setdefault("checked_at", _now_iso())
        report.setdefault("checked_ts", time.time())
        report.setdefault("findings", [])
        report.setdefault("warnings", [])
        report.setdefault("errors", [])
        if persist and isinstance(server_or_id, str) or (
            persist and server_id and server_id in self._servers
        ):
            with self._lock:
                if server_id in self._servers:
                    self._servers[server_id]["trust"] = copy.deepcopy(report)
                    self._servers[server_id]["updated_at"] = _now_iso()
                    self._save_locked()
        self._log(
            f"[mcp] trust check {candidate.get('name') or candidate.get('id') or 'server'}: "
            f"{report.get('verdict')} ({report.get('score')})"
        )
        return report

    def _trust_fresh(self, report: dict[str, Any]) -> bool:
        try:
            ttl_hours = float(self.cfg.get("mcp.trust_ttl_hours", 24) or 24)
        except (TypeError, ValueError):
            ttl_hours = 24.0
        checked_ts = float(report.get("checked_ts") or 0.0)
        if checked_ts <= 0:
            return False
        return (time.time() - checked_ts) <= max(0.0, ttl_hours) * 3600.0

    def ensure_trust(self, server_id: str, *, force: bool = False, client: Any = None) -> dict[str, Any]:
        with self._lock:
            server = copy.deepcopy(self._find_server_locked(server_id))
            sid = str(server["id"])
        cached = server.get("trust")
        if not force and isinstance(cached, dict) and self._trust_fresh(cached):
            return cached
        return self.check_server(sid, force=True, client=client, persist=True)

    # --- CRUD -----------------------------------------------------------
    def _require_confirm(self, confirmed: bool, action: str) -> None:
        if not confirmed:
            raise PermissionError(
                f"explicit user confirmation is required before {action} an MCP server"
            )

    def _run_trust_check(self, candidate: dict[str, Any], trust_report: dict[str, Any] | None) -> dict[str, Any]:
        report = trust_report if isinstance(trust_report, dict) and trust_report else None
        if report is None:
            report = self.check_server(candidate, force=True, persist=False)
        report = copy.deepcopy(report)
        report.setdefault("verdict", "unverified")
        report.setdefault("checked_at", _now_iso())
        report.setdefault("checked_ts", time.time())
        if str(report.get("verdict")) == "blocked":
            raise MCPTrustError(
                "MCP server blocked by security check: " + str(report.get("summary") or ""),
                report,
            )
        return report

    def add_server(
        self,
        candidate: dict[str, Any],
        *,
        trust_report: dict[str, Any] | None = None,
        confirmed: bool = False,
    ) -> dict[str, Any]:
        self._require_confirm(confirmed, "install/add")
        with self._lock:
            raw = dict(candidate or {})
            base_id = _slugify(raw.get("id") or raw.get("name") or "mcp")
            if not base_id:
                base_id = "mcp"
            sid = base_id
            counter = 2
            while sid in self._servers:
                if raw.get("id"):
                    raise ValueError(f"MCP server id '{sid}' already exists; use update instead")
                sid = f"{base_id}-{counter}"
                counter += 1
            server = self._normalize_server(raw, existing_id=sid)
            report = self._run_trust_check(server, trust_report)
            server["trust"] = report
            server["last_confirmed_at"] = _now_iso()
            self._servers[sid] = server
            self._status[sid] = {
                "state": "disconnected",
                "connected": False,
                "last_error": "",
                "connected_at": 0.0,
            }
            self._save_locked()
            self._log(f"[mcp] added server {sid} ({server.get('transport')})")
            return self._status_locked(server)

    def update_server(
        self,
        server_id: str,
        changes: dict[str, Any],
        *,
        trust_report: dict[str, Any] | None = None,
        confirmed: bool = False,
    ) -> dict[str, Any]:
        self._require_confirm(confirmed, "change")
        with self._lock:
            existing = copy.deepcopy(self._find_server_locked(server_id))
            sid = str(existing["id"])
            merged = copy.deepcopy(existing)
            if isinstance(changes, dict):
                merged.update(changes)
            merged["id"] = sid
            server = self._normalize_server(merged, existing_id=sid, existing=existing)
            report = self._run_trust_check(server, trust_report)
            server["trust"] = report
            server["last_confirmed_at"] = _now_iso()
            if sid in self._clients:
                self._close_client_locked(sid)
            self._servers[sid] = server
            self._status[sid] = {
                "state": "disconnected",
                "connected": False,
                "last_error": "",
                "connected_at": 0.0,
            }
            self._cache.pop(sid, None)
            self._save_locked()
            self._log(f"[mcp] updated server {sid}")
            return self._status_locked(server)

    def remove_server(self, server_id: str, *, confirmed: bool = False) -> dict[str, Any]:
        self._require_confirm(confirmed, "remove")
        with self._lock:
            server = self._find_server_locked(server_id)
            sid = str(server["id"])
            self._close_client_locked(sid)
            self._servers.pop(sid, None)
            self._status.pop(sid, None)
            self._cache.pop(sid, None)
            self._save_locked()
            self._log(f"[mcp] removed server {sid}")
            return {"removed": sid}

    def set_enabled(self, server_id: str, enabled: bool) -> dict[str, Any]:
        with self._lock:
            server = self._find_server_locked(server_id)
            sid = str(server["id"])
            server["enabled"] = bool(enabled)
            server["updated_at"] = _now_iso()
            if not enabled:
                self._close_client_locked(sid)
                self._status[sid] = {
                    "state": "disconnected",
                    "connected": False,
                    "last_error": "",
                    "connected_at": 0.0,
                }
            self._save_locked()
            return self._status_locked(server)

    # --- connections ----------------------------------------------------
    def _default_client_factory(self, server: dict[str, Any]) -> MCPClient:
        return MCPClient(server, on_log=self._log)

    def _close_client_locked(self, sid: str) -> None:
        client = self._clients.pop(sid, None)
        if client is not None:
            try:
                client.close()
            except Exception:  # noqa: BLE001
                pass

    def _refresh_cache_locked(self, sid: str, client: Any, *, refresh: bool = True) -> dict[str, Any]:
        cache = self._cache.get(sid) or {}
        errors: dict[str, str] = {}
        if refresh or "tools" not in cache:
            try:
                cache["tools"] = list(client.list_tools())
            except Exception as exc:  # noqa: BLE001
                errors["tools"] = f"{type(exc).__name__}: {exc}"
                cache.setdefault("tools", [])
        caps = getattr(client, "server_capabilities", {}) or {}
        if refresh or "resources" not in cache:
            if "resources" in caps or not caps:
                try:
                    cache["resources"] = list(client.list_resources())
                except Exception as exc:  # noqa: BLE001
                    errors["resources"] = f"{type(exc).__name__}: {exc}"
                    cache.setdefault("resources", [])
            else:
                cache.setdefault("resources", [])
        if refresh or "prompts" not in cache:
            if "prompts" in caps or not caps:
                try:
                    cache["prompts"] = list(client.list_prompts())
                except Exception as exc:  # noqa: BLE001
                    errors["prompts"] = f"{type(exc).__name__}: {exc}"
                    cache.setdefault("prompts", [])
            else:
                cache.setdefault("prompts", [])
        cache["refreshed_at"] = time.time()
        cache["errors"] = errors
        self._cache[sid] = cache
        return cache

    def connect_server(
        self,
        server_id: str,
        *,
        trust_report: dict[str, Any] | None = None,
        confirmed: bool = False,
        client: Any = None,
    ) -> dict[str, Any]:
        self._require_confirm(confirmed, "connect")
        with self._lock:
            server = copy.deepcopy(self._find_server_locked(server_id))
            sid = str(server["id"])
            if not bool(server.get("enabled", True)):
                raise ValueError(f"MCP server '{sid}' is disabled; enable it first")
            report = trust_report if isinstance(trust_report, dict) and trust_report else None
            if report is None:
                cached = server.get("trust")
                if isinstance(cached, dict) and self._trust_fresh(cached):
                    report = cached
                else:
                    report = self.check_server(sid, force=True, persist=True)
            if str(report.get("verdict")) == "blocked":
                raise MCPTrustError(
                    "MCP server blocked by security check: " + str(report.get("summary") or ""),
                    report,
                )
            existing_client = self._clients.get(sid)
            if existing_client is not None and getattr(existing_client, "connected", False):
                return self._status_locked(server)
            if existing_client is not None:
                self._close_client_locked(sid)
            self._status[sid] = {
                "state": "connecting",
                "connected": False,
                "last_error": "",
                "connected_at": time.time(),
            }
            active_client = client
            try:
                if active_client is None:
                    runtime = self._runtime_server(server)
                    factory = self._client_factory or self._default_client_factory
                    active_client = factory(runtime)
                active_client.connect()
                self._clients[sid] = active_client
                self._refresh_cache_locked(sid, active_client, refresh=True)
                server["trust"] = copy.deepcopy(report)
                server["last_connected_at"] = _now_iso()
                server["last_confirmed_at"] = _now_iso()
                server["last_error"] = ""
                self._status[sid] = {
                    "state": "connected",
                    "connected": True,
                    "last_error": "",
                    "connected_at": time.time(),
                }
                self._servers[sid] = server
                self._save_locked()
                self._log(f"[mcp] connected {sid}")
                return self._status_locked(server)
            except Exception as exc:  # noqa: BLE001
                try:
                    if active_client is not None:
                        active_client.close()
                except Exception:  # noqa: BLE001
                    pass
                message = f"{type(exc).__name__}: {exc}"
                self._status[sid] = {
                    "state": "error",
                    "connected": False,
                    "last_error": message,
                    "connected_at": 0.0,
                }
                with self._lock:
                    if sid in self._servers:
                        self._servers[sid]["last_error"] = message
                        self._save_locked()
                self._log(f"[mcp] connect {sid} failed: {message}")
                raise

    def disconnect_server(self, server_id: str) -> dict[str, Any]:
        with self._lock:
            server = self._find_server_locked(server_id)
            sid = str(server["id"])
            self._close_client_locked(sid)
            self._status[sid] = {
                "state": "disconnected",
                "connected": False,
                "last_error": "",
                "connected_at": 0.0,
            }
            self._log(f"[mcp] disconnected {sid}")
            return self._status_locked(server)

    def _connected_client_locked(self, server_id: str) -> tuple[dict[str, Any], Any]:
        server = self._find_server_locked(server_id)
        sid = str(server["id"])
        client = self._clients.get(sid)
        if client is None or not getattr(client, "connected", False):
            raise MCPServerNotConnected(
                f"MCP server '{sid}' is not connected; connect it first (confirmation is required)"
            )
        return server, client

    def list_tools(self, server_id: str, *, refresh: bool = False) -> list[dict[str, Any]]:
        with self._lock:
            server, client = self._connected_client_locked(server_id)
            sid = str(server["id"])
            cache = self._cache.get(sid) or {}
            if refresh or "tools" not in cache:
                cache = self._refresh_cache_locked(sid, client, refresh=True)
            return copy.deepcopy(list(cache.get("tools") or []))

    def call_tool(
        self,
        server_id: str,
        tool_name: str,
        arguments: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        name = str(tool_name or "").strip()
        if not name:
            raise ValueError("tool name is required")
        with self._lock:
            server, client = self._connected_client_locked(server_id)
            sid = str(server["id"])
        self._log(f"[mcp] call {sid}/{name}")
        result = client.call_tool(name, dict(arguments or {}))
        return result if isinstance(result, dict) else {"content": result}

    def list_resources(self, server_id: str, *, refresh: bool = False) -> list[dict[str, Any]]:
        with self._lock:
            server, client = self._connected_client_locked(server_id)
            sid = str(server["id"])
            cache = self._cache.get(sid) or {}
            if refresh or "resources" not in cache:
                cache = self._refresh_cache_locked(sid, client, refresh=True)
            return copy.deepcopy(list(cache.get("resources") or []))

    def read_resource(self, server_id: str, uri: str) -> dict[str, Any]:
        target = str(uri or "").strip()
        if not target:
            raise ValueError("uri is required")
        with self._lock:
            _server, client = self._connected_client_locked(server_id)
        return client.read_resource(target)

    def list_prompts(self, server_id: str, *, refresh: bool = False) -> list[dict[str, Any]]:
        with self._lock:
            server, client = self._connected_client_locked(server_id)
            sid = str(server["id"])
            cache = self._cache.get(sid) or {}
            if refresh or "prompts" not in cache:
                cache = self._refresh_cache_locked(sid, client, refresh=True)
            return copy.deepcopy(list(cache.get("prompts") or []))

    def get_prompt(
        self,
        server_id: str,
        name: str,
        arguments: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        prompt_name = str(name or "").strip()
        if not prompt_name:
            raise ValueError("prompt name is required")
        with self._lock:
            _server, client = self._connected_client_locked(server_id)
        return client.get_prompt(prompt_name, dict(arguments or {}))

    def request(
        self,
        server_id: str,
        method: str,
        params: dict[str, Any] | None = None,
    ) -> Any:
        target = str(method or "").strip()
        if not target:
            raise ValueError("method is required")
        with self._lock:
            _server, client = self._connected_client_locked(server_id)
        return client.request(target, dict(params or {}))

    def refresh_server(self, server_id: str) -> dict[str, Any]:
        with self._lock:
            server, client = self._connected_client_locked(server_id)
            sid = str(server["id"])
            self._refresh_cache_locked(sid, client, refresh=True)
            return self._status_locked(server)

    def search_registry(
        self,
        query: str,
        *,
        limit: int = 10,
        client: Any = None,
    ) -> dict[str, Any]:
        return search_mcp_registry(query, cfg=self.cfg, client=client, limit=limit)

    def close(self) -> None:
        with self._lock:
            ids = list(self._clients)
            for sid in ids:
                self._close_client_locked(sid)
            for sid in list(self._status):
                self._status[sid] = {
                    "state": "disconnected",
                    "connected": False,
                    "last_error": "",
                    "connected_at": 0.0,
                }
            self._cache.clear()
