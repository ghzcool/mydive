# MyDive — Windows Desktop App

The desktop app wraps the voice assistant into a tray application with an on-screen state indicator and a settings dialog. It is implemented with PySide6 (Qt6) in `src/mydive/desktop/`.

## Launch

```powershell
uv sync --extra stt --extra wake --extra desktop --extra dev
uv run python -m mydive desktop              # tray + indicator + voice service
uv run python -m mydive desktop --settings   # also open settings on startup
# Console-less launch:
.venv\Scripts\pythonw.exe scripts\mydive-desktop.pyw
```

Only one instance is allowed (Windows named mutex `Local\MyDiveDesktopSingleton`). If stdio is not attached (`pythonw`), logs go to `logs/desktop.log`.

## Tray icon and menu

- Round colored icon with a white "M"; the color follows the current state.
- Tooltip shows the current state (and briefly the last transcript/answer).
- Context menu: state header, «Настройки…», «Показать индикатор» (checkable), «Пауза/Продолжить», «Выход».
- Left click / double click opens the settings dialog.

## On-screen indicator

`IndicatorWindow` is a frameless, translucent, always-on-top 300×46 pill, draggable with the left mouse button; right click opens the same menu as the tray; double click opens settings. Its position and visibility are remembered with `QSettings("MyDive", "MyDive")` (Windows registry).

States (`desktop/state.py`) come from the voice runtime and agent tool events:

| State | Russian label | Color | Meaning |
|---|---|---|---|
| `waiting_wake` | Жду «Алиса» | blue `#4a90d9` | Microphone listening for the wake phrase |
| `listening` | Слушаю… | green `#2ecc71` | Wake phrase heard, recording the command until the pause |
| `thinking` | Думаю… | orange `#f39c12` | Speech recognition / LLM request / waiting after a tool result |
| `acting` | Выполняю: <tool> | purple `#9b59b6` | A tool is executing (tool names are mapped to Russian labels) |
| `speaking` | Говорю… | teal `#1abc9c` | Synthesizing/speaking the answer |
| `paused` | Пауза | grey `#7f8c8d` | Voice service paused from tray/menu/hotkey |
| `error` | Ошибка: <detail> | red `#e74c3c` | Startup or runtime error |

Pulsing halo animation is enabled for `listening`, `thinking`, `acting`, `speaking`.

## Voice service

`AssistantService` (`desktop/service.py`) runs `build_voice_assistant(...).run_once()` in a daemon worker thread:

- `start()`, `pause()`, `resume()`, `toggle_pause()`, `stop()`, `restart(cfg)`.
- Pause and stop are cooperative: the voice runtime checks `should_continue` between 100 ms microphone blocks and clamps the mic before aborting.
- In `paused` state the worker sleeps in 100 ms steps and emits no other states.
- Startup errors (missing model, bad provider config) are emitted as `error` state and passed to `on_error` for a tray warning.
- Restart builds fresh providers and the wake detector from the updated config, so changing the provider or wake phrase applies immediately.

## Settings dialog

`SettingsDialog` (`desktop/settings_dialog.py`) has tabs:

1. **LLM** — active provider combo (`opencode`, `openrouter`, `local`), model, Base URL, API key per provider.
2. **Распознавание речи** — `local_whisper` (model, device, compute type, language) or `openai` (Base URL, model, language, API key).
3. **Синтез речи** — `macvox` (Base URL, voice, mode, format, optional key), `voxcpm2` (script path, mode, device, description), `openai` (Base URL, model, voice, key), `sapi` (voice).
4. **Пробуждение и голос** — wake phrase («Кодовое слово»), extra aliases, Vosk model path with availability status, speak-replies checkbox, command language, wait-for-speech after wake phrase (`audio.start_timeout_s`), end-of-command pause (`audio.silence_ms`), max command duration (`audio.max_command_s`), microphone RMS threshold (`audio.rms_threshold`).
5. **О программе** — version and quick hints.

Saving merges changes into `config.toml` with `tomlkit` (comments and unrelated sections are preserved). Filled API-key fields are written only to the local untracked `.env` (`desktop/settings_store.py`) and applied to `os.environ` for the current process; empty key fields never erase existing secrets. On save the controller reloads the config, restarts the voice service and shows a tray notification. The settings dialog itself is modal; while it is open the indicator stays on top.

## Error handling and shutdown

- Tray/indicator callbacks are marshalled from the worker thread through Qt signals (`_Bridge`).
- On quit: service stopped (mic closed), QSettings synced, tray hidden, indicator closed, Qt event loop exits.
- The desktop package is optional (`uv sync --extra desktop`); CLI commands that do not use Qt work without it.
