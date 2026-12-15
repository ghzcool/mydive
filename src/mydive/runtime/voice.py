"""Voice assistant runtime: wake word -> command recording -> STT -> agent -> TTS."""

from __future__ import annotations

import sys
import threading
from typing import Any

from ..app import build_agent
from ..audio.capture import Microphone
from ..audio.player import AudioPlayer
from ..audio.vad import Endpointer
from ..audio.wav import pcm16_to_float32
from ..config import Config
from ..llm.base import ToolCall
from ..stt import create_stt
from ..tools.base import ToolResult
from ..tts import create_tts
from ..wake import create_wake

ERROR_SPEECH = "Не получилось выполнить команду."


class VoiceAssistant:
    """Single-microphone voice loop with injectable components (for tests)."""

    def __init__(
        self,
        *,
        mic: Any,
        wake: Any,
        stt: Any,
        tts: Any,
        player: Any,
        agent: Any,
        audio_options: dict[str, Any] | None = None,
        speak_replies: bool = True,
        language: str | None = None,
    ):
        self.mic = mic
        self.wake = wake
        self.stt = stt
        self.tts = tts
        self.player = player
        self.agent = agent
        self.audio_options = dict(audio_options or {})
        self.speak_replies = bool(speak_replies)
        self.language = language or None
        self.sample_rate = int(self.audio_options.get("sample_rate", 16000))
        self._speak_lock = threading.Lock()

    def _speak(self, text: str) -> None:
        try:
            wav = self.tts.synthesize(text)
            with self._speak_lock:
                self.player.play_wav_bytes(wav)
        except Exception as exc:  # noqa: BLE001
            print(f"[voice] TTS error: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)

    def notify(self, text: str) -> None:
        """Speak/write an asynchronous notification (e.g. background OpenCode job finished)."""
        print(f"[notification] {text}", flush=True)
        if self.speak_replies:
            self._speak(text)

    def _make_endpointer(self) -> Endpointer:
        opts = self.audio_options
        return Endpointer(
            sample_rate=self.sample_rate,
            rms_threshold=float(opts.get("rms_threshold", 0.02)),
            silence_ms=int(opts.get("silence_ms", 1200)),
            min_speech_ms=int(opts.get("min_command_ms", 300)),
            max_duration_s=float(opts.get("max_command_s", 20)),
            pre_roll_ms=int(opts.get("pre_roll_ms", 300)),
            start_timeout_s=float(opts.get("start_timeout_s", 6)),
        )

    def run_once(self) -> bool:
        """Wait for the wake word, process one command. Returns True if processed."""
        print("[voice] listening for wake word...", flush=True)
        self.mic.start()
        endpointer = self._make_endpointer()
        try:
            self.wake.reset()
            while True:
                chunk = self.mic.read_chunk()
                if self.wake.feed(chunk):
                    break
            print("[voice] wake word detected; listening for command...", flush=True)
            while not endpointer.finished:
                chunk = self.mic.read_chunk()
                endpointer.feed(pcm16_to_float32(chunk))
        finally:
            self.mic.stop()

        if endpointer.state == "timeout":
            print("[voice] no speech detected.", flush=True)
            return False
        clip = endpointer.clip()
        if clip is None:
            print("[voice] command too short or silent.", flush=True)
            return False

        text = self.stt.transcribe(clip, language=self.language).strip()
        if not text:
            print("[voice] speech was not recognized.", flush=True)
            return False
        print(f"you> {text}", flush=True)

        try:
            answer = self.agent.run(text)
        except Exception as exc:  # noqa: BLE001 - keep the voice loop alive
            print(f"[voice] agent error: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
            answer = ERROR_SPEECH
        if answer:
            print(f"mydive> {answer}", flush=True)
            if self.speak_replies:
                self._speak(answer)
        return True

    def run_forever(self) -> None:
        while True:
            try:
                self.run_once()
            except KeyboardInterrupt:
                raise
            except Exception as exc:  # noqa: BLE001 - recover from transient audio errors
                print(f"[voice] loop error: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)


def build_voice_assistant(cfg: Config) -> VoiceAssistant:
    def on_tool_call(call: ToolCall) -> None:
        print(f"  [tool] {call.name} {repr(call.arguments)[:160]}", file=sys.stderr, flush=True)

    def on_tool_result(call: ToolCall, result: ToolResult) -> None:
        tag = "error" if result.is_error else "ok"
        print(f"  [{tag}] {result.text.replace(chr(10), ' | ')[:200]}", file=sys.stderr, flush=True)

    audio_options = cfg.section("audio")
    holder: dict[str, VoiceAssistant] = {}

    def notify(text: str) -> None:
        assistant = holder.get("assistant")
        if assistant is not None:
            assistant.notify(text)

    agent = build_agent(
        cfg,
        confirm=None,
        on_tool_call=on_tool_call,
        on_tool_result=on_tool_result,
        notify=notify,
    )
    assistant = VoiceAssistant(
        mic=Microphone(audio_options),
        wake=create_wake(cfg),
        stt=create_stt(cfg),
        tts=create_tts(cfg),
        player=AudioPlayer(audio_options),
        agent=agent,
        audio_options=audio_options,
        speak_replies=bool(cfg.get("voice.speak_replies", True)),
        language=str(cfg.get("voice.language", "") or "") or None,
    )
    holder["assistant"] = assistant
    return assistant


def run_voice(cfg: Config) -> int:
    assistant = build_voice_assistant(cfg)
    print(
        "MyDive voice assistant is running. Say the wake word and a command. Press Ctrl+C to stop.",
        flush=True,
    )
    try:
        assistant.run_forever()
    except KeyboardInterrupt:
        print("\n[voice] stopped.", flush=True)
        return 0
    return 0
