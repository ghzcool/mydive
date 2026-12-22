"""FFmpeg/ffprobe agent tool backed by the portable FFmpeg downloaded during setup."""

from __future__ import annotations

import shutil
import subprocess
import tempfile
import os
from pathlib import Path
from typing import Any, Callable

from ..media_resources import ensure_media_tools
from ..temp_paths import make_temp_dir
from .base import Tool, ToolResult

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def find_ffmpeg_executables(
    root: str | Path | None = None,
    explicit: str | Path | None = None,
    explicit_probe: str | Path | None = None,
) -> tuple[Path | None, Path | None]:
    """Find portable ffmpeg.exe and ffprobe.exe (explicit config, app data, dev repo, PATH)."""
    root_path = Path(root).expanduser() if root is not None else None
    raw = str(explicit or "").strip().strip('"')
    ffmpeg: Path | None = None
    if raw:
        candidate = Path(raw).expanduser()
        if not candidate.is_absolute() and root_path is not None:
            candidate = root_path / candidate
        if candidate.is_dir():
            candidate = candidate / "ffmpeg.exe"
        if candidate.is_file():
            ffmpeg = candidate
    candidates: list[Path] = []
    if root_path is not None:
        candidates.extend(
            [
                root_path / "ffmpeg" / "bin" / "ffmpeg.exe",
                root_path / "tools" / "ffmpeg" / "bin" / "ffmpeg.exe",
                root_path / "ffmpeg" / "ffmpeg.exe",
                root_path / "ffmpeg.exe",
            ]
        )
        try:
            candidates.extend(sorted((root_path / "ffmpeg").glob("*/bin/ffmpeg.exe")))
        except OSError:
            pass
    repo_root = Path(__file__).resolve().parents[3]
    candidates.extend(
        [
            repo_root / "ffmpeg" / "bin" / "ffmpeg.exe",
            repo_root / "tools" / "ffmpeg" / "bin" / "ffmpeg.exe",
            repo_root / "ffmpeg" / "ffmpeg.exe",
        ]
    )
    if ffmpeg is None:
        seen: set[str] = set()
        for candidate in candidates:
            key = str(candidate)
            if key in seen:
                continue
            seen.add(key)
            if candidate.is_file():
                ffmpeg = candidate
                break
    if ffmpeg is None:
        found = shutil.which("ffmpeg.exe") or shutil.which("ffmpeg")
        if found:
            ffmpeg = Path(found)
    probe: Path | None = None
    raw_probe = str(explicit_probe or "").strip().strip('"')
    if raw_probe:
        candidate = Path(raw_probe).expanduser()
        if not candidate.is_absolute() and root_path is not None:
            candidate = root_path / candidate
        if candidate.is_dir():
            candidate = candidate / "ffprobe.exe"
        if candidate.is_file():
            probe = candidate
    if probe is None and ffmpeg is not None:
        sibling = ffmpeg.with_name("ffprobe.exe")
        if sibling.is_file():
            probe = sibling
    if probe is None:
        found = shutil.which("ffprobe.exe") or shutil.which("ffprobe")
        if found:
            probe = Path(found)
    return ffmpeg, probe


class FFmpegTool(Tool):
    name = "ffmpeg"
    description = (
        "Process video/audio files with portable FFmpeg/ffprobe that MyDive's installer downloads "
        "directly from the official FFmpeg Windows build provider into the app data folder (no system "
        "installation required). Actions: info (ffprobe JSON metadata for input_path), convert (transcode "
        "or remux input_path -> output_path; optional video_codec default libx264, audio_codec default "
        "aac, crf default 23, preset default medium, width/height/geometry scale, fps, start_s, duration_s, "
        "no_audio, no_video; use codecs 'copy' to remux), extract_audio (input_path -> audio output; codec "
        "chosen from output extension or audio_codec, optional bitrate/sample_rate/channels/start_s/"
        "duration_s), extract_frame (single frame at time_s -> image output, optional width/height/"
        "geometry/format/quality), extract_frames (extract a frame series from input_path into output_dir "
        "with interval_s step seconds or fps, optional start_s/duration_s/end_s range and width/height/scale), "
        "gif (video -> animated GIF with start_s/duration_s/fps/width), "
        "trim (cut start_s..duration_s or end_s; optional copy=true for stream copy), concat (join "
        "input_paths into output_path via concat demuxer -c copy), batch (jobs=[{action,input_path,...}, ...] "
        "with optional output_dir to extract frames from several videos/segments or cut several clips in one call), "
        "run (raw FFmpeg args list; no shell), version. Paths can be absolute or relative to the MyDive root; "
        "output parent folders are created."
    )
    parameters = {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": [
                    "info",
                    "convert",
                    "extract_audio",
                    "extract_frame",
                    "extract_frames",
                    "gif",
                    "trim",
                    "concat",
                    "batch",
                    "run",
                    "version",
                ],
                "description": "FFmpeg operation (default 'run' with args).",
            },
            "input_path": {"type": "string", "description": "Input video/audio/image path."},
            "input_paths": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Multiple input files for action='concat'.",
            },
            "output_path": {"type": "string", "description": "Output file path (parent folders auto-created)."},
            "output_dir": {
                "type": "string",
                "description": "Output folder for extract_frames or batch jobs (default temp folder for frames; batch writes generated files here).",
            },
            "interval_s": {
                "type": "number",
                "description": "Seconds between extracted frames for extract_frames (e.g. 1 or 2; default 1).",
            },
            "jobs": {
                "type": "array",
                "description": "For action='batch': list of job objects; each has action plus its own arguments (extract_frames, trim, extract_audio, convert, gif, extract_frame, concat).",
                "items": {"type": "object"},
            },
            "stop_on_error": {"type": "boolean", "description": "For action='batch': stop on first failed job (default false)."},
            "args": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Raw arguments for action='run' (passed directly to ffmpeg.exe, no shell).",
            },
            "width": {"type": "integer", "description": "Target width in pixels (use -2/omitted for auto aspect)."},
            "height": {"type": "integer", "description": "Target height in pixels (use -2/omitted for auto aspect)."},
            "geometry": {
                "type": "string",
                "description": "Scale geometry for ffmpeg scale filter, e.g. '1280:720' or '1280:-2'.",
            },
            "start_s": {"type": "number", "description": "Start time in seconds (trim/extract/convert/gif)."},
            "duration_s": {"type": "number", "description": "Duration in seconds (trim/extract/convert/gif)."},
            "end_s": {"type": "number", "description": "End time in seconds for trim (alternative to duration_s)."},
            "time_s": {"type": "number", "description": "Timestamp in seconds for extract_frame (default 0)."},
            "fps": {"type": "number", "description": "Frame rate (convert/gif)."},
            "video_codec": {"type": "string", "description": "Video codec, e.g. libx264, libx265, libvpx-vp9, or copy."},
            "audio_codec": {"type": "string", "description": "Audio codec, e.g. aac, libmp3lame, libopus, pcm_s16le, or copy."},
            "crf": {"type": "number", "description": "Constant rate factor for quality-based video codecs (default 23)."},
            "preset": {"type": "string", "description": "Encoder speed/quality preset, e.g. ultrafast, medium, slow."},
            "bitrate": {"type": "string", "description": "Audio bitrate for extract_audio/convert, e.g. '192k'."},
            "sample_rate": {"type": "integer", "description": "Audio sample rate in Hz."},
            "channels": {"type": "integer", "description": "Audio channel count (1 mono, 2 stereo)."},
            "quality": {"type": "integer", "description": "Image quality for extract_frame (1-31 lower is better)."},
            "format": {"type": "string", "description": "Output format/extension, e.g. png, jpg, mp3, wav."},
            "no_audio": {"type": "boolean", "description": "Disable audio (-an)."},
            "no_video": {"type": "boolean", "description": "Disable video (-vn)."},
            "copy": {"type": "boolean", "description": "For trim: stream copy without re-encoding (default false)."},
        },
        "required": ["action"],
    }

    def __init__(self, options: dict[str, Any] | None = None):
        super().__init__(options)
        self.options = dict(options or {})
        self._cfg = self.options.get("_cfg")
        self._root = Path(str(self.options.get("_root", getattr(self._cfg, "root", ".")))).expanduser()
        explicit = str(self.options.get("_ffmpeg_path", "") or "")
        probe = str(self.options.get("_ffprobe_path", "") or "")
        if self._cfg is not None:
            if not explicit:
                explicit = str(self._cfg.get("tools.ffmpeg.ffmpeg_path", "") or "")
            if not probe:
                probe = str(self._cfg.get("tools.ffmpeg.ffprobe_path", "") or "")
        self._explicit_ffmpeg = explicit
        self._explicit_ffprobe = probe
        self._runner: Callable[[list[str], float], Any] | None = self.options.get("_runner")
        timeout = self.options.get("timeout_s")
        if timeout is None and self._cfg is not None:
            timeout = self._cfg.get("tools.ffmpeg.timeout_s", 300)
        self.timeout_s = float(timeout or 300)
        self._ffmpeg: Path | None = None
        self._ffprobe: Path | None = None
        self._concat_list: Path | None = None

    def _executables(self) -> tuple[Path, Path | None]:
        if self._ffmpeg is not None and self._ffmpeg.is_file():
            if self._ffprobe is None or self._ffprobe.is_file():
                return self._ffmpeg, self._ffprobe
        ffmpeg, probe = find_ffmpeg_executables(
            self._root, self._explicit_ffmpeg, self._explicit_ffprobe
        )
        if ffmpeg is None and self._cfg is not None:
            install_error = ""
            try:
                result = ensure_media_tools(self._root, tools=("ffmpeg",))
                errors = result.get("errors") or {}
                if errors:
                    install_error = "; ".join(f"{k}: {v}" for k, v in errors.items())
                ffmpeg, probe = find_ffmpeg_executables(
                    self._root, self._explicit_ffmpeg, self._explicit_ffprobe
                )
            except Exception as exc:  # noqa: BLE001
                install_error = f"{type(exc).__name__}: {exc}"
            if ffmpeg is None:
                raise RuntimeError(
                    "Portable FFmpeg (ffmpeg.exe) is not installed and automatic download failed"
                    + (f": {install_error}" if install_error else "")
                    + ". Check the network connection or set tools.ffmpeg.ffmpeg_path to ffmpeg.exe."
                )
        if ffmpeg is None:
            raise RuntimeError(
                "Portable FFmpeg (ffmpeg.exe) is not installed. The MyDive installer downloads it "
                "from the official FFmpeg Windows build provider during setup; reinstall resources or "
                "set tools.ffmpeg.ffmpeg_path to ffmpeg.exe."
            )
        self._ffmpeg = ffmpeg
        self._ffprobe = probe
        return ffmpeg, probe

    def _resolve(self, value: Any, *, label: str, must_exist: bool = False, make_parent: bool = False) -> Path:
        text = str(value or "").strip().strip('"')
        if not text:
            raise ValueError(f"{label} is required")
        path = Path(text).expanduser()
        if not path.is_absolute():
            path = self._root / path
        try:
            path = path.resolve()
        except OSError:
            pass
        if must_exist and not path.is_file():
            raise ValueError(f"{label} file not found: {path}")
        if make_parent:
            path.parent.mkdir(parents=True, exist_ok=True)
        return path

    @staticmethod
    def _format_path(path: Path, fmt: Any, default_suffix: str = "") -> Path:
        text = str(fmt or "").strip().lower().lstrip(".")
        if text:
            if text == "jpeg":
                text = "jpg"
            if path.suffix.lower().lstrip(".") != text:
                return path.with_suffix("." + text)
            return path
        if not path.suffix and default_suffix:
            return path.with_suffix(default_suffix)
        return path

    @staticmethod
    def _number(kwargs: dict[str, Any], *names: str) -> float | None:
        for name in names:
            value = kwargs.get(name)
            if value not in (None, ""):
                try:
                    return float(value)
                except (TypeError, ValueError) as exc:
                    raise ValueError(f"{name} must be a number") from exc
        return None

    def _scale_filter(self, kwargs: dict[str, Any]) -> str:
        geometry = str(kwargs.get("geometry", "") or "").strip()
        if geometry:
            if geometry.startswith("scale="):
                return geometry
            return f"scale={geometry}"
        width = kwargs.get("width")
        height = kwargs.get("height")
        if width in (None, "") and height in (None, ""):
            return ""
        w = "-2" if width in (None, "") else str(int(width))
        h = "-2" if height in (None, "") else str(int(height))
        return f"scale={w}:{h}"

    def _run_command(self, cmd: list[str]) -> Any:
        if callable(self._runner):
            return self._runner(cmd, self.timeout_s)
        try:
            return subprocess.run(
                cmd,
                cwd=str(self._root) if self._root.is_dir() else None,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=self.timeout_s,
                creationflags=_CREATE_NO_WINDOW,
            )
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError(f"FFmpeg timed out after {self.timeout_s:.0f}s") from exc
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError(f"Failed to run FFmpeg: {type(exc).__name__}: {exc}") from exc

    @staticmethod
    def _error_result(result: Any) -> ToolResult | None:
        code = int(getattr(result, "returncode", 0) or 0)
        if code == 0:
            return None
        stdout = str(getattr(result, "stdout", "") or "").strip()
        stderr = str(getattr(result, "stderr", "") or "").strip()
        detail = stderr[-2500:] if stderr else (stdout or f"exit code {code}")
        return ToolResult(text=f"FFmpeg failed (exit {code}): {detail}", is_error=True)

    def _transcode_options(self, kwargs: dict[str, Any], *, default_video_codec: str | None = "libx264") -> list[str]:
        opts: list[str] = []
        scale = self._scale_filter(kwargs)
        if scale:
            opts += ["-vf", scale]
        fps = self._number(kwargs, "fps")
        if fps is not None and fps > 0:
            opts += ["-r", str(int(fps) if fps == int(fps) else fps)]
        no_audio = bool(kwargs.get("no_audio", False))
        no_video = bool(kwargs.get("no_video", False))
        if no_audio:
            opts.append("-an")
        if no_video:
            opts.append("-vn")
        video_codec = str(kwargs.get("video_codec", "") or default_video_codec or "").strip()
        if not no_video and video_codec:
            opts += ["-c:v", video_codec]
            if video_codec != "copy":
                crf = self._number(kwargs, "crf")
                if crf is None and video_codec in {"libx264", "libx265", "libvpx-vp9"}:
                    crf = 23.0
                if crf is not None:
                    opts += ["-crf", str(int(crf) if crf == int(crf) else crf)]
                preset = str(kwargs.get("preset", "") or "").strip()
                if preset:
                    opts += ["-preset", preset]
        audio_codec = str(kwargs.get("audio_codec", "") or "").strip()
        if not no_audio and not audio_codec and (default_video_codec is not None):
            audio_codec = "aac"
        if not no_audio and audio_codec:
            opts += ["-c:a", audio_codec]
        bitrate = str(kwargs.get("bitrate", "") or "").strip()
        if bitrate and not no_audio and audio_codec != "copy":
            opts += ["-b:a", bitrate]
        return opts

    @staticmethod
    def _audio_codec_for_suffix(suffix: str) -> str:
        ext = suffix.lower().lstrip(".")
        return {
            "mp3": "libmp3lame",
            "wav": "pcm_s16le",
            "m4a": "aac",
            "aac": "aac",
            "ogg": "libvorbis",
            "opus": "libopus",
            "flac": "flac",
        }.get(ext, "copy")

    def _build_command(self, action: str, kwargs: dict[str, Any]) -> tuple[list[str], Path | None, bool, str]:
        ffmpeg, ffprobe = self._executables()
        ff = str(ffmpeg)
        if action in {"info", "probe", "identify"}:
            if ffprobe is None:
                raise RuntimeError(
                    "ffprobe.exe was not found next to ffmpeg.exe; reinstall FFmpeg or set tools.ffmpeg.ffprobe_path."
                )
            inp = self._resolve(kwargs.get("input_path"), label="input_path", must_exist=True)
            cmd = [
                str(ffprobe),
                "-v",
                "error",
                "-print_format",
                "json",
                "-show_format",
                "-show_streams",
                str(inp),
            ]
            return cmd, None, False, "ffprobe"
        if action in {"version", "-version"}:
            return [ff, "-version"], None, False, "ffmpeg"
        if action in {"run", "raw"}:
            raw_args = kwargs.get("args")
            if raw_args is None:
                raw_args = kwargs.get("arguments")
            if isinstance(raw_args, str):
                raise ValueError("args must be a list of strings for action='run'")
            if not isinstance(raw_args, list) or not raw_args:
                raise ValueError("args (non-empty list of strings) is required for action='run'")
            return [ff, "-hide_banner", *[str(a) for a in raw_args]], None, False, "ffmpeg"

        base = [ff, "-hide_banner", "-y", "-nostdin"]

        if action == "convert":
            inp = self._resolve(kwargs.get("input_path"), label="input_path", must_exist=True)
            out = self._resolve(kwargs.get("output_path"), label="output_path", make_parent=True)
            out = self._format_path(out, kwargs.get("format"))
            cmd = [*base]
            start = self._number(kwargs, "start_s", "start")
            if start is not None and start > 0:
                cmd += ["-ss", str(start)]
            cmd += ["-i", str(inp)]
            duration = self._number(kwargs, "duration_s", "duration")
            if duration is not None and duration > 0:
                cmd += ["-t", str(duration)]
            cmd += self._transcode_options(kwargs)
            cmd.append(str(out))
            return cmd, out, True, "ffmpeg"

        if action == "extract_audio":
            inp = self._resolve(kwargs.get("input_path"), label="input_path", must_exist=True)
            out = self._resolve(kwargs.get("output_path"), label="output_path", make_parent=True)
            out = self._format_path(out, kwargs.get("format"), default_suffix=".mp3")
            codec = str(kwargs.get("audio_codec", "") or "").strip()
            if not codec:
                codec = self._audio_codec_for_suffix(out.suffix)
            cmd = [*base]
            start = self._number(kwargs, "start_s", "start")
            if start is not None and start > 0:
                cmd += ["-ss", str(start)]
            cmd += ["-i", str(inp)]
            duration = self._number(kwargs, "duration_s", "duration")
            if duration is not None and duration > 0:
                cmd += ["-t", str(duration)]
            cmd += ["-vn", "-c:a", codec]
            bitrate = str(kwargs.get("bitrate", "") or "").strip()
            if bitrate and codec != "copy":
                cmd += ["-b:a", bitrate]
            sample_rate = kwargs.get("sample_rate")
            if sample_rate not in (None, ""):
                cmd += ["-ar", str(int(sample_rate))]
            channels = kwargs.get("channels")
            if channels not in (None, ""):
                cmd += ["-ac", str(int(channels))]
            quality = kwargs.get("quality")
            if quality not in (None, "") and codec in {"libmp3lame", "aac", "libvorbis"}:
                # VBR quality 0-9 (lower is better)
                cmd += ["-q:a", str(max(0, min(9, int(quality))))]
            cmd.append(str(out))
            return cmd, out, True, "ffmpeg"

        if action in {"extract_frame", "frame", "thumbnail"}:
            inp = self._resolve(kwargs.get("input_path"), label="input_path", must_exist=True)
            out = self._resolve(kwargs.get("output_path"), label="output_path", make_parent=True)
            out = self._format_path(out, kwargs.get("format"), default_suffix=".png")
            ts = self._number(kwargs, "time_s", "time")
            if ts is None or ts < 0:
                ts = 0.0
            cmd = [*base, "-ss", str(ts), "-i", str(inp), "-frames:v", "1"]
            scale = self._scale_filter(kwargs)
            if scale:
                cmd += ["-vf", scale]
            quality = kwargs.get("quality")
            if quality not in (None, "") and out.suffix.lower() in {".jpg", ".jpeg"}:
                cmd += ["-q:v", str(max(1, min(31, int(quality))))]
            cmd.append(str(out))
            return cmd, out, True, "ffmpeg"

        if action in {"extract_frames", "frames", "frame_series"}:
            inp = self._resolve(kwargs.get("input_path"), label="input_path", must_exist=True)
            raw_dir = str(kwargs.get("output_dir") or "").strip().strip('"')
            if raw_dir:
                out_dir = self._resolve(raw_dir, label="output_dir")
            else:
                out_dir = make_temp_dir(prefix="ffmpeg-frames-")
            out_dir.mkdir(parents=True, exist_ok=True)
            interval = self._number(kwargs, "interval_s", "step_s", "step")
            fps_val = self._number(kwargs, "fps")
            if interval is not None:
                if interval <= 0:
                    raise ValueError("interval_s must be > 0")
                rate = 1.0 / interval
            elif fps_val is not None:
                if fps_val <= 0:
                    raise ValueError("fps must be > 0")
                rate = fps_val
            else:
                rate = 1.0
            rate_text = str(int(rate) if rate == int(rate) else round(rate, 6))
            fmt = str(kwargs.get("format") or "jpg").strip().lower().lstrip(".")
            if fmt == "jpeg":
                fmt = "jpg"
            if fmt not in {"jpg", "png", "webp", "bmp"}:
                raise ValueError("format for extract_frames must be jpg, png, webp or bmp")
            filename_pattern = str(kwargs.get("filename_pattern") or "").strip() or f"frame-%04d.{fmt}"
            if "%" not in filename_pattern:
                base_name, ext = os.path.splitext(filename_pattern)
                if not ext:
                    ext = f".{fmt}"
                filename_pattern = f"{base_name}-%04d{ext}"
            pattern_path = out_dir / filename_pattern
            vf = f"fps={rate_text}"
            scale = self._scale_filter(kwargs)
            if scale:
                vf += "," + scale
            cmd = [*base]
            start = self._number(kwargs, "start_s", "start")
            if start is not None and start > 0:
                cmd += ["-ss", str(start)]
            cmd += ["-i", str(inp)]
            duration = self._number(kwargs, "duration_s", "duration")
            end = self._number(kwargs, "end_s", "end")
            if duration is None and end is not None and start is not None:
                duration = end - start
            if duration is not None and duration > 0:
                cmd += ["-t", str(duration)]
            cmd += ["-vf", vf]
            quality = kwargs.get("quality")
            if quality not in (None, "") and fmt == "jpg":
                cmd += ["-q:v", str(max(1, min(31, int(quality))))]
            cmd.append(str(pattern_path))
            return cmd, out_dir, False, "ffmpeg-frames"

        if action == "gif":
            inp = self._resolve(kwargs.get("input_path"), label="input_path", must_exist=True)
            out = self._resolve(kwargs.get("output_path"), label="output_path", make_parent=True)
            out = self._format_path(out, kwargs.get("format") or "gif", default_suffix=".gif")
            start = self._number(kwargs, "start_s", "start")
            duration = self._number(kwargs, "duration_s", "duration")
            fps_val = self._number(kwargs, "fps")
            fps = max(1.0, fps_val if fps_val is not None else 12.0)
            width = kwargs.get("width")
            width_px = max(16, int(width)) if width not in (None, "") else 480
            fps_text = str(int(fps) if fps == int(fps) else fps)
            cmd = [*base]
            if start is not None and start > 0:
                cmd += ["-ss", str(start)]
            cmd += ["-i", str(inp)]
            if duration is not None and duration > 0:
                cmd += ["-t", str(duration)]
            vf = (
                f"fps={fps_text},scale={width_px}:-1:flags=lanczos,"
                "split[s0][s1];[s0]palettegen[p];[s1][p]paletteuse"
            )
            cmd += ["-vf", vf, "-loop", "0", str(out)]
            return cmd, out, True, "ffmpeg"

        if action == "trim":
            inp = self._resolve(kwargs.get("input_path"), label="input_path", must_exist=True)
            out = self._resolve(kwargs.get("output_path"), label="output_path", make_parent=True)
            out = self._format_path(out, kwargs.get("format"))
            start = self._number(kwargs, "start_s", "start")
            if start is None:
                start = 0.0
            if start < 0:
                raise ValueError("start_s must be >= 0")
            duration = self._number(kwargs, "duration_s", "duration")
            end = self._number(kwargs, "end_s", "end")
            if duration is None and end is not None:
                duration = end - start
            if duration is None or duration <= 0:
                raise ValueError("duration_s > 0 or end_s > start_s is required for trim")
            cmd = [*base]
            if start > 0:
                cmd += ["-ss", str(start)]
            cmd += ["-i", str(inp), "-t", str(duration)]
            if bool(kwargs.get("copy", False)):
                cmd += ["-c", "copy"]
            else:
                cmd += self._transcode_options(kwargs)
            cmd.append(str(out))
            return cmd, out, True, "ffmpeg"

        if action == "concat":
            raw_inputs = kwargs.get("input_paths")
            inputs: list[Path] = []
            if isinstance(raw_inputs, list):
                for item in raw_inputs:
                    inputs.append(self._resolve(item, label="input_paths", must_exist=True))
            if len(inputs) < 2:
                raise ValueError("input_paths with at least two files is required for concat")
            out = self._resolve(kwargs.get("output_path"), label="output_path", make_parent=True)
            out = self._format_path(out, kwargs.get("format"))
            list_path = self._concat_list_path(inputs)
            cmd = [
                *base,
                "-f",
                "concat",
                "-safe",
                "0",
                "-i",
                str(list_path),
                "-c",
                "copy",
                str(out),
            ]
            return cmd, out, True, "ffmpeg"

        raise ValueError(f"Unsupported ffmpeg action: {action}")

    def _concat_list_path(self, inputs: list[Path]) -> Path:
        fd, name = tempfile.mkstemp(prefix="mydive-ffmpeg-concat-", suffix=".txt")
        path = Path(name)
        with open(fd, "w", encoding="utf-8", newline="\n") as fh:
            for item in inputs:
                escaped = str(item).replace("'", "'\\''")
                fh.write(f"file '{escaped}'\n")
        self._concat_list = path
        return path

    def _run_batch(self, kwargs: dict[str, Any]) -> ToolResult:
        jobs = kwargs.get("jobs")
        if jobs is None:
            jobs = kwargs.get("operations", kwargs.get("items"))
        if not isinstance(jobs, list) or not jobs:
            raise ValueError("jobs (non-empty list) is required for action='batch'")
        if len(jobs) > 100:
            raise ValueError("too many ffmpeg batch jobs (max 100)")
        raw_out = str(kwargs.get("output_dir") or "").strip().strip('"')
        base_out_dir: Path | None = None
        if raw_out:
            base_out_dir = self._resolve(raw_out, label="output_dir")
            base_out_dir.mkdir(parents=True, exist_ok=True)
        stop_on_error = bool(kwargs.get("stop_on_error", False))
        suffix_map = {
            "trim": ".mp4",
            "convert": ".mp4",
            "extract_audio": ".mp3",
            "extract_frame": ".jpg",
            "gif": ".gif",
            "concat": ".mp4",
        }
        aliases = {
            "probe": "info",
            "identify": "info",
            "metadata": "info",
            "transcode": "convert",
            "remux": "convert",
            "audio": "extract_audio",
            "frame": "extract_frame",
            "thumbnail": "extract_frame",
            "frames": "extract_frames",
            "frame_series": "extract_frames",
            "cut": "trim",
            "clip": "trim",
            "raw": "run",
            "command": "run",
        }
        blocks: list[str] = []
        errors = 0
        for index, raw_job in enumerate(jobs, start=1):
            if not isinstance(raw_job, dict):
                errors += 1
                blocks.append(f"[{index}] Error: job must be an object")
                if stop_on_error:
                    break
                continue
            job = dict(raw_job)
            raw_action = str(job.pop("action", "") or "").strip().lower()
            job_action = aliases.get(raw_action, raw_action)
            if not job_action or job_action in {"batch", "batch_run"}:
                errors += 1
                blocks.append(f"[{index}] Error: job action is required")
                if stop_on_error:
                    break
                continue
            if job_action == "extract_frames":
                if not str(job.get("output_dir") or "").strip():
                    if base_out_dir is not None:
                        job["output_dir"] = str(base_out_dir / f"frames-{index:02d}")
            elif job_action in suffix_map and not str(job.get("output_path") or "").strip():
                out_dir = base_out_dir or make_temp_dir(prefix="ffmpeg-batch-")
                stem = Path(str(job.get("input_path") or job.get("input_paths") or f"output-{index}")).stem or f"output-{index}"
                suffix = suffix_map[job_action]
                fmt = str(job.get("format") or "").strip().lower().lstrip(".")
                if fmt:
                    suffix = "." + ("jpg" if fmt == "jpeg" else fmt)
                job["output_path"] = str(out_dir / f"{stem}-{index:02d}{suffix}")
            try:
                result = self.run(action=job_action, **job)
                if result.is_error:
                    errors += 1
                blocks.append(f"[{index}] {job_action}\\n{result.text}")
                if result.is_error and stop_on_error:
                    break
            except Exception as exc:  # noqa: BLE001
                errors += 1
                blocks.append(f"[{index}] {job_action}\\nError: {type(exc).__name__}: {exc}")
                if stop_on_error:
                    break
        header = f"FFmpeg batch: {len(jobs)} job(s), errors={errors}."
        if base_out_dir is not None:
            header += f" Output dir: {base_out_dir}"
        return ToolResult(
            text=header + "\\n---\\n" + "\\n\\n---\\n\\n".join(blocks),
            is_error=bool(errors and not any("completed" in block for block in blocks)),
        )

    def run(self, action: str = "run", **kwargs: Any) -> ToolResult:
        op = str(action or "run").strip().lower()
        if op in {"batch", "batch_run"}:
            return self._run_batch(kwargs)
        if op in {"probe", "identify", "metadata"}:
            op = "info"
        elif op in {"transcode", "remux"}:
            op = "convert"
        elif op in {"audio"}:
            op = "extract_audio"
        elif op in {"frame", "thumbnail"}:
            op = "extract_frame"
        elif op in {"frames", "frame_series"}:
            op = "extract_frames"
        elif op in {"cut", "clip"}:
            op = "trim"
        elif op in {"raw", "command"}:
            op = "run"
        try:
            cmd, output_path, expect_output, _kind = self._build_command(op, kwargs)
            result = self._run_command(cmd)
        finally:
            if self._concat_list is not None:
                try:
                    self._concat_list.unlink(missing_ok=True)
                except OSError:
                    pass
                self._concat_list = None
        error = self._error_result(result)
        if error is not None:
            return error
        stdout = str(getattr(result, "stdout", "") or "").strip()
        stderr = str(getattr(result, "stderr", "") or "").strip()
        if op == "extract_frames":
            out_dir = output_path
            files: list[Path] = []
            if out_dir is not None and out_dir.is_dir():
                files = sorted(
                    p for p in out_dir.iterdir() if p.is_file() and p.suffix.lower() in {".jpg", ".jpeg", ".png", ".webp", ".bmp"}
                )
            if not files:
                return ToolResult(
                    text=f"FFmpeg extract_frames reported success but created no frames in {out_dir}."
                    + (f"\\n{stderr[-1500:]}" if stderr else ""),
                    is_error=True,
                )
            lines = [
                "FFmpeg extract_frames completed.",
                f"Output dir: {out_dir}",
                f"Frames: {len(files)}",
            ]
            lines.extend(f"- {path}" for path in files)
            return ToolResult(text="\\n".join(lines))
        if expect_output:
            if output_path is not None and not output_path.is_file():
                return ToolResult(
                    text=(
                        f"FFmpeg reported success but did not create the output file: {output_path}"
                        + (f"\n{stderr[-1500:]}" if stderr else "")
                    ),
                    is_error=True,
                )
            lines = [f"FFmpeg {op} completed.", f"Saved: {output_path}"]
            if stdout:
                lines.append(stdout[:1500])
            return ToolResult(text="\n".join(lines))
        text = stdout or stderr or f"FFmpeg {op} completed."
        return ToolResult(text=text[:12000])
