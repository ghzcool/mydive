"""Agent tool for the on-screen HTML overlay blocks («Текст» and «Картинка»)."""

from __future__ import annotations

import json
from typing import Any

from ..desktop.overlay import normalize_kind
from .base import Tool, ToolResult


class OverlayTool(Tool):
    name = "overlay"
    description = (
        "Show, update, hide or inspect on-screen HTML overlay blocks on the user's screen. "
        "There are two kinds of blocks: kind='text' — called «текст» (tips, hints, numbered choice lists, "
        "explanations, any HTML text) and kind='image' — called «картинка» (a picture frame). "
        "Both use HTML content (Qt rich text: inline styles color/font-size/font-family/background-color, "
        "<b>/<i>/<u>, <br>, <p>, <ul>/<ol>/<li>, <table>, <img>; for pictures prefer image_path). "
        "Blocks are frameless always-on-top windows; the user can drag and resize them manually, and the "
        "agent can read the current physical screen coordinates/size with action='list' or action='get' "
        "and reposition/resize them via x/y/width/height. Multiple blocks can be visible at once and are "
        "updated independently by id. Omit id on action='show' to create a new block (returns its id like "
        "'text-1' or 'image-1'); pass an existing id to replace its content/geometry. Use action='hide' "
        "with kind='text'/'image' to hide all blocks of that kind (e.g. user says «убери картинку» or "
        "«покажи текст»), or with id to hide one. Use action='clear' to remove block(s). "
        "Scrolling: `scroll='auto'` (default) shows a vertical scrollbar with mouse-wheel/scrollbar "
        "scrolling only for HTML/text or mixed content that overflows the block; a pure image block "
        "(image_path) never scrolls and auto-resizes the picture to fit the block; `scroll='always'` "
        "keeps a vertical scrollbar for HTML content even when short; `scroll='never'` disables "
        "scrolling. The title strip is optional: `header=true` (default) shows «Текст»/«Картинка» and "
        "`header=false` hides it so content uses the full block height. Minimum block size is 80×80 px. "
        "`list`/`get` report `header`, `scroll_mode` and `scrollable`. "
        "Coordinates and sizes are in real screen pixels (matching screenshot/mouse tools)."
    )
    parameters = {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": ["show", "update", "hide", "list", "get", "clear"],
                "description": "Operation (default 'show').",
            },
            "kind": {
                "type": "string",
                "enum": ["text", "image"],
                "description": "Block kind: 'text' = «текст», 'image' = «картинка».",
            },
            "id": {
                "type": "string",
                "description": "Block id returned by a previous 'show' (required for update/get, optional for hide/clear).",
            },
            "title": {
                "type": "string",
                "description": "Optional short header suffix shown after «Текст»/«Картинка».",
            },
            "html": {
                "type": "string",
                "description": "HTML content for the block (inline font/color styles are supported).",
            },
            "text": {
                "type": "string",
                "description": "Plain text content (escaped automatically, newlines become <br>).",
            },
            "image_path": {
                "type": "string",
                "description": "Local image file to display (recommended for kind='image').",
            },
            "x": {"type": "integer", "description": "Left edge in screen pixels."},
            "y": {"type": "integer", "description": "Top edge in screen pixels."},
            "width": {"type": "integer", "description": "Block width in screen pixels."},
            "height": {"type": "integer", "description": "Block height in screen pixels."},
            "background": {
                "type": "string",
                "description": "CSS background color, e.g. '#11161f' or '#ffffff' (default dark translucent).",
            },
            "opacity": {
                "type": "number",
                "description": "Block opacity 0.2–1.0 (default 0.94).",
            },
            "scroll": {
                "type": "string",
                "enum": ["auto", "always", "never"],
                "description": "Scrolling: auto (default; vertical scrollbar only when HTML/text content overflows; pure image blocks never scroll and scale with the block), always, or never.",
            },
            "header": {
                "type": "boolean",
                "description": "Show the title strip «Текст»/«Картинка» (default true); false hides it and gives content the full block height.",
            },
        },
        "required": ["action"],
    }

    def __init__(self, options: dict[str, Any] | None = None):
        super().__init__(options)
        self._overlay = self.options.get("_overlay") or self.options.get("_manager")

    def run(self, action: str = "show", **kwargs: Any) -> ToolResult:
        overlay = self._overlay
        if overlay is None:
            return ToolResult(
                text=(
                    "Overlay blocks are only available while the MyDive desktop app is running "
                    "(no overlay controller is attached in this mode)."
                ),
                is_error=True,
            )
        op = str(action or "show").strip().lower()
        block_id = kwargs.get("id")
        if block_id is None:
            block_id = kwargs.get("block_id")
        kind = kwargs.get("kind")
        if kind is not None and str(kind).strip():
            kind = normalize_kind(kind)
        if op == "show":
            args: dict[str, Any] = {"block_id": block_id, "kind": kind}
            for key in (
                "title",
                "html",
                "text",
                "image_path",
                "x",
                "y",
                "width",
                "height",
                "background",
                "opacity",
                "scroll",
                "header",
            ):
                if key in kwargs and kwargs[key] is not None:
                    args[key] = kwargs[key]
            info = overlay.show(**args)
            info = {key: value for key, value in info.items() if key != "html"}
            return ToolResult(text=json.dumps(info, ensure_ascii=False))
        if op == "update":
            args = {"block_id": block_id}
            for key in (
                "kind",
                "title",
                "html",
                "text",
                "image_path",
                "x",
                "y",
                "width",
                "height",
                "background",
                "opacity",
                "scroll",
                "header",
            ):
                if key in kwargs and kwargs[key] is not None:
                    args[key] = kwargs[key]
            if kind is not None:
                args["kind"] = kind
            info = overlay.update(**args)
            info = {key: value for key, value in info.items() if key != "html"}
            return ToolResult(text=json.dumps(info, ensure_ascii=False))
        if op == "hide":
            result = overlay.hide(block_id=block_id, kind=kind)
            return ToolResult(text=json.dumps(result, ensure_ascii=False))
        if op == "clear":
            result = overlay.clear(block_id=block_id, kind=kind)
            return ToolResult(text=json.dumps(result, ensure_ascii=False))
        if op == "list":
            blocks = overlay.list_blocks(kind=kind)
            return ToolResult(text=json.dumps(blocks, ensure_ascii=False, indent=2))
        if op == "get":
            info = overlay.get(block_id=block_id)
            return ToolResult(text=json.dumps(info, ensure_ascii=False, indent=2))
        raise ValueError(f"Unsupported overlay action: {action}")
