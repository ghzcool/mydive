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

Common keys per provider section: `base_url`, `model`, `api_key_env`, optional `temperature`, `timeout_s`, `max_retries`. `llm.max_steps` (default 200, max 20000) bounds tool-action iterations for the main, child and automation sessions (the main session has no separate action-count cap; it is limited by its restricted `MAIN_SESSION_TOOLS` registry plus `child_sessions`). `create_llm(cfg, name=None, *, reasoning_effort=None)` accepts a per-client reasoning override (used by continuous listening to run the filter with `none`, retrying `minimal` if the provider rejects it) without changing the active model/provider. LLM responses normalize usage into `LLMResponse.usage` (`prompt_tokens`, `completion_tokens`, `cached_tokens`) from OpenAI-compatible `prompt_tokens_details.cached_tokens` / OpenCode `tokens.cache_read` / Anthropic cache-read fields. The `opencode` module sends the `x-opencode-session` header with a stable per-agent session id (persisted in the session file and preserved across reloads/restarts) and a `mydive/0.1` User-Agent, as recommended by OpenCode Go; the agent keeps system prompt + tool schemas byte-identical and appends compact delta context updates for cache-friendly prefix reuse; compaction also reuses the main session id, cached conversation prefix and tool schemas. The continuous filter uses its own stable `mydive-continuous-filter` session id and a constant system prompt so its short requests can reuse provider prompt cache.

## STT modules

Interface (`mydive.stt.base`):

```python
class STTClient(ABC):
    def transcribe(self, clip: AudioClip, language: str | None = None) -> str: ...
```

| Active name | Type | Config section | Notes |
|---|---|---|---|
| `local_whisper` | Local (faster-whisper) | `[stt.local_whisper]` | `model` (default `small`; e.g. `tiny`, `base`, `small`, `medium`, `large-v3-turbo`, `large-v3`), `device` (`auto`/`cuda`/`cpu`), `compute_type`, `language` (`ru` or empty for auto), `download_root` (`models/whisper`). Selecting a model in the Settings dialog starts a background download immediately and shows progress/readiness there; the runtime loads the cached snapshot without re-downloading. Requires optional dependency group `stt`. |
| `tinyasr` | Local compact TinyASR (`dkaraush/tinyasr`) | `[stt.tinyasr]` | `model` (model bundle id from the pinned TinyASR catalog, default `en-ru-uk`; empty/`auto` selects a model by language), `language` (`ru` default, model language code, or empty/`auto` for tinylid language detection), `threads` (`0` = auto up to 4 CPU threads, or 1–64), `download_root` (`models/tinyasr`). Uses the native `tinyasr.dll` loaded through `mydive.stt.tinyasr_native` (`tinyasr_file_*` full-context transcription on 16 kHz float PCM and `tinyasr_session_*` streaming sessions; no PyAV/FFmpeg needed) delivered as the `deps/tinyasr.zip` resource pack built from pinned upstream TinyASR source (`build_dependency_packs.py`, Apache-2.0). Model bundles (~30–38 MiB, 75 languages), `silero_vad.onnx` and optional `tinylid.bin` download on demand from pinned SHA-256-verified upstream URLs into `models/tinyasr` with progress/readiness in Settings; auto language sets only the current phrase language per call (streaming wake detection uses Russian when supported, otherwise the model's first language). Runtime returns text with punctuation/capitalization from the model. The same active TinyASR model is also used for continuous listening and, when `stt.active = "tinyasr"`, for wake-word detection (see Wake-word modules). |
| `openai` | Cloud or local OpenAI-compatible `/audio/transcriptions` | `[stt.openai]` | `base_url`, `model`, `api_key_env`, optional `language`. Works with OpenAI, Groq-compatible gateways or local servers exposing the same endpoint. Uses `httpx` (core dependency). |

## TTS modules

Interface (`mydive.tts.base`):

```python
class TTSClient(ABC):
    def synthesize(self, text: str, voice: str | None = None) -> bytes: ...  # WAV bytes
    def synthesize_with_options(self, text: str, **options) -> bytes: ...   # optional per-call style/voice
    def close(self) -> None: ...
```

`synthesize_with_options` accepts `voice` for every provider; `openrouter` also supports `instructions`, `model`, `reference_audio`, `reference_text`, `reference_image`, `speed`, `sample_rate` and `turns` (multi-speaker list). Other providers raise a clear error for unsupported advanced options.

| Active name | Type | Config section | Notes |
|---|---|---|---|
| `macvox` | Cloud/LAN HTTP API (default) | `[tts.macvox]` | `base_url` (default `http://10.100.1.77:8080`), `voice` (default `hazel`), `mode` (`clone`), `format` (`wav`), `api_key_env` (`MACVOX_API_KEY`, optional). Resolves voice name via `GET /api/voices`, falls back to the known hazel UUID; synthesizes via `POST /api/tts`. |
| `voxcpm2` | Local VoxCPM2 runtime via existing script | `[tts.voxcpm2]` | `script_path` (default `~/.config/opencode/skills/speak-text-vox/scripts/speak.ps1`), optional `mode` (`design`/`reference`, empty = script default), `device` (`cuda`/`cpu`), `description`, `reference`, `style`, `quiet` (default true), `timeout_s`. Runs the script with `-NoPlay -Out <temp.wav>` (text passed via a UTF-8 temp file) and reads the WAV. |
| `openai` | Cloud or local OpenAI-compatible `/audio/speech` | `[tts.openai]` | `base_url`, `model`, `voice`, `api_key_env` (`OPENAI_API_KEY`), optional `response_format` (`wav`). |
| `openrouter` | Cloud OpenRouter `/api/v1/audio/speech` (Fish Audio, HeyGen and other speech models) | `[tts.openrouter]` | `base_url` (`https://openrouter.ai/api/v1`), `model` (default `fish-audio/s3-pro:free`; Settings editable combo presets include `fish-audio/s3-pro:free`, `fish-audio/s2.1-pro-free:free`, `heygen/heygen-voice-1-turbo:free`, and any custom model slug can be typed), `voice` (ready voice ID, e.g. HeyGen `nadine`, `tabitha`, `bram`, ...; empty = omit/provider default), `instructions` (delivery/intonation/voice-design instructions for models that accept them; Fish Audio prepends them), `reference_audio` + `reference_text` (stateless voice cloning: local WAV/MP3 path or public URL encoded as `input_audio` in `input_references` plus optional `text` transcript; max 15 MiB decoded), `reference_image` (local JPEG/PNG/WebP or URL as `image_url` for image-based voice design or HeyGen scene conditioning with reference audio), `speed` (0.5–2.0 where supported, omitted at 1.0; HeyGen only supports 1.0 and raises a clear error otherwise), `sample_rate` (PCM rate wrapped into WAV; Fish Audio/HeyGen default 44100), `api_key_env = "OPENROUTER_API_KEY"` (shared with OpenRouter LLM/image modules), `timeout_s = 120`. Requests `response_format: "pcm"` and wraps raw 16-bit mono PCM as WAV for `AudioPlayer` (WAV responses are passed through). Supports per-call overrides via `synthesize_with_options` and `turns` multi-speaker input (`[{text, voice?, instructions?}]`) for models like Fish Audio; HeyGen uses bracketed audio tags (`[sad]`, `[whispers]`, `[laughs]`) and ignores `instructions`; Fish Audio also understands bracketed directions in text (`[whispering] ...`). The `speak` tool exposes all per-call options to the agent on the fly. |
| `piper` | Fast local neural TTS (ONNX, CPU) | `[tts.piper]` | `voice` (default `ru_RU-irina-medium`; `ru_RU-dmitri-medium` also bundled), `model_dir` (`models/piper`), `device` (`cpu` default / `cuda`), optional `length_scale` (0.5–2.0, default 1.0), `noise_scale`, `noise_w_scale`, `speaker_id`. Uses optional group `piper` (`piper-tts`). Models are downloaded by `python -m mydive download-models piper`, installed with the Windows installer (`ru_RU-irina-medium`, `ru_RU-dmitri-medium`), or downloaded from Settings → TTS → Piper: the voice combo accepts a custom ID, and «Дополнительные голоса Piper» has a preset/custom voice combo + «Скачать голос» button with background download status/progress (`tts/piper_voices.py`; Russian/Ukrainian/English/German/French/Spanish/Italian/Polish/Turkish presets). Cold load ~2–3 s once, then warm synthesis ~0.7 s for a short phrase on CPU (~2× real time) with ~60 MB per voice. |
| `sapi` | Local Windows built-in speech | `[tts.sapi]` | Optional `voice` name; when empty, a voice matching the text language is chosen automatically (Russian voice for Cyrillic text). Uses PowerShell `System.Speech` to synthesize a WAV file. No network or extra packages. |

Changing the active TTS is a one-line edit: `[tts] active = "macvox"` → `"voxcpm2"` (or any other registered name). No code changes are needed.

## Sync modules (memory and skills)

Interface (`mydive.sync.base`):

```python
class SyncClient(ABC):
    def pull(self, doc: str) -> bytes | None: ...      # doc is "memory" or "skills"; None = missing
    def upload(self, doc: str, data: bytes) -> None: ...
    def local_overrides_paths(self) -> bool: ...       # True for storage modules (folder)
    def storage_path(self, doc: str, default_path: Path) -> Path | None: ...
    def status(self) -> dict: ...
    def close(self) -> None: ...
```

`create_sync_client(cfg)` selects `[sync] active` (built-ins below, entry points `mydive.sync`, dotted path `pkg.mod:Class`). Options come from `[sync.<name>]`, plus `_root` and the document list from `[sync] files` (default `["memory", "skills"]`).

| Active name | Type | Config section | Notes |
|---|---|---|---|
| `local` | No sync (default) | `[sync.local]` | Files stay in `.mydive/memory.md` and `.mydive/skills.md`. |
| `folder` | Direct folder storage (works with any cloud-synced folder) | `[sync.folder]` | `folder_path` is required (e.g. `G:/My Drive/MyDive`, OneDrive/Dropbox/Yandex.Disk folder or network share). `resolve_store_paths(cfg)` returns `folder_path/memory.md` and `folder_path/skills.md`, creates the folder and copies existing `.mydive` files there on first use. No credentials: Google Drive/OneDrive/Dropbox desktop clients do the cloud sync. |
| `webdav` | WebDAV HTTP(S) | `[sync.webdav]` | `base_url` (required; e.g. `https://webdav.yandex.ru`, Nextcloud/ownCloud/Synology URL), `remote_dir` (default `MyDive`), `username`, `password_env` (default `SYNC_WEBDAV_PASSWORD`), `timeout_s` (30). Uses Basic auth, MKCOL for remote directories, GET/PUT for `memory.md`/`skills.md`. |
| `s3` | S3-compatible object storage | `[sync.s3]` | `endpoint` and `bucket` required (AWS S3, MinIO, Cloudflare R2, Yandex Object Storage), `prefix` (default `mydive`), `region` (default `us-east-1`), `access_key_env` (`SYNC_S3_ACCESS_KEY`), `secret_key_env` (`SYNC_S3_SECRET_KEY`), optional `session_token_env` (`SYNC_S3_SESSION_TOKEN`), `path_style` (default true for MinIO/R2; false for virtual-host URLs), `timeout_s` (30). Requests are signed with AWS Signature Version 4 using `httpx` (no boto3). |
| `git` | Private Git repository | `[sync.git]` | `repo_url` (SSH or HTTPS clone URL; uses system `git` and its credentials), `repo_dir` (default `.mydive/sync-repo`), `remote` (`origin`), `branch` (`main`), `remote_dir` (default `mydive`), `timeout_s` (60). Pull uses `git fetch` + `git show origin/<branch>:<path>`; upload checks out the branch, writes the file, commits with `MyDive Sync` author and pushes. |

Common `[sync]` keys: `active`, `on_startup = true` (pull/push remote documents in background at app start/service build), `on_change = true` (push local memory/skills saves asynchronously), `interval_minutes = 10` (desktop periodic sync for remote providers), `files = ["memory", "skills"]`. `sync/manager.py` tracks last synced SHA-256 hashes in `.mydive/sync_state.json`; if only remote changed it pulls, if only local changed it pushes, if both changed (or first sync differs) it keeps local, uploads it and saves the remote variant as `<name>.sync-conflict-<timestamp>.md` beside the local document. The agent tool `sync` exposes `status`/`sync`/`now`/`pull`/`push`; Settings → «Синхронизация» edits all options, stores secrets only in `.env`, and has «Синхронизировать сейчас». Memory pages (`memory.pages_dir`, `pages` tool) are stored separately from these synced documents. Main `memory` and `skills` behavior is unchanged by memory pages.

## Companion module (Android)

`mydive.companion` provides the desktop companion service (`CompanionService`), E2E crypto (`crypto.py`), pairing URI/QR (`pairing.py`), event hub (`hub.py`), encrypted loopback JSON-RPC server (`server.py`) and Cloudflare quick tunnel (`tunnel.py`). Configuration `[companion]`:

| Key | Default | Notes |
|---|---|---|
| `enabled` | `true` | Start the companion service in the desktop app. |
| `host` | `"127.0.0.1"` | Local bind address of the encrypted RPC server. |
| `port` | `39400` | Local RPC port (`0` = free port; busy port falls back to a free port). |
| `public_url` | `""` | Fixed public HTTPS URL/reverse proxy (mutually exclusive with quick tunnel). |
| `tunnel` | `"cloudflare"` | `cloudflare` quick tunnel (auto-download `cloudflared.exe` to `.mydive/bin`) or `none`. |
| `cloudflared_path` | `""` | Explicit `cloudflared.exe`; empty = auto-download. |
| `name` | `""` | Desktop name shown on the phone; empty = hostname. |
| `path` | `".mydive/companion.json"` | Desktop identity and pairing key file (untracked). |
| `max_events` | `150` | Bounded event history for long-polling clients (10–1000). |

Pairing payload: `mydive://pair?v=1&id=<desktop_id>&name=<name>&url=<https-url>&key=<base64url-key>&mode=<cloudflare|public|local>`. Remote URLs must be HTTPS without credentials/fragments. RPC requests/responses are AES-256-GCM envelopes with HKDF-SHA256 direction keys (`request`/`response`), timestamp/version/nonce AAD, 300 s clock window and replay guard; TLS terminates at the tunnel/public reverse proxy. RPC operations: `ping`, `hello`, `snapshot`, `events`, `command`, `voice` (16-bit mono WAV, max 60 s / 4 MiB, transcribed by active STT), `cancel`/`stop`, `pause`, `resume`, `toggle_pause`, `clear_context`, `compact_context`. Events: `state`, `context`, `compacted`, `context_action`, `notification`, `error`, `speech`, `audio`. See `docs/COMPANION.md`.

## Image generation modules

Interface (`mydive.images.base`):

```python
class ImageClient(ABC):
    def generate(self, prompt, *, width=None, height=None, steps=None, seed=None,
                 negative_prompt="", mode="auto",
                 reference_image=None, strength=None) -> ImageGenerationResult: ...
    def capabilities(self) -> dict: ...     # text_to_image / reference_image / batch / load_unload
    def load_model(self) -> str: ...        # preload/keep local model ready
    def unload_model(self) -> str: ...      # free local model memory
    def download_model(self) -> str: ...    # download model files only
    def status(self) -> dict: ...           # loaded/busy/queue_length/capabilities/model readiness
    def close(self) -> None: ...
    def cancel(self) -> None: ...
```

Local model backends implement `LocalImageBackend` (`images/local_model.py`: `load`, `unload`, `is_loaded`, `generate(LocalGenerationRequest, cancel_event)`, `capabilities`, `status`) so a provider can support another local model later without changing the tool/queue lifecycle. `ZImageClient` owns the single model queue (sequential, reports `busy`/`queue_length`), in-memory load state (`loaded`), backend selection (`backend = "auto"` prefers `SdCppBackend` from `images/sdcpp_runtime.py`, then optional `DiffusersZImageBackend` from `images/zimage_runtime.py`), download/readiness and metadata. `SdCppBackend` runs the stable-diffusion.cpp `sd-server.exe` from the `deps/sdcpp.zip` resource pack with the selected GGUF diffusion model, Qwen3 GGUF text encoder and `ae.safetensors` VAE, hidden loopback process on a free port, fast CUDA quantized txt2img/img2img, cancel by stopping the server. The runtime (`RUNTIME_FILES`: `sd-server.exe`, `stable-diffusion.dll`, `cublas64_12.dll`, `cublasLt64_12.dll`, `cudart64_12.dll`) is resolved by `sdcpp_runtime.py:find_runtime_dir` from extracted resource-pack folders (`<data_dir>/deps/_extracted/sdcpp-*`), legacy bundled locations (`_MEIPASS/sdcpp`, `_internal\sdcpp`, exe `sdcpp/`) and repo `sdcpp/` in development; `scripts/build_dependency_packs.py` builds root-level `deps/sdcpp.zip` for `resources-v1`, `install_resources.ps1`/the app updater downloads it and `deps.py` extracts it; legacy `resources-v1` `sdcpp/*` entries are skipped. Model files download on demand from pinned Hugging Face revisions (`ZIMAGE_HF_REVISIONS`, immutable commit URLs with resumable `.part` and size/SHA-256 verification). Optional `DiffusersZImageBackend` remains available with `torch/diffusers/transformers/...` from `requirements-imagegen.txt`; `images/runtime_installer.py` still resolves/downloads/extracts pinned wheels into `%LOCALAPPDATA%\MyDive\imagegen-site` when used programmatically, and the frozen spec bundles stdlib hidden imports (`timeit`, etc.) and `tqdm` submodules for that optional path.

`ImageGenerationResult` contains `data: bytes`, `mime`, `prompt`, `width`, `height`, `seed`, `provider`, `mode`, `meta`. `create_image_client(cfg)` selects `[images] active` (built-ins `zimage`, `openrouter`; entry points `mydive.images`; dotted path `pkg.mod:Class`). The `imagegen` agent tool lazily creates/caches clients, accepts an optional `provider` override, saves results under `images.output_dir` and can show them in the «картинка» overlay.

| Active name | Type | Config section | Notes |
|---|---|---|---|
| `zimage` | Local Z-Image-Turbo via the fast stable-diffusion.cpp `sd-server.exe` runtime from the `deps/sdcpp.zip` resource pack (default; same GGUF model files as z-image-cpp, CUDA quantized inference) or optional in-process diffusers (`backend="diffusers"`) | `[images.zimage]` | Default `model_profile = "q4_k_s"`; choices in Settings: `q3_k_s` (~6.0 GB total), `q4_k_s` (recommended ~7.4 GB), `q4_k_m` (~7.8 GB). Model files are NOT bundled in resources/installer: `zimage_models.py` downloads the chosen profile on demand from pinned Hugging Face revisions (`jayn7/Z-Image-Turbo-GGUF` diffusion model, `unsloth/Qwen3-4B-Instruct-2507-GGUF` text encoder, `Comfy-Org/Z-Image-Turbo` VAE `ae.safetensors`; `ZIMAGE_HF_REVISIONS`) into `models_dir` (default `models`, shared with Vosk/Piper/Whisper) with resumable `.part` files, size and SHA-256 verification; background download progress/readiness is shown in Settings. The stable-diffusion.cpp runtime (`sd-server.exe`, `sd-cli.exe`, `stable-diffusion.dll`, `cublas64_12.dll`, `cublasLt64_12.dll`, `cudart64_12.dll`, ~1.09 GB) is delivered as the root-level `deps/sdcpp.zip` pack in `resources-v1`, downloaded by `install_resources.ps1`/the app updater and extracted by `deps.py` to `<data_dir>/deps/_extracted/sdcpp-<key>/`; `sdcpp_runtime.find_runtime_dir` resolves the extracted pack (plus legacy bundled/dev locations, never arbitrary local z-image-cpp folders) and legacy `resources-v1` `sdcpp/*` entries are skipped. `backend = "auto"` picks `sdcpp` when its runtime is present, else `diffusers` when installed (`sdcpp`/`diffusers` force one). `server_port = 0` picks a free loopback port, `server_start_timeout_s = 180`, `generation_timeout_s = 600`, `sampling_method = "res_multistep"`, `scheduler = "simple"`, `rng = "cuda"`, `sampler_rng = "cuda"`, `threads = 0`. `action="load"`/`mode="loaded"` keeps the sd-server/model resident (`status.loaded=true`, `status.server_url/server_port/server_pid`), `action="unload"` stops the process/frees memory, `mode="one_off"` starts, generates and stops, `mode="auto"` reuses a loaded server or runs one-off. `capabilities()` reports `reference_image` (Z-Image img2img via `/sdapi/v1/img2img`, `reference_image` + `strength` 0..1) and `batch` (sequential model queue). Optional diffusers packages (`requirements-imagegen.txt`: torch/diffusers/transformers/accelerate/safetensors/gguf) are only needed for `backend="diffusers"`. Defaults: `width = height = 512`, `steps = 9`, `cfg_scale = 1.0`, `strength = 0.6`, `images.max_pixels = 262144` (max total pixels per image: 512x512). |
| `openrouter` | Cloud OpenRouter Image API | `[images.openrouter]` | `base_url` (`https://openrouter.ai/api/v1`), `model` (default `recraft/recraft-v4.1-flash-v2`; editable combo in Settings with popular presets such as `google/gemini-3-pro-image`, `openai/gpt-image-2`, `black-forest-labs/flux.2-pro`, `bytedance-seed/seedream-4.5`, `qwen/qwen-image-3`), `api_key_env = "OPENROUTER_API_KEY"` (shared with the OpenRouter LLM module; loaded from `.env`), `timeout_s = 300`. Sends `POST /images` with `model`, `prompt`, `response_format: "b64_json"`, `n: 1`, optional `size: "WxH"` when width/height are given and optional `seed`; decodes `b64_json` (or downloads URL output if returned); returns usage/generation metadata. No local model; `load_model`/`unload_model`/`download_model` are informational no-ops. |

Common `[images]` keys: `enabled = false` (master switch off by default; when `false` the `imagegen` tool is not registered/exposed to the agent, the system prompt tells the model image generation is disabled and not to try it, and it explains to the user that the feature is off and can be enabled in Settings), `active = "zimage"` (or `"openrouter"`, or `"pkg.module:Class"`), `output_dir = "artifacts/images"` (generated files saved with timestamp/seed names unless `output_path` is passed), `max_pixels = 262144` (maximum resolution budget in total pixels; default 512×512; the agent may choose any aspect ratio, requests are scaled proportionally to fit, and oversized cloud results are downscaled before saving; Settings offers 512×512, 640×640, 768×768, 1024×1024, 1536×1536, 2048×2048 equivalents).

## Wake-word modules

Interface (`mydive.wake.base`):

```python
class WakeWordDetector(ABC):
    def reset(self) -> None: ...
    def feed(self, pcm16: bytes) -> bool: ...  # True when the phrase is detected
```

| Active name | Type | Config section | Notes |
|---|---|---|---|
| `vosk` | Local streaming Vosk | `[wake.vosk]` | Default detector unless `stt.active = "tinyasr"`. `model_path` (default `models/vosk-model-small-ru-0.22`, ~46 MB fast model; selectable presets `models/vosk-model-ru-0.22` ~1.5 GB and `models/vosk-model-ru-0.42` ~1.9 GB are full models with better accuracy and fewer false wake-word triggers, needing ~2–3 GB RAM), `phrase` (`компьютер`), `aliases` (`["компьютер"]`), `sample_rate` (16000). The configured `phrase` is always matched even if `aliases` does not contain it; change it in `config.toml` or in the desktop settings dialog (applied after service restart). Phrases may contain multiple words; matching normalizes tokens, accepts one-edit variants for long words and partial prefixes. Vosk grammar is constrained to the configured phrases only when every word is in the model vocabulary; if a configured phrase contains an unknown word the recognizer stays unconstrained instead of locking onto an older supported alias. Changing the phrase in the dialog/`settings` tool replaces the old phrase in aliases when aliases were not explicitly edited, preserving custom aliases. `VoskWakeDetector.aliases` exposes normalized phrases so `VoiceAssistant._strip_wake_prefix` removes multi-word wake prefixes from transcripts. Requires optional dependency group `wake`. Download the default model with `python -m mydive download-models`, or a specific model with `python -m mydive download-models wake ru-0.22` / `ru-0.42`; the Settings dialog model dropdown shows installed/missing/downloading status with progress and a «Скачать модель» button (background resumable download to the same shared `models` folder). Existing wake-word matching implementation is unchanged; only the model choice is added. |
| `tinyasr` | Local streaming TinyASR | `[stt.tinyasr]` plus `wake.vosk.phrase`/`aliases` | `create_wake(cfg)` automatically selects this detector (no Vosk model needed or validated) when `stt.active = "tinyasr"` and no explicit provider name is passed; otherwise `wake.active` applies (default `vosk`). Reuses the active `stt.tinyasr` `model`/`language`/`threads`/`download_root` and the configured `wake.vosk.phrase`/`aliases`; the same normalized token/fuzzy/prefix matching as Vosk is applied to TinyASR streaming partial/commit/replace events and the stream resets after detection/reset. `TinyAsrWakeDetector.aliases` exposes normalized phrases for `_strip_wake_prefix`. The model/language resolution uses the active TinyASR model files already downloaded on demand. |

## Audio and voice settings

```toml
[audio]
sample_rate = 16000
input_device = ""          # device name/index (selected in Settings); empty = system default microphone (auto-follows default changes)
output_device = ""         # device index or name substring; empty = default
silence_ms = 2000          # trailing silence that ends a command
min_command_ms = 300       # minimum speech duration to accept a command
max_command_s = 60         # hard limit for one command
pre_roll_ms = 300          # audio kept before speech start
rms_threshold = 0.02       # energy VAD threshold (float32 RMS)
start_timeout_s = 3        # how long to wait for speech to start after the wake word (seconds)
clarify_timeout_s = 10     # how long ask_user waits for a spoken answer; then the task continues
clarify_silence_ms = 900   # trailing silence ending an ask_user answer
clarify_max_duration_s = 15
listening_mode = "wake_word"  # wake_word (default) | continuous_whisper (both use the single active STT model)

[audio.continuous]             # segmentation/filter used when audio.listening_mode = "continuous_whisper"
min_speech_ms = 200
pre_roll_ms = 320
speech_pad_ms = 250
vad_threshold = 0.5
vad_neg_threshold = 0.35
clarify_timeout_s = 10.0       # how long to wait for an answer to a clarifying question
filter_criterion = "..."       # editable text criterion passed to the LLM filter; empty = built-in default

[voice]
speak_replies = true       # speak final answers
language = ""              # language hint for STT (empty = auto)
speak_progress = true      # speak short progress updates while working
progress_delay_s = 5.0     # announce thinking if a task runs longer than this
progress_interval_s = 8.0  # minimum pause between automatic progress updates

[llm]
max_steps = 200               # maximum actions (LLM/tool steps) per request; allowed 1-20000
reasoning_effort = "high"     # "" | none | minimal | low | medium | high | max; "none" disables reasoning
context_window_tokens = 250000 # session budget for fill percentage and compaction
compact_at_ratio = 0.9        # idle background compaction threshold; active tasks hard-pause/compact at 95%
compact_keep_turns = 2        # recent user turns kept verbatim after compaction

[memory]
path = ".mydive/memory.md"    # persistent memory list (untracked), injected into the prompt
pages_dir = ".mydive/memory_pages"  # situational memory pages kept outside the prompt (index injected, content read on demand via the `pages` tool; any page size allowed)

[skills]
path = ".mydive/skills.md"    # auto-learned general reusable skills (untracked), injected into the prompt
auto_learn = true             # extract at most one abstract reusable skill after tool-based tasks

[tools.tool_feedback]
path = ".mydive/tool_feedback.jsonl"  # appended agent tool feedback records (JSONL)

[sync]
active = "local"              # local | folder | webdav | s3 | git | "pkg.module:Class"
on_startup = true
on_change = true
interval_minutes = 10
files = ["memory", "skills"]

[sync.local]

[sync.folder]
folder_path = ""              # e.g. "G:/My Drive/MyDive" (any cloud-synced folder or network share)

[sync.webdav]
base_url = ""                 # e.g. "https://webdav.yandex.ru"
remote_dir = "MyDive"
username = ""
password_env = "SYNC_WEBDAV_PASSWORD"
timeout_s = 30

[sync.s3]
endpoint = ""                 # e.g. "https://s3.amazonaws.com", "http://127.0.0.1:9000"
bucket = ""
prefix = "mydive"
region = "us-east-1"
access_key_env = "SYNC_S3_ACCESS_KEY"
secret_key_env = "SYNC_S3_SECRET_KEY"
session_token_env = "SYNC_S3_SESSION_TOKEN"
path_style = true
timeout_s = 30

[sync.git]
repo_url = ""
repo_dir = ".mydive/sync-repo"
remote = "origin"
branch = "main"
remote_dir = "mydive"
timeout_s = 60

[tools.screenshot]
max_width = 1600              # 0 = original, or max width px (settings offers 0/1920/1600/1280/1024/800)
jpeg_quality = 80
grid = true                   # default screen-coordinate grid with labels on all four edges
crosshair = false             # default cursor crosshair overlay (works even if cursor is hidden)
grid_step = 0                 # 0 = auto (~40-60 px on the scaled image); or fixed step in screen px
label_font_px = 12            # grid label font size on the returned image (>= 12 px)

[desktop]
pause_hotkey = "ctrl+alt+m"     # global pause/resume hotkey; empty disables it
indicator_width = 240           # indicator width in px (180-460)
indicator_opacity = 0.85        # indicator opacity level 0.25-1.0
indicator_enabled = true        # show the on-screen indicator at all
indicator_auto_hide = true      # show on state changes and smoothly fade out while waiting
notifications = true            # show tray popups, Windows toasts and background notifications; false disables them
indicator_hide_delay_ms = 1200  # delay before fading out in waiting_wake
indicator_ready_delay_ms = 1800 # hold "Готов слушать" startup notice before fading out
indicator_fade_ms = 450         # fade animation duration

[tools.webui]
port = 39300                  # localhost port for LLM-created interactive pages (fallback: free port)

[tools.browser]
headless = true              # hide MyDive's own automation browser (menu option «Скрытый браузер»)
channel = ""                  # "" auto (Chrome then Edge); or "chrome"/"msedge"
profile_dir = ".mydive/browser-profile"
timeout_ms = 30000
slow_mo_ms = 0
bridge_port = 39217          # localhost bridge for the user's Chrome extension (ports 39217-39220 tried)

[tts.openrouter]
base_url = "https://openrouter.ai/api/v1"
model = "fish-audio/s3-pro:free"  # or fish-audio/s2.1-pro-free:free | heygen/heygen-voice-1-turbo:free | custom model
voice = ""                       # ready voice ID (e.g. nadine for HeyGen); empty = default/cloning
instructions = ""                # delivery/intonation/voice design instructions
reference_audio = ""             # voice cloning: local WAV/MP3 path or https:// URL (max 15 MiB)
reference_text = ""              # optional transcript of reference_audio
reference_image = ""             # voice design/scene image: local JPEG/PNG/WebP path or https:// URL
speed = 1.0                      # 0.5-2.0 where supported (HeyGen only 1.0)
sample_rate = 44100              # PCM rate for returned raw audio
api_key_env = "OPENROUTER_API_KEY"
timeout_s = 120

[tts.piper]
voice = "ru_RU-irina-medium"
model_dir = "models/piper"
device = "cpu"
length_scale = 1.0
noise_scale = 0.667
noise_w_scale = 0.8

[images]
enabled = false                # false = turn image generation off by default (no imagegen tool; agent explains it is disabled)
active = "zimage"              # zimage | openrouter | "pkg.module:Class"
output_dir = "artifacts/images"
max_pixels = 262144            # max total pixels (512x512); other aspect ratios scaled to fit

[images.zimage]
model_profile = "q4_k_s"       # q3_k_s | q4_k_s | q4_k_m
models_dir = "models"          # downloaded on demand from Hugging Face into the shared models folder; gitignored
device = "auto"                # auto | cuda | cuda:0 | cpu
dtype = "auto"                 # auto | bfloat16 | float16 | float32
offload_to_cpu = true          # offload model parts to CPU RAM on CUDA
width = 512
height = 512
steps = 9
cfg_scale = 1.0
strength = 0.6                 # default img2img strength for reference_image (0..1)

[images.openrouter]
base_url = "https://openrouter.ai/api/v1"
model = "recraft/recraft-v4.1-flash-v2"
api_key_env = "OPENROUTER_API_KEY"
timeout_s = 300
```

Defaults: startup ready notice (`desktop.indicator_ready_delay_ms = 1800`) appears as «Готов слушать» when the assistant is ready, then fades out; indicator auto-hide applies in `waiting_wake` when unmuted, tolerates duplicate updates without resetting its hide deadline, and is suppressed while wake-word mute is active so the muted indicator stays visible with no fade-out; wake-word detection is disabled while the Windows screen is locked and automatically resumes after unlock. Lock detection combines input-desktop checks with `WTSQuerySessionInformationW(WTSSessionInfoEx)` SessionFlags and is force-rechecked before acting on a wake word; companion/text commands are exempt and still execute while locked. Wake phrase `компьютер` (aliases `["компьютер"]`; stop commands require the wake phrase + stop word, e.g. «компьютер, стоп»; a lone «стоп» is ignored), `audio.listening_mode = "wake_word"` by default (or `"continuous_whisper"`: Silero pause segmentation + the active STT provider/model + current LLM filter with editable criterion, three-way ignore/clarify/command; first version sends only the current phrase and criterion, no session context), `audio.silence_ms` is also used as the continuous listening voice-pause duration (no timer cut), `audio.input_device = ""` (system default microphone, auto-follows Windows default mic changes / newly connected default mic by reopening the input stream; Settings has a microphone selector with «Системный по умолчанию» plus all input devices and a refresh button), `audio.start_timeout_s = 3`, `audio.silence_ms = 2000`, `audio.max_command_s = 60`, `audio.clarify_timeout_s = 10`, `audio.block_ms = 50`, `llm.context_window_tokens = 250000`, `llm.compact_at_ratio = 0.9`, `automation.compact_at_ratio = 0.9`, `llm.max_steps = 200` (max 20000), `llm.reasoning_effort = "high"` (allowed `""|none|minimal|low|medium|high|max`; `none` disables reasoning), local STT model `small`, `tools.browser.headless = true` (own automation browser hidden by default; toggle in tray/indicator menu «Скрытый браузер»), `desktop.notifications = true` (tray/Windows toast/background notifications; false disables them), `tools.browser.bridge_port = 39217` for the user's Chrome extension. `audio.start_timeout_s` is the wait for speech *after* the wake word, `audio.silence_ms` is the pause that ends a recorded command, `audio.max_command_s` caps one command. The LLM client forwards `reasoning_effort` to the Chat Completions API (`off`/`disabled` normalize to `none`); empty value uses the model/provider default. In the desktop settings dialog, enumerable options are dropdowns with valid values instead of free-form text fields. Image generation defaults: `images.enabled = false` (off by default; enable in Settings or with `images.enabled=true`), `images.active = "zimage"`, `images.output_dir = "artifacts/images"`, `images.max_pixels = 262144` (512×512 budget), `images.zimage.model_profile = "q4_k_s"`, `models_dir = "models"`, `backend = "auto"`, `server_port = 0`, `server_start_timeout_s = 180`, `generation_timeout_s = 600`, `sampling_method = "res_multistep"`, `scheduler = "simple"`, `rng = "cuda"`, `sampler_rng = "cuda"`, `threads = 0`, `device = "auto"`, `dtype = "auto"`, `offload_to_cpu = true`, `width = height = 512`, `steps = 9`, `strength = 0.6`, `images.openrouter.model = "recraft/recraft-v4.1-flash-v2"` (Recraft V4.1 Flash V2; OpenRouter client is capability-aware: when the model does not support `size`/`seed`, width/height are mapped to the nearest `aspect_ratio` value and unsupported fields are omitted). Experimental OpenRouter TTS defaults live in `[tts.openrouter]` (`model = "fish-audio/s3-pro:free"`, `sample_rate = 44100`, `speed = 1.0`, empty voice/instructions/reference fields, `api_key_env = "OPENROUTER_API_KEY"`); the active TTS provider stays `macvox` unless the user selects `openrouter` in Settings or via `tts.active`. Stage 13 defaults: `sync.active = "local"` (no external sync), `sync.on_startup = true`, `sync.on_change = true`, `sync.interval_minutes = 10`, `sync.files = ["memory", "skills"]`, empty folder/webdav/s3/git connection fields, `tools.webui.port = 39300`; tool defaults: `[tools.shell] shell = "powershell"` (`cmd` selectable), `encoding = "utf-8"`, `log_dir = ".mydive/shell"`, `timeout_s = 60`, `max_output_chars = 6000`; `[tools.view_image] max_width = 1600`, `max_height = 1600`, `jpeg_quality = 85` (direct model image viewing: Pillow + ImageMagick fallback, no screenshots); memory/skills entries have stable ids and near-duplicate skills are skipped; `SkillStore.validate`/`is_low_value_skill` rejects junk, obvious/common-sense and overly narrow (sub-type/task-specific) skills, including auto-learning, so skills store only non-obvious action-saving methods generalized to the reusable tool/process/block family; skills can carry a short purpose-descriptive name stored as `[Name] content` (validated by `validate_skill_name`, rendered bold before the method); memory pages have no minimum size limit (tiny pages allowed); `[tools.tool_feedback] path = ".mydive/tool_feedback.jsonl"` stores appended tool-feedback records; overlay state is saved to `.mydive/overlays.json`, child-session metadata to `.mydive/child_sessions.json`, web pages to `.mydive/webui/`.

## MCP (Model Context Protocol) servers

Servers are stored in `.mydive/mcp_servers.json` (`[mcp] path`, untracked) and managed by `MCPManager` (`mydive.mcp`). Supported transports: `stdio` (`command`, `args`, `env`, `cwd`) and `http` (streamable HTTP `url`, `headers`). Config keys:

```toml
[mcp]
path = ".mydive/mcp_servers.json"  # configured MCP servers (JSON, untracked)
timeout_s = 60                     # default MCP request timeout, seconds
startup_timeout_s = 30             # initialize/startup timeout, seconds
trust_ttl_hours = 24               # re-check trust after this many hours
trust_timeout_s = 8                # timeout per trusted-source request
max_output_chars = 12000           # cap MCP tool/resource output returned to the model
```

Mandatory trust check before install/connect (trusted sources: official MCP registry, npm/PyPI package registries, GitHub repository metadata and OSV vulnerabilities; transport checks require HTTPS for remote HTTP, allow loopback HTTP with a warning and reject URL credentials/shell inline scripts). Verdicts: `verified`, `caution`, `unverified`, `blocked` (blocked refuses installation/connection). Every add/update/remove/connect action also requires explicit user confirmation (voice/text/child confirmation flow or Settings dialog), enforced by `MCPManager`. Environment/header values may reference `${VAR}`/`%VAR%` (expanded at connect time; `.env` values are loaded by `Config`).

## Extending with new modules

1. Create a class implementing the category's base class (e.g. `LLMClient`, `TTSClient`, `STTClient`, `ImageClient`, `WakeWordDetector`, `SyncClient`).
2. Make it loadable in one of two ways:
   - add it to the built-in registry in `src/mydive/<category>/__init__.py`, or
   - ship/install a Python package exposing an entry point in the group `mydive.llm`, `mydive.stt`, `mydive.tts`, `mydive.images`, `mydive.wake` or `mydive.sync`, or
   - set `active = "my_pkg.my_module:MyClass"` in `config.toml`; the factory imports the class directly.
3. Add a matching `[<category>.<name>]` section with its options. Modules receive an options dict (`base_url`, `model`, keys, etc.) and resolve secrets from environment variables through `api_key_env`.
4. Document the new module in the table above.

## Desktop settings persistence and voice changes

Runtime wake-word mute from the indicator's left circle or the tray/indicator menu «Мьют (не слушать)» is session-only (not stored in `config.toml`/`QSettings`): it disables wake-word/microphone listening while active, cancels any fade and keeps the indicator visible with no auto-hide while `desktop.indicator_auto_hide` is on, and resumes listening/auto-hide when toggled off. It is preserved across settings reloads/service restarts within the run, and companion/text commands continue to execute while muted.

Both the desktop settings dialog and the agent's `settings` tool save choices into `config.toml` with `tomlkit` (comments preserved). API keys entered in the dialog are written only to the local git-ignored `.env` and applied to the running process; empty key fields never erase existing secrets. The wake phrase, aliases, listening mode (`audio.listening_mode`; the single active STT provider/model is used for wake word, commands and continuous listening), continuous filter criterion/timeouts (`audio.continuous.filter_criterion`, `audio.continuous.clarify_timeout_s`), `audio.start_timeout_s` (wait for speech after the wake word), `audio.silence_ms` (pause that ends the command), TTS voice/provider, context limits and related options are editable in the dialog and via the `settings` tool. Tool-driven changes trigger an automatic runtime reload (providers + wake detector rebuilt, session history and memory preserved); the current reply is completed with the old components. See `docs/DESKTOP.md` and `docs/TOOLS.md`.

## Provider resolution order

1. Built-in registry (`BUILTINS` dictionary in each category's `__init__.py`).
2. Python entry points in the category's group (if any).
3. Dotted path `"module:ClassName"` (class is instantiated with the options dict).
