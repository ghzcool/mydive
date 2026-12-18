# MyDive — Agent Tools

Tools are registered in a `ToolRegistry` and exposed to the LLM as OpenAI function-calling schemas. Each tool returns a `ToolResult(text, images=[])`; images are attached to the conversation as data URLs. `Tool.close()` releases external resources (called when a voice assistant/service reloads or stops).

## Tool list

### `screenshot`
Capture the screen on demand.

- Args: `monitor` (1-based, default 1), `region` (`[x,y,w,h]`), `window` (optional window title substring; captures that window rectangle instead of monitor/region), `max_width` (default from `tools.screenshot.max_width`, 1600; `0` = original, no resize; settings offer 0/1920/1600/1280/1024/800), `grid` (bool, default from config false), `crosshair` (bool, default from config false).
- `grid=true` overlays a faint translucent pink coordinate grid every 100 screen pixels with translucent coordinate labels along the top/left edges. `crosshair=true` draws a crosshair at the current mouse cursor (Win32 `GetCursorPos`, so it appears even if the cursor is hidden) with a coordinate label.
- `window` uses `tools.windows.get_window_rect` (Win32 `GetWindowRect`, case-insensitive title substring, visible windows preferred); `region` and `window` are mutually exclusive.
- Returns original/returned dimensions, ratios, screen/screenshot scale factor and origin, overlay/cursor info plus JPEG image. The latest geometry is stored in a shared `ScreenMapping`; `mouse`/`input_queue` can use screenshot pixels directly with `coordinate_space="screenshot"`, or original screen pixels with `coordinate_space="screen"` (default).

### `screenshot_area`
Capture a rectangular screen area at native 1:1 resolution (no resize) for precise mouse operations with real screen coordinates or for reading tiny text.

- Args: `x`, `y`, `width`, `height` (original screen pixels; positive area inside the virtual screen bounds) OR `window` (window title substring; captures the full window rectangle in one call), optional `grid`, `crosshair` (defaults inherited from `[tools.screenshot]`; `[tools.screenshot_area]` keys override `jpeg_quality`, `grid`, `crosshair`, `grid_step`).
- Returns a JPEG at exactly `widthxheight` (native pixels), area origin, full screen/monitors info, `screen_x = image_x + x`, `screen_y = image_y + y` scale 1.0 mapping, cursor position relative to the area, optional faint pink 100-px coordinate grid with screen-coordinate labels along edges, and optional cursor crosshair. Updates the shared `ScreenMapping` so `mouse`/`input_queue` with `coordinate_space="screenshot"` operate on the returned area pixels directly. Window captures include `window='<title>'` in the result text.

### `imagegen`
Generate an image with the configured modular image provider, save it to disk and optionally show it to the user.

- Args: `action` (`generate` default, `load`, `unload`, `download`, `status`), `prompt` (required for `generate`), `negative_prompt` (local), `width`/`height` (pixels; default 512×512; any aspect ratio, total pixels width×height capped by `images.max_pixels` — requests over the budget are scaled proportionally, local Z-Image dimensions aligned to multiples of 16, oversized cloud results downscaled before saving), `steps` (local, default 9), `seed` (optional; random when omitted), `provider` (optional override `zimage`/`openrouter`; default from `images.active`), `mode` (`auto` default, `one_off`, `loaded`), `show` (bool default true), `block_id` (overlay block id, default `image-1`), `output_path` (file or directory; default `artifacts/images/<provider>-<timestamp>-seed<seed>.<ext>`).
- Local `zimage` (Z-Image-Turbo via the bundled stable-diffusion.cpp runtime, no manual runtime folder needed): `mode="one_off"` runs `sd-cli.exe` (loads model, generates, exits/unloads; good for a single image). `mode="loaded"` starts/reuses a background `sd-server.exe` holding the model in memory so each later generation is faster (use for several images/variants, then `action="unload"` frees VRAM/RAM). `mode="auto"` reuses a loaded server if running, otherwise one-off. The LLM decides the mode. `action="load"` preloads the model server; `action="download"` downloads only the selected model profile; `action="status"` returns readiness (runtime/model files/loaded server/defaults, including `max_pixels`). Model files are downloaded on demand from Hugging Face into the shared `images.zimage.models_dir` (`models`, alongside Vosk/Piper/Whisper) with resumable `.part` downloads and size/SHA-256 verification; models are never bundled in resources/installer.
- Cloud `openrouter`: calls OpenRouter Image API `POST /images` with `model` from `[images.openrouter]` and `OPENROUTER_API_KEY`; saves the returned image (PNG/JPEG/WebP); `load`/`unload`/`download` are informational no-ops.
- Returns the saved absolute path, provider, actual image dimensions, seed, mode (`one_off`/`loaded`/`cloud`), elapsed time and whether/how the overlay block displayed it. Generated images are saved automatically and not attached to the LLM conversation by this tool.
- Disable switch: `images.enabled = false` (Settings → «Генерация изображений» checkbox or `settings` tool) removes the `imagegen` tool from the agent registry and switches the system prompt to a rule that image generation is disabled, so the assistant does not attempt to generate images and instead explains that the feature is off and how to enable it. Calling an `ImagegenTool` instance directly while disabled also returns an error note without creating/loading any provider client.

### `speak`
Speak a line aloud immediately with on-the-fly voice, intonation/style, voice cloning or voice design. Used by the agent to voice several characters with different voices or to answer with a specific intonation instead of the default voice.

- Args: `action` (`speak` default, `status`, `stop`), `wait` (bool default false; wait for an active speech slot instead of skipping), `text` (string) or `turns` (list of `{text, voice?, instructions?}` objects, multi-speaker input for models that support it such as Fish Audio; do not combine with `text` or `reference_audio`), `voice` (ready voice ID or provider voice override), `instructions` (free-text delivery/intonation/voice design instructions), `model` (per-call TTS model override), `reference_audio` (voice cloning: local WAV/MP3 path or public URL, max 15 MiB), `reference_text` (optional transcript), `reference_image` (voice design / scene image: local JPEG/PNG/WebP path or public URL), `speed` (0.5–2.0 where supported; HeyGen only 1.0), `provider` (optional TTS provider override; default = active TTS provider), `play` (bool default true), `background` (bool default false; play in a background thread without blocking the task), `output_path` (WAV file path or directory to also save).
- Uses the active `TTSClient.synthesize_with_options(...)`: OpenRouter supports ready voices, `instructions`, reference audio+transcript cloning via `input_references`, image-based voice design/scene conditioning, per-call model/voice/speed, and multi-speaker `turns`; other providers accept only `voice` and return a clear error for unsupported options.
- **Global playback coordination:** `speak` uses the shared `SpeechCoordinator` (`mydive.speech`), so only one speech playback runs at a time across the main voice assistant, `speak` tool, announcements/progress, notifications and automation speech. If another speech is active and `wait=false`, playback is skipped with a clear status instead of overlapping; duplicate text already speaking or recently spoken (normalized similarity) is skipped. `action="status"` returns JSON with `speaking`, `busy`, `current_text`, `owner`, `queue` and `recently_spoken`; `action="stop"` stops this tool's player. Background playback holds the speech slot until it finishes.
- Plays the synthesized WAV immediately via `AudioPlayer` unless `play=false`; when `play=false` and no `output_path` is given, the file is auto-saved under `artifacts/audio/speech-<provider>-<timestamp>.wav`. Empty final answers are valid (`Agent.run` returns `""`, no TTS/fallback speech) and should be used when `speak` already delivered the whole reply or a child report adds nothing new. Cancellation (`Tool.cancel()`) stops playback; `close()` stops playback and closes cached TTS clients.

### `imagemagick`
Image editing with portable ImageMagick (`magick.exe`) downloaded directly from the official ImageMagick release during MyDive setup into `%LOCALAPPDATA%\MyDive\imagemagick` (no system installation; dev searches repo `imagemagick/`); auto-detected when `tools.imagemagick.magick_path = ""`.

- Args: `action` (`run` default, `info`, `convert`, `resize`, `crop`, `rotate`, `flip`, `annotate`, `composite`, `montage`, `version`), `args` (raw list of strings for `run`, passed directly to `magick.exe` without a shell), `input_path`, `input_paths`, `output_path`, `overlay_path`, `width`, `height`, `geometry`, `x`, `y`, `angle`, `axis` (`horizontal`/`vertical`/`both`), `text`, `font`, `font_size`, `color`, `background`, `gravity`, `tile`, `format`, `quality` (1–100), `strip`.
- `info` runs `magick identify -format ...` on `input_path`/`input_paths`; `convert` changes format (via output extension/`format`) with optional resize geometry/width+height, background flattening, quality/strip; `resize` uses `geometry` or width/height (aspect preserved unless geometry includes `!`/`>`/`%`); `crop` builds `WxH+X+Y` (or explicit `geometry`) and adds `+repage`; `rotate` rotates by degrees with optional background; `flip` uses `-flop`/`-flip`/both; `annotate` draws text with gravity/offset/font/size/fill/optional undercolor; `composite` overlays `overlay_path` onto `input_path` at x/y/gravity with optional overlay resize geometry; `montage` combines `input_paths` with tile/geometry/background; `version` prints `magick -version`; `run` allows any custom ImageMagick pipeline. Output parent directories are created; output files are verified; errors (nonzero exit/timeout) return stderr as a tool error. Config `[tools.imagemagick] magick_path` (empty = auto) and `timeout_s` (default 60).

### `ffmpeg`
Video/audio processing with portable FFmpeg/ffprobe downloaded directly from the upstream FFmpeg Windows build provider (BtbN FFmpeg-Builds, linked from ffmpeg.org/download.html) during MyDive setup into `%LOCALAPPDATA%\MyDive\ffmpeg` (no system installation/PATH change); auto-detected via `tools.ffmpeg.ffmpeg_path = ""` (ffprobe next to ffmpeg.exe).

- Args: `action` (`run` default, `info`, `convert`, `extract_audio`, `extract_frame`, `gif`, `trim`, `concat`, `version`), `args` (raw FFmpeg arg list for `run`, no shell), `input_path`, `input_paths`, `output_path`, `width`, `height`, `geometry` (scale expression like `1280:720`/`1280:-2`), `start_s`, `duration_s`, `end_s`, `time_s`, `fps`, `video_codec` (default `libx264`; `copy` remuxes), `audio_codec` (default `aac` for transcode; auto-selected from output extension for `extract_audio`: mp3→libmp3lame, wav→pcm_s16le, m4a→aac, ogg→libvorbis, opus→libopus, flac→flac), `crf` (default 23 for libx264/libx265/libvpx-vp9), `preset`, `bitrate`, `sample_rate`, `channels`, `quality` (extract_frame JPEG q:v 1–31 or audio VBR q:a 0–9), `format`, `no_audio`, `no_video`, `copy` (trim stream copy).
- `info` runs `ffprobe -v error -print_format json -show_format -show_streams`; `convert` transcodes/remuxes with scale/fps/`-ss`/`-t`/codecs/crf/preset/audio bitrate and no_audio/no_video; `extract_audio` strips video (`-vn`) and picks codec by extension or explicit; `extract_frame` captures one frame at `time_s` (default 0; optional scale and JPEG quality); `gif` creates a palette-optimized animated GIF (`fps`, `width`, `start_s`, `duration_s`, `-loop 0`); `trim` cuts start/end or start/duration (re-encode by default, `copy=true` for `-c copy`); `concat` joins `input_paths` with the concat demuxer and `-c copy`; `version`; `run` passes raw args prefixed with `-hide_banner` to ffmpeg.exe. Output parents auto-created; outputs verified; nonzero exit/timeouts return errors. Config `[tools.ffmpeg] ffmpeg_path`, `ffprobe_path`, `timeout_s` (default 300).

### `overlay`
Show and control on-screen overlay blocks: `kind="text"` is «Текст» (tips, numbered choice lists, explanations, styled HTML), `kind="image"` is «Картинка» (pictures), `kind="video"` is «Видео» (local/network video player), `kind="web"` is «Сайт» (embedded browser page). Blocks are frameless, always-on-top windows that the user can drag and resize manually; the agent reads back live geometry and can reposition/resize them. Block state is automatically saved to `.mydive/overlays.json` and restored after an app restart.

- Args: `action` (`show` default, `update`, `hide`, `show_group`, `hide_group`, `clear`, `list`, `get`, `list_groups`, `scroll`, `video`, `web`), `kind` (`text`/`image`/`video`/`web`, aliases like «текст»/«картинка»/«видео»/«сайт» accepted), `id` (block id; required for `update`/`get`/`scroll`/`video`/`web`, optional for `hide`/`clear`), `group` (invisible group name; never drawn on the block), `title` (header suffix), `html` (rich HTML content), `text` (plain text escaped with newlines as `<br>`), `image_path` (local image file; auto-fitted preserving aspect), `video_path` (local video file path or `http(s)`/`rtsp` URL), `url` (website http(s) URL, domain or local HTML file), `x`, `y`, `width`, `height` (screen pixels), `background` (CSS color, default dark translucent), `opacity` (0.2–1.0), `scroll` (`auto` default, `always`, `never`), `header` (bool, default true; `false` hides the title strip so content fills the block), `border` (bool, default true; `false` removes the colored frame and gives content edge-to-edge space; video fullscreen temporarily hides header and border and restores them on exit). Content layout consistently subtracts the header height and frame margins. Minimum block size is 80×80 px.
- Groups: assign `group="игры"` on `show`/`update`; group membership is metadata only and does not change the visual appearance. `action="show_group"` / `"hide_group"` with `group` show/hide all blocks in that group; `hide`, `clear`, and `list` accept a `group` filter (e.g. «скрой игровые блоки» hides only that group); `action="list_groups"` returns group names with total/visible counts. Blocks created without a group have `group=""`.
- Scrolling: `scroll="auto"` enables the vertical scrollbar only when HTML/text overflows; pure image blocks never scroll and scale with the block; `scroll="always"`/`"never"` control it explicitly. Besides mouse wheel/scrolling, the agent can scroll programmatically with `action="scroll"` (`id`, `direction` = `up`/`down`/`page_up`/`page_down`/`top`/`bottom`, `amount` in px, or absolute `position` px, or `percent` 0–100); `list`/`get` report `scroll_mode`, `scrollable`, `scroll_value` and `scroll_max`. For web blocks scrolling runs JavaScript in the page; video blocks do not scroll.
- Video blocks: `show(kind="video", video_path=..., autoplay=true, loop=false, volume=0..100, muted=false)`; the player shows a fading white action icon at bottom center and a fading progress bar with position/total/remaining time. Control playback with `action="video"`, `id`, `video_action` = `play`/`pause`/`toggle`/`stop`/`seek`/`seek_to`/`seek_by`/`seek_relative`/`volume`/`mute`/`unmute`/`fullscreen`/`status`; seek accepts `position`/`seconds` (or `percent`), relative seek accepts `delta`/`seconds`/`percent`, volume accepts `volume` 0–100, mute accepts `mute` bool (omitted toggles), fullscreen accepts `fullscreen` bool (omitted toggles). `status` returns `playing`, `paused`, `position`, `duration`, `remaining`, `position_text`, `duration_text`, `remaining_text`, `progress`, `volume`, `muted`, `fullscreen`, `loop`, `video_error` — use it to answer «сколько осталось». Clicking the video area toggles playback; double-click toggles fullscreen. Video settings (loop/volume/muted/position/URL) persist with the block.
- Website blocks: `show(kind="web", url=...)` embeds a QtWebEngine page; control it with `action="web"`, `id`, `web_action` = `navigate` (`url`), `back`, `forward`, `reload`, `stop`, `zoom` (`zoom` 0.25–3.0), `zoom_in`, `zoom_out`, `reset_zoom`, `run_js` (`script` → returns `js_result`), `click` (`selector`), `fill` (`selector` + `text`/`value`), `scroll` (`direction`/`amount`/`position`/`percent`), `status`; responses include current URL, title, loading, back/forward availability, zoom and optional JS result. URL/zoom persist with the block.
- `show`/`update`: omit `id` to create a new block (returns id like `text-1`/`image-1`/`video-1`/`web-1`) or pass an existing `id` (geometry including manual user moves/resizes is preserved unless `x/y/width/height` are given). `list` returns all blocks (optional `kind`/`group` filters) with id/kind/name/title/group/visible/x/y/width/height/header/scroll fields and kind-specific info (`image_path`, video status, web status). `get` returns one block including `html`/content preview.
- HTML rendering uses Qt rich text (`QTextDocument` subset): inline `style` for `color`, `background-color`, `font-size`, `font-family`, `font-weight`; `<b>`, `<i>`, `<u>`, `<br>`, `<p>`, `<ul>/<ol>/<li>`, `<table>`, `<img>` with local paths or `data:image/...;base64,...`; default light text on dark background. Coordinates/sizes are physical screen pixels.
- `imagegen(show=true)` reuses block `image-1` (or `block_id`) to display generated images.

### `webui`
Create local interactive web pages served by MyDive's built-in localhost server (`tools.webui.port`, default 39300, fallback free port); pages are stored in `.mydive/webui/pages` and receive an injected event shim.

- Args: `action` (`create`, `update`, `delete`, `list`, `get`, `show`, `events`, `wait_events`, `clear_events`, `status`), `id`/`page_id`, `title`, `html`, `target` (`overlay` default = web overlay block, `browser` = default system browser), `block_id`, `group`, `x`, `y`, `width`, `height`, `header`, `zoom`, `timeout_s` (wait_events, default 30, max 300), `limit`, `clear`.
- Injected JavaScript automatically POSTs events when the user clicks buttons/links/`[data-mydive-event]`, changes inputs/selects/checkboxes, or submits forms; page JS can also call `window.mydive.send(type, payload)`. Each event has `page_id`, `type`, `id`, `value`, `text`, `client_x`/`client_y`, `timestamp` (form submit value is a field map).
- `show` with `html` creates/updates a page and displays it; `events` drains queued events (optional `page_id` filter); `wait_events` blocks up to `timeout_s` until at least one event arrives or times out; `clear_events` empties the queue; `status` returns server URL/port/running/page count/pending events.
- HTTP APIs (also usable directly): `GET /health`, `GET /p/<id>`, `GET/POST /api/pages`, `GET/PUT/DELETE /api/pages/<id>`, `GET /api/events?page_id=&clear=1&limit=`, `GET /api/events/wait?page_id=&timeout=`, `POST /api/pages/<id>/event`. Server listens only on `127.0.0.1`.

### `sync`
Inspect/trigger synchronization of persistent memory and learned skills.

- Args: `action` (`status`, `sync`/`now`, `pull`, `push`), optional `files` list (`memory`, `skills`). `status` returns active provider, effective local paths and non-secret provider settings; `sync`/`now`/`pull` run pull+push via `sync_all`; `push` uploads local documents without pulling.
- Uses the active sync module configured in `[sync]` (see `docs/MODULES.md`); returns the sync report (`provider`, `ok`, per-document `action`, `error`, `conflict_path`).

### `child_sessions`
Run long, multi-step or parallel work in reusable background child sessions. Children cannot listen to or talk to the user and only report back to the parent session.

- **Immediate delegation policy:** any task with multiple steps or noticeable duration (browser/web research, weather, image/video/media work, file processing, shell/OpenCode/coding, multi-step GUI automation) must be delegated immediately by calling `start` as the parent's FIRST tool call, before announce or doing the steps in the parent; only trivial one-step actions stay local. After `start`, briefly tell the user work started and end the turn without waiting/polling — the child report arrives later as a parent event.
- `start` (requires `task` and `tools` list allocated to the child; optional `role`, `name`, `context`, `reuse=true`, `notify_parent=true`). Tool responses are compact: `start` returns only `session_id`, `id`, `name`, `role`, `state`, `running`, `allowed_tools`, `task_count`, `current_tool`, `last_error`, `last_used_at`, `messages` and `reused` (no task/history text); `list`/`list_active` return the same summary without task/result history; `cancel` is compact too. `status`/`wait` still return the session result for explicit retrieval.
- Only the listed tools are registered in the child; `ask_user`, `announce`, `speak`, `child_sessions`, unknown and disabled tools are rejected. Use a stable domain `role` and consistent tool bundle for similar tasks: e.g. `role="research"` with `["browser"]`, `role="imagegen"` with `["imagegen","overlay"]`, `role="media"` with `["ffmpeg","imagemagick"]`, `role="coding"` with `["opencode"]`, or a GUI bundle of needed screenshot/mouse/keyboard/`input_queue`/windows tools. Idle sessions with the same role + identical tool set are reused with preserved history; if a matching session is busy or none matches, a new session is created. The tool returns immediately with the child id and state.
- Child completion sends a `[Child session report]` (full result/error, no character truncation) to the parent as a queued parent event (never interrupting an active task; delivered only after quiet mic grace and never preempting a voice command). The report footer tells the parent to decide whether a spoken reply is needed: if the result duplicates something already spoken/announced or adds nothing user-facing, finish with an empty string (no text; never the word «пусто»/«empty»), which is stored and voiced as empty; otherwise report briefly and never overlap/repeat narration.
- Other actions: `list`, `list_active` (running sessions), `status` (`session_id`), `wait` (`session_id`, `timeout_s`), `cancel`/`stop` (`session_id`), `cancel_all` (stop every running child), `delete` (`session_id`, idle sessions), `clear` (all idle/error sessions). The «Активность и журнал» window has an «Активные сессии» tab with the same management table (refresh/stop/delete/clear idle); the tray menu «Активные сессии…» opens that tab.

### `read_file`
Read a text file with encoding selection and optional 1-based inclusive line range. Prefer `search_files` first to locate lines, then read only `start_line..end_line` instead of whole large files.

- Args: `path`, `encoding` (`auto` default detects BOM/UTF-8/CP1251/CP866/KOI8-R; or explicit e.g. `utf-8`, `cp1251`), `start_line`, `end_line`, `line_numbers` (bool default false).
- Returns `File`, `Encoding`, selected `Lines: start-end of total`, `Size`, `---`, content (no character truncation). Relative paths resolve under the MyDive root.

### `write_file`
Write a text file atomically (temp file in the same folder + `os.replace`), creating parent folders as needed.

- Args: `path`, `content`, `encoding` (default `utf-8`), `append` (bool default false; appends existing text then atomic-writes the full result).
- Use `edit_file` for targeted changes to existing files. Returns bytes written, resolved path, encoding and `atomic replace` confirmation.

### `edit_file`
Replace an exact substring in a text file and write atomically.

- Args: `path`, `old` (`old_string`/`find` aliases accepted), `new` (`new_string`/`replace` aliases accepted), `replace_all` (bool default false), `encoding` (`auto` default detects/preserves file encoding).
- By default `old` must occur exactly once (multiple matches raise an error with the count); `replace_all=true` replaces all. Returns replacement count and old occurrence count.

### `search_files`
Search files by filename glob mask and/or content (substring or regex) without reading whole files.

- Args: `path` (default MyDive root), `pattern` (filename glob mask default `*`, case-insensitive), `query` (or `content` alias; omit for filename-only search), `regex` (bool default false), `case_sensitive` (bool default false), `max_results` (default 200, max 5000), `include_hidden` (bool default false).
- Filename-only returns matching file paths. Content search returns `path:line_number: line` matches (skips binary files and common `.git`/`.venv`/`node_modules`/`__pycache__` folders; hidden files/folders excluded unless `include_hidden=true`). Use returned line numbers with `read_file` for targeted reading.

### `state`
Inspect lightweight runtime state before deciding whether to narrate or repeat a report.

- No required args. Returns JSON with `state` (`waiting_wake`/`listening`/`thinking`/`acting`/`speaking`), `speaking`, `current_speech`, `speech_owner`, `speech_queue`, `recording_voice_input`, `current_tool`, `pending_child_reports`, `child_sessions_running`, `active_child_sessions`, plus nested `speech` (`speaking`, `busy`, `current_text`, `owner`, `queue`, `recently_spoken`).
- Wired by `build_voice_assistant` via `StateTool`'s provider; also reports the global speech coordinator state in text/CLI runtimes.

### `logs`
Read MyDive application logs without shell commands.

- Args: `name` (`activity` default, `desktop`, `crash`, `selfcheck`, `update`), `tail` (last N lines after filtering, default 100; `0` = all), `filter` (case-insensitive substring), `case_sensitive` (bool default false), `path` (optional explicit log path relative to root or absolute).
- Reads from `<root>/logs/`; returns log path, totals (`lines_total`/`matched`/`shown` semantics: `Lines: total=..., matched=..., shown=...`) and selected lines.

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

- Args: `action` (`list`, `focus`, `minimize`, `maximize`, `restore`, `close`, `open`), `title` (case-insensitive title substring for window actions), `filter` (optional title filter for action `list`), `target` (URL/app/path for `open`).
- `list` returns the active window and title list filtered by `filter` when given. `open` uses the default browser for URLs and `os.startfile` for apps/paths. `tools.windows.get_window_rect(title)`/`find_window_by_title(title)` expose the same matching for screenshot window capture.

### `system`
Direct OS actions.

- Args: `action` (`volume`, `media`, `clipboard_get`, `clipboard_set`, `lock`), `volume_action` (`up`, `down`, `set`, `mute`, `unmute`, `toggle`, `status`), `value` 0–100, `media_action` (`play_pause`, `next`, `previous`, `stop`), `text`.

### `shell`
Run a terminal command in PowerShell (default) or cmd.exe, foreground or as a background job.

- Args: `action` (`run` default, `status`, `list`, `read_log`, `stop`), `command` (required for `run`), `timeout_s` (foreground default `tools.shell.timeout_s`), `cwd`, `shell` (`powershell` default / `cmd`; config `tools.shell.shell`), `background` (bool default false), `log_path` (background log path; default `<root>/<tools.shell.log_dir>/<job_id>.log`), `job_id` (for status/read_log/stop), `tail` (read_log last lines, default 200; 0 = all), `filter` (read_log case-insensitive substring).
- Defaults: `[tools.shell] shell = "powershell"`, `encoding = "utf-8"`, `log_dir = ".mydive/shell"`, `timeout_s = 60`, `max_output_chars = 8000`. PowerShell runs `-NoLogo -NoProfile -NonInteractive -ExecutionPolicy Bypass -Command` with `[Console]::OutputEncoding`/`$OutputEncoding` set to UTF-8 (and `> nul` normalized to `> $null`); cmd runs `chcp 65001>nul & <command>`; output decoding prefers `tools.shell.encoding`.
- Output exceeding `max_output_chars` is explicitly marked with `truncated: stdout=yes (original N chars, omitted M)` (same for stderr) and an inline `... [truncated: M chars omitted; original N chars] ...` marker; result includes `exit_code`, `stdout`, `stderr`.
- Dangerous patterns (recursive deletes, formatting, force-push, piping downloads to shell, etc.) require confirmation: text CLI prompts y/n; voice mode asks aloud «Опасное действие … Подтверди: скажи да или нет» and checks recognized yes/no words (default cancel on silence). Confirmation applies to `action="run"` command text.
- PowerShell, cmd, `taskkill` and other console child processes are launched with hidden windows (`CREATE_NO_WINDOW` + `STARTUPINFO` `SW_HIDE` via `mydive.proc`), so no console window flashes while commands run.
- Background jobs return `job_id`, `pid`, `status: running` and `log_path`; use `action="status"`, `action="list"`, `action="read_log"` (tail/filter) and `action="stop"` (process tree kill). Tool cancellation/close stops the foreground command and running background jobs too.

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

- Storage: `.mydive/memory.md` (config `memory.path`) or the chosen folder when `sync.active="folder"` (`resolve_store_paths`), a simple markdown bullet list. Editable directly in Settings → «Память и навыки»; optional cloud sync via `[sync]` modules (see `sync` tool and `docs/MODULES.md`).
- Args: `action` (`save`, `list`, `delete`, `clear`, `replace`, `search`), `content` (save text or substring match), `new_content` (replace), `index` (1-based), `id` (stable 8-hex SHA-1 id shown in list/search), `ids` / `contents` / `indices` (batch delete), `query` (search substring).
- `list`/`search` output `N. item  [id: xxxxxxxx]`. `delete` works by index, stable id, substring content, or batch `ids`/`contents`/`indices`; `replace` updates the entry selected by `id`/`index`/`content` with `new_content`; `search` filters entries case-insensitively.
- The saved list is included in the system prompt under «Saved memory (persistent across sessions)» at agent start. Later saves/deletes are appended as cache-safe delta context-update messages (only added/removed entries, never full repeated snapshots; visible immediately without rewriting the cached system prefix); the full memory snapshot is rebuilt into the system prompt after compaction and on new sessions. The system prompt instructs the model to save names, preferences, persona/style and grammar-gender requests, and to follow them (e.g. feminine endings for a female persona).

### `skills`
Automatic general reusable skill memory, separate from user memory.

- Storage: `.mydive/skills.md` (config `[skills] path`) or the folder selected by `sync.active="folder"`, markdown bullet list; editable in Settings → «Память и навыки» and syncable.
- Args: `action` (`save`, `list`, `delete`, `clear`, `replace`, `search`), `content`, `new_content`, `index`, `id`, `ids`, `contents`, `indices`, `query` (same shape as `memory`). Stable `[id: ...]` shown in list/search; batch delete and replace-by-id/key work the same way.
- Stores abstract, task-independent techniques/workflows/pitfalls (no names, paths, URLs, app/project specifics or user data). `SkillStore.save` ignores near-duplicate skills (normalized SequenceMatcher similarity ≥ 0.88) to prevent bloat. Skills are included in the initial system prompt under «Learned general skills (reusable across tasks)» and later changes are appended as compact delta context-update messages (cache-safe). When `skills.auto_learn = true`, after a completed task that used tools the agent asynchronously asks the LLM for at most one general reusable skill and saves it without character truncation (failure is ignored and never blocks the answer).

### `ask_user`
Ask the user a short clarifying question when the request is genuinely unclear.

- Args: `question` (string).
- Voice mode speaks the question, listens for a recorded answer for `audio.clarify_timeout_s` (default 10 s; silence/threshold configurable), and returns the recognized answer. If the user does not answer (timeout, silence, no interactive user), the tool returns a clear note to continue with the most reasonable assumption — the agent never stalls waiting for an answer. Text mode prompts on stdin; non-interactive callers get the same continue note.

### `announce`
Speak a short progress/status update while continuing the task.

- Args: `text` (short sentence in the user's language).
- Voice mode speaks it asynchronously via TTS so the user understands what is happening during long work. In addition the voice runtime automatically speaks throttled automatic progress phrases on tool calls (`voice.speak_progress`, `progress_interval_s`) and a delayed «Думаю над задачей…» announcement after `voice.progress_delay_s` if a task is still running.

- The voice interrupt monitor answers status questions during a running task (e.g. «что ты делаешь?», «чем занимаешься?», «как продвигается?») immediately with the last `announce` message or current tool/state phrase via asynchronous TTS, without interrupting or redirecting the agent task.
- The system prompt requires calling `announce` before starting any multi-step/time-consuming task with a concrete sentence about what is about to happen (e.g. «Сейчас поищу…», «Сейчас нарисую картинку…»), so the user is not left waiting without an explanation.
### `automations`
Create and manage scheduled tasks (`once`/`daily`/`interval`). Actions `list_active` (currently running runs), `cancel_active` (`task_id`), `cancel_all` stop active executions; `delete` also cancels an active run before removing the task. Each task has its own persistent session file `.mydive/automations/<task_id>.json` shared by all its firings; `persist_session` (bool, default true) controls whether history is kept (false = no saved session) and sessions auto-compact at the configured ratio (`automation.compact_at_ratio`, default 0.7/70%). Settings → «Автоматизация» shows each task's session status and provides «Сбросить сессию» and «Сжать сессию».

### `emergency`
Emergency application control: `action="stop_all"` stops all active processes (current task/speech, child sessions, running automations), `action="shutdown"` stops everything and quits MyDive, `action="restart"` stops everything and restarts the app. Exact voice commands «аварийная остановка», «аварийное выключение», «аварийная перезагрузка» are handled locally by the voice loop (even without an LLM); for descriptions of critical situations the agent calls this tool.

### `settings`
Read/change MyDive settings by voice.

- Args: `action` (`get`, `set`), `path`, `value`, or `changes` object `{path: value}`.
- Whitelisted, validated settings: `llm.active`, provider `model`/`base_url`, `llm.max_steps` (1–20000, actions budget per request, default 200), `llm.reasoning_effort` (`""|none|minimal|low|medium|high|max`; `none` disables reasoning), `llm.context_window_tokens`, `llm.compact_at_ratio`, `llm.compact_keep_turns`; `stt.active`, `stt.local_whisper.*` (model/device/compute_type/language), `stt.openai.*` (base_url/model/language); `tts.active` (`macvox|voxcpm2|openai|openrouter|sapi|piper`), `tts.macvox.*` (base_url/voice/mode/format), `tts.voxcpm2.*` (script_path/mode/device/description), `tts.openai.*` (base_url/model/voice), `tts.openrouter.model` (default `fish-audio/s3-pro:free`; presets `fish-audio/s3-pro:free`, `fish-audio/s2.1-pro-free:free`, `heygen/heygen-voice-1-turbo:free` or any custom model), `tts.openrouter.voice`, `tts.openrouter.instructions`, `tts.openrouter.reference_audio`, `tts.openrouter.reference_text`, `tts.openrouter.reference_image`, `tts.openrouter.speed` (0.5–2.0), `tts.openrouter.sample_rate` (8000–48000), `tts.openrouter.base_url`, `tts.openrouter.timeout_s`, `tts.sapi.voice`, `tts.piper.*` (voice/model_dir/device/speaker_id/length_scale); `wake.vosk.phrase`, `wake.vosk.aliases`, `wake.vosk.model_path`; `voice.speak_replies`, `voice.language`, `voice.speak_progress`, `voice.progress_delay_s`, `voice.progress_interval_s`; `audio.input_device` (microphone name; empty = system default which follows Windows changes), `audio.silence_ms`, `audio.start_timeout_s`, `audio.clarify_timeout_s`, `audio.max_command_s`, `audio.rms_threshold`, `audio.block_ms`, `audio.pre_roll_ms`; `tools.shell.shell` (`powershell|cmd`), `tools.shell.encoding`, `tools.shell.log_dir`, `tools.shell.timeout_s` (1-3600), `tools.shell.max_output_chars` (100-200000); `tools.screenshot.max_width` (0-10000, 0 = original), `tools.screenshot.grid`, `tools.screenshot.crosshair`, `tools.screenshot.grid_step`; `tools.browser.headless` (hide MyDive's own browser); `tools.imagemagick.magick_path` (empty = auto portable), `tools.imagemagick.timeout_s` (5–600); `tools.ffmpeg.ffmpeg_path`, `tools.ffmpeg.ffprobe_path` (empty = auto portable), `tools.ffmpeg.timeout_s` (5–3600); `images.enabled` (bool, master image-generation switch), `images.active` (`zimage|openrouter`), `images.output_dir`; `images.max_pixels` (4096–4194304, max total pixels width×height per image, default 262144 = 512×512; arbitrary aspect ratios are scaled to fit), `images.zimage.model_profile` (`q3_k_s|q4_k_s|q4_k_m`), `images.zimage.models_dir`, `images.zimage.runtime_dir` (empty = bundled runtime), `images.zimage.width`/`height` (64–4096; defaults 512), `images.zimage.steps` (1–100), `images.zimage.cfg_scale` (0–30), `images.zimage.offload_to_cpu`; `images.openrouter.base_url`, `images.openrouter.model`; `skills.auto_learn`; `memory.path`; `skills.path`; `automation.compact_at_ratio` (0.3–0.95, default 0.7); `sync.active` (`local|folder|webdav|s3|git` or custom module); `sync.on_startup`; `sync.on_change`; `sync.interval_minutes`; `sync.files`; `sync.folder.folder_path`; `sync.webdav.*`; `sync.s3.*`; `sync.git.*`; `desktop.pause_hotkey`, `desktop.indicator_width` (180–460), `desktop.indicator_opacity` (0.25–1.0), `desktop.indicator_auto_hide` (bool).
- Friendly aliases: `tts.voice` → active TTS provider's voice setting (including `tts.openrouter.voice`); `wake.phrase` → `wake.vosk.phrase`; `wake.aliases`; `audio.pause` / `audio.pause_ms` → `audio.silence_ms`; `audio.pause_after_wake` → `audio.start_timeout_s`; `context.window` → `llm.context_window_tokens`; `context.compact_at` → `llm.compact_at_ratio`. Image generation settings (including `images.enabled`, `images.active`, Z-Image model profile/folders/defaults, OpenRouter model/Base URL) and OpenRouter TTS settings (model/voice/instructions/reference audio/text/image/speed/sample rate) can also be changed by voice; selections are saved to `config.toml` and applied on the runtime reload after the reply. The `imagegen` tool downloads the selected Z-Image profile automatically on first load/generate, or `imagegen(action="download")`; `overlay` tool controls on-screen blocks (not part of `settings`); the `speak` tool uses TTS overrides on the fly without changing saved settings.
- Changes are written to `config.toml` via tomlkit (comments preserved) and signal the runtime to reload: the desktop service/console voice loop rebuilds providers and the wake detector, preserving session history and memory. The current reply is spoken with the old components; new settings apply from the next interaction.

## Adding a tool

Subclass `Tool` in `src/mydive/tools/`, implement `name`, `description`, `parameters` (JSON Schema) and `run(**kwargs) -> ToolResult`, optionally `close()`, then register it in `BUILTIN_TOOL_CLASSES` in `tools/__init__.py`. Update this file in the same change.
