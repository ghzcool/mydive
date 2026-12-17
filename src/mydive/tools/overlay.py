"""Agent tool for the on-screen overlay blocks (text, image, video, website)."""

from __future__ import annotations

import json
from typing import Any

from ..desktop.overlay import normalize_kind
from .base import Tool, ToolResult


class OverlayTool(Tool):
    name = "overlay"
    description = (
        "Show, update, hide, scroll, control or inspect on-screen overlay blocks on the user's screen. "
        "Kinds: kind='text' — «Текст» (tips, hints, numbered choice lists, explanations, any HTML text); "
        "kind='image' — «Картинка» (a picture frame); kind='video' — «Видео» (a video player for local "
        "files or network URLs with play/pause/seek/volume/fullscreen and a fading progress bar plus white "
        "action icon at bottom center); kind='web' — «Сайт» (an embedded browser page controlled by the "
        "agent). Blocks are frameless always-on-top windows; the user can drag and resize them manually, "
        "and the agent can read the current physical screen coordinates/size with action='list' or 'get' "
        "and reposition/resize them via x/y/width/height. Multiple blocks coexist and are updated "
        "independently by id. Omit id on action='show' to create a new block (returns id like 'text-1', "
        "'image-1', 'video-1' or 'web-1'); pass an existing id to update content/geometry. "
        "Groups (visually invisible metadata): pass group='игры' on show/update to assign a block to a "
        "group; action='show_group' / 'hide_group' / 'clear' with group hides/shows/removes all blocks "
        "of that group (e.g. «скрой игровые блоки»); action='list_groups' lists groups and counts; "
        "list accepts group filter. Block state (content, geometry, group, visibility) is saved "
        "automatically and restored when the app starts again. "
        "Scrolling: `scroll='auto'` (default) shows a vertical scrollbar for overflowing HTML/text "
        "content; `scroll='never'` disables it; `scroll='always'` keeps it. The agent can scroll text "
        "blocks programmatically with action='scroll' (id + direction up/down/page_up/page_down/top/"
        "bottom, amount in px, or position px, or percent 0-100). Pure image blocks never scroll. "
        "Block title strip is optional: `header=true` (default) shows title, `header=false` hides it. "
        "Minimum block size is 80x80 px. "
        "Video blocks: create with kind='video', video_path=<local file or http(s)/rtsp URL>; options "
        "autoplay (default true), loop, volume 0-100, muted. Control playback with action='video', "
        "id=..., video_action='play'|'pause'|'toggle'|'stop'|'seek'|'seek_by'|'volume'|'mute'|'unmute'|"
        "'fullscreen'|'status'; use position/seconds (or percent) for seek, delta/seconds for seek_by, "
        "volume 0-100, mute=true/false, fullscreen=true/false. 'status' (or just asking how much is "
        "left) returns position, duration, remaining, remaining_text, progress, volume, playing, "
        "fullscreen. Actions briefly show a white fading icon at bottom center and a fading progress "
        "bar with the time remaining. "
        "Website blocks: create with kind='web', url=<http(s) URL, domain, or local HTML file>. Control "
        "with action='web', id=..., web_action='navigate' (url), 'back', 'forward', 'reload', 'stop', "
        "'zoom' (zoom), 'zoom_in', 'zoom_out', 'reset_zoom', 'run_js' (script — returns js_result), "
        "'click' (selector), 'fill' (selector + text/value), 'scroll' (direction/amount/position/"
        "percent) or 'status'. The ai can build interactive local pages via the webui tool and display "
        "them here with their URL. "
        "Coordinates and sizes are real screen pixels (matching screenshot/mouse tools)."
    )
    parameters = {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": [
                    "show",
                    "update",
                    "hide",
                    "show_group",
                    "hide_group",
                    "clear",
                    "list",
                    "get",
                    "list_groups",
                    "scroll",
                    "video",
                    "web",
                ],
                "description": "Operation (default 'show').",
            },
            "kind": {
                "type": "string",
                "enum": ["text", "image", "video", "web"],
                "description": "Block kind: 'text' = «Текст», 'image' = «Картинка», 'video' = «Видео», 'web' = «Сайт».",
            },
            "id": {
                "type": "string",
                "description": "Block id returned by 'show' (required for update/get/scroll/video/web; optional for hide/clear).",
            },
            "group": {
                "type": "string",
                "description": "Optional group name (invisible metadata). Assign on show/update; filter/operate with show_group, hide_group, clear, list.",
            },
            "title": {
                "type": "string",
                "description": "Optional short header suffix shown after the kind title.",
            },
            "html": {
                "type": "string",
                "description": "HTML content for a text block (inline font/color styles are supported).",
            },
            "text": {
                "type": "string",
                "description": "Plain text content (escaped automatically, newlines become <br>) or text value for web fill.",
            },
            "image_path": {
                "type": "string",
                "description": "Local image file to display for kind='image'.",
            },
            "video_path": {
                "type": "string",
                "description": "Video source for kind='video': local video file path or http(s)/rtsp URL.",
            },
            "url": {
                "type": "string",
                "description": "Website URL/domain/local HTML file for kind='web' or web_action='navigate'.",
            },
            "autoplay": {
                "type": "boolean",
                "description": "For video blocks: start playing automatically (default true).",
            },
            "loop": {
                "type": "boolean",
                "description": "For video blocks: loop playback.",
            },
            "volume": {
                "type": "integer",
                "description": "For video blocks / volume action: volume 0-100.",
            },
            "muted": {
                "type": "boolean",
                "description": "For video show/update: start muted.",
            },
            "mute": {
                "type": "boolean",
                "description": "For video_action='mute'/'unmute': target muted state (omitted = toggle).",
            },
            "fullscreen": {
                "type": "boolean",
                "description": "For video_action='fullscreen': true enter, false exit, omitted = toggle.",
            },
            "position": {
                "type": "number",
                "description": "Seek target in seconds for video seek, or absolute pixel position for block/web scroll.",
            },
            "seconds": {
                "type": "number",
                "description": "Seek target/offset in seconds for video seek/seek_by.",
            },
            "delta": {
                "type": "number",
                "description": "Relative seek offset in seconds for video seek_by.",
            },
            "percent": {
                "type": "number",
                "description": "Percent 0-100 for video seek/seek_by or block/web scroll.",
            },
            "zoom": {
                "type": "number",
                "description": "Website zoom factor 0.25-3.0 for kind='web' show/update or web_action='zoom'.",
            },
            "video_action": {
                "type": "string",
                "enum": [
                    "play",
                    "pause",
                    "toggle",
                    "stop",
                    "seek",
                    "seek_to",
                    "seek_by",
                    "seek_relative",
                    "volume",
                    "mute",
                    "unmute",
                    "fullscreen",
                    "status",
                ],
                "description": "Playback operation for action='video'.",
            },
            "web_action": {
                "type": "string",
                "enum": [
                    "navigate",
                    "back",
                    "forward",
                    "reload",
                    "stop",
                    "zoom",
                    "zoom_in",
                    "zoom_out",
                    "reset_zoom",
                    "run_js",
                    "click",
                    "fill",
                    "scroll",
                    "status",
                ],
                "description": "Operation for action='web'.",
            },
            "direction": {
                "type": "string",
                "enum": ["up", "down", "page_up", "page_down", "top", "bottom"],
                "description": "Scroll direction for action='scroll'.",
            },
            "amount": {
                "type": "number",
                "description": "Scroll step in pixels (default ~70% of viewport height).",
            },
            "selector": {
                "type": "string",
                "description": "CSS selector for web_action='click' or 'fill'.",
            },
            "script": {
                "type": "string",
                "description": "JavaScript code for web_action='run_js'; the result is returned as js_result.",
            },
            "x": {"type": "integer", "description": "Left edge in screen pixels."},
            "y": {"type": "integer", "description": "Top edge in screen pixels."},
            "width": {"type": "integer", "description": "Block width in screen pixels."},
            "height": {"type": "integer", "description": "Block height in screen pixels."},
            "background": {
                "type": "string",
                "description": "CSS background color, e.g. '#11161f' or '#ffffff'.",
            },
            "opacity": {
                "type": "number",
                "description": "Block opacity 0.2-1.0 (default 0.94).",
            },
            "scroll": {
                "type": "string",
                "enum": ["auto", "always", "never"],
                "description": "Scrollbar mode for content blocks: auto (default), always, never.",
            },
            "header": {
                "type": "boolean",
                "description": "Show the title strip (default true); false gives content the full block height.",
            },
            "border": {
                "type": "boolean",
                "description": "Show the colored frame/border around the block (default true); false gives edge-to-edge content (useful for borderless/fullscreen video).",
            },
        },
        "required": ["action"],
    }

    def __init__(self, options: dict[str, Any] | None = None):
        super().__init__(options)
        self._overlay = self.options.get("_overlay") or self.options.get("_manager")

    @staticmethod
    def _json(info: dict[str, Any], *, include_html: bool = False) -> str:
        data = dict(info)
        if not include_html:
            data.pop("html", None)
        return json.dumps(data, ensure_ascii=False)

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
        if op in {"show", "update"}:
            args: dict[str, Any] = {"block_id": block_id, "kind": kind}
            if op == "update":
                args["require_existing"] = True
            for key in (
                "title",
                "html",
                "text",
                "image_path",
                "video_path",
                "url",
                "group",
                "x",
                "y",
                "width",
                "height",
                "background",
                "opacity",
                "scroll",
                "header",
                "border",
                "autoplay",
                "loop",
                "volume",
                "muted",
                "position",
                "zoom",
            ):
                if key in kwargs and kwargs[key] is not None:
                    args[key] = kwargs[key]
            info = overlay.show(**args)
            return ToolResult(text=self._json(info))
        if op in {"show_group", "hide_group"}:
            group = kwargs.get("group")
            if group is None:
                raise ValueError("group is required for show_group/hide_group")
            if op == "show_group":
                result = overlay.show_group(group=group)
            else:
                result = overlay.hide_group(group=group)
            return ToolResult(text=json.dumps(result, ensure_ascii=False))
        if op == "hide":
            result = overlay.hide(block_id=block_id, kind=kind, group=kwargs.get("group"))
            return ToolResult(text=json.dumps(result, ensure_ascii=False))
        if op == "clear":
            result = overlay.clear(block_id=block_id, kind=kind, group=kwargs.get("group"))
            return ToolResult(text=json.dumps(result, ensure_ascii=False))
        if op == "list":
            blocks = overlay.list_blocks(kind=kind, group=kwargs.get("group"))
            return ToolResult(text=json.dumps(blocks, ensure_ascii=False, indent=2))
        if op == "get":
            info = overlay.get(block_id=block_id)
            return ToolResult(text=json.dumps(info, ensure_ascii=False, indent=2))
        if op == "list_groups":
            groups = overlay.list_groups()
            return ToolResult(text=json.dumps(groups, ensure_ascii=False, indent=2))
        if op == "scroll":
            info = overlay.scroll(
                block_id=block_id,
                direction=kwargs.get("direction", "down"),
                amount=kwargs.get("amount"),
                position=kwargs.get("position"),
                percent=kwargs.get("percent"),
            )
            return ToolResult(text=self._json(info, include_html=False))
        if op == "video":
            video_action = str(kwargs.get("video_action") or "status").strip().lower()
            extra: dict[str, Any] = {}
            for key in ("volume", "position", "seconds", "delta", "percent", "mute", "fullscreen"):
                if key in kwargs and kwargs[key] is not None:
                    if key == "mute":
                        extra["mute"] = kwargs[key]
                    else:
                        extra[key] = kwargs[key]
            info = overlay.video_control(block_id=block_id, video_action=video_action, **extra)
            return ToolResult(text=self._json(info, include_html=False))
        if op == "web":
            web_action = str(kwargs.get("web_action") or "status").strip().lower()
            extra = {}
            for key in ("url", "zoom", "script", "selector", "direction", "amount", "position", "percent"):
                if key in kwargs and kwargs[key] is not None:
                    extra[key] = kwargs[key]
            if "text" in kwargs and kwargs["text"] is not None and web_action == "fill":
                extra["text"] = kwargs["text"]
            info = overlay.web_control(block_id=block_id, web_action=web_action, **extra)
            return ToolResult(text=self._json(info, include_html=False))
        raise ValueError(f"Unsupported overlay action: {action}")
