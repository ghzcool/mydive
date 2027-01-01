"""TinyASR model catalog helpers, download/readiness state and verification."""

from __future__ import annotations

import gzip
import hashlib
import os
import shutil
import threading
from pathlib import Path
from typing import Any, Callable

import httpx

from .tinyasr_catalog import HELPER_ASSETS, TINYASR_ASSETS, TINYASR_MODEL_IDS

DEFAULT_MODEL = "en-ru-uk"
DEFAULT_LANGUAGE = "ru"

_HELPER_FILENAMES = {
    "silero_vad": "silero_vad.onnx",
    "tinylid": "tinylid.bin",
}
_COMMON_LANGUAGE_NAMES = {
    "ru": "Русский",
    "en": "English",
    "uk": "Українська",
    "de": "Deutsch",
    "fr": "Français",
    "es": "Español",
    "it": "Italiano",
    "pt": "Português",
    "tr": "Türkçe",
    "az": "Azərbaycanca",
    "zh-Hans": "中文 (简体)",
    "zh-Hant": "中文 (繁体)",
    "ja": "日本語",
    "ko": "한국어",
    "bg": "Български",
    "pl": "Polski",
    "cs": "Čeština",
    "sk": "Slovenčina",
    "nl": "Nederlands",
    "sv": "Svenska",
    "da": "Dansk",
    "fi": "Suomi",
    "no-Bokmål": "Norsk (bokmål)",
    "no-Nynorsk": "Norsk (nynorsk)",
    "el": "Ελληνικά",
    "he": "עברית",
    "ar": "العربية",
    "fa": "فارسی",
    "hi": "हिन्दी",
    "ur": "اردو",
    "bn": "বাংলা",
    "vi": "Tiếng Việt",
    "th": "ไทย",
    "id": "Bahasa Indonesia",
    "ms": "Bahasa Melayu",
    "ro": "Română",
    "hu": "Magyar",
    "be": "Беларуская",
    "lt": "Lietuvių",
    "lv": "Latviešu",
    "ka": "ქართული",
    "hy": "Հայերեն",
    "kk": "Қазақша",
    "ky": "Кыргызча",
    "uz-Latn": "Oʻzbekcha (lotin)",
    "uz-Cyrl": "Ўзбекча (кирилл)",
    "yue": "粵語",
}

_LOCK = threading.Lock()
_STATES: dict[tuple[str, str, bool], dict[str, Any]] = {}
_KEY_LOCKS: dict[tuple[str, str, bool], threading.Lock] = {}


def _norm_language(value: Any) -> str:
    return str(value or "").strip().replace("_", "-")


def _language_key(value: str) -> str:
    return _norm_language(value).lower()


def model_languages(model_id: str) -> tuple[str, ...]:
    info = TINYASR_ASSETS.get(str(model_id or ""))
    if not info:
        return ()
    return tuple(str(code) for code in info.get("languages", []) or [])


def normalize_model_id(value: Any) -> str:
    text = str(value or "").strip()
    if text.lower() in {"", "auto", "default"}:
        return ""
    return text


def resolve_model_id(model: str | Path | None = None, language: str | None = None) -> str:
    """Resolve a configured model id (or auto by language) to a TinyASR model id."""
    configured = normalize_model_id(model)
    if configured:
        if configured not in TINYASR_MODEL_IDS:
            raise ValueError(
                f"unknown TinyASR model {configured!r}; available: {', '.join(TINYASR_MODEL_IDS)}"
            )
        return configured
    requested = _norm_language(language)
    if not requested or requested.lower() in {"auto", "default"}:
        return DEFAULT_MODEL if DEFAULT_MODEL in TINYASR_MODEL_IDS else TINYASR_MODEL_IDS[0]
    wanted = _language_key(requested)
    wanted_base = wanted.split("-", 1)[0]
    for model_id in TINYASR_MODEL_IDS:
        for code in model_languages(model_id):
            key = _language_key(code)
            if key == wanted or key.split("-", 1)[0] == wanted_base:
                return model_id
    raise ValueError(f"no TinyASR model supports language {requested!r}")


def resolve_model_language(model_id: str, language: str | None = None) -> str | None:
    """Return the exact language code supported by the model, or None for auto-detect."""
    languages = model_languages(model_id)
    if not languages:
        raise ValueError(f"unknown TinyASR model {model_id!r}")
    requested = _norm_language(language)
    if not requested or requested.lower() in {"auto", "default"}:
        return None
    wanted = _language_key(requested)
    for code in languages:
        if _language_key(code) == wanted:
            return code
    wanted_base = wanted.split("-", 1)[0]
    for code in languages:
        if _language_key(code).split("-", 1)[0] == wanted_base:
            return code
    raise ValueError(
        f"TinyASR model {model_id!r} does not support language {requested!r} "
        f"(supported: {', '.join(languages)})"
    )


def language_label(code: str) -> str:
    key = _norm_language(code)
    return _COMMON_LANGUAGE_NAMES.get(key, key)


def model_label(model_id: str) -> str:
    langs = model_languages(model_id)
    if not langs:
        return model_id
    shown = ", ".join(language_label(code) for code in langs[:6])
    if len(langs) > 6:
        shown += ", …"
    return f"{model_id} — {shown}"


def asset_filename(asset_id: str) -> str:
    if asset_id in _HELPER_FILENAMES:
        return _HELPER_FILENAMES[asset_id]
    return f"{asset_id}.tzf"


def asset_path(download_root: str | Path, asset_id: str) -> Path:
    return Path(download_root).expanduser() / asset_filename(asset_id)


def _asset_ready(path: Path) -> bool:
    try:
        return path.is_file() and path.stat().st_size > 64
    except OSError:
        return False


def required_asset_ids(model: str | Path | None = None, language: str | None = None) -> list[str]:
    model_id = resolve_model_id(model, language)
    lang_code = resolve_model_language(model_id, language)
    ids = [model_id, "silero_vad"]
    if lang_code is None:
        ids.append("tinylid")
    return ids


def installed_model_paths(
    download_root: str | Path,
    model: str | Path | None = None,
    language: str | None = None,
) -> dict[str, str] | None:
    try:
        model_id = resolve_model_id(model, language)
        ids = required_asset_ids(model_id, language)
    except ValueError:
        return None
    root = Path(download_root).expanduser()
    paths: dict[str, str] = {}
    for asset_id in ids:
        path = asset_path(root, asset_id)
        if not _asset_ready(path):
            return None
        paths[asset_id] = str(path)
    return {
        "model": model_id,
        "language": resolve_model_language(model_id, language) or "",
        "asr": paths[model_id],
        "vad": paths["silero_vad"],
        "tinylid": paths.get("tinylid", ""),
    }


def _state_key(download_root: str | Path, model_id: str, need_lid: bool) -> tuple[str, str, bool]:
    return (str(Path(download_root).expanduser().resolve()), model_id, bool(need_lid))


def get_state(
    download_root: str | Path,
    model: str | Path | None = None,
    language: str | None = None,
) -> dict[str, Any]:
    """Return the current model/VAD (and tinylid for auto language) readiness state."""
    try:
        model_id = resolve_model_id(model, language)
        lang_code = resolve_model_language(model_id, language)
        ids = required_asset_ids(model_id, language)
    except ValueError as exc:
        return {
            "model": normalize_model_id(model),
            "state": "error",
            "downloaded": 0,
            "total": 0,
            "path": "",
            "error": str(exc),
        }
    key = _state_key(download_root, model_id, "tinylid" in ids)
    root = Path(download_root).expanduser()
    with _LOCK:
        active = _STATES.get(key)
        if active is not None and active.get("state") == "downloading":
            return dict(active)
    if all(_asset_ready(asset_path(root, asset_id)) for asset_id in ids):
        unpacked_size = sum(asset_path(root, asset_id).stat().st_size for asset_id in ids)
        return {
            "model": model_id,
            "language": lang_code or "",
            "state": "ready",
            "downloaded": unpacked_size,
            "total": unpacked_size,
            "path": str(asset_path(root, model_id)),
            "error": "",
        }
    with _LOCK:
        if active is not None and active.get("state") == "error":
            return dict(active)
    total = sum(int(TINYASR_ASSETS[asset_id].get("size", 0) or 0) for asset_id in ids)
    return {
        "model": model_id,
        "language": lang_code or "",
        "state": "missing",
        "downloaded": 0,
        "total": total,
        "path": "",
        "error": "",
    }


def _set_state(key: tuple[str, str, bool], **updates: Any) -> dict[str, Any]:
    with _LOCK:
        state = _STATES.setdefault(
            key,
            {
                "model": key[1],
                "state": "missing",
                "downloaded": 0,
                "total": 0,
                "path": "",
                "error": "",
            },
        )
        state.update(updates)
        return dict(state)


def _stream_download(
    asset: dict[str, Any],
    destination: Path,
    progress: Callable[[int], None] | None = None,
) -> None:
    """Download one compressed asset (kept as a separate hook for tests)."""
    headers = {"User-Agent": "mydive-tinyasr/1.0", "Accept-Encoding": "identity"}
    timeout = httpx.Timeout(connect=30.0, read=180.0, write=60.0, pool=30.0)
    written = 0
    with httpx.Client(follow_redirects=True, timeout=timeout) as client:
        with client.stream("GET", str(asset["url"]), headers=headers) as response:
            response.raise_for_status()
            with destination.open("wb") as fh:
                for chunk in response.iter_bytes(chunk_size=256 * 1024):
                    if not chunk:
                        continue
                    fh.write(chunk)
                    written += len(chunk)
                    if progress is not None:
                        progress(written)


def _install_asset(
    asset_id: str,
    download_root: Path,
    progress: Callable[[int], None] | None = None,
) -> Path:
    if asset_id not in TINYASR_ASSETS:
        raise ValueError(f"unknown TinyASR asset {asset_id!r}")
    asset = TINYASR_ASSETS[asset_id]
    target = asset_path(download_root, asset_id)
    if _asset_ready(target):
        if progress is not None:
            progress(int(asset.get("size", 0) or 0))
        return target
    download_root.mkdir(parents=True, exist_ok=True)
    suffix = f".{os.getpid()}.{threading.get_ident()}"
    compressed = target.with_name(target.name + suffix + ".gz.part")
    unpacked_tmp = target.with_name(target.name + suffix + ".tmp")
    try:
        _stream_download(asset, compressed, progress)
        expected_size = int(asset.get("size", 0) or 0)
        expected_sha = str(asset.get("sha256", "") or "").lower()
        actual_size = compressed.stat().st_size
        digest = hashlib.sha256()
        with compressed.open("rb") as fh:
            for block in iter(lambda: fh.read(1024 * 1024), b""):
                digest.update(block)
        if expected_size and actual_size != expected_size:
            raise RuntimeError(
                f"TinyASR asset {asset_id}: size mismatch ({actual_size} != {expected_size})"
            )
        if expected_sha and digest.hexdigest().lower() != expected_sha:
            raise RuntimeError(f"TinyASR asset {asset_id}: SHA-256 mismatch")
        with gzip.open(compressed, "rb") as src, unpacked_tmp.open("wb") as dst:
            shutil.copyfileobj(src, dst, 1024 * 1024)
        if unpacked_tmp.stat().st_size <= 64:
            raise RuntimeError(f"TinyASR asset {asset_id}: unpacked file is empty")
        os.replace(unpacked_tmp, target)
        return target
    finally:
        for path in (compressed, unpacked_tmp):
            try:
                if path.exists():
                    path.unlink()
            except OSError:
                pass


def ensure_downloaded(
    download_root: str | Path,
    model: str | Path | None = None,
    language: str | None = None,
    progress: Callable[[int, int], None] | None = None,
) -> dict[str, str]:
    """Make sure the model, Silero VAD and (for auto language) tinylid files exist."""
    root = Path(download_root).expanduser()
    installed = installed_model_paths(root, model, language)
    if installed is not None:
        if progress is not None:
            progress(1, 1)
        return installed
    model_id = resolve_model_id(model, language)
    lang_code = resolve_model_language(model_id, language)
    ids = required_asset_ids(model_id, language)
    key = _state_key(root, model_id, "tinylid" in ids)
    with _LOCK:
        key_lock = _KEY_LOCKS.setdefault(key, threading.Lock())
    with key_lock:
        total = sum(int(TINYASR_ASSETS[asset_id].get("size", 0) or 0) for asset_id in ids)
        downloaded = 0

        def report(extra: int = 0) -> None:
            if progress is not None:
                progress(min(total, downloaded + int(extra)), total)

        for asset_id in ids:
            target = asset_path(root, asset_id)
            asset_size = int(TINYASR_ASSETS[asset_id].get("size", 0) or 0)
            if _asset_ready(target):
                downloaded += asset_size
                report()
                continue

            def on_chunk(value: int, base: int = downloaded) -> None:
                if progress is not None:
                    progress(min(total, base + int(value)), total)

            _install_asset(asset_id, root, on_chunk)
            downloaded += asset_size
            report()
    paths = installed_model_paths(root, model, language)
    if paths is None:
        raise RuntimeError("TinyASR model files are still missing after download")
    return paths


def start_download(
    download_root: str | Path,
    model: str | Path | None = None,
    language: str | None = None,
) -> dict[str, Any]:
    """Start downloading the TinyASR model files in the background if needed."""
    root = Path(download_root).expanduser()
    try:
        model_id = resolve_model_id(model, language)
        lang_code = resolve_model_language(model_id, language)
        ids = required_asset_ids(model_id, language)
    except ValueError as exc:
        return {
            "model": normalize_model_id(model),
            "state": "error",
            "downloaded": 0,
            "total": 0,
            "path": "",
            "error": str(exc),
        }
    key = _state_key(root, model_id, "tinylid" in ids)
    with _LOCK:
        current = _STATES.get(key)
        if current is not None and current.get("state") == "downloading":
            return dict(current)
    if installed_model_paths(root, model_id, language) is not None:
        unpacked_size = sum(asset_path(root, asset_id).stat().st_size for asset_id in ids)
        return _set_state(
            key,
            model=model_id,
            language=lang_code or "",
            state="ready",
            downloaded=unpacked_size,
            total=unpacked_size,
            path=str(asset_path(root, model_id)),
            error="",
        )
    total = sum(int(TINYASR_ASSETS[asset_id].get("size", 0) or 0) for asset_id in ids)
    _set_state(
        key,
        model=model_id,
        language=lang_code or "",
        state="downloading",
        downloaded=0,
        total=total,
        path="",
        error="",
    )

    def worker() -> None:
        def progress(done: int, _total: int) -> None:
            _set_state(key, downloaded=int(done), total=int(_total))

        try:
            paths = ensure_downloaded(root, model_id, language, progress=progress)
            unpacked_size = sum(Path(paths[asset_id]).stat().st_size for asset_id in ids)
            _set_state(
                key,
                state="ready",
                downloaded=unpacked_size,
                total=unpacked_size,
                path=paths["asr"],
                error="",
            )
        except Exception as exc:  # noqa: BLE001 - surfaced in Settings UI
            _set_state(key, state="error", error=f"{type(exc).__name__}: {exc}")

    threading.Thread(target=worker, daemon=True, name="mydive-tinyasr-download").start()
    return get_state(root, model_id, language)


def remove_model_files(
    download_root: str | Path,
    model: str | Path | None = None,
    language: str | None = None,
) -> None:
    """Delete unpacked files for one model (used to retry after a corrupt load)."""
    root = Path(download_root).expanduser()
    try:
        ids = required_asset_ids(model, language)
    except ValueError:
        model_id = normalize_model_id(model)
        ids = [model_id, "silero_vad"] if model_id else ["silero_vad"]
    for asset_id in ids:
        path = asset_path(root, asset_id)
        try:
            if path.exists():
                path.unlink()
        except OSError:
            pass


__all__ = [
    "DEFAULT_LANGUAGE",
    "DEFAULT_MODEL",
    "HELPER_ASSETS",
    "TINYASR_ASSETS",
    "TINYASR_MODEL_IDS",
    "asset_path",
    "ensure_downloaded",
    "get_state",
    "installed_model_paths",
    "language_label",
    "model_label",
    "model_languages",
    "normalize_model_id",
    "remove_model_files",
    "required_asset_ids",
    "resolve_model_id",
    "resolve_model_language",
    "start_download",
]
