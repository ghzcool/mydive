"""Tool interface, result types and registry."""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

logger = logging.getLogger(__name__)


def error_hint(exc: BaseException | str, tool_name: str = "") -> str:
    """Return a short actionable hint for a tool failure."""
    if isinstance(exc, BaseException):
        error_type = type(exc).__name__
        message = str(exc)
    else:
        error_type = ""
        message = str(exc or "")
    lower = message.lower()
    if isinstance(exc, FileNotFoundError) or "not found" in lower or "no such file" in lower:
        return "Check that the path/name exists and is spelled correctly; use list_dir/search_files or windows list to find the exact name."
    if isinstance(exc, PermissionError) or "access is denied" in lower or "permission" in lower or "requires admin" in lower:
        return "Check permissions/close the app using the file; some actions may need running as administrator."
    if isinstance(exc, TimeoutError) or "timed out" in lower or "timeout" in lower:
        return "Increase timeout_s, use background=true/job status, or verify the target service/command is responding."
    if "soundcard" in lower or "sounddevice" in lower or "portaudio" in lower:
        return "Check audio dependencies/installation and the selected input/output device; try device='' or another device name."
    if "playwright" in lower or "browser" in lower and "not installed" in lower:
        return "Install browser dependencies (uv sync --extra browser) or use target='user' with the Browser Bridge extension."
    if "extension" in lower or "bridge" in lower:
        return "Run action='install_extension', load the MyDive Browser Bridge extension, keep Chrome open and retry."
    if "ffmpeg" in lower or "ffprobe" in lower:
        return "Reinstall/update MyDive resources or set tools.ffmpeg.ffmpeg_path; check that input_path exists and use an absolute/valid path."
    if "imagemagick" in lower or "magick" in lower:
        return "Reinstall/update MyDive resources or set tools.imagemagick.magick_path; verify input_path/output_path."
    if isinstance(exc, ValueError):
        if "unknown" in lower or "unsupported" in lower or "invalid" in lower or "must be" in lower:
            return "Check the action/arguments against the tool schema and retry with valid values."
        if "required" in lower or "provide" in lower or "missing" in lower:
            return "Provide the required argument(s) named in the error message."
        return "Check the value/format of the arguments and the current state before retrying."
    if "window" in lower and ("no " in lower or "could not" in lower or "not contain" in lower):
        return "Use windows action='list' to find the exact title substring, make the window visible and retry."
    if "audio device" in lower or "no audio" in lower:
        return "Use system action='audio_devices' or record_audio with a valid device name/index."
    if "windows only" in lower or "implemented for windows only" in lower:
        return "This action is available on Windows only."
    if "no open tabs" in lower:
        return "Open a tab first (browser action='open'/'tabs' tab_action='new')."
    if tool_name:
        return "Check the tool arguments and current state (e.g. use state/logs/windows list), then retry with corrected values."
    return "Check the arguments and current state before retrying."


@dataclass
class ImageAttachment:
    data: bytes
    mime: str = "image/jpeg"
    label: str = "image"


@dataclass
class ToolResult:
    text: str
    images: list[ImageAttachment] = field(default_factory=list)
    is_error: bool = False


class Tool(ABC):
    """A callable capability exposed to the LLM."""

    name: str = ""
    description: str = ""
    parameters: dict[str, Any] = {"type": "object", "properties": {}}

    def __init__(self, options: dict[str, Any] | None = None):
        self.options = dict(options or {})

    def schema(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }

    def requires_confirmation(self, args: dict[str, Any]) -> str | None:
        """Return a human-readable reason if the call needs explicit confirmation."""
        return None

    @abstractmethod
    def run(self, **kwargs: Any) -> ToolResult:
        """Execute the tool."""

    def close(self) -> None:
        """Release external resources held by the tool (no-op by default)."""

    def cancel(self) -> None:
        """Abort the currently running invocation if the tool supports cancellation."""


class ToolRegistry:
    """Holds tools, produces LLM schemas and dispatches calls."""

    def __init__(self) -> None:
        self._tools: dict[str, Tool] = {}

    def register(self, tool: Tool) -> None:
        if not tool.name:
            raise ValueError("Tool must define a name")
        self._tools[tool.name] = tool

    def names(self) -> list[str]:
        return sorted(self._tools)

    def get(self, name: str) -> Tool | None:
        return self._tools.get(name)

    def all(self) -> list[Tool]:
        return [self._tools[n] for n in sorted(self._tools)]

    def schemas(self) -> list[dict[str, Any]]:
        return [tool.schema() for tool in self.all()]

    def close(self) -> None:
        for tool in self.all():
            try:
                tool.close()
            except Exception:  # noqa: BLE001 - cleanup must not raise
                logger.exception("failed to close tool %s", tool.name)

    def execute(self, name: str, args: dict[str, Any]) -> ToolResult:
        tool = self._tools.get(name)
        if tool is None:
            available = ", ".join(self.names())
            return ToolResult(
                text=f"Error: unknown tool '{name}'. Hint: use one of the available tools: {available}",
                is_error=True,
            )
        logger.info("tool %s(%s)", name, _brief(args))
        try:
            result = tool.run(**args)
        except Exception as exc:  # noqa: BLE001 - tool errors go back to the model
            logger.exception("tool %s failed", name)
            hint = error_hint(exc, name)
            return ToolResult(
                text=f"Error in {name}: {type(exc).__name__}: {exc}\nHint: {hint}",
                is_error=True,
            )
        if not isinstance(result, ToolResult):
            result = ToolResult(text=str(result))
        if result.is_error:
            if "hint:" not in result.text.lower():
                hint = error_hint(result.text, name)
                if hint:
                    result = ToolResult(
                        text=f"{result.text}\nHint: {hint}",
                        images=result.images,
                        is_error=True,
                    )
            logger.warning("tool %s error: %s", name, result.text[:300])
        else:
            logger.info("tool %s -> %s", name, result.text[:200].replace("\n", " "))
        return result


def _brief(value: Any, limit: int = 200) -> str:
    text = repr(value)
    return text if len(text) <= limit else text[:limit] + "..."
