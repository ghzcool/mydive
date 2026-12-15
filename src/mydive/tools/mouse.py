"""Mouse control tool backed by pyautogui."""

from __future__ import annotations

from typing import Any

from .base import Tool, ToolResult


class MouseTool(Tool):
    name = "mouse"
    description = (
        "Control the mouse cursor: move, click, double-click, right-click, drag and scroll. "
        "Coordinates are original screen pixels."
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
            "to_x": {"type": "integer", "description": "Drag end X coordinate."},
            "to_y": {"type": "integer", "description": "Drag end Y coordinate."},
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

    @staticmethod
    def _pag():
        import pyautogui

        pyautogui.PAUSE = 0.05
        return pyautogui

    def run(self, action: str, **kwargs: Any) -> ToolResult:
        pyautogui = self._pag()
        action = str(action).lower()

        def coordinate(name: str) -> int:
            if name not in kwargs or kwargs[name] is None:
                raise ValueError(f"'{name}' is required for action '{action}'")
            return int(kwargs[name])

        button = str(kwargs.get("button") or "left")
        duration = float(kwargs.get("duration") or 0.2)
        clicks = int(kwargs.get("clicks") or 1)

        if action == "move":
            x, y = coordinate("x"), coordinate("y")
            pyautogui.moveTo(x, y, duration=duration)
            return ToolResult(text=f"Moved mouse to ({x}, {y}).")
        if action in {"click", "double_click", "right_click"}:
            x, y = coordinate("x"), coordinate("y")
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
            x, y = coordinate("x"), coordinate("y")
            to_x, to_y = coordinate("to_x"), coordinate("to_y")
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
                pyautogui.moveTo(int(x), int(y), duration=min(duration, 0.2))
            pyautogui.scroll(steps)
            return ToolResult(text=f"Scrolled by {steps} clicks.")
        raise ValueError(f"Unsupported mouse action: {action}")
