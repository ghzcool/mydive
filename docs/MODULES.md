# MyDive — Modules and Configuration

All providers are selected in `config.toml` (tracked, no secrets). Secrets are read from environment variables loaded from the untracked `.env` file. Any string in `config.toml` may use `${VAR_NAME}` expansion.

## LLM modules

Interface (`mydive.llm.base`):

```python
class LLMClient(ABC):
    def complete(self, messages, tools=None, session_id=None) -> LLMResponse: ...
```

`LLMResponse` contains `content: str`, `tool_calls: list[ToolCall]`, and `raw`. Messages and tool schemas use OpenAI Chat Completions format. All built-in modules use the `openai` SDK against an OpenAI-compatible base URL.

| Active name | Type | Config section | Default endpoint / model | Secret env |
|---|---|---|---|---|
| `opencode` | Cloud (OpenCode Go subscription) | `[llm.opencode]` | `https://opencode.ai/inference/go/openai/v1`, `deepseek-v4.1-flash` | `OPENCODE_API_KEY` |
| `openrouter` | Cloud (OpenRouter) | `[llm.openrouter]` | `https://openrouter.ai/api/v1`, `deepseek/deepseek-v4.1-flash` | `OPENROUTER_API_KEY` |
| `local` | Local OpenAI-compatible server (LM Studio, vLLM, Ollama, etc.) | `[llm.local]` | `http://127.0.0.1:1234/v1`, model from config | `LOCAL_LLM_API_KEY` (optional) |

Common keys per provider section: `base_url`, `model`, `api_key_env`, optional `temperature`, `timeout_s`, `max_retries`. The `opencode` module sends the `x-opencode-session` header with a stable per-agent session id and a `mydive/0.1` User-Agent, as recommended by OpenCode Go.

## STT modules

Interface (`mydive.stt.base`):

```python
class STTClient(ABC):
    def transcribe(self, clip: AudioClip, language: str | None = None) -> str: ...
```

| Active name | Type | Config section | Notes |
|---|---|---|---|
| `local_whisper` | Local (faster-whisper) | `[stt.local_whisper]` | `model` (default `small`; e.g. `tiny`, `base`, `small`, `medium`, `large-v3-turbo`, `large-v3`), `device` (`auto`/`cuda`/`cpu`), `compute_type`, `language` (`ru` or empty for auto), `download_root` (`models/whisper`). Selecting a model in the Settings dialog starts a background download immediately and shows progress/readiness there; the runtime loads the cached snapshot without re-downloading. Requires optional dependency group `stt`. |
| `openai` | Cloud or local OpenAI-compatible `/audio/transcriptions` | `[stt.openai]` | `base_url`, `model`, `api_key_env`, optional `language`. Works with OpenAI, Groq-compatible gateways or local servers exposing the same endpoint. Uses `httpx` (core dependency). |

## TTS modules

Interface (`mydive.tts.base`):

```python
class TTSClient(ABC):
    def synthesize(self, text: str, voice: str | None = None) -> bytes: ...  # WAV bytes
```

| Active name | Type | Config section | Notes |
|---|---|---|---|
| `macvox` | Cloud/LAN HTTP API (default) | `[tts.macvox]` | `base_url` (default `http://10.100.1.77:8080`), `voice` (default `hazel`), `mode` (`clone`), `format` (`wav`), `api_key_env` (`MACVOX_API_KEY`, optional). Resolves voice name via `GET /api/voices`, falls back to the known hazel UUID; synthesizes via `POST /api/tts`. |
| `voxcpm2` | Local VoxCPM2 runtime via existing script | `[tts.voxcpm2]` | `script_path` (default `~/.config/opencode/skills/speak-text-vox/scripts/speak.ps1`), optional `mode` (`design`/`reference`, empty = script default), `device` (`cuda`/`cpu`), `description`, `reference`, `style`, `quiet` (default true), `timeout_s`. Runs the script with `-NoPlay -Out <temp.wav>` (text passed via a UTF-8 temp file) and reads the WAV. |
| `openai` | Cloud or local OpenAI-compatible `/audio/speech` | `[tts.openai]` | `base_url`, `model`, `voice`, `api_key_env` (`OPENAI_API_KEY`), optional `response_format` (`wav`). |
| `piper` | Fast local neural TTS (ONNX, CPU) | `[tts.piper]` | `voice` (default `ru_RU-irina-medium`; `ru_RU-dmitri-medium` also bundled), `model_dir` (`models/piper`), `device` (`cpu` default / `cuda`), optional `length_scale` (0.5–2.0, default 1.0), `noise_scale`, `noise_w_scale`, `speaker_id`. Uses optional group `piper` (`piper-tts`). Models are downloaded by `python -m mydive download-models piper` and installed with the Windows installer. Cold load ~2–3 s once, then warm synthesis ~0.7 s for a short phrase on CPU (~2× real time) with ~60 MB per voice. |
| `sapi` | Local Windows built-in speech | `[tts.sapi]` | Optional `voice` name; when empty, a voice matching the text language is chosen automatically (Russian voice for Cyrillic text). Uses PowerShell `System.Speech` to synthesize a WAV file. No network or extra packages. |

Changing the active TTS is a one-line edit: `[tts] active = "macvox"` → `"voxcpm2"` (or any other registered name). No code changes are needed.

## Wake-word modules

Interface (`mydive.wake.base`):

```python
class WakeWordDetector(ABC):
    def reset(self) -> None: ...
    def feed(self, pcm16: bytes) -> bool: ...  # True when the phrase is detected
```

| Active name | Type | Config section | Notes |
|---|---|---|---|
| `vosk` | Local streaming Vosk | `[wake.vosk]` | `model_path` (default `models/vosk-model-small-ru-0.22`), `phrase` (`компьютер`), `aliases` (`["компьютер"]`), `sample_rate` (16000). The configured `phrase` is always matched even if `aliases` does not contain it; change it in `config.toml` or in the desktop settings dialog (applied after service restart). Requires optional dependency group `wake`. Download the model with `python -m mydive download-models`. |

## Audio and voice settings

```toml
[audio]
sample_rate = 16000
input_device = ""          # device name/index (selected in Settings); empty = system default microphone (auto-follows default changes)
output_device = ""         # device index or name substring; empty = default
silence_ms = 1200          # trailing silence that ends a command
min_command_ms = 300       # minimum speech duration to accept a command
max_command_s = 60         # hard limit for one command
pre_roll_ms = 300          # audio kept before speech start
rms_threshold = 0.02       # energy VAD threshold (float32 RMS)
start_timeout_s = 3        # how long to wait for speech to start after the wake word (seconds)
clarify_timeout_s = 10     # how long ask_user waits for a spoken answer; then the task continues
clarify_silence_ms = 900   # trailing silence ending an ask_user answer
clarify_max_duration_s = 15

[voice]
speak_replies = true       # speak final answers
language = ""              # language hint for STT (empty = auto)
speak_progress = true      # speak short progress updates while working
progress_delay_s = 5.0     # announce thinking if a task runs longer than this
progress_interval_s = 8.0  # minimum pause between automatic progress updates

[llm]
max_steps = 200               # maximum actions (LLM/tool steps) per request; allowed 1-20000
reasoning_effort = "none"     # "" | none | minimal | low | medium | high | max; "none" disables reasoning
max_history_messages = 60
context_window_tokens = 1000000 # session budget for fill percentage and compaction
compact_at_ratio = 0.7        # compact when estimated tokens reach this share
compact_keep_turns = 2        # recent user turns kept verbatim after compaction

[memory]
path = ".mydive/memory.md"    # persistent memory list (untracked), injected into the prompt

[skills]
path = ".mydive/skills.md"    # auto-learned general reusable skills (untracked), injected into the prompt
auto_learn = true             # extract at most one abstract reusable skill after tool-based tasks

[tools.screenshot]
max_width = 1600              # 0 = original, or max width px (settings offers 0/1920/1600/1280/1024/800)
jpeg_quality = 80
grid = false                  # default faint pink 100-px coordinate grid with edge labels
crosshair = false             # default cursor crosshair overlay (works even if cursor is hidden)
grid_step = 100               # grid step in screen pixels

[desktop]
pause_hotkey = "ctrl+alt+m"     # global pause/resume hotkey; empty disables it
indicator_width = 240           # indicator width in px (180-460)
indicator_opacity = 0.85        # indicator opacity level 0.25-1.0
indicator_auto_hide = true      # show on state changes and fade out while waiting
indicator_hide_delay_ms = 1200  # delay before fading out in waiting_wake
indicator_ready_delay_ms = 1800 # hold "Готов слушать" startup notice before fading out
indicator_fade_ms = 450         # fade animation duration

[tools.browser]
headless = true              # hide MyDive's own automation browser (menu option «Скрытый браузер»)
channel = ""                  # "" auto (Chrome then Edge); or "chrome"/"msedge"
profile_dir = ".mydive/browser-profile"
timeout_ms = 30000
slow_mo_ms = 0
bridge_port = 39217          # localhost bridge for the user's Chrome extension (ports 39217-39220 tried)

[tts.piper]
voice = "ru_RU-irina-medium"
model_dir = "models/piper"
device = "cpu"
length_scale = 1.0
noise_scale = 0.667
noise_w_scale = 0.8
```

Defaults (v0.1.14): startup ready notice (`desktop.indicator_ready_delay_ms = 1800`) appears as «Готов слушать» when the assistant is ready, then fades out; wake-word detection is disabled while the Windows screen is locked and automatically resumes after unlock. Wake phrase `компьютер` (aliases `["компьютер"]`; stop commands require the wake phrase + stop word, e.g. «компьютер, стоп»; a lone «стоп» is ignored), `audio.input_device = ""` (system default microphone, auto-follows Windows default mic changes / newly connected default mic by reopening the input stream; Settings has a microphone selector with «Системный по умолчанию» plus all input devices and a refresh button), `audio.start_timeout_s = 3`, `audio.silence_ms = 1200`, `audio.max_command_s = 60`, `audio.clarify_timeout_s = 10`, `audio.block_ms = 50`, `llm.context_window_tokens = 1000000`, `llm.max_steps = 200` (max 20000), `llm.reasoning_effort = "none"` (disables reasoning; tested: sends `reasoning_effort="none"` and produces 0 reasoning tokens, whereas omission lets the provider reason), local STT model `small`, `tools.browser.headless = true` (own automation browser hidden by default; toggle in tray/indicator menu «Скрытый браузер»), `tools.browser.bridge_port = 39217` for the user's Chrome extension. `audio.start_timeout_s` is the wait for speech *after* the wake word, `audio.silence_ms` is the pause that ends a recorded command, `audio.max_command_s` caps one command. The LLM client forwards `reasoning_effort` to the Chat Completions API (`off`/`disabled` normalize to `none`); empty value uses the model/provider default. In the desktop settings dialog, enumerable options are dropdowns with valid values instead of free-form text fields.

## Extending with new modules

1. Create a class implementing the category's base class (e.g. `LLMClient`, `TTSClient`, `STTClient`, `WakeWordDetector`).
2. Make it loadable in one of two ways:
   - add it to the built-in registry in `src/mydive/<category>/__init__.py`, or
   - ship/install a Python package exposing an entry point in the group `mydive.llm`, `mydive.stt`, `mydive.tts` or `mydive.wake`, or
   - set `active = "my_pkg.my_module:MyClass"` in `config.toml`; the factory imports the class directly.
3. Add a matching `[<category>.<name>]` section with its options. Modules receive an options dict (`base_url`, `model`, keys, etc.) and resolve secrets from environment variables through `api_key_env`.
4. Document the new module in the table above.

## Desktop settings persistence and voice changes

Both the desktop settings dialog and the agent's `settings` tool save choices into `config.toml` with `tomlkit` (comments preserved). API keys entered in the dialog are written only to the local git-ignored `.env` and applied to the running process; empty key fields never erase existing secrets. The wake phrase, aliases, `audio.start_timeout_s` (wait for speech after the wake word), `audio.silence_ms` (pause that ends the command), TTS voice/provider, context limits and related options are editable in the dialog and via the `settings` tool. Tool-driven changes trigger an automatic runtime reload (providers + wake detector rebuilt, session history and memory preserved); the current reply is completed with the old components. See `docs/DESKTOP.md` and `docs/TOOLS.md`.

## Provider resolution order

1. Built-in registry (`BUILTINS` dictionary in each category's `__init__.py`).
2. Python entry points in the category's group (if any).
3. Dotted path `"module:ClassName"` (class is instantiated with the options dict).
