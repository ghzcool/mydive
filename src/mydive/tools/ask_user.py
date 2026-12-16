"""Agent tool to ask the user a clarifying question and continue even without an answer."""

from __future__ import annotations

from typing import Any, Callable

from .base import Tool, ToolResult


class AskUserTool(Tool):
    name = "ask_user"
    description = (
        "Ask the user a short clarifying question when something is genuinely unclear and guessing could "
        "cause wrong or destructive actions. The question is spoken/asked and the tool waits for the answer "
        "with a timeout. If the user does not answer in time, it returns a note telling you to continue with "
        "the most reasonable assumption instead of waiting forever. Do not use for trivial questions."
    )
    parameters = {
        "type": "object",
        "properties": {
            "question": {
                "type": "string",
                "description": "Short question to ask the user (in the user's language).",
            }
        },
        "required": ["question"],
    }

    def __init__(self, options: dict[str, Any] | None = None):
        super().__init__(options)
        ask = self.options.get("_ask")
        self._ask: Callable[[str], str] | None = ask if callable(ask) else None

    def run(self, question: str) -> ToolResult:
        text = " ".join(str(question or "").split()).strip()
        if not text:
            raise ValueError("question must not be empty")
        answer = ""
        if self._ask is not None:
            try:
                answer = str(self._ask(text) or "").strip()
            except Exception as exc:  # noqa: BLE001 - asking must never break the task
                return ToolResult(
                    text=(
                        f"Could not ask the user ({type(exc).__name__}: {exc}). "
                        "Continue with the most reasonable assumption."
                    )
                )
        if answer:
            return ToolResult(text=f"User answered: {answer}")
        return ToolResult(
            text=(
                "The user did not answer (timeout or no interactive user). "
                "Continue the task now using the most reasonable assumption; do not wait for an answer."
            )
        )
