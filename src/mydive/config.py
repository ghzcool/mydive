"""Configuration loading: TOML config, .env secrets and ${VAR} expansion."""

from __future__ import annotations

import os
import re
import tomllib
from pathlib import Path
from typing import Any


class ConfigError(RuntimeError):
    """Raised when configuration or required credentials are missing/invalid."""


_ENV_PATTERN = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")


def find_root() -> Path:
    """Return the project root (MYDIVE_HOME or current working directory)."""
    env = os.environ.get("MYDIVE_HOME")
    if env:
        return Path(env).expanduser().resolve()
    return Path.cwd().resolve()


def load_dotenv(path: Path, override: bool = False) -> None:
    """Load KEY=VALUE lines from a .env file into os.environ.

    Existing environment variables win unless override is True.
    """
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if not key:
            continue
        if override or key not in os.environ:
            os.environ[key] = value


def _expand_env(value: Any) -> Any:
    if isinstance(value, str):
        return _ENV_PATTERN.sub(lambda m: os.environ.get(m.group(1), ""), value)
    if isinstance(value, list):
        return [_expand_env(v) for v in value]
    if isinstance(value, dict):
        return {k: _expand_env(v) for k, v in value.items()}
    return value


class Config:
    """Thin wrapper around the parsed TOML document."""

    def __init__(self, data: dict[str, Any], root: Path, path: Path | None = None):
        self.data = data
        self.root = root
        self.path = path

    @classmethod
    def load(cls, path: str | Path | None = None) -> "Config":
        root = find_root()
        load_dotenv(root / ".env")
        if path is not None:
            config_path = Path(path).expanduser().resolve()
            root = config_path.parent
            load_dotenv(root / ".env")
        else:
            config_path = root / "config.toml"
            if not config_path.is_file():
                fallback = root / "config.example.toml"
                config_path = fallback if fallback.is_file() else config_path
        if config_path.is_file():
            data = tomllib.loads(config_path.read_text(encoding="utf-8-sig"))
        else:
            data = {}
        data = _expand_env(data)
        return cls(data, root, config_path if config_path.is_file() else None)

    def get(self, dotted: str, default: Any = None) -> Any:
        node: Any = self.data
        for part in dotted.split("."):
            if not isinstance(node, dict) or part not in node:
                return default
            node = node[part]
        return default if node is None else node

    def section(self, name: str) -> dict[str, Any]:
        value = self.get(name, {})
        return dict(value) if isinstance(value, dict) else {}

    def resolve_path(self, value: str | Path) -> Path:
        p = Path(str(value)).expanduser()
        return p if p.is_absolute() else (self.root / p)

    def env_flag(self, name: str, default: bool = False) -> bool:
        raw = os.environ.get(name)
        if raw is None:
            return default
        return raw.strip().lower() in {"1", "true", "yes", "on"}


def require_env(env_name: str, context: str) -> str:
    """Return the value of a required environment variable or raise ConfigError."""
    if not env_name:
        raise ConfigError(f"{context}: no api_key_env configured")
    value = os.environ.get(env_name, "").strip()
    if not value:
        raise ConfigError(
            f"{context}: environment variable {env_name} is not set "
            f"(add it to the local .env file)"
        )
    return value


def optional_env(env_name: str) -> str:
    if not env_name:
        return ""
    return os.environ.get(env_name, "").strip()
