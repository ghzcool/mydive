# MyDive — Windows Desktop App

The desktop app wraps the voice assistant into a tray application with an on-screen state/context indicator and a settings dialog. Implemented with PySide6 (Qt6) in `src/mydive/desktop/`.

## Launch

```powershell
uv sync --extra stt --extra wake --extra desktop --extra browser --extra piper --extra dev
uv run python -m mydive desktop              # tray + indicator + voice service
uv run python -m mydive desktop --settings   # also open settings on startup
# Console-less dev launch:
.venv\Scripts\pythonw.exe scripts\mydive-desktop.pyw
```

Installed builds launch `MyDive.exe` (see `docs/INSTALLER.md`). Only one instance is allowed (Windows mutex `Local\MyDiveDesktopSingleton`). If stdio is absent (`pythonw`), logs go to `logs/desktop.log` (or `%LOCALAPPDATA%\MyDive\logs\desktop.log` in the frozen build).

## Tray icon and menu

- Round colored icon with a white "M"; the color follows the current state.
- Tooltip: state label + session context fill percentage; briefly the last transcript/answer while processing.
- Context menu: state header, «Контекст сессии: N% (used / limit токенов)», «Настройки…», «Журнал…», «Открыть папку логов», «Проверить обновления…» / «Установить обновление vX…», «Показать индикатор» (checkable), «Скрытый браузер» (checkable; hides MyDive's own automation browser, saved to `tools.browser.headless`), «Пауза/Продолжить», «Выход».
- Left click / double click opens settings. Tray notifications announce background OpenCode job results, context compaction, saved settings and errors.

## Activity and log window

«Журнал…» opens a non-modal `LogWindow` with two tabs:

- **Сейчас** — live assistant state (Russian label), detail (current tool/error), last recognized command, last spoken answer, session context percent and progress bar; buttons «Очистить контекст» (clears messages/summary, keeps memory/skills, saves session) and «Сжать контекст» (manual forced compaction summary) emit requests handled by the service/agent.
- **Журнал** — everything that would otherwise be printed to the terminal (voice runtime prints, tool calls/results, errors, notifications, state transitions) with `HH:MM:SS` timestamps, persisted to `logs/activity.log`, auto-appended from worker threads, with «Очистить журнал», «Копировать всё» and «Открыть папку логов» buttons. Previous lines from the log file are loaded when the window opens.

## On-screen indicator

`IndicatorWindow` is a frameless, translucent, always-on-top pill, draggable with the left mouse button; right click opens the same menu as the tray; double click opens settings. Default size is 240×46 px (configurable 180–460 via `desktop.indicator_width`, UI spinbox in Система). Opacity level is configurable 25–100 % (`desktop.indicator_opacity`, default 0.85, UI slider). Position and visibility master toggle are stored with `QSettings("MyDive", "MyDive")`. While the agent works, a right-side badge shows used/total actions (e.g. `3/200`, from `Agent.on_progress`). On the right edge are two small buttons: a Journal button (opens the Log window) and a red Stop button (cancels the current task/answer via `AssistantService.request_cancel`, including ask-user/confirmation waits and speech playback). The bottom of the pill has a thin bar: during timed waits (waiting for speech after the wake word, confirmation, or an `ask_user` answer) it fills with wait progress; otherwise it shows session context fill (green < 50 %, orange < 75 %, red ≥ 75 %).

**Startup ready notice:** while the voice service/models are still starting, the indicator stays hidden (auto-hide mode) instead of flashing a placeholder. Once `VoiceAssistant` opens the microphone and is actually ready to listen, it emits `on_ready` once; the controller shows the indicator with a green pulsing «Готов слушать» notice, holds it for `desktop.indicator_ready_delay_ms` (default 1800 ms), then fades it out over `desktop.indicator_fade_ms` (default 450 ms). With auto-hide disabled the notice clears after the hold but the indicator remains visible. Any state change clears the notice immediately; disabled-indicator preference suppresses it; service reload/restart shows the notice again when the new assistant is ready.

**Auto-hide/fade (`desktop.indicator_auto_hide`, default true):** the indicator appears with a short fade on every state change (listening/thinking/acting/speaking/paused/error) and, when returning to `waiting_wake`, stays briefly (`desktop.indicator_hide_delay_ms`, default 1200 ms) then fades out smoothly (`desktop.indicator_fade_ms`, default 450 ms) and hides. `paused` and `error` stay visible. Disable the option to keep the indicator permanently visible. The same checkbox is in Settings → Система, and the `settings` tool accepts `desktop.indicator_auto_hide`, `desktop.indicator_opacity`, `desktop.indicator_width`.

## Overlay blocks («Текст» / «Картинка»)

`desktop/overlay.py` adds agent-controlled on-screen overlay blocks, separate from the state indicator:

- `OverlayWindow` is a frameless, always-on-top (`Tool`, no focus/activation), translucent `QWidget` with a title strip («Текст» or «Картинка», optional title suffix), a thin colored frame, default dark background (configurable `background` color) and window opacity (configurable `opacity`), and a bottom-right resize grip. Its transparent child `QTextBrowser` (`WA_TransparentForMouseEvents`) renders HTML rich text (inline `color`, `background-color`, `font-size`, `font-family`, lists, tables, `<b>/<i>/<u>`, `<p>/<br>`; local-path and `data:image/...;base64` images are embedded as document resources). `image_path` content is auto-fitted to the block preserving aspect ratio and re-rendered on resize.
- Mouse handling is on the parent window: drag the body to move, drag any edge/corner (or bottom-right grip) to resize; minimum logical size 140×80. When the user releases after moving/resizing, `OverlayManager` logs the new physical-pixel geometry through its activity callback.
- `OverlayManager` (QObject created in the main thread by `DesktopController`) owns a dict of blocks by id and converts tool geometry in real screen pixels to/from Qt logical pixels with the primary screen `devicePixelRatio` (so placement matches screenshot/mouse tools on scaled displays). Public calls from agent worker threads dispatch synchronously through a Qt signal to the main thread. Multiple blocks of either kind can be visible at once and updated independently. Methods: `show` (create new `text-N`/`image-N` when no id, or update existing id; content `html`/`text`/`image_path`; optional geometry/background/opacity/title; `require_existing` for update), `hide` (by id, kind, or all), `clear` (remove windows), `list_blocks` (live geometry + content preview, optional kind filter), `get` (full content + geometry), `close_all`.
- Agent tool `overlay` exposes `show`/`update`/`hide`/`list`/`get`/`clear`; omitted id creates a new block, kind aliases resolve «текст»→`text` and «картинка»→`image`. `imagegen(show=true)` displays the saved image in block `image-1` (or `block_id`) without changing geometry the user already moved/resized. The system prompt explains hints/choice lists/pictures, «покажи текст»/«убери картинку» mapping and coordinate readback. When no overlay manager is attached (CLI/text mode) the overlay tool returns an error note; `DesktopController.quit()` closes all blocks.

States (`desktop/state.py`): the `waiting_wake` label is built from the configured wake phrase (`wake.vosk.phrase`), e.g. «Жду «Джарвис»», and is refreshed immediately after settings are saved.

| State | Russian label | Color | Meaning |
|---|---|---|---|
| `waiting_wake` | Жду «<кодовое слово>» (по умолчанию «Компьютер») | blue `#4a90d9` | Listening for the wake phrase |
| `listening` | Слушаю… | green `#2ecc71` | Recording the command, or a barge-in/confirmation answer |
| `thinking` | Думаю… | orange `#f39c12` | Speech recognition / LLM request / after a tool result |
| `acting` | Выполняю: <tool> | purple `#9b59b6` | Tool executing (Russian labels for known tools) |
| `speaking` | Говорю… | teal `#1abc9c` | Synthesizing/speaking the answer (microphone is open for barge-in) |
| `paused` | Пауза | grey `#7f8c8d` | Voice service paused |
| `error` | Ошибка: <detail> | red `#e74c3c` | Startup/runtime error |

Pulsing halo animation is enabled for `listening`, `thinking`, `acting`, `speaking`.

## Voice service

`AssistantService` (`desktop/service.py`) runs `build_voice_assistant(...).run_once()` in a daemon worker thread:

- `start()`, `pause()`, `resume()`, `toggle_pause()`, `stop()`, `restart(cfg)`.
- Pause/stop are cooperative: checked between microphone blocks (~50 ms configured block, at most one block of latency). In `paused` state no other states are emitted.
- On startup errors (missing model, bad provider config) emit `error` state and pass the message to `on_error` for a tray warning.
- When the agent's `settings` tool changes config, `assistant.reload_requested` makes the worker rebuild the assistant from the reloaded `config.toml` inside the same thread, adopting the previous session history and memory; settings changes therefore apply without losing the conversation.
- Forwards `on_context` (tokens used/limit/ratio), `on_compaction` (summary message), `on_progress` (action used/total), `on_wait_progress` (0..1 or None), `on_context_action` and `on_ready` callbacks to the UI, and passes the overlay manager into `build_voice_assistant(..., overlay=overlay)` so agent tools can drive «текст»/«картинка» blocks.
- `request_cancel()` forwards the indicator stop request to the current assistant (`VoiceAssistant.request_cancel` cancels the agent, stops playback, aborts ask-user/confirmation waits and stops progress speech); `clear_context()` / `compact_context()` run `Agent.clear_context()` / `Agent.compact_context()` in worker threads (serialized with the agent's run lock) and report the result message to the UI.

## Voice interaction helpers

- **`ask_user`**: while the agent runs, the tool callback calls `VoiceAssistant.ask_user(question)`: it temporarily suspends the interrupt monitor's microphone reading, speaks the question, records an answer with the clarify timeout/endpointer (wait bar active), transcribes it and returns it to the tool. On timeout/silence it returns an empty answer so the agent continues with a reasonable assumption. Dangerous-command confirmation uses the same monitor-suspend/wait-progress path.
- **Spoken progress**: `announce` tool messages are spoken asynchronously; automatic throttled status phrases are spoken on tool calls (`voice.speak_progress`, `progress_interval_s`), and if the agent is still working after `voice.progress_delay_s` it says «Думаю над задачей…». Speech playback is serialized with the shared speech lock.
- **On-the-fly voice (`speak` tool)**: `SpeakTool` (`tools/speak.py`) synthesizes with the active TTS provider (or a `provider` override such as `openrouter`) using `synthesize_with_options`. It can pass ready voice, `instructions` (intonation/voice design), `reference_audio` + `reference_text` (voice cloning), `reference_image` (image-based voice design / scene), `model`, `speed` and multi-speaker `turns`; plays the resulting WAV immediately through `AudioPlayer` (tool cancel stops playback), optionally saves to `output_path` or auto-saves under `artifacts/audio`, and returns timing/model/options info. With OpenRouter TTS this lets the agent voice multiple characters with different voices/intensity or answer with varied intonation without changing saved settings.

## Screen lock

While the Windows workstation is locked (`desktop/screen_lock.py` checks `OpenInputDesktop` + input desktop name `Default`, every ~0.2 s), MyDive does not react to the wake word: chunks are not fed to Vosk, command capture/confirmation/`ask_user` listening aborts, the agent interrupt monitor and playback barge-in ignore wake commands, and commands captured as the screen locks are dropped. Lock/unlock transitions are logged (`[voice] screen locked...` / `[voice] screen unlocked...`) and reset the wake recognizer; listening resumes automatically on unlock. The red Stop button on the indicator remains available.

## Barge-in during speech

While the answer is spoken, TTS playback runs in a worker thread and the microphone remains open feeding Vosk:

- The user says the wake phrase → playback stops immediately via `player.stop()` (sounddevice stop).
- The user then says either a stop word («стоп», «остановись», «замолчи», «хватит», «отмена», …) after the wake phrase → handled locally, no LLM call, playback stops and the assistant returns to waiting for the wake word, or a new command → recorded and processed immediately in the same session without waiting for the previous answer to finish. A bare stop word without the wake phrase is ignored.
- Saying only the wake phrase and then silence stops playback and returns to waiting.
- Background notifications played from other threads are also stopped when the wake phrase is detected in the listening loop.
- The system prompt instructs the model never to say the wake word in answers to avoid self-interruption.

**During a running task** (`agent_interrupt_monitor=True` in `build_voice_assistant`): while the agent is thinking or executing tools, a monitor thread keeps the microphone open with Vosk. Stop commands require the wake phrase: «<wake>, стоп» cancels (`TaskCancelled`; shell/OpenCode/browser operations get `cancel()`), «<wake>, ещё нужно …» adds a supplement, and «<wake>, не надо … / переделай … / нет …» interrupts the current step and injects a correction. A bare «стоп» without the wake phrase is ignored everywhere (monitor, playback, ask_user). The monitor catches per-iteration mic/wake errors and keeps running, all microphone reads share a reentrant lock, microphone read errors reopen the stream automatically, STT calls are serialized, and the monitor is joined before returning to idle to avoid concurrent wake recognizer/mic state.

## Settings dialog

`SettingsDialog` (`desktop/settings_dialog.py`) tabs:

1. **LLM** — provider (`opencode`, `openrouter`, `local`), model and Base URL selects with presets (editable for custom IDs), API key (password field) per provider; max actions per request (`llm.max_steps`, 1–20000, default 200); reasoning effort select (`llm.reasoning_effort`: `none` — выключено (быстрее всего) / авто / minimal / low / medium / high / max, default `none`); session context window in tokens; compaction threshold %.
2. **Распознавание речи** — `local_whisper` (model default `small`, device, compute type, language; selecting a model immediately starts a background download with a progress bar and readiness label «готова ✓»/size, or error) or `openai` (Base URL, model, language, key).
3. **Синтез речи** — `macvox` (Base URL, voice, mode, format, optional key), `piper` (voice, model dir, CPU/CUDA, speed), `openrouter` (Base URL; editable model combo with presets `fish-audio/s3-pro:free`, `fish-audio/s2.1-pro-free:free`, `heygen/heygen-voice-1-turbo:free` and custom model ID; editable voice combo with HeyGen voices `nadine`/`tabitha`/`bram`/... or custom voice ID; «Инструкции / интонация / дизайн» free-text; «Референс для клонирования» WAV/MP3 path or URL + optional transcript; «Изображение для дизайна/сцены» JPEG/PNG/WebP path or URL; speed 0.5–2.0; PCM rate 44100/24000/48000/22050/16000; API key stored in `.env` as `OPENROUTER_API_KEY`), `voxcpm2` (script path, mode, device, description), `openai` (Base URL, model, voice, key), `sapi` (voice). Piper is the fast local CPU option (~2× real time, ~60 MB voice, noticeably better than SAPI and far lighter than VoxCPM2). OpenRouter TTS uses PCM wrapped into WAV; settings control ready voice, cloning reference and voice design/instructions defaults, while on-the-fly per-line/character/style overrides are available to the agent via the `speak` tool (see below).
4. **Генерация изображений** — checkbox «Включить генерацию изображений» (`images.enabled`, default on; when unchecked the `imagegen` tool is not registered for the agent, the system prompt says generation is disabled and the assistant explains it cannot generate images until re-enabled); provider select: `zimage` (local Z-Image-Turbo via stable-diffusion.cpp) or `openrouter` (cloud). Local page: model profile select (`q3_k_s` ~6.0 GB / `q4_k_s` recommended ~7.4 GB / `q4_k_m` ~7.8 GB), models folder (default `models/zimage`), runtime folder (default `models/zimage/sdcpp`), readiness label with ✓/size or download percent/bytes and runtime ✓/not found, progress bar, «Скачать выбранную модель» button (background resumable Hugging Face download with progress polling) and «Обновить статус». Cloud page: editable Base URL (`https://openrouter.ai/api/v1`), editable OpenRouter image model combo with presets (`recraft/recraft-v4.1-flash-v2` default, `google/gemini-3-pro-image`, `openai/gpt-image-2`, `black-forest-labs/flux.2-pro`, `bytedance-seed/seedream-4.5`, `qwen/qwen-image-3`, `x-ai/grok-imagine-image-2.0`, `recraft/recraft-v4.1`, `microsoft/mai-image-2.7`) and API key password field (stored in `.env` as `OPENROUTER_API_KEY`). Model files are never bundled; they download on demand into the configured models folder when the user clicks download or when the `imagegen` tool first needs the profile.
5. **Пробуждение и голос** — microphone selector («Системный по умолчанию (следовать за системой)» plus detected input devices with host API and «(системный по умолчанию)» marker, refresh list button; saved to `audio.input_device`), wake phrase «Кодовое слово», extra aliases, Vosk model path/status, speak-replies checkbox, «Озвучивать этапы работы (короткие оповещения о прогрессе)» checkbox, command language, wait-for-command after wake phrase (`audio.start_timeout_s`), wait-for-answer to ask_user (`audio.clarify_timeout_s`), end-of-command pause (`audio.silence_ms`), max command duration, mic RMS threshold.
   The default microphone option automatically follows the Windows default input device: `VoiceAssistant._read_chunk` checks `Microphone.default_input_changed()` (throttled ~0.7 s) and reopens the input stream + resets the wake detector when the system default mic changes/connects. If a specifically selected mic is missing, startup logs a warning and falls back to the system default.
6. **Система** — «Запускать MyDive при входе в Windows» (HKCU Run value `MyDive`; frozen exe or `pythonw -m mydive desktop --config <path>` in dev), global pause hotkey (`desktop.pause_hotkey`, default `ctrl+alt+m`, empty disables; validated), indicator width (180–460 px), indicator opacity slider (25–100 %), checkbox «Показывать индикатор при изменении состояния и плавно скрывать в ожидании»; screenshot settings: resize select (оригинал 0 / 1920 / 1600 / 1280 / 1024 / 800 px), default grid checkbox, default cursor crosshair checkbox.
7. **Автоматизация** — table of scheduled tasks (title, schedule, next run, speak, enabled) with «Добавить…», «Изменить…», «Удалить», «Вкл/Выкл», «Обновить»; edit dialog supports one-time (date/time), daily (HH:MM) and interval (every N minutes), prompt text and voice playback. Tasks are stored in `.mydive/automations.json`, also editable by voice via the `automations` tool. A background scheduler checks due tasks every 5 seconds, marks the run, executes the prompt through a fresh agent (memory injected) and shows/speaks the result.
8. **О программе** — version and hints.

The Console tab was removed from Settings; live output is available in the Log window («Журнал…»), which also has the context clear/compact buttons. MyDive's own model browser is hidden by default (`tools.browser.headless = true`) and toggled from the tray/indicator menu «Скрытый браузер»; user-visible tasks use `browser target="user"` through the MyDive Browser Bridge Chrome extension (the controller starts the localhost bridge `tools.browser_bridge.py` on `tools.browser.bridge_port`, default 39217). If the extension is missing, the browser tool offers installation and opens the extension folder + `chrome://extensions`. The extension files live in `chrome-extension/` and are bundled into the app.

**GitHub updates:** check `/repos/<updates.repo>/releases/latest`; if newer version and an `.exe` asset exist, tray notification + menu action «Установить обновление vX…». Installing (frozen build) stops the service, downloads the installer in a background thread while the app stays open, then launches a hidden detached PowerShell helper with `CREATE_NO_WINDOW` (not `DETACHED_PROCESS`), writes `logs/update/mydive-update-helper.ps1`, waits for the old `MyDive` process to exit, runs the installer silently (`/VERYSILENT /SUPPRESSMSGBOXES /NORESTART /LANG=russian /TASKS=""`) with `WaitForExit()`, and relaunches `%LOCALAPPDATA%\Programs\MyDive\MyDive.exe`; installer errors are logged to `logs/update.log`; existing config, keys, memory, skills and session are preserved. Automatic checks run 15 s after start and every `updates.check_interval_hours` (default 12). Dev builds only show the release URL.

Enumerable options are selects (`QComboBox`) with valid choices: Whisper models/devices/compute types/languages, MacVox voices fetched from the server's `/api/voices`, Piper voices with installed markers, installed Windows SAPI voices, OpenAI TTS voices/models, VoxCPM2 modes/devices, reasoning efforts; model IDs/Base URL use editable combos with presets and hints. Free-text fields remain only for genuinely free-form values (wake phrase, aliases, description, paths). The current wake phrase drives the indicator/tray/log waiting label.

Saving merges into `config.toml` via tomlkit (comments/unrelated sections preserved); non-empty key fields are written only to local `.env` and applied to `os.environ`; empty key fields never erase secrets. The controller reloads config, restarts hotkey monitoring and the voice service, and shows a tray notification.

## Autostart and hotkey

- `desktop/autostart.py`: enable/disable launch at Windows sign-in for the current user (HKCU `Software\Microsoft\Windows\CurrentVersion\Run`, value `MyDive`). Command: frozen exe path, or venv `pythonw.exe -m mydive desktop --config <absolute config.toml>`.
- `desktop/hotkey.py`: parses combos like `ctrl+alt+m`, `ctrl+shift+space`, `win+f5`; `GlobalHotkeyMonitor` polls `GetAsyncKeyState` every 60 ms and emits on the press edge; controller toggles pause/resume and shows a tray message.

## Diagnostics and crash logs

- Logs directory: `<root>/logs` in dev, `%LOCALAPPDATA%\MyDive\logs` in the installed app. Files: `desktop.log` (stdio redirect), `activity.log` (all terminal/activity lines), `crash.log` (start/event-loop/atexit markers, unhandled Python/thread exceptions, Qt warnings/fatal messages, faulthandler stack dumps on native crashes, slot error tracebacks).
- `faulthandler.enable(all_threads=True)` is active from startup; `sys.excepthook` and `threading.excepthook` write full tracebacks to `crash.log`; a Qt message handler records Qt diagnostics. All controller slots and the indicator `paintEvent` are guarded so Python exceptions are logged to `crash.log`/`activity.log` instead of silently terminating the Qt application.
- The controller writes a `[heartbeat]` activity line every 5 minutes (state, context %, service status) plus start/quit/aboutToQuit/atexit markers, so a sudden disappearance can be placed in time even if it was a native crash or external kill.
- «Журнал…» tab «Журнал» shows the log folder path and has an «Открыть папку логов» button; the tray/indicator menu has the same action. The indicator itself has a journal button opening this window and a red stop button cancelling the current task.
- Playback from answers, notifications and confirmation prompts is serialized with one lock. `AudioPlayer` no longer uses the process-global `sounddevice.play()/wait()/stop()` helpers: the playback thread owns a `RawOutputStream`, writes ~30 ms float32 chunks with a short blocksize, polls a stop event between chunks, and only that thread calls `stream.abort()/stop()/close()`. `AudioPlayer.stop()` and `begin()` only set/clear the event. This eliminates the PortAudio access violation crash seen when barge-in called `sd.stop()` concurrently with `sd.play()/sd.wait()` (confirmed by `crash.log` faulthandler dump in v0.1.4).

## Shutdown and data

On quit: hotkey timer stopped, service stopped (mic closed, tools closed — including unloading any loaded Z-Image server), QSettings synced, tray hidden, overlay blocks closed, indicator closed, event loop exits. Local runtime state lives in `.mydive/` (memory, learned skills, session, automations, OpenCode session map, browser profile), `artifacts/images/` (generated images), and `logs/`; in the frozen build everything user-writable lives under `%LOCALAPPDATA%\MyDive` (`models/zimage/` holds downloaded Z-Image weights and optional runtime).
