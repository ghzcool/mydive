# MyDive — Project State and Change Plan

## Overview

MyDive is a voice-first desktop assistant for Windows. It continuously listens to the microphone, wakes on the phrase "Алиса", records a spoken command until a pause, transcribes it, lets an LLM agent act on the computer through tools (screen, mouse, keyboard, system actions, terminal, OpenCode), and answers with synthesized speech.

The project is deliberately modular: LLM, speech-to-text (STT), text-to-speech (TTS) and wake-word providers are interchangeable and may be local or cloud-based.

## Goals

- Continuous wake-word listening with phrase activation ("Алиса") and end-of-speech detection by silence.
- On-demand screenshot capture (not a continuous video stream) available to the LLM as a tool.
- Mouse clicks/gestures, keyboard input, direct system actions (volume, media keys, clipboard, window management), and terminal command execution.
- Control of OpenCode sessions (`opencode run`) for software tasks.
- Swappable modules with local and cloud options:
  - LLM: OpenCode Go subscription (default, `deepseek-v4.1-flash`), OpenRouter, local OpenAI-compatible server.
  - TTS: MacVox HTTP API (default), local VoxCPM2 script, OpenAI-compatible cloud TTS, Windows SAPI.
  - STT: local faster-whisper, OpenAI-compatible transcription endpoint (cloud or local server).
  - Wake word: Vosk streaming model (local).
- Text-mode interfaces for testing without audio hardware.

## Non-goals (current scope)

- Real-time video streaming to the model (screenshots are captured on demand).
- Replicating OpenAI Skydive's inference stack.
- Mobile clients, multi-user support, autonomous background agents without user commands.

## Current state

- Repository on branch `main`, remote `origin` = `git@github.com:ghzcool/mydive.git` (private). Secrets live only in the untracked local `.env`.
- Documentation in `docs/`, agent instructions in `AGENTS.md`, configuration in `config.toml` / `config.example.toml`, secret placeholders in `.env.example`.
- Core package `src/mydive/`:
  - `config.py`: TOML loading, `.env` loading, `${VAR}` expansion, required/optional secret helpers.
  - `plugins.py`: provider resolution via built-in registry, Python entry points (`mydive.<category>`) and dotted paths (`package.module:ClassName`).
  - `llm/`: `OpenAICompatibleLLM` on the `openai` SDK; built-ins `opencode` (OpenCode Go, `x-opencode-session` header, `deepseek-v4.1-flash`), `openrouter`, `local`; factory `create_llm(cfg)`.
  - `agent.py`: `Agent` loop with tool execution, screenshot images attached as follow-up `user` messages, max-step guard, confirmation callback for dangerous actions, history trimming at turn boundaries.
  - `tools/`: `screenshot`, `mouse`, `keyboard`, `windows`, `system`, `shell`, `opencode` with `ToolRegistry`; shell has timeout, output truncation and dangerous-command detection; `tools.opencode` runs the OpenCode CLI (`opencode run --format json`) with session reuse per project (stored in ignored `.mydive/opencode_sessions.json`), relative project dirs under `tools.opencode.projects_root` (auto-created), blocking `run` and background `start` jobs with `status`/`result`/`sessions`, NDJSON event parsing, optional model and auto-approve config, and completion notifications through a runtime callback.
  - `runtime/text.py`: `ask` one-shot and `chat` REPL with console tool trace and confirmation prompt.
- Voice pipeline:
  - `audio/wav.py`: `AudioClip` (mono float32) with WAV encode/decode (8/16/24/32-bit) and int16 PCM conversion.
  - `audio/vad.py`: energy-based `Endpointer` with pre-roll, speech-start detection, trailing-silence stop, minimum speech duration, max duration and start timeout.
  - `audio/capture.py`: `Microphone` over `sounddevice.RawInputStream` (16 kHz mono int16), device resolution by index/name, `record_command()`.
  - `audio/player.py`: `AudioPlayer` decoding WAV bytes and playing through `sounddevice`.
  - `stt/`: `local_whisper` (faster-whisper; auto CUDA/CPU, float16/int8 auto, model download into `models/whisper`) and `openai` (OpenAI-compatible `/audio/transcriptions`); factory `create_stt(cfg)`.
  - `tts/`: `macvox` (default; voice resolution via `/api/voices`, hazel fallback UUID, `/api/tts`), `voxcpm2` (local script, `-NoPlay -Out` with temp files), `openai` (OpenAI-compatible `/audio/speech`), `sapi` (Windows System.Speech, auto-selects a Russian voice for Cyrillic text); factory `create_tts(cfg)`.
  - `wake/`: `vosk` streaming detector with `phrase`/`aliases`, partial and final results, reset after detection; factory `create_wake(cfg)`.
  - `models.py` and `download-models`: download and unpack the Vosk Russian model into `models/vosk-model-small-ru-0.22` (already installed locally, untracked).
  - `runtime/voice.py`: `VoiceAssistant` state machine (wake listening with mic open → recording until silence with mic held → mic closed → STT → agent → TTS/player), injectable dependencies, error recovery, `notify()` for asynchronous background-job results (printed and spoken), callbacks `on_state(state, detail)`, `on_transcript`, `on_answer`, `on_notification`, cooperative cancellation via `should_continue`, `run_voice(cfg)`.
  - `runtime/text.py`: background-job notifications print to the console as `[notification] ...` in both `ask` and `chat`.
- Windows desktop app (`src/mydive/desktop/`, optional extra `desktop`: PySide6-Essentials + tomlkit; see `docs/DESKTOP.md`):
  - `state.py`: seven visual states (`waiting_wake`, `listening`, `thinking`, `acting`, `speaking`, `paused`, `error`), Russian labels/colors, Russian tool labels.
  - `indicator.py`: frameless, always-on-top, draggable 300×46 translucent pill with pulsing dot and state text; right-click menu, double click opens settings; QSettings remembers position/visibility.
  - `settings_dialog.py`: tabs LLM / Распознавание речи / Синтез речи / Пробуждение и голос / О программе. Selects active LLM, STT and TTS providers; edits model/URL/key per provider; wake phrase, aliases, Vosk model path, speak replies, language, wait-for-command timeout after wake word (`audio.start_timeout_s`), end-of-command pause (`audio.silence_ms`), max command duration, mic threshold.
  - `settings_store.py`: merges settings into `config.toml` via tomlkit (comments preserved); writes non-empty API keys only to local `.env` and applies them to the process environment.
  - `service.py`: background `AssistantService` with start/pause/resume/toggle_pause/stop/restart, cooperative cancellation, error reporting, fresh providers after config restart.
  - `app.py`: Qt tray icon with state color/tooltip/context menu (header, Настройки, Показать индикатор, Пауза/Продолжить, Выход), modal settings, single-instance Windows mutex, `pythonw` log redirection to `logs/desktop.log`.
  - `scripts/mydive-desktop.pyw` console-less launcher; CLI command `desktop` with `--settings`.
  - Wake phrase is always included in Vosk aliases even if the alias list does not mention it; changing the phrase in settings takes effect after automatic restart.
- CLI (`python -m mydive`): `doctor`, `modules`, `tools`, `ask`, `chat`, `say`, `voice`, `download-models`, `desktop`.
- Tests: 73 tests passing including offscreen Qt tests (`QT_QPA_PLATFORM=offscreen uv run pytest -q`), 3 live tests skipped unless `MYDIVE_LIVE_TESTS=1` (`tests/test_live.py`: OpenCode Go LLM, MacVox TTS, OpenCode tool creating a session via CLI).
- Live-verified on this machine: OpenCode Go `deepseek-v4.1-flash` with tool calls; `opencode run --format json` via the tool (created a file in a temp project, returned session id, stored mapping); volume status via pycaw; region screenshot; silent WAV playback via sounddevice; MacVox synthesis; Vosk wake detection on synthesized speech; faster-whisper `small` Russian transcription; local VoxCPM2 synthesis through the skill script; SAPI synthesis in English and Russian; Vosk model download; desktop app startup with real tray, indicator states, pause/resume, settings dialog rendering (screenshots checked).
- Not yet implemented (stage 5): autostart-with-Windows option, Windows installer, browser DOM tool for web/YouTube scenarios, global pause hotkey, voice-mode confirmation of dangerous actions (currently refused in voice mode), live microphone end-to-end voice session test.

## Change plan

| Stage | Content | Status |
|---|---|---|
| 0 | Documentation, agent instructions, config examples, GitHub repository, initial commit/push | Done |
| 1 | Core: config, LLM modules (OpenCode, OpenRouter, local), agent loop, tools (screenshot, mouse, keyboard, windows, system, shell), text CLI, unit tests | Done |
| 2 | Voice: audio capture/playback, VAD endpointer, Vosk wake word, STT modules (local faster-whisper, OpenAI-compatible), TTS modules (MacVox, VoxCPM2, OpenAI-compatible, SAPI), voice loop, unit tests | Done |
| 3 | OpenCode tool (blocking/background sessions with session reuse and completion notifications), live tests for LLM/TTS/OpenCode tool, robustness, documentation refresh | Done |
| 4 | Windows desktop app: tray icon, on-screen state indicator, settings dialog (LLM/STT/TTS/wake, pause and wake phrase), background service with pause/resume/restart, single instance, tests | Done |
| 5 | Full functionality coverage: autostart with Windows option, Windows installer (PyInstaller + Inno Setup), browser DOM tool, global pause hotkey, voice-mode confirmation of dangerous actions, live end-to-end checks, final documentation | In progress |
