# Ambient Whisper MVP (standalone)

`scripts/ambient_whisper_mvp.py` is the standalone prototype of the continuous
Whisper pipeline. The same pipeline is now integrated into the app
(`audio.listening_mode = "continuous_whisper"`, see `docs/DESKTOP.md` and
`docs/MODULES.md`); the script remains useful for manual experiments.

```text
microphone 16 kHz -> Silero VAD per 32 ms frame -> voice-pause segmenter
    -> faster-whisper small on CPU (int8) -> local text LLM gate
    -> print command that would be sent to MyDive
```

The standalone script itself is not imported by the app; the integrated mode
lives in `mydive.audio.continuous` / `mydive.runtime.continuous`.

## Audio segmentation: pause-based, not timer-based

- Silero VAD v6 comes from the `faster_whisper` package asset (CPU ONNX).
- Speech starts when the VAD probability reaches `--threshold` (default 0.5);
  hysteresis uses `--neg-threshold` (default 0.35).
- A speech segment ends only after audio stays silent for at least `--pause-ms`
  (default 700 ms). There is no random/max timer cut: long uninterrupted speech
  stays in one segment until a real voice pause occurs.
- Pre-roll (`--pre-roll-ms`, default 320 ms) preserves the beginning of words;
  `--speech-pad-ms` (default 250 ms) keeps a short tail; clips with less than
  `--min-speech-ms` (default 200 ms) of voiced frames are discarded.

## Speech-to-text

- `faster-whisper` `small`, CPU, `int8` by default (`--whisper-model`,
  `--whisper-device`, `--whisper-compute-type` are configurable).
- Russian language by default (`--language ru`), beam size 5, no Whisper VAD
  filter (the Silero pause segmenter already did the segmentation), and
  `condition_on_previous_text=False` to avoid cross-utterance hallucination.
- Model cache is `models/whisper` (the repo already has
  `faster-whisper-small`; `--whisper-model large-v3-turbo` is also possible).

## Text LLM gate

- The transcript is sent by default to OpenCode Go
  `https://opencode.ai/inference/go/openai/v1` with model
  `deepseek-v4.1-flash`. The API key is read from `OPENCODE_API_KEY` in the
  environment or the untracked repo `.env` file (never printed or stored in the
  script); `--llm-api-key-env` selects another env variable, `--llm-url`
  overrides the endpoint and `--llm-reasoning none` disables extra reasoning by
  default for fast classification.
- Optional local mode `--llm-local` starts `llama-server` with
  `Qwen3-4B-Instruct-2507-Q4_K_S.gguf` on `127.0.0.1:8098` instead (found in
  repo `models/` or `%LOCALAPPDATA%\MyDive\models`) with a Windows kill-on-close
  Job Object and stale-server cleanup.
- The LLM returns JSON `{is_command, command, confidence, reason}`. It accepts
  explicit addressing (`Компьютер`, `MyDive`, `Ассистент`) or clear
  digital/informational commands, and rejects human-to-human chat, household
  requests, TV/video speech, fragments and doubts.
- Commands with confidence >= `--min-confidence` (default 0.80) are printed as
  `>>> В MyDive: ...`; ignored utterances show the transcript and reason unless
  `--hide-ignored` is set.
- `llama-server` runs under a Windows kill-on-close Job Object and a stale
  Qwen3-4B server on the chosen port is stopped automatically on startup (local
  mode only; default cloud mode does not touch the GPU).

## Usage

```powershell
# Continuous microphone listening (Ctrl+C to stop)
uv run python scripts\ambient_whisper_mvp.py

# WAV files, no microphone
uv run python scripts\ambient_whisper_mvp.py --wav sample.wav

# Device/time-limited run, custom pause threshold, hide ignored fragments
uv run python scripts\ambient_whisper_mvp.py --list-devices
uv run python scripts\ambient_whisper_mvp.py --device 1 --seconds 30 --pause-ms 800
uv run python scripts\ambient_whisper_mvp.py --hide-ignored

# Use optional local Qwen3-4B llama-server instead of OpenCode Go
uv run python scripts\ambient_whisper_mvp.py --llm-local

# Use another OpenAI-compatible endpoint/key env
uv run python scripts\ambient_whisper_mvp.py --llm-url https://example/v1 --llm-model-name model --llm-api-key-env SOME_KEY
```

Model/VRAM options (local mode): `--llm-model PATH`, `--llm-port`,
`--llm-ctx-size`, `--llm-gpu-layers`, `--llm-fit-target MB`,
`--llama-server PATH`.

## Verification

- Live microphone playback test recognized `поставь таймер на 10 минут` and
  `какая сегодня погода`, ignored `передай мне соль, пожалуйста`; STT on CPU
  took ~1.2 s and the text LLM ~1-2 s per utterance. With OpenCode Go
  `deepseek-v4.1-flash` all 9 WAV test phrases were classified correctly
  (4 commands / 5 ignored) with no GPU server process running.
- Pause segmentation test: 1 s gaps split utterances, short 0.3 s gaps did not
  produce separate commands.
- Unit tests in `tests/test_ambient_whisper_mvp.py` cover JSON parsing/command
  sanitizing, pause splitting, short-pause merging, no timer cut and flush
  behavior without microphone, GPU or downloaded models.

## Limits

- Recognition quality follows the selected Whisper model; `small` is fast on CPU
  but can still confuse acoustically similar Russian words on poor/far-field
  audio. Use `--whisper-model large-v3-turbo` (or medium) if CPU speed allows.
- No speaker diarization, echo cancellation against MyDive TTS, or multi-turn
  context yet; the LLM sees one transcript at a time.
- The default LLM is the cloud OpenCode Go API configured from the user's
  subscription; transcripts leave the machine then. Use `--llm-local` for the
  local Qwen3-4B gate. There is no speaker diarization, echo cancellation against
  MyDive TTS, or multi-turn context yet; the LLM sees one transcript at a time.
