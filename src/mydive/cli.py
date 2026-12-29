"""Command-line interface for MyDive."""

from __future__ import annotations

import argparse
import importlib
import os
import platform
import sys

from . import __version__
from .config import Config, ConfigError, optional_env
from .logging_setup import setup_logging


def _fix_console_encoding() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001
            pass


def enable_dpi_awareness() -> None:
    """Make the process DPI-aware so screenshot pixels match input coordinates."""
    if sys.platform != "win32":
        return
    try:
        import ctypes

        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:  # noqa: BLE001
        try:
            import ctypes

            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:  # noqa: BLE001
            pass


def _cmd_doctor(cfg: Config, _args: argparse.Namespace) -> int:
    try:
        from .stt.compat import ensure_pyav_compat

        ensure_pyav_compat()
    except Exception:  # noqa: BLE001
        pass
    print(f"MyDive {__version__}")
    print(f"Python {platform.python_version()} on {platform.system()} {platform.release()}")
    print(f"Config: {cfg.path or '(not found, using defaults)'}")
    print(f"Root:   {cfg.root}")
    print()
    providers = [
        ("llm", "llm.active"),
        ("stt", "stt.active"),
        ("tts", "tts.active"),
        ("images", "images.active"),
        ("wake", "wake.active"),
    ]
    for category, key in providers:
        active = cfg.get(key)
        if active is None:
            print(f"{category:5s}: (not configured)")
            continue
        section = f"{category}.{active}"
        env_name = str(cfg.get(f"{section}.api_key_env", "") or "")
        optional_secret = (
            (category == "llm" and active == "local")
            or (category == "tts" and active == "macvox")
            or (category == "stt" and active == "openai" and not env_name)
            or (category == "images" and active == "zimage")
        )
        if env_name:
            if optional_env(env_name):
                status = "set"
            else:
                status = "not set (optional)" if optional_secret else "MISSING"
            print(f"{category:5s}: {active}  (secret {env_name}: {status})")
        else:
            print(f"{category:5s}: {active}")
        if category == "llm":
            print(f"       model: {cfg.get(f'{section}.model', '(unknown)')}")
        if category == "wake" and active == "vosk":
            model_path = cfg.resolve_path(cfg.get(f"{section}.model_path", "models/vosk-model-small-ru-0.22"))
            state = "ok" if model_path.exists() else "MISSING (run: python -m mydive download-models)"
            print(f"       model: {model_path} [{state}]")
    print()
    for module_name in ("openai", "httpx", "numpy", "sounddevice", "mss", "pyautogui", "pycaw", "faster_whisper", "vosk"):
        try:
            importlib.import_module(module_name)
            mark = "ok"
        except Exception:  # noqa: BLE001
            mark = "not installed"
        print(f"  {module_name:15s} {mark}")
    return 0


def _cmd_modules(_cfg: Config, _args: argparse.Namespace) -> int:
    groups = [
        ("llm", "mydive.llm"),
        ("stt", "mydive.stt"),
        ("tts", "mydive.tts"),
        ("images", "mydive.images"),
        ("wake", "mydive.wake"),
    ]
    for category, module_name in groups:
        try:
            module = importlib.import_module(module_name)
            names = sorted(getattr(module, "BUILTINS", {}).keys())
        except Exception as exc:  # noqa: BLE001
            print(f"{category}: unavailable ({type(exc).__name__}: {exc})")
            continue
        print(f"{category}: {', '.join(names) if names else '(none)'}")
    return 0


def _cmd_tools(cfg: Config, _args: argparse.Namespace) -> int:
    from .tools import build_default_registry

    registry = build_default_registry(cfg)
    for tool in registry.all():
        print(f"- {tool.name}: {tool.description.splitlines()[0]}")
    return 0


def _cmd_ask(cfg: Config, args: argparse.Namespace) -> int:
    from .runtime.text import run_ask

    text = " ".join(args.text).strip()
    answer = run_ask(cfg, text)
    print(answer)
    if args.speak:
        _speak_text(cfg, answer)
    return 0


def _cmd_chat(cfg: Config, _args: argparse.Namespace) -> int:
    from .runtime.text import run_chat

    return run_chat(cfg)


def _speak_text(cfg: Config, text: str, no_play: bool = False) -> int:
    from .tts import create_tts

    client = create_tts(cfg)
    wav = client.synthesize(text)
    if no_play:
        print(f"Synthesized {len(wav)} bytes of WAV audio.")
    else:
        from .audio.player import AudioPlayer

        AudioPlayer(cfg.section("audio")).play_wav_bytes(wav)
    return 0


def _cmd_say(cfg: Config, args: argparse.Namespace) -> int:
    text = " ".join(args.text).strip()
    return _speak_text(cfg, text, no_play=args.no_play)


def _cmd_voice(cfg: Config, _args: argparse.Namespace) -> int:
    from .runtime.voice import run_voice

    enable_dpi_awareness()
    return run_voice(cfg)


def _cmd_download_models(cfg: Config, args: argparse.Namespace) -> int:
    from .models import download_piper_voices, download_wake_model, resolve_wake_model_path

    what = args.what
    wake_model = resolve_wake_model_path(getattr(args, "wake_model", None)) or None
    if what in {"all", "wake"}:
        code = download_wake_model(cfg, target="wake", model_path=wake_model)
        if code:
            return code
        if what == "wake":
            return 0
    if what in {"all", "piper"}:
        return download_piper_voices(cfg)
    return 0


def _cmd_desktop(cfg: Config, args: argparse.Namespace) -> int:
    try:
        from .desktop.app import run_desktop
    except ImportError as exc:
        print(
            f"error: desktop UI dependencies are not installed ({exc}). "
            "Run: uv sync --extra desktop",
            file=sys.stderr,
        )
        return 2
    config_path = None
    if getattr(args, "config", None):
        config_path = os.path.abspath(args.config)
    else:
        config_path = str(cfg.path) if cfg.path else str(cfg.root / "config.toml")
    return run_desktop(cfg, config_path=config_path, show_settings=bool(getattr(args, "settings", False)))


def _cmd_selfcheck(_cfg: Config, _args: argparse.Namespace) -> int:
    from .selfcheck import run_selfcheck

    return run_selfcheck()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="mydive", description="Voice-first desktop assistant")
    parser.add_argument("--version", action="version", version=f"mydive {__version__}")
    parser.add_argument("--config", default=None, help="Path to config.toml (default: ./config.toml)")
    parser.add_argument("--log-level", default="INFO", help="DEBUG, INFO, WARNING, ERROR")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("doctor", help="Show active providers and environment readiness")
    p.set_defaults(func=_cmd_doctor)

    p = sub.add_parser("modules", help="List registered provider modules")
    p.set_defaults(func=_cmd_modules)

    p = sub.add_parser("tools", help="List agent tools")
    p.set_defaults(func=_cmd_tools)

    p = sub.add_parser("ask", help="Run one text command through the agent")
    p.add_argument("text", nargs="+")
    p.add_argument("--speak", action="store_true", help="Speak the final answer")
    p.set_defaults(func=_cmd_ask)

    p = sub.add_parser("chat", help="Interactive text chat with the agent")
    p.set_defaults(func=_cmd_chat)

    p = sub.add_parser("say", help="Synthesize text with the active TTS module")
    p.add_argument("text", nargs="+")
    p.add_argument("--no-play", action="store_true")
    p.set_defaults(func=_cmd_say)

    p = sub.add_parser("voice", help="Run the full voice assistant loop")
    p.set_defaults(func=_cmd_voice)

    p = sub.add_parser("download-models", help="Download local models (wake word, fast Piper TTS voice)")
    p.add_argument("what", nargs="?", default="all", choices=["all", "wake", "piper"])
    p.add_argument(
        "wake_model",
        nargs="?",
        default=None,
        help="Vosk wake-word model for 'wake': small (default), ru-0.22 or ru-0.42 (or a model path)",
    )
    p.set_defaults(func=_cmd_download_models)

    p = sub.add_parser("desktop", help="Run the Windows desktop app (tray icon, indicator, settings)")
    p.add_argument("--settings", action="store_true", help="Open the settings dialog on startup")
    p.set_defaults(func=_cmd_desktop)

    p = sub.add_parser("selfcheck", help="Check bundled modules/resources (used by the frozen build)")
    p.set_defaults(func=_cmd_selfcheck)
    return parser


def main(argv: list[str] | None = None) -> int:
    _fix_console_encoding()
    # The frozen desktop/voice build excludes PyAV; install the stub before any
    # code path can import faster_whisper (continuous listening, STT models).
    try:
        from .stt.compat import ensure_pyav_compat

        ensure_pyav_compat()
    except Exception:  # noqa: BLE001 - compatibility helper must never block startup
        pass
    frozen = bool(getattr(sys, "frozen", False))
    if frozen:
        try:
            from .frozen import ensure_frozen_stdio

            ensure_frozen_stdio()
        except Exception:  # noqa: BLE001
            pass
        try:
            from .deps import setup_resource_dependencies

            setup_resource_dependencies()
        except Exception as exc:  # noqa: BLE001
            print(f"[deps] setup failed: {type(exc).__name__}: {exc}", file=sys.stderr)
    parser = build_parser()
    args = parser.parse_args(argv)
    setup_logging(args.log_level)
    if frozen and not args.config:
        try:
            from .frozen import prepare_user_data

            args.config = str(prepare_user_data() / "config.toml")
        except Exception:  # noqa: BLE001
            pass
    try:
        cfg = Config.load(args.config)
    except Exception as exc:  # noqa: BLE001
        print(f"error: cannot load configuration: {exc}", file=sys.stderr)
        return 2
    try:
        return int(args.func(cfg, args) or 0)
    except ConfigError as exc:
        print(f"configuration error: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print()
        return 130
    except Exception as exc:  # noqa: BLE001
        if args.log_level.upper() == "DEBUG":
            raise
        print(f"error: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
