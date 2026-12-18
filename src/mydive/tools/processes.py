"""List running processes and close hung applications without Task Manager."""

from __future__ import annotations

import os
import sys
from typing import Any

from .base import Tool, ToolResult


def _window_info_by_pid() -> dict[int, list[dict[str, Any]]]:
    """Return visible top-level window info grouped by process id (Windows)."""
    if sys.platform != "win32":
        return {}
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        result: dict[int, list[dict[str, Any]]] = {}

        enum_proc_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        def callback(hwnd, _lparam):
            try:
                if not user32.IsWindowVisible(hwnd):
                    return True
                length = int(user32.GetWindowTextLengthW(hwnd))
                if length <= 0:
                    return True
                buffer = ctypes.create_unicode_buffer(length + 1)
                user32.GetWindowTextW(hwnd, buffer, length + 1)
                title = buffer.value.strip()
                if not title:
                    return True
                pid = wintypes.DWORD()
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                if pid.value:
                    hung = bool(user32.IsHungAppWindow(hwnd)) if hasattr(user32, "IsHungAppWindow") else False
                    result.setdefault(int(pid.value), []).append(
                        {"title": title, "hwnd": int(hwnd), "responding": not hung}
                    )
            except Exception:  # noqa: BLE001
                pass
            return True

        user32.EnumWindows(enum_proc_type(callback), 0)
        return result
    except Exception:  # noqa: BLE001
        return {}


class ProcessesTool(Tool):
    name = "processes"
    description = (
        "Inspect running processes and close/terminate hung applications without Task Manager. "
        "action='list' shows processes (pid, name, memory, window title and responding flag; optional "
        "filter by name/title). action='close'/'kill' terminates by pid, name substring or window title; "
        "use force=false for a graceful terminate request."
    )
    parameters = {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": ["list", "close", "kill"],
                "description": "Process operation.",
            },
            "filter": {
                "type": "string",
                "description": "Optional case-insensitive name/title substring filter for action='list'.",
            },
            "pid": {"type": "integer", "description": "Process id to close (kill/close)."},
            "name": {"type": "string", "description": "Process executable name substring to close (without .exe is fine)."},
            "title": {"type": "string", "description": "Window title substring to find/close the owning process."},
            "limit": {"type": "integer", "description": "Maximum processes returned by action='list' (default 60)."},
            "force": {
                "type": "boolean",
                "description": "Force kill (default true). false attempts graceful termination first.",
            },
        },
        "required": ["action"],
    }

    @staticmethod
    def _process_entries() -> list[dict[str, Any]]:
        import psutil

        windows = _window_info_by_pid()
        entries: list[dict[str, Any]] = []
        for proc in psutil.process_iter(["pid", "name", "memory_info", "status"]):
            try:
                info = proc.info
                pid = int(info.get("pid") or 0)
                if pid <= 0:
                    continue
                name = str(info.get("name") or "")
                memory = info.get("memory_info")
                rss_mb = round(float(getattr(memory, "rss", 0) or 0) / (1024 * 1024), 1)
                wins = windows.get(pid, [])
                titles = [w["title"] for w in wins]
                responding = all(bool(w.get("responding", True)) for w in wins) if wins else True
                entries.append(
                    {
                        "pid": pid,
                        "name": name,
                        "memory_mb": rss_mb,
                        "status": str(info.get("status") or ""),
                        "titles": titles,
                        "responding": responding,
                    }
                )
            except Exception:  # noqa: BLE001 - process may exit while enumerating
                continue
        entries.sort(key=lambda item: (-item["memory_mb"], item["name"].lower(), item["pid"]))
        return entries

    @staticmethod
    def _terminate_pid(pid: int, *, force: bool = True) -> str:
        import psutil

        target = psutil.Process(int(pid))
        try:
            target.terminate()
            try:
                target.wait(timeout=2.0)
                return "terminated"
            except psutil.TimeoutExpired:
                if not force:
                    return "terminate_requested"
            if force:
                target.kill()
                target.wait(timeout=2.0)
                return "killed"
            return "terminate_requested"
        except psutil.NoSuchProcess:
            return "already_exited"

    def _matches(self, entries: list[dict[str, Any]], *, pid: Any = None, name: Any = None, title: Any = None, text: Any = None) -> list[dict[str, Any]]:
        if pid not in (None, ""):
            wanted_pid = int(pid)
            return [entry for entry in entries if entry["pid"] == wanted_pid]
        needles: list[tuple[str, str]] = []
        if name and str(name).strip():
            value = str(name).strip().lower()
            if value.endswith(".exe"):
                value = value[:-4]
            needles.append(("name", value))
        if title and str(title).strip():
            needles.append(("title", str(title).strip().lower()))
        if text and str(text).strip():
            needles.append(("any", str(text).strip().lower()))
        if not needles:
            return []
        matches: list[dict[str, Any]] = []
        for entry in entries:
            for kind, needle in needles:
                if kind == "name" and needle in entry["name"].lower():
                    matches.append(entry)
                    break
                if kind == "title" and any(needle in t.lower() for t in entry["titles"]):
                    matches.append(entry)
                    break
                if kind == "any" and (
                    needle in entry["name"].lower() or any(needle in t.lower() for t in entry["titles"])
                ):
                    matches.append(entry)
                    break
        return matches

    def run(self, action: str, **kwargs: Any) -> ToolResult:
        op = str(action or "list").strip().lower()
        if op == "list":
            entries = self._process_entries()
            needle = str(kwargs.get("filter") or kwargs.get("query") or "").strip().lower()
            if needle:
                entries = self._matches(entries, text=needle)
            limit = max(1, min(500, int(kwargs.get("limit") or 60)))
            shown = entries[:limit]
            if not shown:
                return ToolResult(text="No matching processes found.")
            lines = [f"Processes ({len(shown)} of {len(entries)}):"]
            for entry in shown:
                title = "; ".join(entry["titles"])[:80]
                hung = "" if entry["responding"] else " [NOT RESPONDING]"
                lines.append(
                    f"{entry['pid']:>6}  {entry['name'][:32]:<32} {entry['memory_mb']:>8.1f} MB{hung}"
                    + (f"  {title}" if title else "")
                )
            return ToolResult(text="\n".join(lines))
        if op in {"close", "kill"}:
            entries = self._process_entries()
            targets = self._matches(
                entries,
                pid=kwargs.get("pid"),
                name=kwargs.get("name"),
                title=kwargs.get("title"),
                text=kwargs.get("filter"),
            )
            if not targets:
                raise ValueError("no matching process found; provide pid, name or title")
            own_pid = os.getpid()
            critical = {"system", "registry", "smss.exe", "csrss.exe", "wininit.exe", "winlogon.exe", "services.exe", "lsass.exe"}
            force = bool(kwargs.get("force", True))
            results: list[str] = []
            errors = 0
            for entry in targets:
                pid = int(entry["pid"])
                label = f"{entry['name']} (pid {pid})"
                if pid == own_pid or entry["name"].lower() in critical or pid < 100:
                    results.append(f"Skipped protected process {label}")
                    errors += 1
                    continue
                try:
                    outcome = self._terminate_pid(pid, force=force)
                    results.append(f"{label}: {outcome}")
                except Exception as exc:  # noqa: BLE001
                    errors += 1
                    results.append(f"{label}: error {type(exc).__name__}: {exc}")
            return ToolResult(
                text=f"Processed {len(targets)} process(es), errors={errors}.\n" + "\n".join(results),
                is_error=bool(errors and all("error" in r or "Skipped" in r for r in results)),
            )
        raise ValueError(f"Unsupported processes action: {action}")
