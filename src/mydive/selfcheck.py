"""Self-check for the frozen Windows build: verifies bundled modules and resources."""

from __future__ import annotations

import importlib
import json
import os
import sys
import time
import traceback
from pathlib import Path


def run_selfcheck() -> int:
    from .config import Config
    from .frozen import is_frozen, prepare_user_data, user_data_dir

    results: dict[str, object] = {"frozen": is_frozen(), "python": sys.version, "checks": {}}
    checks: dict[str, object] = results["checks"]  # type: ignore[assignment]
    ok = True
    try:
        from .stt.compat import ensure_pyav_compat

        ensure_pyav_compat()
    except Exception:  # noqa: BLE001
        pass
    try:
        from .deps import setup_resource_dependencies

        loaded = setup_resource_dependencies()
        checks["resource_deps"] = "ok" if loaded or not is_frozen() else "MISSING"
        if is_frozen() and not loaded:
            ok = False
    except Exception as exc:  # noqa: BLE001
        checks["resource_deps"] = f"FAIL: {type(exc).__name__}: {exc}"
        ok = False

    modules = [
        "PySide6.QtCore",
        "PySide6.QtGui",
        "PySide6.QtWidgets",
        "PySide6.QtMultimedia",
        "PySide6.QtWebEngineWidgets",
        "PySide6.QtWebEngineCore",
        "tomlkit",
        "sounddevice",
        "numpy",
        "mss",
        "PIL",
        "pyautogui",
        "pyperclip",
        "pygetwindow",
        "pycaw",
        "comtypes",
        "psutil",
        "openai",
        "httpx",
        "vosk",
        "faster_whisper",
        "ctranslate2",
        "playwright",
        "piper_tts",
        "mydive.desktop.app",
        "mydive.desktop.indicator",
        "mydive.desktop.overlay",
        "mydive.desktop.settings_dialog",
        "mydive.desktop.service",
        "mydive.desktop.hotkey",
        "mydive.desktop.screen_lock",
        "mydive.desktop.autostart",
        "mydive.tools.browser",
        "mydive.tools.browser_bridge",
        "mydive.tools.opencode",
        "mydive.tools.screenshot",
        "mydive.tools.imagegen",
        "mydive.tools.view_image",
        "mydive.tools.imagemagick",
        "mydive.tools.ffmpeg",
        "mydive.tools.overlay",
        "mydive.tools.speak",
        "mydive.tools.state",
        "mydive.tools.file_tools",
        "mydive.tools.logs",
        "mydive.tools.processes",
        "mydive.tools.notify",
        "mydive.tools.window_input",
        "mydive.clipboard_history",
        "mydive.temp_paths",
        "mydive.speech",
        "mydive.proc",
        "mydive.images.zimage",
        "mydive.images.zimage_models",
        "mydive.images.openrouter",
        "mydive.tts.openrouter",
        "mydive.wake.vosk_wake",
        "mydive.wake.tinyasr_wake",
        "mydive.audio.continuous",
        "mydive.stt.local_whisper",
        "mydive.stt.compat",
        "mydive.stt.whisper_models",
        "mydive.stt.tinyasr_catalog",
        "mydive.stt.tinyasr_models",
        "mydive.stt.tinyasr_native",
        "mydive.runtime.continuous",
        "mydive.tools.skills",
        "mydive.tools.ask_user",
        "mydive.tools.announce",
        "mydive.tts.macvox",
        "mydive.tts.voxcpm2",
        "mydive.tts.sapi",
        "mydive.tts.openai_speech",
        "mydive.tts.piper",
        "mydive.memory",
        "mydive.memory_pages",
        "mydive.companion",
        "mydive.companion.crypto",
        "mydive.companion.hub",
        "mydive.companion.pairing",
        "mydive.companion.server",
        "mydive.companion.service",
        "mydive.companion.tunnel",
        "mydive.tools.memory",
        "mydive.tools.pages",
        "mydive.tools.tool_feedback",
        "mydive.desktop.companion_ui",
        "cryptography",
        "qrcode",
        "mydive.tools.settings",
        "mydive.sync",
        "mydive.sync.folder",
        "mydive.sync.webdav",
        "mydive.sync.s3",
        "mydive.sync.git",
        "mydive.sync.manager",
        "mydive.webui",
        "mydive.child_sessions",
        "mydive.tools.webui",
        "mydive.tools.sync",
        "mydive.tools.child_sessions",
        "mydive.tools.parent_session",
        "mydive.tools.silence",
        "mydive.log_files",
        "mydive.images.local_model",
        "mydive.images.zimage_runtime",
        "mydive.images.sdcpp_runtime",
        "mydive.images.runtime_installer",
        "mydive.mcp.client",
        "mydive.mcp.manager",
        "mydive.mcp.trust",
        "mydive.tools.mcp",
        "mydive.guide",
        "mydive.tts.piper_voices",
        "timeit",
    ]
    for name in modules:
        try:
            importlib.import_module(name)
            checks[name] = "ok"
        except Exception as exc:  # noqa: BLE001
            checks[name] = f"FAIL: {type(exc).__name__}: {exc}"
            ok = False

    for name in ("playwright.sync_api", "vosk", "onnxruntime", "ctranslate2", "piper_tts"):
        try:
            importlib.import_module(name)
            checks[f"dep:{name}"] = "ok"
        except Exception as exc:  # noqa: BLE001
            checks[f"dep:{name}"] = f"FAIL: {type(exc).__name__}: {exc}"
            ok = False

    try:
        from faster_whisper.utils import get_assets_path

        silero_path = Path(get_assets_path()) / "silero_vad_v6.onnx"
        checks["silero_vad_asset"] = "ok" if silero_path.is_file() else f"MISSING: {silero_path}"
        if not silero_path.is_file():
            ok = False
    except Exception as exc:  # noqa: BLE001
        checks["silero_vad_asset"] = f"FAIL: {type(exc).__name__}: {exc}"
        ok = False

    try:
        if is_frozen():
            data_dir = prepare_user_data()
        else:
            cfg = Config.load()
            data_dir = cfg.root
        results["data_dir"] = str(data_dir)
        from .stt.tinyasr_native import find_tinyasr_library

        tinyasr_library = find_tinyasr_library(data_dir)
        checks["tinyasr_library"] = (
            f"ok ({tinyasr_library})"
            if tinyasr_library is not None
            else "MISSING: tinyasr.dll (deps/tinyasr.zip dependency pack)"
        )
        if tinyasr_library is None:
            ok = False
        model = data_dir / "models" / "vosk-model-small-ru-0.22"
        checks["vosk_model"] = "ok" if model.exists() else f"MISSING: {model}"
        if not model.exists():
            ok = False
        piper_model = data_dir / "models" / "piper" / "ru_RU-irina-medium.onnx"
        checks["piper_model"] = "ok" if piper_model.exists() else f"MISSING: {piper_model}"
        if not piper_model.exists():
            ok = False
        cfg_path = data_dir / "config.toml"
        checks["config_toml"] = "ok" if cfg_path.is_file() else f"MISSING: {cfg_path}"
        if not cfg_path.is_file():
            ok = False
        from .guide import user_guide_index

        guide_index = user_guide_index()
        checks["user_guide"] = "ok" if guide_index.is_file() else f"MISSING: {guide_index}"
        if not guide_index.is_file():
            ok = False
        from .tools.browser_bridge import extension_source_dir

        ext_manifest = extension_source_dir() / "manifest.json"
        checks["browser_extension"] = "ok" if ext_manifest.is_file() else f"MISSING: {ext_manifest}"
        if not ext_manifest.is_file():
            ok = False
        from .images.sdcpp_runtime import SdCppBackend, sdcpp_runtime_status

        smoke_cfg = Config.load(cfg_path) if cfg_path.is_file() else Config.load()
        runtime_info = sdcpp_runtime_status(data_dir)
        if runtime_info["available"]:
            checks["imagegen_runtime"] = (
                f"ok (stable-diffusion.cpp: {runtime_info['runtime_dir']})"
            )
        else:
            missing = ", ".join(str(name) for name in runtime_info.get("missing", []))
            checks["imagegen_runtime"] = (
                "MISSING: stable-diffusion.cpp runtime"
                + (f" (missing: {missing})" if missing else "")
            )
            ok = False
        if str(os.environ.get("MYDIVE_IMAGEGEN_CHECK", "") or "").strip() in {"1", "true", "yes"}:
            if not runtime_info["available"]:
                checks["imagegen_generation"] = (
                    "FAIL: runtime missing: "
                    + ", ".join(str(name) for name in runtime_info.get("missing", []))
                )
                ok = False
            else:
                try:
                    from .images.local_model import LocalGenerationRequest

                    options = dict(smoke_cfg.section("images.zimage") or {})
                    profile = str(
                        options.get("model_profile")
                        or smoke_cfg.get("images.zimage.model_profile", "q4_k_s")
                        or "q4_k_s"
                    )
                    models_dir = smoke_cfg.resolve_path(
                        str(options.get("models_dir") or smoke_cfg.get("images.zimage.models_dir", "models"))
                    )
                    backend = SdCppBackend(options, profile, models_dir, data_dir)
                    started = time.monotonic()
                    backend.load()
                    try:
                        result = backend.generate(
                            LocalGenerationRequest(
                                prompt="a red apple on a wooden table, selfcheck",
                                width=256,
                                height=256,
                                steps=2,
                                seed=12345,
                            )
                        )
                    finally:
                        backend.unload()
                    elapsed = round(time.monotonic() - started, 1)
                    data = bytes(result.data or b"")
                    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
                        raise RuntimeError("generated image is not a valid PNG")
                    out_path = data_dir / "artifacts" / "images" / "imagegen-selfcheck.png"
                    out_path.parent.mkdir(parents=True, exist_ok=True)
                    out_path.write_bytes(data)
                    checks["imagegen_generation"] = (
                        f"ok: {result.width}x{result.height}, {len(data)} bytes, "
                        f"elapsed={elapsed}s, backend={result.meta.get('backend', '')}, saved={out_path}"
                    )
                except Exception as exc:  # noqa: BLE001
                    detail = traceback.format_exc()
                    checks["imagegen_generation"] = (
                        f"FAIL: {type(exc).__name__}: {exc}\n{detail[-4000:]}"
                    )
                    ok = False
        from .tools.imagemagick import find_magick_executable

        magick_exe = find_magick_executable(data_dir)
        checks["imagemagick"] = (
            "ok" if magick_exe is not None else "MISSING: portable ImageMagick (magick.exe)"
        )
        if magick_exe is None:
            ok = False
        from .tools.ffmpeg import find_ffmpeg_executables

        ffmpeg_exe, ffprobe_exe = find_ffmpeg_executables(data_dir)
        checks["ffmpeg"] = (
            "ok"
            if ffmpeg_exe is not None and ffprobe_exe is not None
            else "MISSING: portable FFmpeg/ffprobe (ffmpeg.exe / ffprobe.exe)"
        )
        if ffmpeg_exe is None or ffprobe_exe is None:
            ok = False
    except Exception:  # noqa: BLE001
        checks["setup"] = traceback.format_exc()[-1000:]
        ok = False

    results["ok"] = ok
    try:
        data_dir = prepare_user_data() if is_frozen() else Path(results.get("data_dir", "."))  # type: ignore[arg-type]
        out_dir = data_dir / "logs"
        out_dir.mkdir(parents=True, exist_ok=True)
        out = out_dir / "selfcheck.json"
        out.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass
    return 0 if ok else 1
