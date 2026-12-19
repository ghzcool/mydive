# MyDive

Voice-first desktop assistant for Windows with swappable local/cloud modules: wake-word listening (default «компьютер»), interruptible speech (barge-in: «компьютер, стоп» or a new command while answering), speech-to-text (local faster-whisper default `small` or cloud), an LLM agent with computer-control tools, persistent memory and auto-learned general skills, clarifying questions and spoken progress updates, session context compaction/indicator, and text-to-speech (cloud, SAPI, Piper, VoxCPM2).

> Documentation for developers and agents lives in [`docs/`](docs/); start with [`docs/PROJECT.md`](docs/PROJECT.md). Agent workflow rules are in [`AGENTS.md`](AGENTS.md).
>
> Понятная инструкция для пользователя с картинками и примерами: [`docs/user_guide/index.html`](docs/user_guide/index.html) (также открывается из меню MyDive → «Инструкция»).

## Features

- Continuous microphone listening with a local Vosk wake word (default «компьютер») and silence-based command end detection.
- LLM providers as modules: OpenCode Go (default `deepseek-v4.1-flash`), OpenRouter, local OpenAI-compatible server.
- Speech providers as modules: local faster-whisper STT or OpenAI-compatible STT; MacVox, OpenRouter cloud TTS (Fish Audio `fish-audio/s3-pro:free`, `fish-audio/s2.1-pro-free:free`, HeyGen `heygen/heygen-voice-1-turbo:free` or a custom model; ready voices, voice cloning from a WAV/MP3/URL reference, voice design/intonation via instructions or reference image, multi-speaker turns — also usable on the fly via the `speak` tool), local VoxCPM2, Piper, OpenAI-compatible TTS or Windows SAPI.
- Image generation as modules (experimental): local Z-Image-Turbo via the bundled stable-diffusion.cpp runtime with one-off or loaded-model modes (default 512×512; arbitrary aspect ratios limited by the chosen maximum pixel budget `images.max_pixels`; model files downloaded on demand from Hugging Face into the shared `models` folder, selectable profiles `q3_k_s`/`q4_k_s`/`q4_k_m`, no models bundled) or cloud OpenRouter Image API with selectable model; generated images are saved automatically.
- Portable media tools (experimental): installer downloads ImageMagick portable directly from the official ImageMagick release and FFmpeg portable from the official FFmpeg Windows build provider (BtbN FFmpeg-Builds, linked from ffmpeg.org) into the user data folder without system installation; agent tools `imagemagick` (info/convert/resize/crop/rotate/flip/annotate/composite/montage/run/version) and `ffmpeg` (info/convert/extract_audio/extract_frame/gif/trim/concat/run/version).
- Agent-controlled on-screen overlay blocks: «Текст» (rich HTML hints, numbered choice lists, colored/font-styled text), «Картинка» (pictures), «Видео» (local/network video with play/pause/seek/volume/fullscreen, fading action icon and progress bar with remaining time) and «Сайт» (embedded website with navigate/back/forward/zoom/JavaScript/click/fill control and optional true per-pixel transparent background via `web_transparent=true` so transparent pages show the desktop). Multiple independent blocks; agent sets position/size/opacity/background, user can drag and resize, agent reads back live geometry, scrolls text blocks via tool and controls video/site actions. Block header and colored border are optional (`header=false`, `border=false`; fullscreen video hides both automatically). Blocks support invisible groups (`group`, show/hide/clear group operations, e.g. «скрой игровые блоки») and are saved/restored automatically across app restarts.
- Agent tools: local file tools `read_file` (encoding + line range, size, lines), `write_file` (UTF-8 atomic), `edit_file` (exact substring), `search_files` (filename mask + content/regex with line numbers) and `batch_files` (multiple files/dirs in one call, directory listings with sizes+encodings and file info); on-demand screenshots (resized to `max_width` with a screen-coordinate grid by default: auto/fixed screen-px step, >=12 px translucent-plaque labels on top/bottom and left/right in real screen pixels including negative monitor origins, cursor crosshair even if hidden, or capture a window by title; `screenshot_batch` repeats this for several targets), native-resolution area capture (`screenshot_area x,y,width,height` or window title, 1:1 pixels with screen-coordinate labels already including origin for precise clicks or reading tiny text), mouse/keyboard/input_queue using screen pixels only (read the grid label and pass it as-is; no `coordinate_space`/scale recalculation, legacy option warns), window management with title filter, geometry inspection, move/resize; dedicated `screenshot_window` window capture by title; direct system actions (volume, media, clipboard, lock), shell commands (PowerShell default, UTF-8 output, explicit truncation notices, background jobs with log/status/read_log/stop), browser automation (MyDive's own hidden Playwright browser for background web tasks; visible default-browser opening for sites/YouTube the user asks to show/play), OpenCode sessions (blocking or background with completion notifications and per-project session reuse), automations, image generation and overlays, `logs` app-log reader, `state` runtime/speech/queue/pending-report inspection, `speak` with global playback coordination/status/wait and duplicate suppression, hidden console windows for all terminal/PowerShell child processes (the «Активные сессии» tab lives in the «Активность и журнал» window), extended tools: system brightness/per-device volume/Bluetooth/clipboard history+quick pick, process list and closing hung apps (`processes`), desktop toast notifications (`notify`), background input into a specific window (`window_input`), timed screenshot bursts (`screenshot_burst`) and multi-area/window batch screenshots with captions (`screenshot_batch`), browser tabs/PDF printing/batch URL text (`browser`), video frame extraction and batch FFmpeg jobs (`ffmpeg`), batch overlays and batch memory/skills operations, parallel batch child sessions with optional active filter, and temp tool files under `%TEMP%/MyDive`, `ask_user` clarifying questions (waits for answer but continues on timeout) and `announce`/automatic spoken progress updates.
- Local interactive web pages (`webui` tool + localhost server): the agent can create HTML pages with buttons/forms, show them in a «Сайт» block or the default browser, and receive click/input events through server APIs to react to the user's choices.
- Reusable background child sessions (`child_sessions` tool + «Активность и журнал» → «Активные сессии» tab): the main session has no action-count cap, but only a restricted set of standalone one-step tools plus `child_sessions` (`MAIN_SESSION_TOOLS`); its prompt catalogs every MyDive tool and lists the ones unavailable to the main session (shell, files, OpenCode, browser, screenshots/input/windows, media, image generation, web UI, processes, logs) so it delegates tasks needing them immediately to background workers with those tool names allocated and a stable domain role (parallel children via one non-blocking `batch` call or parallel start calls; there is no blocking wait action). Similar tasks reuse idle sessions with the same role/tools (busy/no-match creates a new one); trivial one-step actions stay in the parent. Each child completion is its own parent turn; children never listen/speak/ask the user. Every active child session is shown as a pulsing colored circle above the indicator (color changes with its current phase/tool) and clicking a circle opens its details dialog with the child's own journal log, context usage and independent compaction/clear controls; the indicator stays visible while any child session is active. Child sessions have independent context usage info and the same idle threshold compaction logic as the main session; metadata persists in `.mydive/child_sessions.json` and per-child logs in `logs/child_sessions/`.
- Memory/skills sync modules (`folder` for any cloud-synced folder such as Google Drive/OneDrive/Dropbox/Yandex.Disk, `webdav`, `s3`, `git`): Settings syncing tab, `sync` tool, startup/change/periodic sync, conflict copies, memory/skills editor UI and Piper extra voice downloads; illustrated user guide in `docs/user_guide/index.html` (menu «Инструкция»).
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
- **On-screen indicator** (draggable, always on top, double-click opens settings): compact 240 px pill (width/opacity configurable) that appears on state changes and fades out smoothly while waiting; when MyDive startup finishes and it is ready to listen, it shows a green pulsing «Готов слушать» notice, holds it briefly and fades out. It also shows «Жду «компьютер»», «Слушаю…», «Думаю…», «Выполняю: …», «Говорю…», «Пауза», «Ошибка», used/total action count (e.g. `3/200`) while working which is clickable and opens the Journal; a red Stop button (cancel current task/speech) remains on the right; the separate journal/list button was removed. A thin bottom bar shows wait progress while waiting and otherwise how full the session context is.
- **Журнал…** (also opened by clicking the action counter on the indicator): a window with tabs «Сейчас» (live state, last command/answer, context %, buttons «Очистить контекст» and «Сжать контекст») and «Журнал» (everything that was printed to the terminal, persisted to `logs/activity.log`, clear/copy/open logs folder).
- **Localization**: interface language selection in Settings → Система (`desktop.language`; system language with English fallback, or English/Русский/Español/Deutsch/Français/Italiano/Português/Українська/Türkçe/中文/日本語/한국어/Български). Tray/menu, indicator states, Settings, Activity/Journal window, child-session details, dialogs and notifications are localized; the installer language page defaults to the system language (English fallback) and sets both the interface language and the speech-recognition language.
- **Settings dialog**: in the «Система» tab choose the microphone («Системный по умолчанию (следовать за системой)» — автоматически переключается на новый микрофон при смене системного по умолчанию/подключении; или конкретное устройство из списка с кнопкой «Обновить список»), LLM (OpenCode / OpenRouter / local) and context window/compaction threshold, action limit (1–20000, default 200), reasoning effort including `none` (off), STT (local faster-whisper default `small` with immediate in-dialog model download progress/readiness, or OpenAI-compatible), TTS (MacVox / fast local Piper / OpenRouter TTS with Fish Audio/HeyGen models, cloning/design/instructions / VoxCPM2 / OpenAI-compatible / SAPI), **Генерация изображений** (checkbox «Включить генерацию изображений» — при выключении инструмент генерации не подключается и ассистент понимает, что генерация отключена; local Z-Image model profile select `q3_k_s`/`q4_k_s`/`q4_k_m` with download progress/readiness and runtime status, folders; or OpenRouter base URL/model/key), edit models, URLs and keys (keys stay in local `.env`), change the wake phrase and aliases, wait-after-wake/clarify/end-of-command timings, spoken progress toggle, screenshot resize choice and grid/crosshair defaults, autostart with Windows, and the global pause hotkey. The Console tab was removed from settings — live output is in the Journal window.
- **Barge-in and task control**: while MyDive is speaking or working on a task, the microphone stays open. Остановка голосом требует кодовое слово: «<кодовое слово>, стоп» (например, «компьютер, стоп») останавливает текущий ответ/задачу; одиночное «стоп» без кодового слова игнорируется. «<кодовое слово>, ещё нужно …» дополняет задачу, «<кодовое слово>, не надо … вместо этого сделай …» / «переделай …» / «нет …» меняет её на ходу, а «<кодовое слово>, <новая команда>» прерывает и сразу даёт следующую задачу. Красная кнопка Стоп на индикаторе делает то же без голоса; монитор голоса восстанавливается после ошибок микрофона/STT и больше не «гаснет» до перезапуска.
- **Tuning**: max actions per request (`llm.max_steps`, default 200, max 20000; applies to main, child and automation loops) and reasoning effort (`llm.reasoning_effort`, default `none` — reasoning disabled) are editable in Settings → LLM and via the `settings` tool. The main session has no separate action cap; it is constrained by its limited standalone-tool + `child_sessions` registry.
- **Talking while working**: during a long task you can ask «что ты делаешь?» / «чем занимаешься?» and get an immediate spoken status (last announce or current tool) without stopping the task; the agent can also call `announce` or `speak` (`background=true`) for intermediate lines while it continues working.
- **Emergency commands**: say «аварийная остановка» to stop all active tasks/child sessions/automations, «аварийное выключение» to quit MyDive, or «аварийная перезагрузка» to restart it; descriptions of a frozen app are understood too. Tools `automations`/`child_sessions` can list and cancel active runs/workers (`list_active`, `cancel_active`, `cancel_all`), and Settings automation shows running state with «Остановить выполнение».
- **Automation sessions**: each automation task keeps its own session across firings (with automatic compaction at 70% and manual reset/compact/status in «Активность и журнал» → «Автоматизация»); saving can be disabled per task. Before long multi-step tasks the assistant announces in voice what it is about to do.
- **Persistent memory, general skills & session context**: the agent can remember your name, preferences, persona and grammar style (`memory` tool, stored in `.mydive/memory.md` and loaded at session start/after compaction), and automatically learns abstract reusable general skills (`skills` tool, stored in `.mydive/skills.md` and injected into future tasks without task-specific details). Entries have stable `[id]` values and support search, replace by id/index/content and batch delete; near-duplicate skills are skipped. The session is summarized automatically only when token usage reaches the configured threshold; there is no other automatic context trimming or truncation, and the prompt prefix (system prompt/tools/session id) is kept stable for maximum provider prompt-cache hits.
- **Voice settings**: ask in voice to change the TTS voice/provider, pause timings, wake phrase, models or context limits — the agent uses the `settings` tool and the runtime reloads automatically.
- **Global hotkey** `Ctrl+Alt+M` pauses/resumes listening.
- **Автоматизация**: запланированные разовые/ежедневные/интервальные задачи (голосом через инструмент `automations` или в «Активность и журнал» → «Автоматизация»), выполняются фоновым планировщиком; результат показывается и озвучивается.
- **Обновления с GitHub**: трей → «Проверить обновления…»; авто-проверка при запуске и каждые 12 часов; загрузка при открытом приложении, затем ещё открытое приложение останавливает сервис и прибивает `sd-server`/`sd-cli` (чтобы сервер генерации изображений не мешал установке), после чего скрытый помощник PowerShell корректно запускает установщик без мастера и перезапускает новую версию с сохранением настроек, памяти, навыков и сессии; во время загрузки ресурсов установщик показывает страницу прогресса (проценты, скачано/всего МБ, текущий файл) вместо подвисания. Репозиторий публичный, чтобы обновления работали без токена.
- **Скрытый браузер и ваш Chrome**: для фоновых веб-задач (погода, поиск, чтение страниц) MyDive использует свой отдельный браузер (Playwright-профиль) в скрытом режиме — переключатель «Скрытый браузер» есть в меню трея и индикатора. Для задач, которые вы должны видеть (включить YouTube, добавить товар в корзину, сайты с вашим логином), MyDive работает с вашим открытым Chrome и вашим профилем через расширение **MyDive Browser Bridge** (`chrome-extension/`, DOM/CDP-автоматизация без мыши по экрану). Если расширения нет, ассистент предложит его установить: откроет папку расширения и `chrome://extensions` (включите «Режим разработчика» → «Загрузить распакованное» → выберите папку `chrome-extension`), после чего расширение само подключится к MyDive.
- **Сессия сохраняется** в `.mydive/session.json` и восстанавливается после перезапуска/обновления; память в `.mydive/memory.md`; общие навыки в `.mydive/skills.md`.
- **Diagnostics**: logs are written to `logs/` (`activity.log`, `crash.log`, `desktop.log`; installed app: `%LOCALAPPDATA%\MyDive\logs`), with a «Журнал…» window and «Открыть папку логов» menu item, heartbeat lines and crash/exception hooks for silent-exit troubleshooting.

## Installer

Build a per-user Windows installer (`dist\installer\MyDiveSetup-<version>.exe`; public release currently `0.1.28`) with `scripts\build_installer.ps1` (PyInstaller + Inno Setup 6). The installer is small (~40 MB): it bundles only the Python app, the `chrome-extension/` folder and the user guide in `docs/user_guide`; models, dependency packs (playwright/vosk/onnxruntime/ctranslate2/piper_tts and `pyside6.zip` with PySide6+shiboken6 for Qt overlay/video/site blocks) and the stable-diffusion.cpp runtime (`sdcpp/*`) are downloaded during installation from the separate `resources-v1` release into `%LOCALAPPDATA%\MyDive` and updated incrementally later. The installer language page defaults to the system language with English fallback and applies the selected language to both the interface and speech recognition. Z-Image model files are not bundled at all and download on demand from Hugging Face into the shared `%LOCALAPPDATA%\MyDive\models` folder. See [`docs/INSTALLER.md`](docs/INSTALLER.md).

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
