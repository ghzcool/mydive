# MyDive — Project State and Change Plan

## Overview

MyDive is a voice-first desktop assistant for Windows. It continuously listens to the microphone, wakes on the phrase "Алиса", records a spoken command until a pause, transcribes it, lets an LLM agent act on the computer through tools (screen, mouse, keyboard/browser, system actions, terminal, OpenCode, persistent memory, settings) and answers with synthesized speech. Speech playback is interruptible by the wake word (barge-in): saying "Алиса, стоп" stops speech, and "Алиса, <new command>" starts the next task without waiting for the answer to finish.

The project is modular: LLM, STT, TTS and wake-word providers are interchangeable and may be local or cloud-based. A Windows desktop app (tray icon, on-screen state/context indicator, settings dialog) and an installer are included.

## Goals

- Continuous wake-word listening with phrase activation and pause-based command end detection; wake phrase and both pause timings are configurable.
- Barge-in during speech playback: wake word interrupts TTS immediately, then a stop word or a new command is handled.
- On-demand screenshot capture (not a continuous video stream) available to the LLM as a tool.
- Mouse/keyboard input, direct system actions, browser automation (Chrome/Edge via Playwright), terminal commands, OpenCode session control.
- Persistent memory for important facts/preferences (name, persona, grammar/gender style), injected at session start and after compaction; plus compaction and a context fill indicator.
- Voice-accessible program settings via the `settings` tool (TTS voice/provider, pause timings, wake phrase, models, context limits, etc.).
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

- Repository on branch `main`, remote `origin` = `git@github.com:ghzcool/mydive.git` (private). Secrets live only in the untracked local `.env`.
- Public repository (changed from private to public so the in-app updater can check GitHub releases and download installers without a token; optional `GITHUB_TOKEN` is still supported). Released installer assets: `v0.1.0`, `v0.1.1`, `v0.1.2` and `v0.1.4`; `v0.1.4` adds GitHub updates (release check/download/silent install/relaunch preserving config, memory and session), persistent session `.mydive/session.json`, Settings «Консоль» live tab, scheduled automations (`automation.py`, `automations` tool, Settings «Автоматизация» tab with add/edit/delete/toggle, scheduler thread), plus all earlier features.
- Documentation in `docs/` (`PROJECT.md`, `ARCHITECTURE.md`, `MODULES.md`, `TOOLS.md`, `DESKTOP.md`, `INSTALLER.md`, `DEVELOPMENT.md`), agent instructions in `AGENTS.md`.
- Core package `src/mydive/`:
  - `config.py`: TOML loading, `.env` loading, `${VAR}` expansion, secret helpers. `frozen.py`: frozen-build data dir `%LOCALAPPDATA%\MyDive`, config seeding, stdio redirection. `selfcheck.py`: frozen-bundle self-check written to `logs/selfcheck.json`.
  - `plugins.py`: provider resolution via built-in registry, entry points (`mydive.<category>`) and dotted paths (`package.module:ClassName`).
  - `llm/`: OpenAI-compatible client on the `openai` SDK; built-ins `opencode` (OpenCode Go, `x-opencode-session` header, `deepseek-v4.1-flash`), `openrouter`, `local`; factory `create_llm(cfg)`. Passes `reasoning_effort` from `[llm] reasoning_effort` (default `low`; allowed `""|minimal|low|medium|high|max`) to Chat Completions. `llm.max_steps` default 30 (actions budget per request).
  - `context.py`: approximate token accounting (messages, images, tool schemas).
  - `memory.py`: `MemoryStore` markdown list at `.mydive/memory.md` (untracked).
  - `agent.py`: LLM + tool loop; history trimming; memory injected into system prompt at start and refreshed before every step/after compaction; automatic context compaction when estimated tokens reach `llm.context_window_tokens * llm.compact_at_ratio` (LLM summary of older turns, keeps last `llm.compact_keep_turns` turns, keeps memory re-injected, notifies via `on_compaction`); `on_context` callback with used/limit/ratio; `adopt_session()` preserves history across settings reloads; images attached as follow-up user messages.
  - `tools/`: `screenshot`, `mouse`, `keyboard`, `windows`, `system`, `shell` (timeout, truncation, dangerous-command detection), `opencode` (blocking/background CLI sessions with per-project session reuse in `.mydive/opencode_sessions.json`, projects under `projects_root`, completion notifications), `browser` (Playwright on installed Chrome/Edge with persistent profile: `open`, `youtube_search`, `youtube_play`, `youtube_latest`, `like` with already-liked guard and state confirmation, `text`, `click`, `fill`, `press`, `page_screenshot`, `close`, `close_browser`), `memory` (`save`/`list`/`delete`/`clear`), `settings` (`get`/`set` with whitelist, validation, aliases like `tts.voice`, `wake.phrase`, `audio.pause`, saves `config.toml`, signals runtime reload).
  - `runtime/text.py`: `ask` one-shot and `chat` REPL with tool trace and confirmation prompt. `runtime/voice.py`: `VoiceAssistant` with wake listening, recording until silence, STT, agent, TTS. After the wake word it uses `_capture_command_after_wake()`: if the wake detector fires mid-word and the first window contains only the wake-word tail (too short) or a wake-word-only transcript, it keeps listening (up to 4 windows, flushing stale mic buffer) instead of dropping to waiting — handles «Алиса … пауза … команда». Leading wake words are stripped from transcripts. **Barge-in**: while an answer is spoken a background playback thread plays TTS while the mic stays open and Vosk listens — the wake word immediately stops playback and records the next command (stop words like "стоп"/"а стоп" handled locally; otherwise the new command is processed in the same session, preserving context); background notifications also stop on wake. **Interrupting/updating a running task**: the microphone input stream is opened once and kept open across listening/agent/speaking phases (flushed before each phase; closed only on service stop/reload), avoiding PortAudio open/close races and giving the monitor a reliable stream. While the agent is thinking or executing tools, a monitor thread listens for the wake phrase (`agent_interrupt_monitor=True` in `build_voice_assistant`, logs `[voice] interrupt monitor: wake word detected`): «<wake>, стоп» calls `Agent.request_cancel()` (cancels the LLM wait/tool call, `Tool.cancel()` kills running shell/OpenCode/browser operations, appends valid synthetic tool results and raises `TaskCancelled`, no spoken reply); «<wake>, ещё нужно …» injects a supplement message into the agent inbox without cancelling; «<wake>, не надо … вместо этого сделай …» interrupts the current step and injects a correction. Agent runs LLM/tool calls in worker threads and polls cancel/interrupt events every 50 ms; supplements are drained before each LLM step and before accepting a final answer. Voice-mode confirmation for dangerous shell commands asks "скажи да или нет" and decides by recognized yes/no words. Emits state/transcript/answer/context/compaction callbacks and supports cooperative pause/stop.
- Voice pipeline details:
  - `audio/`: `AudioClip` WAV encode/decode, 16 kHz mono int16 capture (`block_ms` default 50), energy `Endpointer` (pre-roll, min speech, trailing silence `silence_ms`, max duration, start timeout `start_timeout_s`), `AudioPlayer` via sounddevice.
  - `stt/`: `local_whisper` (faster-whisper, auto CUDA/CPU) and `openai` (OpenAI-compatible `/audio/transcriptions`).
  - `tts/`: `macvox` (default; LAN HTTP API, voice resolution + hazel fallback), `piper` (fast local ONNX neural TTS on CPU, ~2× real-time, ~60 MB voice; `ru_RU-irina-medium` default and `ru_RU-dmitri-medium` bundled/available, configurable voice/device/length_scale), `voxcpm2` (local script), `openai` (OpenAI-compatible `/audio/speech`), `sapi` (Windows System.Speech with automatic Russian voice selection for Cyrillic). Factory `create_tts(cfg)`; switching providers is one config line.
  - `wake/`: `vosk` streaming detector; configured `phrase` is always matched even if `aliases` omits it; phrase changes take effect after reload.
  - `models.py`: `download-models [all|wake|piper]` downloads Vosk Russian model and the configured Piper voice.
- Windows desktop app (`src/mydive/desktop/`):
  - `state.py`: states `waiting_wake`, `listening`, `thinking`, `acting`, `speaking`, `paused`, `error` with Russian labels/colors/tool labels. The waiting label uses the configured wake phrase (e.g. «Жду «Джарвис»» when `wake.vosk.phrase = "джарвис"`), not a hardcoded «Алиса».
  - `indicator.py`: frameless always-on-top draggable translucent pill (default 240×46, configurable 180–460 px), pulsing dot, state text, bottom context-fill bar (green < 50%, orange < 75%, red ≥ 75%). Configurable opacity (0.25–1.0, default 0.85). Auto-hide mode (default on): appears with a short fade on every state change, fades out smoothly after a delay when returning to `waiting_wake`; `error`/`paused` stay visible. Right-click menu, double click settings; QSettings remembers position/visibility master toggle. `set_wake_phrase()` updates the waiting label immediately when the wake phrase changes.
  - `activity.py`: `ActivityLog` thread-safe ring buffer + `logs/activity.log` persistence; `TeeStream`/`install_activity_capture()` tees stdout/stderr/logging from all threads into the log; `LogWindow` non-modal window with tabs «Сейчас» (live state, detail, last transcript, last answer, context %) and «Журнал» (read-only monospace terminal log with path label, clear/copy/«Открыть папку логов»). `install_crash_logging()` enables `faulthandler` + `sys.excepthook`/`threading.excepthook` writing to `logs/crash.log`; `install_qt_message_handler()` routes Qt warnings/fatal messages there; controller slots are wrapped with `_guard_slot` so Python exceptions are logged instead of aborting the Qt app; a 5-minute heartbeat and start/quit/atexit markers are written to the activity log and crash log. All `sounddevice` playback (answers, notifications, confirmations) is serialized by a single lock to prevent concurrent `sd.play()` calls.
  - `settings_dialog.py`: tabs LLM (provider/model/URL/key per provider, max actions per request `llm.max_steps` 1–200, reasoning effort select `llm.reasoning_effort`, context window tokens, compaction threshold %), Распознавание речи (dropdowns for Whisper models, device, compute type, language, OpenAI models), Синтез речи (MacVox voice list fetched from server `/api/voices`, Piper voice select with installed markers, SAPI installed voices list, OpenAI TTS voices/models, VoxCPM2 script/mode/device), Пробуждение и голос (wake phrase, aliases, Vosk model path/status, speak replies, language select, wait-for-command after wake word `start_timeout_s`, end-of-command pause `silence_ms`, max command duration, mic threshold), Система (autostart checkbox, pause hotkey, indicator width/opacity/auto-hide), О программе. Enumerable fields use selects (`QComboBox`) with valid choices instead of free-form text; model IDs/Base URLs use editable combos with valid presets and hints.
  - `settings_store.py`: tomlkit merge into `config.toml` (comments preserved) and `.env` key updates.
  - `autostart.py`: HKCU Run value `MyDive`; frozen builds store the exe path, dev runs store `pythonw -m mydive desktop --config <config>`.
  - `hotkey.py`: global pause/resume hotkey (default `ctrl+alt+m`, configurable/empty disables) via GetAsyncKeyState polling; validated in settings.
  - `service.py`: background `AssistantService` with start/pause/resume/toggle_pause/stop/restart, cooperative cancellation, error reporting, automatic reload on settings tool changes (session history adopted, memory preserved), context/compaction callbacks.
  - `app.py`: Qt tray icon with state color/tooltip/context %, tray/indicator menu (state, context %, Настройки, Журнал, Открыть папку логов, Показать индикатор, Пауза/Продолжить, Выход), tray notifications for background jobs/compaction/errors, log window integration, indicator width/opacity/auto-hide synchronization, single-instance mutex, `pythonw` logs to `logs/desktop.log`.
  - `scripts/mydive-desktop.pyw` console-less dev launcher; `desktop` CLI command (`--settings`).
- Frozen build & installer:
  - `packaging/desktop_entry.py` and `packaging/mydive.spec`: PyInstaller onedir windowed `MyDive.exe` (Qt, all providers, Playwright driver, Piper, faster-whisper, vosk, opencode tool support); `--selfcheck` writes `logs/selfcheck.json`.
  - `installer/mydive.iss`: Inno Setup per-user install (`{localappdata}\Programs\MyDive`), Russian/English UI, app icon `assets/mydive.ico`; installs Vosk model and two Piper voices into `{localappdata}\MyDive\models`, seeds `config.toml` only if missing; custom wizard pages collect initial settings on fresh install: LLM provider (OpenCode Go / OpenRouter / local), API key (saved only to local `.env`), model, Base URL, TTS voice (Piper Irina default, Piper Dmitry, MacVox Hazel, SAPI), wake phrase, wait-for-command timeout after wake word, end-of-command pause; writes them into config.toml/.env after install and never overwrites existing user config on reinstall. Start Menu shortcuts, optional desktop icon, optional autostart task (HKCU Run), launch after install; uninstall removes app/models but keeps `config.toml`/`.env`.
  - `scripts/build_installer.ps1`: builds PyInstaller bundle and compiles installer into `dist\installer\MyDiveSetup-<version>.exe`.
- CLI (`python -m mydive`): `doctor`, `modules`, `tools`, `ask`, `chat`, `say`, `voice`, `download-models [all|wake|piper]`, `desktop [--settings]`, `selfcheck`.
- Tests: unit + offscreen Qt test suite (`QT_QPA_PLATFORM=offscreen uv run pytest -q`), plus optional live tests skipped unless `MYDIVE_LIVE_TESTS=1`.
- Live-verified on this machine: OpenCode Go `deepseek-v4.1-flash` with tools; OpenCode CLI tool; pycaw volume; screenshot; sounddevice playback; MacVox, VoxCPM2, SAPI, and Piper synthesis (Piper warm short utterance ~0.7 s CPU); Vosk wake on synthesized speech; faster-whisper Russian; Playwright Chrome live YouTube search and latest-video lookup for Linus Tech Tips; desktop app tray/indicator/settings rendering, pause/resume; installer build/install/selfcheck (see `docs/INSTALLER.md`).

## Change plan

| Stage | Content | Status |
|---|---|---|
| 0 | Documentation, agent instructions, config examples, GitHub repository, initial commit/push | Done |
| 1 | Core: config, LLM modules, agent loop, desktop tools (screenshot/mouse/keyboard/windows/system/shell), text CLI, tests | Done |
| 2 | Voice: audio capture/playback, VAD endpointer, Vosk wake word, STT/TTS modules, voice loop, tests | Done |
| 3 | OpenCode tool with sessions/background jobs/notifications, live tests, documentation | Done |
| 4 | Windows desktop app: tray, indicator, settings dialog, pause/resume service, tests | Done |
| 5 | Full functionality: autostart option, installer, barge-in with "Алиса, стоп", browser DOM tool, global pause hotkey, voice confirmations, persistent memory, session context indicator + compaction, settings tool, fast local Piper TTS, docs | Done |
| 6 | Future ideas: tray overlay polish, more Piper voices download UI, memory editor UI, cloud sync | Planned |
