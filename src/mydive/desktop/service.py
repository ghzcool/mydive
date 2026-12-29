"""Background voice assistant service with pause / resume / restart controls."""

from __future__ import annotations

import sys
import threading
from typing import Any, Callable

from ..config import Config
from ..i18n import tr
from ..runtime.voice import build_voice_assistant


class AssistantService:
    """Runs ``VoiceAssistant.run_once`` in a worker thread with control flags."""

    def __init__(
        self,
        cfg: Config,
        *,
        on_state: Callable[[str, str], None] | None = None,
        on_transcript: Callable[[str], None] | None = None,
        on_answer: Callable[[str], None] | None = None,
        on_notification: Callable[[str], None] | None = None,
        on_error: Callable[[str], None] | None = None,
        on_context: Callable[[dict], None] | None = None,
        on_compaction: Callable[[str], None] | None = None,
        on_progress: Callable[[dict[str, Any]], None] | None = None,
        on_wait_progress: Callable[[float | None], None] | None = None,
        on_context_action: Callable[[str], None] | None = None,
        on_ready: Callable[[], None] | None = None,
        on_speech_event: Callable[[dict[str, Any]], None] | None = None,
        on_mic_level: Callable[[float | None], None] | None = None,
        assistant_factory: Callable[..., Any] | None = None,
        overlay: Any = None,
        child_manager: Any = None,
        webui_server: Any = None,
        mcp_manager: Any = None,
        on_emergency: Callable[[str], None] | None = None,
        on_config_reloaded: Callable[[], None] | None = None,
    ):
        self.cfg = cfg
        self.overlay = overlay
        self.child_manager = child_manager
        self.webui_server = webui_server
        self.mcp_manager = mcp_manager
        self.on_emergency = on_emergency
        self.on_config_reloaded = on_config_reloaded
        self.on_state = on_state
        self.on_transcript = on_transcript
        self.on_answer = on_answer
        self.on_notification = on_notification
        self.on_error = on_error
        self.on_context = on_context
        self.on_compaction = on_compaction
        self.on_progress = on_progress
        self.on_wait_progress = on_wait_progress
        self.on_context_action = on_context_action
        self.on_ready = on_ready
        self.on_speech_event = on_speech_event
        self.on_mic_level = on_mic_level
        self._factory = assistant_factory or build_voice_assistant
        self._lock = threading.RLock()
        self._stop_event: threading.Event | None = None
        self._paused = threading.Event()
        self._muted = False
        self._thread: threading.Thread | None = None
        self._assistant: Any = None
        self._pending_parent_events: list[str] = []
        self._pending_text_commands: list[str] = []
        self._pending_lock = threading.Lock()

    def enqueue_parent_event(self, text: str) -> None:
        """Queue a child-session report for the current/next parent assistant turn."""
        message = str(text or "").strip()
        if not message:
            return
        assistant = self._current_assistant()
        if assistant is not None and hasattr(assistant, "enqueue_parent_event"):
            try:
                assistant.enqueue_parent_event(message)
                return
            except Exception:  # noqa: BLE001
                pass
        with self._pending_lock:
            self._pending_parent_events.append(message)

    def submit_text_command(self, text: str) -> bool:
        """Queue a typed user command for the voice assistant (mic-independent)."""
        message = str(text or "").strip()
        if not message:
            return False
        assistant = self._current_assistant()
        if assistant is not None and hasattr(assistant, "enqueue_text_command"):
            try:
                assistant.enqueue_text_command(message)
                return True
            except Exception:  # noqa: BLE001
                pass
        if not self.is_running:
            return False
        with self._pending_lock:
            self._pending_text_commands.append(message)
        return True

    @property
    def is_running(self) -> bool:
        thread = self._thread
        return bool(thread and thread.is_alive())

    @property
    def is_muted(self) -> bool:
        with self._lock:
            return bool(self._muted)

    def set_muted(self, muted: bool) -> bool:
        """Temporarily mute wake-word listening; companion/text commands still execute."""
        value = bool(muted)
        with self._lock:
            self._muted = value
            assistant = self._assistant
        if assistant is not None and hasattr(assistant, "set_muted"):
            try:
                assistant.set_muted(value)
            except Exception:  # noqa: BLE001
                pass
        return value

    def toggle_muted(self) -> bool:
        return self.set_muted(not self.is_muted)

    @property
    def is_paused(self) -> bool:
        return self._paused.is_set()

    def _emit_state(self, state: str, detail: str = "") -> None:
        if self.on_state is not None:
            try:
                self.on_state(state, detail)
            except Exception:  # noqa: BLE001
                pass

    def start(self) -> None:
        with self._lock:
            if self.is_running:
                return
            self._paused.clear()
            stop_event = threading.Event()
            self._stop_event = stop_event
            thread = threading.Thread(
                target=self._run,
                args=(stop_event,),
                daemon=True,
                name="mydive-voice-service",
            )
            self._thread = thread
            thread.start()

    def _run(self, stop_event: threading.Event) -> None:
        def should_continue() -> bool:
            return not stop_event.is_set()

        def state(name: str, detail: str = "") -> None:
            if stop_event.is_set():
                return
            if self._paused.is_set() and name not in {"paused", "error"}:
                return
            self._emit_state(name, detail)

        previous_agent = None
        while not stop_event.is_set():
            factory_kwargs: dict[str, Any] = {
                "on_state": state,
                "on_transcript": self.on_transcript,
                "on_answer": self.on_answer,
                "on_notification": self.on_notification,
                "on_context": self.on_context,
                "on_compaction": self.on_compaction,
                "on_progress": self.on_progress,
                "on_wait_progress": self.on_wait_progress,
                "on_ready": self.on_ready,
                "should_continue": should_continue,
            }
            if self.overlay is not None:
                factory_kwargs["overlay"] = self.overlay
            if self.child_manager is not None:
                factory_kwargs["child_manager"] = self.child_manager
            if self.webui_server is not None:
                factory_kwargs["webui_server"] = self.webui_server
            if self.mcp_manager is not None:
                factory_kwargs["mcp_manager"] = self.mcp_manager
            factory_kwargs["emergency_callback"] = self._handle_emergency
            if self.on_speech_event is not None:
                factory_kwargs["on_speech_event"] = self.on_speech_event
            if self.on_mic_level is not None:
                factory_kwargs["on_mic_level"] = self.on_mic_level
            try:
                assistant = self._factory(self.cfg, **factory_kwargs)
            except Exception as exc:  # noqa: BLE001 - surface startup errors in the UI
                message = f"{type(exc).__name__}: {exc}"
                print(f"[desktop] failed to start voice assistant: {message}", file=sys.stderr, flush=True)
                if not stop_event.is_set():
                    self._emit_state("error", message)
                if self.on_error is not None:
                    try:
                        self.on_error(message)
                    except Exception:  # noqa: BLE001
                        pass
                return
            if previous_agent is not None and hasattr(assistant, "agent"):
                try:
                    assistant.agent.adopt_session(previous_agent)
                except Exception:  # noqa: BLE001
                    pass
            previous_agent = None
            with self._pending_lock:
                pending_events = list(self._pending_parent_events)
                self._pending_parent_events.clear()
                pending_commands = list(self._pending_text_commands)
                self._pending_text_commands.clear()
            if pending_events and hasattr(assistant, "enqueue_parent_event"):
                for message in pending_events:
                    try:
                        assistant.enqueue_parent_event(message)
                    except Exception:  # noqa: BLE001
                        pass
            if pending_commands and hasattr(assistant, "enqueue_text_command"):
                for command in pending_commands:
                    try:
                        assistant.enqueue_text_command(command)
                    except Exception:  # noqa: BLE001
                        pass
            self._assistant = assistant
            if self.is_muted and hasattr(assistant, "set_muted"):
                try:
                    assistant.set_muted(True)
                except Exception:  # noqa: BLE001
                    pass
            reload_requested = False
            try:
                while not stop_event.is_set():
                    if self._paused.is_set():
                        self._emit_state("paused")
                        stop_event.wait(0.1)
                        continue
                    try:
                        assistant.run_once()
                    except Exception as exc:  # noqa: BLE001 - keep the service alive
                        message = f"{type(exc).__name__}: {exc}"
                        print(f"[desktop] voice loop error: {message}", file=sys.stderr, flush=True)
                        if not stop_event.is_set():
                            self._emit_state("error", message)
                        if self.on_error is not None:
                            try:
                                self.on_error(message)
                            except Exception:  # noqa: BLE001
                                pass
                        if stop_event.wait(1.0):
                            break
                        if not self._paused.is_set():
                            self._emit_state("waiting_wake")
                        continue
                    if getattr(assistant, "reload_requested", False):
                        reload_requested = True
                        break
            finally:
                self._assistant = None
                previous_agent = getattr(assistant, "agent", None) if reload_requested else None
                try:
                    close = getattr(assistant, "close", None)
                    if callable(close):
                        close()
                except Exception:  # noqa: BLE001
                    pass
            if stop_event.is_set():
                return
            if reload_requested:
                print("[desktop] settings changed; reloading voice assistant...", flush=True)
                if self.cfg.path:
                    try:
                        self.cfg = Config.load(self.cfg.path)
                    except Exception as exc:  # noqa: BLE001
                        message = f"Config reload failed: {exc}"
                        print(f"[desktop] {message}", file=sys.stderr, flush=True)
                        if self.on_error is not None:
                            try:
                                self.on_error(message)
                            except Exception:  # noqa: BLE001
                                pass
                    else:
                        if self.on_config_reloaded is not None:
                            try:
                                self.on_config_reloaded()
                            except Exception:  # noqa: BLE001
                                pass

    def _handle_emergency(self, action: str) -> None:
        """Handle emergency stop/shutdown/restart requests from voice or agent tools."""
        op = str(action or "").strip().lower()
        assistant = self._current_assistant()
        if op in {"shutdown", "restart"}:
            if self.child_manager is not None:
                try:
                    self.child_manager.cancel_all()
                except Exception:  # noqa: BLE001
                    pass
            try:
                from ..automation import cancel_all_automation_runs

                cancel_all_automation_runs(self.cfg.root)
            except Exception:  # noqa: BLE001
                pass
            if assistant is not None:
                try:
                    stop_playback = getattr(assistant, "_stop_playback", None)
                    if callable(stop_playback):
                        stop_playback()
                except Exception:  # noqa: BLE001
                    pass
            if self.on_emergency is not None:
                try:
                    self.on_emergency(op)
                except Exception:  # noqa: BLE001
                    pass
            return
        # stop_all: cancel background work and stop current playback/agent work.
        if self.child_manager is not None:
            try:
                self.child_manager.cancel_all()
            except Exception:  # noqa: BLE001
                pass
        try:
            from ..automation import cancel_all_automation_runs

            cancel_all_automation_runs(self.cfg.root)
        except Exception:  # noqa: BLE001
            pass
        if assistant is not None:
            try:
                stop_playback = getattr(assistant, "_stop_playback", None)
                if callable(stop_playback):
                    stop_playback()
            except Exception:  # noqa: BLE001
                pass

    def request_emergency(self, action: str) -> None:
        self._handle_emergency(action)

    def _emit_context_action(self, message: str) -> None:
        if self.on_context_action is not None:
            try:
                self.on_context_action(message)
            except Exception:  # noqa: BLE001
                pass

    def _current_assistant(self) -> Any:
        with self._lock:
            return self._assistant

    def speak_async(self, text: str, *, force: bool = False) -> bool:
        """Speak background/automation text when active user voice input has finished."""
        assistant = self._current_assistant()
        if assistant is None or not hasattr(assistant, "speak_when_idle"):
            return False

        def worker() -> None:
            try:
                assistant.speak_when_idle(text, force=force)
            except Exception as exc:  # noqa: BLE001 - speech must never break automation
                print(f"[desktop] background speech error: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)

        threading.Thread(target=worker, daemon=True, name="mydive-background-speech").start()
        return True

    def request_cancel(self) -> bool:
        """Cancel the current task/answer in the running voice assistant."""
        assistant = self._current_assistant()
        if assistant is None or not hasattr(assistant, "request_cancel"):
            return False
        try:
            assistant.request_cancel()
            return True
        except Exception:  # noqa: BLE001
            return False

    def transcribe_remote_audio(self, wav_bytes: bytes) -> str:
        """Transcribe phone-recorded WAV audio through the active voice assistant STT."""
        assistant = self._current_assistant()
        if assistant is None or not hasattr(assistant, "transcribe_remote_audio"):
            raise RuntimeError("voice assistant is not running")
        return assistant.transcribe_remote_audio(wav_bytes)

    def _run_context_action(self, label: str, action: Callable[[Any], str]) -> bool:
        assistant = self._current_assistant()
        agent = getattr(assistant, "agent", None) if assistant is not None else None
        if agent is None:
            self._emit_context_action(tr("Контекст недоступен: ассистент не запущен."))
            return False

        def worker() -> None:
            try:
                message = str(action(agent) or "")
            except Exception as exc:  # noqa: BLE001
                message = tr("Ошибка {}: {}: {}").format(label, type(exc).__name__, exc)
                print(f"[desktop] {message}", file=sys.stderr, flush=True)
            if message:
                self._emit_context_action(message)

        threading.Thread(target=worker, daemon=True, name="mydive-context-action").start()
        return True

    def clear_context(self) -> bool:
        return self._run_context_action(
            tr("очистки контекста"),
            lambda agent: str(agent.clear_context() or tr("Контекст сессии очищен.")),
        )

    def compact_context(self) -> bool:
        return self._run_context_action(
            tr("сжатия контекста"),
            lambda agent: str(agent.compact_context() or tr("Контекст сжат.")),
        )

    def pause(self) -> None:
        self._paused.set()
        self._emit_state("paused")

    def resume(self) -> None:
        if self._paused.is_set():
            self._paused.clear()
            self._emit_state("waiting_wake")

    def toggle_pause(self) -> bool:
        if self.is_paused:
            self.resume()
            return False
        self.pause()
        return True

    def stop(self, timeout: float = 5.0) -> None:
        with self._lock:
            event = self._stop_event
            self._stop_event = None
            thread = self._thread
        if event is not None:
            event.set()
        self._paused.clear()
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=timeout)

    def restart(self, cfg: Config | None = None) -> None:
        with self._lock:
            if cfg is not None:
                self.cfg = cfg
        # Do not hold _lock while stop() joins the worker: the worker calls
        # is_muted()/set_muted() which acquire the same lock, so holding it would
        # deadlock until the join timeout and prevent the replacement assistant
        # from starting.
        self.stop()
        self.start()
