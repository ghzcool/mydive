# MyDive

Voice-first desktop assistant for Windows with swappable local/cloud modules: wake-word listening (default «компьютер»), interruptible speech (barge-in: «компьютер, стоп» or a new command while answering), speech-to-text (local faster-whisper default `small` or cloud), an LLM agent with computer-control tools, persistent memory and auto-learned general skills, clarifying questions and spoken progress updates, session context compaction/indicator, and text-to-speech (cloud, SAPI, Piper, VoxCPM2).

> Documentation for developers and agents lives in [`docs/`](docs/); start with [`docs/PROJECT.md`](docs/PROJECT.md). Agent workflow rules are in [`AGENTS.md`](AGENTS.md).

## Features

- Continuous microphone listening with a local Vosk wake word (default «компьютер») and silence-based command end detection.
- LLM providers as modules: OpenCode Go (default `deepseek-v4.1-flash`), OpenRouter, local OpenAI-compatible server.
- Speech providers as modules: local faster-whisper STT or OpenAI-compatible STT; MacVox, OpenRouter cloud TTS (Fish Audio `fish-audio/s3-pro:free`, `fish-audio/s2.1-pro-free:free`, HeyGen `heygen/heygen-voice-1-turbo:free` or a custom model; ready voices, voice cloning from a WAV/MP3/URL reference, voice design/intonation via instructions or reference image, multi-speaker turns — also usable on the fly via the `speak` tool), local VoxCPM2, Piper, OpenAI-compatible TTS or Windows SAPI.
- Image generation as modules (experimental): local Z-Image-Turbo via the bundled stable-diffusion.cpp runtime with one-off or loaded-model modes (default 512×512; arbitrary aspect ratios limited by the chosen maximum pixel budget `images.max_pixels`; model files downloaded on demand from Hugging Face into the shared `models` folder, selectable profiles `q3_k_s`/`q4_k_s`/`q4_k_m`, no models bundled) or cloud OpenRouter Image API with selectable model; generated images are saved automatically.
- Portable media tools (experimental): installer downloads ImageMagick portable directly from the official ImageMagick release and FFmpeg portable from the official FFmpeg Windows build provider (BtbN FFmpeg-Builds, linked from ffmpeg.org) into the user data folder without system installation; agent tools `imagemagick` (info/convert/resize/crop/rotate/flip/annotate/composite/montage/run/version) and `ffmpeg` (info/convert/extract_audio/extract_frame/gif/trim/concat/run/version).
- Agent-controlled on-screen HTML overlay blocks: «текст» (rich HTML hints, numbered choice lists, colored/font-styled text) and «картинка» (pictures); multiple independent blocks, agent sets position/size/opacity/background, user can drag and resize, agent reads back the user's current coordinates/size.
- Agent tools: on-demand screenshots (resize choice, optional faint 100-px coordinate grid with edge labels, cursor crosshair even if hidden), native-resolution area capture (`screenshot_area x,y,width,height`, 1:1 pixels for precise clicks or reading tiny text), mouse/keyboard/input_queue with original screen pixels or screenshot/area coordinates directly (`coordinate_space="screenshot"`), window management, direct system actions (volume, media, clipboard, lock), shell commands, browser automation (MyDive's own hidden Playwright browser for background web tasks; visible default-browser opening for sites/YouTube the user asks to show/play), OpenCode sessions (blocking or background with completion notifications and per-project session reuse), automations, image generation and overlays, `ask_user` clarifying questions (waits for answer but continues on timeout) and `announce`/automatic spoken progress updates.
- Text mode (`ask` / `chat`) for testing without audio.

Example voice commands: «Компьютер, открой на ютубе последнее видео Linus Tech Tips», «Компьютер, поставь лайк и закрой», «Компьютер, сделай звук потише», «Компьютер, сделай андроид приложение в опенкод», «Компьютер, поддержим более старые версии Android».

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
uv run python -m mydive voice          # console voice loop; say "компьютер" + a command
```

## Windows desktop app

`uv run python -m mydive desktop` (or `.venv\Scripts\pythonw.exe scripts\mydive-desktop.pyw` without a console) starts a tray application:

- **Блокировка экрана**: пока Windows заблокирован, MyDive не реагирует на кодовое слово и не принимает голосовые команды (включая стоп/уточнения); после разблокировки прослушивание автоматически возобновляется.
- **Tray icon/menu**: open settings, show/hide the indicator, «Скрытый браузер» (checkable: own automation browser hidden for background web tasks; user-visible browser tasks use the user's Chrome profile via the MyDive Browser Bridge extension), pause/resume, quit.
- **On-screen indicator** (draggable, always on top, double-click opens settings): compact 240 px pill (width/opacity configurable) that appears on state changes and fades out smoothly while waiting; when MyDive startup finishes and it is ready to listen, it shows a green pulsing «Готов слушать» notice, holds it briefly and fades out. It also shows «Жду «компьютер»», «Слушаю…», «Думаю…», «Выполняю: …», «Говорю…», «Пауза», «Ошибка», used/total action count (e.g. `3/200`) while working, buttons on the right for the Journal and a red Stop (cancel current task/speech), plus a thin bottom bar showing wait progress while waiting and otherwise how full the session context is.
- **Журнал…** (also the Journal button on the indicator): a window with tabs «Сейчас» (live state, last command/answer, context %, buttons «Очистить контекст» and «Сжать контекст») and «Журнал» (everything that was printed to the terminal, persisted to `logs/activity.log`, clear/copy/open logs folder).
- **Settings dialog**: choose microphone («Системный по умолчанию (следовать за системой)» — автоматически переключается на новый микрофон при смене системного по умолчанию/подключении; или конкретное устройство из списка с кнопкой «Обновить список»), LLM (OpenCode / OpenRouter / local) and context window/compaction threshold, action limit (1–20000, default 200), reasoning effort including `none` (off), STT (local faster-whisper default `small` with immediate in-dialog model download progress/readiness, or OpenAI-compatible), TTS (MacVox / fast local Piper / OpenRouter TTS with Fish Audio/HeyGen models, cloning/design/instructions / VoxCPM2 / OpenAI-compatible / SAPI), **Генерация изображений** (checkbox «Включить генерацию изображений» — при выключении инструмент генерации не подключается и ассистент понимает, что генерация отключена; local Z-Image model profile select `q3_k_s`/`q4_k_s`/`q4_k_m` with download progress/readiness and runtime status, folders; or OpenRouter base URL/model/key), edit models, URLs and keys (keys stay in local `.env`), change the wake phrase and aliases, wait-after-wake/clarify/end-of-command timings, spoken progress toggle, screenshot resize choice and grid/crosshair defaults, autostart with Windows, and the global pause hotkey. The Console tab was removed from settings — live output is in the Journal window.
- **Barge-in and task control**: while MyDive is speaking or working on a task, the microphone stays open. Остановка голосом требует кодовое слово: «<кодовое слово>, стоп» (например, «компьютер, стоп») останавливает текущий ответ/задачу; одиночное «стоп» без кодового слова игнорируется. «<кодовое слово>, ещё нужно …» дополняет задачу, «<кодовое слово>, не надо … вместо этого сделай …» / «переделай …» / «нет …» меняет её на ходу, а «<кодовое слово>, <новая команда>» прерывает и сразу даёт следующую задачу. Красная кнопка Стоп на индикаторе делает то же без голоса; монитор голоса восстанавливается после ошибок микрофона/STT и больше не «гаснет» до перезапуска.
- **Tuning**: max actions per request (`llm.max_steps`, default 200, max 20000) and reasoning effort (`llm.reasoning_effort`, default `none` — reasoning disabled) are editable in Settings → LLM and via the `settings` tool.
- **Persistent memory, general skills & session context**: the agent can remember your name, preferences, persona and grammar style (`memory` tool, stored in `.mydive/memory.md` and loaded at session start/after compaction), and automatically learns abstract reusable general skills (`skills` tool, stored in `.mydive/skills.md` and injected into future tasks without task-specific details). The session is summarized automatically when the context window fills up.
- **Voice settings**: ask in voice to change the TTS voice/provider, pause timings, wake phrase, models or context limits — the agent uses the `settings` tool and the runtime reloads automatically.
- **Global hotkey** `Ctrl+Alt+M` pauses/resumes listening.
- **Автоматизация**: запланированные разовые/ежедневные/интервальные задачи (голосом через инструмент `automations` или в Настройки → Автоматизация), выполняются фоновым планировщиком; результат показывается и озвучивается.
- **Обновления с GitHub**: трей → «Проверить обновления…»; авто-проверка при запуске и каждые 12 часов; загрузка при открытом приложении, затем скрытый помощник PowerShell корректно запускает установщик без мастера и перезапускает новую версию с сохранением настроек, памяти, навыков и сессии. Репозиторий публичный, чтобы обновления работали без токена.
- **Скрытый браузер и ваш Chrome**: для фоновых веб-задач (погода, поиск, чтение страниц) MyDive использует свой отдельный браузер (Playwright-профиль) в скрытом режиме — переключатель «Скрытый браузер» есть в меню трея и индикатора. Для задач, которые вы должны видеть (включить YouTube, добавить товар в корзину, сайты с вашим логином), MyDive работает с вашим открытым Chrome и вашим профилем через расширение **MyDive Browser Bridge** (`chrome-extension/`, DOM/CDP-автоматизация без мыши по экрану). Если расширения нет, ассистент предложит его установить: откроет папку расширения и `chrome://extensions` (включите «Режим разработчика» → «Загрузить распакованное» → выберите папку `chrome-extension`), после чего расширение само подключится к MyDive.
- **Сессия сохраняется** в `.mydive/session.json` и восстанавливается после перезапуска/обновления; память в `.mydive/memory.md`; общие навыки в `.mydive/skills.md`.
- **Diagnostics**: logs are written to `logs/` (`activity.log`, `crash.log`, `desktop.log`; installed app: `%LOCALAPPDATA%\MyDive\logs`), with a «Журнал…» window and «Открыть папку логов» menu item, heartbeat lines and crash/exception hooks for silent-exit troubleshooting.

## Installer

Build a per-user Windows installer (`dist\installer\MyDiveSetup-<version>.exe`; public release currently `0.1.14`, current tree `0.1.15` experimental not yet published) with `scripts\build_installer.ps1` (PyInstaller + Inno Setup 6). The installer bundles the app (including the `chrome-extension/` folder and the stable-diffusion.cpp runtime under `_internal/sdcpp`); models and big dependency packs (playwright/vosk/onnxruntime/ctranslate2/piper_tts) are downloaded during installation from the separate `resources-v1` release and updated incrementally later. Z-Image model files are not bundled at all and download on demand from Hugging Face into the shared `%LOCALAPPDATA%\MyDive\models` folder; the stable-diffusion.cpp runtime is bundled with the app. See [`docs/INSTALLER.md`](docs/INSTALLER.md).

See [`docs/DESKTOP.md`](docs/DESKTOP.md) for desktop details.

Other text/voice commands:

```powershell
uv run python -m mydive ask "Проверь громкость звука"
uv run python -m mydive say "Привет, это тест"      # active TTS, plays audio
uv run python -m mydive tools
uv run python -m mydive modules
```

Local faster-whisper models are downloaded into `models/whisper` (ignored by git) as soon as a model is selected in the Settings dialog, with progress and readiness displayed right there.

## Switching modules

Everything is selected in `config.toml`; no code changes are needed:

```toml
[llm]
active = "opencode"        # "openrouter" | "local"

[stt]
active = "local_whisper"   # "openai"

[tts]
active = "macvox"          # "piper" | "openrouter" | "voxcpm2" | "openai" | "sapi"

[images]
active = "zimage"          # "openrouter" (cloud) or local Z-Image-Turbo

[wake]
active = "vosk"
```

See [`docs/MODULES.md`](docs/MODULES.md) for all modules, their options and how to add new ones.
