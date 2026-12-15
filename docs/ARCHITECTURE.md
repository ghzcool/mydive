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
                                    (OpenCode / OpenRouter /    (screenshot, mouse,
                                     local OpenAI-compatible)    keyboard, windows,
                                           ▲                     system, shell, opencode)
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
2. Wake word recognized (e.g. "Алиса") — reset the detector and switch to command recording.
3. `recording` — accumulate audio (with a small pre-roll). Speech start is detected by RMS energy; recording finishes after `silence_ms` of silence following speech, or after `max_command_s`.
4. `transcribing` — run the active `STTClient` on the recorded clip.
5. `thinking/acting` — run `Agent.run(text)` (LLM + tools loop). The microphone stream is closed while processing and speaking, so the assistant does not hear itself.
6. `speaking` — synthesize an answer with the active `TTSClient` and play it. If `voice.speak_replies` is false, answers are only printed.
7. Back to `idle`.

Text mode (`mydive chat`, `mydive ask`) bypasses steps 1–4 and the player: the same `Agent` is used directly.

The runtime emits state events through callbacks: `waiting_wake` → `listening` → `thinking` (STT/LLM) → `acting` (with tool name on each tool call) → `thinking` → `speaking` → `waiting_wake`; `paused`/`error` come from the desktop service. `should_continue` is checked between audio blocks (~50 ms) so pause/stop takes effect without waiting for a command.

**Barge-in:** while an answer is spoken, `_speak_interruptible` plays WAV audio in a worker thread and keeps the microphone open feeding the wake detector. When the wake word is heard, `player.stop()` immediately stops sounddevice playback, the runtime switches to `listening`, records the next utterance until silence, and either handles a stop word locally («стоп», «остановись», etc.) or processes the new command as another turn in the same agent session (no need to wait for the previous answer to finish). Background notification speech is stopped the same way when the wake word is detected in the listen loop. The system prompt forbids the model from saying the wake word in answers to prevent self-interruption.

**Settings reload:** `settings` tool → `save_settings(config.toml)` → `_on_settings_changed` sets `assistant.reload_requested = True`. The desktop service / console voice loop closes the assistant, reloads `Config`, rebuilds providers+agent, calls `adopt_session(previous_agent)` to preserve messages/summary, and continues listening. Tools are closed via `VoiceAssistant.close()` → `Agent.close()` → `ToolRegistry.close()` (e.g. Playwright browser shutdown).

## Windows desktop layer

`src/mydive/desktop/` adds a Qt6 tray application around the voice runtime:

- `AssistantService` runs `VoiceAssistant.run_once()` in a daemon thread with pause/resume/stop/restart; Qt signals marshal its callbacks to the main thread.
- `IndicatorWindow` paints the current state (pulsing dot + Russian label) and a bottom context-fill bar (green/orange/red); `state.py` maps runtime states to labels/colors.
- `SettingsDialog` edits `config.toml` via `tomlkit`, writes entered API keys only to the local `.env`, and toggles HKCU Run autostart; saving restarts hotkey monitoring and the voice service.
- `DesktopController` owns the tray icon/menu (state, context %, settings, indicator visibility, pause/resume, quit), indicator, settings dialog, global pause hotkey monitor and service lifecycle; a Windows mutex prevents multiple instances.
- Frozen build: `frozen.py` resolves `%LOCALAPPDATA%\MyDive` as the writable root (config, .env, models, logs, `.mydive`); `selfcheck.py` validates bundled imports/models. `packaging/` holds the PyInstaller entry/spec; `installer/mydive.iss` is the Inno Setup script; `scripts/build_installer.ps1` produces `dist\installer\MyDiveSetup-<version>.exe`. See `docs/DESKTOP.md` and `docs/INSTALLER.md`.

## Agent loop

- The agent keeps an OpenAI-format message history (system prompt + recent turns).
- Each step sends messages and tool schemas to `LLMClient.complete()`.
- If the model returns tool calls, each call is parsed and executed through `ToolRegistry`; results are appended as `tool` messages.
- Screenshots returned by a tool are attached as a follow-up `user` message containing an `image_url` data URL (broad compatibility with OpenAI-compatible vision models, including tool-message restrictions).
- The loop ends when the model returns a final answer without tool calls, or when `llm.max_steps` is reached.
- Memory: `MemoryStore` (`.mydive/memory.md`) is injected into the system message and refreshed before every LLM call, so a `memory save` is visible immediately; memory is re-injected after compaction and on new sessions.
- Context: before each LLM step the approximate token usage of messages + tool schemas is estimated (`context.py`) and reported via `on_context` (`used_tokens`, `limit_tokens`, `ratio`, `percent`). When usage reaches `llm.context_window_tokens * llm.compact_at_ratio`, `_compact()` asks the LLM to summarize all but the last `llm.compact_keep_turns` user turns, stores the summary in the system message, drops old messages, re-injects memory and reports `on_compaction`. Summary failure falls back to a truncated transcript marker. `adopt_session()` transfers messages/summary to a freshly built agent after a settings reload.
- Dangerous shell commands go through a confirmation callback (text prompt in CLI, spoken yes/no question in voice mode); without a callback they are refused.
- `build_agent(..., notify=callback)` forwards the callback to `build_default_registry`, which passes it to the `opencode` tool. Background OpenCode jobs call `notify(text)` on completion: the text runtime prints `[notification] ...`; the voice runtime prints and speaks it via `VoiceAssistant.notify()` (serialized with a speech lock). The `opencode` tool keeps a per-project session map in `<root>/.mydive/opencode_sessions.json` (untracked) and creates missing project directories under `tools.opencode.projects_root`.

## Provider modules

Each capability has an abstract base class and a factory:

- `mydive.llm`: `LLMClient` (`complete(messages, tools, session_id) -> LLMResponse`).
- `mydive.stt`: `STTClient` (`transcribe(AudioClip) -> str`).
- `mydive.tts`: `TTSClient` (`synthesize(text) -> WAV bytes`).
- `mydive.wake`: `WakeWordDetector` (`feed(pcm16_bytes) -> bool`).

Factories resolve the active provider name from `config.toml`, look it up in the built-in registry, then in Python entry points (`mydive.llm`, `mydive.stt`, `mydive.tts`, `mydive.wake`), then load a `"package.module:ClassName"` path. Provider-specific options live in the same section as the provider, under `[<category>.<name>]`.

See `docs/MODULES.md` for the exact config keys and a how-to for adding a module.

## Audio

- Capture format is 16 kHz mono int16 (`sounddevice.RawInputStream`).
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
  tts/                     base + macvox + voxcpm2 + openai_compatible + sapi + registry
  wake/                    base + vosk + registry
  context.py               token estimation for context fill/compaction
  memory.py                persistent memory store (.mydive/memory.md)
  frozen.py, selfcheck.py  frozen-build data dir/stdio helpers and bundle self-check
  tools/                   base/registry + screenshot/mouse/keyboard/windows/system/shell/opencode/browser/memory/settings
  runtime/                 text REPL and voice loop (barge-in, confirmations, callbacks)
  desktop/                 Qt tray app, indicator, settings dialog, service, settings store, autostart, hotkey
tests/                     pytest unit and offscreen Qt tests
scripts/                   Console-less desktop launcher, icon generator, installer build script
packaging/                 PyInstaller entry point and spec
installer/                 Inno Setup script
assets/                    Application icon (mydive.ico)
models/                    Downloaded local models (untracked)
```

## Windows specifics

- Process is made DPI-aware at startup so screenshot pixels and pyautogui coordinates match.
- System volume uses `pycaw` (Core Audio); media keys, locking use `ctypes`/`keybd_event`.
- Typing non-ASCII text uses the clipboard + `Ctrl+V` and restores textual clipboard contents afterwards.
