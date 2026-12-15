"""Tool interface, result types and registry."""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

logger = logging.getLogger(__name__)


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
            return ToolResult(text=f"Error: unknown tool '{name}'", is_error=True)
        logger.info("tool %s(%s)", name, _brief(args))
        try:
            result = tool.run(**args)
        except Exception as exc:  # noqa: BLE001 - tool errors go back to the model
            logger.exception("tool %s failed", name)
            return ToolResult(text=f"Error in {name}: {type(exc).__name__}: {exc}", is_error=True)
        if not isinstance(result, ToolResult):
            result = ToolResult(text=str(result))
        if result.is_error:
            logger.warning("tool %s error: %s", name, result.text[:300])
        else:
            logger.info("tool %s -> %s", name, result.text[:200].replace("\n", " "))
        return result


def _brief(value: Any, limit: int = 200) -> str:
    text = repr(value)
    return text if len(text) <= limit else text[:limit] + "..."
