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

The runtime emits state events through callbacks: `waiting_wake` → `listening` → `thinking` (STT/LLM) → `acting` (with tool name on each tool call) → `thinking` → `speaking` → `waiting_wake`; `paused`/`error` come from the desktop service. `should_continue` is checked between 100 ms audio blocks so pause/stop takes effect without waiting for a command.

## Windows desktop layer

`src/mydive/desktop/` adds a Qt6 tray application around the voice runtime:

- `AssistantService` runs `VoiceAssistant.run_once()` in a daemon thread with pause/resume/stop/restart; Qt signals marshal its callbacks to the main thread.
- `IndicatorWindow` paints the current state as a draggable always-on-top pill; `state.py` maps runtime states to Russian labels and colors.
- `SettingsDialog` edits `config.toml` via `tomlkit` and writes entered API keys only to the local `.env`; saving restarts the service with a freshly loaded config.
- `DesktopController` owns the tray icon/menu, indicator, settings dialog and service lifecycle; a Windows mutex prevents multiple instances.
- See `docs/DESKTOP.md` for details.

## Agent loop

- The agent keeps an OpenAI-format message history (system prompt + recent turns).
- Each step sends messages and tool schemas to `LLMClient.complete()`.
- If the model returns tool calls, each call is parsed and executed through `ToolRegistry`; results are appended as `tool` messages.
- Screenshots returned by a tool are attached as a follow-up `user` message containing an `image_url` data URL (broad compatibility with OpenAI-compatible vision models, including tool-message restrictions).
- The loop ends when the model returns a final answer without tool calls, or when `llm.max_steps` is reached.
- Dangerous shell commands go through an optional confirmation callback; without a callback they are refused.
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
  tools/                   base/registry + screenshot/mouse/keyboard/windows/system/shell/opencode
  runtime/                 text REPL and voice loop
  desktop/                 Qt tray app, indicator, settings dialog, service, settings store
tests/                     pytest unit and offscreen Qt tests
scripts/                   Console-less desktop launcher (mydive-desktop.pyw)
```

## Windows specifics

- Process is made DPI-aware at startup so screenshot pixels and pyautogui coordinates match.
- System volume uses `pycaw` (Core Audio); media keys, locking use `ctypes`/`keybd_event`.
- Typing non-ASCII text uses the clipboard + `Ctrl+V` and restores textual clipboard contents afterwards.
