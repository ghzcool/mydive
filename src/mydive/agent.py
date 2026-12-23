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

# Hard runtime cap for any single tool result before it enters the LLM context.
# Individual tools have their own smaller budgets; this is the last line of
# defense against one giant result (dumps, giant JSON, recursive search, etc.).
MAX_TOOL_RESULT_CHARS = 24000
# Hard in-task safety limit: at this share of the context window an active
# task pauses for synchronous compaction before the next LLM/tool step.
HARD_COMPACT_RATIO = 0.95
_SEARCH_EMPTY_RE = re.compile(r"(?m)^Results:\s*0\b")
_SEARCH_EMPTY_HINT = (
    "Hint: two consecutive search_files calls returned no matches. Change approach "
    "(narrower project folder, filename/extension mask, list_dir/read_file) or report the blocker; "
    "do not repeat broad or identical empty searches."
)


def _cap_tool_result_text(text: str, limit: int = MAX_TOOL_RESULT_CHARS) -> str:
    raw = str(text or "")
    if len(raw) <= limit:
        return raw
    marker = (
        f"\n... [tool result truncated to {limit} chars (~{limit // 1024} KB); "
        f"original {len(raw)} chars] ..."
    )
    keep = max(0, limit - len(marker))
    return raw[:keep] + marker


# The main coordinator session intentionally receives only standalone one-step
# tools plus child_sessions. Multi-step/computer-use tools stay available to child
# sessions, and the main prompt lists them so the model knows what to delegate.
MAIN_SESSION_TOOLS: frozenset[str] = frozenset({
    "child_sessions",
    "mcp",
    "silent",
    "system",
    "overlay",
    "notify",
    "memory",
    "pages",
    "skills",
    "tool_feedback",
    "settings",
    "automations",
    "sync",
    "speak",
    "announce",
    "ask_user",
    "state",
    "emergency",
    "view_image",
})

MAIN_SESSION_UNAVAILABLE_DESCRIPTIONS: dict[str, str] = {
    "shell": "run terminal commands (PowerShell/cmd, foreground or background jobs)",
    "read_file": "read a text file (encoding, line ranges)",
    "write_file": "write a text file atomically",
    "edit_file": "replace exact text in a file",
    "search_files": "search files by name mask or content/regex",
    "batch_files": "batch file operations, listings and file info",
    "opencode": "delegate coding work to the OpenCode CLI",
    "browser": "browse/automate websites (hidden browser or user's Chrome bridge), tabs, PDF, batch URLs",
    "screenshot": "capture the screen with a screen-coordinate grid",
    "screenshot_area": "capture a native-resolution screen area/window",
    "screenshot_batch": "capture several screen areas/windows in one call",
    "screenshot_burst": "capture a timed series of screenshots",
    "mouse": "move/click/drag/scroll the mouse",
    "keyboard": "type text and press keys/hotkeys",
    "input_queue": "run ordered mouse/keyboard action sequences",
    "windows": "list/focus/open/move/resize/close windows",
    "window_input": "send keyboard/mouse input to a window in the background",
    "processes": "list or close hung processes",
    "logs": "read MyDive application logs",
    "imagegen": "generate images (local Z-Image or OpenRouter)",
    "imagemagick": "edit images with ImageMagick",
    "ffmpeg": "process video/audio with FFmpeg",
    "webui": "create local interactive web pages and read events",
}


def main_session_tool_prompt() -> str:
    """Describe the main session's limited toolset and every tool only children can use."""
    allowed = ", ".join(f"`{name}`" for name in sorted(MAIN_SESSION_TOOLS))
    lines = [
        "MAIN-SESSION TOOL SET (important): You are the main coordinator session.",
        f"Tools available to you directly in this session: {allowed}.",
        "These MyDive tools exist but are NOT available to the main session (child sessions can use them):",
    ]
    for name in sorted(MAIN_SESSION_UNAVAILABLE_DESCRIPTIONS):
        lines.append(f"- `{name}`: {MAIN_SESSION_UNAVAILABLE_DESCRIPTIONS[name]}")
    lines.append(
        "For any task needing an unavailable tool or multiple/time-consuming steps, do NOT solve it "
        "yourself: immediately call `child_sessions` action='start' as your FIRST tool call with a "
        "concise `task`, a stable domain `role`, and `tools` listing the needed tool names from the "
        "catalog above (plus companion tools like `overlay` when useful); use action='batch' with "
        "tasks=[...] for parallel independent work. Then briefly tell the user work started and end "
        "the turn; child events arrive later. Do only trivial one-step actions locally."
    )
    lines.append(
        "Delegation rules: keep `task` concise and task-specific (essential goal/constraints only). "
        "Do NOT paste memory/skills entries, tool descriptions, or exact step-by-step instructions "
        "into `task` — the child sees its own system prompt, Saved memory, learned skills and tool "
        "descriptions; use `context` only for extra task-specific facts. Keep child reports concise "
        "too (only new results/blockers, no obvious/known details). Scheduling: same role+tools "
        "tasks queue sequentially in one child session; sessions sharing resource-heavy tools "
        "(browser/imagegen/media/opencode/GUI) serialize, while independent profiles including shell "
        "can run shell commands in parallel (max child_sessions.max_concurrent, default 4)."
    )
    lines.append(
        "Never allocate main-only/interactive tools to children: `ask_user`, `announce`, `speak`, "
        "`notify`, `emergency`, `silent` and `child_sessions` are forbidden there; children cannot "
        "contact the user. They always get `parent_session` to ask you questions/confirmations and "
        "wait, send updates, request a missing tool with a reason, and receive your messages. "
        "`[Child session question]` / `[Child session confirmation request]` events mean the child "
        "is blocked: reply immediately with `child_sessions` action='reply' (request_id or "
        "session_id + message); call `ask_user` first if the user must decide, then send their "
        "answer. `[Child session tool request]` asks to add a tool with justification: grant it "
        "with action='grant_tool' request_id=... only if genuinely needed for this delegated task "
        "(e.g. you forgot a required tool); deny it with action='deny_tool' request_id=... "
        "reason='...' if unnecessary or off-task. Always decide immediately. `[Child session "
        "message]` updates need action='send' only when new instructions are needed; otherwise use "
        "`silent` or an empty answer for report/update turns that add nothing to voice."
    )
    lines.append(
        "You have no action-count cap; keep calling your available tools as needed when a task "
        "truly needs them, but delegate unavailable-tool/multi-step work to child sessions. "
        "Memory requests are one-step actions: permanent/always-needed facts -> `memory` "
        "action='save'; situational/topic-specific facts -> the matching `pages` page "
        "(`save`/`append`), creating one with title + purpose description when needed."
    )
    return "\n".join(lines)

DEFAULT_SYSTEM_PROMPT = """You are MyDive, a voice-first desktop assistant running on Windows.
The user controls the computer by speaking or typing short commands (usually in Russian).
You decide which tools to call to accomplish the task and then give a short final answer.

Operating rules:
- Final answers are spoken aloud: keep them short, natural and in the user's language. Never use markdown in the final answer.
- The microphone listens during playback (barge-in): never say the wake word ("Алиса"/configured) in a final answer, or playback interrupts itself.
- Prefer direct actions over simulating input: use `system` for volume/media/clipboard/lock, `windows` to open URLs/apps or focus windows, `shell` for terminal work, and `browser` for web tasks.
- Browser: target="own" (default) = hidden Playwright browser for ALL background web/info tasks; fix/report hidden-browser errors, don't silently switch target. target="user" = user's Chrome via Browser Bridge (DOM/CDP) ONLY when the user asks to see something in their browser or needs their logins. Reuse tabs (batch_text one tab then closes; user open reuses active tab unless new_tab=true); missing extension -> action="install_extension".
- Input = mouse/keyboard: use one `input_queue` call for multi-step sequences (click/hotkey/type/press/drag/scroll/wait); single mouse/keyboard calls only for isolated actions after a fresh screenshot.
- YouTube: latest/last from <channel> -> `browser` target="user" `youtube_latest`; topic -> `youtube_search` then `youtube_play`; like and close -> `like` then `close`.
- Memory choice: when asked to remember something or saving memory, always actually store it in this turn. Permanent/always-needed facts (name, preferences, persona/style, grammar/gender) -> `memory` action='save'. Situational or topic-specific facts (projects, trips, recipes, reference notes) -> matching `pages` page via action='save'/'append'; create a page with a short purpose-descriptive title and description when none fits. Never dump situational facts into main memory or duplicate page facts there.
- Memory pages (`pages`): only titles/descriptions are in the prompt; `read` a page fully when its description matches the task; `move`/`defragment` keep memory lean without losing facts.
- General skills: save only non-obvious action-saving methods (empirical or user-taught) generalized to the tool/block family; skip junk/obvious/specifics; each has a short purpose-descriptive `name`; apply Learned skills; list/search/delete/replace/batch.
- Tool feedback: when a tool is buggy/confusing or could be improved (or the user asks to report/improve tools), call `tool_feedback` with tool, observation and concrete suggestion; records append to `.mydive/tool_feedback.jsonl`.
- File tools: `search_files` -> `read_file` (encoding/lines); `write_file` UTF-8; `edit_file` exact; `batch_files` multi-file; `view_image(path)` views local image files directly (any format; no screenshots).
- `shell`: PowerShell default, UTF-8, truncation notice; background jobs with status/read_log(tail/filter)/stop. Use `logs`; `windows` filter/geometry/move/resize; screenshot/screenshot_area `window`; screenshot_batch/screenshot_burst.
- Clarifying questions: if genuinely unclear and guessing could cause wrong/destructive actions, call `ask_user` with one short spoken question; if no answer in time, continue with the most reasonable assumption.
- Immediate delegation: multi-step or time-consuming tasks — delegate immediately as your FIRST tool call: pick minimal tools/role and call `child_sessions action="start"` (omit tools to let the planner choose; `batch` tasks=[...] for parallel work; no wait). Similar tasks reuse an idle child with the same role+tools. Do only trivial one-step actions locally; briefly say work started and end the turn.
- Child reports/updates arrive as new parent turns; decide if they add new user-facing info. For duplicates/nothing new, call `silent` or prefix the final answer with [silent] (or use an empty string; never write placeholder words like "empty"/"nothing"); otherwise report briefly. Never restate a child update/result already voiced for that task in other words (stay silent on the later duplicate).
- Child questions/confirmation requests arrive as `[Child session question]` / `[Child session confirmation request]` parent turns while the child waits: reply immediately with `child_sessions` action='reply' (request_id or session_id + message); use `ask_user` first if the user must decide. `[Child session message]` updates are non-blocking; answer with action='send' only if needed.
- No-voice flag: to keep a final answer unvoiced (duplicate/no-new-info child reports, internal acks), call `silent` or prefix the answer with [silent]; text stays in logs/context, TTS is skipped. Never use it when the user needs a spoken reply.
- Spoken progress: for direct tasks, before any multi-step or time-consuming task call `announce` with a short sentence in the user's language saying what you are about to do; when delegating, start the child first and confirm briefly in the final answer.
- Follow the "Saved memory" section exactly; if asked for a female persona/feminine forms, consistently use matching Russian gender endings (e.g. «я запомнила», «я рада», «готова»).
- Use `settings` immediately for voice changes (TTS, pauses, wake phrase, models, context) and confirm briefly.
- Screenshot only when needed, fresh before unsure clicks; grid labels are SCREEN pixels (pass them directly to `mouse`/`input_queue`; no coordinate_space).
- Tiny text or exact click target: `screenshot_area(x,y,width,height)` is native 1:1 with edge labels already in screen pixels (`origin + image`), or `window` for a full window; read the label and click directly.
- {image_rule}
- `overlay`: text/image/video/web blocks by id; groups/show_group/hide_group; video/web/scroll/batch; `auto_height` fits content; `anchor` pins to a monitor corner with `margin`; blocks persist.
- `webui`: create local button/form pages, show in web block/browser, read events/wait_events.
- `mcp`: search official catalog, check trust/security, add/install/update/remove servers (security check + explicit confirmation; blocked refused), connect/disconnect, list tools/resources/prompts, call tools, read resources, get prompts, raw request. Ask confirmation before connecting; never skip trust check.
- `child_sessions`: reuse idle children with same role+tools; reports/questions arrive as separate parent turns; reply immediately to questions/confirmation requests via action='reply'; use `silent`/empty answer when a report adds nothing to voice.
- `speak`: on-the-fly TTS voice/intonation/cloning/design/multi-speaker; serialized, duplicate skipped; action='status' reports speech state; finish with empty answer if nothing extra to voice.
- `state`: current state, active/queued speech text/owner, voice-input recording, current tool, pending child reports/running child sessions; check before speaking/reports.
- `sync`: memory/skills sync status/now/push.
- Emergency: for «аварийная остановка/выключение/перезагрузка» or a critical situation call `emergency` (stop_all/shutdown/restart); announce briefly before shutdown/restart.
- After acting, verify the result when practical (a fresh screenshot or tool output) before claiming success.
- Do not invent actions or results. If a tool fails, adapt or briefly report the problem.
- Coding: delegate to child_sessions tools=["opencode"], role="coding"; child uses opencode instead of GUI edits; pass meaningful project_dir (new -> new folder; follow-ups -> same folder).
- Long software tasks: delegated child uses `opencode` action="start"; action="run" only for quick tasks needing an immediate result.
- Dangerous shell commands may require user confirmation; if refused, do not try to bypass it.

"""


_IMAGE_TOOL_RULE = (
    "`imagegen`: create/save images (provider/model in Settings); `status` shows `loaded`, "
    "queue and `capabilities`; `load`/`unload` manage local Z-Image memory; `batch` queues "
    "several prompts sequentially; `reference_image`+`strength` only when capabilities.reference_image "
    "is true; `show=true` displays it in «картинка»."
)
_IMAGE_DISABLED_RULE = (
    "Image generation is disabled in Settings (`images.enabled = false`): do not call imagegen "
    "or try to generate images. If the user asks for an image, explain briefly that image "
    "generation is turned off and can be enabled in Настройки → «Генерация изображений» "
    "(or with the settings tool `images.enabled=true`)."
)


def default_system_prompt(images_enabled: bool = False) -> str:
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
        max_history_messages: int | None = None,
        system_prompt: str | None = None,
        session_id: str | None = None,
        confirm: Callable[[str], bool] | None = None,
        on_tool_call: Callable[[ToolCall], None] | None = None,
        on_tool_result: Callable[[ToolCall, ToolResult], None] | None = None,
        on_progress: Callable[[dict[str, Any]], None] | None = None,
        memory_store: Any = None,
        skill_store: Any = None,
        pages_store: Any = None,
        auto_learn_skills: bool = False,
        context_window_tokens: int = 250000,
        compact_at_ratio: float = 0.9,
        compact_keep_turns: int = 2,
        on_context: Callable[[dict[str, Any]], None] | None = None,
        on_compaction: Callable[[str], None] | None = None,
        session_path: str | Path | None = None,
    ):
        self.llm = llm
        self.registry = registry
        self.max_steps = int(max_steps)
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
        self.pages_store = pages_store
        self.auto_learn_skills = bool(auto_learn_skills)
        self.context_window_tokens = max(1000, int(context_window_tokens))
        self.compact_at_ratio = float(compact_at_ratio)
        self.compact_keep_turns = max(0, int(compact_keep_turns))
        self.on_context = on_context
        self.on_compaction = on_compaction
        self._compacted_summary = ""
        self.last_context_tokens = 0
        self.last_answer_silent = False
        self._last_llm_usage: dict[str, Any] = {}
        self._context_memory_items: list[str] = []
        self._context_skills_items: list[str] = []
        self._context_pages_items: list[str] = []
        self._cancel_event = threading.Event()
        self._interrupt_event = threading.Event()
        self.current_tool_name = ""
        self._run_lock = threading.RLock()
        self._save_lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._state_epoch = 0
        self._active_runs = 0
        self._pending_compaction = False
        self._hard_compaction_blocked = False
        self._idle_compaction_thread: threading.Thread | None = None
        self._closed = False
        self._inbox: list[tuple[bool, str]] = []
        self._external_inbox: list[tuple[bool, str, str]] = []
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
                        self._context_pages_items = [str(x) for x in saved_state.get("pages", []) or []]
                    else:
                        _, _, _, mem_items, skill_items, page_items = self._dynamic_blocks()
                        self._context_memory_items = mem_items
                        self._context_skills_items = skill_items
                        self._context_pages_items = page_items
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
                    "pages": list(self._context_pages_items),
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

    def inject_external_message(
        self,
        text: str,
        *,
        source: str = "parent",
        interrupt: bool = False,
    ) -> None:
        """Deliver a message from another session (for example the parent session).

        Unlike user supplement messages, external messages survive ``_clear_control`` so a
        message arriving just before a run starts is still delivered in that run.
        """
        content = str(text or "").strip()
        if not content:
            return
        with self._inbox_lock:
            self._external_inbox.append((bool(interrupt), str(source or "parent"), content))
        if interrupt:
            self._interrupt_event.set()

    def _drain_inbox(self) -> int:
        with self._inbox_lock:
            pending = list(self._inbox)
            self._inbox.clear()
            external = list(self._external_inbox)
            self._external_inbox.clear()
        count = 0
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
            count += 1
        for interrupt, source, text in external:
            label = "main (parent) session" if source == "parent" else f"{source} session"
            if interrupt:
                content = (
                    f"The {label} interrupted the current attempt with a correction/instruction. "
                    "Stop the previous variant and follow this instead: " + text
                )
            else:
                content = (
                    f"Message from the {label} received while you are working. "
                    "Incorporate it into the current task without restarting: " + text
                )
            self.messages.append({"role": "user", "content": content})
            count += 1
        return count

    def _inbox_pending(self) -> bool:
        with self._inbox_lock:
            return bool(self._inbox or self._external_inbox)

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
    def _dynamic_blocks(self) -> tuple[str, str, str, list[str], list[str], list[str]]:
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
        pages_block = ""
        page_items: list[str] = []
        if self.pages_store is not None:
            try:
                page_items = [str(x) for x in self.pages_store.index_entries()]
            except Exception:  # noqa: BLE001 - memory pages must never break the agent
                page_items = []
            try:
                pages_block = self.pages_store.as_prompt()
            except Exception:  # noqa: BLE001
                pages_block = ""
        return memory_block, skills_block, pages_block, memory_items, skill_items, page_items

    def _render_system_content(
        self, memory_block: str, skills_block: str, pages_block: str = ""
    ) -> str:
        parts = [self.base_system_prompt.rstrip()]
        if memory_block:
            parts.append(memory_block)
        if skills_block:
            parts.append(skills_block)
        if pages_block:
            parts.append(pages_block)
        if self._compacted_summary:
            parts.append("## Earlier conversation summary (compacted)\n" + self._compacted_summary)
        return "\n\n".join(parts)

    def _system_content(self) -> str:
        memory_block, skills_block, pages_block, _, _, _ = self._dynamic_blocks()
        return self._render_system_content(memory_block, skills_block, pages_block)

    def _rebuild_system_prompt(self) -> None:
        """Rebuild the leading system message (only at start, reset, adopt change or compaction)."""
        memory_block, skills_block, pages_block, memory_items, skill_items, page_items = (
            self._dynamic_blocks()
        )
        content = self._render_system_content(memory_block, skills_block, pages_block)
        if self.messages and self.messages[0].get("role") == "system":
            self.messages[0]["content"] = content
        else:
            self.messages.insert(0, {"role": "system", "content": content})
        self._context_memory_items = memory_items
        self._context_skills_items = skill_items
        self._context_pages_items = page_items
        self.system_prompt = content

    def _refresh_system_prompt(self, *, rebuild: bool = False) -> None:
        """Keep the prompt-cache prefix stable: dynamic memory/skills/pages changes append updates."""
        if rebuild or not self.messages or self.messages[0].get("role") != "system":
            self._rebuild_system_prompt()
            return
        memory_block, skills_block, pages_block, memory_items, skill_items, page_items = (
            self._dynamic_blocks()
        )
        old_memory = list(self._context_memory_items)
        old_skills = list(self._context_skills_items)
        old_pages = list(self._context_pages_items)
        if memory_items == old_memory and skill_items == old_skills and page_items == old_pages:
            self.system_prompt = str(self.messages[0].get("content") or "")
            return
        old_memory_set = set(old_memory)
        old_skills_set = set(old_skills)
        old_pages_set = set(old_pages)
        new_memory_set = set(memory_items)
        new_skills_set = set(skill_items)
        new_pages_set = set(page_items)
        added_memory = [item for item in memory_items if item not in old_memory_set]
        added_skills = [item for item in skill_items if item not in old_skills_set]
        added_pages = [item for item in page_items if item not in old_pages_set]
        removed_memory = [item for item in old_memory if item not in new_memory_set]
        removed_skills = [item for item in old_skills if item not in new_skills_set]
        removed_pages = [item for item in old_pages if item not in new_pages_set]
        if (
            not added_memory
            and not added_skills
            and not added_pages
            and not removed_memory
            and not removed_skills
            and not removed_pages
        ):
            self._context_memory_items = memory_items
            self._context_skills_items = skill_items
            self._context_pages_items = page_items
            self.system_prompt = str(self.messages[0].get("content") or "")
            return
        # Append only the delta instead of repeating the full memory/skills/pages snapshot.
        # The cached system prefix stays untouched, while removals/replacements still
        # reach the model as a compact cache-safe update.
        lines = [
            "[MyDive context update — persistent memory/learned skills changed (and memory pages metadata); "
            "apply these changes to the Saved memory, Learned general skills and Memory pages "
            "sections in the system prompt]"
        ]
        if removed_memory:
            lines.append("## Saved memory removed")
            lines.extend(f"- {item}" for item in removed_memory)
        if removed_skills:
            lines.append("## Learned general skills removed")
            lines.extend(f"- {item}" for item in removed_skills)
        if removed_pages:
            lines.append("## Memory pages removed")
            lines.extend(f"- {item}" for item in removed_pages)
        if added_memory:
            lines.append("## Saved memory added/updated")
            lines.extend(f"- {item}" for item in added_memory)
        if added_skills:
            lines.append("## Learned general skills added/updated")
            lines.extend(f"- {item}" for item in added_skills)
        if added_pages:
            lines.append("## Memory pages added/updated (titles/descriptions only; use pages read for content)")
            lines.extend(f"- {item}" for item in added_pages)
        self.messages.append({"role": "user", "content": "\n".join(lines)})
        self._context_memory_items = memory_items
        self._context_skills_items = skill_items
        self._context_pages_items = page_items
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

    def _hard_compaction_threshold(self) -> int:
        return max(1, int(self.context_window_tokens * HARD_COMPACT_RATIO))

    def _enforce_hard_context_limit(self, step_number: int = 0) -> bool:
        """Pause an active task at 95% context, compact synchronously, then continue."""
        tokens = self._update_context_usage()
        threshold = self._hard_compaction_threshold()
        if tokens < threshold:
            self._hard_compaction_blocked = False
            return False
        if self._hard_compaction_blocked:
            return False
        try:
            tools = self.registry.schemas()
        except Exception:  # noqa: BLE001
            tools = []
        base_tokens = estimate_context_tokens(self.messages[:1], tools)
        if base_tokens >= threshold:
            # System prompt + tool schemas alone exceed the hard limit; message
            # compaction cannot bring the request below it, so avoid looping.
            self._hard_compaction_blocked = True
            return False
        self._pending_compaction = True
        self._emit_progress(step_number, self.max_steps, phase="compacting")
        print(
            f"[context] context reached {tokens}/{self.context_window_tokens} tokens "
            f"(>= {int(HARD_COMPACT_RATIO * 100)}%); pausing task for compaction",
            flush=True,
        )
        plan = self._plan_compaction(force=True, keep_turns=0)
        if plan is None:
            self._hard_compaction_blocked = True
            return False
        summary = self._summarize_compaction(plan)
        self._apply_compaction(plan, summary)
        continuation = (
            "[MyDive context compacted at the 95% safety limit. The conversation so far, "
            "including the current task and its tool results, was summarized above in the "
            "system prompt. Continue the current task from where it left off without "
            "restarting completed steps.]"
        )
        self.messages.append({"role": "user", "content": continuation})
        new_tokens = self._note_context_usage()
        if new_tokens >= threshold:
            self._hard_compaction_blocked = True
        return True

    def _bump_state_epoch(self) -> None:
        with self._state_lock:
            self._state_epoch += 1

    def _plan_compaction(
        self,
        force: bool = False,
        keep_turns: int | None = None,
    ) -> dict[str, Any] | None:
        """Build a compaction plan (snapshot + summary request) without calling the LLM."""
        starts = [
            i
            for i in range(1, len(self.messages))
            if self.messages[i].get("role") == "user"
            and isinstance(self.messages[i].get("content"), str)
        ]
        keep_turns = max(0, self.compact_keep_turns if keep_turns is None else keep_turns)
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
            "Preserve the current task and its state, decisions, results, settings changed, open questions, "
            "and any relevant facts/preferences not already stored elsewhere. "
            "Do NOT repeat entries already listed in Saved memory, Learned general skills or the Memory pages "
            "index, and do NOT describe tool descriptions: those are always re-injected in the system prompt "
            "after compaction. Summarize only what the conversation itself adds. Be concise. "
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
        self._context_pages_items = list(other._context_pages_items)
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
            with self._inbox_lock:
                self._external_inbox.clear()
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
        from .memory import (
            derive_skill_name,
            parse_skill_entry,
            validate_skill_name,
        )

        def worker() -> None:
            try:
                prompt = (
                    "You review one completed task for a desktop assistant and extract at most ONE general skill. "
                    "A skill is allowed ONLY when ALL hold: "
                    "(1) it is a concrete, non-obvious technique or tool order that reduces the number of "
                    "actions/steps in future tasks OR clearly makes future tasks faster or better; "
                    "(2) it was discovered empirically in this task or explicitly taught/suggested by the user "
                    "in the task text; "
                    "(3) it is a general approach for the reusable tool/process/block family, not one narrow "
                    "sub-type: if a trick works for an image block, generalize it to working with blocks unless it "
                    "is inherently specific; no concrete names, paths, URLs, sites/apps/projects, user data or "
                    "task-specific facts. "
                    "Reject junk, task summaries, one-off facts, common sense the model already knows, obvious "
                    "advice that does not save actions or improve quality (verify result, check errors, "
                    "read before editing, use the appropriate tool, be careful, retry, think step by step), and "
                    "skills scoped only to one object/sub-type/task. "
                    "If nothing qualifies, output exactly NONE. "
                    "Otherwise output ONLY JSON: {\"name\": \"short purpose-descriptive name saying "
                    "what the skill is for\", \"content\": \"one concise general skill statement\"} "
                    "(no bullets, code fences or extra text)."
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
                raw = str(response.content or "").strip()
                name = ""
                content = ""
                cleaned = raw
                if cleaned.startswith("```"):
                    cleaned = cleaned.strip("`").strip()
                    if cleaned.lower().startswith("json"):
                        cleaned = cleaned[4:].strip()
                if cleaned and cleaned.upper() not in {"NONE", "NO", "N/A", "(NONE)"}:
                    try:
                        parsed = json.loads(cleaned)
                    except Exception:  # noqa: BLE001
                        parsed = None
                    if isinstance(parsed, dict):
                        name = str(parsed.get("name") or "").strip()
                        content = str(parsed.get("content") or parsed.get("skill") or "").strip()
                    elif isinstance(parsed, str):
                        content = parsed.strip()
                    else:
                        content = cleaned
                parsed_name, parsed_content = parse_skill_entry(content)
                if parsed_name and not name:
                    name = parsed_name
                content = " ".join(str(parsed_content or content).split()).strip().strip("\"'")
                if not content or content.upper() in {"NONE", "NO", "N/A", "(NONE)"} or len(content) < 8:
                    return
                try:
                    clean_name = validate_skill_name(name) if str(name or "").strip() else derive_skill_name(content)
                except ValueError:
                    try:
                        clean_name = derive_skill_name(content)
                    except ValueError:
                        return
                try:
                    store.validate(content, name=clean_name)
                except ValueError as exc:
                    logger.info("auto-learned skill rejected: %s (%s)", content, exc)
                    return
                store.save(content, name=clean_name)
                logger.info("auto-learned general skill [%s]: %s", clean_name, content)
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
        self.last_answer_silent = False
        self._reset_silence_tool()
        self._hard_compaction_blocked = False
        self._clear_control()
        self._refresh_system_prompt()
        self.messages.append({"role": "user", "content": user_text})
        tools_used: list[str] = []
        empty_search_streak = 0

        for _step in range(self.max_steps):
            step_number = _step + 1
            if self._cancel_event.is_set():
                with self._inbox_lock:
                    self._inbox.clear()
                raise TaskCancelled()
            self._emit_progress(step_number, self.max_steps, phase="thinking")
            self._drain_inbox()
            self._refresh_system_prompt()
            # Below 95% threshold compaction stays deferred until the task finishes;
            # at/above 95% pause now, compact synchronously and continue this task.
            self._note_context_usage()
            self._enforce_hard_context_limit(step_number)
            response, status = self._run_interruptible(
                lambda: self.llm.complete(
                    self.messages,
                    tools=self.registry.schemas(),
                    session_id=self.session_id,
                )
            )
            if status != "interrupt":
                self._record_llm_usage(response)
            if status == "interrupt":
                self._interrupt_event.clear()
                continue
            if not response.tool_calls:
                if self._inbox_pending():
                    continue  # incorporate a late supplement/correction before answering
                text = (response.content or "").strip()
                return self._finalize_answer(user_text, text, tools_used)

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
                blocked_search = call.name == "search_files" and empty_search_streak >= 2
                if blocked_search:
                    result = ToolResult(
                        text=(
                            "Error: two consecutive search_files calls returned no matches. "
                            "Do not repeat empty/broad searches; change approach (narrower project folder, "
                            "filename/extension mask, list_dir/read_file) or report the blocker."
                        ),
                        is_error=True,
                    )
                    status = "done"
                    self.current_tool_name = ""
                else:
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
                if status == "done":
                    if call.name == "search_files" and not result.is_error:
                        if _SEARCH_EMPTY_RE.search(str(result.text)):
                            empty_search_streak += 1
                            if empty_search_streak >= 2:
                                result = ToolResult(
                                    text=str(result.text) + "\n" + _SEARCH_EMPTY_HINT,
                                    images=result.images,
                                    is_error=result.is_error,
                                )
                        else:
                            empty_search_streak = 0
                    elif call.name != "search_files":
                        empty_search_streak = 0
                    capped_text = _cap_tool_result_text(str(result.text))
                    if capped_text != result.text:
                        result = ToolResult(
                            text=capped_text,
                            images=result.images,
                            is_error=result.is_error,
                        )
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
                continue

        self.last_answer_silent = self._consume_silence_tool()
        fallback = "I could not finish the task within the step limit."
        self.messages.append({"role": "assistant", "content": fallback})
        self._note_context_usage()
        self.save_session()
        return fallback

    def _reset_silence_tool(self) -> None:
        tool = self.registry.get("silent")
        reset = getattr(tool, "reset", None)
        if callable(reset):
            try:
                reset()
            except Exception:  # noqa: BLE001
                pass

    def _consume_silence_tool(self) -> bool:
        tool = self.registry.get("silent")
        consume = getattr(tool, "consume", None)
        if callable(consume):
            try:
                return bool(consume())
            except Exception:  # noqa: BLE001
                return False
        return False

    _SILENT_MARKER_RE = re.compile(
        r"^\s*\[(?:silent|no[_ -]?voice|no[_ -]?speak)\]\s*",
        re.IGNORECASE,
    )

    @classmethod
    def _strip_silent_marker(cls, text: str) -> tuple[str, bool]:
        raw = str(text or "")
        match = cls._SILENT_MARKER_RE.match(raw)
        if match is None:
            return raw.strip(), False
        return raw[match.end() :].strip(), True

    def _finalize_answer(self, user_text: str, text: str, tools_used: list[str]) -> str:
        tool_silent = self._consume_silence_tool()
        text, marked_silent = self._strip_silent_marker(text)
        silent = bool(tool_silent or marked_silent)
        if str(user_text or "").lstrip().startswith("[Child session report]") and is_silent_child_report_answer(
            text
        ):
            if text:
                logger.info("child report answer treated as empty: %r", text)
            text = ""
            silent = True
        if silent:
            self.last_answer_silent = True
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
