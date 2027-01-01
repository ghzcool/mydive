"""Agent tool for reading and changing MyDive settings by voice."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Callable

from ..config import Config
from ..desktop.settings_store import save_settings
from ..images.zimage_models import resolve_profile as resolve_zimage_profile
from .base import Tool, ToolResult


def _nonempty_str(value: Any) -> str:
    text = str(value).strip()
    if not text:
        raise ValueError("value must not be empty")
    return text


def _string(value: Any) -> str:
    return str(value).strip()


def _bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    low = str(value).strip().lower()
    if low in {"true", "1", "yes", "on", "да", "вкл", "включить"}:
        return True
    if low in {"false", "0", "no", "off", "нет", "выкл", "выключить"}:
        return False
    raise ValueError(f"expected a boolean, got {value!r}")


def _int_range(minimum: int, maximum: int):
    def convert(value: Any) -> int:
        if isinstance(value, bool):
            raise ValueError("expected an integer, got boolean")
        try:
            number = int(float(str(value).replace(",", ".")))
        except (TypeError, ValueError) as exc:
            raise ValueError(f"expected an integer, got {value!r}") from exc
        if not minimum <= number <= maximum:
            raise ValueError(f"value must be between {minimum} and {maximum}")
        return number

    return convert


def _float_range(minimum: float, maximum: float):
    def convert(value: Any) -> float:
        try:
            number = float(str(value).replace(",", "."))
        except (TypeError, ValueError) as exc:
            raise ValueError(f"expected a number, got {value!r}") from exc
        if not minimum <= number <= maximum:
            raise ValueError(f"value must be between {minimum} and {maximum}")
        return number

    return convert


def _enum(*values: str):
    allowed = set(values)

    def convert(value: Any) -> str:
        text = str(value).strip()
        if text not in allowed:
            raise ValueError(f"value must be one of: {', '.join(values)}")
        return text

    return convert


def _aliases(value: Any) -> list[str]:
    if isinstance(value, str):
        items = [part.strip() for part in value.split(",")]
    elif isinstance(value, (list, tuple)):
        items = [str(part).strip() for part in value]
    else:
        raise ValueError("expected a list of strings or a comma-separated string")
    return [item for item in items if item]


def _zimage_profile(value: Any) -> str:
    text = str(value).strip().lower()
    try:
        return resolve_zimage_profile(text)
    except ValueError as exc:
        raise ValueError(str(exc)) from exc


def _ui_language(value: Any) -> str:
    from ..i18n import SUPPORTED_CODES, normalize_language_code

    text = str(value or "").strip().lower()
    if text in {"", "system", "auto", "default"}:
        return ""
    code = normalize_language_code(text)
    if code in SUPPORTED_CODES:
        return code
    raise ValueError("language must be one of: " + ", ".join(sorted(SUPPORTED_CODES)) + " (or empty for system)")


def _hotkey(value: Any) -> str:
    text = str(value).strip().lower()
    if not text:
        return ""
    parts = [p.strip() for p in text.split("+") if p.strip()]
    modifiers = {"ctrl", "control", "alt", "shift", "win", "super", "cmd", "windows"}
    if len(parts) < 2 or not any(p in modifiers for p in parts):
        raise ValueError("hotkey must look like 'ctrl+alt+m' (at least one modifier and a key)")
    return text


# path -> converter
SPECS: dict[str, Callable[[Any], Any]] = {
    # LLM
    "llm.active": _enum("opencode", "openrouter", "local"),
    "llm.opencode.model": _nonempty_str,
    "llm.opencode.base_url": _nonempty_str,
    "llm.openrouter.model": _nonempty_str,
    "llm.openrouter.base_url": _nonempty_str,
    "llm.local.model": _nonempty_str,
    "llm.local.base_url": _nonempty_str,
    "llm.max_steps": _int_range(1, 20000),
    "llm.reasoning_effort": _enum("", "none", "minimal", "low", "medium", "high", "max"),
    "llm.context_window_tokens": _int_range(2000, 2000000),
    "llm.compact_at_ratio": _float_range(0.3, 0.95),
    "llm.compact_keep_turns": _int_range(0, 10),
    # STT
    "stt.active": _enum("local_whisper", "tinyasr", "openai"),
    "stt.local_whisper.model": _nonempty_str,
    "stt.local_whisper.device": _enum("auto", "cuda", "cpu"),
    "stt.local_whisper.compute_type": _enum("auto", "float16", "int8"),
    "stt.local_whisper.language": _string,
    "stt.tinyasr.model": _string,
    "stt.tinyasr.language": _string,
    "stt.tinyasr.threads": _int_range(0, 64),
    "stt.tinyasr.download_root": _nonempty_str,
    "stt.openai.base_url": _nonempty_str,
    "stt.openai.model": _nonempty_str,
    "stt.openai.language": _string,
    # TTS
    "tts.active": _enum("macvox", "voxcpm2", "openai", "openrouter", "sapi", "piper"),
    "tts.macvox.base_url": _nonempty_str,
    "tts.macvox.voice": _nonempty_str,
    "tts.macvox.mode": _nonempty_str,
    "tts.macvox.format": _enum("wav", "mp3", "flac", "ogg", "opus", "m4a"),
    "tts.voxcpm2.script_path": _nonempty_str,
    "tts.voxcpm2.mode": _enum("", "design", "reference"),
    "tts.voxcpm2.device": _enum("", "cuda", "cpu"),
    "tts.voxcpm2.description": _string,
    "tts.openai.base_url": _nonempty_str,
    "tts.openai.model": _nonempty_str,
    "tts.openai.voice": _nonempty_str,
    "tts.openrouter.base_url": _nonempty_str,
    "tts.openrouter.model": _nonempty_str,
    "tts.openrouter.voice": _string,
    "tts.openrouter.instructions": _string,
    "tts.openrouter.reference_audio": _string,
    "tts.openrouter.reference_text": _string,
    "tts.openrouter.reference_image": _string,
    "tts.openrouter.speed": _float_range(0.5, 2.0),
    "tts.openrouter.sample_rate": _int_range(8000, 48000),
    "tts.openrouter.timeout_s": _float_range(5.0, 600.0),
    "tts.sapi.voice": _string,
    "tts.piper.voice": _nonempty_str,
    "tts.piper.model_dir": _nonempty_str,
    "tts.piper.device": _enum("cpu", "cuda"),
    "tts.piper.speaker_id": _int_range(0, 1000),
    "tts.piper.length_scale": _float_range(0.5, 2.0),
    # Wake word and voice behaviour
    "wake.vosk.phrase": _nonempty_str,
    "wake.vosk.aliases": _aliases,
    "wake.vosk.model_path": _nonempty_str,
    "voice.speak_replies": _bool,
    "voice.language": _string,
    "voice.speak_progress": _bool,
    "voice.progress_delay_s": _float_range(0.0, 60.0),
    "voice.progress_interval_s": _float_range(0.0, 120.0),
    # Audio / pauses
    "audio.input_device": _string,
    "audio.silence_ms": _int_range(300, 10000),
    "audio.start_timeout_s": _float_range(1.0, 30.0),
    "audio.clarify_timeout_s": _float_range(1.0, 60.0),
    "audio.max_command_s": _int_range(5, 120),
    "audio.rms_threshold": _float_range(0.005, 0.5),
    "audio.block_ms": _int_range(20, 500),
    "audio.pre_roll_ms": _int_range(0, 2000),
    "audio.listening_mode": _enum("wake_word", "continuous_whisper"),
    "audio.continuous.model": _nonempty_str,
    "audio.continuous.filter_criterion": _string,
    "audio.continuous.clarify_timeout_s": _float_range(1.0, 120.0),
    # Tools
    "tools.shell.shell": _enum("powershell", "cmd"),
    "tools.shell.encoding": _nonempty_str,
    "tools.shell.log_dir": _nonempty_str,
    "tools.shell.timeout_s": _int_range(1, 3600),
    "tools.shell.max_output_chars": _int_range(100, 200000),
    "tools.screenshot.max_width": _int_range(0, 10000),
    "tools.screenshot.grid": _bool,
    "tools.screenshot.crosshair": _bool,
    "tools.screenshot.grid_step": _int_range(0, 1000),
    "tools.screenshot.label_font_px": _int_range(12, 48),
    "tools.browser.headless": _bool,
    "tools.imagemagick.magick_path": _string,
    "tools.imagemagick.timeout_s": _float_range(5.0, 600.0),
    "tools.ffmpeg.ffmpeg_path": _string,
    "tools.ffmpeg.ffprobe_path": _string,
    "tools.ffmpeg.timeout_s": _float_range(5.0, 3600.0),
    # Image generation
    "images.enabled": _bool,
    "images.active": _enum("zimage", "openrouter"),
    "images.output_dir": _nonempty_str,
    "images.max_pixels": _int_range(4096, 4194304),
    "images.zimage.model_profile": _zimage_profile,
    "images.zimage.models_dir": _nonempty_str,
    "images.zimage.backend": _enum("auto", "sdcpp", "diffusers"),
    "images.zimage.server_port": _int_range(0, 65535),
    "images.zimage.server_start_timeout_s": _float_range(5.0, 3600.0),
    "images.zimage.generation_timeout_s": _float_range(5.0, 3600.0),
    "images.zimage.sampling_method": _nonempty_str,
    "images.zimage.scheduler": _nonempty_str,
    "images.zimage.rng": _nonempty_str,
    "images.zimage.sampler_rng": _nonempty_str,
    "images.zimage.threads": _int_range(0, 1024),
    "images.zimage.device": _nonempty_str,
    "images.zimage.dtype": _enum("auto", "bfloat16", "float16", "float32"),
    "images.zimage.width": _int_range(64, 4096),
    "images.zimage.height": _int_range(64, 4096),
    "images.zimage.steps": _int_range(1, 100),
    "images.zimage.cfg_scale": _float_range(0.0, 30.0),
    "images.zimage.strength": _float_range(0.0, 1.0),
    "images.zimage.offload_to_cpu": _bool,
    "images.openrouter.base_url": _nonempty_str,
    "images.openrouter.model": _nonempty_str,
    # Memory and skills sync
    "skills.auto_learn": _bool,
    "automation.compact_at_ratio": _float_range(0.3, 0.95),
    "memory.path": _nonempty_str,
    "memory.pages_dir": _nonempty_str,
    "skills.path": _nonempty_str,
    # Android companion
    "companion.enabled": _bool,
    "companion.host": _nonempty_str,
    "companion.port": _int_range(0, 65535),
    "companion.public_url": _string,
    "companion.tunnel": _string,
    "companion.cloudflared_path": _string,
    "companion.name": _string,
    "companion.path": _nonempty_str,
    "companion.max_events": _int_range(10, 1000),
    "sync.active": _nonempty_str,
    "sync.on_startup": _bool,
    "sync.on_change": _bool,
    "sync.interval_minutes": _int_range(1, 1440),
    "sync.files": _aliases,
    "sync.folder.folder_path": _string,
    "sync.webdav.base_url": _string,
    "sync.webdav.remote_dir": _string,
    "sync.webdav.username": _string,
    "sync.webdav.password_env": _string,
    "sync.webdav.timeout_s": _float_range(5.0, 300.0),
    "sync.s3.endpoint": _string,
    "sync.s3.bucket": _string,
    "sync.s3.prefix": _string,
    "sync.s3.region": _string,
    "sync.s3.access_key_env": _string,
    "sync.s3.secret_key_env": _string,
    "sync.s3.session_token_env": _string,
    "sync.s3.path_style": _bool,
    "sync.s3.timeout_s": _float_range(5.0, 300.0),
    "sync.git.repo_url": _string,
    "sync.git.repo_dir": _nonempty_str,
    "sync.git.remote": _nonempty_str,
    "sync.git.branch": _nonempty_str,
    "sync.git.remote_dir": _string,
    "sync.git.timeout_s": _float_range(5.0, 600.0),
    # Desktop
    "desktop.language": _ui_language,
    "desktop.pause_hotkey": _hotkey,
    "desktop.indicator_width": _int_range(180, 460),
    "desktop.indicator_opacity": _float_range(0.25, 1.0),
    "desktop.indicator_enabled": _bool,
    "desktop.indicator_auto_hide": _bool,
    "desktop.notifications": _bool,
    # MCP servers
    "mcp.path": _nonempty_str,
    "mcp.timeout_s": _float_range(1.0, 600.0),
    "mcp.startup_timeout_s": _float_range(1.0, 120.0),
    "mcp.trust_ttl_hours": _float_range(0.0, 720.0),
    "mcp.trust_timeout_s": _float_range(1.0, 60.0),
    "mcp.max_output_chars": _int_range(1000, 100000),
}

ALIASES = {
    "wake.phrase": "wake.vosk.phrase",
    "wake.aliases": "wake.vosk.aliases",
    "wake.model": "wake.vosk.model_path",
    "wake.model_path": "wake.vosk.model_path",
    "audio.pause": "audio.silence_ms",
    "audio.pause_ms": "audio.silence_ms",
    "voice.pause": "audio.silence_ms",
    "audio.pause_after_wake": "audio.start_timeout_s",
    "audio.wait_command_s": "audio.start_timeout_s",
    "context.window": "llm.context_window_tokens",
    "context.window_tokens": "llm.context_window_tokens",
    "context.compact_at": "llm.compact_at_ratio",
    "ui.language": "desktop.language",
    "interface.language": "desktop.language",
}

_ACTIVE_VOICE_PATH = {
    "macvox": "tts.macvox.voice",
    "openai": "tts.openai.voice",
    "openrouter": "tts.openrouter.voice",
    "sapi": "tts.sapi.voice",
    "voxcpm2": "tts.voxcpm2.description",
}


class SettingsTool(Tool):
    name = "settings"
    description = (
        "Read and change MyDive program settings. Use action='get' to inspect current settings, "
        "or action='set' with 'path' and 'value' (or 'changes' as an object of path->value) to change them. "
        "Use this for voice requests like changing the TTS voice/provider, pause after the wake word, "
        "wake phrase/aliases, STT or LLM provider/model, context window or compaction threshold. "
        "Useful paths: tts.active (macvox|voxcpm2|openai|openrouter|sapi|piper); tts.voice (friendly alias for the "
        "active provider's voice, e.g. tts.macvox.voice='bob', tts.sapi.voice='Irina', tts.piper.voice); "
        "tts.macvox.voice; tts.macvox.base_url; tts.voxcpm2.description; tts.piper.voice; "
        "tts.openrouter.model (fish-audio/s3-pro:free | fish-audio/s2.1-pro-free:free | heygen/heygen-voice-1-turbo:free or custom OpenRouter TTS model); "
        "tts.openrouter.voice; tts.openrouter.instructions; tts.openrouter.reference_audio; tts.openrouter.reference_text; "
        "tts.openrouter.reference_image; tts.openrouter.speed (0.5-2.0); tts.openrouter.sample_rate; tts.openrouter.base_url; "
        "audio.input_device (microphone name; empty = system default microphone that automatically follows Windows default changes); "
        "audio.silence_ms (pause that ends the command, ms); audio.start_timeout_s (wait for command after "
        "wake word, s); audio.max_command_s; audio.rms_threshold; "
        "audio.listening_mode (wake_word default | continuous_whisper); audio.continuous.model (Whisper model for continuous listening); "
        "audio.continuous.filter_criterion (text criterion for the LLM filter); audio.continuous.clarify_timeout_s; "
        "(continuous pause uses audio.silence_ms); "
        "wake.phrase; wake.aliases (list); "
        "wake.vosk.model_path (Vosk wake-word model folder: models/vosk-model-small-ru-0.22 fast default, "
        "models/vosk-model-ru-0.22 or models/vosk-model-ru-0.42 full models with fewer false wake-word triggers); "
        "voice.speak_replies (bool); voice.language; voice.speak_progress (bool); "
        "llm.active; llm.opencode.model; llm.openrouter.model; "
        "llm.local.model; llm.local.base_url; llm.max_steps (1-20000, actions budget per request); "
        "llm.reasoning_effort (''|none|minimal|low|medium|high|max; 'none' disables reasoning); "
        "llm.context_window_tokens; llm.compact_at_ratio (0.3-0.95); "
        "stt.active (local_whisper|tinyasr|openai); stt.local_whisper.model; "
        "stt.tinyasr.model; stt.tinyasr.language (empty = auto-detect); stt.tinyasr.threads (0 = auto); "
        "stt.tinyasr.download_root; tools.screenshot.max_width (0 = original, or max width px); "
        "tools.screenshot.grid (bool; default true, overlay screen-coordinate grid with labels); tools.screenshot.crosshair (bool); "
        "tools.screenshot.grid_step (0 = auto ~40-60 px on scaled image, or fixed screen px); "
        "tools.screenshot.label_font_px (12-48, grid label font in image pixels); "
        "tools.browser.headless (bool, hide MyDive's own browser); "
        "tools.imagemagick.magick_path (empty = portable ImageMagick installed by setup); tools.imagemagick.timeout_s; "
        "tools.ffmpeg.ffmpeg_path; tools.ffmpeg.ffprobe_path; tools.ffmpeg.timeout_s; "
        "images.enabled (bool, master switch for image generation; false removes imagegen from the agent and it explains that image generation is off); "
        "images.max_pixels (4096-4194304, max total pixels width*height per image; default 262144 = 512x512; arbitrary aspect ratios are scaled to fit); "
        "images.active (zimage|openrouter, default image generation module); images.zimage.model_profile "
        "(q3_k_s|q4_k_s|q4_k_m, which Z-Image model files to download); images.zimage.models_dir; "
        "images.zimage.backend (auto|sdcpp|diffusers; default auto uses the fast local stable-diffusion.cpp runtime); "
        "images.zimage.server_port (0 = free port); images.zimage.server_start_timeout_s; images.zimage.generation_timeout_s; "
        "images.zimage.sampling_method; images.zimage.scheduler; images.zimage.rng; images.zimage.sampler_rng; images.zimage.threads; "
        "images.zimage.device (auto|cuda|cuda:N|cpu, diffusers backend); images.zimage.dtype (auto|bfloat16|float16|float32); "
        "images.zimage.width/height/steps/cfg_scale/strength/offload_to_cpu; "
        "skills.auto_learn (bool); memory.path; memory.pages_dir (memory pages folder); skills.path; "
        "companion.enabled (bool; Android companion); companion.host; companion.port; companion.public_url "
        "(stable public HTTPS URL for phone access); companion.tunnel (cloudflare|none); companion.cloudflared_path; "
        "companion.name; companion.path; companion.max_events; "
        "sync.active (local|folder|webdav|s3|git or custom module); sync.on_startup (bool); sync.on_change (bool); "
        "sync.interval_minutes (1-1440); sync.files (list of memory/skills); sync.folder.folder_path (direct folder storage, "
        "e.g. a Google Drive/OneDrive/Dropbox folder); sync.webdav.base_url/remote_dir/username/password_env/timeout_s; "
        "sync.s3.endpoint/bucket/prefix/region/access_key_env/secret_key_env/session_token_env/path_style/timeout_s; "
        "sync.git.repo_url/repo_dir/remote/branch/remote_dir/timeout_s; "
        "audio.clarify_timeout_s; desktop.language (en|ru|es|de|fr|it|pt|uk|tr|zh|ja|ko|bg or empty for system language); "
        "desktop.pause_hotkey; desktop.indicator_width; "
        "desktop.indicator_opacity (0.25-1.0); desktop.indicator_enabled (bool, show the on-screen indicator); "
        "desktop.indicator_auto_hide (bool, show on state change and smoothly fade out while waiting); "
        "desktop.notifications (bool, show tray popups, Windows toasts and background notifications; false disables them); "
        "mcp.path (JSON store of MCP servers); mcp.timeout_s; mcp.startup_timeout_s; mcp.trust_ttl_hours; "
        "mcp.trust_timeout_s; mcp.max_output_chars. Use the mcp tool to manage/check/connect/call MCP servers. "
        "Changes are saved to config.toml and take effect automatically after the current reply."
    )
    parameters = {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["get", "set"], "description": "Operation."},
            "path": {"type": "string", "description": "Setting path for get/set."},
            "value": {
                "description": "New value for action='set' with 'path' (string, number, boolean or list).",
            },
            "changes": {
                "type": "object",
                "description": "For action='set': object mapping setting paths to new values.",
                "additionalProperties": True,
            },
        },
        "required": ["action"],
    }

    def __init__(self, options: dict[str, Any] | None = None):
        super().__init__(options)
        root = Path(str(self.options.get("_root", "."))).expanduser()
        config_path = Path(str(self.options.get("_config_path", "") or "config.toml")).expanduser()
        if not config_path.is_absolute():
            config_path = root / config_path
        self.config_path = config_path
        self._on_changed = self.options.get("_on_changed")
        if not callable(self._on_changed):
            self._on_changed = None

    def _load_cfg(self) -> Config:
        if self.config_path.is_file():
            return Config.load(self.config_path)
        return Config.load()

    def _resolve(self, path: str, cfg: Config) -> str:
        raw = str(path or "").strip()
        if raw == "tts.voice":
            active = str(cfg.get("tts.active", "macvox"))
            if active not in _ACTIVE_VOICE_PATH:
                raise ValueError(f"TTS provider '{active}' has no simple voice setting")
            return _ACTIVE_VOICE_PATH[active]
        return ALIASES.get(raw, raw)

    def _summary(self, cfg: Config) -> str:
        llm_active = str(cfg.get("llm.active", "opencode"))
        stt_active = str(cfg.get("stt.active", "local_whisper"))
        tts_active = str(cfg.get("tts.active", "macvox"))
        data: dict[str, Any] = {
            "llm": {
                "active": llm_active,
                "model": cfg.get(f"llm.{llm_active}.model", ""),
                "base_url": cfg.get(f"llm.{llm_active}.base_url", ""),
                "max_steps": cfg.get("llm.max_steps", 200),
                "reasoning_effort": cfg.get("llm.reasoning_effort", "high"),
                "context_window_tokens": cfg.get("llm.context_window_tokens", 250000),
                "compact_at_ratio": cfg.get("llm.compact_at_ratio", 0.9),
                "compact_keep_turns": cfg.get("llm.compact_keep_turns", 2),
            },
            "stt": {
                "active": stt_active,
                "model": cfg.get(f"stt.{stt_active}.model", ""),
                "language": cfg.get(f"stt.{stt_active}.language", ""),
            },
            "tts": {
                "active": tts_active,
                "macvox.voice": cfg.get("tts.macvox.voice", ""),
                "macvox.base_url": cfg.get("tts.macvox.base_url", ""),
                "voxcpm2.description": cfg.get("tts.voxcpm2.description", ""),
                "openai.voice": cfg.get("tts.openai.voice", ""),
                "openrouter.model": cfg.get("tts.openrouter.model", "fish-audio/s3-pro:free"),
                "openrouter.voice": cfg.get("tts.openrouter.voice", ""),
                "openrouter.instructions": cfg.get("tts.openrouter.instructions", ""),
                "openrouter.reference_audio": cfg.get("tts.openrouter.reference_audio", ""),
                "openrouter.reference_text": cfg.get("tts.openrouter.reference_text", ""),
                "openrouter.reference_image": cfg.get("tts.openrouter.reference_image", ""),
                "openrouter.speed": cfg.get("tts.openrouter.speed", 1.0),
                "openrouter.sample_rate": cfg.get("tts.openrouter.sample_rate", 44100),
                "sapi.voice": cfg.get("tts.sapi.voice", ""),
                "piper.voice": cfg.get("tts.piper.voice", ""),
            },
            "wake": {
                "phrase": cfg.get("wake.vosk.phrase", ""),
                "aliases": cfg.get("wake.vosk.aliases", []),
                "model_path": cfg.get("wake.vosk.model_path", "models/vosk-model-small-ru-0.22"),
            },
            "voice": {
                "speak_replies": cfg.get("voice.speak_replies", True),
                "language": cfg.get("voice.language", ""),
                "speak_progress": cfg.get("voice.speak_progress", True),
                "progress_delay_s": cfg.get("voice.progress_delay_s", 5.0),
                "progress_interval_s": cfg.get("voice.progress_interval_s", 8.0),
            },
            "audio": {
                "input_device": cfg.get("audio.input_device", ""),
                "silence_ms": cfg.get("audio.silence_ms", 2000),
                "start_timeout_s": cfg.get("audio.start_timeout_s", 3),
                "clarify_timeout_s": cfg.get("audio.clarify_timeout_s", 10.0),
                "max_command_s": cfg.get("audio.max_command_s", 60),
                "rms_threshold": cfg.get("audio.rms_threshold", 0.02),
                "listening_mode": cfg.get("audio.listening_mode", "wake_word"),
                "continuous.model": cfg.get("audio.continuous.model", "small"),
                "continuous.filter_criterion": cfg.get("audio.continuous.filter_criterion", ""),
                "continuous.clarify_timeout_s": cfg.get("audio.continuous.clarify_timeout_s", 10.0),
            },
            "tools": {
                "screenshot.max_width": cfg.get("tools.screenshot.max_width", 1600),
                "screenshot.grid": cfg.get("tools.screenshot.grid", True),
                "screenshot.crosshair": cfg.get("tools.screenshot.crosshair", False),
                "screenshot.grid_step": cfg.get("tools.screenshot.grid_step", 0),
                "screenshot.label_font_px": cfg.get("tools.screenshot.label_font_px", 12),
                "browser.headless": cfg.get("tools.browser.headless", True),
                "imagemagick.magick_path": cfg.get("tools.imagemagick.magick_path", ""),
                "imagemagick.timeout_s": cfg.get("tools.imagemagick.timeout_s", 60),
                "ffmpeg.ffmpeg_path": cfg.get("tools.ffmpeg.ffmpeg_path", ""),
                "ffmpeg.ffprobe_path": cfg.get("tools.ffmpeg.ffprobe_path", ""),
                "ffmpeg.timeout_s": cfg.get("tools.ffmpeg.timeout_s", 300),
            },
            "images": {
                "enabled": cfg.get("images.enabled", False),
                "active": cfg.get("images.active", "zimage"),
                "output_dir": cfg.get("images.output_dir", "artifacts/images"),
                "max_pixels": cfg.get("images.max_pixels", 262144),
                "zimage.model_profile": cfg.get("images.zimage.model_profile", "q4_k_s"),
                "zimage.models_dir": cfg.get("images.zimage.models_dir", "models"),
                "zimage.backend": cfg.get("images.zimage.backend", "auto"),
                "zimage.server_port": cfg.get("images.zimage.server_port", 0),
                "zimage.server_start_timeout_s": cfg.get("images.zimage.server_start_timeout_s", 180),
                "zimage.generation_timeout_s": cfg.get("images.zimage.generation_timeout_s", 600),
                "zimage.sampling_method": cfg.get("images.zimage.sampling_method", "res_multistep"),
                "zimage.scheduler": cfg.get("images.zimage.scheduler", "simple"),
                "zimage.rng": cfg.get("images.zimage.rng", "cuda"),
                "zimage.sampler_rng": cfg.get("images.zimage.sampler_rng", "cuda"),
                "zimage.threads": cfg.get("images.zimage.threads", 0),
                "zimage.device": cfg.get("images.zimage.device", "auto"),
                "zimage.dtype": cfg.get("images.zimage.dtype", "auto"),
                "zimage.width": cfg.get("images.zimage.width", 512),
                "zimage.height": cfg.get("images.zimage.height", 512),
                "zimage.steps": cfg.get("images.zimage.steps", 9),
                "zimage.strength": cfg.get("images.zimage.strength", 0.6),
                "openrouter.model": cfg.get("images.openrouter.model", "recraft/recraft-v4.1-flash-v2"),
                "openrouter.base_url": cfg.get("images.openrouter.base_url", "https://openrouter.ai/api/v1"),
            },
            "skills": {
                "auto_learn": cfg.get("skills.auto_learn", True),
            },
            "memory": {
                "path": cfg.get("memory.path", ".mydive/memory.md"),
                "pages_dir": cfg.get("memory.pages_dir", ".mydive/memory_pages"),
                "skills_path": cfg.get("skills.path", ".mydive/skills.md"),
            },
            "companion": {
                "enabled": cfg.get("companion.enabled", True),
                "host": cfg.get("companion.host", "127.0.0.1"),
                "port": cfg.get("companion.port", 39400),
                "public_url": cfg.get("companion.public_url", ""),
                "tunnel": cfg.get("companion.tunnel", "cloudflare"),
                "cloudflared_path": cfg.get("companion.cloudflared_path", ""),
                "name": cfg.get("companion.name", ""),
                "path": cfg.get("companion.path", ".mydive/companion.json"),
                "max_events": cfg.get("companion.max_events", 150),
            },
            "automation": {
                "path": cfg.get("automation.path", ".mydive/automations.json"),
                "compact_at_ratio": cfg.get("automation.compact_at_ratio", 0.9),
            },
            "sync": {
                "active": cfg.get("sync.active", "local"),
                "on_startup": cfg.get("sync.on_startup", True),
                "on_change": cfg.get("sync.on_change", True),
                "interval_minutes": cfg.get("sync.interval_minutes", 10),
                "files": cfg.get("sync.files", ["memory", "skills"]),
                "folder.folder_path": cfg.get("sync.folder.folder_path", ""),
                "webdav.base_url": cfg.get("sync.webdav.base_url", ""),
                "webdav.remote_dir": cfg.get("sync.webdav.remote_dir", "MyDive"),
                "webdav.username": cfg.get("sync.webdav.username", ""),
                "webdav.password_env": cfg.get("sync.webdav.password_env", "SYNC_WEBDAV_PASSWORD"),
                "s3.endpoint": cfg.get("sync.s3.endpoint", ""),
                "s3.bucket": cfg.get("sync.s3.bucket", ""),
                "s3.prefix": cfg.get("sync.s3.prefix", "mydive"),
                "s3.region": cfg.get("sync.s3.region", "us-east-1"),
                "git.repo_url": cfg.get("sync.git.repo_url", ""),
                "git.branch": cfg.get("sync.git.branch", "main"),
                "git.remote_dir": cfg.get("sync.git.remote_dir", "mydive"),
            },
            "desktop": {
                "language": cfg.get("desktop.language", ""),
                "pause_hotkey": cfg.get("desktop.pause_hotkey", ""),
                "indicator_width": cfg.get("desktop.indicator_width", 240),
                "indicator_opacity": cfg.get("desktop.indicator_opacity", 0.85),
                "indicator_enabled": cfg.get("desktop.indicator_enabled", True),
                "indicator_auto_hide": cfg.get("desktop.indicator_auto_hide", True),
                "notifications": cfg.get("desktop.notifications", True),
            },
        }
        return json.dumps(data, ensure_ascii=False, indent=2)

    def _apply_changes(self, raw_changes: dict[str, Any], cfg: Config) -> list[str]:
        if not raw_changes:
            raise ValueError("no changes provided")
        nested: dict[str, Any] = {}
        messages: list[str] = []
        changed_paths: list[str] = []
        for raw_path, raw_value in raw_changes.items():
            path = self._resolve(str(raw_path), cfg)
            if path not in SPECS:
                allowed = ", ".join(sorted(SPECS))
                raise ValueError(f"unknown or read-only setting '{raw_path}'. Allowed paths: {allowed}")
            try:
                value = SPECS[path](raw_value)
            except ValueError as exc:
                raise ValueError(f"invalid value for {path}: {exc}") from exc
            node = nested
            parts = path.split(".")
            for part in parts[:-1]:
                node = node.setdefault(part, {})
            node[parts[-1]] = value
            changed_paths.append(path)
            shown = ", ".join(value) if isinstance(value, list) else repr(value)
            messages.append(f"{path} = {shown}")
        if (
            "wake.vosk.phrase" in changed_paths
            and "wake.vosk.aliases" not in changed_paths
        ):
            new_phrase = str(
                nested.get("wake", {}).get("vosk", {}).get("phrase", "") or ""
            ).strip()
            old_phrase = str(cfg.get("wake.vosk.phrase", "") or "").strip()
            old_aliases = cfg.get("wake.vosk.aliases", [])
            if isinstance(old_aliases, str):
                old_aliases = [part.strip() for part in old_aliases.split(",") if part.strip()]
            old_aliases = [
                str(alias).strip() for alias in (old_aliases or []) if str(alias).strip()
            ]
            if (
                new_phrase
                and old_phrase
                and new_phrase.lower() != old_phrase.lower()
                and old_aliases
            ):
                aliases: list[str] = []
                for alias in old_aliases:
                    target = new_phrase if alias.lower() == old_phrase.lower() else alias
                    if target.lower() not in [item.lower() for item in aliases]:
                        aliases.append(target)
                if new_phrase.lower() not in [item.lower() for item in aliases]:
                    aliases.insert(0, new_phrase)
                nested.setdefault("wake", {}).setdefault("vosk", {})["aliases"] = aliases
                changed_paths.append("wake.vosk.aliases")
                messages.append("wake.vosk.aliases = " + ", ".join(aliases))
        save_settings(self.config_path, nested)
        if self._on_changed is not None:
            try:
                self._on_changed(changed_paths)
            except Exception:  # noqa: BLE001 - saving already succeeded
                pass
        return messages

    def run(self, action: str, **kwargs: Any) -> ToolResult:
        action = str(action).lower()
        cfg = self._load_cfg()
        if action == "get":
            path = kwargs.get("path")
            if path:
                resolved = self._resolve(str(path), cfg)
                if resolved not in SPECS:
                    allowed = ", ".join(sorted(SPECS))
                    raise ValueError(f"unknown setting '{path}'. Allowed paths: {allowed}")
                value = cfg.get(resolved)
                return ToolResult(text=f"{resolved} = {value!r}")
            return ToolResult(text="Current MyDive settings:\n" + self._summary(cfg))
        if action == "set":
            changes: dict[str, Any] = {}
            if isinstance(kwargs.get("changes"), dict):
                changes.update(kwargs["changes"])
            if kwargs.get("path"):
                if "value" not in kwargs:
                    raise ValueError("'value' is required when 'path' is given")
                changes[str(kwargs["path"])] = kwargs["value"]
            messages = self._apply_changes(changes, cfg)
            return ToolResult(
                text="Settings updated: "
                + "; ".join(messages)
                + ". Changes will be applied right after this reply."
            )
        raise ValueError(f"Unsupported settings action: {action}")
