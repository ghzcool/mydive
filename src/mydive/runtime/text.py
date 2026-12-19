"""Text-mode runtime: one-shot commands and interactive REPL."""

from __future__ import annotations

import sys
from typing import Any

from ..agent import MAIN_SESSION_MAX_ACTIONS
from ..app import build_agent
from ..config import Config
from ..llm.base import ToolCall
from ..tools.base import ToolResult


def _brief(value: Any, limit: int = 160) -> str:
    text = repr(value)
    return text if len(text) <= limit else text[:limit] + "..."


def console_events(verbose: bool = True):
    def on_tool_call(call: ToolCall) -> None:
        if verbose:
            print(f"  [tool] {call.name} {_brief(call.arguments)}", file=sys.stderr)

    def on_tool_result(call: ToolCall, result: ToolResult) -> None:
        if verbose:
            first = result.text.replace("\n", " | ")[:200]
            tag = "error" if result.is_error else "ok"
            print(f"  [{tag}] {first}", file=sys.stderr)

    return on_tool_call, on_tool_result


def console_confirm(reason: str) -> bool:
    try:
        answer = input(f"Confirm dangerous action ({reason})? [y/N]: ")
    except (EOFError, KeyboardInterrupt):
        return False
    return answer.strip().lower() in {"y", "yes", "да", "д"}


def console_notify(text: str) -> None:
    print(f"\n[notification] {text}", flush=True)


def console_ask(question: str) -> str:
    try:
        return input(f"\n[вопрос] {question} ").strip()
    except (EOFError, KeyboardInterrupt):
        return ""


def console_announce(text: str) -> None:
    print(f"\n[say] {text}", flush=True)


def run_ask(cfg: Config, text: str) -> str:
    on_call, on_result = console_events()
    agent = build_agent(
        cfg,
        confirm=console_confirm,
        ask_user=console_ask,
        announce=console_announce,
        on_tool_call=on_call,
        on_tool_result=on_result,
        notify=console_notify,
        max_actions_per_run=MAIN_SESSION_MAX_ACTIONS,
    )
    return agent.run(text)


def run_chat(cfg: Config) -> int:
    on_call, on_result = console_events()
    agent = build_agent(
        cfg,
        confirm=console_confirm,
        ask_user=console_ask,
        announce=console_announce,
        on_tool_call=on_call,
        on_tool_result=on_result,
        notify=console_notify,
        max_actions_per_run=MAIN_SESSION_MAX_ACTIONS,
    )
    print("MyDive text chat. Type a command, or 'exit' / Ctrl+C to quit.")
    while True:
        try:
            line = input("you> ")
        except (EOFError, KeyboardInterrupt):
            print()
            return 0
        text = line.strip()
        if not text:
            continue
        if text.lower() in {"exit", "quit", "выход"}:
            return 0
        try:
            answer = agent.run(text)
        except Exception as exc:  # noqa: BLE001 - keep REPL alive on provider errors
            print(f"error: {type(exc).__name__}: {exc}")
            continue
        print(f"mydive> {answer}")
