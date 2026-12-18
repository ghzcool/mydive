# MyDive — Development Guide

## Environment

- OS: Windows 10/11 (assistant runtime targets Windows; some modules are cross-platform). Microphone selection/auto-follow uses `sounddevice`/PortAudio: `audio.input_device = ""` follows the Windows default input device; explicit device names are resolved from PortAudio's device list.
- Python: 3.12 managed by `uv` (system Python may be newer; use the project virtualenv).
- OpenCode CLI must be available on `PATH` for the `opencode` tool and OpenCode Go LLM module.
- Git remote: `origin` → `git@github.com:ghzcool/mydive.git`.

## First-time setup

```powershell
uv venv --python 3.12
uv sync --extra stt --extra wake --extra desktop --extra browser --extra piper --extra dev
Copy-Item .env.example .env   # fill in real keys locally; never commit .env
```

`--extra build` adds PyInstaller for building the Windows installer; Inno Setup 6 (`ISCC.exe`) must be installed to compile `installer/mydive.iss`.

Optional local models:

```powershell
python -m mydive download-models   # downloads the Vosk Russian wake-word model into models/
```

`faster-whisper` models are downloaded into `models/whisper` in the background as soon as a model is selected in the Settings dialog (progress/readiness shown there); if a model is missing at runtime, faster-whisper can still download it on first use as a fallback. The default local model is `small`.

Dependency packs for the external resources release are built with `uv run python scripts\build_dependency_packs.py` (output `deps/<name>.zip`, ignored by git) and published with `scripts\publish_resources.py`; the desktop app extracts downloaded packs from `%LOCALAPPDATA%\MyDive\deps` through `mydive.deps`.

Local Z-Image generation (`images.active = "zimage"`) uses the bundled stable-diffusion.cpp Windows runtime (`sd-cli.exe`, `sd-server.exe`, `stable-diffusion.dll` and CUDA/cuBLAS DLLs), shipped inside the app under `_internal/sdcpp` and resolved automatically when `images.zimage.runtime_dir = ""`; setting `runtime_dir` overrides it. For builds, `scripts/build_installer.ps1` stages the runtime into `packaging/sdcpp` from `MYDIVE_SDCPP_DIR` or a sibling `z-image-cpp/sdcpp` folder (git-ignored; not committed). Z-Image model profiles (`q3_k_s`/`q4_k_s`/`q4_k_m`) are downloaded on demand from Hugging Face into the shared `models` folder (same as Vosk/Piper/Whisper) in Settings → «Генерация изображений» or automatically by the `imagegen` tool; they are never added to resources. Default generation is 512×512; `images.max_pixels = 262144` caps total image pixels (width×height) while allowing arbitrary aspect ratios (requests are scaled proportionally to fit; cloud results are downscaled). Generated images are saved under `artifacts/images` (ignored by git). Overlay blocks (`desktop/overlay.py`, tool `overlay`) are tested offscreen like the indicator/settings tests.

OpenRouter TTS (`tts.active = "openrouter"` or via the `speak` tool with `provider="openrouter"`) uses the shared `OPENROUTER_API_KEY` from `.env`; default model `fish-audio/s3-pro:free`, with `heygen/heygen-voice-1-turbo:free`, `fish-audio/s2.1-pro-free:free` or any custom OpenRouter speech model. Reference audio/image cloning and design accept local WAV/MP3/JPEG/PNG/WebP paths or public URLs; unit tests mock HTTP, live checks need a real key.

Portable ImageMagick (`%LOCALAPPDATA%\MyDive\imagemagick\magick.exe`) and FFmpeg (`%LOCALAPPDATA%\MyDive\ffmpeg\bin\ffmpeg.exe`, `ffprobe.exe`) are downloaded from upstream by `installer/install_resources.ps1` during installation (not stored in `resources-v1` or bundled in the app); dev builds can point `tools.imagemagick.magick_path` / `tools.ffmpeg.ffmpeg_path` at local copies. Tools `imagemagick`/`ffmpeg` are unit-tested with mocked runners; installer resource logs go to `%LOCALAPPDATA%\MyDive\logs\install-resources.log`.

Stage 13 (v0.1.16) development notes:
- Desktop extra `desktop` installs `PySide6-Essentials`, `PySide6-Addons` and `PySide6-WebEngine`. Video overlay blocks use QtMultimedia (`QMediaPlayer`/`QVideoSink`); website overlay blocks use QtWebEngine (`QWebEngineView`, bundled by PyInstaller with `PySide6.QtMultimedia`/`PySide6.QtWebEngineCore`/`PySide6.QtWebEngineWidgets` hidden imports). Offscreen Qt tests for web blocks can set `QTWEBENGINE_DISABLE_SANDBOX=1` and `QTWEBENGINE_CHROMIUM_FLAGS=--disable-gpu --no-sandbox`.
- Overlay state is saved/restored by `OverlayManager(..., persist=True)` in `.mydive/overlays.json`; tests cover groups, persistence, scroll tool, video HUD/fading and web controls in `tests/test_overlay_advanced.py`.
- Sync providers live in `src/mydive/sync/` (`folder`, `webdav`, `s3`, `git`, `local`, `manager.py`); unit tests mock WebDAV/S3 with `httpx.MockTransport` and use a local bare Git repo. Secrets only come from `.env` (`SYNC_WEBDAV_PASSWORD`, `SYNC_S3_ACCESS_KEY`, `SYNC_S3_SECRET_KEY`, `SYNC_S3_SESSION_TOKEN`).
- Local web UI server `mydive.webui` binds 127.0.0.1 (`tools.webui.port`, default 39300; choose port 0 in tests) and persists pages in `.mydive/webui`; tests use loopback HTTP and a fake overlay.
- Child sessions (`mydive.child_sessions`, tool `child_sessions`) use a restricted tool registry built with `build_default_registry(..., only=...)`; tests monkeypatch `mydive.child_sessions.create_llm` and verify reuse/busy/new-session behavior, metadata persistence and queued parent events in `VoiceAssistant`.
- Prompt-cache/context invariants (`tests/test_prompt_cache.py`): the system prompt + prior messages are append-only between compactions, memory/skills updates become appended context-update messages, `session_id`/system snapshot survive save/load/adopt, compaction keeps the full transcript, and LLM usage parsing exposes `cached_tokens`. There is no message-count trimming or per-field context truncation; token-threshold compaction is the only automatic cleanup.
- Voice-priority invariants (`tests/test_voice_priority.py`): queued child reports wait for quiet mic audio and yield to an active wake word/command; `speak_when_idle` waits for voice input to end; automation speech goes through `AssistantService.speak_async`.
- v0.1.20 invariants: `tests/test_prompt_cache.py` covers compact delta memory/skills updates, child-report placeholder normalization to an empty string, and compaction reusing the main session id/cached prefix/tool schemas; `tests/test_child_sessions.py` covers silent placeholder answers and the «Активные сессии» tab in `LogWindow`; `tests/test_shell_logs.py` checks hidden child-process flags (`mydive.proc`).
- v0.1.19 tests: `tests/test_file_tools.py` (encoding/line-range read, atomic write/edit, mask/content search), `tests/test_shell_logs.py` (PowerShell UTF-8/truncation/background log/stop, logs tool, window filter/screenshot window), `tests/test_speech_and_tools_019.py` (speech coordinator serialization/dedup, SpeakTool status/wait, StateTool, new registry tools, memory/skills ids/search/replace/batch delete/near-duplicate suppression) and compact child-session tool responses in `tests/test_child_sessions.py`; `tests/conftest.py` resets the global speech coordinator per test.
- The user guide is `docs/user_guide/index.html` with SVG illustrations in `docs/user_guide/images/`; it is bundled via `packaging/mydive.spec` datas as `docs/user_guide`.

## Commands

```powershell
python -m mydive doctor            # show active providers and whether required secrets are set
python -m mydive modules           # list registered provider modules
python -m mydive tools             # list agent tools
python -m mydive ask "..."         # one-shot text command through the agent (add --speak to voice the answer)
python -m mydive chat              # interactive text REPL (no microphone)
python -m mydive say "..."         # test active TTS module
python -m mydive voice             # full voice loop: wake word → command → agent → speech
python -m mydive desktop           # Windows tray app: indicator + settings + voice service
python -m mydive desktop --settings  # same, opening the settings dialog on startup
python -m mydive download-models   # download Vosk wake-word model + configured Piper voice
python -m mydive download-models wake
python -m mydive download-models piper
python -m mydive selfcheck         # verify bundled modules/resources
powershell -File scripts\build_installer.ps1   # build PyInstaller bundle + Windows installer
```

Console-less desktop launch: `.venv\Scripts\pythonw.exe scripts\mydive-desktop.pyw` (logs go to `logs/desktop.log`).

Use `uv run python -m mydive ...` to run inside the managed virtualenv.

## Tests

```powershell
$env:QT_QPA_PLATFORM = "offscreen"
uv run pytest -q                              # unit + offscreen Qt tests; no network, mic, GPU or models required
$env:MYDIVE_LIVE_TESTS = "1"; uv run pytest -m live -q   # optional live checks; need real credentials/services
```

Qt tests run offscreen via `QT_QPA_PLATFORM=offscreen`; the test module sets this automatically if it is not already set. Live tests are skipped unless `MYDIVE_LIVE_TESTS=1` is set.

Tests must stay deterministic and isolated: use fakes for providers and synthetic numpy audio for the endpointer.

## Development stages and definition of done

Stages are listed in `docs/PROJECT.md`. A stage is done when:

1. The planned code and configuration exist and are covered by unit tests where practical.
2. `uv run pytest -q` passes.
3. Relevant docs (`PROJECT.md`, `ARCHITECTURE.md`, `MODULES.md`, `TOOLS.md`, `README.md`) describe the new current state and the updated change plan.
4. Changes are committed and pushed to GitHub (`git push origin main`).

## Git workflow

```powershell
git status
git add <files>
git commit -m "<stage>: <summary>"
git push origin main
```

Never commit `.env`, `config.local.toml`, `models/`, `.venv/`, logs or generated audio/images. If a secret is accidentally staged, remove it before committing and rotate the key.

## Live credentials (local only)

Create `.env` in the repository root (untracked):

```dotenv
OPENCODE_API_KEY=oc_sk_...          # OpenCode Go subscription key
OPENROUTER_API_KEY=...              # optional, for the openrouter LLM module
OPENAI_API_KEY=...                  # optional, cloud STT/TTS
LOCAL_LLM_API_KEY=...               # optional, local OpenAI-compatible server
MACVOX_API_KEY=...                  # optional, if the MacVox server requires it
```

Never write real values into `config.toml`, `.env.example`, docs, tests or commit messages.
