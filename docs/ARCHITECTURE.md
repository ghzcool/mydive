# MyDive — Architecture

## High-level components

```
microphone ──► WakeWordDetector ──► VAD/Endpointer ──► AudioClip
                                                         │
                                                         ▼
                                              STTClient.transcribe()
                                                         │ text
                                                         ▼
User command ─────────────────────────────────────► Agent.run()
                                                         │
                                           ┌─────────────┴─────────────┐
                                           ▼                           ▼
                                    LLMClient.complete()        ToolRegistry
                                    (OpenCode / OpenRouter /    (screenshot, mouse/input_queue,
                                     local OpenAI-compatible)    keyboard, windows, system, shell,
                                           ▲                     opencode, browser, imagegen,
                                           │                     overlay, speak, webui, sync,
                                           │                     child_sessions, memory, skills,
                                           │                     ask_user, announce, settings, automations)
                                           └──── tool results + screenshots ───┘
                                                         │ final text
                                                         ▼
                                              TTSClient.synthesize()
                                                         │ WAV bytes
                                                         ▼
                                               AudioPlayer ──► speakers
```

## Voice loop state machine

1. `idle` — open the microphone stream and feed 16 kHz mono int16 chunks to the wake-word detector.
2. Wake word recognized (default «компьютер») — reset the detector and switch to command recording.
3. `recording` — accumulate audio (with a small pre-roll). Speech start is detected by RMS energy; recording finishes after `silence_ms` of silence following speech, or after `max_command_s`.
4. `transcribing` — run the active `STTClient` on the recorded clip.
5. `thinking/acting` — run `Agent.run(text)` (LLM + tools loop). The microphone stream is closed while processing and speaking, so the assistant does not hear itself.
6. `speaking` — split the answer into sentence/clause chunks (short first chunk for fast start, bounded follow-up chunks), synthesize the next chunk on a worker thread while the current chunk plays, and play chunks strictly one after another (each `play_wav_bytes` call completes before the next chunk starts). If `voice.speak_replies` is false, answers are only printed.
7. Back to `idle`.

Text mode (`mydive chat`, `mydive ask`) bypasses steps 1–4 and the player: the same `Agent` is used directly.

The runtime emits state events through callbacks: `waiting_wake` → `listening` → `thinking` (STT/LLM) → `acting` (with tool name on each tool call) → `thinking` → `speaking` → `waiting_wake`; `paused`/`error` come from the desktop service. `should_continue` is checked between audio blocks (~50 ms) so pause/stop takes effect without waiting for a command.

**Ask-user and progress interactions:** `ask_user` and voice confirmation temporarily suspend the agent interrupt monitor (mic lock), speak the question and record an answer with a timed endpointer whose elapsed wait is reported via `on_wait_progress` for the indicator bar. Spoken progress updates (`announce` and automatic tool/thinking phrases) are played asynchronously under the speech lock.

**Barge-in:** while an answer is spoken, `_speak_interruptible` plays WAV audio in a worker thread and keeps the microphone open feeding the wake detector. The answer is split into chunks (`split_speech_chunks`): a synthesis worker prepares the next chunk while the current chunk is playing (bounded queue), and the playback worker plays each chunk to completion before starting the next; first chunk is kept short (~90 chars) to reduce initial TTS latency, later chunks up to ~220 chars. When the wake word is heard, `player.stop()` immediately stops sounddevice playback, the runtime switches to `listening`, records the next utterance until silence, and either handles a stop word locally («стоп», «остановись», etc.) or processes the new command as another turn in the same agent session (no need to wait for the previous answer to finish). Background notification speech is stopped the same way when the wake word is detected in the listen loop. The system prompt forbids the model from saying the wake word in answers to prevent self-interruption.

**Child-session reports as queued parent events:** background child sessions report results through `DesktopController._on_child_session_report` → `AssistantService.enqueue_parent_event` → `VoiceAssistant.enqueue_parent_event`. The report is queued and never interrupts a running task/speech. `VoiceAssistant._listen_command` checks the queue while waiting for the wake word and returns an event marker (`PARENT_EVENT_MARK`); `run_once` processes it as a parent turn through the normal agent/TTS pipeline (skipping wake-word stripping/transcript echo). Pending events are kept in `AssistantService` across reloads/restarts and flushed into the new assistant.

**Settings reload:** `settings` tool → `save_settings(config.toml)` → `_on_settings_changed` sets `assistant.reload_requested = True`. The desktop service / console voice loop closes the assistant, reloads `Config`, rebuilds providers+agent, calls `adopt_session(previous_agent)` to preserve messages/summary, and continues listening. Tools are closed via `VoiceAssistant.close()` → `Agent.close()` → `ToolRegistry.close()` (e.g. Playwright browser shutdown).

## Windows desktop layer

`src/mydive/desktop/` adds a Qt6 tray application around the voice runtime:

- `AssistantService` runs `VoiceAssistant.run_once()` in a daemon thread with pause/resume/stop/restart; Qt signals marshal its callbacks to the main thread.
- `IndicatorWindow` paints the current state (pulsing dot + Russian label), a temporary notice override (green pulsing dot + «Готов слушать» on startup ready), a right-side action counter badge (`used/total` from `Agent.on_progress`), Journal and red Stop buttons (emitting `log_requested`/`stop_requested`), and a bottom bar that shows timed-wait progress while waiting or the session context fill (green/orange/red) otherwise; `state.py` maps runtime states to labels/colors.
- Startup readiness: `VoiceAssistant._listen_command` emits `on_ready` once after `_open_mic`/`_flush_mic`/`wake.reset`; `AssistantService` forwards it through the Qt bridge; `DesktopController._on_ready_to_listen` shows the indicator with the notice for `desktop.indicator_ready_delay_ms`, schedules fade-out over `desktop.indicator_fade_ms` (when auto-hide is enabled), and clears the notice after hold+fade; initial `_apply_state(..., initial=True)` keeps the auto-hide indicator hidden until this event.
- `LogWindow` shows current state/context plus «Очистить контекст» and «Сжать контекст» buttons (signals wired by the controller to `AssistantService.clear_context()/compact_context()` worker threads, serialized with `Agent._run_lock`). The desktop menu has a checkable «Скрытый браузер» action persisting `tools.browser.headless` and restarting the service.
- `AssistantService.request_cancel()` forwards the indicator Stop request to `VoiceAssistant.request_cancel()` (sets stop event, stops playback, calls `Agent.request_cancel()`); `VoiceAssistant` checks the stop event in ask-user/confirmation loops, endpointer reads and answer playback.
- `SettingsDialog` edits `config.toml` via `tomlkit`, writes entered API keys only to the local `.env`, and toggles HKCU Run autostart; saving restarts hotkey monitoring and the voice service.
- `DesktopController` owns the tray icon/menu (state, context %, settings, indicator visibility, pause/resume, quit), indicator, settings dialog, global pause hotkey monitor and service lifecycle; a Windows mutex prevents multiple instances.
- Frozen build: `frozen.py` resolves `%LOCALAPPDATA%\MyDive` as the writable root (config, .env, models, logs, `.mydive`); `selfcheck.py` validates bundled imports/models. `packaging/` holds the PyInstaller entry/spec; `installer/mydive.iss` is the Inno Setup script; `scripts/build_installer.ps1` produces `dist\installer\MyDiveSetup-<version>.exe`. See `docs/DESKTOP.md` and `docs/INSTALLER.md`.

## Agent loop

- The agent keeps an OpenAI-format message history (system prompt + recent turns).
- Each step sends messages and tool schemas to `LLMClient.complete()`.
- If the model returns tool calls, each call is parsed and executed through `ToolRegistry`; results are appended as `tool` messages.
- Screenshots returned by a tool are attached as a follow-up `user` message containing an `image_url` data URL (broad compatibility with OpenAI-compatible vision models, including tool-message restrictions).
- The loop ends when the model returns a final answer without tool calls, or when `llm.max_steps` is reached (default 200, allowed 1–20000). Each loop step emits `on_progress` with `{used, total, max_steps, phase, tool}` for the indicator.
- Memory and skills: `MemoryStore` (`.mydive/memory.md`) and `SkillStore` (`.mydive/skills.md`) are injected into the system message and refreshed before every LLM call, so `memory`/`skills` saves are visible immediately; both are re-injected after compaction and on new sessions. When `skills.auto_learn` is on and a task used tools, the agent launches a background LLM extraction of at most one abstract reusable skill (no task specifics) and saves it.
- Memory/skills sync: `build_agent`, `build_default_registry` (memory/skills tools), `ChildSessionManager` and the Settings memory editor resolve paths via `sync.resolve_store_paths(cfg)` so a `folder` sync module can store `memory.md`/`skills.md` directly in a cloud-synced folder (existing `.mydive` files are copied on first use). Remote providers (`webdav`, `s3`, `git`) keep local files and mirror them with `sync.manager` (`.mydive/sync_state.json` hashes; startup pull/push, background push on document change, periodic desktop timer; conflict copy `<name>.sync-conflict-<timestamp>.md`). `MemoryStore`/`SkillStore` accept an `on_change` callback that schedules async pushes.
- Background child sessions: `ChildSessionManager` (`child_sessions.py`) creates/reuses `ChildSession` workers. Each child Agent gets a restricted `ToolRegistry` built by `build_default_registry(..., only=allocated_tools)` (interactive tools `ask_user`/`announce`/`speak`/`child_sessions` rejected), a child-only system prompt without user interaction callbacks, `confirm=False`, and its own persisted conversation `.mydive/child_sessions/<id>.json`. Reuse matches idle sessions with the same role and tool set; a busy matching session or no match creates a new session. Metadata lives in `.mydive/child_sessions.json` and survives restarts. Reports are delivered to the parent event queue. The system prompt and `child_sessions` tool require immediate delegation (first tool call) for multi-step or time-consuming tasks with only the needed tools and a stable domain role/tool bundle; similar tasks reuse the same idle child and its history, while trivial one-step actions stay in the parent; after starting a child the parent briefly announces/confirms and finishes without waiting/polling.
- Local web UI pages: `webui.WebUIServer` serves LLM-created pages from `.mydive/webui/pages` over a localhost threaded HTTP server with event feedback APIs and an injected JS event shim; `WebUITool` creates/updates/shows pages (web overlay block or system browser) and reads/waits for click/change/submit/custom events.
- User guide: `guide.py` finds `docs/user_guide/index.html` (bundled in the frozen app) and opens it via Qt desktop services; tray/indicator menu and Settings About tab expose it.
- Clarify/announce: `ask_user` and `announce` tools call runtime callbacks wired by `build_agent`/`build_voice_assistant`. `ask_user` speaks a question and waits up to `audio.clarify_timeout_s`, always returning control to the agent even without an answer; `announce` and automatic throttled progress speech tell the user what is happening during long work.
- Screenshot coordinate mapping: `ScreenshotTool` updates a shared `ScreenMapping` (origin, scale, returned size); `ScreenshotAreaTool` (`screenshot_area`) captures an arbitrary `x,y,width,height` rectangle with no resize and scale 1.0, updating the same shared mapping; `mouse`/`input_queue` translate `coordinate_space="screenshot"` coordinates via that mapping. Screenshot/area overlays (`grid`, `crosshair`) are drawn with PIL (native 1:1 for area shots).
- Image generation: `images/` provides an `ImageClient` module category (`mydive.images`, built-ins `zimage` and `openrouter`, factory `create_image_client(cfg)`). `ImagegenTool` lazily creates/caches the active (or overridden) provider client, applies the `images.max_pixels` budget (default 262144 = 512×512; default local dimensions 512×512, arbitrary aspect ratios scaled proportionally to fit, oversized cloud results downscaled with PIL), calls `generate(prompt, width/height/steps/seed/negative_prompt/mode)`, saves the returned bytes under `images.output_dir` (`artifacts/images`) with an atomic replace, and optionally shows the saved file in the «картинка» overlay. The stable-diffusion.cpp runtime is bundled inside the app (`_internal/sdcpp`, staged from `packaging/sdcpp` by `scripts/build_installer.ps1`; `find_runtime_dir` checks an explicit `runtime_dir` and bundled candidates automatically when it is empty). Local `ZImageClient` runs `sd-cli.exe` for `one_off` generations (temporary output file read back, logs written, cancel kills the process, model unloaded on exit) or `sd-server.exe` for `loaded`/`auto` generations (`--listen-ip 127.0.0.1 --listen-port <free>` plus model/DLL paths and sampler defaults; polls `/sdapi/v1/options` until ready; POST `/sdapi/v1/txt2img` with prompt/negative_prompt/steps/width/height/cfg_scale/sampler_name/scheduler/seed; decodes `images[0]` base64 PNG; `/sdapi/v1/interrupt` for cancel; `unload_model` terminates the server and closes its log; `close()` unloads on tool reload/exit). Model files are resolved by `zimage_models.py` in the shared `models_dir` (default `models`, alongside Vosk/Piper/Whisper): selectable profiles (`q3_k_s`, `q4_k_s` default, `q4_k_m`) with component URLs/sizes/SHA-256 for diffusion, Qwen3-4B text encoder and FLUX VAE; missing files download in a daemon thread into `.part` files (HTTP Range resume, 1 MiB streaming, size + SHA-256 verification, atomic rename, error state surfaced to Settings/tool). `OpenRouterImageClient` POSTs to `<base_url>/images` with `Authorization: Bearer <OPENROUTER_API_KEY>`, model, prompt, `response_format: "b64_json"`, optional `size`/`seed` (scaled to `max_pixels`; capability-aware mapping to `aspect_ratio` when the model lacks `size`/`seed`), decodes base64 or downloads URL output and reports usage/generation metadata.
- Overlay blocks: `desktop/overlay.py` `OverlayManager` (created in the desktop main thread by `DesktopController` and injected through `AssistantService` → `build_voice_assistant` → `build_agent` → `build_default_registry`) owns any number of `OverlayWindow` blocks (`kind="text"` = «Текст»/«текст», `kind="image"` = «Картинка»/«картинка»). Public manager methods called from agent worker threads dispatch synchronously through a Qt signal to the main thread. Each block is a frameless always-on-top `QWidget` with a child `QTextBrowser` (`_HtmlContentView`) rendering HTML rich text with embedded local/data images; viewport mouse events are forwarded to the parent via an event filter so dragging/resizing works while native scrollbars remain usable. `image_path` mode auto-fits the source image preserving aspect and re-renders on resize with scrolling disabled; text/mixed HTML uses `scroll='auto'` (vertical scrollbar AsNeeded + wheel scrolling) unless `scroll='never'` (scrollbar off, wheel ignored) or `scroll='always'` (AlwaysOn); `list`/`get` report `scroll_mode`/`scrollable`. The frame paints a dark default background (configurable `background`/`opacity`), colored border, title strip and bottom-right resize grip; `mousePressEvent`/`mouseMoveEvent`/`mouseReleaseEvent` handle dragging the body and resizing from edges/corners (minimum logical 140×80). Tool geometry `x,y,width,height` is in physical screen pixels and converted to/from Qt logical coordinates using the primary screen `devicePixelRatio`; `list`/`get` always reads live window geometry, so manual user moves/resizes are reported back. `overlay` tool maps `show`/`update`/`hide`/`list`/`get`/`clear` and ids to manager calls; `imagegen(show=true)` shows generated images in block `image-1` (or `block_id`) without resetting its geometry. `DesktopController.quit()` calls `close_all()`.
- Overlay extensions and persistence: `OverlayWindow` also supports `kind="video"` (`_VideoView` paints frames from `QVideoSink` and draws a fading white action icon at bottom center plus a fading progress bar/time-remaining HUD; `video_control` supports play/pause/toggle/stop/seek/seek_by/volume/mute/unmute/fullscreen/status; clicking video toggles playback and double-click toggles fullscreen) and `kind="web"` (embedded `QWebEngineView`; `web_control` supports navigate/back/forward/reload/stop/zoom/zoom_in/zoom_out/reset_zoom/run_js/click/fill/scroll/status with synchronous JS result via nested event loop, bounded timeout). Blocks carry invisible `group` metadata; `show_group`/`hide_group`/`hide`/`clear`/`list_blocks` support group filters and `list_groups` returns counts. `scroll` sets the text block scrollbar programmatically (bottom/top/up/down/percent/position) and scrolls web pages via JS. With `persist=True` (desktop app), `OverlayManager` saves all blocks to `.mydive/overlays.json` on changes/geometry and on shutdown, and restores them at startup (including visibility, group, geometry, style, video/web source state); missing image/video files are skipped safely.
- Local web UI server: `webui.py` `WebUIServer` stores pages under `.mydive/webui` and serves `/p/<id>` HTML with an injected JS event shim (click/input change/toggle/form submit/`window.mydive.send`). APIs: `GET /health`, `GET /`, `GET /api/pages`, `POST /api/pages`, `GET/PUT/DELETE /api/pages/<id>`, `GET /api/events`, `GET /api/events/wait`, `POST /api/pages/<id>/event`. Events are queued in memory with a condition variable; `WebUI` tool exposes create/update/delete/list/get/show/events/wait_events/clear_events/status and can show pages in a web overlay block or default browser. DesktopController starts the shared server (`tools.webui.port`) and stops it on quit.
- Memory/skills sync modules: `sync/` has `SyncClient` (`pull`, `upload`, `local_overrides_paths`, `storage_path`, `status`, `close`) and `create_sync_client(cfg)` built-ins `local`, `folder`, `webdav`, `s3`, `git`; `sync/manager.py` resolves paths, syncs documents, keeps hashes/conflicts and schedules background pushes/startup sync. `folder` returns overridden storage paths; `webdav` uses Basic auth + MKCOL/PUT/GET; `s3` signs requests with AWS Signature Version 4 and supports path-style/virtual-host URLs; `git` uses the `git` CLI (clone/fetch/show for pull, write/commit/push for upload). Settings has a sync tab and the `sync` tool wraps status/sync/push.
- Child sessions UI and web pages/groups tray menu: `DesktopController` creates `ChildSessionManager` and the shared web server, passes them to `AssistantService`/`build_voice_assistant`/`build_agent`/`build_default_registry`; tray/indicator menu has memory/sync/children/guide actions and a dynamic «Блоки на экране» submenu (counts, show/hide/close all, per-group actions). Settings adds tabs «Память и навыки», «Синхронизация», «Дочерние сессии», and Piper voice download controls.
- Portable media tools: `tools/imagemagick.py` (`ImageMagickTool`) resolves portable `magick.exe` (`tools.imagemagick.magick_path`, else `root/imagemagick/magick.exe`, repo `imagemagick/`, PATH) and builds structured ImageMagick commands (`info`, `convert`, `resize`, `crop`, `rotate`, `flip`, `annotate`, `composite`, `montage`, `version`, or raw `run` arg list) executed via `subprocess.run` without a shell; outputs are resolved relative to the config root, parent folders created, and created files verified. `tools/ffmpeg.py` (`FFmpegTool`) resolves portable `ffmpeg.exe`/`ffprobe.exe` (`tools.ffmpeg.*_path`, else `root/ffmpeg/bin/`, repo `ffmpeg/bin/`, PATH) and builds FFmpeg/ffprobe commands (`info` JSON, `convert` transcode/remux, `extract_audio`, `extract_frame`, `gif` palette filter, `trim`, `concat` via temporary list file, `version`, raw `run` arg list) with scale/ss/t/codecs/crf/preset/bitrate/audio parameters; installer `install_resources.ps1` downloads portable ImageMagick from the official GitHub release (SHA-256 pinned) and FFmpeg from BtbN FFmpeg-Builds (latest GitHub asset URL/digest resolved at install, direct-URL fallback) into `%LOCALAPPDATA%\MyDive\imagemagick` and `%LOCALAPPDATA%\MyDive\ffmpeg` using Windows `tar.exe`; uninstall removes both folders. `selfcheck` verifies `sdcpp_runtime`, `imagemagick`, and `ffmpeg` presence.
- OpenRouter TTS and on-the-fly speech: `tts/openrouter.py` (`OpenRouterTTS`) POSTs to `<base_url>/audio/speech` with `Authorization: Bearer <OPENROUTER_API_KEY>`, `model`, `input`, `response_format: "pcm"`, optional `voice`/`instructions`/`speed`, and `input_references` built from `reference_audio` (local WAV/MP3 read and base64-encoded as `data:audio/...` or public URL) + optional transcript `text` part + `reference_image` (local JPEG/PNG/WebP data URI or URL as `image_url`; image-only = image-based voice design, audio+image = HeyGen scene/voice clone). Multi-speaker input is supported via `input` as a list of turn objects `{text, voice?, instructions?}` when `turns` is given. Raw 16-bit mono PCM is wrapped into WAV at `sample_rate` (default 44100) or passed through if the response starts with `RIFF`; errors parse JSON messages. `TTSClient.synthesize_with_options(text, **options)` in `tts/base.py` falls back to voice-only support for other providers and raises a clear error for unsupported advanced options; `SpeakTool` (`tools/speak.py`, registered with config) lazily creates/caches `create_tts(cfg, name)` clients (optional `provider` override, e.g. `openrouter`) and an `AudioPlayer`, passes `voice`/`instructions`/`model`/`reference_audio`/`reference_text`/`reference_image`/`speed`/`turns`, plays the WAV immediately unless `play=false`, optionally saves to `output_path` or auto-saves under `artifacts/audio`, and stops playback on `cancel()`/`close()`. The system prompt mentions `speak` for different characters/tones and says to use an empty final answer when `speak` delivers the whole reply.
- Browser modes: `BrowserTool` target `own` drives MyDive's own persistent Playwright profile; with `tools.browser.headless = true` (default, menu «Скрытый браузер») it is headless and muted. Target `user` talks to the MyDive Browser Bridge Chrome extension (`chrome-extension/`, manifest v3) through the localhost HTTP bridge in `tools/browser_bridge.py` (`/poll` queue and `/result` responses); the extension executes tab operations and CDP commands (`chrome.debugger`: `Runtime.evaluate`, `Input.dispatchKeyEvent`, `Page.captureScreenshot`) on the user's active Chrome tab/profile, enabling DOM automation without mouse simulation. `open_visible` opens a new user tab; missing extensions open the helper folder/`chrome://extensions` once and return setup instructions.
- Voice reliability: all microphone reads use `VoiceAssistant._mic_lock` (`RLock`), `_read_chunk()` retries/reopens a broken input stream, STT calls are serialized with `_stt_lock`, and the agent interrupt monitor runs per-iteration error handling and is joined before returning to idle/answer playback. Stop requires the wake phrase + stop word; a bare «стоп» is ignored in monitor, playback, and ask_user answers.
- Screen lock gating: `desktop/screen_lock.py` (`is_screen_locked()` via Win32 `OpenInputDesktop`/`GetUserObjectInformationW`) is injected into `VoiceAssistant`; `_is_screen_locked()` throttles checks, logs transitions, resets the wake recognizer, and every wake feed/capture/monitor/barge-in path skips while locked. Commands captured before lock are dropped; unlock resumes automatically.
- Context: before each LLM step the approximate token usage of messages + tool schemas is estimated (`context.py`) and reported via `on_context` (`used_tokens`, `limit_tokens`, `ratio`, `percent`). When usage reaches `llm.context_window_tokens * llm.compact_at_ratio`, `_compact()` asks the LLM to summarize all but the last `llm.compact_keep_turns` user turns, stores the summary in the system message, drops old messages, re-injects memory and reports `on_compaction`. Summary failure falls back to a truncated transcript marker. Context history is not silently trimmed by message count, so the fill indicator only drops when token compaction runs (or on manual clear/compact). `clear_context()` resets messages/summary (keeping memory/skills, saving session) and `compact_context()` forces a manual compaction; both are serialized with the agent run lock. `adopt_session()` transfers messages/summary to a freshly built agent after a settings reload.
- Dangerous shell commands go through a confirmation callback (text prompt in CLI, spoken yes/no question in voice mode); without a callback they are refused.
- `build_agent(..., notify=callback, ask_user=callback, announce=callback, on_progress=callback)` forwards callbacks to `build_default_registry`, which passes them to the `opencode`, `ask_user` and `announce` tools. Background OpenCode jobs call `notify(text)` on completion; the text runtime prints `[notification] ...`; the voice runtime prints and speaks it via `VoiceAssistant.notify()`. The `opencode` tool keeps a per-project session map in `<root>/.mydive/opencode_sessions.json` (untracked) and creates missing project directories under `tools.opencode.projects_root`.

## Provider modules

Each capability has an abstract base class and a factory:

- `mydive.llm`: `LLMClient` (`complete(messages, tools, session_id) -> LLMResponse`).
- `mydive.stt`: `STTClient` (`transcribe(AudioClip) -> str`).
- `mydive.tts`: `TTSClient` (`synthesize(text, voice=None) -> WAV bytes`; optional `synthesize_with_options(text, **options)` for per-call voice/style/cloning/design/multi-speaker options, implemented by `openrouter`).
- `mydive.images`: `ImageClient` (`generate(prompt, width, height, steps, seed, negative_prompt, mode) -> ImageGenerationResult`; optional `load_model`, `unload_model`, `download_model`, `status`, `close`, `cancel`).
- `mydive.wake`: `WakeWordDetector` (`feed(pcm16_bytes) -> bool`).
- `mydive.sync`: `SyncClient` (`pull(doc) -> bytes | None`, `upload(doc, data)`, optional storage path override; `create_sync_client(cfg)` selects `[sync] active`, built-ins `local`/`folder`/`webdav`/`s3`/`git`, entry points `mydive.sync`, dotted path).

Factories resolve the active provider name from `config.toml`, look it up in the built-in registry, then in Python entry points (`mydive.llm`, `mydive.stt`, `mydive.tts`, `mydive.wake`), then load a `"package.module:ClassName"` path. Provider-specific options live in the same section as the provider, under `[<category>.<name>]`.

See `docs/MODULES.md` for the exact config keys and a how-to for adding a module.

## Audio

- Capture format is 16 kHz mono int16 (`sounddevice.RawInputStream`). `audio.input_device` empty selects the system default microphone and follows Windows default-device changes: `Microphone.default_input_changed()` compares `system_default_input_key()` (index/name/hostapi) every ~0.7 s; `VoiceAssistant._read_chunk()` reopens the stream and resets the wake recognizer when it changes. Settings lists input devices (`list_input_devices()`) with a refresh button; missing explicitly selected devices fall back to system default with a log warning.
- `AudioClip` stores mono float32 PCM in `[-1, 1]` plus a sample rate; WAV encoding/decoding uses the standard library (`wave`, `numpy`).
- `AudioPlayer` decodes 16-bit PCM WAV bytes and plays them with `sounddevice`; the microphone stream is not open during playback.
- `Endpointer` is an energy-based VAD/end-of-speech detector with configurable RMS threshold, pre-roll, minimum speech duration, trailing silence and maximum duration. It is unit-tested without audio hardware.

## Directory layout

```
AGENTS.md                  Agent workflow rules (read first)
README.md                  User-facing overview and quickstart
config.toml                Default configuration (tracked, no secrets)
config.example.toml        Reference copy of configuration
.env                       Local secrets (untracked)
.env.example               Secret names with placeholders
docs/                      Project documentation (source of truth)
docs/user_guide/           Friendly Russian user guide HTML + SVG illustrations (bundled in the app)
scripts/                   Helper scripts (none yet; wake model download is built into the CLI)
models/                    Downloaded local models (untracked)
.mydive/                   Local runtime state such as OpenCode session map (untracked)
src/mydive/
  __main__.py              python -m mydive entry
  cli.py                   Subcommands: chat, ask, voice, say, doctor, modules, tools, download-models
  config.py                .env loader, TOML loader, ${VAR} expansion
  logging_setup.py         Console/file logging setup
  agent.py                 Agent loop, history, confirmations
  audio/                   wav utils, capture stream, endpointer, player
  llm/                     base + OpenAI-compatible + opencode/openrouter/local + registry
  stt/                     base + local_whisper + openai_compatible + registry
  tts/                     base + macvox + voxcpm2 + openai_compatible + openrouter (cloning/design/turns) + sapi + registry
  images/                  base + zimage (stable-diffusion.cpp CLI/server) + zimage_models (downloads) + openrouter + registry
  sync/                    base + local/folder/webdav/s3/git + manager (paths, state, conflicts, background sync) + registry
  webui.py                 local HTTP page server + event APIs
  child_sessions.py        reusable background child sessions and parent report callbacks
  guide.py                 bundled user guide locator/opener
  wake/                    base + vosk (wake phrase + control-word grammar) + registry
  context.py               token estimation for context fill/compaction
  memory.py                persistent memory store (.mydive/memory.md) and general skills store (.mydive/skills.md)
  frozen.py, selfcheck.py  frozen-build data dir/stdio helpers and bundle self-check
  deps.py                  extracts resources-v1 dependency zips (playwright/vosk/onnxruntime/ctranslate2/piper_tts) into data_dir/deps/_extracted and adds them to sys.path
  stt/whisper_models.py    local Whisper cache detection + background download/progress manager
  tools/                   base/registry + screenshot/mouse/keyboard/input_queue/windows/system/shell/opencode/browser/browser_bridge/imagegen/imagemagick/ffmpeg/overlay/speak/webui/sync/child_sessions/memory/skills/ask_user/announce/settings/automations
  tts/piper_voices.py      Piper voice detection + background downloads for additional voices
chrome-extension/          MyDive Browser Bridge (Chrome MV3 extension: manifest.json + background.js)
  runtime/                 text REPL and voice loop (barge-in, confirmations, callbacks)
  desktop/                 Qt tray app, indicator, overlay, settings dialog, service, settings store, autostart, hotkey, screen_lock
tests/                     pytest unit and offscreen Qt tests
scripts/                   Console-less desktop launcher, icon generator, dependency-pack/resources publisher, installer build script
packaging/                 PyInstaller entry point and spec
installer/                 Inno Setup script
assets/                    Application icon (mydive.ico)
models/                    Downloaded local models (untracked)
```

## Windows specifics

- Process is made DPI-aware at startup so screenshot pixels and pyautogui coordinates match.
- System volume uses `pycaw` (Core Audio); media keys, locking use `ctypes`/`keybd_event`.
- Typing non-ASCII text uses the clipboard + `Ctrl+V` and restores textual clipboard contents afterwards.
