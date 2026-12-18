"""Mouse control tool backed by pyautogui (coordinates are always screen pixels)."""

from __future__ import annotations

from typing import Any

from .base import Tool, ToolResult

_SCREEN_SPACES = {"", "screen", "screen_px", "original", "screenshot_px", "image", "image_px"}


def _legacy_space_warning(value: Any) -> str:
    """Return a deprecation warning when the removed coordinate_space option is used."""
    if value is None:
        return ""
    text = str(value or "").strip().lower()
    if text in {"", "screen", "screen_px", "original"}:
        return ""
    return (
        "Deprecation warning: coordinate_space is removed and ignored; "
        "mouse/input_queue coordinates are always screen pixels (read screenshot grid labels directly). "
    )


class MouseTool(Tool):
    name = "mouse"
    description = (
        "Control the mouse cursor: move, click, double-click, right-click, drag and scroll. "
        "All x/y/to_x/to_y values are screen pixels directly; screenshot/screenshot_area grids are "
        "labeled in screen pixels, so read the label and pass the number as-is (no coordinate_space "
        "and no scale conversion)."
    )
    parameters = {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": ["move", "click", "double_click", "right_click", "drag", "scroll"],
                "description": "Mouse action to perform.",
            },
            "x": {"type": "integer", "description": "Target X coordinate in screen pixels."},
            "y": {"type": "integer", "description": "Target Y coordinate in screen pixels."},
            "to_x": {"type": "integer", "description": "Drag end X coordinate in screen pixels."},
            "to_y": {"type": "integer", "description": "Drag end Y coordinate in screen pixels."},
            "button": {
                "type": "string",
                "enum": ["left", "right", "middle"],
                "description": "Mouse button for click/drag (default left).",
            },
            "clicks": {"type": "integer", "description": "Number of clicks or scroll steps."},
            "duration": {"type": "number", "description": "Movement duration in seconds."},
        },
        "required": ["action"],
    }

    def __init__(self, options: dict[str, Any] | None = None):
        super().__init__(options)

    @staticmethod
    def _pag():
        import pyautogui

        pyautogui.PAUSE = 0.05
        return pyautogui

    def run(self, action: str, **kwargs: Any) -> ToolResult:
        pyautogui = self._pag()
        action = str(action).lower()
        warning = _legacy_space_warning(kwargs.pop("coordinate_space", None))
        for legacy_key in ("coordinate_space",):
            kwargs.pop(legacy_key, None)

        def coordinate(name: str) -> int:
            if name not in kwargs or kwargs[name] is None:
                raise ValueError(f"'{name}' is required for action '{action}'")
            return int(kwargs[name])

        def prefix(result: ToolResult) -> ToolResult:
            if warning:
                result.text = warning + result.text
            return result

        button = str(kwargs.get("button") or "left")
        duration = float(kwargs.get("duration") or 0.2)
        clicks = int(kwargs.get("clicks") or 1)

        if action == "move":
            x, y = coordinate("x"), coordinate("y")
            pyautogui.moveTo(x, y, duration=duration)
            return prefix(ToolResult(text=f"Moved mouse to ({x}, {y}) [screen]."))
        if action in {"click", "double_click", "right_click"}:
            x, y = coordinate("x"), coordinate("y")
            pyautogui.moveTo(x, y, duration=min(duration, 0.2))
            if action == "double_click":
                pyautogui.doubleClick(x, y, button=button)
                return prefix(ToolResult(text=f"Double-clicked ({button}) at ({x}, {y}) [screen]."))
            if action == "right_click":
                pyautogui.rightClick(x, y)
                return prefix(ToolResult(text=f"Right-clicked at ({x}, {y}) [screen]."))
            pyautogui.click(x, y, clicks=clicks, interval=0.08, button=button)
            return prefix(ToolResult(text=f"Clicked ({button}) at ({x}, {y}) [screen] x{clicks}."))
        if action == "drag":
            x, y = coordinate("x"), coordinate("y")
            to_x, to_y = coordinate("to_x"), coordinate("to_y")
            pyautogui.moveTo(x, y, duration=min(duration, 0.2))
            pyautogui.mouseDown(button=button)
            try:
                pyautogui.moveTo(to_x, to_y, duration=max(duration, 0.2))
            finally:
                pyautogui.mouseUp(button=button)
            return prefix(
                ToolResult(text=f"Dragged ({button}) from ({x}, {y}) to ({to_x}, {to_y}) [screen].")
            )
        if action == "scroll":
            steps = int(kwargs.get("clicks") or 3)
            x = kwargs.get("x")
            y = kwargs.get("y")
            if x is not None and y is not None:
                pyautogui.moveTo(int(x), int(y), duration=min(duration, 0.2))
            pyautogui.scroll(steps)
            return prefix(ToolResult(text=f"Scrolled by {steps} clicks."))
        raise ValueError(f"Unsupported mouse action: {action}")
