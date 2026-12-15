# MyDive — Project State and Change Plan

## Overview

MyDive is a voice-first desktop assistant for Windows. It continuously listens to the microphone, wakes on the phrase "Алиса", records a spoken command until a pause, transcribes it, lets an LLM agent act on the computer through tools (screen, mouse, keyboard, system actions, terminal, OpenCode), and can answer with synthesized speech.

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

- Repository on branch `main`, remote `origin` = `git@github.com:ghzcool/mydive.git` (private).
- Documentation in `docs/`, agent instructions in `AGENTS.md`, configuration in `config.toml` / `config.example.toml`, secret placeholders in `.env.example`.
- Core package `src/mydive/`:
  - `config.py`: TOML loading, `.env` loading, `${VAR}` expansion, required/optional secret helpers.
  - `plugins.py`: provider resolution via built-in registry, Python entry points (`mydive.<category>`) and dotted paths (`package.module:ClassName`).
  - `llm/`: `OpenAICompatibleLLM` built on the `openai` SDK plus built-in `opencode` (OpenCode Go, `x-opencode-session` header), `openrouter` and `local` modules; factory `create_llm(cfg)`.
  - `agent.py`: `Agent` loop with tool execution, screenshot image attachments as follow-up `user` messages, max-step guard, confirmation callback for dangerous actions, and history trimming at turn boundaries.
  - `tools/`: `screenshot`, `mouse`, `keyboard`, `windows`, `system`, `shell` with a `ToolRegistry`; shell has timeout, output truncation and dangerous-command detection.
  - `runtime/text.py`: `ask` one-shot and `chat` REPL with console tool trace and confirmation prompt.
  - `cli.py`: commands `doctor`, `modules`, `tools`, `ask`, `chat`; `say`, `voice`, `download-models` handlers are wired to modules delivered in stage 2.
- Tests: `tests/` with 24 unit tests passing (`uv run pytest -q`) and an optional live OpenCode check (`tests/test_live.py`, enabled with `MYDIVE_LIVE_TESTS=1`).
- Live-verified on this machine: OpenCode Go `deepseek-v4.1-flash` chat completion with tool calling, `system` volume status via pycaw, region screenshot capture.
- Not yet implemented: STT, TTS, wake word, audio runtime, `voice`/`say`/`download-models` behavior, OpenCode tool.

## Change plan

| Stage | Content | Status |
|---|---|---|
| 0 | Documentation, agent instructions, config examples, GitHub repository, initial commit/push | Done |
| 1 | Core: config, LLM modules (OpenCode, OpenRouter, local), agent loop, tools (screenshot, mouse, keyboard, windows, system, shell), text CLI, unit tests | Done |
| 2 | Voice: audio capture/playback, VAD endpointer, Vosk wake word, STT modules (local faster-whisper, OpenAI-compatible), TTS modules (MacVox, VoxCPM2, OpenAI-compatible, SAPI), voice loop, unit tests | In progress |
| 3 | OpenCode tool (blocking/background sessions), notifications, robustness, documentation refresh, live checks | Planned |
| 4 | Extras: browser DOM tool, tray/overlay status, stop hotkey, richer confirmations | Planned |
