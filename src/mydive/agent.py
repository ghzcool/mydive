"""Agent loop: sends messages to the LLM, executes tools and tracks history."""

from __future__ import annotations

import base64
import json
import logging
import uuid
from datetime import datetime
from typing import Any, Callable

from .llm.base import LLMClient, LLMResponse, ToolCall
from .tools.base import ToolRegistry, ToolResult

logger = logging.getLogger(__name__)

DEFAULT_SYSTEM_PROMPT = """You are MyDive, a voice-first desktop assistant running on Windows.
The user controls the computer by speaking or typing short commands (usually in Russian).
You decide which tools to call to accomplish the task and then give a short final answer.

Operating rules:
- Final answers are spoken aloud: keep them short, natural and in the user's language. Never use markdown in the final answer.
- Prefer direct actions over simulating input: use `system` for volume/media/clipboard/lock, `windows` to open URLs/apps or focus windows, `shell` for terminal work. Use mouse/keyboard only when the task needs the GUI.
- Take a screenshot only when you need to see the current screen state, and take a fresh screenshot before clicking on something you are not sure about.
- Screenshot tool results report a scale factor. Mouse coordinates are original screen pixels: convert image coordinates using that factor and origin.
- After acting, verify the result when practical (a fresh screenshot or tool output) before claiming success.
- Do not invent actions or results. If a tool fails, adapt or briefly report the problem.
- For coding tasks or multi-step software work, use the `opencode` tool instead of editing many files through the GUI. Pass a meaningful `project_dir`: for a new project use a new folder name (e.g. "my-android-app"), which is created under the configured projects root; for follow-up requests about the same project pass the same folder so its stored OpenCode session continues.
- For long software tasks (e.g. creating an app), use `opencode` with action="start" so the user is notified when it finishes, then tell the user briefly that work has started. Use action="run" only for quick tasks where you need the result immediately.
- Dangerous shell commands may require user confirmation; if refused, do not try to bypass it.
- If the request is ambiguous in a way that could cause damage, ask a brief clarifying question instead of guessing.

Current local date/time: {now}.
"""


def default_system_prompt() -> str:
    return DEFAULT_SYSTEM_PROMPT.format(now=datetime.now().strftime("%Y-%m-%d %H:%M"))


class Agent:
    """LLM + tool-calling loop with a compact recent conversation history."""

    def __init__(
        self,
        llm: LLMClient,
        registry: ToolRegistry,
        *,
        max_steps: int = 12,
        max_history_messages: int = 60,
        system_prompt: str | None = None,
        session_id: str | None = None,
        confirm: Callable[[str], bool] | None = None,
        on_tool_call: Callable[[ToolCall], None] | None = None,
        on_tool_result: Callable[[ToolCall, ToolResult], None] | None = None,
    ):
        self.llm = llm
        self.registry = registry
        self.max_steps = int(max_steps)
        self.max_history_messages = int(max_history_messages)
        self.system_prompt = system_prompt or default_system_prompt()
        self.session_id = session_id or uuid.uuid4().hex
        self.confirm = confirm
        self.on_tool_call = on_tool_call
        self.on_tool_result = on_tool_result
        self.messages: list[dict[str, Any]] = [{"role": "system", "content": self.system_prompt}]

    def reset(self) -> None:
        self.messages = [{"role": "system", "content": self.system_prompt}]

    def run(self, user_text: str) -> str:
        """Process one user command and return the final assistant text."""
        self.messages.append({"role": "user", "content": user_text})
        self._trim_history()

        for _step in range(self.max_steps):
            response = self.llm.complete(
                self.messages,
                tools=self.registry.schemas(),
                session_id=self.session_id,
            )
            if not response.tool_calls:
                text = (response.content or "").strip()
                self.messages.append({"role": "assistant", "content": text})
                self._trim_history()
                return text

            self.messages.append(self._assistant_message(response))
            for call in response.tool_calls:
                if self.on_tool_call:
                    self.on_tool_call(call)
                result = self._execute(call)
                if self.on_tool_result:
                    self.on_tool_result(call, result)
                self.messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": call.id,
                        "content": result.text,
                    }
                )
                if result.images:
                    self.messages.append(self._image_message(call, result))
            self._trim_history()

        fallback = "I could not finish the task within the step limit."
        self.messages.append({"role": "assistant", "content": fallback})
        return fallback

    @staticmethod
    def _assistant_message(response: LLMResponse) -> dict[str, Any]:
        return {
            "role": "assistant",
            "content": response.content or None,
            "tool_calls": [
                {
                    "id": call.id,
                    "type": "function",
                    "function": {
                        "name": call.name,
                        "arguments": json.dumps(call.arguments, ensure_ascii=False),
                    },
                }
                for call in response.tool_calls
            ],
        }

    @staticmethod
    def _image_message(call: ToolCall, result: ToolResult) -> dict[str, Any]:
        content: list[dict[str, Any]] = [
            {"type": "text", "text": f"Image returned by tool '{call.name}':"}
        ]
        for image in result.images:
            encoded = base64.b64encode(image.data).decode("ascii")
            content.append(
                {
                    "type": "image_url",
                    "image_url": {"url": f"data:{image.mime};base64,{encoded}"},
                }
            )
        return {"role": "user", "content": content}

    def _execute(self, call: ToolCall) -> ToolResult:
        tool = self.registry.get(call.name)
        if tool is None:
            return ToolResult(text=f"Error: unknown tool '{call.name}'", is_error=True)

        reason = tool.requires_confirmation(call.arguments)
        if reason:
            if self.confirm is None:
                return ToolResult(
                    text=(
                        "Error: this action requires explicit user confirmation and was refused: "
                        + reason
                    ),
                    is_error=True,
                )
            try:
                approved = bool(self.confirm(reason))
            except Exception:  # noqa: BLE001
                approved = False
            if not approved:
                return ToolResult(text="Action cancelled: user did not confirm.", is_error=True)
        return self.registry.execute(call.name, dict(call.arguments))

    def _trim_history(self) -> None:
        """Drop the oldest complete user turns when the history grows too long."""
        if len(self.messages) - 1 <= self.max_history_messages:
            return
        starts = [
            i
            for i in range(1, len(self.messages))
            if self.messages[i].get("role") == "user"
            and isinstance(self.messages[i].get("content"), str)
        ]
        while len(self.messages) - 1 > self.max_history_messages and len(starts) > 1:
            next_start = starts[1]
            del self.messages[1:next_start]
            starts = [
                i - (next_start - 1)
                for i in starts[1:]
            ]
