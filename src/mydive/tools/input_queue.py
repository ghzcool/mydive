"""Input queue tool: execute an ordered sequence of mouse/keyboard input actions in one tool call."""

from __future__ import annotations

import threading
import time
from typing import Any

from .base import Tool, ToolResult
from .keyboard import KeyboardTool
from .mouse import MouseTool, normalize_coordinate_space

_MOUSE_ACTIONS = {"move", "click", "double_click", "right_click", "drag", "scroll"}
_KEYBOARD_ACTIONS = {"type", "press", "hotkey"}
_QUEUE_ACTIONS = _MOUSE_ACTIONS | _KEYBOARD_ACTIONS | {"wait"}
_MAX_ACTIONS = 100


class InputQueueTool(Tool):
    name = "input_queue"
    description = (
        "Execute an ordered queue of mouse and keyboard INPUT actions in a single tool call, "
        "without returning to the model between actions. Use this for multi-step input sequences "
        "(e.g. click -> hotkey -> type -> press Enter, select-all + type, drag, scroll, repeated clicks). "
        "Each action is an object with 'action' and its arguments: "
        "mouse: move(x,y,duration), click(x,y,button,clicks), double_click(x,y), right_click(x,y), "
        "drag(x,y,to_x,to_y,button,duration), scroll(x,y,clicks); "
        "keyboard: type(text), press(key), hotkey(keys=[...]); wait(ms). "
        "Use coordinate_space='screenshot' to pass coordinates exactly as seen on the latest screenshot image "
        "(no recalculation), or coordinate_space='screen' for original screen pixels (default). "
        "Actions run in order with delay_ms (default 80 ms) between them; stop_on_error(True) stops on the first failure."
    )
    parameters = {
        "type": "object",
        "properties": {
            "actions": {
                "type": "array",
                "description": "Ordered list of input actions to execute.",
                "items": {
                    "type": "object",
                    "properties": {
                        "action": {
                            "type": "string",
                            "enum": sorted(_QUEUE_ACTIONS),
                            "description": "Mouse/keyboard/wait action name.",
                        },
                        "x": {"type": "integer"},
                        "y": {"type": "integer"},
                        "to_x": {"type": "integer"},
                        "to_y": {"type": "integer"},
                        "button": {"type": "string", "enum": ["left", "right", "middle"]},
                        "clicks": {"type": "integer"},
                        "duration": {"type": "number"},
                        "text": {"type": "string"},
                        "key": {"type": "string"},
                        "keys": {"type": "array", "items": {"type": "string"}},
                        "ms": {"type": "integer", "description": "Wait duration in ms for action='wait'."},
                        "coordinate_space": {
                            "type": "string",
                            "enum": ["screen", "screenshot"],
                            "description": "Optional per-action coordinate space override.",
                        },
                    },
                    "required": ["action"],
                },
            },
            "coordinate_space": {
                "type": "string",
                "enum": ["screen", "screenshot"],
                "description": "Coordinate space for all mouse actions by default: screen pixels or latest screenshot pixels.",
            },
            "delay_ms": {
                "type": "integer",
                "description": "Pause between consecutive actions in milliseconds (default 80).",
            },
            "stop_on_error": {
                "type": "boolean",
                "description": "Stop executing the queue on the first failed action (default true).",
            },
        },
        "required": ["actions"],
    }

    def __init__(self, options: dict[str, Any] | None = None):
        super().__init__(options)
        self._mouse = MouseTool(self.options)
        self._keyboard = KeyboardTool(self.options)
        self._cancel_event = threading.Event()

    def cancel(self) -> None:
        self._cancel_event.set()

    def _dispatch(self, action: str, item: dict[str, Any], coordinate_space: str = "screen") -> ToolResult:
        if action in _MOUSE_ACTIONS:
            kwargs: dict[str, Any] = {}
            for key in ("x", "y", "to_x", "to_y", "button", "clicks", "duration"):
                if key in item and item[key] is not None:
                    kwargs[key] = item[key]
            item_space = item.get("coordinate_space")
            space = normalize_coordinate_space(item_space if item_space is not None else coordinate_space)
            if space != "screen" or item_space is not None:
                kwargs["coordinate_space"] = space
            return self._mouse.run(action=action, **kwargs)
        if action in _KEYBOARD_ACTIONS:
            kwargs = {}
            for key in ("text", "key", "keys"):
                if key in item and item[key] is not None:
                    kwargs[key] = item[key]
            return self._keyboard.run(action=action, **kwargs)
        if action == "wait":
            ms = max(0, min(30000, int(item.get("ms") or 0)))
            self._cancel_event.wait(ms / 1000.0)
            return ToolResult(text=f"Waited {ms} ms.")
        raise ValueError(f"Unsupported input action: {action}")

    def run(
        self,
        actions: list[dict[str, Any]],
        delay_ms: int | None = None,
        stop_on_error: bool = True,
        coordinate_space: str = "screen",
    ) -> ToolResult:
        if not isinstance(actions, list) or not actions:
            raise ValueError("actions must be a non-empty list")
        if len(actions) > _MAX_ACTIONS:
            raise ValueError(f"too many actions in queue (max {_MAX_ACTIONS})")
        coordinate_space = normalize_coordinate_space(coordinate_space)
        delay = 80 if delay_ms is None else max(0, int(delay_ms))
        stop_on_error = bool(stop_on_error)
        self._cancel_event.clear()
        lines: list[str] = []
        errors = 0
        executed = 0
        cancelled = False
        total = len(actions)
        for index, item in enumerate(actions, start=1):
            if self._cancel_event.is_set():
                cancelled = True
                break
            if not isinstance(item, dict):
                line = f"{index}. invalid action (expected object)"
                lines.append(line)
                errors += 1
                if stop_on_error:
                    break
                continue
            action = str(item.get("action") or "").strip().lower()
            if action not in _QUEUE_ACTIONS:
                lines.append(f"{index}. unknown action '{action}'")
                errors += 1
                if stop_on_error:
                    break
                continue
            try:
                result = self._dispatch(action, item, coordinate_space=coordinate_space)
                executed += 1
                summary = result.text.replace("\n", " | ")[:220]
                lines.append(f"{index}. {action}: {summary}")
                if result.is_error:
                    errors += 1
                    if stop_on_error:
                        break
            except Exception as exc:  # noqa: BLE001 - report failure per action
                errors += 1
                lines.append(f"{index}. {action}: Error: {type(exc).__name__}: {exc}")
                if stop_on_error:
                    break
            if index < total and delay > 0:
                if self._cancel_event.wait(delay / 1000.0):
                    cancelled = True
                    break
        status = "cancelled" if cancelled else ("completed with errors" if errors else "completed")
        header = f"Input queue {status}: executed {executed}/{total} actions, errors={errors}."
        return ToolResult(text=header + ("\n" + "\n".join(lines) if lines else ""), is_error=bool(errors))
