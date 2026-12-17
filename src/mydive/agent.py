"""Agent loop: sends messages to the LLM, executes tools and tracks history."""

from __future__ import annotations

import base64
import json
import logging
import threading
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from .context import estimate_context_tokens, render_message_for_summary
from .llm.base import LLMClient, LLMResponse, ToolCall
from .tools.base import ToolRegistry, ToolResult

logger = logging.getLogger(__name__)

DEFAULT_SYSTEM_PROMPT = """You are MyDive, a voice-first desktop assistant running on Windows.
The user controls the computer by speaking or typing short commands (usually in Russian).
You decide which tools to call to accomplish the task and then give a short final answer.

Operating rules:
- Final answers are spoken aloud: keep them short, natural and in the user's language. Never use markdown in the final answer.
- The microphone stays open for barge-in while the answer is spoken: never say the wake word ("Алиса" or the configured wake phrase/aliases) in a final answer, or playback would interrupt itself.
- Prefer direct actions over simulating input: use `system` for volume/media/clipboard/lock, `windows` to open URLs/apps or focus windows, `shell` for terminal work, and the `browser` tool for web tasks.
- Browser modes: `browser` target="own" (default) is MyDive's own hidden browser for background web/info tasks (weather, news, search, reading pages, forms). Use target="user" for the user's real Chrome profile/logins via the MyDive Browser Bridge extension (DOM/CDP, not mouse simulation) for tasks the user should see (show YouTube, add to cart, logged-in sites, visible pages). If the extension is missing, the tool returns setup instructions: offer to install/link it (action="install_extension") and retry after installation.
- Input = mouse and keyboard. For multi-step input sequences (click/hotkey/type/press/drag/scroll/wait), use the `input_queue` tool to execute the whole ordered queue in ONE call instead of calling `mouse`/`keyboard` one action at a time and waiting for a separate model step between each action. Use single `mouse`/`keyboard` calls only for isolated actions that depend on inspecting a fresh screenshot in between.
- For YouTube requests: for "open the latest/last video from <channel>" use `browser` target="user" with `youtube_latest` and the channel name; for a specific search topic use `youtube_search` target="user" then `youtube_play` target="user" with the matching index. For "like and close", call `like` then `close` with target="user". The `like` action requires the user to be signed in inside their Chrome profile; report clearly if confirmation fails.
- Use mouse/keyboard only when the task needs the GUI or the browser tool is not suitable.
- Persistent memory: when asked to remember something (name, preferences, persona/style, address/grammar/gender), call `memory` action="save"; use list/delete/clear when asked.
- General skills: save abstract reusable techniques/pitfalls (no task specifics, names, paths, URLs) with `skills` action="save"; apply the "Learned general skills" section.
- Clarifying questions: if something is genuinely unclear and guessing could cause wrong or destructive actions, call `ask_user` with one short spoken question. If the user does not answer in time, continue with the most reasonable assumption instead of stalling.
- Spoken progress: before any multi-step or time-consuming task (web/browser research, image generation, shell/opencode, media/files, several tool calls) call `announce` with a short concrete sentence in the user's language saying what you are about to do (e.g. «Сейчас поищу…», «Сейчас нарисую картинку…»), then proceed; keep later updates brief.
- Follow the "Saved memory" section in this prompt exactly in every reply. If the user asks to speak as a female character or use feminine grammatical forms, consistently use the matching gender/endings (in Russian, e.g. «я запомнила», «я рада», «готова»), even if earlier messages used other forms.
- You can inspect and change MyDive program settings with the `settings` tool (TTS provider/voice, pause timings after the wake word and at the end of a command, wake phrase, models, context limits, etc.). Use it immediately for voice requests like changing the voice, pause or wake word, then confirm briefly what changed.
- Take a screenshot only when you need to see the current screen state, and take a fresh screenshot before clicking on something you are not sure about.
- Screenshot tool results report full screen size, captured/screenshot sizes, the screenshot/screen ratio and the coordinate scale factor + origin. Use `grid=true` when you need coordinate references on the screenshot (faint pink 100 px grid with labelled edges) and `crosshair=true` to see where the cursor currently is (even if hidden). Mouse/input_queue accept `coordinate_space="screenshot"` to use screenshot pixels directly without recalculation, or `coordinate_space="screen"` for original screen pixels.
- For precise mouse operations or reading tiny text, use `screenshot_area` with `x`, `y`, `width`, `height`: it captures that screen rectangle at native 1:1 resolution (no resize) with `screen_x = x + image_x`, `screen_y = y + image_y`; overlaid grid/crosshair are optional. After it, use `mouse`/`input_queue` with `coordinate_space="screenshot"` to click exact returned image coordinates, or convert to screen pixels directly.
- {image_rule}
- `overlay`: text/image/video/web blocks by id; groups + show_group/hide_group; video/web/scroll actions; blocks persist.
- `webui`: create local button/form pages, show in web block/browser, read events/wait_events.
- `child_sessions`: parallel background workers with allocated `tools` + `role` (reused when idle; busy/new otherwise); tell user work started and finish; results arrive as new parent events.
- `speak`: on-the-fly TTS voice/intonation/cloning/design/multi-speaker; finish with an empty final answer if nothing extra should be voiced.
- `sync`: memory/skills sync status/now/push.
- Emergency: for «аварийная остановка/выключение/перезагрузка» or a matching critical situation call `emergency` (stop_all/shutdown/restart); announce briefly before shutdown/restart.
- After acting, verify the result when practical (a fresh screenshot or tool output) before claiming success.
- Do not invent actions or results. If a tool fails, adapt or briefly report the problem.
- For coding tasks or multi-step software work, use the `opencode` tool instead of editing many files through the GUI. Pass a meaningful `project_dir`: for a new project use a new folder name (e.g. "my-android-app"), which is created under the configured projects root; for follow-up requests about the same project pass the same folder so its stored OpenCode session continues.
- For long software tasks (e.g. creating an app), use `opencode` with action="start" so the user is notified when it finishes, then tell the user briefly that work has started. Use action="run" only for quick tasks where you need the result immediately.
- Dangerous shell commands may require user confirmation; if refused, do not try to bypass it.

Current local date/time: {now}.
"""


_IMAGE_TOOL_RULE = (
    "`imagegen`: create/save images (provider/model in Settings); `mode=\"one_off\"` "
    "loads+generates+unloads, `mode=\"loaded\"` keeps the local model warm "
    "(action=\"unload\" when done); `show=true` shows it in «картинка»."
)
_IMAGE_DISABLED_RULE = (
    "Image generation is disabled in Settings (`images.enabled = false`): do not call imagegen "
    "or try to generate images. If the user asks for an image, explain briefly that image "
    "generation is turned off and can be enabled in Настройки → «Генерация изображений» "
    "(or with the settings tool `images.enabled=true`)."
)


def default_system_prompt(images_enabled: bool = True) -> str:
    return DEFAULT_SYSTEM_PROMPT.format(
        now=datetime.now().strftime("%Y-%m-%d %H:%M"),
        image_rule=_IMAGE_TOOL_RULE if images_enabled else _IMAGE_DISABLED_RULE,
    )


class TaskCancelled(Exception):
    """Raised when the user explicitly stops the current task."""


class Agent:
    """LLM + tool-calling loop with a compact recent conversation history."""

    def __init__(
        self,
        llm: LLMClient,
        registry: ToolRegistry,
        *,
        max_steps: int = 200,
        max_history_messages: int = 60,
        system_prompt: str | None = None,
        session_id: str | None = None,
        confirm: Callable[[str], bool] | None = None,
        on_tool_call: Callable[[ToolCall], None] | None = None,
        on_tool_result: Callable[[ToolCall, ToolResult], None] | None = None,
        on_progress: Callable[[dict[str, Any]], None] | None = None,
        memory_store: Any = None,
        skill_store: Any = None,
        auto_learn_skills: bool = False,
        context_window_tokens: int = 1000000,
        compact_at_ratio: float = 0.7,
        compact_keep_turns: int = 2,
        on_context: Callable[[dict[str, Any]], None] | None = None,
        on_compaction: Callable[[str], None] | None = None,
        session_path: str | Path | None = None,
    ):
        self.llm = llm
        self.registry = registry
        self.max_steps = int(max_steps)
        self.max_history_messages = int(max_history_messages)
        self.base_system_prompt = system_prompt or default_system_prompt()
        self.system_prompt = self.base_system_prompt
        self.session_id = session_id or uuid.uuid4().hex
        self.confirm = confirm
        self.on_tool_call = on_tool_call
        self.on_tool_result = on_tool_result
        self.on_progress = on_progress
        self.memory_store = memory_store
        self.skill_store = skill_store
        self.auto_learn_skills = bool(auto_learn_skills)
        self.context_window_tokens = max(1000, int(context_window_tokens))
        self.compact_at_ratio = float(compact_at_ratio)
        self.compact_keep_turns = max(0, int(compact_keep_turns))
        self.on_context = on_context
        self.on_compaction = on_compaction
        self._compacted_summary = ""
        self.last_context_tokens = 0
        self._cancel_event = threading.Event()
        self._interrupt_event = threading.Event()
        self.current_tool_name = ""
        self._run_lock = threading.RLock()
        self._inbox: list[tuple[bool, str]] = []
        self._inbox_lock = threading.Lock()
        self.session_path = Path(session_path).expanduser() if session_path else None
        self.messages: list[dict[str, Any]] = [{"role": "system", "content": self._system_content()}]
        self._load_session_if_exists()
        self._update_context_usage()

    # --- session persistence -------------------------------------------
    def _load_session_if_exists(self) -> None:
        if self.session_path is None or not self.session_path.is_file():
            return
        try:
            data = json.loads(self.session_path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                return
            summary = data.get("compacted_summary")
            if isinstance(summary, str):
                self._compacted_summary = summary
            raw_messages = data.get("messages")
            if isinstance(raw_messages, list):
                conversation = [
                    m for m in raw_messages if isinstance(m, dict) and m.get("role") in {"user", "assistant", "tool"}
                ]
                self._refresh_system_prompt()
                self.messages = [{"role": "system", "content": self._system_content()}] + conversation
            else:
                self._refresh_system_prompt()
        except Exception as exc:  # noqa: BLE001 - corrupted session must not block startup
            logger.warning("could not restore saved session: %s", exc)

    def save_session(self) -> None:
        if self.session_path is None:
            return
        try:
            import os as _os

            self.session_path.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "version": 1,
                "saved_at": datetime.now().isoformat(timespec="seconds"),
                "compacted_summary": self._compacted_summary,
                "messages": [m for m in self.messages if m.get("role") != "system"],
            }
            tmp = self.session_path.with_suffix(self.session_path.suffix + ".tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            _os.replace(tmp, self.session_path)
        except Exception as exc:  # noqa: BLE001
            logger.warning("could not save session: %s", exc)

    # --- interruptible task control (stop / supplement / redirect) -----
    def request_cancel(self) -> None:
        """Cancel the whole current task (voice command "стоп")."""
        self._cancel_event.set()

    def inject_user_message(self, text: str, interrupt: bool = False) -> None:
        """Deliver a supplementary (interrupt=False) or corrective (interrupt=True) user message."""
        content = str(text or "").strip()
        if not content:
            return
        with self._inbox_lock:
            self._inbox.append((bool(interrupt), content))
        if interrupt:
            self._interrupt_event.set()

    def _drain_inbox(self) -> int:
        with self._inbox_lock:
            pending = list(self._inbox)
            self._inbox.clear()
        for interrupt, text in pending:
            if interrupt:
                content = (
                    "The user interrupted the current attempt with a correction/change. "
                    "Stop the previous variant and follow this instead: " + text
                )
            else:
                content = (
                    "The user added this while you are working on the current task. "
                    "Incorporate it into the current work without restarting: " + text
                )
            self.messages.append({"role": "user", "content": content})
        return len(pending)

    def _inbox_pending(self) -> bool:
        with self._inbox_lock:
            return bool(self._inbox)

    def _clear_control(self) -> None:
        self._cancel_event.clear()
        self._interrupt_event.clear()
        with self._inbox_lock:
            self._inbox.clear()

    def _run_interruptible(self, fn: Callable[[], Any]) -> tuple[Any, str]:
        holder: dict[str, Any] = {}

        def target() -> None:
            try:
                holder["value"] = fn()
            except BaseException as exc:  # noqa: BLE001 - re-raised in caller thread
                holder["error"] = exc

        worker = threading.Thread(target=target, daemon=True, name="mydive-agent-step")
        worker.start()
        while worker.is_alive():
            if self._cancel_event.is_set():
                worker.join(timeout=0.05)
                raise TaskCancelled()
            if self._interrupt_event.is_set():
                return None, "interrupt"
            worker.join(timeout=0.05)
        if self._cancel_event.is_set():
            raise TaskCancelled()
        if "error" in holder:
            raise holder["error"]
        return holder.get("value"), "done"

    def _execute_interruptible(self, call: ToolCall) -> tuple[ToolResult | None, str]:
        tool = self.registry.get(call.name)
        holder: dict[str, Any] = {}

        def target() -> None:
            try:
                holder["result"] = self._execute(call)
            except BaseException as exc:  # noqa: BLE001
                holder["error"] = exc

        worker = threading.Thread(target=target, daemon=True, name="mydive-agent-tool")
        worker.start()
        while worker.is_alive():
            if self._cancel_event.is_set() or self._interrupt_event.is_set():
                if tool is not None:
                    try:
                        tool.cancel()
                    except Exception:  # noqa: BLE001
                        pass
                worker.join(timeout=0.2)
                return None, "cancelled" if self._cancel_event.is_set() else "interrupt"
            worker.join(timeout=0.05)
        if self._cancel_event.is_set():
            if tool is not None:
                try:
                    tool.cancel()
                except Exception:  # noqa: BLE001
                    pass
            return None, "cancelled"
        if "error" in holder:
            raise holder["error"]
        return holder.get("result"), "done"

    # --- memory / context ----------------------------------------------
    def _system_content(self) -> str:
        parts = [self.base_system_prompt.rstrip()]
        if self.memory_store is not None:
            try:
                memory_block = self.memory_store.as_prompt()
            except Exception:  # noqa: BLE001 - memory must never break the agent
                memory_block = ""
            if memory_block:
                parts.append(memory_block)
        if self.skill_store is not None:
            try:
                skills_block = self.skill_store.as_prompt()
            except Exception:  # noqa: BLE001 - skills must never break the agent
                skills_block = ""
            if skills_block:
                parts.append(skills_block)
        if self._compacted_summary:
            parts.append("## Earlier conversation summary (compacted)\n" + self._compacted_summary)
        return "\n\n".join(parts)

    def _refresh_system_prompt(self) -> None:
        content = self._system_content()
        self.system_prompt = content
        if self.messages and self.messages[0].get("role") == "system":
            self.messages[0]["content"] = content
        else:
            self.messages.insert(0, {"role": "system", "content": content})

    def _update_context_usage(self) -> int:
        try:
            tools = self.registry.schemas()
        except Exception:  # noqa: BLE001
            tools = []
        tokens = estimate_context_tokens(self.messages, tools)
        self.last_context_tokens = tokens
        limit = max(1, self.context_window_tokens)
        ratio = tokens / float(limit)
        info = {
            "used_tokens": tokens,
            "limit_tokens": limit,
            "ratio": ratio,
            "percent": round(min(ratio, 1.0) * 100.0, 1),
            "messages": len(self.messages),
        }
        if self.on_context is not None:
            try:
                self.on_context(info)
            except Exception:  # noqa: BLE001 - UI callbacks must not break the agent
                pass
        return tokens

    def context_usage(self) -> dict[str, Any]:
        self._update_context_usage()
        limit = max(1, self.context_window_tokens)
        return {
            "used_tokens": self.last_context_tokens,
            "limit_tokens": limit,
            "ratio": self.last_context_tokens / float(limit),
            "messages": len(self.messages),
        }

    def _compact(self, force: bool = False) -> str:
        """Summarize older turns with the LLM, keep recent turns, and re-inject memory."""
        starts = [
            i
            for i in range(1, len(self.messages))
            if self.messages[i].get("role") == "user"
            and isinstance(self.messages[i].get("content"), str)
        ]
        keep_turns = max(0, self.compact_keep_turns)
        if not starts:
            split = len(self.messages)
        elif keep_turns == 0:
            split = len(self.messages)
        elif len(starts) > keep_turns:
            split = starts[-keep_turns]
        else:
            split = len(self.messages) if force else starts[0]
        older = self.messages[1:split]
        recent = self.messages[split:]
        if not older:
            if force:
                if len(self.messages) <= 1:
                    return ""
                older = self.messages[1:]
                recent = []
            else:
                # Not enough older context to summarize; trim middle tool noise as a fallback.
                if len(self.messages) <= 4:
                    return ""
                older = self.messages[1:-2]
                recent = self.messages[-2:]
        prev_tokens = self.last_context_tokens
        parts: list[str] = []
        if self._compacted_summary:
            parts.append("Previous summary:\n" + self._compacted_summary)
        parts.extend(render_message_for_summary(m) for m in older)
        transcript = "\n".join(parts)
        max_chars = max(2000, int(self.context_window_tokens * 0.45 * 2.5))
        if len(transcript) > max_chars:
            head = int(max_chars * 0.6)
            tail = int(max_chars * 0.35)
            transcript = transcript[:head] + "\n...[truncated]...\n" + transcript[-tail:]

        summary = ""
        try:
            prompt = (
                "You compress conversation history for a voice assistant's long-term working context. "
                "Preserve user identity (name), preferences, persona/role-play instructions and "
                "grammar/gender requirements, decisions, current tasks and their state, important facts, "
                "settings changed, and open questions. Be concise but complete. Output plain text bullet points."
            )
            response = self.llm.complete(
                [
                    {"role": "system", "content": prompt},
                    {"role": "user", "content": "Summarize the earlier conversation:\n\n" + transcript},
                ]
            )
            summary = (response.content or "").strip()
        except Exception as exc:  # noqa: BLE001 - compaction must never crash a session
            logger.warning("context compaction summarization failed: %s", exc)
        if not summary:
            summary = "(Automatic summary unavailable; earlier messages were dropped.)\n" + transcript[:2000]
        self._compacted_summary = summary
        self.messages = [self.messages[0]] + recent
        self._refresh_system_prompt()
        self._update_context_usage()
        self.save_session()
        message = (
            f"Context compacted: {prev_tokens} -> {self.last_context_tokens} tokens; "
            f"{len(older)} earlier messages summarized."
        )
        logger.info(message)
        print(f"[context] {message}", flush=True)
        if self.on_compaction is not None:
            try:
                self.on_compaction(message)
            except Exception:  # noqa: BLE001
                pass
        return message

    def adopt_session(self, other: "Agent") -> None:
        """Copy conversation state from another agent (e.g. after a settings reload)."""
        self.messages = [self.messages[0]] + list(other.messages[1:])
        self._compacted_summary = other._compacted_summary
        self.last_context_tokens = other.last_context_tokens
        self._refresh_system_prompt()
        self._update_context_usage()
        self.save_session()

    def reset(self) -> None:
        with self._run_lock:
            self._clear_control()
            self._compacted_summary = ""
            self.messages = [{"role": "system", "content": self._system_content()}]
            self._update_context_usage()
            self.save_session()

    def clear_context(self) -> str:
        """Clear session context now (if a task is running, waits for it to finish)."""
        with self._run_lock:
            self.reset()
            print("[context] session context cleared by user", flush=True)
            return "Контекст сессии очищен."

    def compact_context(self) -> str:
        """Compact the session context now; returns a short status message."""
        with self._run_lock:
            if len(self.messages) <= 1:
                return "Контекст пуст — сжимать нечего."
            message = self._compact(force=True)
            if not message:
                return "Контекст уже пуст — сжимать нечего."
            return message

    def close(self) -> None:
        """Release resources held by registered tools."""
        self.registry.close()

    def _emit_progress(self, used: int, total: int, *, phase: str = "thinking", tool: str = "") -> None:
        if self.on_progress is None:
            return
        info = {
            "used": int(used),
            "total": int(total),
            "max_steps": int(total),
            "phase": phase,
            "tool": tool,
        }
        try:
            self.on_progress(info)
        except Exception:  # noqa: BLE001 - UI callbacks must not break the agent
            pass

    def _schedule_skill_learning(self, user_text: str, answer_text: str, tool_names: list[str]) -> None:
        """Extract at most one abstract reusable skill from a completed task in the background."""
        if self.skill_store is None:
            return
        task = " ".join(str(user_text or "").split())[:1200]
        outcome = " ".join(str(answer_text or "").split())[:800]
        tools_text = ", ".join(sorted(set(tool_names))) or "(none)"
        store = self.skill_store
        session_id = self.session_id

        def worker() -> None:
            try:
                prompt = (
                    "You extract general reusable skills for a desktop assistant. "
                    "Given one completed task, output at most ONE concise abstract skill (one sentence) "
                    "that would help with future DIFFERENT tasks. Remove all task-specific details: "
                    "no names, paths, URLs, app/site/project names, user data or concrete targets. "
                    "If nothing genuinely general and reusable can be learned, output exactly NONE. "
                    "Output only the skill sentence, no bullets or quotes."
                )
                response = self.llm.complete(
                    [
                        {"role": "system", "content": prompt},
                        {
                            "role": "user",
                            "content": (
                                f"Task: {task}\nTools used: {tools_text}\nOutcome: {outcome}"
                            ),
                        },
                    ],
                    tools=None,
                    session_id=session_id,
                )
                content = " ".join(str(response.content or "").split()).strip().strip("\"'")
                if not content or content.upper() in {"NONE", "NO", "N/A", "(NONE)"} or len(content) < 8:
                    return
                if len(content) > 360:
                    content = content[:360].rsplit(" ", 1)[0]
                store.save(content)
                logger.info("auto-learned general skill: %s", content)
            except Exception as exc:  # noqa: BLE001 - learning must never break tasks
                logger.warning("skill auto-learning failed: %s", exc)

        threading.Thread(target=worker, daemon=True, name="mydive-skill-learn").start()

    def run(self, user_text: str) -> str:
        """Process one user command and return the final assistant text.

        The task can be interrupted concurrently via request_cancel() (raises
        TaskCancelled) or updated via inject_user_message() (supplement/redirect).
        """
        with self._run_lock:
            return self._run_impl(user_text)

    def _run_impl(self, user_text: str) -> str:
        self._clear_control()
        self.messages.append({"role": "user", "content": user_text})
        self._trim_history()
        tools_used: list[str] = []

        for _step in range(self.max_steps):
            step_number = _step + 1
            if self._cancel_event.is_set():
                with self._inbox_lock:
                    self._inbox.clear()
                raise TaskCancelled()
            self._emit_progress(step_number, self.max_steps, phase="thinking")
            self._drain_inbox()
            self._refresh_system_prompt()
            tokens = self._update_context_usage()
            if tokens >= int(self.context_window_tokens * self.compact_at_ratio):
                self._compact()
                self._refresh_system_prompt()
                self._update_context_usage()
            response, status = self._run_interruptible(
                lambda: self.llm.complete(
                    self.messages,
                    tools=self.registry.schemas(),
                    session_id=self.session_id,
                )
            )
            if status == "interrupt":
                self._interrupt_event.clear()
                continue
            if not response.tool_calls:
                if self._inbox_pending():
                    continue  # incorporate a late supplement/correction before answering
                text = (response.content or "").strip()
                self.messages.append({"role": "assistant", "content": text})
                self._trim_history()
                self._update_context_usage()
                self.save_session()
                if self.auto_learn_skills and tools_used:
                    self._schedule_skill_learning(user_text, text, tools_used)
                return text

            self.messages.append(self._assistant_message(response))
            interrupted = False
            cancelled = False
            for index, call in enumerate(response.tool_calls):
                if self._cancel_event.is_set() or self._interrupt_event.is_set():
                    interrupt_now = self._interrupt_event.is_set() and not self._cancel_event.is_set()
                    reason = "Skipped due to user correction." if interrupt_now else "Task cancelled by user."
                    for rest in response.tool_calls[index:]:
                        self.messages.append(
                            {"role": "tool", "tool_call_id": rest.id, "content": f"Error: {reason}"}
                        )
                    if interrupt_now:
                        interrupted = True
                        self._interrupt_event.clear()
                    else:
                        cancelled = True
                    break
                tools_used.append(str(call.name))
                self._emit_progress(step_number, self.max_steps, phase="tool", tool=str(call.name))
                if self.on_tool_call:
                    self.on_tool_call(call)
                self.current_tool_name = str(call.name)
                try:
                    result, status = self._execute_interruptible(call)
                finally:
                    self.current_tool_name = ""
                if status in {"cancelled", "interrupt"}:
                    reason = (
                        "Task cancelled by user."
                        if status == "cancelled"
                        else "Cancelled by user correction."
                    )
                    self.messages.append(
                        {"role": "tool", "tool_call_id": call.id, "content": f"Error: {reason}"}
                    )
                    skip_reason = (
                        "Task cancelled by user."
                        if status == "cancelled"
                        else "Skipped due to user correction."
                    )
                    for rest in response.tool_calls[index + 1 :]:
                        self.messages.append(
                            {"role": "tool", "tool_call_id": rest.id, "content": f"Error: {skip_reason}"}
                        )
                    if status == "cancelled":
                        cancelled = True
                    else:
                        interrupted = True
                        self._interrupt_event.clear()
                    break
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
            self._update_context_usage()
            if cancelled:
                with self._inbox_lock:
                    self._inbox.clear()
                self.save_session()
                raise TaskCancelled()
            if interrupted:
                continue

        fallback = "I could not finish the task within the step limit."
        self.messages.append({"role": "assistant", "content": fallback})
        self._update_context_usage()
        self.save_session()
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
