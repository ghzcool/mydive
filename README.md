# MyDive

Voice-first desktop assistant for Windows with swappable local/cloud modules: wake-word listening ("Алиса"), interruptible speech (barge-in: «Алиса, стоп» or a new command while answering), speech-to-text, an LLM agent with computer-control tools, persistent memory, session context compaction/indicator, and text-to-speech (cloud, SAPI, Piper, VoxCPM2).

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
uv sync --extra stt --extra wake --extra desktop --extra browser --extra piper --extra dev
Copy-Item .env.example .env    # put real keys in .env; it is git-ignored
uv run python -m mydive download-models   # Vosk wake model + configured Piper voice
uv run python -m mydive doctor
uv run python -m mydive desktop        # Windows tray app + on-screen indicator + settings
# or text-only:
uv run python -m mydive chat
uv run python -m mydive voice          # console voice loop; say "Алиса" + a command
```

## Windows desktop app

`uv run python -m mydive desktop` (or `.venv\Scripts\pythonw.exe scripts\mydive-desktop.pyw` without a console) starts a tray application:

- **Tray icon/menu**: open settings, show/hide the indicator, pause/resume, quit.
- **On-screen indicator** (draggable, always on top, double-click opens settings): compact 240 px pill (width/opacity configurable) that appears on state changes and fades out smoothly while waiting; shows «Жду «Алиса»», «Слушаю…», «Думаю…», «Выполняю: …», «Говорю…», «Пауза», «Ошибка», plus a thin bottom bar showing how full the session context is.
- **Журнал…** in the tray/indicator menu: a window with tabs «Сейчас» (live state, last command/answer, context %) and «Журнал» (everything that was printed to the terminal, persisted to `logs/activity.log`).
- **Settings dialog**: choose LLM (OpenCode / OpenRouter / local) and context window/compaction threshold, STT (local faster-whisper / OpenAI-compatible), TTS (MacVox / fast local Piper / VoxCPM2 / OpenAI-compatible / SAPI), edit models, URLs and keys (keys stay in local `.env`), change the wake phrase and aliases, wait-for-command timeout after the wake word, end-of-command pause, autostart with Windows, and the global pause hotkey.
- **Barge-in and task control**: while MyDive is speaking or working on a task, the microphone stays open. Say «<кодовое слово>, стоп» to stop the current answer/task, «<кодовое слово>, ещё нужно …» to add to the running task, «<кодовое слово>, не надо … вместо этого сделай …» to change it on the fly, or «<кодовое слово>, <new command>» to interrupt and give the next task immediately.
- **Tuning**: max actions per request (`llm.max_steps`, default 30) and reasoning effort (`llm.reasoning_effort`, default `low`) are editable in Settings → LLM and via the `settings` tool.
- **Persistent memory & session context**: the agent can remember your name, preferences, persona and grammar style (`memory` tool, stored in `.mydive/memory.md` and loaded at session start/after compaction). The session is summarized automatically when the context window fills up.
- **Voice settings**: ask in voice to change the TTS voice/provider, pause timings, wake phrase, models or context limits — the agent uses the `settings` tool and the runtime reloads automatically.
- **Global hotkey** `Ctrl+Alt+M` pauses/resumes listening.
- **Автоматизация**: запланированные разовые/ежедневные/интервальные задачи (голосом через инструмент `automations` или в Настройки → Автоматизация), выполняются фоновым планировщиком; результат показывается и озвучивается.
- **Обновления с GitHub**: трей → «Проверить обновления…»; авто-проверка при запуске и каждые 12 часов; установка без мастера с сохранением настроек, памяти и сессии. Репозиторий публичный, чтобы обновления работали без токена.
- **Настройки → Консоль**: живой вывод того, что происходит в программе прямо сейчас, плюс текущее состояние и контекст.
- **Сессия сохраняется** в `.mydive/session.json` и восстанавливается после перезапуска/обновления; память в `.mydive/memory.md`.
- **Diagnostics**: logs are written to `logs/` (`activity.log`, `crash.log`, `desktop.log`; installed app: `%LOCALAPPDATA%\MyDive\logs`), with a «Журнал…» window and «Открыть папку логов» menu item, heartbeat lines and crash/exception hooks for silent-exit troubleshooting.

## Installer

Build a per-user Windows installer (`dist\installer\MyDiveSetup-0.1.0.exe`) with `scripts\build_installer.ps1` (PyInstaller + Inno Setup 6). The installer bundles the app, Vosk model and two fast Piper voices. See [`docs/INSTALLER.md`](docs/INSTALLER.md).

See [`docs/DESKTOP.md`](docs/DESKTOP.md) for desktop details.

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
