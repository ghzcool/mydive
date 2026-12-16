# MyDive — Project State and Change Plan

## Overview

MyDive is a voice-first desktop assistant for Windows. It continuously listens to the microphone, wakes on the configured phrase (default «компьютер»), records a spoken command until a pause, transcribes it, lets an LLM agent act on the computer through tools (screen, mouse, keyboard/browser, system actions, terminal, OpenCode, persistent memory, auto-learned general skills, settings) and answers with synthesized speech. Speech playback is interruptible by the wake word (barge-in): saying «компьютер, стоп» stops speech, and «компьютер, <new command>» starts the next task without waiting for the answer to finish.

The project is modular: LLM, STT, TTS and wake-word providers are interchangeable and may be local or cloud-based. A Windows desktop app (tray icon, on-screen state/context indicator, settings dialog) and an installer are included.

## Goals

- Continuous wake-word listening with phrase activation and pause-based command end detection; wake phrase and both pause timings are configurable.
- Barge-in during speech playback: wake word interrupts TTS immediately, then a stop word or a new command is handled.
- On-demand screenshot capture (not a continuous video stream) available to the LLM as a tool.
- Mouse/keyboard input, direct system actions, browser automation (Chrome/Edge via Playwright), terminal commands, OpenCode session control.
- Persistent memory for important facts/preferences (name, persona, grammar/gender style), injected at session start and after compaction; plus compaction and a context fill indicator.
- Automatic learning of abstract reusable general skills (`.mydive/skills.md`) without task-specific details, injected into the prompt for future tasks.
- Clarifying questions via `ask_user` (spoken question, timed wait for an answer, task continues even without an answer) and spoken progress updates (`announce` + throttled automatic progress speech).
- Screenshot coordinate tools: resize selection, optional faint pink 100 px coordinate grid with edge labels, cursor crosshair (even if hidden), and mouse/input_queue `coordinate_space="screenshot"` using screenshot pixels directly.
- Voice-accessible program settings via the `settings` tool (TTS voice/provider, pause timings, wake phrase, models, action limit, reasoning on/off, screenshot options, context limits, etc.).
- Swappable modules with local and cloud options:
  - LLM: OpenCode Go subscription (default, `deepseek-v4.1-flash`), OpenRouter, local OpenAI-compatible server.
  - TTS: MacVox HTTP API (default), fast local Piper (CPU, ONNX), local VoxCPM2 script, OpenAI-compatible cloud TTS, Windows SAPI.
  - STT: local faster-whisper, OpenAI-compatible transcription endpoint.
  - Wake word: Vosk streaming model (local).
- Windows desktop app with tray, indicator, settings, autostart-with-Windows option, global pause hotkey, single instance.
- Installer for Windows (PyInstaller onedir bundle + Inno Setup per-user installer).

## Non-goals (current scope)

- Real-time video streaming to the model (screenshots are captured on demand).
- Replicating OpenAI Skydive's inference stack.
- Mobile clients, multi-user support, autonomous background agents without user commands.
- Cloud sync of memory/settings.

## Current state

- Repository on branch `main`, remote `origin` = `git@github.com:ghzcool/mydive.git` (public so the in-app updater can check GitHub releases and download installers without a token; optional `GITHUB_TOKEN` is still supported). Secrets live only in the untracked local `.env`.
- Released installer assets: `v0.1.0`, `v0.1.1`, `v0.1.2`, `v0.1.4`, `v0.1.5`, `v0.1.7`, `v0.1.8` and `v0.1.9`.
- Current defaults (`config.toml` / `config.example.toml`): wake word «компьютер» (aliases `["компьютер"]`), `audio.start_timeout_s = 3`, `audio.silence_ms = 1200`, `audio.max_command_s = 60`, `audio.clarify_timeout_s = 10`, `audio.block_ms = 50`, `llm.context_window_tokens = 1000000`, `llm.max_steps = 200` (allowed range 1–20000), `llm.reasoning_effort = "none"` (explicitly disables reasoning; `minimal` etc. enable it), local STT model `small`, voice reply/progress speech enabled, `skills.auto_learn = true`, screenshot default `max_width = 1600` (settings choices: original 0, 1920, 1600, 1280, 1024, 800), `tools.screenshot.grid = false`, `crosshair = false`, `grid_step = 100`, `desktop.indicator_*` defaults as before.
- Screenshot tool reports full screen size, captured area, returned size, ratios, scale factor and origin; optional `grid=true` draws a faint translucent pink 100-px coordinate grid with translucent coordinate labels along the top/left edges, and `crosshair=true` draws a crosshair at the current cursor position (queried via Win32 `GetCursorPos`, so it is shown even if the cursor is hidden) with cursor coordinates. Mouse and `input_queue` accept `coordinate_space="screenshot"` to use screenshot pixels directly via the shared `ScreenMapping` from the latest screenshot, or `coordinate_space="screen"` (default) for original screen pixels. `input_queue` executes ordered mouse/keyboard actions in one tool call; `mouse`/`keyboard` remain for single actions.
- Resources are separate from the app: models live in the prerelease `resources-v1` release with `resources-manifest.json`; installer `install_resources.ps1` and the app's resource updater sync missing/changed files incrementally (SHA-256 verified, `/SKIPRESOURCES=1` skips during tests). `scripts/publish_resources.py` publishes changed resources.
- Local faster-whisper models are downloaded in the Settings dialog immediately after selecting a model (background thread, progress bar and readiness label in the Распознавание речи tab; `stt.local_whisper.model` defaults to `small`); the STT runtime reuses the cached snapshot without re-downloading.
- General skill memory: `SkillStore` (`.mydive/skills.md`, config `[skills] path/auto_learn`) keeps abstract reusable techniques learned during work, injected into the system prompt. The `skills` tool saves/lists/deletes/clears them, and after tool-based tasks the agent automatically extracts at most one general skill in the background without task-specific details.
- Clarifying questions and spoken progress: `ask_user` asks a question aloud and waits up to `audio.clarify_timeout_s` for a recorded answer; the agent always continues (using a reasonable assumption if no answer). `announce` lets the model speak short status updates, and the voice runtime automatically speaks throttled tool/thinking progress updates while working (`voice.speak_progress`, `progress_delay_s`, `progress_interval_s`); the indicator shows used/total action count (`used/max_steps` badge) and a bottom fill bar for timed waits (after wake word, confirmation, question timeout).
- In-app updates: download happens while the app stays open; a detached PowerShell helper (`logs/update/mydive-update-helper.ps1`, log `logs/update.log`) is launched with `CREATE_NO_WINDOW` (not `DETACHED_PROCESS`, which made PowerShell exit without running), waits for the old process to exit, runs the installer silently with `/VERYSILENT /SUPPRESSMSGBOXES /NORESTART /LANG=russian /TASKS=""` using `WaitForExit()`, and starts the new version; installer `[Run]` launches the app after silent install.
- GitHub updates (release check/download/silent install/relaunch preserving config, memory, skills and session), persistent session `.mydive/session.json`, Settings «Консоль» live tab, scheduled automations (`automation.py`, `automations` tool, Settings «Автоматизация» tab with add/edit/delete/toggle, scheduler thread), persistent memory `.mydive/memory.md`, context compaction, barge-in with `AudioPlayer` dedicated `RawOutputStream` (no cross-thread sounddevice calls), and crash/diagnostic logging in `logs/`.
- Documentation in `docs/` (`PROJECT.md`, `ARCHITECTURE.md`, `MODULES.md`, `TOOLS.md`, `DESKTOP.md`, `INSTALLER.md`, `DEVELOPMENT.md`), agent instructions in `AGENTS.md`.
- Core package `src/mydive/`:
  - `config.py`: TOML loading, `.env` loading, `${VAR}` expansion, secret helpers. `frozen.py`: frozen-build data dir `%LOCALAPPDATA%\MyDive`, config seeding, stdio redirection. `selfcheck.py`: frozen-bundle self-check written to `logs/selfcheck.json`.
  - `plugins.py`: provider resolution via built-in registry, entry points (`mydive.<category>`) and dotted paths (`package.module:ClassName`).
  - `llm/`: OpenAI-compatible client on the `openai` SDK; built-ins `opencode` (OpenCode Go, `x-opencode-session` header, `deepseek-v4.1-flash`), `openrouter`, `local`; factory `create_llm(cfg)`. Passes `reasoning_effort` from `[llm] reasoning_effort` (default `none`; allowed `""|none|minimal|low|medium|high|max`, aliases `off/disabled` normalize to `none`) to Chat Completions. `llm.max_steps` default 200 (max 20000 actions per request).
  - `context.py`: approximate token accounting (messages, images, tool schemas).
  - `memory.py`: `MemoryStore` markdown list at `.mydive/memory.md` and `SkillStore` (`.mydive/skills.md`), both untracked and injected into the system prompt.
  - `agent.py`: LLM + tool loop; history trimming; memory and learned skills injected into system prompt at start and refreshed before every step/after compaction; automatic context compaction when estimated tokens reach `llm.context_window_tokens * llm.compact_at_ratio`; `on_context` callback with used/limit/ratio; `on_progress` callback with used/total actions and current phase/tool; `ask_user`/`announce` callbacks wired to tools; background auto-learning of general skills after tool-based tasks; `adopt_session()` preserves history across settings reloads; images attached as follow-up user messages.
  - `tools/`: `screenshot` (resize, overlays, shared coordinate mapping), `mouse`/`input_queue` (`coordinate_space` screen/screenshot), `keyboard`, `windows`, `system`, `shell`, `opencode`, `browser`, `memory`, `skills`, `ask_user`, `announce`, `settings` (`get`/`set` with whitelist, validation, aliases, saves `config.toml`, signals runtime reload), `automations`.
  - `runtime/text.py`: `ask` one-shot and `chat` REPL with tool trace, confirmation and ask-user stdin prompt. `runtime/voice.py`: `VoiceAssistant` with wake listening, recording until silence, STT, agent, TTS, barge-in, persistent mic, interrupt/update monitor, voice confirmation, `ask_user` spoken interaction (suspends interrupt monitor while listening), progress/wait callbacks, throttled automatic spoken progress and delayed thinking announcement; leading wake words stripped; handles wake word/pause patterns.
- Voice pipeline details:
  - `audio/`: `AudioClip` WAV encode/decode, 16 kHz mono int16 capture (`block_ms` default 50), energy `Endpointer` (pre-roll, min speech, trailing silence `silence_ms`, max duration, start timeout `start_timeout_s`, `wait_progress`/`wait_remaining_s` for timed waits), `AudioPlayer` via dedicated `RawOutputStream`.
  - `stt/`: `local_whisper` (faster-whisper, auto CUDA/CPU, cached snapshot reuse) plus `whisper_models.py` (cache inspection and background download/progress manager), and `openai` (OpenAI-compatible `/audio/transcriptions`).
  - `tts/`: `macvox`, `piper`, `voxcpm2`, `openai`, `sapi`.
  - `wake/`: `vosk` streaming detector.
  - `models.py`: `download-models [all|wake|piper]` downloads Vosk Russian model and configured Piper voice.
- Windows desktop app (`src/mydive/desktop/`):
  - `state.py`: states `waiting_wake`, `listening`, `thinking`, `acting`, `speaking`, `paused`, `error` with Russian labels/colors/tool labels; waiting label uses configured wake phrase.
  - `indicator.py`: frameless always-on-top draggable translucent pill (default 240×46, configurable 180–460 px), pulsing dot, state text, right-side action counter badge (`used/total`), bottom bar that shows timed-wait progress while waiting and otherwise the session context fill (green/orange/red). Configurable opacity, auto-hide/fade, QSettings position/visibility, wake phrase update.
  - `activity.py`: thread-safe activity ring buffer/log, `LogWindow` («Сейчас» / «Журнал»), crash logging/faulthandler/Qt handler, guarded slots, heartbeat.
  - `settings_dialog.py`: tabs LLM (provider/model/URL/key, max actions 1–20000 default 200, reasoning select including `none`, context window/compaction), Распознавание речи (Whisper model/device/compute/language with live download progress/readiness and immediate download on selection; OpenAI), Синтез речи, Пробуждение и голос (wake phrase/aliases/model, speak replies, speak progress, language, start timeout, clarify timeout, silence, max command, RMS), Система (autostart, pause hotkey, indicator width/opacity/auto-hide, screenshot resize select, grid/crosshair defaults), Автоматизация, Консоль, О программе.
  - `settings_store.py`, `autostart.py`, `hotkey.py`, `service.py` (forwards state/transcript/answer/context/compaction/progress/wait-progress and reloads config preserving session/memory), `app.py` (tray/menu/indicator/log window, updater/resource/manual actions, automation scheduler, progress/wait signals to indicator), `scripts/mydive-desktop.pyw`.
- Frozen build & installer:
  - `packaging/desktop_entry.py` and `packaging/mydive.spec`: PyInstaller onedir windowed `MyDive.exe`; `--selfcheck` writes `logs/selfcheck.json`.
  - `installer/mydive.iss` + `installer/install_resources.ps1`: Inno Setup per-user install, Russian/English UI, optional desktop icon/autostart, fresh-install wizard for LLM/TTS/wake/pause settings, resource download/update, launch after install; preserves user config/.env/models on upgrade/uninstall.
  - `scripts/build_installer.ps1`: builds PyInstaller bundle and `dist\installer\MyDiveSetup-<version>.exe`.
- CLI (`python -m mydive`): `doctor`, `modules`, `tools`, `ask`, `chat`, `say`, `voice`, `download-models [all|wake|piper]`, `desktop [--settings]`, `selfcheck`.
- Tests: unit + offscreen Qt test suite (`QT_QPA_PLATFORM=offscreen uv run pytest -q`), plus optional live tests skipped unless `MYDIVE_LIVE_TESTS=1`.
- Live-verified on this machine: OpenCode Go `deepseek-v4.1-flash` with tools and `reasoning_effort="none"` (0 reasoning tokens, faster); OpenCode CLI tool; pycaw volume; screenshot; sounddevice playback; MacVox/VoxCPM2/SAPI/Piper synthesis; Vosk wake; faster-whisper Russian with `small`; Playwright Chrome live YouTube; desktop tray/indicator/settings; installer build/selfcheck/update helper launch.

## Change plan

| Stage | Content | Status |
|---|---|---|
| 0 | Documentation, agent instructions, config examples, GitHub repository, initial commit/push | Done |
| 1 | Core: config, LLM modules, agent loop, desktop tools (screenshot/mouse/keyboard/windows/system/shell), text CLI, tests | Done |
| 2 | Voice: audio capture/playback, VAD endpointer, Vosk wake word, STT/TTS modules, voice loop, tests | Done |
| 3 | OpenCode tool with sessions/background jobs/notifications, live tests, documentation | Done |
| 4 | Windows desktop app: tray, indicator, settings dialog, pause/resume service, tests | Done |
| 5 | Full functionality: autostart option, installer, barge-in with "Алиса, стоп", browser DOM tool, global pause hotkey, voice confirmations, persistent memory, session context indicator + compaction, settings tool, fast local Piper TTS, docs | Done |
| 6 | Action/progress limits and indicator progress, screenshot resize/grid/crosshair and screenshot-coordinate input, general skill memory, ask_user + spoken progress, reasoning off, Whisper model download in settings, updater helper fix | Done |
| 7 | Future ideas: tray overlay polish, more Piper voices download UI, memory/skills editor UI, cloud sync | Planned |
