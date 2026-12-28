"""Standalone MVP: always-on local audio-model command gate.

The script continuously captures microphone audio, cuts speech-like utterances
with a lightweight energy VAD, sends each utterance to a local Qwen2.5-Omni-3B
model running through llama-server, and prints commands that would be forwarded
to MyDive. Ambient speech is ignored.

It is intentionally standalone (not wired into the MyDive runtime) so the
audio model can be evaluated before integrating it.

Run:
    uv run python scripts/ambient_omni_mvp.py
    uv run python scripts/ambient_omni_mvp.py --wav sample.wav
"""

from __future__ import annotations

import argparse
import atexit
import base64
import collections
import glob
import io
import json
import math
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
from typing import Any

import httpx
import numpy as np

SAMPLE_RATE = 16000
BLOCK_MS = 40
BLOCK_SAMPLES = SAMPLE_RATE * BLOCK_MS // 1000

REPO_ID = "ggml-org/Qwen2.5-Omni-3B-GGUF"
MODEL_REPO_FILES = (
    "Qwen2.5-Omni-3B-Q4_K_M.gguf",
    "mmproj-Qwen2.5-Omni-3B-Q8_0.gguf",
)
DEFAULT_MODEL_DIR = Path("models") / "qwen2.5-omni-3b"
DEFAULT_PORT = 8099

SYSTEM_PROMPT = """Ты — голосовой фильтр-сторож ассистента MyDive.
Ты слышишь короткий фрагмент звука из комнаты. Реши, содержит ли он команду или запрос, который человек адресует именно голосовому ассистенту MyDive.

Реагировать (is_command=true) нужно только если:
- человек прямо обращается к ассистенту по имени: "Компьютер, ...", "MyDive, ...", "Ассистент, ...";
- ИЛИ человек произносит явную цифровую/информационную команду, которую может выполнить только ассистент: "поставь таймер на 10 минут", "найди в интернете...", "запомни...", "открой браузер", "включи музыку", "что ты умеешь", "какая сегодня погода".

Игнорировать (is_command=false):
- разговоры двух или более людей между собой;
- бытовые просьбы к человеку рядом, даже в повелительной форме: "передай соль", "закрой окно", "выключи свет", "громче", "иди сюда";
- речь из телевизора, видео, музыки, подкаста или телефона;
- фразы не по адресу, обрывки, бормотание, кашель, шум, тишина;
- речь самого ассистента;
- если сомневаешься или нет явного обращения/цифрового действия — выбирай false.

Поле command — только произнесённая команда для MyDive. Не копируй сюда инструкции, не пиши пояснения и не оставляй шаблонных фраз. Если is_command=false, command должна быть пустой строкой.

Верни только JSON-объект:
{
  "is_command": true или false,
  "command": "готовая команда для MyDive без обращения вроде Компьютер/MyDive (пустая строка, если is_command=false)",
  "transcript": "краткая транскрипция того, что реально прозвучало",
  "confidence": число от 0 до 1,
  "reason": "короткое объяснение решения на русском"
}"""

JSON_SCHEMA = {
    "type": "object",
    "properties": {
        "is_command": {
            "type": "boolean",
            "description": "true только для явной команды или запроса к ассистенту MyDive",
        },
        "command": {
            "type": "string",
            "description": "Произнесённая команда для MyDive без обращения Компьютер/MyDive; пустая строка если is_command=false; никогда не копируй инструкции",
        },
        "transcript": {
            "type": "string",
            "description": "Краткая транскрипция реально прозвучавшей речи",
        },
        "confidence": {
            "type": "number",
            "description": "Уверенность в решении от 0 до 1",
        },
        "reason": {
            "type": "string",
            "description": "Короткое объяснение решения на русском",
        },
    },
    "required": ["is_command", "command", "transcript", "confidence", "reason"],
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


def sanitize_command(raw_command: str, transcript: str) -> str:
    """Keep only the spoken MyDive command; fall back to the transcript if needed."""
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


def _log(message: str) -> None:
    print(message, flush=True)


def _format_seconds(duration_s: float) -> str:
    return f"{duration_s:.2f} с"


def encode_wav_base64(samples: np.ndarray, sample_rate: int = SAMPLE_RATE) -> str:
    """Encode mono float32 [-1, 1] audio as a base64 16-bit PCM WAV."""
    pcm = np.clip(samples, -1.0, 1.0)
    pcm16 = (pcm * 32767.0).astype(np.int16)
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm16.tobytes())
    return base64.b64encode(buffer.getvalue()).decode("ascii")


def read_wav_mono(path: Path) -> tuple[np.ndarray, int]:
    """Read a PCM WAV file into float32 mono samples."""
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


def ensure_models(model_dir: Path, allow_download: bool = True) -> tuple[Path, Path]:
    """Return (model, mmproj) paths, downloading GGUFs on first run if needed."""
    model_dir.mkdir(parents=True, exist_ok=True)
    model_path = model_dir / MODEL_REPO_FILES[0]
    mmproj_path = model_dir / MODEL_REPO_FILES[1]
    missing = [name for name in MODEL_REPO_FILES if not (model_dir / name).is_file()]
    if missing:
        if not allow_download:
            raise FileNotFoundError(
                "Model files are missing in "
                f"{model_dir}: {', '.join(missing)}. "
                "Run once without --no-download or download them from "
                f"https://huggingface.co/{REPO_ID}"
            )
        try:
            from huggingface_hub import hf_hub_download
        except ImportError as exc:  # pragma: no cover - environment dependent
            raise RuntimeError(
                "huggingface_hub is required for the first model download. "
                "Install it or download the GGUF files manually into "
                f"{model_dir}: {', '.join(MODEL_REPO_FILES)}"
            ) from exc
        _log(f"Скачиваю модель {REPO_ID} в {model_dir} (один раз, ~3.6 ГБ)...")
        os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
        for name in missing:
            _log(f"  {name}")
            hf_hub_download(repo_id=REPO_ID, filename=name, local_dir=str(model_dir))
    return model_path, mmproj_path


def find_llama_server(explicit: str | None = None) -> Path:
    candidates: list[Path] = []
    if explicit:
        candidates.append(Path(explicit))
    env_path = os.environ.get("LLAMA_SERVER") or os.environ.get("MYDIVE_OMNI_SERVER")
    if env_path:
        candidates.append(Path(env_path))
    which = shutil.which("llama-server") or shutil.which("llama-server.exe")
    if which:
        candidates.append(Path(which))
    home = Path.home()
    patterns = [
        home / "Applications" / "llama-*" / "llama-server.exe",
        Path("C:/llama.cpp") / "build" / "bin" / "*" / "llama-server.exe",
        Path("C:/llama.cpp") / "llama-server.exe",
    ]
    for pattern in patterns:
        for found in glob.glob(str(pattern)):
            candidates.append(Path(found))
    for candidate in candidates:
        if candidate.is_file():
            return candidate.resolve()
    raise FileNotFoundError(
        "llama-server not found. Pass --llama-server PATH or set LLAMA_SERVER. "
        "A recent llama.cpp build with multimodal/audio support is required."
    )


class LlamaServer:
    """Owns a local llama-server process with Qwen2.5-Omni audio input."""

    def __init__(
        self,
        server_exe: Path,
        model_path: Path,
        mmproj_path: Path,
        port: int,
        ctx_size: int = 4096,
        gpu_layers: str = "auto",
        fit_target_mb: int | None = None,
        mmproj_cpu: bool = False,
        log_path: Path | None = None,
    ) -> None:
        self.server_exe = server_exe
        self.model_path = model_path
        self.mmproj_path = mmproj_path
        self.port = port
        self.ctx_size = ctx_size
        self.gpu_layers = gpu_layers
        self.fit_target_mb = fit_target_mb
        self.mmproj_cpu = mmproj_cpu
        self.log_path = log_path
        self.process: subprocess.Popen[bytes] | None = None
        self._started_by_us = False
        self._job_handle: int | None = None
        self.base_url = f"http://127.0.0.1:{port}"

    def is_healthy(self) -> bool:
        try:
            response = httpx.get(f"{self.base_url}/health", timeout=2.0)
            return response.status_code == 200
        except Exception:  # noqa: BLE001 - health probe is best-effort
            return False

    @staticmethod
    def _assign_to_kill_on_close_job(process: subprocess.Popen[bytes]) -> int | None:
        """Bind the child to a Windows job so closing/killing this script also kills it."""
        if os.name != "nt":
            return None
        try:
            import ctypes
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
            info.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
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
        except Exception:  # noqa: BLE001 - fallback to atexit cleanup
            return None

    def _stop_stale_server_on_port(self) -> None:
        """Stop a leftover Qwen2.5-Omni llama-server from a previous crashed run."""
        if not self.is_healthy():
            return
        try:
            import psutil
        except ImportError as exc:
            raise RuntimeError(
                f"Порт {self.port} уже занят llama-server. Освободите его или используйте --model-ready."
            ) from exc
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
            raise RuntimeError(
                f"Порт {self.port} уже занят llama-server; не удалось определить процесс: {exc}"
            ) from exc
        if pid is None:
            raise RuntimeError(
                f"Порт {self.port} уже занят. Остановите старый llama-server или используйте --model-ready."
            )
        try:
            proc = psutil.Process(pid)
            cmdline = " ".join(proc.cmdline()).lower()
            name = proc.name().lower()
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError(f"Не удалось проверить процесс на порту {self.port}: {exc}") from exc
        if "llama-server" not in name and "llama-server" not in cmdline:
            raise RuntimeError(
                f"Порт {self.port} занят другим процессом: {name} (pid={pid})."
            )
        if "omni" not in cmdline:
            raise RuntimeError(
                f"На порту {self.port} работает другой llama-server (pid={pid}); "
                "укажите другой --port или используйте --model-ready."
            )
        _log(f"Найден старый llama-server (pid={pid}), останавливаю...")
        proc.terminate()
        try:
            proc.wait(timeout=8)
        except psutil.TimeoutExpired:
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
                import ctypes

                ctypes.WinDLL("kernel32").CloseHandle(ctypes.c_void_p(handle))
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
            "--mmproj",
            str(self.mmproj_path),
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
        if self.mmproj_cpu:
            cmd += ["--no-mmproj-offload"]
        creationflags = 0
        if os.name == "nt":
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        _log("Запускаю локальную аудиомодель Qwen2.5-Omni-3B (первая загрузка ~10–30 с)...")
        stdout_target = log_handle if log_handle is not None else subprocess.DEVNULL
        self.process = subprocess.Popen(
            cmd,
            stdout=stdout_target,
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
                raise RuntimeError(
                    f"llama-server завершился с кодом {self.process.returncode}.\n{tail}"
                )
            if self.is_healthy():
                _log("Модель загружена.")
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


class OmniClassifier:
    """Calls llama-server's OpenAI-compatible multimodal endpoint."""

    def __init__(self, base_url: str, timeout_s: float = 90.0) -> None:
        self.client = httpx.Client(
            base_url=base_url,
            timeout=httpx.Timeout(connect=10.0, read=timeout_s, write=60.0, pool=10.0),
        )

    def close(self) -> None:
        self.client.close()

    def classify(self, samples: np.ndarray, sample_rate: int = SAMPLE_RATE) -> dict[str, Any]:
        if sample_rate != SAMPLE_RATE:
            samples = resample_linear(samples, sample_rate, SAMPLE_RATE)
        audio_b64 = encode_wav_base64(samples)
        payload = {
            "model": "qwen2.5-omni-3b",
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "input_audio",
                            "input_audio": {"data": audio_b64, "format": "wav"},
                        },
                        {
                            "type": "text",
                            "text": "Классифицируй этот аудиофрагмент по инструкции и верни только JSON.",
                        },
                    ],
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
        response = self.client.post("/v1/chat/completions", json=payload)
        if response.status_code == 400:
            # Older builds may not support response_format for multimodal chat.
            payload.pop("response_format", None)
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
            "transcript": "",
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
        "transcript": str(parsed.get("transcript") or "").strip(),
        "confidence": confidence,
        "reason": str(parsed.get("reason") or "").strip(),
    }


@dataclass
class SpeechSegment:
    samples: np.ndarray
    duration_s: float
    queued_at: float


class EnergySegmenter:
    """Lightweight adaptive RMS VAD that emits complete speech utterances."""

    def __init__(
        self,
        *,
        sample_rate: int = SAMPLE_RATE,
        block_ms: int = BLOCK_MS,
        min_rms: float = 0.012,
        silence_ms: int = 700,
        min_speech_ms: int = 300,
        max_segment_s: float = 12.0,
        pre_roll_ms: int = 400,
    ) -> None:
        self.sample_rate = sample_rate
        self.block_ms = block_ms
        self.block_samples = sample_rate * block_ms // 1000
        self.min_rms = min_rms
        self.silence_blocks_needed = max(1, silence_ms // block_ms)
        self.min_speech_blocks = max(1, min_speech_ms // block_ms)
        self.max_segment_blocks = max(1, int(max_segment_s * 1000 / block_ms))
        self.pre_roll_blocks = max(1, pre_roll_ms // block_ms)
        self.noise_floor = 0.004
        self.preroll: collections.deque[np.ndarray] = collections.deque(maxlen=self.pre_roll_blocks)
        self.active = False
        self.blocks: list[np.ndarray] = []
        self.silence_blocks = 0
        self.speech_blocks = 0

    def threshold(self) -> float:
        return max(self.min_rms, self.noise_floor * 3.5)

    def reset(self) -> None:
        self.active = False
        self.blocks.clear()
        self.silence_blocks = 0
        self.speech_blocks = 0
        self.preroll.clear()

    def feed(self, block: np.ndarray) -> SpeechSegment | None:
        if block.size == 0:
            return None
        if block.size < self.block_samples:
            block = np.pad(block, (0, self.block_samples - block.size))
        elif block.size > self.block_samples:
            block = block[-self.block_samples :]
        block = block.astype(np.float32, copy=False)
        rms = float(np.sqrt(np.mean(np.square(block)) + 1e-12))
        threshold = self.threshold()
        loud = rms >= threshold
        release_threshold = threshold * 0.65

        if not self.active:
            if not loud:
                # Slowly follow steady background noise, but keep calibration bounded.
                if rms < threshold:
                    self.noise_floor = min(0.06, self.noise_floor * 0.995 + rms * 0.005)
                self.preroll.append(block.copy())
                return None
            # Speech start; include pre-roll for natural utterance beginnings.
            self.active = True
            self.blocks = [chunk.copy() for chunk in self.preroll]
            self.blocks.append(block.copy())
            self.preroll.clear()
            self.speech_blocks = 1
            self.silence_blocks = 0
            return None

        self.blocks.append(block.copy())
        if rms >= release_threshold:
            self.speech_blocks += 1
            self.silence_blocks = 0
        else:
            self.silence_blocks += 1

        finished_by_silence = self.silence_blocks >= self.silence_blocks_needed
        finished_by_length = len(self.blocks) >= self.max_segment_blocks
        if not (finished_by_silence or finished_by_length):
            return None

        self.active = False
        blocks = self.blocks
        self.blocks = []
        self.silence_blocks = 0
        speech_blocks = self.speech_blocks
        self.speech_blocks = 0
        if speech_blocks < self.min_speech_blocks:
            return None
        samples = np.concatenate(blocks)
        duration_s = samples.size / float(self.sample_rate)
        return SpeechSegment(samples=samples, duration_s=duration_s, queued_at=time.monotonic())


def _print_decision(decision: dict[str, Any], duration_s: float, elapsed_s: float, accepted: bool) -> None:
    stamp = time.strftime("%H:%M:%S")
    transcript = decision.get("transcript") or "—"
    reason = decision.get("reason") or "—"
    confidence = float(decision.get("confidence", 0.0))
    if accepted:
        command = decision.get("command") or transcript
        _log("")
        _log(f"[{stamp}] ✅ КОМАНДА для MyDive  (уверенность {confidence:.2f}, {elapsed_s:.2f} с)")
        _log(f"    Услышано: {transcript}")
        _log(f"    Причина:  {reason}")
        _log(f"    >>> В MyDive: {command}")
        _log("")
    else:
        _log(
            f"[{stamp}] · игнор ({confidence:.2f}, аудио {_format_seconds(duration_s)}, "
            f"модель {elapsed_s:.2f} с): {transcript} — {reason}"
        )


def classify_once(
    classifier: OmniClassifier,
    samples: np.ndarray,
    sample_rate: int,
    *,
    min_confidence: float,
    show_ignored: bool = True,
) -> dict[str, Any]:
    started = time.monotonic()
    duration_s = samples.size / float(max(1, sample_rate))
    try:
        decision = classifier.classify(samples, sample_rate)
    except Exception as exc:  # noqa: BLE001 - keep the listener alive on model/network errors
        decision = {
            "is_command": False,
            "command": "",
            "transcript": "",
            "confidence": 0.0,
            "reason": f"Ошибка модели: {exc}",
            "error": True,
        }
    elapsed_s = time.monotonic() - started
    decision["command"] = sanitize_command(
        str(decision.get("command") or ""), str(decision.get("transcript") or "")
    )
    accepted = bool(
        decision.get("is_command")
        and float(decision.get("confidence", 0.0)) >= min_confidence
        and (decision.get("command") or decision.get("transcript"))
    )
    if accepted or show_ignored:
        _print_decision(decision, duration_s, elapsed_s, accepted)
    return {**decision, "accepted": accepted, "elapsed_s": elapsed_s, "duration_s": duration_s}


def _worker(
    classifier: OmniClassifier,
    work_queue: "queue.Queue[tuple[np.ndarray, int] | None]",
    stop_event: threading.Event,
    *,
    min_confidence: float,
    show_ignored: bool,
) -> None:
    while not stop_event.is_set():
        try:
            item = work_queue.get(timeout=0.25)
        except queue.Empty:
            continue
        if item is None:
            break
        samples, sample_rate = item
        classify_once(
            classifier,
            samples,
            sample_rate,
            min_confidence=min_confidence,
            show_ignored=show_ignored,
        )


def run_live(args: argparse.Namespace, classifier: OmniClassifier) -> int:
    import sounddevice as sd

    device = args.device if args.device is not None else None
    try:
        info = sd.query_devices(device, kind="input")
    except Exception as exc:  # noqa: BLE001
        _log(f"Не удалось выбрать микрофон: {exc}")
        return 2
    _log(f"Микрофон: {info.get('name', device)}")
    _log(
        f"Режим: постоянное слушание, VAD-порог ≥ {args.threshold:.3f}, "
        f"тишина {args.silence_ms} мс, минимальная уверенность {args.min_confidence:.2f}"
    )
    if args.show_ignored:
        _log("Игнорируемые фрагменты тоже показываются (отключить: --hide-ignored).")
    _log("Ctrl+C — остановить.")
    _log("")

    block_samples = SAMPLE_RATE * BLOCK_MS // 1000
    audio_queue: "queue.Queue[np.ndarray]" = queue.Queue(maxsize=400)
    work_queue: "queue.Queue[tuple[np.ndarray, int] | None]" = queue.Queue(maxsize=4)
    stop_event = threading.Event()
    segmenter = EnergySegmenter(
        min_rms=args.threshold,
        silence_ms=args.silence_ms,
        min_speech_ms=args.min_speech_ms,
        max_segment_s=args.max_segment_s,
        pre_roll_ms=args.pre_roll_ms,
    )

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
        args=(classifier, work_queue, stop_event),
        kwargs={"min_confidence": args.min_confidence, "show_ignored": args.show_ignored},
        daemon=True,
    )
    worker.start()
    stream = None
    deadline = time.monotonic() + args.seconds if args.seconds > 0 else None
    try:
        stream = sd.InputStream(
            samplerate=SAMPLE_RATE,
            blocksize=block_samples,
            channels=1,
            dtype="float32",
            device=device,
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
            segment = segmenter.feed(block)
            if segment is None:
                continue
            _log(
                f"[{time.strftime('%H:%M:%S')}] Речь {_format_seconds(segment.duration_s)} "
                "→ отправляю в аудиомодель..."
            )
            try:
                work_queue.put_nowait((segment.samples, SAMPLE_RATE))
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
        worker.join(timeout=3.0)
    return 0


def build_parser() -> argparse.ArgumentParser:
    root = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(
        description=(
            "Standalone MVP: Qwen2.5-Omni-3B continuously listens to the microphone "
            "and prints commands that would be sent to MyDive."
        )
    )
    parser.add_argument("--model-dir", default=str(root / DEFAULT_MODEL_DIR))
    parser.add_argument("--llama-server", default=None, help="Path to llama-server.exe")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--ctx-size", type=int, default=4096)
    parser.add_argument("--gpu-layers", default="auto")
    parser.add_argument(
        "--fit-target",
        type=int,
        default=None,
        metavar="MB",
        help="Reserve at least N MiB of VRAM (llama.cpp --fit-target)",
    )
    parser.add_argument(
        "--mmproj-cpu",
        action="store_true",
        help="Keep the audio/vision projector on CPU (saves ~1.5 GB VRAM, slightly slower)",
    )
    parser.add_argument("--server-log", default=str(root / "logs" / "omni-server.log"))
    parser.add_argument("--no-download", action="store_true", help="Never download model files")
    parser.add_argument("--model-ready", action="store_true", help="Assume model/server already running; only classify WAV")
    parser.add_argument("--wav", action="append", default=[], help="Classify WAV file(s) and exit (repeatable)")
    parser.add_argument("--device", type=int, default=None, help="Input device index (default: system microphone)")
    parser.add_argument("--list-devices", action="store_true")
    parser.add_argument("--threshold", type=float, default=0.012, help="Minimum RMS speech threshold")
    parser.add_argument("--silence-ms", type=int, default=700)
    parser.add_argument("--min-speech-ms", type=int, default=300)
    parser.add_argument("--max-segment-s", type=float, default=12.0)
    parser.add_argument("--pre-roll-ms", type=int, default=400)
    parser.add_argument("--min-confidence", type=float, default=0.80)
    parser.add_argument("--seconds", type=float, default=0.0, help="Stop after N seconds (0 = unlimited)")
    parser.add_argument("--hide-ignored", dest="show_ignored", action="store_false")
    parser.set_defaults(show_ignored=True)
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

    server: LlamaServer | None = None
    classifier: OmniClassifier | None = None
    try:
        if not args.model_ready:
            model_path, mmproj_path = ensure_models(
                Path(args.model_dir).resolve(), allow_download=not args.no_download
            )
            server_exe = find_llama_server(args.llama_server)
            server = LlamaServer(
                server_exe=server_exe,
                model_path=model_path,
                mmproj_path=mmproj_path,
                port=args.port,
                ctx_size=args.ctx_size,
                gpu_layers=args.gpu_layers,
                fit_target_mb=args.fit_target,
                mmproj_cpu=args.mmproj_cpu,
                log_path=Path(args.server_log).resolve() if args.server_log else None,
            )
            server.start()
        classifier = OmniClassifier(f"http://127.0.0.1:{args.port}")

        if args.wav:
            exit_code = 0
            for wav_path in args.wav:
                path = Path(wav_path)
                samples, rate = read_wav_mono(path)
                _log(f"WAV: {path} ({_format_seconds(samples.size / max(1, rate))})")
                result = classify_once(
                    classifier,
                    samples,
                    rate,
                    min_confidence=args.min_confidence,
                    show_ignored=True,
                )
                if not result.get("accepted"):
                    exit_code = 0
            return exit_code

        return run_live(args, classifier)
    except Exception as exc:  # noqa: BLE001
        _log(f"Ошибка: {exc}")
        return 1
    finally:
        if classifier is not None:
            classifier.close()
        if server is not None:
            server.stop()


if __name__ == "__main__":
    raise SystemExit(main())
