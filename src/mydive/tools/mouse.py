"""Mouse control tool backed by pyautogui."""

from __future__ import annotations

from typing import Any

from .base import Tool, ToolResult
from .screenshot import ScreenMapping

SCREEN_SPACES = {"screen", "screen_px", "original", ""}
SCREENSHOT_SPACES = {"screenshot", "screenshot_px", "image", "image_px"}


def normalize_coordinate_space(value: Any) -> str:
    space = str(value or "screen").strip().lower()
    if space in SCREEN_SPACES:
        return "screen"
    if space in SCREENSHOT_SPACES:
        return "screenshot"
    raise ValueError("coordinate_space must be 'screen' or 'screenshot'")


class MouseTool(Tool):
    name = "mouse"
    description = (
        "Control the mouse cursor: move, click, double-click, right-click, drag and scroll. "
        "Use coordinate_space='screenshot' to pass coordinates exactly as seen on the latest screenshot "
        "image (no manual recalculation), or coordinate_space='screen' for original screen pixels (default)."
    )
    parameters = {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": ["move", "click", "double_click", "right_click", "drag", "scroll"],
                "description": "Mouse action to perform.",
            },
            "x": {"type": "integer", "description": "Target X coordinate."},
            "y": {"type": "integer", "description": "Target Y coordinate."},
            "to_x": {"type": "integer", "description": "Drag end X coordinate."},
            "to_y": {"type": "integer", "description": "Drag end Y coordinate."},
            "button": {
                "type": "string",
                "enum": ["left", "right", "middle"],
                "description": "Mouse button for click/drag (default left).",
            },
            "clicks": {"type": "integer", "description": "Number of clicks or scroll steps."},
            "duration": {"type": "number", "description": "Movement duration in seconds."},
            "coordinate_space": {
                "type": "string",
                "enum": ["screen", "screenshot"],
                "description": "Interpret x/y in original screen pixels (default) or latest screenshot pixels.",
            },
        },
        "required": ["action"],
    }

    def __init__(self, options: dict[str, Any] | None = None):
        super().__init__(options)
        screen_map = self.options.get("_screen_map")
        self._screen_map = screen_map if isinstance(screen_map, ScreenMapping) else ScreenMapping()

    @staticmethod
    def _pag():
        import pyautogui

        pyautogui.PAUSE = 0.05
        return pyautogui

    def to_screen_coords(self, space: str, x: Any, y: Any) -> tuple[int, int]:
        space = normalize_coordinate_space(space)
        ix, iy = int(x), int(y)
        if space == "screenshot":
            return self._screen_map.to_screen(ix, iy)
        return ix, iy

    def run(self, action: str, **kwargs: Any) -> ToolResult:
        pyautogui = self._pag()
        action = str(action).lower()
        space = normalize_coordinate_space(kwargs.get("coordinate_space"))

        def coordinate(name: str) -> int:
            if name not in kwargs or kwargs[name] is None:
                raise ValueError(f"'{name}' is required for action '{action}'")
            return int(kwargs[name])

        def pair(x_name: str, y_name: str) -> tuple[int, int]:
            return self.to_screen_coords(space, coordinate(x_name), coordinate(y_name))

        button = str(kwargs.get("button") or "left")
        duration = float(kwargs.get("duration") or 0.2)
        clicks = int(kwargs.get("clicks") or 1)

        if action == "move":
            x, y = pair("x", "y")
            pyautogui.moveTo(x, y, duration=duration)
            return ToolResult(text=f"Moved mouse to ({x}, {y}).")
        if action in {"click", "double_click", "right_click"}:
            x, y = pair("x", "y")
            pyautogui.moveTo(x, y, duration=min(duration, 0.2))
            if action == "double_click":
                pyautogui.doubleClick(x, y, button=button)
                return ToolResult(text=f"Double-clicked ({button}) at ({x}, {y}).")
            if action == "right_click":
                pyautogui.rightClick(x, y)
                return ToolResult(text=f"Right-clicked at ({x}, {y}).")
            pyautogui.click(x, y, clicks=clicks, interval=0.08, button=button)
            return ToolResult(text=f"Clicked ({button}) at ({x}, {y}) x{clicks}.")
        if action == "drag":
            x, y = pair("x", "y")
            to_x, to_y = pair("to_x", "to_y")
            pyautogui.moveTo(x, y, duration=min(duration, 0.2))
            pyautogui.mouseDown(button=button)
            try:
                pyautogui.moveTo(to_x, to_y, duration=max(duration, 0.2))
            finally:
                pyautogui.mouseUp(button=button)
            return ToolResult(text=f"Dragged ({button}) from ({x}, {y}) to ({to_x}, {to_y}).")
        if action == "scroll":
            steps = int(kwargs.get("clicks") or 3)
            x = kwargs.get("x")
            y = kwargs.get("y")
            if x is not None and y is not None:
                sx, sy = self.to_screen_coords(space, x, y)
                pyautogui.moveTo(sx, sy, duration=min(duration, 0.2))
            pyautogui.scroll(steps)
            return ToolResult(text=f"Scrolled by {steps} clicks.")
        raise ValueError(f"Unsupported mouse action: {action}")
