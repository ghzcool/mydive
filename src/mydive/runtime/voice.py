"""Voice assistant runtime: wake word -> command recording -> STT -> agent -> TTS."""

from __future__ import annotations

import queue
import re
import sys
import threading
import time
import uuid
from typing import Any, Callable

import numpy as np

from ..agent import TaskCancelled, is_silent_child_report_answer
from ..app import build_agent
from ..audio.capture import Microphone
from ..audio.continuous import PauseSegmenter, SpeechSegment
from ..audio.player import AudioPlayer
from ..audio.vad import Endpointer
from ..audio.wav import AudioClip, pcm16_to_float32
from ..config import Config
from ..desktop.screen_lock import is_screen_locked
from ..llm.base import ToolCall
from ..speech import get_speech_coordinator, speech_texts_restatement, wav_duration_s
from ..stt import create_stt
from ..stt.local_whisper import LocalWhisperSTT
from ..tools.base import ToolResult
from ..tts import create_tts
from ..wake import create_wake
from .continuous import ContinuousCommandFilter, DEFAULT_CONTINUOUS_FILTER_CRITERION

ERROR_SPEECH = "Не получилось выполнить команду."
PARENT_EVENT_MARK = "\x00parent-event\x00"
TEXT_COMMAND_MARK = "\x00text-command\x00"

PROGRESS_PHRASES = {
    "screenshot": "Смотрю на экран.",
    "browser": "Работаю в браузере.",
    "opencode": "Запускаю OpenCode.",
    "shell": "Выполняю команду в терминале.",
    "mouse": "Управляю мышью.",
    "keyboard": "Печатаю.",
    "input_queue": "Выполняю действия мышью и клавиатурой.",
    "windows": "Переключаю окна.",
    "system": "Настраиваю систему.",
    "automations": "Работаю с автоматизациями.",
    "settings": "Меняю настройки.",
    "memory": "Запоминаю.",
    "skills": "Запоминаю навык.",
    "imagegen": "Генерирую изображение.",
    "imagemagick": "Обрабатываю изображение.",
    "ffmpeg": "Обрабатываю медиа.",
    "overlay": "Показываю на экране.",
    "speak": "Говорю.",
}


def detect_emergency_command(text: str) -> str | None:
    """Detect deterministic emergency voice commands and their situational paraphrases."""
    value = " ".join(str(text or "").lower().replace("ё", "е").split())
    if not value:
        return None

    def has(*phrases: str) -> bool:
        return any(phrase in value for phrase in phrases)

    frozen_words = ("завис", "не отвечает", "заблокировал", "тормозит")
    if has(
        "аварийная перезагрузка",
        "аварийную перезагрузку",
        "аварийно перезагрузи",
        "аварийно перезагрузить",
        "экстренная перезагрузка",
        "экстренно перезагрузи",
    ) or (any(w in value for w in frozen_words) and has("перезагруз", "перезапусти", "перезапустить")):
        return "restart"
    if has(
        "аварийное выключение",
        "аварийное отключение",
        "аварийно выключи",
        "аварийно выключить",
        "аварийное завершение",
        "аварийно заверши",
        "экстренное выключение",
        "экстренно выключи",
    ) or (
        any(w in value for w in frozen_words)
        and has("выключи программу", "выключи приложение", "выключи ее", "заверши программу", "закрой программу")
    ):
        return "shutdown"
    if has(
        "аварийная остановка",
        "аварийную остановку",
        "аварийный стоп",
        "аварийно останови",
        "аварийно остановить",
        "аварийно стоп",
        "экстренная остановка",
        "экстренно останови",
        "останови все активные задачи",
        "останови все задачи",
        "останови все процессы",
        "останови все активные процессы",
        "стоп все задачи",
    ):
        return "stop_all"
    if any(w in value for w in frozen_words) and has("останови все", "останови всё", "останови все процессы", "прекрати все"):
        return "stop_all"
    if ("завис" in value or "не отвечает" in value) and has("останови", "стоп", "прекрати"):
        return "stop_all"
    return None


def is_status_question(text: str) -> bool:
    """Detect short spoken questions asking what the assistant is doing right now."""
    value = " ".join(str(text or "").lower().replace("ё", "е").split())
    if not value:
        return False
    phrases = (
        "что ты делаешь",
        "что делаешь",
        "что ты сейчас делаешь",
        "чем занимаешься",
        "чем занят",
        "чем занята",
        "что сейчас происходит",
        "что происходит",
        "как продвигается",
        "как процесс",
        "как дела",
        "как успехи",
        "что там",
        "ты работаешь",
        "долго еще",
        "сколько осталось",
        "что ты там делаешь",
    )
    if any(phrase in value for phrase in phrases):
        return True
    stripped = value.strip(" ?!.,")
    return stripped in {"что делаешь", "что ты делаешь", "чем занимаешься", "как дела", "как процесс"}


def split_speech_chunks(
    text: str,
    *,
    first_max_chars: int = 90,
    max_chars: int = 220,
) -> list[str]:
    """Split a spoken reply into chunks so TTS can start speaking early.

    The first chunk is kept short (up to ``first_max_chars``) when possible so
    the first part starts playing quickly; subsequent chunks are up to
    ``max_chars``. Splits prefer sentence boundaries, then clauses/words.
    """
    normalized = " ".join(str(text or "").split())
    if not normalized:
        return []
    first_limit = max(20, int(first_max_chars))
    limit = max(first_limit, int(max_chars))
    if len(normalized) <= first_limit:
        return [normalized]

    sentences = [
        part.strip()
        for part in re.split(r"(?<=[.!?…])\s+", normalized)
        if part.strip()
    ] or [normalized]

    def split_words(segment: str, max_len: int) -> list[str]:
        pieces: list[str] = []
        current = ""
        for word in segment.split():
            if not current:
                current = word
            elif len(current) + 1 + len(word) <= max_len:
                current += " " + word
            else:
                pieces.append(current)
                current = word
        if current:
            pieces.append(current)
        return pieces

    def split_clauses(segment: str, max_len: int) -> list[str]:
        clauses = [
            part.strip()
            for part in re.split(r"(?<=[,;:])\s+", segment)
            if part.strip()
        ] or [segment]
        pieces: list[str] = []
        current = ""
        for clause in clauses:
            parts = [clause] if len(clause) <= max_len else split_words(clause, max_len)
            for part in parts:
                if not current:
                    current = part
                elif len(current) + 1 + len(part) <= max_len:
                    current += " " + part
                else:
                    pieces.append(current)
                    current = part
        if current:
            pieces.append(current)
        return pieces

    first_sentence = sentences[0]
    rest_sentences = sentences[1:]
    if len(first_sentence) <= first_limit:
        first_piece = first_sentence
        following: list[str] = []
    else:
        clauses = [
            part.strip()
            for part in re.split(r"(?<=[,;:])\s+", first_sentence)
            if part.strip()
        ]
        if len(clauses) >= 2 and 15 <= len(clauses[0]) <= first_limit:
            first_piece = clauses[0]
            remainder = " ".join(clauses[1:]).strip()
            following = split_clauses(remainder, limit) if remainder else []
        else:
            words = first_sentence.split()
            current_words: list[str] = []
            while words and len(" ".join(current_words + [words[0]])) <= first_limit:
                current_words.append(words.pop(0))
            if not current_words:
                first_piece = first_sentence[:first_limit].strip()
                remainder = first_sentence[first_limit:].strip()
            else:
                first_piece = " ".join(current_words)
                remainder = " ".join(words).strip()
            following = split_clauses(remainder, limit) if remainder else []
    for sentence in rest_sentences:
        following.extend(split_clauses(sentence, limit))

    packed: list[str] = []
    for piece in following:
        piece = piece.strip()
        if not piece:
            continue
        if packed and len(packed[-1]) + 1 + len(piece) <= limit:
            packed[-1] += " " + piece
        else:
            packed.append(piece)
    if not packed:
        return [first_piece]
    return [first_piece, *packed]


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
        notifications_enabled: bool = True,
        language: str | None = None,
        on_state: Callable[[str, str], None] | None = None,
        on_transcript: Callable[[str], None] | None = None,
        on_answer: Callable[[str], None] | None = None,
        on_notification: Callable[[str], None] | None = None,
        should_continue: Callable[[], bool] | None = None,
        on_context: Callable[[dict[str, Any]], None] | None = None,
        on_compaction: Callable[[str], None] | None = None,
        on_progress: Callable[[dict[str, Any]], None] | None = None,
        on_wait_progress: Callable[[float | None], None] | None = None,
        on_ready: Callable[[], None] | None = None,
        is_locked: Callable[[], bool] | None = None,
        screen_lock_check_interval_s: float = 0.2,
        agent_interrupt_monitor: bool = False,
        speak_progress: bool = False,
        progress_delay_s: float = 5.0,
        progress_interval_s: float = 8.0,
        chunked_speech: bool = True,
        chunk_first_max_chars: int = 90,
        chunk_max_chars: int = 220,
        emergency_callback: Callable[[str], None] | None = None,
        on_speech_event: Callable[[dict[str, Any]], None] | None = None,
        on_mic_level: Callable[[float | None], None] | None = None,
        continuous_mode: bool = False,
        continuous_stt: Any | None = None,
        continuous_filter: Any | None = None,
        continuous_segmenter: Any | None = None,
        continuous_options: dict[str, Any] | None = None,
    ):
        self.mic = mic
        self.wake = wake
        self.stt = stt
        self.tts = tts
        self.player = player
        self.agent = agent
        self.audio_options = dict(audio_options or {})
        self.continuous_mode = bool(continuous_mode)
        self.continuous_stt = continuous_stt
        self.continuous_filter = continuous_filter
        self.continuous_segmenter = continuous_segmenter
        self.continuous_options = dict(continuous_options or {})
        if "pause_ms" not in self.continuous_options:
            self.continuous_options["pause_ms"] = int(
                self.audio_options.get("silence_ms", 2000) or 2000
            )
        self.continuous_clarify_timeout_s = max(
            1.0, float(self.continuous_options.get("clarify_timeout_s", 10.0) or 10.0)
        )
        self.speak_replies = bool(speak_replies)
        self.notifications_enabled = bool(notifications_enabled)
        self.language = language or None
        self.on_state = on_state
        self.on_transcript = on_transcript
        self.on_answer = on_answer
        self.on_notification = on_notification
        self.should_continue = should_continue
        self.on_context = on_context
        self.on_compaction = on_compaction
        self.on_progress = on_progress
        self.on_wait_progress = on_wait_progress
        self.on_ready = on_ready
        self._ready_emitted = False
        self.is_locked = is_locked
        self.screen_lock_check_interval_s = max(0.0, float(screen_lock_check_interval_s))
        self._lock_state = False
        self._lock_checked_at = 0.0
        self._muted = threading.Event()
        self.agent_interrupt_monitor = bool(agent_interrupt_monitor)
        self.speak_progress = bool(speak_progress)
        self.progress_delay_s = float(progress_delay_s)
        self.progress_interval_s = float(progress_interval_s)
        self.chunked_speech = bool(chunked_speech)
        self.chunk_first_max_chars = max(20, int(chunk_first_max_chars))
        self.chunk_max_chars = max(self.chunk_first_max_chars, int(chunk_max_chars))
        self._parent_events: list[str] = []
        self._parent_events_lock = threading.Lock()
        self._parent_answer_history: dict[tuple[str, str], list[str]] = {}
        self._parent_history_lock = threading.Lock()
        self._text_commands: list[str] = []
        self._text_commands_lock = threading.Lock()
        self.emergency_callback = emergency_callback
        self.on_speech_event = on_speech_event
        self.on_mic_level = on_mic_level
        self._pending_state: tuple[str, str] | None = None
        self._current_tool_name = ""
        self._last_activity_message = ""
        self._state_name = "idle"
        self._voice_input_lock = threading.Lock()
        self._voice_input_depth = 0
        self._voice_input_event = threading.Event()
        self._last_mic_activity_at = 0.0
        self._rms_threshold = float(self.audio_options.get("rms_threshold", 0.02))
        self._voice_activity_quiet_s = max(
            0.0, float(self.audio_options.get("voice_activity_quiet_s", 0.45))
        )
        self._parent_event_quiet_s = max(
            0.0, float(self.audio_options.get("parent_event_quiet_s", self._voice_activity_quiet_s))
        )
        self.reload_requested = False
        self.sample_rate = int(self.audio_options.get("sample_rate", 16000))
        self._speak_lock = threading.Lock()
        self._mic_lock = threading.RLock()
        self._stt_lock = threading.Lock()
        self._stop_task_event = threading.Event()
        self._mic_open = False
        self._interrupt_monitor: dict[str, Any] | None = None
        self._user_interaction_active = threading.Event()
        self._last_progress_speech_at = 0.0
        self._last_progress_phrase = ""

    def _open_mic(self) -> None:
        """Open the input stream once and keep it open across phases (avoids PortAudio open/close races)."""
        with self._mic_lock:
            if not self._mic_open:
                self.mic.start()
                self._mic_open = True

    def _close_mic(self) -> None:
        with self._mic_lock:
            if not self._mic_open:
                return
            self._mic_open = False
            try:
                self.mic.stop()
            except Exception:  # noqa: BLE001
                pass

    def _flush_mic(self) -> None:
        with self._mic_lock:
            flush = getattr(self.mic, "flush", None)
            if callable(flush):
                try:
                    flush()
                except Exception:  # noqa: BLE001
                    pass

    def _read_chunk(self) -> bytes:
        """Read one microphone block, reopening the stream if PortAudio reports a read error."""
        last_exc: Exception | None = None
        for attempt in range(3):
            try:
                with self._mic_lock:
                    if not self._mic_open:
                        self._open_mic()
                    changed = getattr(self.mic, "default_input_changed", None)
                    if callable(changed):
                        try:
                            switched = bool(changed())
                        except Exception:  # noqa: BLE001
                            switched = False
                        if switched:
                            print(
                                "[voice] system default microphone changed; reopening input stream",
                                flush=True,
                            )
                            self._close_mic()
                            self._open_mic()
                            self._flush_mic()
                            try:
                                self.wake.reset()
                            except Exception:  # noqa: BLE001
                                pass
                    chunk = self.mic.read_chunk()
                    self._note_mic_chunk(chunk)
                    return chunk
            except Exception as exc:  # noqa: BLE001 - recover from stale/broken input streams
                last_exc = exc
                print(
                    f"[voice] microphone read error (attempt {attempt + 1}/3): {type(exc).__name__}: {exc}",
                    file=sys.stderr,
                    flush=True,
                )
                self._close_mic()
                if not self._continue():
                    break
                time.sleep(0.1 * (attempt + 1))
                try:
                    self._open_mic()
                except Exception as open_exc:  # noqa: BLE001
                    last_exc = open_exc
                    print(
                        f"[voice] microphone reopen error: {type(open_exc).__name__}: {open_exc}",
                        file=sys.stderr,
                        flush=True,
                    )
        if last_exc is not None:
            raise last_exc
        raise RuntimeError("microphone unavailable")

    def _stt_transcribe(self, clip: Any) -> str:
        with self._stt_lock:
            return self.stt.transcribe(clip, language=self.language).strip()

    def transcribe_remote_audio(self, wav_bytes: bytes) -> str:
        """Transcribe a WAV command uploaded by the paired phone using the active STT."""
        clip = AudioClip.from_wav_bytes(wav_bytes)
        if clip.duration_s <= 0:
            return ""
        if clip.duration_s > 60.0:
            raise ValueError("remote audio is too long")
        text = self._stt_transcribe(clip)
        return self._strip_wake_prefix(text) or str(text or "").strip()

    # --- callbacks ------------------------------------------------------
    def _emit_state_now(self, state: str, detail: str = "") -> None:
        self._state_name = str(state or "")
        if state != "listening":
            self._report_wait(None)
        if self.on_state is not None:
            try:
                self.on_state(state, detail)
            except Exception:  # noqa: BLE001 - UI callbacks must not break audio
                pass

    def _set_state(self, state: str, detail: str = "") -> None:
        target = str(state or "")
        detail_text = str(detail or "")
        with self._voice_input_lock:
            if self._voice_input_depth > 0:
                # While the user is recording/answering, keep the indicator in
                # "listening" and defer any other state until input ends.
                if target != "listening":
                    self._pending_state = (target, detail_text)
                    return
                self._pending_state = None
        self._emit_state_now(target, detail_text)

    def _emit_mic_level(self, level: float | None) -> None:
        callback = self.on_mic_level
        if callback is None:
            return
        try:
            callback(level)
        except Exception:  # noqa: BLE001 - meter callbacks must not break audio
            pass

    def _report_wait(self, progress: float | None) -> None:
        if self.on_wait_progress is None:
            return
        try:
            self.on_wait_progress(progress)
        except Exception:  # noqa: BLE001 - UI callbacks must not break audio
            pass

    def _continue(self) -> bool:
        if self.should_continue is None:
            return True
        try:
            return bool(self.should_continue())
        except Exception:  # noqa: BLE001
            return True

    def enqueue_parent_event(self, text: str) -> None:
        """Queue a child-session report for the parent session without interrupting it."""
        message = str(text or "").strip()
        if not message:
            return
        with self._parent_events_lock:
            self._parent_events.append(message)

    def enqueue_text_command(self, text: str) -> None:
        """Queue a typed user command (works even when the microphone is unavailable)."""
        message = str(text or "").strip()
        if not message:
            return
        with self._text_commands_lock:
            self._text_commands.append(message)

    def text_command_count(self) -> int:
        with self._text_commands_lock:
            return len(self._text_commands)

    def _take_text_command(self) -> str | None:
        with self._text_commands_lock:
            if not self._text_commands:
                return None
            return self._text_commands.pop(0)

    def _has_parent_events(self) -> bool:
        with self._parent_events_lock:
            return bool(self._parent_events)

    def parent_event_count(self) -> int:
        with self._parent_events_lock:
            return len(self._parent_events)

    def _take_parent_event(self) -> str | None:
        """Pop one queued child-session report so each completion gets its own parent turn."""
        with self._parent_events_lock:
            if not self._parent_events:
                return None
            return self._parent_events.pop(0)

    def _take_parent_events(self) -> str | None:
        return self._take_parent_event()

    @staticmethod
    def _is_child_status_event(text: str) -> bool:
        head = str(text or "").lstrip()
        return head.startswith("[Child session report]") or head.startswith("[Child session message]")

    @staticmethod
    def _is_final_child_report(text: str) -> bool:
        return str(text or "").lstrip().startswith("[Child session report]")

    @staticmethod
    def _parent_event_key(text: str) -> tuple[str, str] | None:
        raw = str(text or "")
        session_match = re.search(r"(?m)^Session:.*?\(([^()]+)\)", raw)
        if not session_match:
            return None
        session_id = " ".join(session_match.group(1).split()).strip().lower()
        task_match = re.search(
            r"(?ms)^Task:\s*(.*?)\n(?:Status|From child|The child sent|Decide whether)",
            raw,
        )
        if task_match:
            task = task_match.group(1)
        else:
            line_match = re.search(r"(?m)^Task:\s*(.+)$", raw)
            task = line_match.group(1) if line_match else ""
        task_key = " ".join(str(task).split()).strip()
        if len(task_key) > 400:
            task_key = task_key[:400]
        return session_id, task_key

    def _prior_parent_answers(self, text: str) -> list[str]:
        if not self._is_child_status_event(text):
            return []
        key = self._parent_event_key(text)
        if key is None:
            return []
        with self._parent_history_lock:
            return list(self._parent_answer_history.get(key, []))

    def _remember_parent_answer(self, event_text: str, answer: str) -> None:
        message = str(answer or "").strip()
        if not message or not self._is_child_status_event(event_text):
            return
        key = self._parent_event_key(event_text)
        if key is None:
            return
        with self._parent_history_lock:
            entries = self._parent_answer_history.setdefault(key, [])
            entries.append(message)
            del entries[:-6]
            if len(self._parent_answer_history) > 200:
                oldest = next(iter(self._parent_answer_history))
                if oldest != key:
                    self._parent_answer_history.pop(oldest, None)

    def _parent_answer_is_duplicate(self, event_text: str, answer: str) -> bool:
        if not self._is_final_child_report(event_text):
            return False
        return any(
            speech_texts_restatement(answer, prior)
            for prior in self._prior_parent_answers(event_text)
        )

    def _parent_event_for_agent(self, text: str) -> str:
        if not self._is_final_child_report(text):
            return text
        prior = self._prior_parent_answers(text)
        if not prior:
            return text
        previous = " ".join(prior[-1].split())[:400]
        return (
            text.rstrip()
            + "\n\n[Parent note: you already told the user about this child task earlier: "
            + f'"{previous}". If this final report only confirms or rephrases that earlier '
            + "update, call `silent` or finish with an empty answer instead of repeating it in "
            + "different words.]"
        )

    def _speech_chunks(self, text: str) -> list[str]:
        normalized = " ".join(str(text or "").split())
        if not normalized:
            return []
        if not self.chunked_speech:
            return [normalized]
        return split_speech_chunks(
            normalized,
            first_max_chars=self.chunk_first_max_chars,
            max_chars=self.chunk_max_chars,
        )

    def _start_synthesis_worker(
        self,
        chunks: list[str],
        cancel_event: threading.Event,
        *,
        log_errors: bool = True,
    ) -> tuple["queue.Queue[Any]", threading.Thread]:
        """Synthesize chunks in order, queueing at most one ready chunk ahead of playback."""
        result_queue: "queue.Queue[Any]" = queue.Queue(maxsize=1)

        def put_item(item: Any) -> bool:
            while not cancel_event.is_set():
                try:
                    result_queue.put(item, timeout=0.05)
                    return True
                except queue.Full:
                    continue
            return False

        def worker() -> None:
            try:
                for chunk in chunks:
                    if cancel_event.is_set():
                        break
                    try:
                        wav = self.tts.synthesize(chunk)
                    except Exception as exc:  # noqa: BLE001
                        if log_errors:
                            print(
                                f"[voice] TTS error: {type(exc).__name__}: {exc}",
                                file=sys.stderr,
                                flush=True,
                            )
                        continue
                    if cancel_event.is_set() or not wav:
                        continue
                    if not put_item(wav):
                        break
            finally:
                put_item(None)

        thread = threading.Thread(target=worker, daemon=True, name="mydive-tts-synth")
        thread.start()
        return result_queue, thread

    def _speak(
        self,
        text: str,
        cancel_event: threading.Event | None = None,
        *,
        owner: str = "voice",
        recent_window_s: float | None = None,
    ) -> bool:
        chunks = self._speech_chunks(text)
        if not chunks:
            return False
        coordinator = get_speech_coordinator()
        lease, reason = coordinator.acquire(
            text,
            owner=owner,
            cancel_event=cancel_event,
            recent_window_s=recent_window_s,
        )
        if lease is None:
            print(f"[speech] skipped ({reason}) owner={owner}: {str(text)[:100]}", flush=True)
            return False
        completed = False
        utterance_id = uuid.uuid4().hex[:16]
        chunk_count = len(chunks)
        self._emit_speech_event(
            "start",
            utterance_id=utterance_id,
            owner=owner,
            text=text,
            chunk_count=chunk_count,
        )
        try:
            if len(chunks) == 1:
                try:
                    with self._speak_lock:
                        wav = self.tts.synthesize(chunks[0])
                        if cancel_event is not None and cancel_event.is_set():
                            return False
                        begin = getattr(self.player, "begin", None)
                        if callable(begin):
                            begin()
                        self._emit_speech_event(
                            "chunk",
                            utterance_id=utterance_id,
                            owner=owner,
                            text=text,
                            chunk_index=0,
                            chunk_count=1,
                            wav=wav,
                        )
                        coordinator.mark_playing(lease, duration_s=wav_duration_s(wav))
                        self.player.play_wav_bytes(wav)
                    completed = not (cancel_event is not None and cancel_event.is_set())
                    return completed
                except Exception as exc:  # noqa: BLE001
                    print(f"[voice] TTS error: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
                    return False
            synth_cancel = threading.Event()
            result_queue, synth_thread = self._start_synthesis_worker(chunks, synth_cancel)
            chunk_index = 0
            try:
                with self._speak_lock:
                    begin = getattr(self.player, "begin", None)
                    if callable(begin):
                        begin()
                    while True:
                        if cancel_event is not None and cancel_event.is_set():
                            break
                        try:
                            item = result_queue.get(timeout=0.05)
                        except queue.Empty:
                            if not synth_thread.is_alive():
                                break
                            continue
                        if item is None:
                            break
                        if cancel_event is not None and cancel_event.is_set():
                            break
                        self._emit_speech_event(
                            "chunk",
                            utterance_id=utterance_id,
                            owner=owner,
                            text=text,
                            chunk_index=chunk_index,
                            chunk_count=chunk_count,
                            wav=item,
                        )
                        chunk_index += 1
                        # play_wav_bytes blocks until this chunk has finished playing,
                        # so the next chunk never overlaps the current one.
                        coordinator.mark_playing(lease, duration_s=wav_duration_s(item))
                        self.player.play_wav_bytes(item)
                completed = not (cancel_event is not None and cancel_event.is_set())
                return completed
            except Exception as exc:  # noqa: BLE001
                print(f"[voice] TTS error: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
                return False
            finally:
                synth_cancel.set()
                if synth_thread.is_alive():
                    synth_thread.join(timeout=0.2)
        finally:
            self._emit_speech_event("end", utterance_id=utterance_id, owner=owner, text=text)
            coordinator.release(lease, completed=completed)

    def _handle_emergency_command(self, action: str) -> None:
        op = str(action or "").strip().lower()
        print(f"[voice] emergency command: {op}", flush=True)
        if op == "stop_all":
            self._stop_task_event.clear()
            self._stop_playback()
            if callable(self.emergency_callback):
                try:
                    self.emergency_callback("stop_all")
                except Exception:  # noqa: BLE001
                    pass
            if self.speak_replies:
                self._speak("Останавливаю все активные задачи.")
            return
        if op in {"shutdown", "restart"}:
            self._stop_playback()
            if self.speak_replies:
                self._speak("Выключаю программу." if op == "shutdown" else "Перезагружаю программу.")
            if callable(self.emergency_callback):
                try:
                    self.emergency_callback(op)
                except Exception:  # noqa: BLE001
                    pass
            return

    # --- spoken progress updates ---------------------------------------
    def _speak_progress_async(self, text: str, *, force: bool = False) -> None:
        message = " ".join(str(text or "").split()).strip()
        if not message or not self.speak_replies:
            return
        if self._user_interaction_active.is_set():
            return
        now = time.monotonic()
        if not force and self.progress_interval_s > 0 and (now - self._last_progress_speech_at) < self.progress_interval_s:
            return
        self._last_progress_speech_at = now

        def worker() -> None:
            try:
                if (
                    self._continue()
                    and not self._user_interaction_active.is_set()
                    and not self._stop_task_event.is_set()
                    and self._wait_for_voice_input_idle()
                ):
                    self._speak(message, cancel_event=self._stop_task_event)
            except Exception as exc:  # noqa: BLE001
                print(f"[voice] progress speech error: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)

        threading.Thread(target=worker, daemon=True, name="mydive-progress-speech").start()

    def announce(self, text: str) -> None:
        """Speak a status message requested by the agent (announce tool)."""
        message = " ".join(str(text or "").split()).strip()
        if not message:
            return
        self._last_activity_message = message
        print(f"[announce] {message}", flush=True)
        if self.speak_replies and self._continue():
            self._speak_progress_async(message, force=True)

    def announce_tool_progress(self, tool_name: str) -> None:
        """Automatic short spoken updates for meaningful tool steps (throttled)."""
        tool_key = str(tool_name or "").strip().lower()
        self._current_tool_name = tool_key
        phrase = PROGRESS_PHRASES.get(tool_key)
        if phrase:
            self._last_activity_message = phrase
        if not self.speak_progress or not self.speak_replies:
            return
        if not phrase:
            return
        if phrase == self._last_progress_phrase:
            return
        now = time.monotonic()
        if self.progress_interval_s > 0 and (now - self._last_progress_speech_at) < self.progress_interval_s:
            return
        self._last_progress_phrase = phrase
        self._speak_progress_async(phrase)

    def _status_answer_text(self, agent: Any = None) -> str:
        """Short spoken status for 'what are you doing?' while a task is running."""
        if self._last_activity_message:
            return self._last_activity_message
        tool = ""
        if agent is not None:
            tool = str(getattr(agent, "current_tool_name", "") or "").strip().lower()
        if not tool:
            tool = self._current_tool_name
        if tool:
            phrase = PROGRESS_PHRASES.get(tool)
            if phrase:
                return "Сейчас " + phrase[0].lower() + phrase[1:]
            return f"Сейчас выполняю шаг: {tool}."
        state = self._state_name
        if state in {"thinking"}:
            return "Я думаю над задачей."
        if state in {"acting"}:
            return "Я выполняю задачу."
        if state == "speaking":
            return "Я отвечаю."
        return "Я на связи и жду команду."

    def _answer_status_question(self, agent: Any = None) -> str:
        answer = self._status_answer_text(agent)
        print(f"[voice] status question -> {answer}", flush=True)
        if self.speak_replies and self._continue():
            self._speak_progress_async(answer, force=True)
        return answer

    def request_cancel(self) -> None:
        """Cancel the current task/answer (called by the indicator stop button)."""
        self._stop_task_event.set()
        self._stop_playback()
        agent = getattr(self, "agent", None)
        if agent is not None and hasattr(agent, "request_cancel"):
            try:
                agent.request_cancel()
            except Exception:  # noqa: BLE001
                pass

    def is_muted(self) -> bool:
        return self._muted.is_set()

    def set_muted(self, muted: bool) -> None:
        """Temporarily disable wake-word/microphone input (companion/text commands keep working)."""
        value = bool(muted)
        previous = self._muted.is_set()
        if value:
            self._muted.set()
        else:
            self._muted.clear()
        if value == previous:
            return
        print(
            "[voice] muted; ignoring wake word until unmuted."
            if value
            else "[voice] unmuted; listening resumed.",
            flush=True,
        )
        try:
            self.wake.reset()
        except Exception:  # noqa: BLE001
            pass

    def toggle_muted(self) -> bool:
        self.set_muted(not self.is_muted())
        return self.is_muted()

    def close(self) -> None:
        """Release tool resources and stop any playback."""
        try:
            agent = getattr(self, "agent", None)
            if agent is not None and hasattr(agent, "close"):
                agent.close()
        except Exception:  # noqa: BLE001
            pass
        try:
            wake = getattr(self, "wake", None)
            if wake is not None and hasattr(wake, "close"):
                wake.close()
        except Exception:  # noqa: BLE001
            pass
        try:
            stt = getattr(self, "stt", None)
            if stt is not None and hasattr(stt, "close"):
                stt.close()
        except Exception:  # noqa: BLE001
            pass
        if getattr(self, "continuous_stt", None) is not self.stt:
            try:
                continuous_stt = getattr(self, "continuous_stt", None)
                if continuous_stt is not None and hasattr(continuous_stt, "close"):
                    continuous_stt.close()
            except Exception:  # noqa: BLE001
                pass
        try:
            stop = getattr(self.player, "stop", None)
            if callable(stop):
                stop()
        except Exception:  # noqa: BLE001
            pass
        self._close_mic()

    def _is_screen_locked(self, force: bool = False) -> bool:
        """Return cached Windows lock state; on lock/unlock transitions reset the wake recognizer."""
        checker = self.is_locked
        if checker is None:
            return False
        now = time.monotonic()
        if not force and (now - self._lock_checked_at) < self.screen_lock_check_interval_s:
            return self._lock_state
        self._lock_checked_at = now
        try:
            locked = bool(checker())
        except Exception:  # noqa: BLE001 - lock detection must never break audio
            locked = False
        if locked != self._lock_state:
            self._lock_state = locked
            print(
                "[voice] screen locked; ignoring wake word until unlocked."
                if locked
                else "[voice] screen unlocked; listening resumed.",
                flush=True,
            )
            try:
                self.wake.reset()
            except Exception:  # noqa: BLE001
                pass
        return locked

    def _emit_ready_once(self) -> None:
        if self._ready_emitted:
            return
        self._ready_emitted = True
        if self.on_ready is not None:
            try:
                self.on_ready()
            except Exception:  # noqa: BLE001 - UI callbacks must not break audio
                pass

    def notify(self, text: str) -> None:
        """Speak/write an asynchronous notification (e.g. background OpenCode job finished)."""
        print(f"[notification] {text}", flush=True)
        if not self.notifications_enabled:
            return
        if self.on_notification is not None:
            try:
                self.on_notification(text)
            except Exception:  # noqa: BLE001
                pass
        if self.speak_replies and self._wait_for_voice_input_idle():
            self._speak(text)

    def speak_when_idle(self, text: str, *, force: bool = False) -> bool:
        """Speak background/automation text only after active user voice input is finished."""
        message = " ".join(str(text or "").split()).strip()
        if not message:
            return False
        if not force and not self.speak_replies:
            return False
        if not self._continue():
            return False
        if not self._wait_for_voice_input_idle():
            return False
        return self._speak(message, cancel_event=self._stop_task_event)

    def _make_endpointer(self) -> Endpointer:
        opts = self.audio_options
        return Endpointer(
            sample_rate=self.sample_rate,
            rms_threshold=float(opts.get("rms_threshold", 0.02)),
            silence_ms=int(opts.get("silence_ms", 2000)),
            min_speech_ms=int(opts.get("min_command_ms", 300)),
            max_duration_s=float(opts.get("max_command_s", 20)),
            pre_roll_ms=int(opts.get("pre_roll_ms", 300)),
            start_timeout_s=float(opts.get("start_timeout_s", 6)),
        )

    def _suspend_interrupt_monitor(self) -> dict[str, Any] | None:
        monitor = self._interrupt_monitor
        if not monitor:
            return None
        monitor["suspend"].set()
        self._mic_lock.acquire()
        return monitor

    def _resume_interrupt_monitor(self, monitor: dict[str, Any] | None) -> None:
        if monitor is None:
            return
        try:
            self.wake.reset()
        finally:
            self._mic_lock.release()
            monitor["suspend"].clear()

    def _listen_endpointer(self, endpointer: Endpointer) -> Any:
        """Read the microphone until the endpointer finishes, reporting waiting progress."""
        self._open_mic()
        self._flush_mic()
        self._begin_voice_input()
        try:
            try:
                while not endpointer.finished:
                    if (
                        not self._continue()
                        or self._stop_task_event.is_set()
                        or self.is_muted()
                        or self._is_screen_locked()
                    ):
                        return None
                    self._report_wait(endpointer.wait_progress)
                    chunk = self._read_chunk()
                    endpointer.feed(pcm16_to_float32(chunk))
                    self._report_wait(endpointer.wait_progress)
            finally:
                self._report_wait(None)
            return endpointer.clip() if not self._stop_task_event.is_set() else None
        finally:
            self._end_voice_input()

    def confirm(self, reason: str) -> bool:
        """Ask the user to confirm a dangerous action by voice (or console if speech is off)."""
        question = f"Опасное действие: {reason}. Подтверди: скажи да или нет."
        print(f"[confirm] {reason}", flush=True)
        if not self._continue():
            return False
        self._user_interaction_active.set()
        monitor = self._suspend_interrupt_monitor()
        try:
            self._set_state("speaking")
            if self.speak_replies:
                self._speak(question, cancel_event=self._stop_task_event, recent_window_s=0)
            else:
                print(question, flush=True)
            if not self._continue() or self._stop_task_event.is_set():
                return False

            opts = self.audio_options
            endpointer = Endpointer(
                sample_rate=self.sample_rate,
                rms_threshold=float(opts.get("rms_threshold", 0.02)),
                silence_ms=int(opts.get("confirm_silence_ms", 800)),
                min_speech_ms=150,
                max_duration_s=float(opts.get("confirm_max_duration_s", 6.0)),
                pre_roll_ms=200,
                start_timeout_s=float(opts.get("confirm_start_timeout_s", 6.0)),
            )
            self._set_state("listening")
            clip = self._listen_endpointer(endpointer)
            if clip is None:
                print("[confirm] no answer; action cancelled.", flush=True)
                self._set_state("thinking")
                return False
            try:
                answer = self._stt_transcribe(clip).lower()
            except Exception as exc:  # noqa: BLE001
                print(f"[confirm] recognition error: {type(exc).__name__}: {exc}", flush=True)
                self._set_state("thinking")
                return False
            print(f"[confirm] answer: {answer!r}", flush=True)
            self._set_state("thinking")
            words = set(re.findall(r"\w+", answer, flags=re.UNICODE))
            yes = {"да", "yes", "подтверждаю", "разрешаю", "ага", "конечно", "давай", "ок", "okay", "ok", "выполняй", "подтвердить"}
            no = {"нет", "no", "отмена", "отмени", "не", "нельзя", "стоп", "cancel"}
            return bool(words & yes) and not bool(words & no)
        finally:
            self._report_wait(None)
            self._resume_interrupt_monitor(monitor)
            self._user_interaction_active.clear()

    def ask_user(self, question: str) -> str:
        """Speak a clarifying question, wait for a spoken answer and return '' on timeout/no answer."""
        text = " ".join(str(question or "").split()).strip()
        if not text:
            return ""
        print(f"[ask] {text}", flush=True)
        if not self._continue():
            return ""
        self._user_interaction_active.set()
        monitor = self._suspend_interrupt_monitor()
        try:
            self._set_state("speaking")
            if self.speak_replies:
                self._speak(text, cancel_event=self._stop_task_event, recent_window_s=0)
            else:
                print(text, flush=True)
            if not self._continue() or self._stop_task_event.is_set():
                return ""
            opts = self.audio_options
            endpointer = Endpointer(
                sample_rate=self.sample_rate,
                rms_threshold=float(opts.get("rms_threshold", 0.02)),
                silence_ms=int(opts.get("clarify_silence_ms", 900)),
                min_speech_ms=150,
                max_duration_s=float(opts.get("clarify_max_duration_s", 15.0)),
                pre_roll_ms=250,
                start_timeout_s=float(opts.get("clarify_timeout_s", 10.0)),
            )
            self._set_state("listening")
            clip = self._listen_endpointer(endpointer)
            self._set_state("thinking")
            if clip is None:
                print("[ask] no answer; continuing without waiting.", flush=True)
                return ""
            try:
                answer = self._stt_transcribe(clip)
            except Exception as exc:  # noqa: BLE001
                print(f"[ask] recognition error: {type(exc).__name__}: {exc}", flush=True)
                return ""
            print(f"[ask] answer: {answer!r}", flush=True)
            stripped = self._strip_wake_prefix(answer)
            if stripped != answer and self._is_stop_command(stripped):
                print("[ask] wake word + stop command received; cancelling current task.", flush=True)
                self.request_cancel()
                return ""
            return answer
        finally:
            self._report_wait(None)
            self._resume_interrupt_monitor(monitor)
            self._user_interaction_active.clear()

    # --- barge-in helpers ----------------------------------------------
    def _stop_playback(self) -> None:
        try:
            stop = getattr(self.player, "stop", None)
            if callable(stop):
                stop()
        except Exception:  # noqa: BLE001
            pass
        try:
            from ..audio.player import stop_all_playback

            stop_all_playback()
        except Exception:  # noqa: BLE001 - optional global stop must never break barge-in
            pass
        self._emit_speech_event("stop", utterance_id="", owner="voice")

    @staticmethod
    def _is_stop_command(text: str) -> bool:
        words = re.sub(r"[^\w\s]", " ", (text or "").lower(), flags=re.UNICODE).split()
        if not words:
            return False
        stop_words = {
            "стоп",
            "stop",
            "остановись",
            "останови",
            "замолчи",
            "замолкни",
            "хватит",
            "отмена",
            "отменить",
            "cancel",
            "прекрати",
        }
        # Allow short fillers/tails before the stop word (e.g. "а стоп", "ну стоп"),
        # but "стоп, вместо этого сделай ..." is a redirect, not a pure stop.
        if any(word in stop_words for word in words[:2]):
            redirect_markers = {"вместо", "сделай", "поправь", "добавь", "иначе", "но", "instead"}
            if len(words) > 1 and any(word in redirect_markers for word in words[1:]):
                return False
            return True
        return False

    @staticmethod
    def _is_redirect_command(text: str) -> bool:
        normalized = re.sub(r"[^\w\s]", " ", (text or "").lower(), flags=re.UNICODE).strip()
        prefixes = (
            "не надо",
            "не нужно",
            "не то",
            "не так",
            "не делай",
            "не хочу",
            "неправильно",
            "неверно",
            "не туда",
            "переделай",
            "исправь",
            "сделай по-другому",
            "вместо этого",
            "вместо",
            "отмена",
            "отмени",
            "instead",
            "change of plan",
        )
        if any(normalized == p or normalized.startswith(p + " ") for p in prefixes):
            return True
        return normalized == "нет" or normalized.startswith("нет ")

    def _strip_wake_prefix(self, text: str) -> str:
        """Remove leading single- or multi-word wake aliases from a transcript."""
        alias_token_lists: list[list[str]] = []
        for alias in getattr(self.wake, "aliases", None) or []:
            alias_tokens = [
                re.sub(r"[^\w]", "", part.lower())
                for part in str(alias).strip().split()
            ]
            alias_tokens = [part for part in alias_tokens if part]
            if alias_tokens and len(" ".join(alias_tokens)) >= 3:
                alias_token_lists.append(alias_tokens)
        raw_tokens = str(text or "").strip().split()
        if not alias_token_lists or not raw_tokens:
            return " ".join(raw_tokens)
        tokens = [re.sub(r"[^\w]", "", part.lower()) for part in raw_tokens]
        consumed = 0
        while consumed < len(tokens) and tokens[consumed]:
            matched_span = 0
            for alias_tokens in alias_token_lists:
                span = len(alias_tokens)
                if consumed + span > len(tokens):
                    continue
                window = tokens[consumed : consumed + span]
                if all(
                    bool(found)
                    and (
                        found == expected
                        or expected.startswith(found)
                        or found.startswith(expected)
                    )
                    for expected, found in zip(alias_tokens, window)
                ):
                    matched_span = span
                    break
            if not matched_span:
                break
            consumed += matched_span
        return " ".join(raw_tokens[consumed:]).strip()

    def _transcribe(self, clip: Any) -> str:
        return self._stt_transcribe(clip)

    def _emit_speech_event(self, action: str, **payload: Any) -> None:
        callback = self.on_speech_event
        if callback is None:
            return
        event = {"action": str(action or "")}
        event.update(payload)
        try:
            callback(event)
        except Exception:  # noqa: BLE001 - companion streaming must never break speech
            pass

    def _emit_transcript(self, text: str) -> None:
        if self.on_transcript is not None:
            try:
                self.on_transcript(text)
            except Exception:  # noqa: BLE001
                pass
        print(f"you> {text}", flush=True)

    def _emit_answer(self, answer: str) -> None:
        print(f"mydive> {answer}", flush=True)
        if self.on_answer is not None:
            try:
                self.on_answer(answer)
            except Exception:  # noqa: BLE001
                pass

    def _can_continue(self, extra_continue: Callable[[], bool] | None = None) -> bool:
        if not self._continue():
            return False
        if extra_continue is not None:
            try:
                return bool(extra_continue())
            except Exception:  # noqa: BLE001
                return True
        return True

    def _note_mic_chunk(self, chunk: bytes) -> None:
        try:
            pcm = pcm16_to_float32(chunk)
            if not len(pcm):
                return
            rms = float((pcm * pcm).mean()) ** 0.5
            if rms >= self._rms_threshold:
                self._last_mic_activity_at = time.monotonic()
            if self._voice_input_depth > 0:
                level = 0.0 if rms <= 0.0 else min(1.0, max(0.0, (rms / 0.15) ** 0.6))
                self._emit_mic_level(level)
        except Exception:  # noqa: BLE001 - energy tracking must never break recording
            pass

    def _begin_voice_input(self) -> None:
        started = False
        with self._voice_input_lock:
            self._voice_input_depth += 1
            self._voice_input_event.set()
            started = self._voice_input_depth == 1
        if started:
            self._emit_mic_level(0.0)

    def _end_voice_input(self) -> None:
        pending: tuple[str, str] | None = None
        ended = False
        with self._voice_input_lock:
            self._voice_input_depth = max(0, self._voice_input_depth - 1)
            if self._voice_input_depth == 0:
                self._voice_input_event.clear()
                ended = True
                pending = self._pending_state
                self._pending_state = None
        if ended:
            self._emit_mic_level(None)
            if pending is not None:
                self._emit_state_now(pending[0], pending[1])

    def _wait_for_voice_input_idle(
        self, timeout: float | None = None, quiet_s: float | None = None
    ) -> bool:
        """Wait while the user is speaking/recording a command or question; never interrupt input."""
        deadline = None if timeout is None else time.monotonic() + max(0.0, float(timeout))
        quiet = self._voice_activity_quiet_s if quiet_s is None else max(0.0, float(quiet_s))
        while True:
            active = self._voice_input_event.is_set() or self._user_interaction_active.is_set()
            if not active and quiet > 0:
                active = (time.monotonic() - self._last_mic_activity_at) < quiet
            if not active:
                return True
            if not self._continue() or self._stop_task_event.is_set():
                return False
            if deadline is not None and time.monotonic() >= deadline:
                return False
            time.sleep(0.02)

    def _record_command_open_mic(
        self,
        endpointer: Endpointer,
        extra_continue: Callable[[], bool] | None = None,
    ) -> Any:
        """Read chunks from a started microphone until the endpointer finishes."""
        self._begin_voice_input()
        try:
            try:
                while not endpointer.finished:
                    if not self._can_continue(extra_continue) or self.is_muted() or self._is_screen_locked():
                        return None
                    self._report_wait(endpointer.wait_progress)
                    endpointer.feed(pcm16_to_float32(self._read_chunk()))
                    self._report_wait(endpointer.wait_progress)
            finally:
                self._report_wait(None)
            if endpointer.state == "timeout":
                print("[voice] no speech detected.", flush=True)
                return None
            clip = endpointer.clip()
            if clip is None:
                print("[voice] command too short or silent.", flush=True)
            return clip
        finally:
            self._end_voice_input()

    def _capture_command_after_wake(self, extra_continue: Callable[[], bool] | None = None) -> str:
        self._begin_voice_input()
        try:
            return self._capture_command_after_wake_inner(extra_continue)
        finally:
            self._end_voice_input()

    def _capture_command_after_wake_inner(
        self, extra_continue: Callable[[], bool] | None = None
    ) -> str:
        """Record a command after the wake word, tolerating pauses and wake-word-only fragments.

        The wake detector may fire while the wake word is still being spoken, so the first
        recording window can contain only the tail of the wake word (too short) or its
        transcript. In that case listening continues for the real command instead of
        dropping back to waiting for the wake word again.
        """
        if self.is_muted() or self._is_screen_locked(force=True):
            self._set_state("waiting_wake")
            return ""
        self._set_state("listening")
        for _attempt in range(4):
            if not self._can_continue(extra_continue) or self.is_muted() or self._is_screen_locked(force=True):
                if self.is_muted() or self._is_screen_locked(force=True):
                    self._set_state("waiting_wake")
                return ""
            endpointer = self._make_endpointer()
            clip = self._record_command_open_mic(endpointer, extra_continue=extra_continue)
            if clip is None:
                if not self._can_continue(extra_continue):
                    return ""
                if self.is_muted() or self._is_screen_locked(force=True):
                    self._set_state("waiting_wake")
                    return ""
                if endpointer.state == "timeout":
                    self._set_state("waiting_wake")
                    return ""
                # Too short: likely the tail of the wake word; keep listening.
                self._flush_mic()
                continue
            self._set_state("thinking")
            text = self._transcribe(clip)
            cleaned = self._strip_wake_prefix(text)
            if not cleaned:
                print("[voice] wake word only; still listening for command...", flush=True)
                self._flush_mic()
                self._set_state("listening")
                continue
            return cleaned
        self._set_state("waiting_wake")
        return ""

    def _submit_agent_interrupt(self, agent: Any, text: str) -> str:
        """Route a wake-word command received while the agent is working."""
        cleaned = self._strip_wake_prefix(text) or str(text or "").strip()
        if not cleaned:
            return "empty"
        if self._is_stop_command(cleaned):
            if hasattr(agent, "request_cancel"):
                agent.request_cancel()
            print("[voice] stop command: cancelling the current task.", flush=True)
            return "stop"
        interrupt = self._is_redirect_command(cleaned)
        if hasattr(agent, "inject_user_message"):
            agent.inject_user_message(cleaned, interrupt=interrupt)
            if interrupt:
                print("[voice] task correction received; redirecting the current task.", flush=True)
                return "redirect"
            print("[voice] task supplement received; adding to the current task.", flush=True)
            return "supplement"
        return "ignored"

    def _start_agent_monitor(self, agent: Any) -> dict[str, Any]:
        """Listen for stop/update commands while the agent works."""
        stop_event = threading.Event()
        monitor_state: dict[str, Any] = {
            "stop": stop_event,
            "suspend": threading.Event(),
            "draining": threading.Event(),
            "capturing": threading.Event(),
            "capture_text": "",
            "thread": None,
        }

        def log_monitor_error(label: str, exc: BaseException) -> None:
            if stop_event.is_set():
                return
            print(f"[voice] interrupt monitor {label}: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
            try:
                from ..desktop.activity import write_crash_log

                write_crash_log(f"[interrupt monitor {label}] {type(exc).__name__}: {exc}")
            except Exception:  # noqa: BLE001
                pass

        def monitor() -> None:
            try:
                self._open_mic()
                self._flush_mic()
                self.wake.reset()
            except Exception as exc:  # noqa: BLE001 - monitor must never crash the session
                log_monitor_error("start error", exc)
            while not stop_event.is_set():
                if monitor_state["draining"].is_set() and not monitor_state["capturing"].is_set():
                    break
                if not self._continue():
                    break
                if monitor_state["suspend"].is_set():
                    time.sleep(0.02)
                    continue
                try:
                    with self._mic_lock:
                        if stop_event.is_set() or monitor_state["suspend"].is_set():
                            continue
                        chunk = self._read_chunk()
                except Exception as exc:  # noqa: BLE001 - keep monitor alive after mic glitches
                    log_monitor_error("mic error", exc)
                    if not stop_event.is_set():
                        try:
                            self._open_mic()
                        except Exception:
                            pass
                        stop_event.wait(0.15)
                    continue
                if stop_event.is_set() or monitor_state["suspend"].is_set():
                    continue
                if self.is_muted() or self._is_screen_locked():
                    continue
                try:
                    hit = self.wake.feed(chunk)
                except Exception as exc:  # noqa: BLE001
                    log_monitor_error("wake error", exc)
                    try:
                        self.wake.reset()
                    except Exception:
                        pass
                    continue
                if hit and (self.is_muted() or self._is_screen_locked(force=True)):
                    try:
                        self.wake.reset()
                    except Exception:
                        pass
                    continue
                if not hit:
                    continue
                print("[voice] interrupt monitor: wake word detected", flush=True)
                self._stop_playback()
                monitor_state["capturing"].set()
                try:
                    text = self._capture_command_after_wake(
                        extra_continue=lambda: not stop_event.is_set()
                        and not monitor_state["suspend"].is_set()
                        and not self._is_screen_locked()
                    )
                except Exception as exc:  # noqa: BLE001
                    log_monitor_error("capture error", exc)
                    text = ""
                finally:
                    monitor_state["capturing"].clear()
                if stop_event.is_set():
                    break
                if monitor_state["draining"].is_set():
                    monitor_state["capture_text"] = str(text or "")
                    break
                if text:
                    emergency = detect_emergency_command(text)
                    if emergency is not None:
                        try:
                            agent.request_cancel()
                        except Exception:  # noqa: BLE001
                            pass
                        self._handle_emergency_command(emergency)
                    elif is_status_question(text):
                        self._answer_status_question(agent)
                    else:
                        self._submit_agent_interrupt(agent, text)
                if stop_event.is_set():
                    break
                try:
                    self.wake.reset()
                except Exception:
                    pass
                if not stop_event.is_set() and not monitor_state["suspend"].is_set():
                    self._set_state("thinking")

        thread = threading.Thread(target=monitor, daemon=True, name="mydive-agent-interrupt-monitor")
        monitor_state["thread"] = thread
        thread.start()
        return monitor_state

    def _stop_agent_monitor(self, monitor: dict[str, Any], *, cancel: bool = False) -> str:
        """Finish the interrupt monitor, letting any in-progress voice input complete first."""
        thread = monitor.get("thread")
        if cancel:
            monitor["stop"].set()
        else:
            monitor["draining"].set()
        if thread is not None and thread is not threading.current_thread():
            if cancel:
                thread.join(timeout=10.0)
            else:
                opts = self.audio_options
                max_cmd = float(opts.get("max_command_s", 60) or 60)
                start_timeout = float(opts.get("start_timeout_s", 3) or 3)
                deadline = time.monotonic() + max(10.0, max_cmd + start_timeout * 4 + 2.0)
                while thread.is_alive() and time.monotonic() < deadline:
                    if not self._continue():
                        break
                    thread.join(timeout=0.05)
                if thread.is_alive():
                    monitor["stop"].set()
                    thread.join(timeout=2.0)
            if thread.is_alive():
                msg = "[voice] interrupt monitor did not stop in time"
                print(msg, file=sys.stderr, flush=True)
                try:
                    from ..desktop.activity import write_crash_log

                    write_crash_log(msg)
                except Exception:  # noqa: BLE001
                    pass
        self._flush_mic()
        return "" if cancel else str(monitor.get("capture_text") or "")

    def _handle_post_task_monitor_text(self, agent: Any, text: str) -> tuple[str, str]:
        """Handle a user utterance captured while the task was finishing."""
        raw = str(text or "").strip()
        if not raw:
            return ("ignore", "")
        cleaned = self._strip_wake_prefix(raw) or raw
        emergency = detect_emergency_command(cleaned)
        if emergency is not None:
            try:
                agent.request_cancel()
            except Exception:  # noqa: BLE001
                pass
            self._handle_emergency_command(emergency)
            return ("emergency", cleaned)
        if is_status_question(cleaned):
            self._answer_status_question(agent)
            return ("status", cleaned)
        if self._is_stop_command(cleaned):
            print("[voice] stop command after task finish.", flush=True)
            return ("stop", cleaned)
        return ("command", cleaned)

    def _speak_interruptible(
        self,
        text: str,
        *,
        owner: str = "voice_answer",
        recent_window_s: float | None = None,
    ) -> tuple[str, str | None]:
        if self._stop_task_event.is_set():
            return ("stopped", None)
        coordinator = get_speech_coordinator()
        lease, reason = coordinator.acquire(
            text,
            owner=owner,
            cancel_event=self._stop_task_event,
            recent_window_s=recent_window_s,
        )
        if lease is None:
            if reason == "cancelled":
                return ("stopped", None)
            print(f"[speech] skipped ({reason}) owner={owner}: {str(text)[:100]}", flush=True)
            return ("finished", None)
        completed = False
        utterance_id = uuid.uuid4().hex[:16]
        self._emit_speech_event("start", utterance_id=utterance_id, owner=owner, text=text)
        try:
            outcome, next_text = self._speak_interruptible_inner(
                text,
                lease,
                utterance_id=utterance_id,
                owner=owner,
            )
            completed = outcome == "finished"
            return outcome, next_text
        finally:
            self._emit_speech_event("end", utterance_id=utterance_id, owner=owner, text=text)
            coordinator.release(lease, completed=completed)

    def _speak_interruptible_inner(
        self,
        text: str,
        lease: Any = None,
        *,
        utterance_id: str = "",
        owner: str = "voice_answer",
    ) -> tuple[str, str | None]:
        """Play synthesized speech while listening for the wake word (barge-in).

        Returns (outcome, transcript):
          - ("finished", None): playback completed normally
          - ("command", text): wake word interrupted playback and a follow-up command was recorded
          - ("empty", None): wake word interrupted playback, but no command followed
          - ("abort", None): the runtime is stopping/pausing
        """
        synth_cancel = threading.Event()
        chunks = self._speech_chunks(text)
        result_queue, synth_thread = self._start_synthesis_worker(chunks, synth_cancel)
        done = threading.Event()
        chunk_counter = [0]

        def play_worker() -> None:
            try:
                # Serialize all sounddevice playback (answers, notifications, confirmations)
                # so two threads never call sd.play() concurrently. Chunks are played
                # sequentially: the next begins only after the previous finishes.
                with self._speak_lock:
                    while not synth_cancel.is_set() and not self._stop_task_event.is_set():
                        try:
                            item = result_queue.get(timeout=0.05)
                        except queue.Empty:
                            if not synth_thread.is_alive():
                                break
                            continue
                        if item is None:
                            break
                        if synth_cancel.is_set() or self._stop_task_event.is_set():
                            break
                        chunk_index = chunk_counter[0]
                        chunk_counter[0] += 1
                        self._emit_speech_event(
                            "chunk",
                            utterance_id=utterance_id,
                            owner=owner,
                            text=text,
                            chunk_index=chunk_index,
                            chunk_count=len(chunks),
                            wav=item,
                        )
                        try:
                            get_speech_coordinator().mark_playing(lease, duration_s=wav_duration_s(item))
                            self.player.play_wav_bytes(item)
                        except Exception as exc:  # noqa: BLE001
                            print(
                                f"[voice] playback error: {type(exc).__name__}: {exc}",
                                file=sys.stderr,
                                flush=True,
                            )
                            break
            finally:
                done.set()

        def stop_pipeline() -> None:
            synth_cancel.set()
            self._stop_playback()
            done.wait(0.5)
            if synth_thread.is_alive():
                synth_thread.join(timeout=0.2)

        self._open_mic()
        self._flush_mic()
        self.wake.reset()
        begin = getattr(self.player, "begin", None)
        if callable(begin):
            begin()
        worker = threading.Thread(target=play_worker, daemon=True, name="mydive-tts-playback")
        worker.start()
        try:
            while True:
                if not self._continue():
                    stop_pipeline()
                    return ("abort", None)
                if self._stop_task_event.is_set():
                    stop_pipeline()
                    return ("stopped", None)
                if done.is_set():
                    return ("finished", None)
                chunk = self._read_chunk()
                if self._stop_task_event.is_set():
                    stop_pipeline()
                    return ("stopped", None)
                if (
                    not self.is_muted()
                    and not self._is_screen_locked()
                    and self.wake.feed(chunk)
                ):
                    if self.is_muted() or self._is_screen_locked(force=True):
                        self.wake.reset()
                        continue
                    # The wake word interrupts speech immediately; then record the new command.
                    stop_pipeline()
                    print("[voice] playback interrupted by wake word.", flush=True)
                    next_text = self._capture_command_after_wake()
                    if not next_text:
                        return ("empty", None)
                    return ("command", next_text)
                if done.is_set():
                    return ("finished", None)
        finally:
            if not done.is_set():
                stop_pipeline()
            elif synth_thread.is_alive():
                synth_thread.join(timeout=0.2)

    # --- main loop ------------------------------------------------------
    def _make_continuous_segmenter(self) -> Any:
        if self.continuous_segmenter is not None:
            return self.continuous_segmenter
        opts = self.continuous_options
        raw_neg = opts.get("vad_neg_threshold")
        try:
            neg = None if raw_neg in (None, "") else float(raw_neg)
        except (TypeError, ValueError):
            neg = None
        self.continuous_segmenter = PauseSegmenter(
            threshold=float(opts.get("vad_threshold", 0.5)),
            neg_threshold=neg,
            pause_ms=int(opts.get("pause_ms", self.audio_options.get("silence_ms", 2000))),
            min_speech_ms=int(opts.get("min_speech_ms", 200)),
            pre_roll_ms=int(opts.get("pre_roll_ms", 320)),
            speech_pad_ms=int(opts.get("speech_pad_ms", 250)),
        )
        return self.continuous_segmenter

    def _continuous_transcribe(self, segment: SpeechSegment) -> str:
        if self.continuous_stt is None:
            raise RuntimeError("continuous Whisper STT is not configured")
        clip = AudioClip(np.asarray(segment.samples, dtype=np.float32), self.sample_rate)
        with self._stt_lock:
            return str(self.continuous_stt.transcribe(clip, language=None) or "").strip()

    def _listen_command_continuous(self) -> str:
        """Continuously listen without a wake word, segment by pauses and filter via LLM."""
        self._set_state("waiting_wake", "continuous")
        print("[voice] continuous listening (Whisper); no wake word required.", flush=True)
        mic_ok = False
        try:
            self._open_mic()
            self._flush_mic()
            mic_ok = True
        except Exception as exc:  # noqa: BLE001 - typed commands must still work
            print(
                f"[voice] microphone unavailable: {type(exc).__name__}: {exc}; waiting for typed commands",
                file=sys.stderr,
                flush=True,
            )
            try:
                self._close_mic()
            except Exception:  # noqa: BLE001
                pass
        self._emit_ready_once()
        segmenter = self._make_continuous_segmenter()
        try:
            segmenter.reset()
        except Exception:  # noqa: BLE001
            pass
        pending: dict[str, Any] | None = None
        clarify_rounds = 0
        parent_pending_since: float | None = None
        mic_retry_at = 0.0

        def reset_continuous_voice_state() -> None:
            """Reset the segmenter and leave the active-listening indicator state."""
            try:
                segmenter.reset()
            except Exception:  # noqa: BLE001 - a broken reset must not kill the loop
                pass
            if self._state_name == "listening":
                self._set_state("waiting_wake", "continuous")

        while True:
            if not self._continue():
                return ""
            typed = self._take_text_command()
            if typed is not None:
                try:
                    self._stop_playback()
                except Exception:  # noqa: BLE001
                    pass
                return TEXT_COMMAND_MARK + typed
            if self._has_parent_events():
                if parent_pending_since is None:
                    parent_pending_since = time.monotonic()
                quiet_since = max(parent_pending_since, self._last_mic_activity_at)
                if time.monotonic() - quiet_since >= self._parent_event_quiet_s:
                    event = self._take_parent_event()
                    if event is not None:
                        return PARENT_EVENT_MARK + event
                    parent_pending_since = None
                else:
                    time.sleep(0.01)
            else:
                parent_pending_since = None
            if not mic_ok:
                now = time.monotonic()
                if now < mic_retry_at:
                    time.sleep(0.03)
                    continue
                mic_retry_at = now + 2.0
                try:
                    self._open_mic()
                    self._flush_mic()
                    segmenter.reset()
                    mic_ok = True
                    print(
                        "[voice] microphone available again; continuous listening resumed.",
                        flush=True,
                    )
                except Exception:  # noqa: BLE001
                    try:
                        self._close_mic()
                    except Exception:  # noqa: BLE001
                        pass
                    continue
            if self._is_screen_locked():
                reset_continuous_voice_state()
                try:
                    self._close_mic()
                except Exception:  # noqa: BLE001
                    pass
                mic_ok = True  # reopen lazily on the next chunk after unlock
                time.sleep(0.2)
                continue
            if self.is_muted():
                reset_continuous_voice_state()
                try:
                    self._close_mic()
                except Exception:  # noqa: BLE001
                    pass
                mic_ok = True
                time.sleep(0.05)
                continue
            try:
                chunk = self._read_chunk()
            except Exception as exc:  # noqa: BLE001
                try:
                    self._close_mic()
                except Exception:  # noqa: BLE001
                    pass
                mic_ok = False
                mic_retry_at = time.monotonic() + 2.0
                print(
                    f"[voice] microphone unavailable: {type(exc).__name__}: {exc}; waiting for typed commands",
                    file=sys.stderr,
                    flush=True,
                )
                continue
            if self.is_muted() or self._is_screen_locked():
                reset_continuous_voice_state()
                continue
            if pending is not None and time.monotonic() > float(pending.get("deadline", 0.0)):
                print("[voice] continuous clarification timeout; continuing listening.", flush=True)
                pending = None
                clarify_rounds = 0
                self._set_state("waiting_wake", "continuous")
            try:
                segments = segmenter.feed_samples(pcm16_to_float32(chunk))
            except Exception as exc:  # noqa: BLE001 - a bad VAD frame must not kill listening
                print(f"[voice] continuous VAD error: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
                reset_continuous_voice_state()
                continue
            if not segments:
                # Show the indicator as soon as Silero VAD hears voice, before the
                # pause finishes the utterance and transcription/LLM filtering starts.
                if bool(getattr(segmenter, "is_speaking", False)):
                    if self._state_name != "listening":
                        self._set_state("listening", "continuous")
                elif self._state_name == "listening":
                    self._set_state("waiting_wake", "continuous")
            for segment in segments:
                if not self._continue():
                    return ""
                if self.is_muted() or self._is_screen_locked(force=True):
                    reset_continuous_voice_state()
                    break
                transcript = ""
                result: dict[str, Any] | None = None
                self._set_state("thinking")
                self._begin_voice_input()
                try:
                    transcript = self._continuous_transcribe(segment)
                    if transcript and self.continuous_filter is not None:
                        context = ""
                        if pending is not None:
                            context = (
                                "Исходная фраза пользователя (распознана с возможными ошибками): "
                                f"{pending.get('original', '')}\n"
                                "Уточняющий вопрос ассистента: "
                                f"{pending.get('question', '')}\n"
                                "Ответ пользователя (распознан, возможно с ошибками): "
                                f"{transcript}"
                            )
                        result = self.continuous_filter.classify(
                            transcript,
                            context=context,
                        )
                except Exception as exc:  # noqa: BLE001 - keep ambient listening alive
                    print(
                        f"[voice] continuous segment error: {type(exc).__name__}: {exc}",
                        file=sys.stderr,
                        flush=True,
                    )
                finally:
                    self._end_voice_input()
                if not transcript:
                    self._set_state("waiting_wake", "continuous")
                    continue
                if result is None:
                    result = {
                        "decision": "ignore",
                        "reason": "LLM-фильтр непрерывного слушания не настроен",
                    }
                decision = str(result.get("decision") or "ignore").strip().lower()
                reason = str(result.get("reason") or "").strip()
                if decision == "command":
                    command = str(result.get("command") or "").strip() or transcript
                    command = self._strip_wake_prefix(command) or command
                    print(f"[voice] continuous command: {command}", flush=True)
                    pending = None
                    clarify_rounds = 0
                    return command
                if decision == "clarify":
                    clarify_rounds += 1
                    if clarify_rounds <= 2:
                        question = (
                            str(result.get("clarify_question") or "").strip()
                            or "Уточните, пожалуйста, что вы хотели сказать?"
                        )
                        original = transcript
                        if pending is not None:
                            original = f"{pending.get('original', '')}; ответ: {transcript}"
                        print(f"[voice] continuous clarify: {question}", flush=True)
                        self._emit_answer(question)
                        if self.speak_replies:
                            self._set_state("speaking")
                            self._speak(
                                question,
                                cancel_event=self._stop_task_event,
                                recent_window_s=0,
                            )
                        try:
                            time.sleep(0.15)
                            self._flush_mic()
                            segmenter.reset()
                        except Exception:  # noqa: BLE001
                            pass
                        pending = {
                            "original": original,
                            "question": question,
                            "deadline": time.monotonic() + self.continuous_clarify_timeout_s,
                        }
                        self._set_state("waiting_wake", "continuous")
                        if not self._continue():
                            return ""
                        break
                    print("[voice] continuous clarification limit reached; ignoring.", flush=True)
                    pending = None
                    clarify_rounds = 0
                else:
                    print(f"[voice] continuous ignored: {transcript!r} — {reason}", flush=True)
                    pending = None
                    clarify_rounds = 0
                self._set_state("waiting_wake", "continuous")

    def _listen_command(self) -> str:
        """Wait for a typed command, queued parent event, or wake word + command.

        If the microphone is unavailable, keep waiting for typed commands and
        periodic parent events, retrying the microphone quietly every few seconds.
        """
        if self.continuous_mode:
            return self._listen_command_continuous()
        self._set_state("waiting_wake")
        print("[voice] listening for wake word...", flush=True)
        mic_ok = False
        try:
            self._open_mic()
            self._flush_mic()
            self.wake.reset()
            mic_ok = True
        except Exception as exc:  # noqa: BLE001 - typed commands must still work
            print(
                f"[voice] microphone unavailable: {type(exc).__name__}: {exc}; waiting for typed commands",
                file=sys.stderr,
                flush=True,
            )
            try:
                self._close_mic()
            except Exception:  # noqa: BLE001
                pass
        self._emit_ready_once()
        parent_pending_since: float | None = None
        mic_retry_at = 0.0
        while True:
            if not self._continue():
                return ""
            typed = self._take_text_command()
            if typed is not None:
                try:
                    self._stop_playback()
                except Exception:  # noqa: BLE001
                    pass
                return TEXT_COMMAND_MARK + typed
            if self._has_parent_events():
                if parent_pending_since is None:
                    parent_pending_since = time.monotonic()
                quiet_since = max(parent_pending_since, self._last_mic_activity_at)
                if time.monotonic() - quiet_since >= self._parent_event_quiet_s:
                    event = self._take_parent_event()
                    if event is not None:
                        return PARENT_EVENT_MARK + event
                    parent_pending_since = None
                else:
                    time.sleep(0.01)
            else:
                parent_pending_since = None
            if not mic_ok:
                now = time.monotonic()
                if now < mic_retry_at:
                    time.sleep(0.03)
                    continue
                mic_retry_at = now + 2.0
                try:
                    self._open_mic()
                    self._flush_mic()
                    self.wake.reset()
                    mic_ok = True
                    print(
                        "[voice] microphone available again; listening for wake word.",
                        flush=True,
                    )
                except Exception:  # noqa: BLE001 - retry quietly later
                    try:
                        self._close_mic()
                    except Exception:  # noqa: BLE001
                        pass
                    continue
            try:
                chunk = self._read_chunk()
            except Exception as exc:  # noqa: BLE001 - keep service alive for typed commands
                try:
                    self._close_mic()
                except Exception:  # noqa: BLE001
                    pass
                mic_ok = False
                mic_retry_at = time.monotonic() + 2.0
                print(
                    f"[voice] microphone unavailable: {type(exc).__name__}: {exc}; waiting for typed commands",
                    file=sys.stderr,
                    flush=True,
                )
                continue
            if self.is_muted() or self._is_screen_locked():
                continue
            if self.wake.feed(chunk):
                if self.is_muted() or self._is_screen_locked(force=True):
                    self.wake.reset()
                    continue
                # Interrupt background notification speech if it was playing.
                self._stop_playback()
                break
        print("[voice] wake word detected; listening for command...", flush=True)
        text = self._capture_command_after_wake()
        if not text:
            self._set_state("waiting_wake")
            return ""
        return text

    def run_once(self) -> bool:
        """Listen for a wake word / command, process it and speak the answer.

        While the answer is being spoken the microphone keeps listening: saying the
        wake word stops playback and either a new command is processed immediately or
        a stop word (e.g. "Алиса, стоп") simply returns to waiting.
        """
        if not self._continue():
            return False
        raw_text = self._listen_command()
        is_parent_event = raw_text.startswith(PARENT_EVENT_MARK)
        is_text_command = raw_text.startswith(TEXT_COMMAND_MARK)
        if is_parent_event:
            text = raw_text[len(PARENT_EVENT_MARK) :]
        elif is_text_command:
            text = raw_text[len(TEXT_COMMAND_MARK) :]
        else:
            text = raw_text
        if not text:
            return False
        if not is_parent_event and not is_text_command and (self.is_muted() or self._is_screen_locked(force=True)):
            self._set_state("waiting_wake")
            return False
        self._stop_task_event.clear()
        processed = False
        while True:
            parent_event_text = ""
            if not self._continue():
                self._stop_task_event.clear()
                self._set_state("waiting_wake")
                return processed
            if is_parent_event:
                cleaned = text.strip()
                parent_event_text = cleaned
            else:
                cleaned = self._strip_wake_prefix(text) or text.strip()
                self._emit_transcript(cleaned)
                emergency = detect_emergency_command(cleaned)
                if emergency is not None:
                    self._handle_emergency_command(emergency)
                    self._stop_task_event.clear()
                    self._set_state("waiting_wake")
                    return True
                if self._is_stop_command(cleaned):
                    print("[voice] stop command.", flush=True)
                    self._stop_task_event.clear()
                    self._set_state("waiting_wake")
                    return True
                if not is_text_command and (self.is_muted() or self._is_screen_locked(force=True)):
                    print(
                        "[voice] input muted; ignoring command."
                        if self.is_muted()
                        else "[voice] screen locked; ignoring command.",
                        flush=True,
                    )
                    self._stop_task_event.clear()
                    self._set_state("waiting_wake")
                    return processed
            processed = True
            self._stop_task_event.clear()
            self._last_activity_message = ""
            self._current_tool_name = ""
            monitor = None
            cancelled = False
            captured_text = ""
            if self.agent_interrupt_monitor and hasattr(self.agent, "inject_user_message"):
                monitor = self._start_agent_monitor(self.agent)
                self._interrupt_monitor = monitor
            progress_done = threading.Event()
            if self.speak_progress and self.speak_replies and self.progress_delay_s > 0:
                def delayed_progress() -> None:
                    if progress_done.wait(self.progress_delay_s):
                        return
                    if (
                        self._continue()
                        and not self._user_interaction_active.is_set()
                        and not self._stop_task_event.is_set()
                    ):
                        self._speak_progress_async("Думаю над задачей…")

                threading.Thread(target=delayed_progress, daemon=True, name="mydive-progress-timer").start()
            try:
                agent_input = (
                    self._parent_event_for_agent(cleaned)
                    if is_parent_event and parent_event_text
                    else cleaned
                )
                answer = self.agent.run(agent_input)
            except TaskCancelled:
                cancelled = True
                answer = ""
            except Exception as exc:  # noqa: BLE001 - keep the voice loop alive
                print(f"[voice] agent error: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
                answer = ERROR_SPEECH
            finally:
                progress_done.set()
                self._interrupt_monitor = None
                if monitor is not None:
                    captured_text = self._stop_agent_monitor(monitor, cancel=cancelled)
            if cancelled:
                print("[voice] task stopped by user.", flush=True)
                self._stop_task_event.clear()
                self._set_state("waiting_wake")
                return True
            answer_silent = bool(getattr(self.agent, "last_answer_silent", False))
            if is_parent_event and is_silent_child_report_answer(answer):
                if answer:
                    print(f"[voice] ignoring placeholder child-report answer: {answer!r}", flush=True)
                answer = ""
                answer_silent = True
            if (
                is_parent_event
                and answer
                and not answer_silent
                and self._parent_answer_is_duplicate(parent_event_text, answer)
            ):
                print(
                    "[voice] duplicate child-report answer suppressed (already voiced for this child task): "
                    f"{answer[:120]}",
                    flush=True,
                )
                answer_silent = True
            if captured_text:
                if self.is_muted() or self._is_screen_locked(force=True):
                    print(
                        "[voice] input muted; dropping captured voice follow-up."
                        if self.is_muted()
                        else "[voice] screen locked; dropping captured voice follow-up.",
                        flush=True,
                    )
                    captured_text = ""
                else:
                    kind, captured_clean = self._handle_post_task_monitor_text(self.agent, captured_text)
                    if kind == "command" and captured_clean:
                        print(f"[voice] voice input finished after task; processing: {captured_clean}", flush=True)
                        text = captured_clean
                        is_parent_event = False
                        is_text_command = False
                        self._stop_task_event.clear()
                        continue
                    if kind in {"emergency", "stop"}:
                        self._stop_task_event.clear()
                        self._set_state("waiting_wake")
                        return True
            if answer:
                self._emit_answer(answer)
                if is_parent_event and not answer_silent:
                    self._remember_parent_answer(parent_event_text, answer)
                if answer_silent:
                    print(
                        f"[voice] answer marked as not voiced (silent flag): {answer[:120]}",
                        flush=True,
                    )
                elif self.speak_replies and self._continue():
                    self._set_state("speaking")
                    outcome, next_text = self._speak_interruptible(
                        answer, recent_window_s=15.0 if is_parent_event else None
                    )
                    if outcome == "command" and next_text:
                        if self.is_muted() or self._is_screen_locked(force=True):
                            print(
                                "[voice] input muted; ignoring wake command after answer."
                                if self.is_muted()
                                else "[voice] screen locked; ignoring wake command after answer.",
                                flush=True,
                            )
                            self._stop_task_event.clear()
                            self._set_state("waiting_wake")
                            return processed
                        cleaned_next = self._strip_wake_prefix(next_text)
                        if not cleaned_next:
                            self._stop_task_event.clear()
                            self._set_state("waiting_wake")
                            return processed
                        text = cleaned_next
                        is_parent_event = False
                        is_text_command = False
                        continue
                    if outcome == "empty":
                        self._stop_task_event.clear()
                        self._set_state("waiting_wake")
                        return processed
                    if outcome in {"abort", "stopped"}:
                        self._stop_task_event.clear()
                        self._set_state("waiting_wake")
                        return processed
            self._stop_task_event.clear()
            self._set_state("waiting_wake")
            return processed

    def run_forever(self) -> None:
        while True:
            try:
                self.run_once()
            except KeyboardInterrupt:
                raise
            except Exception as exc:  # noqa: BLE001 - recover from transient audio errors
                print(f"[voice] loop error: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)


def build_voice_assistant(
    cfg: Config,
    *,
    notify: Callable[[str], None] | None = None,
    on_state: Callable[[str, str], None] | None = None,
    on_transcript: Callable[[str], None] | None = None,
    on_answer: Callable[[str], None] | None = None,
    on_notification: Callable[[str], None] | None = None,
    should_continue: Callable[[], bool] | None = None,
    on_context: Callable[[dict[str, Any]], None] | None = None,
    on_compaction: Callable[[str], None] | None = None,
    on_progress: Callable[[dict[str, Any]], None] | None = None,
    on_wait_progress: Callable[[float | None], None] | None = None,
    on_ready: Callable[[], None] | None = None,
    overlay: Any = None,
    child_manager: Any = None,
    webui_server: Any = None,
    mcp_manager: Any = None,
    emergency_callback: Callable[[str], None] | None = None,
    on_speech_event: Callable[[dict[str, Any]], None] | None = None,
    on_mic_level: Callable[[float | None], None] | None = None,
) -> VoiceAssistant:
    holder: dict[str, VoiceAssistant] = {}

    def settings_changed(_paths: list[str]) -> None:
        assistant = holder.get("assistant")
        if assistant is not None:
            assistant.reload_requested = True

    def context_changed(info: dict[str, Any]) -> None:
        if on_context is not None:
            try:
                on_context(info)
            except Exception:  # noqa: BLE001
                pass

    def context_compacted(message: str) -> None:
        if on_compaction is not None:
            try:
                on_compaction(message)
            except Exception:  # noqa: BLE001
                pass

    def state(state_name: str, detail: str = "") -> None:
        if on_state is not None:
            try:
                on_state(state_name, detail)
            except Exception:  # noqa: BLE001
                pass

    def progress_changed(info: dict[str, Any]) -> None:
        if on_progress is not None:
            try:
                on_progress(info)
            except Exception:  # noqa: BLE001
                pass

    def on_tool_call(call: ToolCall) -> None:
        print(f"  [tool] {call.name} {repr(call.arguments)[:160]}", file=sys.stderr, flush=True)
        assistant = holder.get("assistant")
        if assistant is not None:
            assistant.announce_tool_progress(call.name)
        state("acting", call.name)

    def on_tool_result(call: ToolCall, result: ToolResult) -> None:
        tag = "error" if result.is_error else "ok"
        print(f"  [{tag}] {result.text.replace(chr(10), ' | ')[:200]}", file=sys.stderr, flush=True)
        state("thinking")

    def default_notify(text: str) -> None:
        assistant = holder.get("assistant")
        if assistant is not None:
            assistant.notify(text)

    def confirm(reason: str) -> bool:
        assistant = holder.get("assistant")
        if assistant is None:
            return False
        return assistant.confirm(reason)

    def ask_user(question: str) -> str:
        assistant = holder.get("assistant")
        if assistant is None:
            return ""
        return assistant.ask_user(question)

    def announce(text: str) -> None:
        assistant = holder.get("assistant")
        if assistant is not None:
            assistant.announce(text)
        else:
            print(f"[announce] {text}", flush=True)

    def state_provider() -> dict[str, Any]:
        assistant_state = holder.get("assistant")
        coordinator = get_speech_coordinator().status()
        active_children: list[dict[str, Any]] = []
        if child_manager is not None and hasattr(child_manager, "list_active_sessions"):
            try:
                active_children = [
                    {
                        "session_id": item.get("session_id") or item.get("id"),
                        "name": item.get("name"),
                        "role": item.get("role"),
                        "state": item.get("state"),
                        "current_tool": item.get("current_tool"),
                        "phase": item.get("phase"),
                        "context_percent": item.get("context_percent"),
                        "context_ratio": item.get("context_ratio"),
                    }
                    for item in child_manager.list_active_sessions()
                    if isinstance(item, dict)
                ]
            except Exception:  # noqa: BLE001
                active_children = []
        if assistant_state is None:
            return {
                "state": "starting",
                "recording_voice_input": False,
                "pending_child_reports": 0,
                "child_sessions_running": len(active_children),
                "active_child_sessions": active_children,
                "current_tool": "",
                "speaking": bool(coordinator.get("is_speaking")),
                "is_speaking": bool(coordinator.get("is_speaking")),
                "current_speech": str(coordinator.get("current_text") or ""),
                "speech_owner": str(coordinator.get("owner") or ""),
                "speech_queue": int(coordinator.get("queue") or 0),
                "speech_queue_length": int(coordinator.get("queue_length") or 0),
                "speech_remaining_s": coordinator.get("remaining_s"),
            }
        current_tool = ""
        agent_obj = getattr(assistant_state, "agent", None)
        if agent_obj is not None:
            current_tool = str(getattr(agent_obj, "current_tool_name", "") or "")
        return {
            "state": str(getattr(assistant_state, "_state_name", "") or "unknown"),
            "recording_voice_input": bool(
                assistant_state._voice_input_event.is_set()
                or assistant_state._user_interaction_active.is_set()
            ),
            "pending_child_reports": assistant_state.parent_event_count(),
            "child_sessions_running": len(active_children),
            "active_child_sessions": active_children,
            "current_tool": current_tool,
            "speaking": bool(coordinator.get("is_speaking")),
            "is_speaking": bool(coordinator.get("is_speaking")),
            "current_speech": str(coordinator.get("current_text") or ""),
            "speech_owner": str(coordinator.get("owner") or ""),
            "speech_queue": int(coordinator.get("queue") or 0),
            "speech_queue_length": int(coordinator.get("queue_length") or 0),
            "speech_remaining_s": coordinator.get("remaining_s"),
        }

    audio_options = cfg.section("audio")
    agent = build_agent(
        cfg,
        confirm=confirm,
        on_tool_call=on_tool_call,
        on_tool_result=on_tool_result,
        on_progress=progress_changed,
        ask_user=ask_user,
        announce=announce,
        notify=notify or default_notify,
        on_settings_changed=settings_changed,
        on_context=context_changed,
        on_compaction=context_compacted,
        overlay=overlay,
        child_manager=child_manager,
        webui_server=webui_server,
        mcp_manager=mcp_manager,
        emergency_callback=emergency_callback,
        state_provider=state_provider,
    )
    listening_mode = str(cfg.get("audio.listening_mode", "wake_word") or "wake_word").strip().lower()
    continuous_mode = listening_mode in {"continuous_whisper", "continuous", "whisper"}
    continuous_options: dict[str, Any] = {}
    continuous_stt: Any | None = None
    continuous_filter: Any | None = None
    continuous_segmenter: Any | None = None
    if continuous_mode:
        cont = cfg.section("audio.continuous")
        continuous_options = dict(cont)
        # Use the shared "pause at end of command" setting instead of a separate hardcoded pause.
        continuous_options["pause_ms"] = int(cfg.get("audio.silence_ms", 2000) or 2000)
        continuous_options["clarify_timeout_s"] = float(
            cont.get("clarify_timeout_s", cfg.get("audio.clarify_timeout_s", 10.0)) or 10.0
        )
        criterion = str(
            cont.get("filter_criterion") or DEFAULT_CONTINUOUS_FILTER_CRITERION
        ).strip()
        continuous_filter = ContinuousCommandFilter(cfg, criterion=criterion)
        raw_neg = cont.get("vad_neg_threshold")
        try:
            neg_threshold = None if raw_neg in (None, "") else float(raw_neg)
        except (TypeError, ValueError):
            neg_threshold = None
        continuous_segmenter = PauseSegmenter(
            threshold=float(cont.get("vad_threshold", 0.5)),
            neg_threshold=neg_threshold,
            pause_ms=int(continuous_options["pause_ms"]),
            min_speech_ms=int(cont.get("min_speech_ms", 200)),
            pre_roll_ms=int(cont.get("pre_roll_ms", 320)),
            speech_pad_ms=int(cont.get("speech_pad_ms", 250)),
        )
    active_stt = create_stt(cfg)
    if continuous_mode:
        continuous_stt = active_stt
    assistant = VoiceAssistant(
        mic=Microphone(audio_options),
        wake=create_wake(cfg),
        stt=active_stt,
        tts=create_tts(cfg),
        player=AudioPlayer(audio_options),
        agent=agent,
        audio_options=audio_options,
        speak_replies=bool(cfg.get("voice.speak_replies", True)),
        notifications_enabled=bool(cfg.get("desktop.notifications", True)),
        language=str(cfg.get("voice.language", "") or "") or None,
        on_state=on_state,
        on_transcript=on_transcript,
        on_answer=on_answer,
        on_notification=on_notification,
        should_continue=should_continue,
        on_context=on_context,
        on_compaction=on_compaction,
        on_progress=on_progress,
        on_wait_progress=on_wait_progress,
        on_ready=on_ready,
        is_locked=is_screen_locked,
        agent_interrupt_monitor=True,
        speak_progress=bool(cfg.get("voice.speak_progress", True)),
        progress_delay_s=float(cfg.get("voice.progress_delay_s", 5.0)),
        progress_interval_s=float(cfg.get("voice.progress_interval_s", 8.0)),
        emergency_callback=emergency_callback,
        on_speech_event=on_speech_event,
        on_mic_level=on_mic_level,
        continuous_mode=continuous_mode,
        continuous_stt=continuous_stt,
        continuous_filter=continuous_filter,
        continuous_segmenter=continuous_segmenter,
        continuous_options=continuous_options,
    )
    holder["assistant"] = assistant
    return assistant


def run_voice(cfg: Config) -> int:
    print(
        "MyDive voice assistant is running. Say the wake word and a command. Press Ctrl+C to stop.",
        flush=True,
    )
    assistant = None
    previous_agent = None
    try:
        while True:
            if assistant is not None:
                assistant.close()
            assistant = build_voice_assistant(cfg)
            if previous_agent is not None and hasattr(assistant, "agent"):
                try:
                    assistant.agent.adopt_session(previous_agent)
                except Exception:  # noqa: BLE001
                    pass
            previous_agent = None
            while True:
                assistant.run_once()
                if getattr(assistant, "reload_requested", False):
                    print("[voice] settings changed; reloading...", flush=True)
                    previous_agent = getattr(assistant, "agent", None)
                    try:
                        if cfg.path:
                            cfg = Config.load(cfg.path)
                    except Exception as exc:  # noqa: BLE001
                        print(f"[voice] config reload failed: {exc}", flush=True)
                    break
    except KeyboardInterrupt:
        print("\n[voice] stopped.", flush=True)
        return 0
