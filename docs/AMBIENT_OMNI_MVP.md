# Ambient Omni MVP (standalone)

> This was the first experiment. For Russian speech use
> `scripts/ambient_whisper_mvp.py` (`docs/AMBIENT_WHISPER_MVP.md`): the
> Qwen2.5-Omni-3B model is English-centric and misrecognizes Russian words.

`scripts/ambient_omni_mvp.py` is a standalone experimental prototype for always-on
ambient command detection with a local audio-capable multimodal model. It is not
wired into the MyDive runtime, installer or `--selfcheck`; it only prints the
commands that would be forwarded to MyDive.

## Model and runtime

- Model: `Qwen2.5-Omni-3B` (`Q4_K_M` language model + `Q8_0` multimodal projector)
  from `ggml-org/Qwen2.5-Omni-3B-GGUF` (~2.1 GB + ~1.5 GB, downloaded on first
  run into `models/qwen2.5-omni-3b`, which is git-ignored).
- Runtime: a recent `llama.cpp` build with `libmtmd` audio support, launched as
  a local `llama-server` on `127.0.0.1:8099` (found via `--llama-server`,
  `LLAMA_SERVER`, `PATH`, or `%USERPROFILE%\Applications\llama-*`). No PyTorch
  is required; the model fits an 8 GB CUDA GPU with a 4096-token context.
- The script starts `llama-server` hidden, waits for `/health`, sends short WAV
  utterances as `input_audio` parts to `/v1/chat/completions` with a JSON schema
  response format, and stops the server it started on exit. On Windows the child
  server is attached to a kill-on-close Job Object, so closing/killing the Python
  script abruptly also terminates `llama-server`; on startup the script also
  detects and stops a leftover `Qwen2.5-Omni` server on the chosen port.
- VRAM controls: `--ctx-size` (default 4096), `--gpu-layers` (default `auto`),
  `--fit-target MB` (reserve free VRAM for other apps) and `--mmproj-cpu`
  (keep the audio projector on CPU, ~1.5 GB less VRAM).

## Audio pipeline

1. `sounddevice.InputStream` captures 16 kHz mono float32 blocks (40 ms).
2. `EnergySegmenter` uses an adaptive RMS threshold, 400 ms pre-roll, 300 ms
   minimum speech, 700 ms trailing silence and a 12 s maximum segment.
3. Each completed utterance is queued to a worker thread so capture continues
   while the model classifies the previous segment.
4. `Qwen2.5-Omni-3B` returns JSON with `is_command`, `command`, `transcript`,
   `confidence` and `reason`. The prompt tells it to accept direct commands and
   requests addressed to MyDive (including explicit digital/informational
   commands) and to ignore conversations between people, TV/video/music speech,
   household requests to other people, fragments and noise.
5. Commands with confidence >= `--min-confidence` (default `0.80`) are printed
   as `>>> В MyDive: ...`; other segments are shown as ignored unless
   `--hide-ignored` is set. `sanitize_command` strips the `Компьютер`/`MyDive`
   address prefix and falls back to the transcript if the model leaks prompt text
   into the `command` field.

## Usage

```powershell
# Always-on microphone mode (Ctrl+C to stop)
uv run python scripts\ambient_omni_mvp.py

# Test on WAV files without a microphone
uv run python scripts\ambient_omni_mvp.py --wav sample.wav

# Pick a microphone / limit a test run / hide ignored fragments
uv run python scripts\ambient_omni_mvp.py --list-devices
uv run python scripts\ambient_omni_mvp.py --device 1 --seconds 20 --hide-ignored

# Use an explicitly installed llama.cpp server binary or already running server
uv run python scripts\ambient_omni_mvp.py --llama-server C:\path\to\llama-server.exe
uv run python scripts\ambient_omni_mvp.py --model-ready --wav sample.wav
```

All audio stays local: it is sent only to the loopback `llama-server`; the
script does not write audio files or transcripts to disk. `logs/omni-server.log`
is git-ignored and holds the `llama-server` log.

## Known MVP limits

- The model hears MyDive's own TTS through the microphone (there is no echo
  suppression or shared audio state yet).
- The energy VAD is simple; continuous background speech (TV/radio) still
  produces segments, but the audio model filters them and each filtered segment
  costs ~1-2 s of local GPU time.
- Only the current utterance is classified; there is no multi-turn context or
  speaker identification yet.
- Unit tests (`tests/test_ambient_omni_mvp.py`) cover JSON parsing, command
  sanitizing, WAV encoding and VAD segmentation without a microphone/GPU/model.
