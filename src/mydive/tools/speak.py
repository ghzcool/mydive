"""Agent tool for speaking a line with on-the-fly voice/style/cloning options."""

from __future__ import annotations

import io
import json
import os
import threading
import wave
from datetime import datetime
from pathlib import Path
from typing import Any

from ..speech import get_speech_coordinator
from .base import Tool, ToolResult


def _bool_arg(value: Any, default: bool = True) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    low = str(value).strip().lower()
    if low in {"1", "true", "yes", "on", "да", "вкл"}:
        return True
    if low in {"0", "false", "no", "off", "нет", "выкл"}:
        return False
    return bool(value)


class SpeakTool(Tool):
    name = "speak"
    description = (
        "Speak text aloud immediately using a TTS provider with optional per-call voice, intonation/"
        "style, voice cloning or voice design. Use this to voice several characters with different "
        "voices or to answer with a specific intonation instead of the default voice. "
        "Active TTS provider comes from Settings; `provider` can override it (e.g. 'openrouter'). "
        "OpenRouter TTS supports models 'fish-audio/s3-pro:free', 'fish-audio/s2.1-pro-free:free', "
        "'heygen/heygen-voice-1-turbo:free' (or any other OpenRouter speech model via `model`). "
        "Ready voices: pass `voice` (e.g. HeyGen voices nadine, tabitha, bram, gareth, noelle, "
        "meredith, sabrina, lucian, weston, vincent). "
        "Voice cloning: pass `reference_audio` (local WAV/MP3 path or public URL) and optionally "
        "`reference_text` (its transcript); OpenRouter sends the sample statelessly with the request. "
        "Voice design / intonation: pass `instructions` (free-text delivery or voice description, e.g. "
        "'speak warmly and slowly like an old storyteller'; Fish Audio prepends delivery directions) "
        "and/or `reference_image` (local JPEG/PNG/WebP path or URL for voice design or scene "
        "conditioning on models that accept image references, e.g. Seed Audio voice design or HeyGen "
        "scene image together with reference_audio). Fish Audio also understands bracketed directions "
        "inside text like '[whispering] ...'; HeyGen uses tags like '[sad]', '[whispers]', '[laughs]' "
        "and does not support `instructions`/speed control. "
        "Multi-character dialogue: on Fish Audio models pass `turns` as a list of objects "
        "{text, voice?, instructions?} to synthesize several speakers in one audio stream (do not mix "
        "turns with reference_audio). "
        "`speed` 0.5–2.0 where supported (not HeyGen), `model` overrides the model for this call. "
        "Audio plays immediately unless play=false; pass output_path to also save the WAV. "
        "For an intermediate line during a long task while it keeps running, use `announce` (non-blocking) "
        "or set background=true so playback runs in a background thread without delaying task execution. "
        "If speak delivers your entire reply to the user, finish with an empty final answer so the "
        "default voice does not repeat it. Playback is coordinated globally: only one speech plays at a time, "
        "duplicate text that is already speaking/recently spoken is skipped, and action='status' returns JSON "
        "with is_speaking (actual audio playing), current_text, queue_length, remaining_s/remaining_ms, "
        "elapsed_s, phase and recently_spoken. Use action='status' before starting critical narration; "
        "if another speech is active and wait=false, playback is skipped instead of overlapping."
    )
    parameters = {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": ["speak", "status", "stop"],
                "description": "Operation: speak (default), status (current/queued speech state), or stop (stop tool playback).",
            },
            "wait": {
                "type": "boolean",
                "description": "When another speech is active, wait for it to finish instead of skipping (default false).",
            },
            "text": {
                "type": "string",
                "description": "Text to speak aloud (omit when using turns).",
            },
            "turns": {
                "type": "array",
                "description": "Multi-speaker dialogue turns for models supporting list input (e.g. Fish Audio).",
                "items": {
                    "type": "object",
                    "properties": {
                        "text": {"type": "string"},
                        "voice": {"type": "string"},
                        "instructions": {"type": "string"},
                    },
                    "required": ["text"],
                },
            },
            "voice": {
                "type": "string",
                "description": "Ready voice ID or provider voice for this call (empty = configured default).",
            },
            "instructions": {
                "type": "string",
                "description": "Delivery / intonation / voice design instructions (supported by some models).",
            },
            "model": {
                "type": "string",
                "description": "Optional TTS model override for this call (OpenRouter model slug).",
            },
            "reference_audio": {
                "type": "string",
                "description": "Voice-cloning reference: local WAV/MP3 path or public URL (max 15 MiB).",
            },
            "reference_text": {
                "type": "string",
                "description": "Transcript of reference_audio (optional, helpful for cloning).",
            },
            "reference_image": {
                "type": "string",
                "description": "Voice-design / scene image: local JPEG/PNG/WebP path or public URL.",
            },
            "speed": {
                "type": "number",
                "description": "Playback speed multiplier (0.5–2.0 where the model supports it).",
            },
            "provider": {
                "type": "string",
                "description": "Optional TTS provider override (e.g. 'openrouter'); default is active TTS provider from Settings.",
            },
            "play": {
                "type": "boolean",
                "description": "Play the synthesized audio immediately (default true).",
            },
            "background": {
                "type": "boolean",
                "description": "Play asynchronously in a background thread without blocking the current task (default false; useful for intermediate lines).",
            },
            "output_path": {
                "type": "string",
                "description": "Optional WAV file path or directory to also save the synthesized audio.",
            },
        },
    }

    def __init__(self, options: dict[str, Any] | None = None):
        super().__init__(options)
        self._cfg = self.options.get("_cfg")
        self._tts_factory = self.options.get("_tts_factory")
        self._player_factory = self.options.get("_player_factory")
        self._root = Path(str(self.options.get("_root", getattr(self._cfg, "root", ".")))).expanduser()
        self._clients: dict[str, Any] = {}
        self._player: Any = None

    def _active_provider(self) -> str:
        if self._cfg is not None:
            return str(self._cfg.get("tts.active", "macvox") or "macvox")
        return "macvox"

    def _get_client(self, provider: str | None = None) -> tuple[str, Any]:
        name = str(provider or self._active_provider()).strip() or self._active_provider()
        cached = self._clients.get(name)
        if cached is not None:
            return name, cached
        if callable(self._tts_factory):
            client = self._tts_factory(name)
        else:
            if self._cfg is None:
                raise RuntimeError("speak tool is not configured with a Config object")
            from ..tts import create_tts

            client = create_tts(self._cfg, name)
        self._clients[name] = client
        return name, client

    def _get_player(self) -> Any:
        if self._player is not None:
            return self._player
        if callable(self._player_factory):
            self._player = self._player_factory()
            return self._player
        if self._cfg is None:
            return None
        from ..audio.player import AudioPlayer

        self._player = AudioPlayer(self._cfg.section("audio"))
        return self._player

    def _save_wav(self, wav: bytes, provider: str, output_path: str | None) -> Path:
        requested = str(output_path or "").strip().strip('"')
        if requested:
            path = Path(requested).expanduser()
            if not path.is_absolute():
                path = self._root / path
            if path.is_dir() or not path.suffix:
                path.mkdir(parents=True, exist_ok=True)
                target = path / f"speech-{provider}-{datetime.now().strftime('%Y%m%d-%H%M%S')}.wav"
                counter = 2
                while target.exists():
                    target = path / f"speech-{provider}-{datetime.now().strftime('%Y%m%d-%H%M%S')}-{counter}.wav"
                    counter += 1
                path = target
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
        else:
            out_dir = self._root / "artifacts" / "audio"
            out_dir.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            path = out_dir / f"speech-{provider}-{stamp}.wav"
            counter = 2
            while path.exists():
                path = out_dir / f"speech-{provider}-{stamp}-{counter}.wav"
                counter += 1
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_bytes(wav)
        os.replace(tmp, path)
        return path

    @staticmethod
    def _duration_s(wav: bytes) -> float:
        try:
            with wave.open(io.BytesIO(wav), "rb") as w:
                rate = w.getframerate() or 1
                return w.getnframes() / float(rate)
        except Exception:  # noqa: BLE001
            return 0.0

    def run(self, text: str = "", turns: Any = None, **kwargs: Any) -> ToolResult:
        action = str(kwargs.get("action") or "speak").strip().lower()
        coordinator = get_speech_coordinator()
        if action in {"status", "state"}:
            return ToolResult(text=json.dumps(coordinator.status(), ensure_ascii=False, indent=2))
        if action in {"stop", "cancel"}:
            player = self._player
            if player is not None:
                try:
                    stop = getattr(player, "stop", None)
                    if callable(stop):
                        stop()
                except Exception:  # noqa: BLE001
                    pass
            return ToolResult(text=json.dumps({"stopped_tool_player": True, **coordinator.status()}, ensure_ascii=False, indent=2))
        if action not in {"speak", "say", "play"}:
            raise ValueError(f"Unsupported speak action: {action}")
        if turns is not None and not isinstance(turns, list):
            raise ValueError("turns must be a list of {text, voice?, instructions?} objects")
        if turns and text and str(text).strip():
            raise ValueError("provide either text or turns, not both")
        if not turns and not str(text or "").strip():
            raise ValueError("text or turns is required for speak")
        spoken_text = (
            " ".join(str(t.get("text", "")).strip() for t in turns if isinstance(t, dict) and str(t.get("text", "")).strip())
            if turns
            else str(text or "").strip()
        )
        provider_arg = kwargs.get("provider")
        name, client = self._get_client(str(provider_arg) if provider_arg else None)
        options: dict[str, Any] = {}
        if turns:
            options["turns"] = turns
        for key in (
            "voice",
            "instructions",
            "model",
            "reference_audio",
            "reference_text",
            "reference_image",
        ):
            value = kwargs.get(key)
            if value is not None and str(value).strip() != "":
                options[key] = value
        if kwargs.get("speed") not in (None, ""):
            options["speed"] = float(kwargs["speed"])
        wav = client.synthesize_with_options(str(text or "").strip() if text else "", **options)
        if not wav:
            raise RuntimeError("TTS provider returned empty audio")
        duration = round(self._duration_s(wav), 2)
        play = _bool_arg(kwargs.get("play"), True)
        played = False
        playback_error = ""
        background = _bool_arg(kwargs.get("background"), False)
        wait_for_slot = _bool_arg(kwargs.get("wait"), False)
        background_error: list[str] = []
        speech_note = ""
        if play:
            lease, reason = coordinator.acquire(
                spoken_text,
                owner="speak_tool",
                wait=wait_for_slot,
                playing=True,
                duration_s=duration,
            )
            if lease is None:
                status = coordinator.status()
                current = status.get("current_text") or "(none)"
                speech_note = (
                    f"Speech playback skipped: {reason} "
                    f"(active_speech={'yes' if status.get('speaking') else 'no'}, "
                    f"current={current!r}, queue={status.get('queue', 0)})."
                )
            else:
                try:
                    player = self._get_player()
                    if player is None:
                        raise RuntimeError("no audio player available")
                    begin = getattr(player, "begin", None)
                    if callable(begin):
                        begin()

                    def _play_audio() -> None:
                        completed = False
                        try:
                            player.play_wav_bytes(wav)
                            completed = True
                        except Exception as exc:  # noqa: BLE001
                            background_error.append(f"{type(exc).__name__}: {exc}")
                        finally:
                            coordinator.release(lease, completed=completed)

                    if background:
                        threading.Thread(target=_play_audio, daemon=True, name="mydive-speak-tool").start()
                    else:
                        _play_audio()
                    played = True
                except Exception as exc:  # noqa: BLE001 - playback failure should not hide synthesis info
                    coordinator.release(lease, completed=False)
                    playback_error = f"{type(exc).__name__}: {exc}"
        saved: Path | None = None
        output_path = kwargs.get("output_path")
        if output_path or not play:
            saved = self._save_wav(wav, name, output_path if output_path else None)
        lines = [
            f"Spoke {len(wav)} bytes of WAV audio ({duration}s) via TTS provider '{name}'."
        ]
        model = getattr(client, "model", "")
        if model:
            lines.append(f"Model: {model}")
        if options.get("voice"):
            lines.append(f"Voice: {options['voice']}")
        if options.get("instructions"):
            lines.append(f"Instructions: {options['instructions']}")
        if options.get("reference_audio"):
            lines.append("Voice cloning: reference audio attached" + (" with transcript" if options.get("reference_text") else ""))
        if options.get("reference_image"):
            lines.append("Voice design/scene image attached")
        if options.get("speed") is not None:
            lines.append(f"Speed: {options['speed']}")
        if turns:
            lines.append(f"Turns: {len([t for t in turns if isinstance(t, dict) and str(t.get('text', '')).strip()])}")
        if speech_note:
            lines.append(speech_note)
        else:
            lines.append((("Started playback in background." if background else "Played aloud.") if played else ("Playback skipped." if not play else f"Playback failed ({playback_error}).")))
        if background and played:
            status = coordinator.status()
            lines.append(
                f"Speech state: speaking={'yes' if status.get('speaking') else 'no'}, "
                f"current={status.get('current_text', '')!r}, queue={status.get('queue', 0)}"
            )
        if background_error:
            lines.append(f"Background playback error: {background_error[-1]}")
        if saved is not None:
            lines.append(f"Saved: {saved}")
        return ToolResult(text="\n".join(lines))

    def close(self) -> None:
        player = self._player
        self._player = None
        if player is not None:
            try:
                stop = getattr(player, "stop", None)
                if callable(stop):
                    stop()
            except Exception:  # noqa: BLE001
                pass
        clients = list(self._clients.values())
        self._clients.clear()
        for client in clients:
            try:
                close = getattr(client, "close", None)
                if callable(close):
                    close()
            except Exception:  # noqa: BLE001
                pass

    def cancel(self) -> None:
        player = self._player
        if player is not None:
            try:
                stop = getattr(player, "stop", None)
                if callable(stop):
                    stop()
            except Exception:  # noqa: BLE001
                pass
