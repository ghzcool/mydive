"""Approximate token accounting for session context fill and compaction."""

from __future__ import annotations

import json
from typing import Any

CHARS_PER_TOKEN = 2.5
IMAGE_TOKENS = 800
MESSAGE_OVERHEAD_TOKENS = 4


def estimate_text_tokens(text: str | None) -> int:
    if not text:
        return 0
    return max(1, int(len(str(text)) / CHARS_PER_TOKEN) + 1)


def estimate_content_tokens(content: Any) -> int:
    if content is None:
        return 0
    if isinstance(content, str):
        return estimate_text_tokens(content)
    if isinstance(content, list):
        total = 0
        for part in content:
            if isinstance(part, str):
                total += estimate_text_tokens(part)
            elif isinstance(part, dict):
                ptype = part.get("type")
                if ptype == "text" or "text" in part and ptype is None:
                    total += estimate_text_tokens(str(part.get("text", "")))
                elif ptype in {"image_url", "image", "input_image"}:
                    total += IMAGE_TOKENS
                else:
                    total += estimate_text_tokens(json.dumps(part, ensure_ascii=False))
        return total
    return estimate_text_tokens(str(content))


def estimate_message_tokens(message: dict[str, Any]) -> int:
    total = MESSAGE_OVERHEAD_TOKENS + estimate_content_tokens(message.get("content"))
    for call in message.get("tool_calls") or []:
        fn = call.get("function") if isinstance(call, dict) else None
        if isinstance(fn, dict):
            total += estimate_text_tokens(str(fn.get("name", "")))
            total += estimate_text_tokens(str(fn.get("arguments", "")))
        else:
            total += estimate_text_tokens(json.dumps(call, ensure_ascii=False))
    if message.get("role") == "tool":
        total += 2
    return total


def estimate_messages_tokens(messages: list[dict[str, Any]]) -> int:
    return sum(estimate_message_tokens(m) for m in messages)


def estimate_tools_tokens(tools: list[dict[str, Any]] | None) -> int:
    if not tools:
        return 0
    return estimate_text_tokens(json.dumps(tools, ensure_ascii=False))


def estimate_context_tokens(messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None) -> int:
    return estimate_messages_tokens(messages) + estimate_tools_tokens(tools)


def render_message_for_summary(message: dict[str, Any]) -> str:
    role = str(message.get("role", "?"))
    content = message.get("content")
    if isinstance(content, list):
        parts: list[str] = []
        for part in content:
            if isinstance(part, dict):
                if part.get("type") == "text":
                    parts.append(str(part.get("text", "")))
                elif part.get("type") in {"image_url", "image", "input_image"}:
                    parts.append("[screenshot/image]")
            elif isinstance(part, str):
                parts.append(part)
        text = " ".join(parts)
    else:
        text = str(content or "")
    lines = [f"{role}: {text.strip()}"] if text.strip() else [f"{role}:"]
    for call in message.get("tool_calls") or []:
        fn = call.get("function") if isinstance(call, dict) else None
        if isinstance(fn, dict):
            lines.append(f"  -> tool_call {fn.get('name')}({str(fn.get('arguments', ''))[:500]})")
    return "\n".join(lines)
