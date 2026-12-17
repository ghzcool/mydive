# MyDive — Agent Tools

Tools are registered in a `ToolRegistry` and exposed to the LLM as OpenAI function-calling schemas. Each tool returns a `ToolResult(text, images=[])`; images are attached to the conversation as data URLs. `Tool.close()` releases external resources (called when a voice assistant/service reloads or stops).

## Tool list

### `screenshot`
Capture the screen on demand.

- Args: `monitor` (1-based, default 1), `region` (`[x,y,w,h]`), `max_width` (default from `tools.screenshot.max_width`, 1600; `0` = original, no resize; settings offer 0/1920/1600/1280/1024/800), `grid` (bool, default from config false), `crosshair` (bool, default from config false).
- `grid=true` overlays a faint translucent pink coordinate grid every 100 screen pixels with translucent coordinate labels along the top/left edges. `crosshair=true` draws a crosshair at the current mouse cursor (Win32 `GetCursorPos`, so it appears even if the cursor is hidden) with a coordinate label.
- Returns original/returned dimensions, ratios, screen/screenshot scale factor and origin, overlay/cursor info plus JPEG image. The latest geometry is stored in a shared `ScreenMapping`; `mouse`/`input_queue` can use screenshot pixels directly with `coordinate_space="screenshot"`, or original screen pixels with `coordinate_space="screen"` (default).

### `screenshot_area`
Capture a rectangular screen area at native 1:1 resolution (no resize) for precise mouse operations with real screen coordinates or for reading tiny text.

- Args: `x`, `y`, `width`, `height` (all in original screen pixels; required, positive area inside the virtual screen bounds), optional `grid`, `crosshair` (defaults inherited from `[tools.screenshot]`; `[tools.screenshot_area]` keys override `jpeg_quality`, `grid`, `crosshair`, `grid_step`).
- Returns a JPEG at exactly `width×height` (native pixels), area origin, full screen/monitors info, `screen_x = image_x + x`, `screen_y = image_y + y` scale 1.0 mapping, cursor position relative to the area, optional faint pink 100-px coordinate grid with screen-coordinate labels along edges, and optional cursor crosshair. Updates the shared `ScreenMapping` so `mouse`/`input_queue` with `coordinate_space="screenshot"` operate on the returned area pixels directly.

### `mouse`
Cursor control via pyautogui.

- Args: `action` (`move`, `click`, `double_click`, `right_click`, `drag`, `scroll`), `x`, `y`, `to_x`, `to_y`, `button`, `clicks`, `duration`, `coordinate_space` (`screen` default or `screenshot` for the latest screenshot/screenshot_area image).

### `keyboard`
Typing and key presses.

- Args: `action` (`type`, `press`, `hotkey`), `text`, `key`, `keys`.
- `type` uses clipboard paste for Unicode (restores previous text clipboard).

### `input_queue`
Execute an ordered queue of **input (mouse and keyboard)** actions in one tool call.

- Args: `actions` (non-empty list up to 100 objects, each `{action, ...}`), `coordinate_space` (`screen` default or `screenshot`), `delay_ms` (pause between actions, default 80), `stop_on_error` (default true). Each action may override `coordinate_space`.
- Action types: mouse `move(x,y,duration)`, `click(x,y,button,clicks)`, `double_click`, `right_click`, `drag(x,y,to_x,to_y,button,duration)`, `scroll(x,y,clicks)`; keyboard `type(text)`, `press(key)`, `hotkey(keys)`; `wait(ms)`.
- Returns a per-step summary (`executed N/M actions`, errors count); `is_error` when any step failed; supports cancellation (`cancel()` event checked between actions/waits).
- Use it for predictable sequences (click → hotkey → type → Enter, select-all + type, drag, repeated clicks) instead of one model step per action. Single `mouse`/`keyboard` calls remain for actions that require inspecting a screenshot in between.

### `windows`
Window and app management.

- Args: `action` (`list`, `focus`, `minimize`, `maximize`, `restore`, `close`, `open`), `title`, `target`.
- `open` uses the default browser for URLs and `os.startfile` for apps/paths.

### `system`
Direct OS actions.

- Args: `action` (`volume`, `media`, `clipboard_get`, `clipboard_set`, `lock`), `volume_action` (`up`, `down`, `set`, `mute`, `unmute`, `toggle`, `status`), `value` 0–100, `media_action` (`play_pause`, `next`, `previous`, `stop`), `text`.

### `shell`
Run a terminal command.

- Args: `command`, `timeout_s`, `cwd`.
- Output truncated to `tools.shell.max_output_chars`. Dangerous patterns (recursive deletes, formatting, force-push, piping downloads to shell, etc.) require confirmation: text CLI prompts y/n; voice mode asks aloud «Опасное действие … Подтверди: скажи да или нет» and checks recognized yes/no words (default cancel on silence).

### `opencode`
Delegate coding work to OpenCode CLI (`opencode run --format json`).

- Args: `action` (`run`, `start`, `status`, `result`, `sessions`), `prompt`, `project_dir`, `session_id`, `new_session`, `continue_last`, `timeout_s`, `job_id`.
- Missing project directories are created under `tools.opencode.projects_root`; sessions are stored per project in `.mydive/opencode_sessions.json` and reused automatically; background jobs notify via runtime callback (printed and spoken in voice mode).

### `browser`
Two-target browser tool. `target="own"` (default) uses MyDive's own Playwright browser/profile (`.mydive/browser-profile`, hidden headless with `--mute-audio` by default; menu option «Скрытый браузер» toggles `tools.browser.headless`) for background tasks/information (weather/news lookup, search, reading page text, forms, screenshots) where the user does not need to see the browser. `target="user"` operates the user's real open Chrome browser with their profile and logins through the **MyDive Browser Bridge** extension (DOM/CDP automation via `chrome.debugger`, no mouse simulation) for visible user tasks (turn on YouTube, add product to cart, logged-in sites). If the extension is not installed/connected, the tool returns Russian setup instructions and opens the extension folder + `chrome://extensions` once so the assistant can offer to install/link it; `action="install_extension"` opens that helper explicitly.

- Config `[tools.browser]`: `headless` (default true), `channel` (`""` auto: Chrome then Edge), `profile_dir`, `timeout_ms`, `slow_mo_ms`, `bridge_port` (default 39217; extension polls 39217–39220).
- Args include `target` (`own` default / `user`), `new_tab` for user opens, and action arguments below.
- Actions (same shape for both targets where applicable):
  - `open` (`url`) — own: navigate MyDive's hidden browser page; user: open a new tab by default (`new_tab=false` navigates the active http(s) tab); returns title/URL.
  - `open_visible` (`url`) — always user target: open a new visible tab in the user's Chrome/profile (requires the extension).
  - `youtube_search` (`query`) — search YouTube and return numbered titles + URLs (stored per target for `youtube_play`).
  - `youtube_play` (`index`, default 1) — open one of the stored results in that target's browser (user target navigates the search tab to the video).
  - `youtube_latest` (`query`) — find the matching channel, open `/videos` (newest first) and the first video; fallback to top search results.
  - `like` — click the YouTube like button only if `aria-pressed` is not already true (never unlikes); confirm `aria-pressed=true` or report that sign-in may be required.
  - `text`, `click` (`selector` or `text`), `fill` (`selector`, `value`, `press_enter`), `press` (`key`), `page_screenshot` (returns JPEG attachment).
  - `close` closes the current tab; `close_browser` closes MyDive's own browser or detaches the debugger from the user's browser (leaving user tabs open). `Tool.close()` cleans up on reload/exit.
  - `install_extension` — copy/bundle the extension into `<data_dir>/chrome-extension`, open that folder and `chrome://extensions`, return installation instructions.
- Extension installation: in Chrome open `chrome://extensions`, enable Developer mode, click «Загрузить распакованное» and select `<data_dir>/chrome-extension` (for example `%LOCALAPPDATA%\MyDive\chrome-extension` or the repo `chrome-extension/` folder). The extension (`manifest.json`, `background.js`) polls `http://127.0.0.1:39217..39220/poll` and uses `tabs` + `debugger` + `alarms` permissions; CDP commands are bridged to the active user tab. Close Chrome DevTools on a tab before attaching if Chrome reports an existing debugger.

### Task control while the agent is working

While an agent turn is running, the voice runtime's interrupt monitor keeps listening for the wake phrase (parallel to LLM/tool work). All mic reads share a reentrant lock, mic read errors reopen the stream, and monitor errors are logged per-iteration without killing the monitor:

- «<wake>, стоп» (e.g. «компьютер, стоп») → `Agent.request_cancel()`: interrupts the current LLM wait or tool call, calls `Tool.cancel()` (running shell commands and OpenCode runs are terminated, browser context closed), adds synthetic tool results so history stays valid, raises `TaskCancelled`; the runtime stays silent and returns to waiting. **The wake phrase is required**: a bare «стоп» without the wake phrase is ignored (in the agent monitor, playback, and ask_user answers). The indicator red Stop button calls the same cancel path without voice. While the Windows screen is locked, wake-word commands (including stop/update) are ignored until unlock.
- «<wake>, ещё нужно …» → `Agent.inject_user_message(text, interrupt=False)`: queued as a supplement and drained before the next LLM step (or before a final answer is accepted); the current tool keeps running.
- «<wake>, не надо … вместо этого сделай …» / «<wake>, переделай …» / «<wake>, нет …» → `Agent.inject_user_message(text, interrupt=True)`: current step/tool is interrupted/cancelled and the model continues with the correction.
- `ask_user` and voice confirmation wait loops are aborted by the Stop button or a wake-word stop command.

### `memory`
Persistent memory that survives new sessions and context compaction.

- Storage: `.mydive/memory.md` (config `memory.path`), a simple markdown bullet list (untracked).
- Args: `action` (`save`, `list`, `delete`, `clear`), `content` (for save or substring delete), `index` (1-based for delete).
- The saved list is injected into the system prompt under «Saved memory (persistent across sessions)» at agent start, refreshed before every LLM step (so a save is visible immediately), and re-injected after compaction. The system prompt instructs the model to save names, preferences, persona/style and grammar-gender requests, and to follow them (e.g. feminine endings for a female persona).

### `skills`
Automatic general reusable skill memory, separate from user memory.

- Storage: `.mydive/skills.md` (config `[skills] path`), untracked markdown bullet list.
- Args: `action` (`save`, `list`, `delete`, `clear`), `content`, `index` (same shape as `memory`).
- Stores abstract, task-independent techniques/workflows/pitfalls (no names, paths, URLs, app/project specifics or user data). Injected into the system prompt under «Learned general skills (reusable across tasks)» every step, refreshed immediately after save. In addition, when `skills.auto_learn = true`, after a completed task that used tools the agent asynchronously asks the LLM for at most one general reusable skill and saves it (failure is ignored and never blocks the answer).

### `ask_user`
Ask the user a short clarifying question when the request is genuinely unclear.

- Args: `question` (string).
- Voice mode speaks the question, listens for a recorded answer for `audio.clarify_timeout_s` (default 10 s; silence/threshold configurable), and returns the recognized answer. If the user does not answer (timeout, silence, no interactive user), the tool returns a clear note to continue with the most reasonable assumption — the agent never stalls waiting for an answer. Text mode prompts on stdin; non-interactive callers get the same continue note.

### `announce`
Speak a short progress/status update while continuing the task.

- Args: `text` (short sentence in the user's language).
- Voice mode speaks it asynchronously via TTS so the user understands what is happening during long work. In addition the voice runtime automatically speaks throttled automatic progress phrases on tool calls (`voice.speak_progress`, `progress_interval_s`) and a delayed «Думаю над задачей…» announcement after `voice.progress_delay_s` if a task is still running.

### `settings`
Read/change MyDive settings by voice.

- Args: `action` (`get`, `set`), `path`, `value`, or `changes` object `{path: value}`.
- Whitelisted, validated settings: `llm.active`, provider `model`/`base_url`, `llm.max_steps` (1–20000, actions budget per request, default 200), `llm.reasoning_effort` (`""|none|minimal|low|medium|high|max`; `none` disables reasoning), `llm.max_history_messages`, `llm.context_window_tokens`, `llm.compact_at_ratio`, `llm.compact_keep_turns`; `stt.active`, `stt.local_whisper.*` (model/device/compute_type/language), `stt.openai.*` (base_url/model/language); `tts.active` (`macvox|voxcpm2|openai|sapi|piper`), `tts.macvox.*` (base_url/voice/mode/format), `tts.voxcpm2.*` (script_path/mode/device/description), `tts.openai.*` (base_url/model/voice), `tts.sapi.voice`, `tts.piper.*` (voice/model_dir/device/speaker_id/length_scale); `wake.vosk.phrase`, `wake.vosk.aliases`, `wake.vosk.model_path`; `voice.speak_replies`, `voice.language`, `voice.speak_progress`, `voice.progress_delay_s`, `voice.progress_interval_s`; `audio.input_device` (microphone name; empty = system default which follows Windows changes), `audio.silence_ms`, `audio.start_timeout_s`, `audio.clarify_timeout_s`, `audio.max_command_s`, `audio.rms_threshold`, `audio.block_ms`, `audio.pre_roll_ms`; `tools.screenshot.max_width` (0–10000, 0 = original), `tools.screenshot.grid`, `tools.screenshot.crosshair`, `tools.screenshot.grid_step`; `tools.browser.headless` (hide MyDive's own browser); `skills.auto_learn`; `desktop.pause_hotkey`, `desktop.indicator_width` (180–460), `desktop.indicator_opacity` (0.25–1.0), `desktop.indicator_auto_hide` (bool).
- Friendly aliases: `tts.voice` → active TTS provider's voice setting; `wake.phrase` → `wake.vosk.phrase`; `wake.aliases`; `audio.pause` / `audio.pause_ms` → `audio.silence_ms`; `audio.pause_after_wake` → `audio.start_timeout_s`; `context.window` → `llm.context_window_tokens`; `context.compact_at` → `llm.compact_at_ratio`.
- Changes are written to `config.toml` via tomlkit (comments preserved) and signal the runtime to reload: the desktop service/console voice loop rebuilds providers and the wake detector, preserving session history and memory. The current reply is spoken with the old components; new settings apply from the next interaction.

## Adding a tool

Subclass `Tool` in `src/mydive/tools/`, implement `name`, `description`, `parameters` (JSON Schema) and `run(**kwargs) -> ToolResult`, optionally `close()`, then register it in `BUILTIN_TOOL_CLASSES` in `tools/__init__.py`. Update this file in the same change.
