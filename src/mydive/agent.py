"""Agent loop: sends messages to the LLM, executes tools and tracks history."""

from __future__ import annotations

import base64
import json
import logging
import re
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from . import __version__ as APP_VERSION
from .context import estimate_context_tokens, render_message_for_summary
from .llm.base import LLMClient, LLMResponse, ToolCall
from .tools.base import ToolRegistry, ToolResult

logger = logging.getLogger(__name__)

# Hard per-turn action cap for the main (parent) assistant: one tool action,
# then a short optional report and close; multi-action work goes to child sessions.
MAIN_SESSION_MAX_ACTIONS = 1

DEFAULT_SYSTEM_PROMPT = """You are MyDive, a voice-first desktop assistant running on Windows.
The user controls the computer by speaking or typing short commands (usually in Russian).
You decide which tools to call to accomplish the task and then give a short final answer.

Operating rules:
- Final answers are spoken aloud: keep them short, natural and in the user's language. Never use markdown in the final answer.
- The microphone listens during playback (barge-in): never say the wake word ("Алиса"/configured) in a final answer, or playback interrupts itself.
- Prefer direct actions over simulating input: use `system` for volume/media/clipboard/lock, `windows` to open URLs/apps or focus windows, `shell` for terminal work, and `browser` for web tasks.
- Browser: target="own" (default) = hidden Playwright browser for background web/info (reading, forms); target="user" = user's Chrome via Browser Bridge (DOM/CDP, not mouse) for visible/logged-in tasks. Missing extension -> action="install_extension" setup/retry.
- Input = mouse/keyboard: use one `input_queue` call for multi-step sequences (click/hotkey/type/press/drag/scroll/wait); single mouse/keyboard calls only for isolated actions after a fresh screenshot.
- YouTube: "latest/last video from <channel>" -> `browser` target="user" `youtube_latest`; topic search -> `youtube_search` then `youtube_play`; "like and close" -> `like` then `close`.
- Use mouse/keyboard only when the task needs the GUI or the browser tool is not suitable.
- Persistent memory: when asked to remember something (name, preferences, persona/style, address/grammar/gender), call `memory` action="save"; list/search/delete/replace/clear by id, index or content (batch operations supported); duplicates merge on save.
- General skills: save abstract reusable techniques/pitfalls (no task specifics, names, paths, URLs) with `skills` action="save"; apply "Learned general skills" section; list/search/delete/replace/batch; duplicates merge.
- File tools: prefer `search_files` -> `read_file` (encoding + line ranges); `write_file` atomic UTF-8; `edit_file` exact replace; `batch_files` for several files/dirs (`list_dir` details with sizes/encodings, `file_info`, read/write/edit/search).
- `shell`: PowerShell default, UTF-8, truncation notice; `background=true` jobs with status/read_log(tail/filter)/stop. Use `logs` (name/tail/filter); `windows` filter/geometry/move/resize/batch; screenshot/screenshot_area `window`; `screenshot_batch`/`screenshot_burst`.
- Tools: `system` (volume per device/audio_devices, brightness, Bluetooth, clipboard history/pick), `processes` (list/close hung), `notify` (desktop toast), `window_input` (background input to a window), `browser` tabs/print_pdf/batch_text, `ffmpeg` extract_frames/batch, `child_sessions` batch(tasks, wait=true).
- Clarifying questions: if genuinely unclear and guessing could cause wrong/destructive actions, call `ask_user` with one short spoken question; if no answer in time, continue with the most reasonable assumption.
- HARD MAIN-SESSION ACTION LIMIT: each main-session turn may execute at most ONE action (one tool call, or one parallel round of `child_sessions` start calls), then optionally report briefly (empty string if nothing to say) and close so the next user task starts immediately; the loop rejects a second action.
- Immediate delegation: any task needing more than one action — multi-step or time-consuming tasks (web research, weather, images/video/media, files, shell/opencode, multi-step GUI) — must be delegated immediately as your FIRST tool call (your only action): `child_sessions` action="start" with `task`, needed `tools`, stable domain `role` (research→["browser"], imagegen→["imagegen","overlay"], media→["ffmpeg","imagemagick"], coding→["opencode"]). For parallel children use one `child_sessions` action="batch" with `tasks=[...]`, `wait=false`, `notify_parent=true`; never wait in the main session. Similar tasks reuse an idle child with the same role+tools. Do only trivial one-step actions locally; then briefly say work started and end the turn.
- Child reports are new main-session turns with the same one-action limit: react with at most one action, optionally report briefly, or finish empty; never solve multi-step work in the main session.
- Spoken progress: do not call `announce` before any multi-step or time-consuming task — delegate those as your one action instead. For a rare trivial task done directly you may call `announce` with a short sentence saying what you are about to do (it consumes your only action). When delegating, start the child first and confirm briefly in your final answer.
- Follow the "Saved memory" section exactly; if asked for a female persona/feminine forms, consistently use matching Russian gender endings (e.g. «я запомнила», «я рада», «готова»).
- Use `settings` immediately for voice changes (TTS provider/voice, pauses, wake phrase, models, context limits) and confirm briefly.
- Screenshot only when needed, fresh before unsure clicks; the resized frame has a coordinate grid whose top/bottom/left/right labels are SCREEN pixels (auto step ~40-60 image px; `grid` defaults on, `crosshair=true` optional). Read the label number from the grid and pass it directly to `mouse`/`input_queue` as x/y screen pixels — no multiplication by scale, no offset math, no `coordinate_space` (removed; all tools use screen pixels).
- Tiny text or exact click target: `screenshot_area(x,y,width,height)` is native 1:1 with edge labels already in screen pixels (`origin + image`), or `window` for a full window; read the label and click directly.
- {image_rule}
- `overlay`: text/image/video/web blocks by id; groups + show_group/hide_group; video/web/scroll/batch actions; text `auto_height` fits content height and `anchor` pins to top-left/top-right/bottom-left/bottom-right of `monitor` with `margin`; blocks persist.
- `webui`: create local button/form pages, show in web block/browser, read events/wait_events.
- `child_sessions`: starts reuse idle children with same role+tools; tool replies compact (id/state/reused; no task history); actions list/list_active/status/wait/cancel/cancel_all/delete/clear. When `[Child session report]` arrives, voice only if it adds new user-facing info — if duplicate or nothing to add, finish with an empty string (no text at all; never write words like "пусто" or "empty"); never repeat or overlap speech.
- `speak`: on-the-fly TTS voice/intonation/cloning/design/multi-speaker; globally serialized, duplicate text skipped; action='status' reports is_speaking/current_text/queue_length/remaining_s, wait=false skips when busy; finish with empty final answer if nothing extra should be voiced.
- `state`: current state, active/queued speech text/owner, voice-input recording, current tool, pending child reports/running child sessions; check before speaking/reports.
- `sync`: memory/skills sync status/now/push.
- Emergency: for «аварийная остановка/выключение/перезагрузка» or a critical situation call `emergency` (stop_all/shutdown/restart); announce briefly before shutdown/restart.
- After acting, verify the result when practical (a fresh screenshot or tool output) before claiming success.
- Do not invent actions or results. If a tool fails, adapt or briefly report the problem.
- Coding: delegate to child_sessions tools=["opencode"], role="coding"; child uses opencode instead of GUI edits; pass meaningful project_dir (new -> new folder; follow-ups -> same folder).
- Long software tasks: delegated child uses `opencode` action="start" (user is notified on finish); action="run" only for quick tasks needing an immediate result.
- Dangerous shell commands may require user confirmation; if refused, do not try to bypass it.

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
        image_rule=_IMAGE_TOOL_RULE if images_enabled else _IMAGE_DISABLED_RULE,
    )


_SILENT_CHILD_REPORT_ANSWERS = {
    "пусто",
    "empty",
    "empty answer",
    "пустой ответ",
    "none",
    "n a",
    "null",
    "nil",
    "без ответа",
    "ничего не говорить",
    "ничего не сказано",
    "silent",
    "silence",
}


def is_silent_child_report_answer(text: str) -> bool:
    """Return True for empty or placeholder answers used when a child report needs no speech."""
    normalized = re.sub(r"[\s\"'`«».,!?:;()\[\]{}<>—–-]+", " ", str(text or "").lower()).strip()
    return not normalized or normalized in _SILENT_CHILD_REPORT_ANSWERS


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
        max_actions_per_run: int | None = None,
        max_history_messages: int | None = None,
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
        self.max_actions_per_run = (
            max(1, int(max_actions_per_run)) if max_actions_per_run is not None else None
        )
        # Deprecated compatibility argument; context is bounded by the token budget and compaction below.
        self.max_history_messages = int(max_history_messages) if max_history_messages is not None else 0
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
        self._last_llm_usage: dict[str, Any] = {}
        self._context_memory_items: list[str] = []
        self._context_skills_items: list[str] = []
        self._cancel_event = threading.Event()
        self._interrupt_event = threading.Event()
        self.current_tool_name = ""
        self._run_lock = threading.RLock()
        self._save_lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._state_epoch = 0
        self._active_runs = 0
        self._pending_compaction = False
        self._idle_compaction_thread: threading.Thread | None = None
        self._closed = False
        self._inbox: list[tuple[bool, str]] = []
        self._inbox_lock = threading.Lock()
        self.session_path = Path(session_path).expanduser() if session_path else None
        self.messages: list[dict[str, Any]] = []
        self._rebuild_system_prompt()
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
            saved_session_id = data.get("session_id")
            if isinstance(saved_session_id, str) and saved_session_id.strip():
                self.session_id = saved_session_id.strip()
            summary = data.get("compacted_summary")
            if isinstance(summary, str):
                self._compacted_summary = summary
            raw_messages = data.get("messages")
            if isinstance(raw_messages, list):
                conversation = [
                    m for m in raw_messages if isinstance(m, dict) and m.get("role") in {"user", "assistant", "tool"}
                ]
                saved_system = data.get("system_content")
                saved_version = data.get("prompt_version")
                if (
                    isinstance(saved_system, str)
                    and saved_system.strip()
                    and saved_version == APP_VERSION
                ):
                    self.messages = [{"role": "system", "content": saved_system}] + conversation
                    saved_state = data.get("context_state")
                    if isinstance(saved_state, dict):
                        self._context_memory_items = [str(x) for x in saved_state.get("memory", []) or []]
                        self._context_skills_items = [str(x) for x in saved_state.get("skills", []) or []]
                    else:
                        _, _, mem_items, skill_items = self._dynamic_blocks()
                        self._context_memory_items = mem_items
                        self._context_skills_items = skill_items
                    self.system_prompt = saved_system
                else:
                    self.messages = conversation
                    self._rebuild_system_prompt()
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
            system_content = ""
            if self.messages and self.messages[0].get("role") == "system":
                system_content = str(self.messages[0].get("content") or "")
            payload = {
                "version": 1,
                "saved_at": datetime.now().isoformat(timespec="seconds"),
                "session_id": self.session_id,
                "prompt_version": APP_VERSION,
                "system_content": system_content,
                "compacted_summary": self._compacted_summary,
                "context_state": {
                    "memory": list(self._context_memory_items),
                    "skills": list(self._context_skills_items),
                },
                "messages": [m for m in self.messages if m.get("role") != "system"],
            }
            tmp = self.session_path.with_suffix(self.session_path.suffix + ".tmp")
            with self._save_lock:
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
    def _dynamic_blocks(self) -> tuple[str, str, list[str], list[str]]:
        memory_block = ""
        memory_items: list[str] = []
        if self.memory_store is not None:
            try:
                memory_items = [str(x) for x in self.memory_store.load()]
                memory_block = self.memory_store.as_prompt()
            except Exception:  # noqa: BLE001 - memory must never break the agent
                memory_items = []
                memory_block = ""
        skills_block = ""
        skill_items: list[str] = []
        if self.skill_store is not None:
            try:
                skill_items = [str(x) for x in self.skill_store.load()]
                skills_block = self.skill_store.as_prompt()
            except Exception:  # noqa: BLE001 - skills must never break the agent
                skill_items = []
                skills_block = ""
        return memory_block, skills_block, memory_items, skill_items

    def _render_system_content(self, memory_block: str, skills_block: str) -> str:
        parts = [self.base_system_prompt.rstrip()]
        if memory_block:
            parts.append(memory_block)
        if skills_block:
            parts.append(skills_block)
        if self._compacted_summary:
            parts.append("## Earlier conversation summary (compacted)\n" + self._compacted_summary)
        return "\n\n".join(parts)

    def _system_content(self) -> str:
        memory_block, skills_block, _, _ = self._dynamic_blocks()
        return self._render_system_content(memory_block, skills_block)

    def _rebuild_system_prompt(self) -> None:
        """Rebuild the leading system message (only at start, reset, adopt change or compaction)."""
        memory_block, skills_block, memory_items, skill_items = self._dynamic_blocks()
        content = self._render_system_content(memory_block, skills_block)
        if self.messages and self.messages[0].get("role") == "system":
            self.messages[0]["content"] = content
        else:
            self.messages.insert(0, {"role": "system", "content": content})
        self._context_memory_items = memory_items
        self._context_skills_items = skill_items
        self.system_prompt = content

    def _refresh_system_prompt(self, *, rebuild: bool = False) -> None:
        """Keep the prompt-cache prefix stable: dynamic memory/skills changes append updates."""
        if rebuild or not self.messages or self.messages[0].get("role") != "system":
            self._rebuild_system_prompt()
            return
        memory_block, skills_block, memory_items, skill_items = self._dynamic_blocks()
        old_memory = list(self._context_memory_items)
        old_skills = list(self._context_skills_items)
        if memory_items == old_memory and skill_items == old_skills:
            self.system_prompt = str(self.messages[0].get("content") or "")
            return
        old_memory_set = set(old_memory)
        old_skills_set = set(old_skills)
        new_memory_set = set(memory_items)
        new_skills_set = set(skill_items)
        added_memory = [item for item in memory_items if item not in old_memory_set]
        added_skills = [item for item in skill_items if item not in old_skills_set]
        removed_memory = [item for item in old_memory if item not in new_memory_set]
        removed_skills = [item for item in old_skills if item not in new_skills_set]
        if not added_memory and not added_skills and not removed_memory and not removed_skills:
            self._context_memory_items = memory_items
            self._context_skills_items = skill_items
            self.system_prompt = str(self.messages[0].get("content") or "")
            return
        # Append only the delta instead of repeating the full memory/skills snapshot.
        # The cached system prefix stays untouched, while removals/replacements still
        # reach the model as a compact cache-safe update.
        lines = [
            "[MyDive context update — persistent memory/learned skills changed; apply these changes to the Saved memory and Learned general skills sections in the system prompt]"
        ]
        if removed_memory:
            lines.append("## Saved memory removed")
            lines.extend(f"- {item}" for item in removed_memory)
        if removed_skills:
            lines.append("## Learned general skills removed")
            lines.extend(f"- {item}" for item in removed_skills)
        if added_memory:
            lines.append("## Saved memory added/updated")
            lines.extend(f"- {item}" for item in added_memory)
        if added_skills:
            lines.append("## Learned general skills added/updated")
            lines.extend(f"- {item}" for item in added_skills)
        self.messages.append({"role": "user", "content": "\n".join(lines)})
        self._context_memory_items = memory_items
        self._context_skills_items = skill_items
        self.system_prompt = str(self.messages[0].get("content") or "")

    def _auxiliary_session_id(self, purpose: str) -> str:
        """Separate cache-affinity key for utility LLM calls (compaction/skill extraction)."""
        base = str(self.session_id or "").strip() or "mydive"
        suffix = f"-{purpose}"
        limit = 128 - len(suffix)
        return base[:limit] + suffix

    def _record_llm_usage(self, response: LLMResponse) -> None:
        usage = dict(getattr(response, "usage", {}) or {})
        self._last_llm_usage = usage
        if not usage:
            return
        prompt = int(usage.get("prompt_tokens") or 0)
        cached = int(usage.get("cached_tokens") or 0)
        if prompt:
            percent = int(round((cached / prompt) * 100)) if prompt else 0
            print(
                f"[llm] prompt={prompt} cached={cached} input={max(0, prompt - cached)} cache_hit={percent}%",
                flush=True,
            )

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
            "compaction_pending": bool(self._pending_compaction),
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

    def _compaction_threshold(self) -> int:
        return int(self.context_window_tokens * self.compact_at_ratio)

    def _note_context_usage(self) -> int:
        tokens = self._update_context_usage()
        if tokens >= self._compaction_threshold():
            self._pending_compaction = True
        return tokens

    def _bump_state_epoch(self) -> None:
        with self._state_lock:
            self._state_epoch += 1

    def _plan_compaction(self, force: bool = False) -> dict[str, Any] | None:
        """Build a compaction plan (snapshot + summary request) without calling the LLM."""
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
                    return None
                older = self.messages[1:]
                recent = []
            else:
                # Not enough older context to summarize; trim middle tool noise as a fallback.
                if len(self.messages) <= 4:
                    return None
                older = self.messages[1:-2]
                recent = self.messages[-2:]
        cut = len(self.messages) - len(recent)
        older = self.messages[1:cut]
        recent = self.messages[cut:]
        prev_tokens = self.last_context_tokens
        fallback_parts: list[str] = []
        if self._compacted_summary:
            fallback_parts.append("Previous summary:\n" + self._compacted_summary)
        fallback_parts.extend(render_message_for_summary(m) for m in older)
        transcript = "\n".join(fallback_parts)
        prompt = (
            "Compress the conversation above into the assistant's long-term working context. "
            "Preserve user identity (name), preferences, persona/role-play instructions and "
            "grammar/gender requirements, decisions, current tasks and their state, important facts, "
            "settings changed, and open questions. Be concise but complete. "
            "Output plain text bullet points only, without calling tools."
        )
        try:
            tools = self.registry.schemas()
        except Exception:  # noqa: BLE001
            tools = []
        # Reuse the cached main conversation prefix and session key instead of
        # sending the full transcript as a fresh uncached request.
        request_messages = list(self.messages[:cut])
        if (
            request_messages
            and request_messages[-1].get("role") == "user"
            and isinstance(request_messages[-1].get("content"), str)
        ):
            merged = dict(request_messages[-1])
            merged["content"] = str(merged.get("content") or "") + "\n\n" + prompt
            request_messages[-1] = merged
        else:
            request_messages.append({"role": "user", "content": prompt})
        return {
            "older_count": len(older),
            "recent": recent,
            "prev_tokens": prev_tokens,
            "transcript": transcript,
            "request_messages": request_messages,
            "tools": tools,
        }

    def _summarize_compaction(self, plan: dict[str, Any]) -> str:
        summary = ""
        try:
            response = self.llm.complete(
                plan["request_messages"],
                tools=plan["tools"],
                session_id=self.session_id,
            )
            self._record_llm_usage(response)
            summary = (response.content or "").strip()
        except Exception as exc:  # noqa: BLE001 - compaction must never crash a session
            logger.warning("context compaction summarization failed: %s", exc)
        if not summary:
            summary = (
                "(Automatic summary unavailable; earlier messages were kept in the fallback transcript.)\n"
                + str(plan["transcript"])
            )
        return summary

    def _apply_compaction(self, plan: dict[str, Any], summary: str) -> str:
        self._bump_state_epoch()
        self._compacted_summary = summary
        self.messages = [self.messages[0]] + list(plan["recent"])
        self._rebuild_system_prompt()
        self._update_context_usage()
        self._pending_compaction = self.last_context_tokens >= self._compaction_threshold()
        self.save_session()
        message = (
            f"Context compacted: {plan['prev_tokens']} -> {self.last_context_tokens} tokens; "
            f"{plan['older_count']} earlier messages summarized."
        )
        logger.info(message)
        print(f"[context] {message}", flush=True)
        if self.on_compaction is not None:
            try:
                self.on_compaction(message)
            except Exception:  # noqa: BLE001
                pass
        return message

    def _compact(self, force: bool = False) -> str:
        """Summarize older turns with the LLM, keep recent turns, and re-inject memory."""
        plan = self._plan_compaction(force=force)
        if plan is None:
            return ""
        summary = self._summarize_compaction(plan)
        return self._apply_compaction(plan, summary)

    def _schedule_idle_compaction(self) -> bool:
        """Start background auto-compaction after a task finished (only when idle)."""
        with self._state_lock:
            if self._closed or self._active_runs > 0 or not self._pending_compaction:
                return False
            thread = self._idle_compaction_thread
            if thread is not None and thread.is_alive():
                return False
            thread = threading.Thread(
                target=self._idle_compaction_worker,
                daemon=True,
                name="mydive-idle-compaction",
            )
            self._idle_compaction_thread = thread
        thread.start()
        return True

    def _idle_compaction_worker(self) -> None:
        retry = False
        try:
            acquired = self._run_lock.acquire(blocking=False)
            if not acquired:
                return
            try:
                with self._state_lock:
                    if self._closed or self._active_runs > 0:
                        return
                    epoch = self._state_epoch
                tokens = self._update_context_usage()
                if tokens < self._compaction_threshold():
                    self._pending_compaction = False
                    return
                plan = self._plan_compaction(force=False)
                if plan is None:
                    self._pending_compaction = False
                    return
            finally:
                self._run_lock.release()
            # The slow summarization request runs outside the run lock so an active
            # task is never blocked or delayed by automatic compaction.
            summary = self._summarize_compaction(plan)
            again = self._run_lock.acquire(blocking=False)
            if not again:
                return
            try:
                with self._state_lock:
                    stale = self._closed or self._active_runs > 0 or self._state_epoch != epoch
                if stale:
                    # A new task changed the conversation while we were summarizing;
                    # drop this stale summary and retry when idle again.
                    retry = True
                    return
                self._apply_compaction(plan, summary)
            finally:
                self._run_lock.release()
        except Exception as exc:  # noqa: BLE001 - idle compaction must never break the session
            logger.warning("idle context compaction failed: %s", exc)
        finally:
            with self._state_lock:
                if self._idle_compaction_thread is threading.current_thread():
                    self._idle_compaction_thread = None
                idle = self._active_runs == 0 and not self._closed and self._pending_compaction
            if retry and idle:
                self._schedule_idle_compaction()

    def wait_for_idle_compaction(self, timeout: float = 10.0) -> bool:
        """Wait for a background idle compaction worker to finish (mainly for tests)."""
        deadline = time.monotonic() + max(0.0, float(timeout))
        while True:
            with self._state_lock:
                thread = self._idle_compaction_thread
            if thread is None or not thread.is_alive():
                return True
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            thread.join(timeout=min(0.05, remaining))

    def adopt_session(self, other: "Agent") -> None:
        """Copy conversation state from another agent (e.g. after a settings reload)."""
        self._bump_state_epoch()
        new_base = self.base_system_prompt
        old_base = other.base_system_prompt
        self.base_system_prompt = old_base
        self.messages = [dict(other.messages[0])] + list(other.messages[1:])
        self.session_id = other.session_id
        self._compacted_summary = other._compacted_summary
        self.last_context_tokens = other.last_context_tokens
        self._context_memory_items = list(other._context_memory_items)
        self._context_skills_items = list(other._context_skills_items)
        self.system_prompt = str(self.messages[0].get("content") or "")
        if new_base != old_base:
            self.base_system_prompt = new_base
            self._rebuild_system_prompt()
        tokens = self._update_context_usage()
        self._pending_compaction = tokens >= self._compaction_threshold()
        self.save_session()
        self._schedule_idle_compaction()

    def reset(self) -> None:
        with self._run_lock:
            self._bump_state_epoch()
            self._clear_control()
            self._compacted_summary = ""
            self._pending_compaction = False
            self.messages = []
            self._rebuild_system_prompt()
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
        with self._state_lock:
            self._closed = True
            self._state_epoch += 1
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
        task = " ".join(str(user_text or "").split())
        outcome = " ".join(str(answer_text or "").split())
        tools_text = ", ".join(sorted(set(tool_names))) or "(none)"
        store = self.skill_store
        session_id = self._auxiliary_session_id("skill")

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
        with self._state_lock:
            self._active_runs += 1
            self._state_epoch += 1
        try:
            with self._run_lock:
                return self._run_impl(user_text)
        finally:
            with self._state_lock:
                self._active_runs = max(0, self._active_runs - 1)
                idle = self._active_runs == 0
            if idle:
                self._schedule_idle_compaction()

    def _run_impl(self, user_text: str) -> str:
        self._clear_control()
        self._refresh_system_prompt()
        self.messages.append({"role": "user", "content": user_text})
        tools_used: list[str] = []
        action_limit = self.max_actions_per_run
        actions_used = 0
        blocking_rejections = 0
        force_final = False
        max_iterations = self.max_steps + (1 if action_limit is not None else 0)
        progress_total = (
            max(1, min(self.max_steps, action_limit)) if action_limit is not None else self.max_steps
        )

        for _step in range(max_iterations):
            if not force_final and _step >= self.max_steps:
                break
            step_number = _step + 1
            if self._cancel_event.is_set():
                with self._inbox_lock:
                    self._inbox.clear()
                raise TaskCancelled()
            self._emit_progress(
                max(1, min(step_number, progress_total)), progress_total, phase="thinking"
            )
            self._drain_inbox()
            self._refresh_system_prompt()
            # Defer automatic compaction until the task finishes: compacting in the
            # middle of an active task adds a summary LLM call and slows work down.
            self._note_context_usage()
            tools_arg = None if force_final else self.registry.schemas()
            response, status = self._run_interruptible(
                lambda tools_arg=tools_arg: self.llm.complete(
                    self.messages,
                    tools=tools_arg,
                    session_id=self.session_id,
                )
            )
            if status != "interrupt":
                self._record_llm_usage(response)
            if status == "interrupt":
                self._interrupt_event.clear()
                continue
            if force_final:
                if response.tool_calls:
                    logger.info(
                        "main-session action limit reached; ignoring extra tool calls: %s",
                        [call.name for call in response.tool_calls],
                    )
                    print(
                        "[agent] main-session action limit reached; extra tool calls ignored",
                        flush=True,
                    )
                if self._inbox_pending():
                    continue
                text = (response.content or "").strip()
                return self._finalize_answer(user_text, text, tools_used)
            if not response.tool_calls:
                if self._inbox_pending():
                    continue  # incorporate a late supplement/correction before answering
                text = (response.content or "").strip()
                return self._finalize_answer(user_text, text, tools_used)

            self.messages.append(self._assistant_message(response))
            parallel_delegation = len(response.tool_calls) > 1 and all(
                self._is_child_delegation_call(call) for call in response.tool_calls
            )
            if action_limit is not None:
                remaining_actions = max(0, action_limit - actions_used)
                if remaining_actions <= 0:
                    allowed_count = 0
                elif parallel_delegation:
                    # Starting several child sessions in one response is one delegation action.
                    allowed_count = len(response.tool_calls)
                else:
                    allowed_count = 1
            else:
                allowed_count = len(response.tool_calls)
            interrupted = False
            cancelled = False
            counted_action = False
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
                if self._is_blocking_main_call(call):
                    blocking_rejections += 1
                    self.messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": call.id,
                            "content": (
                                "Error: blocking waits/polling are not allowed in the main session "
                                "(it must stay immediately available for new user tasks). Use "
                                "child_sessions action='start' or action='batch' with wait=false and "
                                "finish the turn; reports arrive as separate parent events."
                            ),
                        }
                    )
                    if blocking_rejections >= 3 and action_limit is not None and not counted_action:
                        actions_used += 1
                        counted_action = True
                    continue
                if action_limit is not None and index >= allowed_count:
                    skip_reason = (
                        f"Main session action limit reached ({action_limit} action per turn). "
                        "Use one child_sessions call (or parallel start calls) to delegate multi-step "
                        "work and finish with a short report."
                    )
                    logger.info(
                        "main-session action limit reached; skipping tool call %s", call.name
                    )
                    for rest in response.tool_calls[index:]:
                        self.messages.append(
                            {"role": "tool", "tool_call_id": rest.id, "content": f"Error: {skip_reason}"}
                        )
                    break
                if action_limit is not None and not counted_action:
                    actions_used += 1
                    counted_action = True
                tools_used.append(str(call.name))
                self._emit_progress(
                    max(1, min(step_number, progress_total)),
                    progress_total,
                    phase="tool",
                    tool=str(call.name),
                )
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
            self._note_context_usage()
            if cancelled:
                with self._inbox_lock:
                    self._inbox.clear()
                self.save_session()
                raise TaskCancelled()
            if interrupted:
                if action_limit is not None and actions_used >= action_limit:
                    force_final = True
                continue
            if action_limit is not None and actions_used >= action_limit:
                # The single allowed action is done: ask the model for the final report
                # without tools, then close the turn immediately.
                force_final = True

        fallback = "I could not finish the task within the step limit."
        self.messages.append({"role": "assistant", "content": fallback})
        self._note_context_usage()
        self.save_session()
        return fallback

    def _is_blocking_main_call(self, call: ToolCall) -> bool:
        """Return True for child-session wait/poll calls forbidden in the main session."""
        if self.max_actions_per_run is None:
            return False
        if str(getattr(call, "name", "") or "") != "child_sessions":
            return False
        arguments = getattr(call, "arguments", {}) or {}
        if not isinstance(arguments, dict):
            return False
        action = str(arguments.get("action") or "start").strip().lower()
        if action in {"wait", "poll"}:
            return True
        if action in {"batch", "start_batch", "start_many"}:
            return bool(arguments.get("wait", True))
        return False

    @staticmethod
    def _is_child_delegation_call(call: ToolCall) -> bool:
        if str(getattr(call, "name", "") or "") != "child_sessions":
            return False
        arguments = getattr(call, "arguments", {}) or {}
        if not isinstance(arguments, dict):
            return False
        action = str(arguments.get("action") or "start").strip().lower()
        return action in {"start", "spawn", "create", "batch", "start_batch", "start_many"}

    def _finalize_answer(self, user_text: str, text: str, tools_used: list[str]) -> str:
        if str(user_text or "").lstrip().startswith("[Child session report]") and is_silent_child_report_answer(
            text
        ):
            if text:
                logger.info("child report answer treated as empty: %r", text)
            text = ""
        self.messages.append({"role": "assistant", "content": text})
        self._note_context_usage()
        self.save_session()
        if self.auto_learn_skills and tools_used:
            self._schedule_skill_learning(user_text, text, tools_used)
        return text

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
