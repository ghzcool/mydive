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

### `imagegen`
Generate an image with the configured modular image provider, save it to disk and optionally show it to the user.

- Args: `action` (`generate` default, `load`, `unload`, `download`, `status`), `prompt` (required for `generate`), `negative_prompt` (local), `width`/`height` (pixels; default 512×512; any aspect ratio, total pixels width×height capped by `images.max_pixels` — requests over the budget are scaled proportionally, local Z-Image dimensions aligned to multiples of 16, oversized cloud results downscaled before saving), `steps` (local, default 9), `seed` (optional; random when omitted), `provider` (optional override `zimage`/`openrouter`; default from `images.active`), `mode` (`auto` default, `one_off`, `loaded`), `show` (bool default true), `block_id` (overlay block id, default `image-1`), `output_path` (file or directory; default `artifacts/images/<provider>-<timestamp>-seed<seed>.<ext>`).
- Local `zimage` (Z-Image-Turbo via the bundled stable-diffusion.cpp runtime, no manual runtime folder needed): `mode="one_off"` runs `sd-cli.exe` (loads model, generates, exits/unloads; good for a single image). `mode="loaded"` starts/reuses a background `sd-server.exe` holding the model in memory so each later generation is faster (use for several images/variants, then `action="unload"` frees VRAM/RAM). `mode="auto"` reuses a loaded server if running, otherwise one-off. The LLM decides the mode. `action="load"` preloads the model server; `action="download"` downloads only the selected model profile; `action="status"` returns readiness (runtime/model files/loaded server/defaults, including `max_pixels`). Model files are downloaded on demand from Hugging Face into the shared `images.zimage.models_dir` (`models`, alongside Vosk/Piper/Whisper) with resumable `.part` downloads and size/SHA-256 verification; models are never bundled in resources/installer.
- Cloud `openrouter`: calls OpenRouter Image API `POST /images` with `model` from `[images.openrouter]` and `OPENROUTER_API_KEY`; saves the returned image (PNG/JPEG/WebP); `load`/`unload`/`download` are informational no-ops.
- Returns the saved absolute path, provider, actual image dimensions, seed, mode (`one_off`/`loaded`/`cloud`), elapsed time and whether/how the overlay block displayed it. Generated images are saved automatically and not attached to the LLM conversation by this tool.
- Disable switch: `images.enabled = false` (Settings → «Генерация изображений» checkbox or `settings` tool) removes the `imagegen` tool from the agent registry and switches the system prompt to a rule that image generation is disabled, so the assistant does not attempt to generate images and instead explains that the feature is off and how to enable it. Calling an `ImagegenTool` instance directly while disabled also returns an error note without creating/loading any provider client.

### `speak`
Speak a line aloud immediately with on-the-fly voice, intonation/style, voice cloning or voice design. Used by the agent to voice several characters with different voices or to answer with a specific intonation instead of the default voice.

- Args: `text` (string) or `turns` (list of `{text, voice?, instructions?}` objects, multi-speaker input for models that support it such as Fish Audio; do not combine with `text` or `reference_audio`), `voice` (ready voice ID or provider voice override), `instructions` (free-text delivery/intonation/voice design instructions), `model` (per-call TTS model override, e.g. `heygen/heygen-voice-1-turbo:free`, `fish-audio/s2.1-pro-free:free`, any OpenRouter speech model), `reference_audio` (voice cloning: local WAV/MP3 path or public URL, max 15 MiB), `reference_text` (optional transcript of reference_audio), `reference_image` (voice design / scene image: local JPEG/PNG/WebP path or public URL), `speed` (0.5–2.0 where supported; HeyGen only 1.0), `provider` (optional TTS provider override, e.g. `openrouter`; default = active TTS provider from Settings), `play` (bool default true), `output_path` (WAV file path or directory to also save).
- Uses the active `TTSClient.synthesize_with_options(...)`: OpenRouter supports all options (ready voices, `instructions`, reference audio+transcript cloning via `input_references`, image-based voice design/scene conditioning, per-call model/voice/speed, and multi-speaker `turns`); other providers accept only `voice` and return a clear error for unsupported options.
- Plays the synthesized WAV immediately via `AudioPlayer` unless `play=false`; when `play=false` and no `output_path` is given, the file is auto-saved under `artifacts/audio/speech-<provider>-<timestamp>.wav`. `speak` tool description tells the model to end with an empty final answer when speak delivers the whole reply so the default voice does not repeat it. Cancellation (`Tool.cancel()`) stops playback; `close()` stops playback and closes cached TTS clients.

### `imagemagick`
Image editing with portable ImageMagick (`magick.exe`) downloaded directly from the official ImageMagick release during MyDive setup into `%LOCALAPPDATA%\MyDive\imagemagick` (no system installation; dev searches repo `imagemagick/`); auto-detected when `tools.imagemagick.magick_path = ""`.

- Args: `action` (`run` default, `info`, `convert`, `resize`, `crop`, `rotate`, `flip`, `annotate`, `composite`, `montage`, `version`), `args` (raw list of strings for `run`, passed directly to `magick.exe` without a shell), `input_path`, `input_paths`, `output_path`, `overlay_path`, `width`, `height`, `geometry`, `x`, `y`, `angle`, `axis` (`horizontal`/`vertical`/`both`), `text`, `font`, `font_size`, `color`, `background`, `gravity`, `tile`, `format`, `quality` (1–100), `strip`.
- `info` runs `magick identify -format ...` on `input_path`/`input_paths`; `convert` changes format (via output extension/`format`) with optional resize geometry/width+height, background flattening, quality/strip; `resize` uses `geometry` or width/height (aspect preserved unless geometry includes `!`/`>`/`%`); `crop` builds `WxH+X+Y` (or explicit `geometry`) and adds `+repage`; `rotate` rotates by degrees with optional background; `flip` uses `-flop`/`-flip`/both; `annotate` draws text with gravity/offset/font/size/fill/optional undercolor; `composite` overlays `overlay_path` onto `input_path` at x/y/gravity with optional overlay resize geometry; `montage` combines `input_paths` with tile/geometry/background; `version` prints `magick -version`; `run` allows any custom ImageMagick pipeline. Output parent directories are created; output files are verified; errors (nonzero exit/timeout) return stderr as a tool error. Config `[tools.imagemagick] magick_path` (empty = auto) and `timeout_s` (default 60).

### `ffmpeg`
Video/audio processing with portable FFmpeg/ffprobe downloaded directly from the upstream FFmpeg Windows build provider (BtbN FFmpeg-Builds, linked from ffmpeg.org/download.html) during MyDive setup into `%LOCALAPPDATA%\MyDive\ffmpeg` (no system installation/PATH change); auto-detected via `tools.ffmpeg.ffmpeg_path = ""` (ffprobe next to ffmpeg.exe).

- Args: `action` (`run` default, `info`, `convert`, `extract_audio`, `extract_frame`, `gif`, `trim`, `concat`, `version`), `args` (raw FFmpeg arg list for `run`, no shell), `input_path`, `input_paths`, `output_path`, `width`, `height`, `geometry` (scale expression like `1280:720`/`1280:-2`), `start_s`, `duration_s`, `end_s`, `time_s`, `fps`, `video_codec` (default `libx264`; `copy` remuxes), `audio_codec` (default `aac` for transcode; auto-selected from output extension for `extract_audio`: mp3→libmp3lame, wav→pcm_s16le, m4a→aac, ogg→libvorbis, opus→libopus, flac→flac), `crf` (default 23 for libx264/libx265/libvpx-vp9), `preset`, `bitrate`, `sample_rate`, `channels`, `quality` (extract_frame JPEG q:v 1–31 or audio VBR q:a 0–9), `format`, `no_audio`, `no_video`, `copy` (trim stream copy).
- `info` runs `ffprobe -v error -print_format json -show_format -show_streams`; `convert` transcodes/remuxes with scale/fps/`-ss`/`-t`/codecs/crf/preset/audio bitrate and no_audio/no_video; `extract_audio` strips video (`-vn`) and picks codec by extension or explicit; `extract_frame` captures one frame at `time_s` (default 0; optional scale and JPEG quality); `gif` creates a palette-optimized animated GIF (`fps`, `width`, `start_s`, `duration_s`, `-loop 0`); `trim` cuts start/end or start/duration (re-encode by default, `copy=true` for `-c copy`); `concat` joins `input_paths` with the concat demuxer and `-c copy`; `version`; `run` passes raw args prefixed with `-hide_banner` to ffmpeg.exe. Output parents auto-created; outputs verified; nonzero exit/timeouts return errors. Config `[tools.ffmpeg] ffmpeg_path`, `ffprobe_path`, `timeout_s` (default 300).

### `overlay`
Show and control on-screen HTML overlay blocks: `kind="text"` is «текст» (tips, numbered choice lists, explanations, styled text) and `kind="image"` is «картинка» (pictures). Blocks are frameless, always-on-top windows that the user can drag and resize manually; the agent reads back live geometry and can reposition/resize them.

- Args: `action` (`show` default, `update`, `hide`, `list`, `get`, `clear`), `kind` (`text`/`image`, aliases like «текст»/«картинка» accepted), `id` (block id; required for `update`/`get`, optional for `hide`/`clear`), `title` (header suffix), `html` (rich HTML content), `text` (plain text escaped with newlines as `<br>`), `image_path` (local image file; recommended for `image` blocks; auto-fitted preserving aspect), `x`, `y`, `width`, `height` (screen pixels), `background` (CSS color, default dark `#11161f`), `opacity` (0.2–1.0, default 0.94), `scroll` (`auto` default, `always`, `never`), `header` (bool, default true; `false` hides the «Текст»/«Картинка» title strip so content fills the block). Minimum block size is 80×80 px.
- Scrolling is optional and automatic by default: `scroll="auto"` enables a styled vertical scrollbar (mouse wheel and draggable scrollbar) only when HTML/text or mixed content exceeds the block height; short content shows no scrollbar; a pure image block (`image_path`) never scrolls and always scales the image to fit the current block size (resizing the block resizes the picture); `scroll="always"` keeps the vertical scrollbar for HTML content even when short; `scroll="never"` hides it and ignores wheel scrolling. `header=false` removes the title strip (content uses the full height; useful for tight image/tooltip blocks). `list`/`get` include `header`, `scroll_mode` and `scrollable`.
- `show`: omit `id` to create a new block (returns id `text-N`/`image-N`; multiple blocks coexist independently) or pass an existing `id` to replace content and optionally geometry; existing geometry (including manual user moves/resizes) is preserved when geometry args are omitted. Content required for a new block (`html`, `text`, or `image_path`).
- `update`: update an existing block by `id` (content and/or geometry, optionally `background`/`opacity`/`title`). `hide`: hide one block by `id`, or all blocks of `kind` when only `kind` is given (e.g. user says «убери картинку»), or all blocks with neither. `clear`: remove block(s) and close their windows. `list`: return all blocks (optional `kind` filter) as id/kind/name/title/visible/x/y/width/height/has_image/image_path/content_preview in physical screen pixels. `get`: return one block with full `html` (truncated to 8000 chars) and current geometry.
- HTML rendering uses Qt rich text (`QTextDocument` subset): inline `style` for `color`, `background-color`, `font-size`, `font-family`, `font-weight`; `<b>`, `<i>`, `<u>`, `<br>`, `<p>`, `<ul>/<ol>/<li>`, `<table>`, `<img>` with local paths or `data:image/...;base64,...` (resources are embedded/registered before rendering); default text color light `#F3F6FA` on the dark block background (set `background="#ffffff"` and inline dark text colors for light blocks). Geometry `x/y/width/height` is in physical screen pixels (converted via devicePixelRatio); `list`/`get` always reports the current geometry after user dragging/resizing. In non-desktop CLI mode the tool returns an «overlay unavailable» error.
- Used by the agent for choices/options it offers and hints near UI elements; users can refer to «покажи текст» / «убери картинку». `imagegen(show=true)` reuses block `image-1` (or `block_id`) to display generated images.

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
- Whitelisted, validated settings: `llm.active`, provider `model`/`base_url`, `llm.max_steps` (1–20000, actions budget per request, default 200), `llm.reasoning_effort` (`""|none|minimal|low|medium|high|max`; `none` disables reasoning), `llm.max_history_messages`, `llm.context_window_tokens`, `llm.compact_at_ratio`, `llm.compact_keep_turns`; `stt.active`, `stt.local_whisper.*` (model/device/compute_type/language), `stt.openai.*` (base_url/model/language); `tts.active` (`macvox|voxcpm2|openai|openrouter|sapi|piper`), `tts.macvox.*` (base_url/voice/mode/format), `tts.voxcpm2.*` (script_path/mode/device/description), `tts.openai.*` (base_url/model/voice), `tts.openrouter.model` (default `fish-audio/s3-pro:free`; presets `fish-audio/s3-pro:free`, `fish-audio/s2.1-pro-free:free`, `heygen/heygen-voice-1-turbo:free` or any custom model), `tts.openrouter.voice`, `tts.openrouter.instructions`, `tts.openrouter.reference_audio`, `tts.openrouter.reference_text`, `tts.openrouter.reference_image`, `tts.openrouter.speed` (0.5–2.0), `tts.openrouter.sample_rate` (8000–48000), `tts.openrouter.base_url`, `tts.openrouter.timeout_s`, `tts.sapi.voice`, `tts.piper.*` (voice/model_dir/device/speaker_id/length_scale); `wake.vosk.phrase`, `wake.vosk.aliases`, `wake.vosk.model_path`; `voice.speak_replies`, `voice.language`, `voice.speak_progress`, `voice.progress_delay_s`, `voice.progress_interval_s`; `audio.input_device` (microphone name; empty = system default which follows Windows changes), `audio.silence_ms`, `audio.start_timeout_s`, `audio.clarify_timeout_s`, `audio.max_command_s`, `audio.rms_threshold`, `audio.block_ms`, `audio.pre_roll_ms`; `tools.screenshot.max_width` (0-10000, 0 = original), `tools.screenshot.grid`, `tools.screenshot.crosshair`, `tools.screenshot.grid_step`; `tools.browser.headless` (hide MyDive's own browser); `tools.imagemagick.magick_path` (empty = auto portable), `tools.imagemagick.timeout_s` (5–600); `tools.ffmpeg.ffmpeg_path`, `tools.ffmpeg.ffprobe_path` (empty = auto portable), `tools.ffmpeg.timeout_s` (5–3600); `images.enabled` (bool, master image-generation switch), `images.active` (`zimage|openrouter`), `images.output_dir`; `images.max_pixels` (4096–4194304, max total pixels width×height per image, default 262144 = 512×512; arbitrary aspect ratios are scaled to fit), `images.zimage.model_profile` (`q3_k_s|q4_k_s|q4_k_m`), `images.zimage.models_dir`, `images.zimage.runtime_dir` (empty = bundled runtime), `images.zimage.width`/`height` (64–4096; defaults 512), `images.zimage.steps` (1–100), `images.zimage.cfg_scale` (0–30), `images.zimage.offload_to_cpu`; `images.openrouter.base_url`, `images.openrouter.model`; `skills.auto_learn`; `desktop.pause_hotkey`, `desktop.indicator_width` (180–460), `desktop.indicator_opacity` (0.25–1.0), `desktop.indicator_auto_hide` (bool).
- Friendly aliases: `tts.voice` → active TTS provider's voice setting (including `tts.openrouter.voice`); `wake.phrase` → `wake.vosk.phrase`; `wake.aliases`; `audio.pause` / `audio.pause_ms` → `audio.silence_ms`; `audio.pause_after_wake` → `audio.start_timeout_s`; `context.window` → `llm.context_window_tokens`; `context.compact_at` → `llm.compact_at_ratio`. Image generation settings (including `images.enabled`, `images.active`, Z-Image model profile/folders/defaults, OpenRouter model/Base URL) and OpenRouter TTS settings (model/voice/instructions/reference audio/text/image/speed/sample rate) can also be changed by voice; selections are saved to `config.toml` and applied on the runtime reload after the reply. The `imagegen` tool downloads the selected Z-Image profile automatically on first load/generate, or `imagegen(action="download")`; `overlay` tool controls on-screen blocks (not part of `settings`); the `speak` tool uses TTS overrides on the fly without changing saved settings.
- Changes are written to `config.toml` via tomlkit (comments preserved) and signal the runtime to reload: the desktop service/console voice loop rebuilds providers and the wake detector, preserving session history and memory. The current reply is spoken with the old components; new settings apply from the next interaction.

## Adding a tool

Subclass `Tool` in `src/mydive/tools/`, implement `name`, `description`, `parameters` (JSON Schema) and `run(**kwargs) -> ToolResult`, optionally `close()`, then register it in `BUILTIN_TOOL_CLASSES` in `tools/__init__.py`. Update this file in the same change.
