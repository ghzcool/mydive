"""Trust/security checks for MCP servers against trusted public sources.

Checks are performed before installing/adding an MCP server and before
connecting to it.  Trusted sources are the official MCP registry, package
registries (npm/PyPI), GitHub repository metadata and OSV vulnerability
advisories.  Every check produces a structured report; critical findings block
installation/connection, while unverified/caution servers still require an
explicit user confirmation.
"""

from __future__ import annotations

import os
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlparse

import httpx

from .. import __version__

MCP_REGISTRY_URL = "https://registry.modelcontextprotocol.io/v0/servers"
NPM_REGISTRY_URL = "https://registry.npmjs.org"
PYPI_JSON_URL = "https://pypi.org/pypi/{name}/json"
GITHUB_API_URL = "https://api.github.com/repos/{owner}/{repo}"
OSV_QUERY_URL = "https://api.osv.dev/v1/query"

TRUSTED_SOURCES: dict[str, str] = {
    "official_mcp_registry": MCP_REGISTRY_URL,
    "npm_registry": NPM_REGISTRY_URL,
    "pypi_registry": "https://pypi.org",
    "github": "https://api.github.com",
    "osv": OSV_QUERY_URL,
}

_LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1", "[::1]"}


def _trust_timeout(cfg: Any = None) -> float:
    try:
        value = float(cfg.get("mcp.trust_timeout_s", 8.0) if cfg is not None else 8.0)
        return max(1.0, min(value, 60.0))
    except Exception:  # noqa: BLE001
        return 8.0


def _trust_client(cfg: Any = None) -> httpx.Client:
    return httpx.Client(
        timeout=_trust_timeout(cfg),
        follow_redirects=True,
        headers={
            "User-Agent": f"MyDive/{__version__} MCP trust checker",
            "Accept": "application/json",
        },
    )


def _fetch_json(
    client: Any,
    method: str,
    url: str,
    *,
    params: dict[str, Any] | None = None,
    json_body: dict[str, Any] | None = None,
    timeout: float = 8.0,
    headers: dict[str, str] | None = None,
) -> tuple[Any, str]:
    method_upper = str(method or "GET").upper()
    fn = getattr(client, "get" if method_upper == "GET" else "post")
    kwargs: dict[str, Any] = {"timeout": timeout}
    if params:
        kwargs["params"] = params
    if json_body is not None:
        kwargs["json"] = json_body
    if headers:
        kwargs["headers"] = headers
    try:
        response = fn(url, **kwargs)
    except Exception as exc:  # noqa: BLE001
        return None, f"request_failed: {type(exc).__name__}: {exc}"
    status = int(getattr(response, "status_code", 0) or 0)
    if status == 404:
        return None, "not_found"
    if status >= 400:
        return None, f"http_{status}"
    try:
        return response.json(), ""
    except Exception as exc:  # noqa: BLE001
        return None, f"invalid_json: {exc}"


def _parse_package_arg(token: str, registry: str) -> tuple[str, str] | None:
    raw = str(token or "").strip()
    if not raw or raw.startswith("-"):
        return None
    if registry == "npm":
        if raw.startswith("@"):
            match = re.match(r"^(@[^/]+/[^/@]+)(?:@(.+))?$", raw)
            if match:
                return match.group(1), str(match.group(2) or "")
            return None
        match = re.match(r"^([^@\s]+)(?:@(.+))?$", raw)
        if match:
            return match.group(1), str(match.group(2) or "")
        return None
    # PyPI / uvx / pipx token (strip extras and version specifiers).
    token = raw.split("[", 1)[0]
    match = re.match(r"^([A-Za-z0-9_.-]+)(?:(?:==|>=|<=|~=|!=)([A-Za-z0-9_.+!-]+))?$", token)
    if match:
        return match.group(1), str(match.group(2) or "")
    return None


def infer_package(server: dict[str, Any]) -> dict[str, str] | None:
    """Infer (name, registry, version) for a stdio MCP server candidate."""
    if not isinstance(server, dict):
        return None
    command = str(server.get("command") or "").strip()
    cmd = Path(command).name.lower().strip('"').strip("'")
    for suffix in (".exe", ".cmd", ".bat"):
        if cmd.endswith(suffix):
            cmd = cmd[: -len(suffix)]
    args = server.get("args") or []
    if isinstance(args, str):
        import shlex

        try:
            args = shlex.split(args)
        except Exception:  # noqa: BLE001
            args = args.split()
    args = [str(item) for item in args]

    explicit_name = str(server.get("package") or "").strip()
    explicit_registry = str(server.get("package_registry") or server.get("registry") or "").strip().lower()
    if explicit_registry in {"node", "nodejs", "npmm", "npmjs"}:
        explicit_registry = "npm"
    if explicit_registry in {"pip", "pypi"}:
        explicit_registry = "pypi"
    explicit_version = str(server.get("version") or "").strip()

    inferred: dict[str, str] | None = None
    if cmd in {"npx", "pnpx", "bunx"}:
        token = ""
        for index, arg in enumerate(args):
            if arg in {"-p", "--package"} and index + 1 < len(args):
                token = args[index + 1]
                break
            if arg.startswith("-"):
                continue
            token = arg
            break
        parsed = _parse_package_arg(token, "npm")
        if parsed:
            inferred = {"name": parsed[0], "registry": "npm", "version": parsed[1]}
    elif cmd in {"uvx", "pipx"}:
        token = ""
        for index, arg in enumerate(args):
            if arg in {"--from", "--package", "-p"} and index + 1 < len(args):
                token = args[index + 1]
                break
            if arg in {"--with", "--with-editable", "--python", "--index"}:
                continue
            if arg.startswith("-"):
                continue
            token = arg
            break
        parsed = _parse_package_arg(token, "pypi")
        if parsed:
            inferred = {"name": parsed[0], "registry": "pypi", "version": parsed[1]}
    elif cmd == "npm" and args and args[0] in {"exec", "x"}:
        token = ""
        for arg in args[1:]:
            if arg == "--":
                break
            if arg.startswith("-"):
                continue
            token = arg
            break
        parsed = _parse_package_arg(token, "npm")
        if parsed:
            inferred = {"name": parsed[0], "registry": "npm", "version": parsed[1]}

    if explicit_name:
        registry = explicit_registry or (inferred["registry"] if inferred else "pypi")
        version = explicit_version or (inferred["version"] if inferred else "")
        return {"name": explicit_name, "registry": registry, "version": version}
    if inferred:
        if explicit_version:
            inferred["version"] = explicit_version
        return inferred
    return None


def _extract_github_repo(value: Any) -> tuple[str, str] | None:
    text = str(value or "").strip()
    if not text:
        return None
    text = text.replace("git+", "")
    match = re.search(r"github\.com[/:]([^/\s]+)/([^/\s#?]+)", text, flags=re.IGNORECASE)
    if not match:
        return None
    owner = match.group(1).strip()
    repo = match.group(2).strip()
    if repo.endswith(".git"):
        repo = repo[:-4]
    if not re.match(r"^[A-Za-z0-9_.-]+$", owner) or not re.match(r"^[A-Za-z0-9_.-]+$", repo):
        return None
    return owner, repo


def _normalize_url(url: str) -> str:
    return str(url or "").strip().rstrip("/").lower()


def _normalize_registry_entry(item: Any) -> dict[str, Any] | None:
    if not isinstance(item, dict):
        return None
    inner = item.get("server") if isinstance(item.get("server"), dict) else item
    if not isinstance(inner, dict):
        return None
    name = str(inner.get("name") or inner.get("id") or inner.get("title") or "").strip()
    if not name:
        return None
    repository = inner.get("repository") or inner.get("repositoryUrl") or inner.get("source") or ""
    if isinstance(repository, dict):
        repository = repository.get("url") or repository.get("source") or ""
    packages: list[dict[str, str]] = []
    raw_packages = inner.get("packages") or inner.get("package") or []
    if isinstance(raw_packages, dict):
        raw_packages = [raw_packages]
    for pkg in raw_packages if isinstance(raw_packages, list) else []:
        if isinstance(pkg, dict):
            registry = str(
                pkg.get("registry_name")
                or pkg.get("registryType")
                or pkg.get("registry")
                or pkg.get("type")
                or ""
            ).lower()
            if registry in {"node", "npmjs"}:
                registry = "npm"
            if registry in {"pip", "pypi"}:
                registry = "pypi"
            identifier = str(pkg.get("name") or pkg.get("identifier") or pkg.get("package") or "")
            if identifier:
                packages.append(
                    {
                        "registry": registry,
                        "name": identifier,
                        "version": str(pkg.get("version") or ""),
                    }
                )
        elif isinstance(pkg, str) and pkg.strip():
            packages.append({"registry": "", "name": pkg.strip(), "version": ""})
    remotes: list[str] = []
    raw_remotes = inner.get("remotes") or inner.get("remote") or []
    if isinstance(raw_remotes, dict):
        raw_remotes = [raw_remotes]
    for remote in raw_remotes if isinstance(raw_remotes, list) else []:
        if isinstance(remote, dict):
            url = remote.get("url") or remote.get("endpoint") or remote.get("urlTemplate") or ""
        else:
            url = remote
        if str(url).strip():
            remotes.append(str(url).strip())
    return {
        "name": name,
        "title": str(inner.get("title") or name),
        "description": str(inner.get("description") or ""),
        "version": str(inner.get("version") or inner.get("latestVersion") or ""),
        "repository": str(repository or ""),
        "packages": packages,
        "remotes": remotes,
        "official": True,
    }


def _match_registry_entry(
    server: dict[str, Any],
    inferred: dict[str, str] | None,
    entries: list[dict[str, Any]],
) -> dict[str, Any] | None:
    if not entries:
        return None
    server_name = str(server.get("name") or server.get("id") or "").strip().lower()
    server_url = _normalize_url(str(server.get("url") or ""))
    package_name = str((inferred or {}).get("name") or "").strip().lower()
    if package_name:
        for entry in entries:
            for pkg in entry.get("packages") or []:
                if str(pkg.get("name") or "").strip().lower() == package_name:
                    return entry
    if server_url:
        for entry in entries:
            for remote in entry.get("remotes") or []:
                if _normalize_url(remote) == server_url:
                    return entry
    if server_name:
        for entry in entries:
            entry_name = str(entry.get("name") or "").strip().lower()
            if server_name == entry_name:
                return entry
        for entry in entries:
            entry_name = str(entry.get("name") or "").strip().lower()
            tail = entry_name.rsplit("/", 1)[-1]
            if tail and (tail == server_name or tail.endswith("-" + server_name)):
                return entry
    return None


def _lookup_official_registry(
    client: Any,
    server: dict[str, Any],
    inferred: dict[str, str] | None,
    timeout: float,
) -> tuple[dict[str, Any] | None, str]:
    queries: list[str] = []
    if inferred and inferred.get("name"):
        package_name = str(inferred["name"]).strip()
        queries.append(package_name)
        if package_name.startswith("@") and "/" in package_name:
            short = package_name.split("/", 1)[1].strip()
            if short and short not in queries:
                queries.append(short)
    for key in ("name", "id"):
        value = str(server.get(key) or "").strip()
        if value and value not in queries:
            queries.append(value)
    if not queries:
        return None, "no_query"
    last_error = ""
    for query in queries[:3]:
        data, error = _fetch_json(
            client,
            "GET",
            MCP_REGISTRY_URL,
            params={"search": query},
            timeout=timeout,
        )
        if error:
            last_error = error
            continue
        raw_items: list[Any] = []
        if isinstance(data, dict):
            raw_items = data.get("servers") or data.get("results") or data.get("data") or []
        elif isinstance(data, list):
            raw_items = data
        entries = [
            entry
            for entry in (_normalize_registry_entry(item) for item in raw_items)
            if entry is not None
        ]
        match = _match_registry_entry(server, inferred, entries)
        if match is not None:
            return match, ""
        # A successful query with no matching entry is not an error; try the
        # next candidate query (package name, server name, id) before giving up.
        continue
    return None, last_error or ""


def _package_repository(data: dict[str, Any], info: dict[str, Any] | None = None) -> str:
    source = info if isinstance(info, dict) else data
    repository = source.get("repository") or data.get("repository")
    if isinstance(repository, dict):
        return str(repository.get("url") or repository.get("web") or "")
    if isinstance(repository, str) and repository.strip():
        return repository.strip()
    for key in ("home_page", "homepage"):
        value = source.get(key)
        if isinstance(value, str) and "github.com" in value.lower():
            return value
    urls = source.get("project_urls")
    if isinstance(urls, dict):
        for key in ("Source", "Source Code", "Repository", "Code", "Homepage", "GitHub"):
            if key in urls and urls[key]:
                return str(urls[key])
        for value in urls.values():
            if isinstance(value, str) and "github.com" in value.lower():
                return value
    return ""


def _lookup_npm_package(
    client: Any,
    name: str,
    version: str,
    timeout: float,
) -> tuple[dict[str, Any] | None, str]:
    url = f"{NPM_REGISTRY_URL}/{quote(name, safe='@')}"
    data, error = _fetch_json(client, "GET", url, timeout=timeout)
    if error:
        return None, error
    if not isinstance(data, dict):
        return None, "invalid_json"
    versions = data.get("versions") if isinstance(data.get("versions"), dict) else {}
    latest = str((data.get("dist-tags") or {}).get("latest") or "")
    selected_version = version or latest
    version_meta = versions.get(selected_version) if selected_version in versions else {}
    if not isinstance(version_meta, dict):
        version_meta = {}
    deprecated = version_meta.get("deprecated") or data.get("deprecated") or ""
    return {
        "registry": "npm",
        "name": name,
        "version": selected_version,
        "latest": latest,
        "description": str(data.get("description") or ""),
        "repository": _package_repository(data, version_meta),
        "deprecated": str(deprecated or ""),
        "version_found": bool(selected_version and (selected_version in versions or not version)),
        "url": url,
    }, ""


def _lookup_pypi_package(
    client: Any,
    name: str,
    version: str,
    timeout: float,
) -> tuple[dict[str, Any] | None, str]:
    url = PYPI_JSON_URL.format(name=quote(name, safe=""))
    data, error = _fetch_json(client, "GET", url, timeout=timeout)
    if error:
        return None, error
    if not isinstance(data, dict):
        return None, "invalid_json"
    info = data.get("info") if isinstance(data.get("info"), dict) else {}
    latest = str(info.get("version") or "")
    releases = data.get("releases") if isinstance(data.get("releases"), dict) else {}
    selected_version = version or latest
    version_found = not selected_version or selected_version == latest or selected_version in releases
    return {
        "registry": "pypi",
        "name": name,
        "version": selected_version,
        "latest": latest,
        "description": str(info.get("summary") or ""),
        "repository": _package_repository(data, info),
        "deprecated": "",
        "version_found": version_found,
        "url": url,
    }, ""


def _lookup_github(
    client: Any,
    owner: str,
    repo: str,
    timeout: float,
) -> tuple[dict[str, Any] | None, str]:
    url = GITHUB_API_URL.format(owner=owner, repo=repo)
    headers: dict[str, str] = {}
    token = os.environ.get("GITHUB_TOKEN", "").strip()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    data, error = _fetch_json(client, "GET", url, headers=headers, timeout=timeout)
    if error:
        return None, error
    if not isinstance(data, dict):
        return None, "invalid_json"
    return {
        "full_name": str(data.get("full_name") or f"{owner}/{repo}"),
        "html_url": str(data.get("html_url") or f"https://github.com/{owner}/{repo}"),
        "archived": bool(data.get("archived", False)),
        "disabled": bool(data.get("disabled", False)),
        "stars": int(data.get("stargazers_count") or 0),
        "forks": int(data.get("forks_count") or 0),
        "open_issues": int(data.get("open_issues_count") or 0),
        "pushed_at": str(data.get("pushed_at") or ""),
        "license": str(
            ((data.get("license") or {}).get("spdx_id") if isinstance(data.get("license"), dict) else "")
            or ""
        ),
        "url": url,
    }, ""


def _lookup_osv(
    client: Any,
    package_name: str,
    registry: str,
    version: str,
    timeout: float,
) -> tuple[dict[str, Any] | None, str]:
    ecosystem = "npm" if registry == "npm" else "PyPI"
    body: dict[str, Any] = {"package": {"name": package_name, "ecosystem": ecosystem}}
    if version:
        body["version"] = version
    data, error = _fetch_json(
        client,
        "POST",
        OSV_QUERY_URL,
        json_body=body,
        timeout=timeout,
    )
    if error:
        return None, error
    if not isinstance(data, dict):
        return None, "invalid_json"
    vulns = data.get("vulns") or []
    items = [
        {
            "id": str(item.get("id") or ""),
            "summary": str(item.get("summary") or ""),
        }
        for item in vulns
        if isinstance(item, dict)
    ]
    return {"vulns": items, "url": OSV_QUERY_URL}, ""


def _finding(source: str, status: str, message: str, *, url: str = "") -> dict[str, str]:
    item = {"source": source, "status": status, "message": message}
    if url:
        item["url"] = url
    return item


def _validate_transport(server: dict[str, Any], findings: list[dict[str, str]]) -> None:
    transport = str(server.get("transport") or "stdio").strip().lower()
    if transport == "stdio":
        command = str(server.get("command") or "").strip()
        args = server.get("args") or []
        if isinstance(args, str):
            args = [args]
        if not command:
            findings.append(_finding("transport", "error", "stdio server has no command"))
            return
        for token in [command, *[str(a) for a in args if isinstance(args, (list, tuple))]]:
            if "\x00" in token or "\n" in token or "\r" in token:
                findings.append(
                    _finding("transport", "error", "command/args contain control characters")
                )
                return
        base = Path(command).name.lower()
        if base in {"cmd", "cmd.exe", "powershell", "powershell.exe", "pwsh", "bash", "sh"}:
            lowered = [str(a).strip().lower() for a in args] if isinstance(args, (list, tuple)) else []
            if any(flag in {"-c", "/c", "-command", "-encodedcommand"} for flag in lowered):
                findings.append(
                    _finding(
                        "transport",
                        "error",
                        "shell wrapper executing inline script is not allowed; launch the MCP server binary directly",
                    )
                )
                return
        findings.append(_finding("transport", "ok", "stdio command uses direct argv (no shell)"))
        return
    if transport == "http":
        url = str(server.get("url") or "").strip()
        try:
            parsed = urlparse(url)
        except Exception:  # noqa: BLE001
            parsed = None
        if parsed is None or parsed.scheme not in {"http", "https"} or not parsed.netloc:
            findings.append(_finding("transport", "error", "http server URL must be a valid http(s) URL"))
            return
        host = (parsed.hostname or "").lower()
        if parsed.username or parsed.password:
            findings.append(
                _finding("transport", "error", "credentials in URL are not allowed; use headers/env instead")
            )
            return
        if parsed.scheme == "http" and host not in {"localhost", "127.0.0.1", "::1"}:
            findings.append(
                _finding(
                    "transport",
                    "error",
                    "plain HTTP is allowed only for localhost; use HTTPS for remote MCP servers",
                    url=url,
                )
            )
            return
        if parsed.scheme == "http":
            findings.append(
                _finding("transport", "warning", "local HTTP endpoint is unencrypted", url=url)
            )
        findings.append(_finding("transport", "ok", f"streamable HTTP endpoint {host}", url=url))
        return
    findings.append(
        _finding("transport", "error", f"unsupported transport '{transport}' (use stdio or http)")
    )


def check_server_trust(
    server: dict[str, Any],
    *,
    cfg: Any = None,
    client: Any = None,
    timeout: float | None = None,
) -> dict[str, Any]:
    """Check an MCP server candidate against trusted sources and return a report."""
    candidate = dict(server or {})
    timeout = _trust_timeout(cfg) if timeout is None else max(1.0, float(timeout))
    own_client = None
    if client is None:
        own_client = _trust_client(cfg)
        client = own_client
    findings: list[dict[str, str]] = []
    sources_checked: list[dict[str, str]] = []
    try:
        _validate_transport(candidate, findings)
        inferred = infer_package(candidate)
        if inferred and inferred.get("registry") not in {"npm", "pypi"}:
            inferred = {**inferred, "registry": "pypi"}
        official = False
        registry_entry: dict[str, Any] | None = None
        if str(candidate.get("transport") or "stdio").strip().lower() in {"stdio", "http"}:
            registry_entry, registry_error = _lookup_official_registry(
                client, candidate, inferred, timeout
            )
            sources_checked.append(
                {
                    "name": "official_mcp_registry",
                    "url": MCP_REGISTRY_URL,
                    "status": "error" if registry_error and registry_error != "no_query" else "ok",
                }
            )
            if registry_error and registry_error != "no_query":
                findings.append(
                    _finding(
                        "official_mcp_registry",
                        "warning",
                        f"could not check official MCP registry: {registry_error}",
                        url=MCP_REGISTRY_URL,
                    )
                )
            elif registry_entry is not None:
                official = True
                findings.append(
                    _finding(
                        "official_mcp_registry",
                        "ok",
                        f"listed in official MCP registry as {registry_entry.get('name')}"
                        + (
                            f" v{registry_entry.get('version')}"
                            if registry_entry.get("version")
                            else ""
                        ),
                        url=MCP_REGISTRY_URL,
                    )
                )
            else:
                findings.append(
                    _finding(
                        "official_mcp_registry",
                        "warning",
                        "not found in the official MCP registry",
                        url=MCP_REGISTRY_URL,
                    )
                )

        package_meta: dict[str, Any] | None = None
        if inferred and inferred.get("name"):
            package_name = inferred["name"]
            registry = inferred.get("registry") or "pypi"
            version = inferred.get("version") or ""
            if registry == "npm":
                package_meta, pkg_error = _lookup_npm_package(client, package_name, version, timeout)
                source_name = "npm_registry"
                source_url = NPM_REGISTRY_URL
            else:
                package_meta, pkg_error = _lookup_pypi_package(client, package_name, version, timeout)
                source_name = "pypi_registry"
                source_url = PYPI_JSON_URL.format(name=quote(package_name, safe=""))
            sources_checked.append(
                {
                    "name": source_name,
                    "url": source_url,
                    "status": "error" if pkg_error else "ok",
                }
            )
            if pkg_error == "not_found":
                findings.append(
                    _finding(
                        source_name,
                        "warning",
                        f"package '{package_name}' was not found in {source_name}",
                        url=source_url,
                    )
                )
            elif pkg_error:
                findings.append(
                    _finding(
                        source_name,
                        "warning",
                        f"could not check package '{package_name}' in {source_name}: {pkg_error}",
                        url=source_url,
                    )
                )
            elif package_meta is not None:
                findings.append(
                    _finding(
                        source_name,
                        "ok",
                        f"package '{package_name}' v{package_meta.get('version') or '?'} found in {source_name}",
                        url=source_url,
                    )
                )
                if not package_meta.get("version_found", True):
                    findings.append(
                        _finding(
                            source_name,
                            "warning",
                            f"requested version '{version}' was not found in {source_name}",
                            url=source_url,
                        )
                    )
                if package_meta.get("deprecated"):
                    findings.append(
                        _finding(
                            source_name,
                            "warning",
                            f"package is marked deprecated: {package_meta['deprecated']}",
                            url=source_url,
                        )
                    )
        else:
            findings.append(
                _finding(
                    "package",
                    "warning",
                    "package could not be identified from command/args; package registry check skipped",
                )
            )

        repo_source = str(
            candidate.get("source_url")
            or candidate.get("repository")
            or (registry_entry or {}).get("repository")
            or (package_meta or {}).get("repository")
            or ""
        )
        github_repo = _extract_github_repo(repo_source)
        repo_meta: dict[str, Any] | None = None
        if github_repo is not None:
            owner, repo = github_repo
            repo_meta, repo_error = _lookup_github(client, owner, repo, timeout)
            repo_url = f"https://github.com/{owner}/{repo}"
            sources_checked.append(
                {
                    "name": "github",
                    "url": repo_url,
                    "status": "error" if repo_error else "ok",
                }
            )
            if repo_error == "not_found":
                findings.append(
                    _finding(
                        "github",
                        "error",
                        f"source repository {owner}/{repo} was not found on GitHub",
                        url=repo_url,
                    )
                )
            elif repo_error:
                findings.append(
                    _finding(
                        "github",
                        "warning",
                        f"could not check GitHub repository {owner}/{repo}: {repo_error}",
                        url=repo_url,
                    )
                )
            elif repo_meta is not None:
                if repo_meta.get("archived") or repo_meta.get("disabled"):
                    findings.append(
                        _finding(
                            "github",
                            "error",
                            f"source repository {owner}/{repo} is archived/disabled",
                            url=repo_url,
                        )
                    )
                elif repo_meta.get("stars", 0) < 5:
                    findings.append(
                        _finding(
                            "github",
                            "warning",
                            f"source repository {owner}/{repo} has only {repo_meta.get('stars', 0)} stars",
                            url=repo_url,
                        )
                    )
                else:
                    pushed = str(repo_meta.get("pushed_at") or "")
                    stale_note = ""
                    if pushed:
                        try:
                            pushed_dt = datetime.fromisoformat(pushed.replace("Z", "+00:00"))
                            if pushed_dt.tzinfo is None:
                                pushed_dt = pushed_dt.replace(tzinfo=timezone.utc)
                            if datetime.now(timezone.utc) - pushed_dt > timedelta(days=730):
                                stale_note = " (last push over 2 years ago)"
                        except Exception:  # noqa: BLE001
                            pass
                    findings.append(
                        _finding(
                            "github",
                            "ok" if not stale_note else "warning",
                            f"GitHub repo {repo_meta.get('full_name')}: "
                            f"{repo_meta.get('stars', 0)} stars, license {repo_meta.get('license') or 'unknown'}"
                            + stale_note,
                            url=repo_url,
                        )
                    )
                if not repo_meta.get("license"):
                    findings.append(
                        _finding(
                            "github",
                            "warning",
                            "source repository has no detected license",
                            url=repo_url,
                        )
                    )
        else:
            findings.append(
                _finding(
                    "github",
                    "warning",
                    "source repository is unknown; GitHub trust check skipped",
                )
            )

        if inferred and inferred.get("name"):
            registry = inferred.get("registry") or "pypi"
            version = (
                (package_meta or {}).get("version")
                or inferred.get("version")
                or ""
            )
            osv_meta, osv_error = _lookup_osv(
                client, inferred["name"], registry, str(version), timeout
            )
            sources_checked.append(
                {
                    "name": "osv",
                    "url": OSV_QUERY_URL,
                    "status": "error" if osv_error else "ok",
                }
            )
            if osv_error:
                findings.append(
                    _finding(
                        "osv",
                        "warning",
                        f"could not check vulnerabilities in OSV: {osv_error}",
                        url=OSV_QUERY_URL,
                    )
                )
            elif osv_meta and osv_meta.get("vulns"):
                ids = ", ".join(
                    item["id"] for item in osv_meta["vulns"][:10] if item.get("id")
                )
                findings.append(
                    _finding(
                        "osv",
                        "error",
                        f"known vulnerabilities reported by OSV: {ids}",
                        url=OSV_QUERY_URL,
                    )
                )
            else:
                findings.append(
                    _finding(
                        "osv",
                        "ok",
                        "no known vulnerabilities in OSV for this package/version",
                        url=OSV_QUERY_URL,
                    )
                )
        else:
            findings.append(
                _finding(
                    "osv",
                    "warning",
                    "vulnerability check skipped (package not identified)",
                )
            )
    finally:
        if own_client is not None:
            try:
                own_client.close()
            except Exception:  # noqa: BLE001
                pass

    errors = [item for item in findings if item["status"] == "error"]
    warnings = [item for item in findings if item["status"] == "warning"]
    if errors:
        verdict = "blocked"
        risk = "high"
        score = 0
    else:
        score = 10  # transport sanity passed
        if official:
            score += 35
        if package_meta is not None:
            score += 20
        if repo_meta is not None and not repo_meta.get("archived") and not repo_meta.get("disabled"):
            score += 15
            if repo_meta.get("stars", 0) >= 100:
                score += 5
            pushed = str(repo_meta.get("pushed_at") or "")
            if pushed:
                try:
                    pushed_dt = datetime.fromisoformat(pushed.replace("Z", "+00:00"))
                    if pushed_dt.tzinfo is None:
                        pushed_dt = pushed_dt.replace(tzinfo=timezone.utc)
                    if datetime.now(timezone.utc) - pushed_dt <= timedelta(days=730):
                        score += 5
                except Exception:  # noqa: BLE001
                    pass
        if any(item["source"] == "osv" and item["status"] == "ok" for item in findings):
            score += 20
        score = min(100, score)
        if warnings:
            verdict = "caution" if score >= 25 or official or package_meta or repo_meta else "unverified"
            risk = "medium"
        elif score >= 60:
            verdict = "verified"
            risk = "low"
        elif score >= 25:
            verdict = "caution"
            risk = "medium"
        else:
            verdict = "unverified"
            risk = "medium"

    if verdict == "blocked":
        summary = "Blocked: " + "; ".join(item["message"] for item in errors[:3])
    elif verdict == "verified":
        summary = "Verified by trusted sources"
    elif verdict == "caution":
        summary = "Caution: " + "; ".join(item["message"] for item in warnings[:3])
    else:
        summary = "Unverified: no trusted source confirmed this server"
    checked_at = datetime.now(timezone.utc).isoformat()
    return {
        "ok": verdict != "blocked",
        "verdict": verdict,
        "risk": risk,
        "score": score,
        "summary": summary,
        "checked_at": checked_at,
        "checked_ts": time.time(),
        "package": inferred if inferred else None,
        "repository": repo_source or "",
        "official": bool(official),
        "official_entry": registry_entry,
        "findings": findings,
        "warnings": [item["message"] for item in warnings],
        "errors": [item["message"] for item in errors],
        "sources_checked": sources_checked,
    }


def search_mcp_registry(
    query: str,
    *,
    cfg: Any = None,
    client: Any = None,
    limit: int = 10,
) -> dict[str, Any]:
    """Search the official MCP registry and return normalized candidates."""
    text = str(query or "").strip()
    timeout = _trust_timeout(cfg)
    own_client = None
    if client is None:
        own_client = _trust_client(cfg)
        client = own_client
    try:
        if not text:
            return {
                "query": text,
                "source": MCP_REGISTRY_URL,
                "servers": [],
                "error": "query is required",
            }
        data, error = _fetch_json(
            client,
            "GET",
            MCP_REGISTRY_URL,
            params={"search": text},
            timeout=timeout,
        )
        if error:
            return {
                "query": text,
                "source": MCP_REGISTRY_URL,
                "servers": [],
                "error": error,
            }
        raw_items: list[Any] = []
        if isinstance(data, dict):
            raw_items = data.get("servers") or data.get("results") or data.get("data") or []
        elif isinstance(data, list):
            raw_items = data
        entries: list[dict[str, Any]] = []
        for item in raw_items:
            entry = _normalize_registry_entry(item)
            if entry is not None:
                entries.append(entry)
        try:
            max_items = max(1, min(int(limit or 10), 50))
        except Exception:  # noqa: BLE001
            max_items = 10
        return {
            "query": text,
            "source": MCP_REGISTRY_URL,
            "servers": entries[:max_items],
            "error": "",
        }
    finally:
        if own_client is not None:
            try:
                own_client.close()
            except Exception:  # noqa: BLE001
                pass
