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
  - `tools/`: `screenshot`, `mouse`, `keyboard`, `windows`, `system`, `shell` with `ToolRegistry`; shell has timeout, output truncation and dangerous-command detection.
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
  - `runtime/voice.py`: `VoiceAssistant` state machine (wake listening with mic open → recording until silence with mic held → mic closed → STT → agent → TTS/player), injectable dependencies, error recovery; `run_voice(cfg)`.
- CLI (`python -m mydive`): `doctor`, `modules`, `tools`, `ask`, `chat`, `say`, `voice`, `download-models`.
- Tests: 52 unit tests passing (`uv run pytest -q`), 1 skipped live test (`tests/test_live.py`, enabled with `MYDIVE_LIVE_TESTS=1`).
- Live-verified on this machine: OpenCode Go `deepseek-v4.1-flash` with tool calls; volume status via pycaw; region screenshot; silent WAV playback via sounddevice; MacVox synthesis; Vosk wake detection on synthesized speech; faster-whisper `small` Russian transcription; local VoxCPM2 synthesis through the skill script; SAPI synthesis in English and Russian; Vosk model download.
- Not yet implemented: `opencode` agent tool and background jobs, runtime notifications, browser DOM tool, tray/overlay status, global stop hotkey, voice-mode confirmation of dangerous actions (currently refused in voice mode).

## Change plan

| Stage | Content | Status |
|---|---|---|
| 0 | Documentation, agent instructions, config examples, GitHub repository, initial commit/push | Done |
| 1 | Core: config, LLM modules (OpenCode, OpenRouter, local), agent loop, tools (screenshot, mouse, keyboard, windows, system, shell), text CLI, unit tests | Done |
| 2 | Voice: audio capture/playback, VAD endpointer, Vosk wake word, STT modules (local faster-whisper, OpenAI-compatible), TTS modules (MacVox, VoxCPM2, OpenAI-compatible, SAPI), voice loop, unit tests | Done |
| 3 | OpenCode tool (blocking/background sessions with session reuse and completion notifications), live tests for TTS/STT/wake, robustness, final documentation refresh | In progress |
| 4 | Extras: browser DOM tool, tray/overlay status, stop hotkey, voice confirmations for dangerous actions | Planned |
