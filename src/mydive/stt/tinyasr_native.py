"""ctypes wrapper around the TinyASR native runtime (tinyasr.dll)."""

from __future__ import annotations

import ctypes
import json
import os
import sys
from pathlib import Path
from typing import Any

import numpy as np

from .base import STTClient


class TinyAsrError(RuntimeError):
    """Raised when TinyASR fails to load a library/model or transcribe audio."""


def find_tinyasr_library(root: str | Path) -> Path | None:
    """Locate tinyasr.dll (resource-pack extraction, env override or dev staging)."""
    root_path = Path(root).expanduser()
    candidates: list[Path] = []
    env_path = os.environ.get("MYDIVE_TINYASR_DLL", "").strip()
    if env_path:
        candidates.append(Path(env_path))
    try:
        from ..deps import extracted_pack_dirs

        for pack_dir in extracted_pack_dirs("tinyasr", root_path / "deps"):
            candidates.extend([pack_dir / "tinyasr.dll", pack_dir / "tinyasr" / "tinyasr.dll"])
    except Exception:  # noqa: BLE001 - dependency-pack helpers are optional in tests
        pass
    if getattr(sys, "frozen", False):
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            candidates.append(Path(meipass) / "tinyasr" / "tinyasr.dll")
        try:
            exe_dir = Path(sys.executable).resolve().parent
            candidates.extend(
                [
                    exe_dir / "_internal" / "tinyasr" / "tinyasr.dll",
                    exe_dir / "tinyasr" / "tinyasr.dll",
                ]
            )
        except Exception:  # noqa: BLE001
            pass
    candidates.extend(
        [
            root_path / "tinyasr" / "tinyasr.dll",
            root_path / "packaging" / "tinyasr" / "tinyasr.dll",
        ]
    )
    seen: set[str] = set()
    for candidate in candidates:
        key = str(candidate)
        if key in seen:
            continue
        seen.add(key)
        if candidate.is_file():
            return candidate
    return None


def auto_threads(configured: int = 0) -> int:
    try:
        value = int(configured or 0)
    except (TypeError, ValueError):
        value = 0
    if value > 0:
        return max(1, min(64, value))
    cores = os.cpu_count() or 2
    return max(1, min(4, cores // 2 or 1))


def _err_buffer() -> ctypes.Array:
    return ctypes.create_string_buffer(512)


def _err_text(err: ctypes.Array) -> str:
    try:
        return bytes(err.value).decode("utf-8", errors="replace").strip() or "unknown error"
    except Exception:  # noqa: BLE001
        return "unknown error"


def _words_to_text(words: Any) -> str:
    if not isinstance(words, list):
        return ""
    result = ""
    for item in words:
        if not isinstance(item, dict):
            continue
        part = str(item.get("text", "") or "")
        if not part:
            continue
        if result and not bool(item.get("join", False)):
            result += " "
        result += part
    return " ".join(result.split())


class TinyAsrEngine:
    """Owns a loaded TinyASR model + optional tinylid language detector."""

    def __init__(self, library_path: str | Path):
        self.library_path = Path(library_path)
        self._lib = ctypes.CDLL(str(self.library_path))
        self._configure()
        version = int(self._lib.tinyasr_version())
        if version < 10:
            raise TinyAsrError(
                f"TinyASR library version {version} is too old (need >= 10): {self.library_path}"
            )
        self.version = version
        self._models: Any = None
        self._lid: Any = None
        self._session: Any = None
        self.languages: tuple[str, ...] = ()
        self.threads = 1

    def _configure(self) -> None:
        lib = self._lib
        lib.tinyasr_version.argtypes = []
        lib.tinyasr_version.restype = ctypes.c_uint32
        lib.tinyasr_load_file.argtypes = [
            ctypes.c_char_p,
            ctypes.c_char_p,
            ctypes.c_void_p,
            ctypes.c_size_t,
        ]
        lib.tinyasr_load_file.restype = ctypes.c_void_p
        lib.tinyasr_free.argtypes = [ctypes.c_void_p]
        lib.tinyasr_free.restype = None
        lib.tinyasr_set_threads.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        lib.tinyasr_set_threads.restype = None
        lib.tinyasr_lang_count.argtypes = [ctypes.c_void_p]
        lib.tinyasr_lang_count.restype = ctypes.c_uint32
        lib.tinyasr_lang.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        lib.tinyasr_lang.restype = ctypes.c_char_p
        lib.tinyasr_file_new.argtypes = [
            ctypes.c_void_p,
            ctypes.c_char_p,
            ctypes.c_uint32,
            ctypes.c_void_p,
            ctypes.c_size_t,
        ]
        lib.tinyasr_file_new.restype = ctypes.c_void_p
        lib.tinyasr_file_push.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_float),
            ctypes.c_size_t,
        ]
        lib.tinyasr_file_push.restype = None
        lib.tinyasr_file_finish.argtypes = [ctypes.c_void_p]
        lib.tinyasr_file_finish.restype = None
        lib.tinyasr_file_next.argtypes = [ctypes.c_void_p]
        lib.tinyasr_file_next.restype = ctypes.c_char_p
        lib.tinyasr_file_free.argtypes = [ctypes.c_void_p]
        lib.tinyasr_file_free.restype = None
        lib.tinyasr_session_new.argtypes = [
            ctypes.c_void_p,
            ctypes.c_char_p,
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.c_int32,
            ctypes.c_void_p,
            ctypes.c_size_t,
        ]
        lib.tinyasr_session_new.restype = ctypes.c_void_p
        lib.tinyasr_session_push.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_float),
            ctypes.c_size_t,
        ]
        lib.tinyasr_session_push.restype = ctypes.c_char_p
        lib.tinyasr_session_finish.argtypes = [ctypes.c_void_p]
        lib.tinyasr_session_finish.restype = ctypes.c_char_p
        lib.tinyasr_session_free.argtypes = [ctypes.c_void_p]
        lib.tinyasr_session_free.restype = None
        lib.tinylid_load.argtypes = [ctypes.c_char_p, ctypes.c_size_t]
        lib.tinylid_load.restype = ctypes.c_void_p
        lib.tinylid_free.argtypes = [ctypes.c_void_p]
        lib.tinylid_free.restype = None
        lib.tinylid_set_vad.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_size_t]
        lib.tinylid_set_vad.restype = ctypes.c_int32
        lib.tinylid_set_threads.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        lib.tinylid_set_threads.restype = None
        lib.tinylid_detect.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_float),
            ctypes.c_size_t,
            ctypes.c_char_p,
            ctypes.c_void_p,
            ctypes.c_size_t,
            ctypes.POINTER(ctypes.c_float),
        ]
        lib.tinylid_detect.restype = ctypes.c_int32

    def load_model(
        self,
        asr_path: str | Path,
        vad_path: str | Path,
        *,
        threads: int = 0,
        tinylid_path: str | Path | None = None,
    ) -> None:
        self.close()
        err = _err_buffer()
        models = self._lib.tinyasr_load_file(
            str(asr_path).encode("utf-8"),
            str(vad_path).encode("utf-8"),
            ctypes.cast(err, ctypes.c_void_p),
            len(err),
        )
        if not models:
            raise TinyAsrError(f"TinyASR failed to load model: {_err_text(err)}")
        self._models = models
        self.threads = auto_threads(threads)
        if self.threads > 1:
            self._lib.tinyasr_set_threads(models, self.threads)
        count = int(self._lib.tinyasr_lang_count(models))
        languages: list[str] = []
        for index in range(count):
            raw = self._lib.tinyasr_lang(models, index)
            if raw:
                languages.append(raw.decode("utf-8", errors="replace"))
        self.languages = tuple(languages)
        if tinylid_path:
            try:
                lid_bytes = Path(tinylid_path).read_bytes()
                vad_bytes = Path(vad_path).read_bytes()
            except OSError as exc:
                raise TinyAsrError(f"TinyASR tinylid/VAD files are unreadable: {exc}") from exc
            lid = self._lib.tinylid_load(lid_bytes, len(lid_bytes))
            if not lid:
                raise TinyAsrError("TinyASR language detector model could not be loaded")
            self._lid = lid
            if self._lib.tinylid_set_vad(lid, vad_bytes, len(vad_bytes)) != 0:
                raise TinyAsrError("TinyASR language detector rejected Silero VAD")
            if self.threads > 1:
                self._lib.tinylid_set_threads(lid, self.threads)

    def _match_language(self, language: str | None) -> str | None:
        raw = str(language or "").strip().replace("_", "-")
        if not raw:
            return None
        wanted = raw.lower()
        for code in self.languages:
            if code.lower() == wanted:
                return code
        wanted_base = wanted.split("-", 1)[0]
        for code in self.languages:
            if code.lower().split("-", 1)[0] == wanted_base:
                return code
        raise ValueError(
            f"TinyASR model does not support language {raw!r} "
            f"(supported: {', '.join(self.languages)})"
        )

    def detect_language(self, pcm: np.ndarray) -> str:
        if not self.languages:
            raise TinyAsrError("TinyASR model has no languages")
        if not self._lid:
            return self.languages[0]
        samples = np.ascontiguousarray(np.asarray(pcm, dtype=np.float32).reshape(-1))
        candidates = ",".join(self.languages).encode("utf-8")
        out = ctypes.create_string_buffer(64)
        prob = ctypes.c_float(0.0)
        result = self._lib.tinylid_detect(
            self._lid,
            samples.ctypes.data_as(ctypes.POINTER(ctypes.c_float)),
            samples.size,
            candidates,
            ctypes.cast(out, ctypes.c_void_p),
            len(out),
            ctypes.byref(prob),
        )
        if result != 1:
            return self.languages[0]
        detected = out.value.decode("utf-8", errors="replace")
        try:
            matched = self._match_language(detected)
        except ValueError:
            matched = None
        return matched or self.languages[0]

    def transcribe(
        self,
        pcm: np.ndarray,
        language: str | None = None,
        *,
        beam: int = 0,
    ) -> str:
        if not self._models:
            raise TinyAsrError("TinyASR model is not loaded")
        samples = np.ascontiguousarray(np.asarray(pcm, dtype=np.float32).reshape(-1))
        if samples.size == 0:
            return ""
        chosen = self._match_language(language) or self.detect_language(samples)
        err = _err_buffer()
        handle = self._lib.tinyasr_file_new(
            self._models,
            chosen.encode("utf-8"),
            max(0, int(beam or 0)),
            ctypes.cast(err, ctypes.c_void_p),
            len(err),
        )
        if not handle:
            raise TinyAsrError(f"TinyASR failed to start transcription: {_err_text(err)}")
        pieces: list[Any] = []
        try:
            self._lib.tinyasr_file_push(
                handle,
                samples.ctypes.data_as(ctypes.POINTER(ctypes.c_float)),
                samples.size,
            )
            self._lib.tinyasr_file_finish(handle)
            while True:
                raw = self._lib.tinyasr_file_next(handle)
                if not raw:
                    break
                try:
                    items = json.loads(raw.decode("utf-8", errors="replace"))
                except Exception:  # noqa: BLE001 - skip malformed piece
                    continue
                if isinstance(items, list):
                    pieces.extend(items)
        finally:
            self._lib.tinyasr_file_free(handle)
        return _words_to_text(pieces)

    @staticmethod
    def _parse_events(raw: Any) -> list[dict[str, Any]]:
        if not raw:
            return []
        try:
            data = json.loads(raw.decode("utf-8", errors="replace"))
        except Exception:  # noqa: BLE001 - ignore a malformed event batch
            return []
        return [item for item in data if isinstance(item, dict)] if isinstance(data, list) else []

    def start_stream(
        self,
        language: str | None = None,
        *,
        beam: int = 0,
        low_cpu: bool = False,
    ) -> None:
        """Open a live TinyASR streaming session (used for wake-word detection)."""
        if not self._models:
            raise TinyAsrError("TinyASR model is not loaded")
        self.close_stream()
        chosen = self._match_language(language)
        if not chosen:
            chosen = self.languages[0] if self.languages else ""
        if not chosen:
            raise TinyAsrError("TinyASR model has no language for streaming")
        err = _err_buffer()
        session = self._lib.tinyasr_session_new(
            self._models,
            chosen.encode("utf-8"),
            None,
            max(0, int(beam or 0)),
            1 if low_cpu else 0,
            ctypes.cast(err, ctypes.c_void_p),
            len(err),
        )
        if not session:
            raise TinyAsrError(f"TinyASR failed to start live session: {_err_text(err)}")
        self._session = session

    def push_stream(self, pcm: np.ndarray) -> list[dict[str, Any]]:
        if not self._session:
            raise TinyAsrError("TinyASR live session is not started")
        samples = np.ascontiguousarray(np.asarray(pcm, dtype=np.float32).reshape(-1))
        if samples.size == 0:
            return []
        raw = self._lib.tinyasr_session_push(
            self._session,
            samples.ctypes.data_as(ctypes.POINTER(ctypes.c_float)),
            samples.size,
        )
        return self._parse_events(raw)

    def finish_stream(self) -> list[dict[str, Any]]:
        if not self._session:
            return []
        return self._parse_events(self._lib.tinyasr_session_finish(self._session))

    def close_stream(self) -> None:
        if self._session:
            try:
                self._lib.tinyasr_session_free(self._session)
            except Exception:  # noqa: BLE001
                pass
            self._session = None

    def close(self) -> None:
        self.close_stream()
        if self._lid:
            try:
                self._lib.tinylid_free(self._lid)
            except Exception:  # noqa: BLE001
                pass
            self._lid = None
        if self._models:
            try:
                self._lib.tinyasr_free(self._models)
            except Exception:  # noqa: BLE001
                pass
            self._models = None
        self.languages = ()

    def __del__(self) -> None:
        try:
            self.close()
        except Exception:  # noqa: BLE001
            pass


class TinyAsrSTT(STTClient):
    """STTClient adapter for the local TinyASR recognizer."""

    context_name = "STT module 'tinyasr'"

    def __init__(self, options: dict[str, Any]):
        self.options = dict(options)
        self.model_setting = str(options.get("model", "") or "").strip()
        self.language = str(options.get("language", "ru") or "").strip() or None
        self.threads = int(options.get("threads", 0) or 0)
        self.beam = int(options.get("beam", 0) or 0)
        root = Path(str(options.get("_root", ".") or ".")).expanduser()
        download_root = Path(
            str(options.get("download_root", "models/tinyasr") or "models/tinyasr")
            .replace("\\", "/")
        ).expanduser()
        if not download_root.is_absolute():
            download_root = root / download_root
        self.root = root
        self.download_root = download_root
        self._engine: TinyAsrEngine | None = None
        self._loaded_key: tuple[str, str | None, bool] | None = None
        import threading

        self._lock = threading.RLock()

    def _ensure_engine(self, language: str | None = None) -> tuple[TinyAsrEngine, str | None]:
        from . import tinyasr_models
        from .tinyasr_native import TinyAsrEngine as EngineClass

        requested = self.language if language is None else (language or None)
        model_id = tinyasr_models.resolve_model_id(self.model_setting, requested)
        lang_code = tinyasr_models.resolve_model_language(model_id, requested)
        key = (model_id, lang_code, lang_code is None)
        with self._lock:
            if self._engine is not None and self._loaded_key == key:
                return self._engine, lang_code
            paths = tinyasr_models.ensure_downloaded(self.download_root, model_id, requested)
            library = find_tinyasr_library(self.root)
            if library is None:
                raise RuntimeError(
                    "TinyASR runtime library (tinyasr.dll) is not installed. "
                    "Update MyDive resources (deps/tinyasr.zip)."
                )
            if self._engine is not None:
                try:
                    self._engine.close()
                except Exception:  # noqa: BLE001
                    pass
            engine = EngineClass(library)
            try:
                engine.load_model(
                    paths["asr"],
                    paths["vad"],
                    threads=self.threads,
                    tinylid_path=(paths.get("tinylid") or None) if lang_code is None else None,
                )
            except Exception:
                # A corrupted unpacked model is deleted and downloaded once more.
                try:
                    engine.close()
                except Exception:  # noqa: BLE001
                    pass
                tinyasr_models.remove_model_files(self.download_root, model_id, requested)
                paths = tinyasr_models.ensure_downloaded(self.download_root, model_id, requested)
                engine = EngineClass(library)
                engine.load_model(
                    paths["asr"],
                    paths["vad"],
                    threads=self.threads,
                    tinylid_path=(paths.get("tinylid") or None) if lang_code is None else None,
                )
            self._engine = engine
            self._loaded_key = key
            return engine, lang_code

    def transcribe(self, clip: Any, language: str | None = None) -> str:
        with self._lock:
            engine, _lang_code = self._ensure_engine(language)
            text = engine.transcribe(
                getattr(clip, "pcm", clip),
                language=self.language if language is None else (language or None),
                beam=self.beam,
            )
        return " ".join(str(text or "").split()).strip()

    def close(self) -> None:
        with self._lock:
            if self._engine is not None:
                try:
                    self._engine.close()
                except Exception:  # noqa: BLE001
                    pass
                self._engine = None
                self._loaded_key = None


__all__ = [
    "TinyAsrEngine",
    "TinyAsrError",
    "TinyAsrSTT",
    "auto_threads",
    "find_tinyasr_library",
]
