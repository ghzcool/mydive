"""Standalone MVP: continuous listening with Silero pause segmentation, Whisper CPU and a text LLM gate.

Pipeline:
    microphone -> Silero VAD frames -> pause-based speech segment
    -> faster-whisper small on CPU -> local text LLM -> command / ignore

Audio is cut only when a voice pause lasts at least ``--pause-ms`` (no timer-based
random cuts). Commands that would be sent to MyDive are printed on screen.

Run:
    uv run python scripts/ambient_whisper_mvp.py
    uv run python scripts/ambient_whisper_mvp.py --wav sample.wav
"""

from __future__ import annotations

import argparse
import atexit
import collections
import ctypes
import glob
import io
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import wave
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

import httpx
import numpy as np

SAMPLE_RATE = 16000
FRAME_SIZE = 512  # 32 ms at 16 kHz, Silero VAD v6 frame
VAD_CONTEXT_SIZE = 64
DEFAULT_LLM_URL = "https://opencode.ai/inference/go/openai/v1"
DEFAULT_LLM_MODEL_NAME = "deepseek-v4.1-flash"
DEFAULT_LLM_API_KEY_ENV = "OPENCODE_API_KEY"
DEFAULT_LLM_PORT = 8098
LOCAL_LLM_MODEL = "Qwen3-4B-Instruct-2507-Q4_K_S.gguf"

SYSTEM_PROMPT = """Ты — текстовый фильтр-сторож голосового ассистента MyDive.
Тебе дают текст, распознанный из фоновой речи в комнате. Реши, содержит ли этот текст команду или запрос, который человек адресует именно голосовому ассистенту MyDive.

Реагировать (is_command=true) нужно только если:
- человек прямо обращается к ассистенту по имени: "Компьютер, ...", "MyDive, ...", "Ассистент, ...";
- ИЛИ человек произносит явную цифровую/информационную команду или вопрос, который может выполнить только ассистент: "поставь таймер на 10 минут", "найди в интернете...", "запомни...", "открой браузер", "включи музыку", "что ты умеешь", "какая сегодня погода", "продолжай", "повтори".

Игнорировать (is_command=false):
- разговоры двух или более людей между собой;
- бытовые просьбы к человеку рядом, даже в повелительной форме: "передай соль", "закрой окно", "выключи свет", "громче", "иди сюда";
- речь из телевизора, видео, музыки, подкаста или телефона;
- фразы не по адресу, обрывки, бормотание, кашель, шум, тишина;
- речь самого ассистента;
- если сомневаешься или нет явного обращения/цифрового действия — выбирай false.

Примеры:
- "Компьютер, открой браузер" -> true
- "Поставь таймер на 10 минут" -> true
- "Какая сегодня погода?" -> true
- "Запомни, что я люблю зелёный чай" -> true
- "Передай мне соль, пожалуйста" -> false
- "Закрой окно, а то холодно" -> false
- "В следующем выпуске новостей мы расскажем о погоде" -> false
- "Громче" -> false

Верни только JSON-объект:
{
  "is_command": true или false,
  "command": "готовая команда для MyDive без обращения Компьютер/MyDive (пустая строка, если is_command=false)",
  "confidence": число от 0 до 1,
  "reason": "короткое объяснение решения на русском"
}"""

JSON_SCHEMA = {
    "type": "object",
    "properties": {
        "is_command": {"type": "boolean", "description": "true только для явной команды или запроса к MyDive"},
        "command": {"type": "string", "description": "Команда для MyDive без обращения; пустая строка если false"},
        "confidence": {"type": "number", "description": "Уверенность от 0 до 1"},
        "reason": {"type": "string", "description": "Короткое объяснение на русском"},
    },
    "required": ["is_command", "command", "confidence", "reason"],
    "additionalProperties": False,
}

_ADDRESS_PREFIX_RE = re.compile(
    r"^\s*(?:компьютер|my\s*dive|май\s*dive|майдав|ассистент|джарвис)\b[\s,:!—–\-]*",
    flags=re.IGNORECASE,
)
_INSTRUCTION_MARKERS = (
    "is_command",
    "json",
    "готовая команда",
    "пустая строка",
    "команда для mydive",
    "транскрипция",
    "верни только",
    "поле command",
    "инструкц",
)


def _log(message: str) -> None:
    print(message, flush=True)


def load_dotenv(path: Path) -> None:
    """Load simple KEY=VALUE lines into os.environ without overriding existing values."""
    if not path.is_file():
        return
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except Exception:  # noqa: BLE001 - .env must never break the listener
        return
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        key, value = line.split("=", 1)
        key = key.strip()
        if not key or not re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", key):
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        os.environ.setdefault(key, value)


def _now_stamp() -> str:
    return time.strftime("%H:%M:%S")


def sanitize_command(raw_command: str, transcript: str) -> str:
    """Keep only the spoken command; fall back to transcript if the model echoed instructions."""
    command = " ".join(str(raw_command or "").strip().strip('"\'').split())
    transcript = str(transcript or "").strip()
    lower = command.lower()
    looks_like_instruction = (
        not command
        or any(marker in lower for marker in _INSTRUCTION_MARKERS)
        or (transcript and len(command) > max(80, len(transcript) * 2 + 40))
    )
    if looks_like_instruction:
        command = transcript
    command = _ADDRESS_PREFIX_RE.sub("", command).strip()
    if command and command[-1] in ",;:":
        command = command[:-1].rstrip()
    return command


def parse_decision(content: str) -> dict[str, Any]:
    text = content.strip()
    text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\s*```$", "", text)
    parsed: dict[str, Any] | None = None
    try:
        value = json.loads(text)
        if isinstance(value, dict):
            parsed = value
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", text, flags=re.DOTALL)
        if match:
            try:
                value = json.loads(match.group(0))
                if isinstance(value, dict):
                    parsed = value
            except json.JSONDecodeError:
                parsed = None
    if parsed is None:
        return {
            "is_command": False,
            "command": "",
            "confidence": 0.0,
            "reason": f"Не удалось разобрать JSON модели: {text[:200]}",
            "parse_error": True,
        }
    confidence = parsed.get("confidence", 0.0)
    try:
        confidence = max(0.0, min(1.0, float(confidence)))
    except (TypeError, ValueError):
        confidence = 0.0
    is_command = parsed.get("is_command", False)
    if isinstance(is_command, str):
        is_command = is_command.strip().lower() in {"true", "1", "yes", "да"}
    else:
        is_command = bool(is_command)
    return {
        "is_command": is_command,
        "command": str(parsed.get("command") or "").strip(),
        "confidence": confidence,
        "reason": str(parsed.get("reason") or "").strip(),
    }


def read_wav_mono(path: Path) -> tuple[np.ndarray, int]:
    with wave.open(str(path), "rb") as wf:
        channels = wf.getnchannels()
        width = wf.getsampwidth()
        rate = wf.getframerate()
        frames = wf.readframes(wf.getnframes())
    if width == 2:
        data = np.frombuffer(frames, dtype=np.int16).astype(np.float32) / 32768.0
    elif width == 4:
        data = np.frombuffer(frames, dtype=np.int32).astype(np.float32) / 2147483648.0
    elif width == 1:
        data = (np.frombuffer(frames, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
    else:
        raise ValueError(f"Unsupported WAV sample width: {width} bytes")
    if channels > 1:
        data = data.reshape(-1, channels).mean(axis=1)
    return data.astype(np.float32), rate


def resample_linear(samples: np.ndarray, source_rate: int, target_rate: int) -> np.ndarray:
    if source_rate == target_rate or samples.size == 0:
        return samples.astype(np.float32)
    duration = samples.size / float(source_rate)
    target_count = max(1, int(round(duration * target_rate)))
    x_old = np.linspace(0.0, 1.0, num=samples.size, endpoint=False)
    x_new = np.linspace(0.0, 1.0, num=target_count, endpoint=False)
    return np.interp(x_new, x_old, samples).astype(np.float32)


def find_llama_server(explicit: str | None = None) -> Path:
    candidates: list[Path] = []
    if explicit:
        candidates.append(Path(explicit))
    env_path = os.environ.get("LLAMA_SERVER")
    if env_path:
        candidates.append(Path(env_path))
    which = shutil.which("llama-server") or shutil.which("llama-server.exe")
    if which:
        candidates.append(Path(which))
    home = Path.home()
    for pattern in (
        home / "Applications" / "llama-*" / "llama-server.exe",
        Path("C:/llama.cpp") / "build" / "bin" / "*" / "llama-server.exe",
        Path("C:/llama.cpp") / "llama-server.exe",
    ):
        for found in glob.glob(str(pattern)):
            candidates.append(Path(found))
    for candidate in candidates:
        if candidate.is_file():
            return candidate.resolve()
    raise FileNotFoundError(
        "llama-server not found. Pass --llama-server PATH or set LLAMA_SERVER."
    )


def default_llm_model_path(root: Path) -> Path:
    candidates = [
        root / "models" / LOCAL_LLM_MODEL,
        Path(os.environ.get("LOCALAPPDATA", "")) / "MyDive" / "models" / LOCAL_LLM_MODEL,
    ]
    for candidate in candidates:
        if candidate.is_file():
            return candidate.resolve()
    return candidates[0]


class LlamaServer:
    """Owns a local text-only llama-server process for the Qwen3-4B gate."""

    def __init__(
        self,
        server_exe: Path,
        model_path: Path,
        *,
        port: int = DEFAULT_LLM_PORT,
        ctx_size: int = 2048,
        gpu_layers: str = "auto",
        fit_target_mb: int | None = None,
        log_path: Path | None = None,
    ) -> None:
        self.server_exe = server_exe
        self.model_path = model_path
        self.port = port
        self.ctx_size = ctx_size
        self.gpu_layers = gpu_layers
        self.fit_target_mb = fit_target_mb
        self.log_path = log_path
        self.process: subprocess.Popen[bytes] | None = None
        self._started_by_us = False
        self._job_handle: int | None = None
        self.base_url = f"http://127.0.0.1:{port}"
        self.marker = model_path.name.lower()

    def is_healthy(self) -> bool:
        try:
            response = httpx.get(f"{self.base_url}/health", timeout=2.0)
            return response.status_code == 200
        except Exception:  # noqa: BLE001
            return False

    @staticmethod
    def _assign_to_kill_on_close_job(process: subprocess.Popen[bytes]) -> int | None:
        if os.name != "nt":
            return None
        try:
            from ctypes import wintypes

            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

            class IO_COUNTERS(ctypes.Structure):
                _fields_ = [
                    ("ReadOperationCount", ctypes.c_ulonglong),
                    ("WriteOperationCount", ctypes.c_ulonglong),
                    ("OtherOperationCount", ctypes.c_ulonglong),
                    ("ReadTransferCount", ctypes.c_ulonglong),
                    ("WriteTransferCount", ctypes.c_ulonglong),
                    ("OtherTransferCount", ctypes.c_ulonglong),
                ]

            class JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
                _fields_ = [
                    ("PerProcessUserTimeLimit", ctypes.c_longlong),
                    ("PerJobUserTimeLimit", ctypes.c_longlong),
                    ("LimitFlags", wintypes.DWORD),
                    ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t),
                    ("ActiveProcessLimit", wintypes.DWORD),
                    ("Affinity", ctypes.c_size_t),
                    ("PriorityClass", wintypes.DWORD),
                    ("SchedulingClass", wintypes.DWORD),
                ]

            class JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
                _fields_ = [
                    ("BasicLimitInformation", JOBOBJECT_BASIC_LIMIT_INFORMATION),
                    ("IoInfo", IO_COUNTERS),
                    ("ProcessMemoryLimit", ctypes.c_size_t),
                    ("JobMemoryLimit", ctypes.c_size_t),
                    ("PeakProcessMemoryUsed", ctypes.c_size_t),
                    ("PeakJobMemoryUsed", ctypes.c_size_t),
                ]

            kernel32.CreateJobObjectW.restype = wintypes.HANDLE
            kernel32.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
            job = kernel32.CreateJobObjectW(None, None)
            if not job:
                return None
            info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
            info.BasicLimitInformation.LimitFlags = 0x2000
            kernel32.SetInformationJobObject.argtypes = [
                wintypes.HANDLE,
                ctypes.c_int,
                wintypes.LPVOID,
                wintypes.DWORD,
            ]
            if not kernel32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)):
                kernel32.CloseHandle(job)
                return None
            kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
            if not kernel32.AssignProcessToJobObject(job, wintypes.HANDLE(int(process._handle))):
                kernel32.CloseHandle(job)
                return None
            return int(job)
        except Exception:  # noqa: BLE001
            return None

    def _stop_stale_server_on_port(self) -> None:
        if not self.is_healthy():
            return
        try:
            import psutil
        except ImportError as exc:
            raise RuntimeError(f"Порт {self.port} занят. Освободите его или используйте --llm-url.") from exc
        pid: int | None = None
        try:
            for conn in psutil.net_connections(kind="tcp"):
                if (
                    conn.laddr
                    and conn.laddr.port == self.port
                    and conn.status == psutil.CONN_LISTEN
                    and conn.pid
                ):
                    pid = conn.pid
                    break
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError(f"Порт {self.port} занят; не удалось найти процесс: {exc}") from exc
        if pid is None:
            raise RuntimeError(f"Порт {self.port} занят. Освободите его или используйте --llm-url.")
        try:
            proc = psutil.Process(pid)
            cmdline = " ".join(proc.cmdline()).lower()
            name = proc.name().lower()
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError(f"Не удалось проверить процесс на порту {self.port}: {exc}") from exc
        if "llama-server" not in name and "llama-server" not in cmdline:
            raise RuntimeError(f"Порт {self.port} занят другим процессом: {name} (pid={pid}).")
        if self.marker not in cmdline and "qwen3-4b" not in cmdline:
            raise RuntimeError(
                f"На порту {self.port} работает другой llama-server (pid={pid}); "
                "укажите другой --llm-port или используйте --llm-url."
            )
        _log(f"Найден старый llama-server (pid={pid}), останавливаю...")
        proc.terminate()
        try:
            proc.wait(timeout=8)
        except Exception:  # noqa: BLE001
            proc.kill()
            proc.wait(timeout=5)
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline and self.is_healthy():
            time.sleep(0.3)
        if self.is_healthy():
            raise RuntimeError(f"Не удалось освободить порт {self.port}")

    def _close_job(self) -> None:
        handle = self._job_handle
        self._job_handle = None
        if handle and os.name == "nt":
            try:
                kernel32 = ctypes.WinDLL("kernel32")
                kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
                kernel32.CloseHandle(ctypes.c_void_p(handle))
            except Exception:  # noqa: BLE001
                pass

    def start(self, startup_timeout_s: float = 180.0) -> None:
        self._stop_stale_server_on_port()
        log_handle = None
        if self.log_path:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            log_handle = open(self.log_path, "wb")
        cmd = [
            str(self.server_exe),
            "-m",
            str(self.model_path),
            "--host",
            "127.0.0.1",
            "--port",
            str(self.port),
            "-c",
            str(self.ctx_size),
            "-ngl",
            str(self.gpu_layers),
            "--jinja",
            "--no-webui",
            "-rea",
            "off",
        ]
        if self.fit_target_mb is not None:
            cmd += ["--fit-target", str(self.fit_target_mb)]
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        _log(f"Запускаю локальную LLM {self.model_path.name} (порт {self.port})...")
        self.process = subprocess.Popen(
            cmd,
            stdout=log_handle if log_handle is not None else subprocess.DEVNULL,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            creationflags=creationflags,
        )
        self._started_by_us = True
        self._job_handle = self._assign_to_kill_on_close_job(self.process)
        atexit.register(self.stop)
        deadline = time.monotonic() + startup_timeout_s
        while time.monotonic() < deadline:
            if self.process.poll() is not None:
                tail = self._read_log_tail()
                raise RuntimeError(f"llama-server завершился с кодом {self.process.returncode}.\n{tail}")
            if self.is_healthy():
                _log("LLM готова.")
                return
            time.sleep(0.5)
        self.stop()
        raise TimeoutError("llama-server не стал готов за отведённое время")

    def _read_log_tail(self, lines: int = 20) -> str:
        if not self.log_path or not self.log_path.is_file():
            return ""
        try:
            content = self.log_path.read_text(encoding="utf-8", errors="replace").splitlines()
            return "\n".join(content[-lines:])
        except Exception:  # noqa: BLE001
            return ""

    def stop(self) -> None:
        process = self.process
        self.process = None
        if not self._started_by_us or process is None:
            self._close_job()
            return
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=8)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
        self._close_job()
        self._started_by_us = False


class TextJudge:
    """Text-only command/ignore classifier using an OpenAI-compatible LLM endpoint."""

    def __init__(
        self,
        base_url: str,
        model_name: str = DEFAULT_LLM_MODEL_NAME,
        *,
        api_key: str | None = None,
        reasoning_effort: str | None = None,
        timeout_s: float = 90.0,
    ) -> None:
        base_url = base_url.rstrip("/")
        if base_url.endswith("/v1"):
            base_url = base_url[:-3]
        headers = {"User-Agent": "mydive/0.1"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        if "opencode.ai" in base_url:
            headers["x-opencode-session"] = "ambient-whisper-mvp"
        self.client = httpx.Client(
            base_url=base_url,
            headers=headers,
            timeout=httpx.Timeout(connect=10.0, read=timeout_s, write=30.0, pool=10.0),
        )
        self.model_name = model_name
        self.reasoning_effort = (reasoning_effort or "").strip()

    def close(self) -> None:
        self.client.close()

    def classify(self, text: str) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": self.model_name,
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {
                    "role": "user",
                    "content": f"Распознанный текст из комнаты:\n{text}",
                },
            ],
            "temperature": 0,
            "max_tokens": 160,
            "response_format": {
                "type": "json_schema",
                "json_schema": {
                    "name": "ambient_decision",
                    "strict": True,
                    "schema": JSON_SCHEMA,
                },
            },
        }
        if self.reasoning_effort:
            payload["reasoning_effort"] = self.reasoning_effort
        response = self.client.post("/v1/chat/completions", json=payload)
        if response.status_code == 400 and "response_format" in payload:
            payload.pop("response_format", None)
            response = self.client.post("/v1/chat/completions", json=payload)
        if response.status_code == 400 and "reasoning_effort" in payload:
            payload.pop("reasoning_effort", None)
            response = self.client.post("/v1/chat/completions", json=payload)
        response.raise_for_status()
        data = response.json()
        content = data["choices"][0]["message"]["content"]
        if isinstance(content, list):
            content = "".join(
                str(part.get("text", "")) if isinstance(part, dict) else str(part)
                for part in content
            )
        return parse_decision(str(content))


class WhisperTranscriber:
    def __init__(
        self,
        *,
        model_name: str = "small",
        download_root: Path,
        device: str = "cpu",
        compute_type: str = "int8",
        language: str = "ru",
        beam_size: int = 5,
    ) -> None:
        try:
            from mydive.stt.compat import ensure_pyav_compat

            ensure_pyav_compat()
        except Exception:  # noqa: BLE001 - optional compatibility shim
            pass
        from faster_whisper import WhisperModel

        self.language = language or None
        self.beam_size = beam_size
        _log(f"Загружаю faster-whisper {model_name} ({device}, {compute_type})...")
        self.model = WhisperModel(
            model_name,
            device=device,
            compute_type=compute_type,
            download_root=str(download_root),
        )

    def transcribe(self, samples: np.ndarray) -> str:
        segments, _info = self.model.transcribe(
            samples.astype(np.float32),
            language=self.language,
            beam_size=self.beam_size,
            vad_filter=False,
            condition_on_previous_text=False,
            without_timestamps=True,
            temperature=0.0,
        )
        parts: list[str] = []
        for seg in segments:
            text = str(seg.text or "").strip()
            if not text:
                continue
            no_speech = float(getattr(seg, "no_speech_prob", 0.0) or 0.0)
            logprob = float(getattr(seg, "avg_logprob", 0.0) or 0.0)
            if no_speech > 0.75 and logprob < -0.8:
                continue
            parts.append(text)
        return " ".join(" ".join(parts).split()).strip()


class StreamingSileroVad:
    """Streaming Silero VAD v6 from the faster-whisper package (CPU ONNX)."""

    def __init__(self) -> None:
        import onnxruntime
        from faster_whisper.utils import get_assets_path

        path = Path(get_assets_path()) / "silero_vad_v6.onnx"
        if not path.is_file():
            raise RuntimeError(f"Silero VAD model not found: {path}")
        opts = onnxruntime.SessionOptions()
        opts.inter_op_num_threads = 1
        opts.intra_op_num_threads = 1
        opts.enable_cpu_mem_arena = False
        opts.log_severity_level = 4
        self.session = onnxruntime.InferenceSession(
            str(path), providers=["CPUExecutionProvider"], sess_options=opts
        )
        self.h = np.zeros((1, 1, 128), dtype=np.float32)
        self.c = np.zeros((1, 1, 128), dtype=np.float32)
        self.context = np.zeros((1, VAD_CONTEXT_SIZE), dtype=np.float32)

    def reset(self) -> None:
        self.h = np.zeros((1, 1, 128), dtype=np.float32)
        self.c = np.zeros((1, 1, 128), dtype=np.float32)
        self.context = np.zeros((1, VAD_CONTEXT_SIZE), dtype=np.float32)

    def prob(self, frame: np.ndarray) -> float:
        data = np.asarray(frame, dtype=np.float32).reshape(-1)
        if data.size != FRAME_SIZE:
            raise ValueError(f"Silero VAD frame must have {FRAME_SIZE} samples, got {data.size}")
        x = np.concatenate([self.context, data.reshape(1, FRAME_SIZE)], axis=1)
        output, self.h, self.c = self.session.run(
            None, {"input": x, "h": self.h, "c": self.c}
        )
        self.context = data[-VAD_CONTEXT_SIZE:].reshape(1, VAD_CONTEXT_SIZE).copy()
        return float(np.asarray(output).reshape(-1)[0])


@dataclass
class SpeechSegment:
    samples: np.ndarray
    duration_s: float
    queued_at: float


class PauseSegmenter:
    """Split 16 kHz audio into utterances by voice-pause duration (Silero VAD).

    No timer-based max length cut is applied: a segment ends only when consecutive
    frames stay below the silence threshold for at least ``pause_ms``.
    """

    def __init__(
        self,
        *,
        prob_fn: Callable[[np.ndarray], float] | None = None,
        sample_rate: int = SAMPLE_RATE,
        frame_size: int = FRAME_SIZE,
        threshold: float = 0.5,
        neg_threshold: float | None = None,
        pause_ms: int = 700,
        min_speech_ms: int = 200,
        pre_roll_ms: int = 320,
        speech_pad_ms: int = 250,
    ) -> None:
        self.sample_rate = sample_rate
        self.frame_size = frame_size
        self.threshold = threshold
        self.neg_threshold = (
            float(neg_threshold)
            if neg_threshold is not None
            else max(threshold - 0.15, 0.01)
        )
        self.pause_samples = max(1, int(sample_rate * pause_ms / 1000))
        self.min_speech_samples = max(1, int(sample_rate * min_speech_ms / 1000))
        self.pad_samples = max(0, int(sample_rate * speech_pad_ms / 1000))
        self.pre_roll_frames = max(1, int(pre_roll_ms / (1000 * frame_size / sample_rate)))
        self._prob = prob_fn or StreamingSileroVad().prob
        self._recent: collections.deque[tuple[int, np.ndarray, float]] = collections.deque(
            maxlen=self.pre_roll_frames
        )
        self._active_frames: list[tuple[int, np.ndarray, float]] = []
        self._processed_samples = 0
        self._last_voice_end = 0
        self._active = False
        self._buffer = np.zeros(0, dtype=np.float32)

    def reset(self) -> None:
        self._recent.clear()
        self._active_frames = []
        self._processed_samples = 0
        self._last_voice_end = 0
        self._active = False
        self._buffer = np.zeros(0, dtype=np.float32)

    def feed_samples(self, samples: np.ndarray) -> list[SpeechSegment]:
        samples = np.asarray(samples, dtype=np.float32).reshape(-1)
        if samples.size:
            self._buffer = (
                samples.copy()
                if self._buffer.size == 0
                else np.concatenate([self._buffer, samples])
            )
        output: list[SpeechSegment] = []
        while self._buffer.size >= self.frame_size:
            frame = self._buffer[: self.frame_size].copy()
            self._buffer = self._buffer[self.frame_size :]
            segment = self.feed_frame(frame)
            if segment is not None:
                output.append(segment)
        return output

    def feed_frame(self, frame: np.ndarray) -> SpeechSegment | None:
        frame = np.asarray(frame, dtype=np.float32).reshape(-1)
        if frame.size != self.frame_size:
            raise ValueError(f"Expected frame size {self.frame_size}, got {frame.size}")
        prob = float(self._prob(frame))
        start = self._processed_samples
        self._processed_samples += frame.size
        self._recent.append((start, frame.copy(), prob))

        if not self._active:
            if prob < self.threshold:
                return None
            self._active = True
            self._active_frames = list(self._recent)
            self._last_voice_end = self._processed_samples
            return None

        self._active_frames.append((start, frame.copy(), prob))
        if prob >= self.neg_threshold:
            self._last_voice_end = self._processed_samples
        elif self._processed_samples - self._last_voice_end >= self.pause_samples:
            return self._finish()
        return None

    def flush(self) -> SpeechSegment | None:
        """Finish an utterance at end of a finite WAV input."""
        if not self._active:
            return None
        return self._finish()

    def _finish(self) -> SpeechSegment | None:
        frames = self._active_frames
        self._active = False
        self._active_frames = []
        if not frames:
            return None
        cut_end = min(self._processed_samples, self._last_voice_end + self.pad_samples)
        selected: list[tuple[np.ndarray, float]] = []
        for start, frame, prob in frames:
            if start >= cut_end:
                break
            end = start + frame.size
            if end <= cut_end:
                selected.append((frame, prob))
            else:
                take = cut_end - start
                if take > 0:
                    selected.append((frame[:take], prob))
                break
        if not selected:
            return None
        voiced_samples = sum(frame.size for frame, prob in selected if prob >= self.neg_threshold)
        if voiced_samples < self.min_speech_samples:
            return None
        audio = np.concatenate([frame for frame, _prob in selected])
        return SpeechSegment(
            samples=audio.astype(np.float32, copy=False),
            duration_s=audio.size / float(self.sample_rate),
            queued_at=time.monotonic(),
        )


def _print_decision(
    transcript: str,
    decision: dict[str, Any],
    *,
    duration_s: float,
    stt_s: float,
    llm_s: float,
    min_confidence: float,
    show_ignored: bool,
) -> bool:
    command = sanitize_command(str(decision.get("command") or ""), transcript)
    accepted = bool(
        decision.get("is_command")
        and float(decision.get("confidence", 0.0)) >= min_confidence
        and command
    )
    stamp = _now_stamp()
    confidence = float(decision.get("confidence", 0.0))
    reason = str(decision.get("reason") or "—")
    if accepted:
        _log("")
        _log(
            f"[{stamp}] ✅ КОМАНДА для MyDive (уверенность {confidence:.2f})"
        )
        _log(f"    Распознано: {transcript}")
        _log(f"    Голос {duration_s:.2f} с · STT {stt_s:.2f} с · LLM {llm_s:.2f} с")
        _log(f"    Причина:    {reason}")
        _log(f"    >>> В MyDive: {command}")
        _log("")
    elif show_ignored:
        _log(
            f"[{stamp}] · игнор ({confidence:.2f}) «{transcript or '—'}» "
            f"[голос {duration_s:.2f} с, STT {stt_s:.2f} с, LLM {llm_s:.2f} с] — {reason}"
        )
    return accepted


def process_segment(
    segment: SpeechSegment,
    transcriber: WhisperTranscriber,
    judge: TextJudge,
    *,
    min_confidence: float,
    show_ignored: bool,
) -> None:
    t_stt = time.monotonic()
    try:
        transcript = transcriber.transcribe(segment.samples)
    except Exception as exc:  # noqa: BLE001
        if show_ignored:
            _log(f"[{_now_stamp()}] · ошибка STT: {exc}")
        return
    stt_s = time.monotonic() - t_stt
    if not transcript:
        if show_ignored:
            _log(
                f"[{_now_stamp()}] · пусто/не речь после Whisper "
                f"(голос {segment.duration_s:.2f} с, STT {stt_s:.2f} с)"
            )
        return
    t_llm = time.monotonic()
    try:
        decision = judge.classify(transcript)
    except Exception as exc:  # noqa: BLE001
        decision = {
            "is_command": False,
            "command": "",
            "confidence": 0.0,
            "reason": f"Ошибка LLM: {exc}",
        }
    llm_s = time.monotonic() - t_llm
    _print_decision(
        transcript,
        decision,
        duration_s=segment.duration_s,
        stt_s=stt_s,
        llm_s=llm_s,
        min_confidence=min_confidence,
        show_ignored=show_ignored,
    )


def _worker(
    work_queue: "queue.Queue[SpeechSegment | None]",
    transcriber: WhisperTranscriber,
    judge: TextJudge,
    stop_event: threading.Event,
    *,
    min_confidence: float,
    show_ignored: bool,
) -> None:
    while not stop_event.is_set():
        try:
            segment = work_queue.get(timeout=0.25)
        except queue.Empty:
            continue
        if segment is None:
            break
        process_segment(
            segment,
            transcriber,
            judge,
            min_confidence=min_confidence,
            show_ignored=show_ignored,
        )


def run_wav_files(
    args: argparse.Namespace,
    transcriber: WhisperTranscriber,
    judge: TextJudge,
) -> int:
    for wav_path in args.wav:
        path = Path(wav_path)
        samples, rate = read_wav_mono(path)
        samples = resample_linear(samples, rate, SAMPLE_RATE)
        _log(f"WAV: {path} ({samples.size / SAMPLE_RATE:.2f} с, {rate} Гц)")
        segmenter = PauseSegmenter(
            threshold=args.threshold,
            neg_threshold=args.neg_threshold,
            pause_ms=args.pause_ms,
            min_speech_ms=args.min_speech_ms,
            pre_roll_ms=args.pre_roll_ms,
            speech_pad_ms=args.speech_pad_ms,
        )
        segments: list[SpeechSegment] = []
        # Feed in 512-sample frames and append silence so a final utterance finishes by pause.
        segments.extend(segmenter.feed_samples(samples))
        silence = np.zeros(int(SAMPLE_RATE * max(args.pause_ms, 1) / 1000) + FRAME_SIZE * 2)
        segments.extend(segmenter.feed_samples(silence))
        # flush only if the WAV ended during active speech without enough trailing silence
        tail = segmenter.flush()
        if tail is not None:
            segments.append(tail)
        if not segments:
            _log("  Сегментов речи по паузам не найдено.")
            continue
        for index, segment in enumerate(segments, 1):
            _log(f"  Сегмент {index}: {segment.duration_s:.2f} с")
            process_segment(
                segment,
                transcriber,
                judge,
                min_confidence=args.min_confidence,
                show_ignored=args.show_ignored,
            )
    return 0


def run_live(
    args: argparse.Namespace,
    transcriber: WhisperTranscriber,
    judge: TextJudge,
) -> int:
    import sounddevice as sd

    try:
        info = sd.query_devices(args.device, kind="input")
    except Exception as exc:  # noqa: BLE001
        _log(f"Не удалось выбрать микрофон: {exc}")
        return 2
    _log(f"Микрофон: {info.get('name', args.device)}")
    _log(
        f"VAD: Silero, порог {args.threshold:.2f}/{args.neg_threshold if args.neg_threshold is not None else max(args.threshold - 0.15, 0.01):.2f}, "
        f"пауза {args.pause_ms} мс, pre-roll {args.pre_roll_ms} мс, min-речь {args.min_speech_ms} мс"
    )
    _log("Резание только по голосовой паузе; таймерного обрезания нет.")
    _log("Ctrl+C — остановить.")
    _log("")

    segmenter = PauseSegmenter(
        threshold=args.threshold,
        neg_threshold=args.neg_threshold,
        pause_ms=args.pause_ms,
        min_speech_ms=args.min_speech_ms,
        pre_roll_ms=args.pre_roll_ms,
        speech_pad_ms=args.speech_pad_ms,
    )
    audio_queue: "queue.Queue[np.ndarray]" = queue.Queue(maxsize=400)
    work_queue: "queue.Queue[SpeechSegment | None]" = queue.Queue(maxsize=6)
    stop_event = threading.Event()

    def callback(indata: np.ndarray, frames: int, time_info: Any, status: Any) -> None:
        if status:
            _log(f"[audio] {status}")
        samples = np.asarray(indata, dtype=np.float32).reshape(-1).copy()
        try:
            audio_queue.put_nowait(samples)
        except queue.Full:
            pass

    worker = threading.Thread(
        target=_worker,
        args=(work_queue, transcriber, judge, stop_event),
        kwargs={"min_confidence": args.min_confidence, "show_ignored": args.show_ignored},
        daemon=True,
    )
    worker.start()
    stream = None
    deadline = time.monotonic() + args.seconds if args.seconds > 0 else None
    try:
        stream = sd.InputStream(
            samplerate=SAMPLE_RATE,
            blocksize=FRAME_SIZE,
            channels=1,
            dtype="float32",
            device=args.device,
            callback=callback,
        )
        stream.start()
        _log("Слушаю...")
        while not stop_event.is_set():
            if deadline is not None and time.monotonic() >= deadline:
                _log("Таймер остановки истёк, выключаюсь.")
                break
            try:
                block = audio_queue.get(timeout=0.5)
            except queue.Empty:
                continue
            for segment in segmenter.feed_samples(block):
                _log(
                    f"[{_now_stamp()}] Речь {segment.duration_s:.2f} с "
                    "→ Whisper (CPU) → LLM..."
                )
                try:
                    work_queue.put_nowait(segment)
                except queue.Full:
                    _log("  (очередь занята — фрагмент пропущен)")
    except KeyboardInterrupt:
        _log("\nОстановка...")
    finally:
        stop_event.set()
        if stream is not None:
            try:
                stream.stop()
                stream.close()
            except Exception:  # noqa: BLE001
                pass
        try:
            work_queue.put(None, timeout=1.0)
        except queue.Full:
            pass
        worker.join(timeout=5.0)
    return 0


def build_parser() -> argparse.ArgumentParser:
    root = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(
        description=(
            "Standalone MVP: Silero pause segmentation + faster-whisper small on CPU "
            "+ LLM gate (OpenCode Go deepseek-v4.1-flash by default). "
            "Prints commands that would go to MyDive."
        )
    )
    parser.add_argument("--wav", action="append", default=[], help="WAV file(s) to process and exit")
    parser.add_argument("--device", type=int, default=None, help="Microphone device index")
    parser.add_argument("--list-devices", action="store_true")
    parser.add_argument("--seconds", type=float, default=0.0, help="Stop after N seconds (0 = unlimited)")
    parser.add_argument("--min-confidence", type=float, default=0.80)
    parser.add_argument("--hide-ignored", dest="show_ignored", action="store_false")
    parser.set_defaults(show_ignored=True)

    vad = parser.add_argument_group("VAD / pause segmentation")
    vad.add_argument("--threshold", type=float, default=0.5, help="Silero speech threshold")
    vad.add_argument("--neg-threshold", type=float, default=None, help="Silero silence threshold")
    vad.add_argument("--pause-ms", type=int, default=700, help="Voice pause duration that ends an utterance")
    vad.add_argument("--min-speech-ms", type=int, default=200)
    vad.add_argument("--pre-roll-ms", type=int, default=320)
    vad.add_argument("--speech-pad-ms", type=int, default=250)

    whisper = parser.add_argument_group("faster-whisper (CPU)")
    whisper.add_argument("--whisper-model", default="small")
    whisper.add_argument("--whisper-device", default="cpu")
    whisper.add_argument("--whisper-compute-type", default="int8")
    whisper.add_argument("--whisper-download-root", default=str(root / "models" / "whisper"))
    whisper.add_argument("--language", default="ru")
    whisper.add_argument("--beam-size", type=int, default=5)

    llm = parser.add_argument_group("text LLM gate")
    llm.add_argument("--llm-url", default=DEFAULT_LLM_URL, help="OpenAI-compatible API base URL")
    llm.add_argument("--llm-model-name", default=DEFAULT_LLM_MODEL_NAME)
    llm.add_argument("--llm-api-key-env", default=DEFAULT_LLM_API_KEY_ENV)
    llm.add_argument(
        "--llm-reasoning",
        default="none",
        help="reasoning_effort value (default none; empty string = omit)",
    )
    llm.add_argument(
        "--llm-local",
        action="store_true",
        help="Use local Qwen3-4B llama-server instead of the cloud API",
    )
    llm.add_argument("--llm-model", default=None, help="Local GGUF model path (with --llm-local)")
    llm.add_argument("--llama-server", default=None, help="Path to llama-server.exe (with --llm-local)")
    llm.add_argument("--llm-port", type=int, default=DEFAULT_LLM_PORT)
    llm.add_argument("--llm-ctx-size", type=int, default=2048)
    llm.add_argument("--llm-gpu-layers", default="auto")
    llm.add_argument("--llm-fit-target", type=int, default=None, metavar="MB")
    llm.add_argument("--llm-log", default=str(root / "logs" / "ambient-whisper-llm.log"))
    return parser


def main(argv: list[str] | None = None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass
    args = build_parser().parse_args(argv)
    if args.list_devices:
        try:
            import sounddevice as sd
        except ImportError:
            _log("sounddevice is not installed.")
            return 2
        _log(str(sd.query_devices()))
        return 0

    root = Path(__file__).resolve().parents[1]
    load_dotenv(root / ".env")
    server: LlamaServer | None = None
    judge: TextJudge | None = None
    try:
        if args.llm_local:
            model_path = Path(args.llm_model).resolve() if args.llm_model else default_llm_model_path(root)
            if not model_path.is_file():
                _log(
                    f"Ошибка: локальная LLM не найдена: {model_path}\n"
                    f"Укажите --llm-model PATH или используйте облачный API по умолчанию."
                )
                return 1
            server_exe = find_llama_server(args.llama_server)
            server = LlamaServer(
                server_exe=server_exe,
                model_path=model_path,
                port=args.llm_port,
                ctx_size=args.llm_ctx_size,
                gpu_layers=args.llm_gpu_layers,
                fit_target_mb=args.llm_fit_target,
                log_path=Path(args.llm_log).resolve() if args.llm_log else None,
            )
            server.start()
            base_url = f"http://127.0.0.1:{args.llm_port}"
            llm_model = "qwen3-4b"
            api_key = None
            reasoning = None
        else:
            base_url = args.llm_url.rstrip("/")
            llm_model = args.llm_model_name
            env_name = str(args.llm_api_key_env or "").strip()
            api_key = os.environ.get(env_name, "").strip() if env_name else ""
            is_local_url = "127.0.0.1" in base_url or "localhost" in base_url
            if not api_key and not is_local_url:
                _log(
                    f"Ошибка: не найден API-ключ {env_name or '(env не задан)'}. "
                    "Добавьте его в .env рядом с проектом или в переменные окружения."
                )
                return 1
            reasoning = args.llm_reasoning or None
            _log(f"LLM: {llm_model} @ {base_url} (ключ из {env_name})")

        judge = TextJudge(
            base_url,
            llm_model,
            api_key=api_key,
            reasoning_effort=reasoning,
        )
        transcriber = WhisperTranscriber(
            model_name=args.whisper_model,
            download_root=Path(args.whisper_download_root).resolve(),
            device=args.whisper_device,
            compute_type=args.whisper_compute_type,
            language=args.language,
            beam_size=args.beam_size,
        )
        if args.wav:
            return run_wav_files(args, transcriber, judge)
        return run_live(args, transcriber, judge)
    except Exception as exc:  # noqa: BLE001
        _log(f"Ошибка: {exc}")
        return 1
    finally:
        if judge is not None:
            judge.close()
        if server is not None:
            server.stop()


if __name__ == "__main__":
    raise SystemExit(main())
