"""Pure helpers for persisting desktop settings into config.toml and .env."""

from __future__ import annotations

from pathlib import Path
from typing import Any


def update_env_file(path: Path, updates: dict[str, str]) -> None:
    """Update or append KEY=VALUE lines in a .env file, preserving other lines."""
    if not updates:
        return
    if path.is_file():
        lines = path.read_text(encoding="utf-8-sig").splitlines()
    else:
        lines = ["# Local secrets — untracked. Never commit this file."]
    remaining = dict(updates)
    out: list[str] = []
    for line in lines:
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and "=" in stripped:
            key = stripped.split("=", 1)[0].strip()
            if key.startswith("export "):
                key = key[7:].strip()
            if key in remaining:
                out.append(f"{key}={remaining.pop(key)}")
                continue
        out.append(line)
    for key, value in remaining.items():
        out.append(f"{key}={value}")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(out) + "\n", encoding="utf-8")


def _merge_into_table(table: Any, updates: dict[str, Any]) -> None:
    import tomlkit

    for key, value in updates.items():
        if isinstance(value, dict):
            existing = table[key] if key in table else None
            if not hasattr(existing, "keys"):
                table[key] = tomlkit.table()
            _merge_into_table(table[key], value)
        else:
            table[key] = value


def save_settings(
    config_path: Path,
    updates: dict[str, Any],
    env_path: Path | None = None,
    env_updates: dict[str, str] | None = None,
) -> None:
    """Merge nested updates into config.toml (preserving comments) and update .env.

    Empty values in ``env_updates`` are ignored so blank password fields never
    erase existing secrets.
    """
    import tomlkit

    if config_path.is_file():
        doc = tomlkit.parse(config_path.read_text(encoding="utf-8-sig"))
    else:
        doc = tomlkit.document()
    _merge_into_table(doc, updates)
    config_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = config_path.with_suffix(config_path.suffix + ".tmp")
    tmp.write_text(tomlkit.dumps(doc), encoding="utf-8")
    tmp.replace(config_path)

    if env_path is not None and env_updates:
        filtered = {k: str(v) for k, v in env_updates.items() if str(v).strip()}
        if filtered:
            update_env_file(env_path, filtered)
