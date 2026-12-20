# MyDive — Development Guide

## Environment

- OS: Windows 10/11 (assistant runtime targets Windows; some modules are cross-platform). Microphone selection/auto-follow uses `sounddevice`/PortAudio: `audio.input_device = ""` follows the Windows default input device; explicit device names are resolved from PortAudio's device list.
- Python: 3.12 managed by `uv` (system Python may be newer; use the project virtualenv).
- OpenCode CLI must be available on `PATH` for the `opencode` tool and OpenCode Go LLM module.
- Git remote: `origin` → `git@github.com:ghzcool/mydive.git`.

## First-time setup

```powershell
uv venv --python 3.12
uv sync --extra stt --extra wake --extra desktop --extra browser --extra piper --extra dev
Copy-Item .env.example .env   # fill in real keys locally; never commit .env
```

`--extra build` adds PyInstaller for building the Windows installer; Inno Setup 6 (`ISCC.exe`) must be installed to compile `installer/mydive.iss`.

Optional local models:

```powershell
python -m mydive download-models   # downloads the Vosk Russian wake-word model into models/
```

`faster-whisper` models are downloaded into `models/whisper` in the background as soon as a model is selected in the Settings dialog (progress/readiness shown there); if a model is missing at runtime, faster-whisper can still download it on first use as a fallback. The default local model is `small`.

Dependency packs for the external resources release are built with `uv run python scripts\build_dependency_packs.py` (output `deps/<name>.zip`, ignored by git) and published with `scripts\publish_resources.py`; the desktop app extracts downloaded packs from `%LOCALAPPDATA%\MyDive\deps` through `mydive.deps`.

Local Z-Image generation (`images.active = "zimage"`) runs in-process through `images/zimage_runtime.py` (`DiffusersZImageBackend`) with `torch`, `diffusers`, `transformers`, `accelerate`, `safetensors` and `gguf` installed from `requirements-imagegen.txt` (`uv pip install -r requirements-imagegen.txt` for development); it loads the existing GGUF diffusion/text-encoder profiles plus FLUX VAE from `models/` into memory (`imagegen action=load/status/unload`), supports txt2img + reference-image img2img and a sequential model queue, and has no sd-server/sd-cli/stable-diffusion.cpp runtime dependency. Missing packages fail fast with an install hint; in the installed/frozen app users click Settings → «Генерация изображений» → «Установить компоненты» and `images/runtime_installer.py` downloads/verifies/extracts pinned wheels into `%LOCALAPPDATA%\MyDive\imagegen-site` (or `MYDIVE_IMAGEGEN_SITE`) with progress/cancel/retry, so no manual console commands are needed; tests mock the backend/pipeline. `tests/test_runtime_installer.py` covers wheel selection/torch index parsing, missing-module planning, streaming progress/extraction, cancellation, path safety and background status; a live check resolved all 53 pinned wheels (2.63 GiB) and downloaded/verified/extracted a real wheel.

OpenRouter TTS (`tts.active = "openrouter"` or via the `speak` tool with `provider="openrouter"`) uses the shared `OPENROUTER_API_KEY` from `.env`; default model `fish-audio/s3-pro:free`, with `heygen/heygen-voice-1-turbo:free`, `fish-audio/s2.1-pro-free:free` or any custom OpenRouter speech model. Reference audio/image cloning and design accept local WAV/MP3/JPEG/PNG/WebP paths or public URLs; unit tests mock HTTP, live checks need a real key.

Portable ImageMagick (`%LOCALAPPDATA%\MyDive\imagemagick\magick.exe`) and FFmpeg (`%LOCALAPPDATA%\MyDive\ffmpeg\bin\ffmpeg.exe`, `ffprobe.exe`) are downloaded from upstream by `installer/install_resources.ps1` during installation (not stored in `resources-v1` or bundled in the app); dev builds can point `tools.imagemagick.magick_path` / `tools.ffmpeg.ffmpeg_path` at local copies. Tools `imagemagick`/`ffmpeg` are unit-tested with mocked runners; installer resource logs go to `%LOCALAPPDATA%\MyDive\logs\install-resources.log`.

Stage 13 (v0.1.16) development notes:
- Build the dependency packs with `scripts/build_dependency_packs.py` (`pyside6` alone builds only `deps/pyside6.zip`; with no arguments rebuilds all packs including `pyside6`). The obsolete stable-diffusion.cpp runtime (`sdcpp/*`) is skipped by resource publishing/installers; local Z-Image optional runtime packages are installed in-app from Settings (`images/runtime_installer.py`) and are excluded from the bundle in `packaging/mydive.spec` along with PySide6/shiboken6. For a local frozen selfcheck without reinstalling, ensure `%LOCALAPPDATA%\MyDive\deps\pyside6.zip` exists (optional imagegen packages live in `%LOCALAPPDATA%\MyDive\imagegen-site`).
- Core dependencies include `psutil` (process list/termination); the standalone microphone/listen recording tool and `soundcard` dependency were removed so only the voice runtime owns the microphone. Temporary tool files are stored under system `%TEMP%/MyDive` via `mydive.temp_paths`. The main voice/CLI Agent is created via `build_agent(..., main_session=True)` (default), registering only `MAIN_SESSION_TOOLS` (standalone one-step tools + `child_sessions`) and appending `main_session_tool_prompt()` with the full tool catalog/unavailable list; automations pass `main_session=False`. All sessions keep the full `llm.max_steps` loop (no action-count cap). Child managers persist per-child logs under `<root>/logs/child_sessions/<id>.log` and expose context usage/independent compaction; `DesktopController` hosts `ChildSessionDotsWindow` above the indicator, opens `ChildSessionDetailsDialog` on circle click, and keeps the indicator visible while active children exist; app updates stop `sd-server.exe`/`sd-cli.exe`, and the installer shows resource download progress via `-ProgressPath`/`ResourcesProgressPage`. `Desktop extra` installs `PySide6-Essentials`, `PySide6-Addons` and `PySide6-WebEngine`. Video overlay blocks use QtMultimedia (`QMediaPlayer`/`QVideoSink`); website overlay blocks use QtWebEngine (`QWebEngineView`, bundled by PyInstaller with `PySide6.QtMultimedia`/`PySide6.QtWebEngineCore`/`PySide6.QtWebEngineWidgets` hidden imports). Offscreen Qt tests for web blocks can set `QTWEBENGINE_DISABLE_SANDBOX=1` and `QTWEBENGINE_CHROMIUM_FLAGS=--disable-gpu --no-sandbox`.
- Overlay state is saved/restored by `OverlayManager(..., persist=True)` in `.mydive/overlays.json`; tests cover groups, persistence, scroll tool, video HUD/fading and web controls in `tests/test_overlay_advanced.py`.
- Sync providers live in `src/mydive/sync/` (`folder`, `webdav`, `s3`, `git`, `local`, `manager.py`); unit tests mock WebDAV/S3 with `httpx.MockTransport` and use a local bare Git repo. Secrets only come from `.env` (`SYNC_WEBDAV_PASSWORD`, `SYNC_S3_ACCESS_KEY`, `SYNC_S3_SECRET_KEY`, `SYNC_S3_SESSION_TOKEN`).
- Local web UI server `mydive.webui` binds 127.0.0.1 (`tools.webui.port`, default 39300; choose port 0 in tests) and persists pages in `.mydive/webui`; tests use loopback HTTP and a fake overlay.
- Child sessions (`mydive.child_sessions`, tool `child_sessions`) use a restricted tool registry built with `build_default_registry(..., only=...)`; tests monkeypatch `mydive.child_sessions.create_llm` and verify reuse/busy/new-session behavior, metadata persistence and queued parent events in `VoiceAssistant`. Scheduling serialization is covered by `tests/test_child_scheduling.py` (same-profile queue in one session, independent parallel profiles, shared resource groups, max concurrency, cancel queued); UI update coalescing by `tests/test_child_ui_smooth.py`.
- Screenshot coordinate invariants (`tests/test_new_features.py`, `tests/test_shell_logs.py`): `ScreenshotTool`/`ScreenshotBatchTool` resize frames to `max_width` and draw the grid with auto step `choose_grid_step` (~40-60 image px: 0.4x -> 100 screen px, 0.25x -> 200), labels in screen pixels on all four edges including negative monitor origins, font >=12 px with translucent plaques; `screenshot_area` stays native 1:1 with labels including origin; `mouse`/`input_queue` schemas have no `coordinate_space` and legacy calls are ignored with a deprecation warning; `ScreenMapping` was removed from `tools/screenshot.py` and `tools/__init__.py`. Config keys: `tools.screenshot.grid` (default true), `grid_step` (0 = auto), `label_font_px` (12-48).
- Prompt-cache/context invariants (`tests/test_prompt_cache.py`): the system prompt + prior messages are append-only between compactions, memory/skills updates become appended context-update messages, `session_id`/system snapshot survive save/load/adopt, compaction keeps the full transcript, and LLM usage parsing exposes `cached_tokens`. There is no message-count trimming or per-field context truncation; token-threshold compaction is the only automatic cleanup, and it runs idle-only in the background after tasks complete (never mid-task) with stale-summary discarding when a new task starts.
- Voice-priority invariants (`tests/test_voice_priority.py`): queued child reports wait for quiet mic audio and yield to an active wake word/command; `speak_when_idle` waits for voice input to end; automation speech goes through `AssistantService.speak_async`.
- Child-session communication hardening (v0.1.29): `FORBIDDEN_CHILD_TOOLS` also rejects `notify`, `emergency` and `silent` (with `ask_user`/`announce`/`speak`/`child_sessions`); child prompts explicitly say children have no speech/user output and only return a final report to the parent; main prompt warns never to allocate those tools to children; child activity palette drops speech/notification tool colors. Concise-prompt/report instructions require child task prompts without memory/tool descriptions or exact step instructions and concise child reports without obvious details. Per-turn no-voice flag: `silent` tool and leading `[silent]` answer marker set `Agent.last_answer_silent`; `VoiceAssistant` emits the answer text but skips TTS, automation speech honors the flag; `tests/test_silent_answer.py` covers tool/marker/voice behavior. Two-way child↔parent communication (v0.1.29): child-only `parent_session` tool (`ask`/`send`, default wait 300s, cancellable) posts `[Child session question]`/`[Child session confirmation request]`/`[Child session message]` parent events; parent `child_sessions` actions `send`/`reply` answer a waiting request (`request_id` or `session_id` + `message`) or inject instructions into the child's Agent external inbox (`Agent.inject_external_message`, survives `_clear_control` and is delivered at the next LLM step); child dangerous-tool `confirm` uses the same request flow and waits for parent yes/да or no/нет (timeout/refusal denies); cancel/close wakes waiting requests. `tests/test_child_parent_comm.py` covers waiting question/reply, parent→child delivery while running, child confirmation wait/approval, reply parsing, cancellation, and external inbox delivery. `tests/test_child_sessions.py` covers rejection of all forbidden tools, implicit `parent_session`, concise prompt/tool schema text and send/reply schema properties; `tests/test_main_action_limit.py` checks the main prompt warning and delegation conciseness instructions. Scheduling/UI/imagegen module: `ChildSessionManager` queues same-profile and shared-resource tasks sequentially (`pending_tasks`, `_session_worker_loop`, resource owner map), `DesktopController._notify_child_state_changed` coalesces worker updates and throttles refreshes (~180 ms), `ChildSessionDotsWindow.set_sessions` skips identical refreshes; `images/local_model.py`/`zimage_runtime.py` replace sd.cpp with an in-process diffusers backend, `ZImageClient.status()` reports loaded/queue/capabilities, `imagegen` adds `batch` queue and `reference_image`/`strength` capability checks. Tests: `tests/test_child_scheduling.py`, `tests/test_child_ui_smooth.py`, `tests/test_zimage_runtime.py`, updated `tests/test_images_overlay.py`. Typed log-dialog commands: `LogWindow` bottom `QLineEdit`+????????? emits `text_command_requested`; controller -> `AssistantService.submit_text_command` (queues before assistant starts) -> `VoiceAssistant.enqueue_text_command`; `_listen_command` handles missing microphone (`start()`/`read_chunk()` failures retry quietly, no service crash/error loop) and returns `TEXT_COMMAND_MARK` commands with priority over parent events. Tests in `tests/test_text_command.py` cover the dialog field, mic-unavailable typed command execution, parent-event priority and service queueing.
- MCP config defaults: `mcp.path = ".mydive/mcp_servers.json"`, `timeout_s = 60`, `startup_timeout_s = 30`, `trust_ttl_hours = 24`, `trust_timeout_s = 8`, `max_output_chars = 12000` (in `config.toml`/`config.example.toml`). `mcp/` client (stdio/streamable HTTP), trusted-source checks (official MCP registry, npm/PyPI, GitHub, OSV, transport safety), manager (JSON store, TTL trust cache, confirmation enforcement, capabilities cache), `mcp` agent tool (compact tool list/full schema, call/resources/prompts/raw request, images, output cap) and Settings → «MCP-серверы» table/editor; tests use fake stdio/HTTP transports, mock trust HTTP responses, fake MCP clients/tools and offscreen Qt dialogs.
- Browser/overlay fixes: hidden own browser falls back to an isolated temporary profile when the persistent profile is locked, child tasks release browser contexts, tabs are reused/closed (`batch_text` single scratch tab default close, user `open` reuses active tab, YouTube tab reuse); overlay default padding is 4 px, manual drag/resize clears the corner anchor and is preserved by content updates, `kind="web"` falls back to static HTML in the same block when QtWebEngine is unavailable. Tests in `tests/test_browser.py` and `tests/test_overlay_advanced.py`.
- Memory pages (v0.1.34): `memory_pages.py` stores an index (`index.json`) plus a markdown file per page in `memory.pages_dir` (default `.mydive/memory_pages`), enforces a minimum page size (`MIN_PAGE_CHARS=160`), deduplicates against main memory in both directions, and handles moves/defragmentation without losing unique facts. `tests/test_memory_pages.py` covers page CRUD/index-without-content, recovery from markdown files, main-memory/page moves and cross-store deduplication, deterministic and LLM defragmentation (with fallback), prompt injection/delta updates, session persistence/adoption, compaction no-duplicate instructions/re-injection, and `build_agent` wiring. `pages` is part of `MAIN_SESSION_TOOLS` and available to child sessions; main `MemoryStore` behavior is unchanged. Prompt text was kept lean (default prompt additions compensated by shortening verbose operating rules) and the `memory` tool description was shortened without losing operational details. Live checks with the LLM are not needed for unit tests (fake LLM responses are used).
- Log line limits (v0.1.29): `mydive.log_files` provides `tail_lines` (bounded tail read), `trim_log_file` (atomic rewrite to newest lines) and `BoundedLogStream` (line-bounded append stream for redirected `desktop.log`). `ActivityLog` keeps 3000 lines and trims/rewrites `activity.log` at startup and in chunks at runtime; `desktop.log` is capped at 2000 lines, `crash.log` at 1000, child-session logs at 2000 (`CHILD_LOG_MAX_LINES`), `zimage.log` at 2000 and installer/update helper logs trim to the last 500 lines above 64 KB; `LogsTool` reads at most 5000 lines (`file_truncated_to`) and caps returned characters at `LOG_TOOL_MAX_CHARS=5000` (`output_truncated=...`). `tests/test_log_limits.py` covers all bounds, tail reads and char cap.
- Child details dialog cleanup (v0.1.28): `ChildSessionDetailsDialog` no longer renders the «Что делает сейчас / последние сообщения» block/`_activity_view`; it shows summary, prompt, context usage bar and the child's own journal log (`_log_view`). `tests/test_child_sessions.py` asserts the block is removed and the journal still contains session records.
- GitHub update cleanup and installer progress (v0.1.27; completion hardening v0.1.29): `updater.stop_sd_server_processes()` force-terminates `sd-server.exe`/`sd-cli.exe` processes (terminate then kill on timeout); `DesktopController._on_update_downloaded` calls it after stopping the voice service and before `launch_detached_installer`; the PowerShell update helper kills residual `sd-server`/`sd-cli` processes after waiting for `MyDive` to exit and before running the installer, and terminates an installer still running after 30 minutes; Inno Setup `PrepareToInstall` runs `taskkill /F /IM sd-server.exe` and `sd-cli.exe` before file copy. `install_resources.ps1` accepts `-ProgressPath`, streams downloads with chunk progress, retries direct progress writes with a separate `.done` marker, and `installer/mydive.iss` runs it with `ewNoWait` while polling `logs/install-resources.progress`/`.done` and updating `ResourcesProgressPage` (`TOutputProgressWizardPage`) with a 10-minute stale-progress watchdog. Tests in `tests/test_automation_update.py` cover process stopping, helper/installer cleanup text, the app call order and installer progress wiring.
- Restricted main-session toolset and UI invariants (v0.1.26/v0.1.27): `tests/test_child_sessions.py` verifies the blocking `wait` action/parameters were removed from `child_sessions` and batch starts return immediately; `tests/test_main_action_limit.py` verifies `MAIN_SESSION_TOOLS` contains only standalone one-step tools plus `child_sessions`, unavailable tool descriptions cover every other built-in (shell/files/opencode/browser/screenshot/input/windows/media/imagegen/webui/processes/logs), `main_session_tool_prompt()` catalogs all tools, `build_agent(main_session=True)` filters the registry while `main_session=False` keeps the full automation registry, and the Agent loop runs multiple actions with no action cap; `tests/test_new_features.py` verifies the indicator stays visible while child sessions are active and fades again after they finish; `tests/test_child_sessions.py` covers child context usage fields/metadata, per-child log isolation, independent idle compaction, `ChildSessionDetailsDialog` log/context display and `ChildSessionDotsWindow` colors/click selection.
- v0.1.21 tests: `tests/test_new_tools_batch.py` covers system brightness/Bluetooth/device volume/clipboard history, processes, notify, window_input, screenshot_burst, overlay batch, batch_files, memory/skills batch, temp paths, error hints and shell temp-delete confirmation; `tests/test_new_features.py` checks microphone selection lives in Settings → «Система»; `tests/test_media_tools.py` covers ffmpeg extract_frames/batch; `tests/test_browser.py` covers tabs/print_pdf/batch_text for own and user targets; `tests/test_stage13_automation.py` covers the automation table/edit dialog moved to the «Активность и журнал» window (Settings has no Automation tab); `tests/test_child_sessions.py` covers batch start/wait and optional active filters; `tests/test_activity.py` and `tests/test_desktop_ui.py` assert `WindowMinimizeButtonHint` on `LogWindow` and `SettingsDialog`; `tests/test_speech_and_tools_019.py` covers reserved vs playing speech status (`is_speaking`, `remaining_s`, `queue_length`), overlay schema and new tools; `tests/test_overlay_advanced.py` covers text `auto_height`, corner anchoring, transparent overlay backgrounds/zero padding, web-block per-pixel transparency (`web_transparent` / `QWebEnginePage` transparent background / `WA_TranslucentBackground`) and overlay DPI drag invariance; `tests/test_shell_logs.py` covers windows geometry/move/resize and `screenshot_window`; `tests/test_file_tools.py` covers `list_dir`/`file_info`; `tests/test_memory_settings.py` covers duplicate merging on memory/skills save, overlay transparent background/zero padding/independent chrome opacity, idle-only deferred compaction (no mid-task compaction, background summary does not block a new task and stale summaries are discarded); `tests/test_child_sessions.py` covers child-session details data and the `ChildSessionDetailsDialog` opened by button or double-click.
- v0.1.20 invariants: `tests/test_prompt_cache.py` covers compact delta memory/skills updates, child-report placeholder normalization to an empty string, and compaction reusing the main session id/cached prefix/tool schemas; `tests/test_child_sessions.py` covers silent placeholder answers and the «Активные сессии» tab in `LogWindow`; `tests/test_shell_logs.py` checks hidden child-process flags (`mydive.proc`).
- v0.1.19 tests: `tests/test_file_tools.py` (encoding/line-range read, atomic write/edit, mask/content search), `tests/test_shell_logs.py` (PowerShell UTF-8/truncation/background log/stop, logs tool, window filter/screenshot window), `tests/test_speech_and_tools_019.py` (speech coordinator serialization/dedup, SpeakTool status/wait, StateTool, new registry tools, memory/skills ids/search/replace/batch delete/near-duplicate suppression) and compact child-session tool responses in `tests/test_child_sessions.py`; `tests/conftest.py` resets the global speech coordinator per test.
- Localization invariants (`tests/test_i18n.py`): `mydive.i18n` resolves explicit codes or empty/system (`desktop.language`) from the system locale with English fallback; all supported languages (en/ru/es/de/fr/it/pt/uk/tr/zh/ja/ko/bg) translate core UI strings; state labels follow the current language; `SettingsDialog` «Система» contains the language selector, saves `desktop.language`, validates unsupported codes and rebuilds translated labels; `SettingsTool` supports `desktop.language`/`ui.language`; the Inno Setup script offers all languages, defaults to the detected system language (registry locale/Inno active language, English fallback) and writes the selected code to `desktop.language`, `stt.local_whisper.language` and `stt.openai.language`. Tests use `tests/conftest.py` autouse fixture to default the interface language to Russian and restore it after each test.
- The user guide is `docs/user_guide/index.html` with SVG illustrations in `docs/user_guide/images/`; it is bundled via `packaging/mydive.spec` datas as `docs/user_guide`.

## Commands

```powershell
python -m mydive doctor            # show active providers and whether required secrets are set
python -m mydive modules           # list registered provider modules
python -m mydive tools             # list agent tools
python -m mydive ask "..."         # one-shot text command through the agent (add --speak to voice the answer)
python -m mydive chat              # interactive text REPL (no microphone)
python -m mydive say "..."         # test active TTS module
python -m mydive voice             # full voice loop: wake word → command → agent → speech
python -m mydive desktop           # Windows tray app: indicator + settings + voice service
python -m mydive desktop --settings  # same, opening the settings dialog on startup
python -m mydive download-models   # download Vosk wake-word model + configured Piper voice
python -m mydive download-models wake
python -m mydive download-models piper
python -m mydive selfcheck         # verify bundled modules/resources
powershell -File scripts\build_installer.ps1   # build PyInstaller bundle + Windows installer
```

Console-less desktop launch: `.venv\Scripts\pythonw.exe scripts\mydive-desktop.pyw` (logs go to `logs/desktop.log`).

Use `uv run python -m mydive ...` to run inside the managed virtualenv.

## Tests

```powershell
$env:QT_QPA_PLATFORM = "offscreen"
uv run pytest -q                              # unit + offscreen Qt tests; no network, mic, GPU or models required
$env:MYDIVE_LIVE_TESTS = "1"; uv run pytest -m live -q   # optional live checks; need real credentials/services
```

Qt tests run offscreen via `QT_QPA_PLATFORM=offscreen`; the test module sets this automatically if it is not already set. Live tests are skipped unless `MYDIVE_LIVE_TESTS=1` is set.

Tests must stay deterministic and isolated: use fakes for providers and synthetic numpy audio for the endpointer.

## Development stages and definition of done

Stages are listed in `docs/PROJECT.md`. A stage is done when:

1. The planned code and configuration exist and are covered by unit tests where practical.
2. `uv run pytest -q` passes.
3. Relevant docs (`PROJECT.md`, `ARCHITECTURE.md`, `MODULES.md`, `TOOLS.md`, `README.md`) describe the new current state and the updated change plan.
4. Changes are committed and pushed to GitHub (`git push origin main`).

## Git workflow

```powershell
git status
git add <files>
git commit -m "<stage>: <summary>"
git push origin main
```

Never commit `.env`, `config.local.toml`, `models/`, `.venv/`, logs or generated audio/images. If a secret is accidentally staged, remove it before committing and rotate the key.

## Live credentials (local only)

Create `.env` in the repository root (untracked):

```dotenv
OPENCODE_API_KEY=oc_sk_...          # OpenCode Go subscription key
OPENROUTER_API_KEY=...              # optional, for the openrouter LLM module
OPENAI_API_KEY=...                  # optional, cloud STT/TTS
LOCAL_LLM_API_KEY=...               # optional, local OpenAI-compatible server
MACVOX_API_KEY=...                  # optional, if the MacVox server requires it
```

Never write real values into `config.toml`, `.env.example`, docs, tests or commit messages.
