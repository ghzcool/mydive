# MyDive

Voice-first desktop assistant with swappable local/cloud modules: wake-word listening ("Алиса"), speech-to-text, an LLM agent with computer-control tools, and text-to-speech.

> Documentation for developers and agents lives in [`docs/`](docs/); start with [`docs/PROJECT.md`](docs/PROJECT.md). Agent workflow rules are in [`AGENTS.md`](AGENTS.md).

## Features

- Continuous microphone listening with a local Vosk wake word ("Алиса") and silence-based command end detection.
- LLM providers as modules: OpenCode Go (default `deepseek-v4.1-flash`), OpenRouter, local OpenAI-compatible server.
- Speech providers as modules: local faster-whisper STT or OpenAI-compatible STT; MacVox, local VoxCPM2, OpenAI-compatible TTS or Windows SAPI.
- Agent tools: on-demand screenshots, mouse/keyboard, window management, direct system actions (volume, media, clipboard, lock), shell commands, and OpenCode sessions (blocking or background with completion notifications and per-project session reuse).
- Text mode (`ask` / `chat`) for testing without audio.

Example voice commands: «Алиса, открой на ютубе последнее видео Linus Tech Tips», «Алиса, поставь лайк и закрой», «Алиса, сделай звук потише», «Алиса, сделай андроид приложение в опенкод», «Алиса, поддержим более старые версии Android».

## Quickstart

```powershell
uv venv --python 3.12
uv sync --extra stt --extra wake --extra desktop --extra dev
Copy-Item .env.example .env    # put real keys in .env; it is git-ignored
uv run python -m mydive download-models
uv run python -m mydive doctor
uv run python -m mydive desktop        # Windows tray app + on-screen indicator + settings
# or text-only:
uv run python -m mydive chat
uv run python -m mydive voice          # console voice loop; say "Алиса" + a command
```

## Windows desktop app

`uv run python -m mydive desktop` (or `.venv\Scripts\pythonw.exe scripts\mydive-desktop.pyw` without a console) starts a tray application:

- **Tray icon/menu**: open settings, show/hide the indicator, pause/resume, quit.
- **On-screen indicator** (draggable, always on top, double-click opens settings): shows «Жду «Алиса»», «Слушаю…», «Думаю…», «Выполняю: …», «Говорю…», «Пауза», «Ошибка».
- **Settings dialog**: choose LLM (OpenCode / OpenRouter / local), STT (local faster-whisper / OpenAI-compatible) and TTS (MacVox / VoxCPM2 / OpenAI-compatible / SAPI), edit models, URLs and keys (keys stay in local `.env`), change the wake phrase and aliases, wait-for-command timeout after the wake word, end-of-command pause, and other voice options.

See [`docs/DESKTOP.md`](docs/DESKTOP.md) for details.

Other text/voice commands:

```powershell
uv run python -m mydive ask "Проверь громкость звука"
uv run python -m mydive say "Привет, это тест"      # active TTS, plays audio
uv run python -m mydive tools
uv run python -m mydive modules
```

The first faster-whisper run downloads its model into `models/whisper` (ignored by git).

## Switching modules

Everything is selected in `config.toml`; no code changes are needed:

```toml
[llm]
active = "opencode"        # "openrouter" | "local"

[stt]
active = "local_whisper"   # "openai"

[tts]
active = "macvox"          # "voxcpm2" | "openai" | "sapi"

[wake]
active = "vosk"
```

See [`docs/MODULES.md`](docs/MODULES.md) for all modules, their options and how to add new ones.
