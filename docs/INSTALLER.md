# MyDive — Windows Installer

The installer is built from two parts: a PyInstaller onedir bundle of the desktop app and an Inno Setup wrapper that installs it per-user and seeds local models/data.

## Output

`dist\installer\MyDiveSetup-<version>.exe` (not committed; produced locally by the build script).

Release `v0.1.18` on GitHub has `MyDiveSetup-0.1.18.exe` attached as a release asset (938371409 bytes, ~894.9 MB; SHA-256 `747d1f4e67f79bd5c4e60993696f62ff0642ba5c090bde5d18525350c0da21e9`; previous releases remain available; installed apps auto-update). `v0.1.18` adds maximum provider prompt-cache reuse (stable system/tools prefix, persisted/adopted `session_id` and system snapshot, append-only memory/skills context updates, separate utility cache keys, parsed cache-hit usage logging), removes all context trimming/truncation except token-threshold compaction, makes the indicator action counter clickable to open the journal tab with the separate journal button removed, and enforces voice-input priority so completed child-task reports/notifications/automation speech wait for user recording/quiet and never interrupt or swallow it. It includes all v0.1.17/v0.1.16 features (silent empty final answers, child-session delegation/reuse, overlay video/website blocks, sync modules, automation sessions, emergency commands, user guide). Installer wizard/seeded-config defaults: wake word «компьютер», system default microphone (`audio.input_device = ""`, auto-follows Windows default mic changes), wait 3 s, pause 1200 ms, Piper Irina, OpenCode Go, local STT model `small`, max actions 200, reasoning `none`, hidden own browser enabled (`tools.browser.headless = true`), browser bridge port `39217`, startup indicator «Готов слушать» notice (`desktop.indicator_ready_delay_ms = 1800`), wake-word listening automatically disabled while the Windows screen is locked; the `chrome-extension/` Chrome extension is bundled in the app and copied to `%LOCALAPPDATA%\MyDive\chrome-extension` for loading into the user's Chrome profile. Experimental image defaults are seeded in `config.example.toml` (`images.enabled = true`, `images.active = "zimage"`, `images.max_pixels = 262144` (512×512 budget); `images.zimage.model_profile = "q4_k_s"`, `models_dir = "models"` (shared models folder alongside Vosk/Piper/Whisper), `runtime_dir = ""` (bundled runtime), `width = height = 512`, `images.openrouter.model = "recraft/recraft-v4.1-flash-v2"`); OpenRouter TTS defaults are seeded in `[tts.openrouter]` (`model = "fish-audio/s3-pro:free"`, `sample_rate = 44100`, `api_key_env = "OPENROUTER_API_KEY"`; active TTS remains Piper from the wizard unless changed to `openrouter` in Settings). The stable-diffusion.cpp Windows runtime is bundled in the app bundle (`_internal/sdcpp`, staged by the build script from `MYDIVE_SDCPP_DIR` or sibling `z-image-cpp/sdcpp`), so no manual runtime setup is needed; Z-Image weights are NOT bundled or downloaded by the installer — models download on demand from Hugging Face into `%LOCALAPPDATA%\MyDive\models` via Settings/`imagegen`.

**Size reduction / dependency packs:** the app installer no longer bundles `playwright`, `vosk`, `onnxruntime`, `ctranslate2` or `piper_tts`; `scripts/build_dependency_packs.py` creates `deps/<name>.zip` (default packs: playwright, vosk, onnxruntime, ctranslate2, piper_tts with all espeak-ng-data dictionaries kept — required to avoid an espeakbridge native access violation when dictionaries such as `en_dict` are missing — while excluding non-Russian phonemizer modules/tashkeel/models) and `publish_resources.py` uploads them to `resources-v1`. Result: `MyDiveSetup-0.1.14.exe` is ~57 MB compressed (down from ~169 MB) and unpacked `dist\MyDive` is ~186 MB (down from ~603 MB); the downloaded dependency zips total ~97 MB. During setup they are downloaded to `%LOCALAPPDATA%\MyDive\deps\*.zip`; on startup `mydive.deps` extracts versioned copies to `deps\_extracted\...` and adds them to `sys.path`. PyAV (`av`/`av.libs`) and `hf_xet` are excluded from the bundle; `local_whisper` supplies a stub `av` module before importing faster-whisper because audio is passed as numpy arrays. Frozen `MyDive.exe --selfcheck` verifies the dependency imports and extraction; external installs need the updated `resources-v1` manifest. Installer wizard defaults: wake word «компьютер», wait 3 s, pause 1200 ms, Piper Irina, OpenCode Go. The app installer does not bundle model resources: during installation `install_resources.ps1` fetches `resources-manifest.json` from the separate prerelease `resources-v1` and downloads only missing/changed files into `%LOCALAPPDATA%\MyDive\models` (log `logs/install-resources.log`; pass `/SKIPRESOURCES=1` to skip for tests). The same manifest is used by the app's «Обновить ресурсы…» action and automatic incremental resource updates; app releases and resource releases are updated independently. Local faster-whisper models are downloaded from Settings immediately after model selection (progress/readiness shown there). Silent installs launch the installed app (`[Run] ... postinstall` without `skipifsilent`). In-app updates download in the background while the app remains open, then launch a hidden PowerShell helper with `CREATE_NO_WINDOW` (`logs/update/mydive-update-helper.ps1`, log `logs/update.log`) that waits for the old process to exit, runs the installer silently (using `WaitForExit()`, arg list `/VERYSILENT /SUPPRESSMSGBOXES /NORESTART /LANG=russian /TASKS=""`) and starts the new version; download/launch errors are shown instead of closing the app. The repository is public, so the built-in updater (tray menu «Проверить обновления…» / «Установить обновление vX…», automatic check at startup and every `updates.check_interval_hours`) downloads the installer, verifies the GitHub SHA-256 digest when present, runs it silently with `/TASKS=""` (no installer pages, existing `config.toml`/`.env` skipped) and relaunches the new version; `.mydive/` (memory, learned skills, session, automations, browser profile, OpenCode sessions) is never deleted by the installer. Session history is persisted to `.mydive/session.json` and restored on start. Installed-app logs live in `%LOCALAPPDATA%\MyDive\logs` (`desktop.log`, `activity.log`, `crash.log`, `update.log`).

## Building

Prerequisites: Windows x64, `uv`, Inno Setup 6 (`ISCC.exe`, auto-detected in standard locations or pass `-IsccPath`), local project environment synced with extras `stt wake desktop browser piper build dev`.

```powershell
uv sync --extra stt --extra wake --extra desktop --extra browser --extra piper --extra build --extra dev
powershell -ExecutionPolicy Bypass -File scripts\build_installer.ps1
```

The script:

1. Reads the version from `pyproject.toml` (or `-Version`).
2. Downloads the Vosk Russian model and the two bundled Piper voices (`ru_RU-irina-medium`, `ru_RU-dmitri-medium`) if missing.
3. Builds dependency packs `deps/*.zip` (playwright, vosk, onnxruntime, ctranslate2, piper_tts) for the separate resources release.
4. Stages the bundled stable-diffusion.cpp runtime (`sd-cli.exe`, `sd-server.exe`, `stable-diffusion.dll`, `cublas64_12.dll`, `cublasLt64_12.dll`, `cudart64_12.dll`) into `packaging/sdcpp` from `MYDIVE_SDCPP_DIR` or a sibling `z-image-cpp/sdcpp` folder.
5. Generates `assets/mydive.ico` if missing.
6. Runs PyInstaller with `packaging/mydive.spec` → `dist\MyDive\MyDive.exe` (windowed, onedir, ~186 MB without runtime), then copies the runtime into `dist\MyDive\_internal\sdcpp` (~1.09 GB, total unpacked ~1.28 GB).
7. Compiles `installer/mydive.iss` with Inno Setup → `dist\installer\MyDiveSetup-<version>.exe` (~773 MB with the bundled CUDA runtime).

## What the installer does

- Removes stale top-level `msvcp140*.dll`/`concrt140.dll` files from a previous installation before copying the new app bundle (PyInstaller keeps compatible CRT DLLs under `PySide6/` and `vcruntime140*.dll`; a leftover older `msvcp140.dll` in `_internal` mixed CRT versions and crashed bundled native tools such as `sd-cli.exe`/`sd-server.exe`).


- Installs the app into `{localappdata}\Programs\MyDive` (no admin rights required).
- Installs/downloads `models/vosk-model-small-ru-0.22` and the two Piper voices (`ru_RU-irina-medium`, `ru_RU-dmitri-medium`) into `{localappdata}\MyDive\models` via the incremental resource script `install_resources.ps1` (see above).
- During `install_resources.ps1` (normal installs; skipped by `SKIPRESOURCES=1`) downloads and unpacks two portable media tools **directly from their manufacturers, not from `resources-v1`**: ImageMagick 7.1.2-38 Q16 x64 portable `.7z` from the official `ImageMagick/ImageMagick` GitHub release (pinned URL + SHA-256 check) into `{localappdata}\MyDive\imagemagick`; and FFmpeg n8.1 latest win64 GPL shared `.zip` from `FFmpeg-Builds/FFmpeg-Builds` on GitHub (linked from ffmpeg.org/download.html; asset URL + SHA-256 digest resolved from the latest release API with direct-URL fallback) into `{localappdata}\MyDive\ffmpeg` (`bin\ffmpeg.exe`, `bin\ffprobe.exe`). Both are extracted with Windows `tar.exe` (no installer, no PATH change), skipped if already present, and removed by uninstall; logs go to `logs/install-resources.log`.
- Copies `config.example.toml` to `{localappdata}\MyDive\config.toml` only if no config exists yet (`config.toml` and `.env` are never overwritten and survive uninstall).
- Copies `.env.example` for reference. On a fresh install, two custom wizard pages collect initial settings so the app works right after installation:
  - **Языковая модель (LLM)**: provider (`OpenCode Go` default, `OpenRouter`, `Локальный OpenAI-совместимый сервер`), API key (password field; written only to local `{localappdata}\MyDive\.env` as `OPENCODE_API_KEY` / `OPENROUTER_API_KEY` / `LOCAL_LLM_API_KEY`), model and Base URL (defaults auto-filled per provider). If a remote provider is chosen with an empty key, the installer asks for confirmation and allows configuring later. Unknown/empty values are validated; model/URL are required.
  - **Голос и пробуждение**: TTS voice (`Piper — Ирина` default, `Piper — Дмитрий`, `MacVox — Hazel (HTTP)`, `Windows SAPI`), wake phrase (default `компьютер`, written to `wake.vosk.phrase` and aliases), wait-for-command timeout after wake word (seconds, default 3), end-of-command pause in ms (default 1200). Numeric ranges are validated (1–30 s, 300–10000 ms).
  - At `ssPostInstall`, `ApplyInstallerSettings` updates `config.toml` and `.env` accordingly. If `%LOCALAPPDATA%\MyDive\config.toml` already existed before setup, these installer writes are skipped so existing user settings are never overwritten on reinstall/upgrade.
- Creates Start Menu shortcuts (MyDive, uninstall) and an optional desktop shortcut (unchecked task).
- Offers optional autostart task (unchecked by default): writes `HKCU\Software\Microsoft\Windows\CurrentVersion\Run` value `MyDive` = `"<app>\MyDive.exe"`. The app's own Система → «Запускать MyDive при входе в Windows» checkbox controls the same value.
- Optional launch after install.
- Uninstall removes the app and `{localappdata}\MyDive\models`, `{localappdata}\MyDive\imagemagick` and `{localappdata}\MyDive\ffmpeg`; user settings, keys and memory (`config.toml`, `.env`, `.mydive`) stay.

## Frozen runtime layout

- The app bundle includes the user guide (`_internal/docs/user_guide/index.html` + SVG images) and QtMultimedia/QtWebEngine modules/plugins for video and website overlay blocks; the guide opens from the tray menu «Инструкция» or Settings about tab.


- Executable: `{app}\MyDive.exe`; bundle internals in `{app}\_internal`.
- User data root: `%LOCALAPPDATA%\MyDive` (`config.toml`, `.env`, `models/`, `deps/` dependency zips + extracted packs, `chrome-extension/`, `logs/`, `.mydive/` for session, automations, OpenCode session map, browser profile, persistent memory `memory.md`, learned skills `skills.md`).
- Logs: `%LOCALAPPDATA%\MyDive\logs\desktop.log`.
- `MyDive.exe --selfcheck` verifies bundled imports/resources (Qt, LLM/STT/TTS/image modules, extracted dependency packs: Playwright, Vosk, onnxruntime, ctranslate2, piper_tts; Whisper/Z-Image model managers, memory/skills/settings/ask_user/announce/imagegen/overlay tools, models present) and writes `%LOCALAPPDATA%\MyDive\logs\selfcheck.json`; exit code 0 means all checks passed.
- In silent installs (`/VERYSILENT`) the wizard uses its defaults: OpenCode Go with empty key, Piper Irina, wake phrase «компьютер», 3 s wait, 1200 ms pause; seeded `config.example.toml` uses local STT `small`, max actions 200, reasoning `none`, progress speech on, `skills.auto_learn` on, hidden own browser on (`tools.browser.headless = true`), bridge port 39217, system default microphone (auto-follows Windows changes) and stop commands require the wake phrase. Without a key the first launch shows an error state; open settings from the tray (or double-click the indicator), enter the API key and save (the service reloads automatically). A normal interactive install fills these fields on the wizard pages.

## Silent install/uninstall (for testing/automation)

```powershell
MyDiveSetup-0.1.14.exe /VERYSILENT /SUPPRESSMSGBOXES /NORESTART /LANG=russian /TASKS="" /DIR="C:\path\to\MyDive"
# uninstall
& "C:\path\to\MyDive\unins000.exe" /VERYSILENT /SUPPRESSMSGBOXES /NORESTART
```
