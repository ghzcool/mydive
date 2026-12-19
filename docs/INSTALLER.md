# MyDive — Windows Installer

The installer is built from two parts: a PyInstaller onedir bundle of the desktop app and an Inno Setup wrapper that installs it per-user and seeds local models/data.

## Output

`dist\installer\MyDiveSetup-<version>.exe` (not committed; produced locally by the build script).

Release `v0.1.29` on GitHub has `MyDiveSetup-0.1.29.exe` attached as a release asset (41643191 bytes, ~39.7 MB; SHA-256 `2cd4b2d8a20a300b15d9ee7431a1c059c65b509669f05e18fbc0145b06566f90`; installed apps auto-update). `v0.1.29` adds the per-turn silent/no-voice flag (`silent` tool / `[silent]` answer marker so a session can mark its final answer as unvoiced while still logging it), two-way child-parent communication (child-only `parent_session` ask/wait and send, parent `child_sessions` send/reply, confirmation requests that wait for parent yes/no, parent-to-child instructions delivered on the child's next step), line-bounded logs with startup/runtime trimming (activity 3000, desktop/child/zimage 2000, crash 1000, `logs` tool reads at most 5000 lines), harder installer completion (retryable progress writes + `.done` marker, 10-minute stale watchdog, update helper terminates an installer after 30 minutes), memory-save prompt enforcement, and concise child prompt/report rules.

**Size reduction / dependency packs:** the app installer itself carries only the Python application bundle (`dist\MyDive`, ~113 MB unpacked; installer ~40 MB). Everything large is delivered by the separate `resources-v1` release and downloaded incrementally by `install_resources.ps1`/the app updater: models (`models/vosk-model-small-ru-0.22`, `models/piper`), dependency packs `deps/*.zip` (`playwright`, `vosk`, `onnxruntime`, `ctranslate2`, `piper_tts`, plus `pyside6.zip` containing PySide6+shiboken6; compiled by `scripts/build_dependency_packs.py`, extracted to `%LOCALAPPDATA%\MyDive\deps\_extracted` and prepended to `sys.path` by `mydive.deps` before Qt imports), and the stable-diffusion.cpp runtime `sdcpp/*` (`sd-cli.exe`, `sd-server.exe`, `stable-diffusion.dll`, `cublas64_12.dll`, `cublasLt64_12.dll`, `cudart64_12.dll`, ~1.09 GB) installed into `%LOCALAPPDATA%\MyDive\sdcpp` and resolved by `images/zimage.py:find_runtime_dir`. Portable ImageMagick and FFmpeg are still downloaded directly from their upstream publishers during setup. Pin the runtime files into `sdcpp/` and build packs before publishing via `scripts/publish_resources.py`.

## Building

Prerequisites: Windows x64, `uv`, Inno Setup 6 (`ISCC.exe`, auto-detected in standard locations or pass `-IsccPath`), local project environment synced with extras `stt wake desktop browser piper build dev`.

```powershell
uv sync --extra stt --extra wake --extra desktop --extra browser --extra piper --extra build --extra dev
powershell -ExecutionPolicy Bypass -File scripts\build_installer.ps1
```

The script:

1. Reads the version from `pyproject.toml` (or `-Version`).
2. Downloads the Vosk Russian model and the two bundled Piper voices (`ru_RU-irina-medium`, `ru_RU-dmitri-medium`) if missing.
3. Builds dependency packs `deps/*.zip` (playwright, vosk, onnxruntime, ctranslate2, piper_tts, pyside6) for the separate resources release.
4. Stages the stable-diffusion.cpp runtime (`sd-cli.exe`, `sd-server.exe`, `stable-diffusion.dll`, `cublas64_12.dll`, `cublasLt64_12.dll`, `cudart64_12.dll`) into `packaging/sdcpp` from `MYDIVE_SDCPP_DIR` or a sibling `z-image-cpp/sdcpp` folder for resource publishing (it is no longer copied into the app bundle).
5. Generates `assets/mydive.ico` if missing.
6. Runs PyInstaller with `packaging/mydive.spec` → `dist\MyDive\MyDive.exe` (windowed, onedir, ~113 MB unpacked; PySide6/shiboken6 excluded and delivered via `deps/pyside6.zip`).
7. Compiles `installer/mydive.iss` with Inno Setup → `dist\installer\MyDiveSetup-<version>.exe` (~40 MB).

## What the installer does

- Removes stale top-level `msvcp140*.dll`/`concrt140.dll` files from a previous installation before copying the new app bundle (PyInstaller keeps compatible CRT DLLs under `PySide6/` and `vcruntime140*.dll`; a leftover older `msvcp140.dll` in `_internal` mixed CRT versions and crashed bundled native tools such as `sd-cli.exe`/`sd-server.exe`).


- Installs the app into `{localappdata}\Programs\MyDive` (no admin rights required).
- Installer language: the wizard includes Inno Setup translations (English/Russian/Spanish/German/French/Italian/Portuguese/BrazilianPortuguese/Ukrainian/Turkish/Bulgarian/Polish/Dutch) and a custom language page listing all supported app languages (English, Русский, Español, Deutsch, Français, Italiano, Português, Українська, Türkçe, 中文, 日本語, 한국어, Български). The default is the system locale detected from `HKCU\Control Panel\International\LocaleName` (falling back to the active Inno language and then English). On a fresh install the selected code is written to `desktop.language` (interface) and to both `stt.local_whisper.language` and `stt.openai.language` (speech recognition); existing user configs are never overwritten.
- `PrepareToInstall` stops any leftover `sd-server.exe`/`sd-cli.exe` via `taskkill` before files are copied (complementing the running app/update helper cleanup).
- Installs/downloads `models/vosk-model-small-ru-0.22`, the two Piper voices (`ru_RU-irina-medium`, `ru_RU-dmitri-medium`), the `deps/*.zip` dependency packs (including `pyside6.zip`) and the stable-diffusion.cpp runtime `sdcpp/*` into `{localappdata}\MyDive` via the incremental resource script `install_resources.ps1` (see above). The post-install resource phase runs asynchronously with `-ProgressPath` and shows an output progress page (`CreateOutputProgressPage`) updated from `logs/install-resources.progress` with percent, downloaded/total MB and current resource/stage instead of appearing hung.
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

- The app bundle includes the user guide (`_internal/docs/user_guide/index.html` + SVG images); QtMultimedia/QtWebEngine modules/plugins for video and website overlay blocks are delivered in the `deps/pyside6.zip` dependency pack and loaded from the extracted pack. The guide opens from the tray menu «Инструкция» or Settings about tab.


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
