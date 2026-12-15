# MyDive

Voice-first desktop assistant with swappable local/cloud modules: wake-word listening ("Алиса"), speech-to-text, an LLM agent with computer-control tools, and text-to-speech.

> Documentation for developers and agents lives in [`docs/`](docs/); start with [`docs/PROJECT.md`](docs/PROJECT.md). Agent workflow rules are in [`AGENTS.md`](AGENTS.md).

## Features

- Continuous microphone listening with a Vosk wake word and silence-based command end detection.
- LLM providers as modules: OpenCode Go (default `deepseek-v4.1-flash`), OpenRouter, local OpenAI-compatible server.
- Speech providers as modules: local faster-whisper STT, OpenAI-compatible STT; MacVox, local VoxCPM2, OpenAI-compatible TTS, Windows SAPI.
- Agent tools: on-demand screenshots, mouse/keyboard, window management, direct system actions (volume, media, clipboard, lock), shell commands, OpenCode sessions.
- Text mode (`ask` / `chat`) for testing without audio.

## Quickstart

```powershell
uv venv --python 3.12
uv sync --extra stt --extra wake --extra dev
Copy-Item .env.example .env    # put real keys in .env; it is git-ignored
uv run python -m mydive doctor
uv run python -m mydive chat
uv run python -m mydive ask "Проверь громкость звука"
```

Voice commands (`voice`, `say`, `download-models`) are delivered by stage 2 of the change plan in [`docs/PROJECT.md`](docs/PROJECT.md).

Switch providers by editing `config.toml`, for example:

```toml
[llm]
active = "opencode"   # "openrouter" | "local"

[tts]
active = "macvox"     # "voxcpm2" | "openai" | "sapi"

[stt]
active = "local_whisper"  # "openai"
```

See [`docs/MODULES.md`](docs/MODULES.md) for all modules and extension points.
