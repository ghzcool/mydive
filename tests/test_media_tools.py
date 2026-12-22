"""Tests for portable ImageMagick and FFmpeg tools (mocked binaries/commands)."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from mydive.config import Config
from mydive.tools.ffmpeg import FFmpegTool, find_ffmpeg_executables
from mydive.tools.imagemagick import ImageMagickTool, find_magick_executable


def _fake_magick_root(tmp_path: Path) -> Path:
    root = tmp_path
    (root / "imagemagick").mkdir(parents=True, exist_ok=True)
    (root / "imagemagick" / "magick.exe").write_bytes(b"MZ")
    return root


class _FakeImageMagickRunner:
    def __init__(self):
        self.cmds: list[list[str]] = []

    def __call__(self, cmd: list[str], timeout: float):
        self.cmds.append(list(cmd))
        stdout = ""
        if len(cmd) > 1 and cmd[1] == "identify":
            stdout = "input.png: PNG 100x80 sRGB 8-bit\\n"
        elif "-version" in cmd:
            stdout = "Version: ImageMagick 7.1.2-38"
        if cmd[0].lower().endswith("magick.exe") and cmd[1] not in {"identify", "-version"}:
            out = Path(cmd[-1])
            if out.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp"} and not out.exists():
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_bytes(b"fake-image")
        return SimpleNamespace(returncode=0, stdout=stdout, stderr="")


def test_imagemagick_actions_build_commands_and_outputs(tmp_path: Path):
    root = _fake_magick_root(tmp_path)
    for name in ("input.png", "overlay.png", "a.png", "b.png"):
        (root / name).write_bytes(b"input")
    runner = _FakeImageMagickRunner()
    tool = ImageMagickTool({"_root": str(root), "_runner": runner})
    assert find_magick_executable(root) == root / "imagemagick" / "magick.exe"

    info = tool.run(action="info", input_path="input.png")
    assert not info.is_error and "PNG 100x80" in info.text
    assert runner.cmds[-1][1] == "identify"

    version = tool.run(action="version")
    assert not version.is_error and "ImageMagick 7.1.2-38" in version.text

    resized = tool.run(
        action="resize",
        input_path="input.png",
        output_path="out/resized.png",
        width=400,
        height=300,
        quality=85,
        strip=True,
    )
    assert not resized.is_error
    cmd = runner.cmds[-1]
    assert "-resize" in cmd and cmd[cmd.index("-resize") + 1] == "400x300"
    assert "-quality" in cmd and "-strip" in cmd
    out = root / "out" / "resized.png"
    assert out.is_file()

    converted = tool.run(
        action="convert",
        input_path="input.png",
        output_path="out/converted.png",
        format="jpg",
        geometry="640x480>",
        background="#ffffff",
    )
    assert not converted.is_error
    cmd = runner.cmds[-1]
    assert cmd[cmd.index("-resize") + 1] == "640x480>"
    assert "-alpha" in cmd and cmd[-1].endswith("converted.jpg")
    assert (root / "out" / "converted.jpg").is_file()

    cropped = tool.run(action="crop", input_path="input.png", output_path="out/crop.png", width=120, height=80, x=5, y=7)
    assert not cropped.is_error
    cmd = runner.cmds[-1]
    assert cmd[cmd.index("-crop") + 1] == "120x80+5+7" and "+repage" in cmd

    rotated = tool.run(action="rotate", input_path="input.png", output_path="out/rot.png", angle=90, background="black")
    assert not rotated.is_error
    cmd = runner.cmds[-1]
    assert cmd[cmd.index("-rotate") + 1] == "90.0" and cmd[cmd.index("-background") + 1] == "black"

    flipped = tool.run(action="flip", input_path="input.png", output_path="out/flip.png", axis="vertical")
    assert not flipped.is_error and "-flip" in runner.cmds[-1]

    annotated = tool.run(
        action="annotate",
        input_path="input.png",
        output_path="out/text.png",
        text="Привет, мир!",
        x=12,
        y=20,
        gravity="southwest",
        font_size=30,
        color="#ffcc00",
        background="#000000",
    )
    assert not annotated.is_error
    cmd = runner.cmds[-1]
    assert cmd[cmd.index("-gravity") + 1] == "SouthWest"
    assert cmd[cmd.index("-pointsize") + 1] == "30"
    assert cmd[cmd.index("-fill") + 1] == "#ffcc00"
    assert cmd[cmd.index("-undercolor") + 1] == "#000000"
    assert cmd[cmd.index("-annotate") + 1] == "+12+20"
    assert "Привет, мир!" in cmd

    composite = tool.run(
        action="composite",
        input_path="input.png",
        overlay_path="overlay.png",
        output_path="out/comp.png",
        x=10,
        y=15,
        geometry="120x120",
    )
    assert not composite.is_error
    cmd = runner.cmds[-1]
    assert "(" in cmd and ")" in cmd and "-composite" in cmd
    assert cmd[cmd.index("-resize") + 1] == "120x120"
    assert cmd[cmd.index("-geometry") + 1] == "+10+15"

    montage = tool.run(
        action="montage",
        input_paths=["a.png", "b.png"],
        output_path="out/grid.jpg",
        tile="2x1",
        geometry="200x200+4+4",
        background="#11161f",
    )
    assert not montage.is_error
    cmd = runner.cmds[-1]
    assert cmd[1] == "montage" and cmd[cmd.index("-tile") + 1] == "2x1"
    assert cmd[cmd.index("-geometry") + 1] == "200x200+4+4"

    raw = tool.run(action="run", args=["input.png", "-negate", "out/neg.png"])
    assert not raw.is_error
    assert runner.cmds[-1][1:] == ["input.png", "-negate", "out/neg.png"]


def test_imagemagick_errors_and_registry(tmp_path: Path, monkeypatch):
    root = _fake_magick_root(tmp_path)
    (root / "input.png").write_bytes(b"x")
    failing = ImageMagickTool(
        {
            "_root": str(root),
            "_runner": lambda cmd, timeout: SimpleNamespace(returncode=1, stdout="", stderr="boom"),
        }
    )
    result = failing.run(action="resize", input_path="input.png", output_path="out.png", width=10, height=10)
    assert result.is_error and "boom" in result.text

    monkeypatch.setattr("mydive.tools.imagemagick.find_magick_executable", lambda *a, **k: None)
    missing = ImageMagickTool({"_root": str(tmp_path), "_magick_path": str(tmp_path / "nope.exe")})
    with pytest.raises(RuntimeError, match="ImageMagick"):
        missing.run(action="version")

    from mydive.tools import build_default_registry

    cfg = Config(
        {
            "images": {"enabled": True},
            "tools": {
                "disabled": [
                    "browser",
                    "opencode",
                    "shell",
                    "screenshot",
                    "screenshot_area",
                    "mouse",
                    "keyboard",
                    "windows",
                    "system",
                    "input_queue",
                    "automations",
                ]
            },
        },
        tmp_path,
    )
    registry = build_default_registry(cfg)
    assert registry.get("imagemagick") is not None
    assert registry.get("ffmpeg") is not None


def test_imagemagick_and_ffmpeg_auto_install_when_missing_with_config(tmp_path, monkeypatch):
    root = tmp_path / "data"
    root.mkdir()
    cfg = Config({}, root)
    ensure_calls: list[tuple[str, tuple[str, ...]]] = []

    def fake_ensure_im(root_arg, tools=("imagemagick", "ffmpeg")):
        ensure_calls.append(("imagemagick", tuple(tools)))
        (Path(root_arg) / "imagemagick").mkdir(parents=True, exist_ok=True)
        (Path(root_arg) / "imagemagick" / "magick.exe").write_bytes(b"MZ")
        return {"installed": ["imagemagick"], "skipped": [], "errors": {}}

    monkeypatch.setattr("mydive.tools.imagemagick.ensure_media_tools", fake_ensure_im)
    magick_runner = _FakeImageMagickRunner()
    tool = ImageMagickTool({"_root": str(root), "_cfg": cfg, "_runner": magick_runner})
    result = tool.run(action="version")
    assert not result.is_error and "ImageMagick 7.1.2-38" in result.text
    assert ensure_calls == [("imagemagick", ("imagemagick",))]

    def fake_magick_fail(*args, **kwargs):
        return {"installed": [], "skipped": [], "errors": {"imagemagick": "download failed"}}

    monkeypatch.setattr("mydive.tools.imagemagick.ensure_media_tools", fake_magick_fail)
    missing_tool = ImageMagickTool({"_root": str(tmp_path / "other"), "_cfg": Config({}, tmp_path / "other")})
    with pytest.raises(RuntimeError, match="automatic download failed.*download failed"):
        missing_tool.run(action="version")

    def fake_ensure_ff(root_arg, tools=("imagemagick", "ffmpeg")):
        ensure_calls.append(("ffmpeg", tuple(tools)))
        bin_dir = Path(root_arg) / "ffmpeg" / "bin"
        bin_dir.mkdir(parents=True, exist_ok=True)
        (bin_dir / "ffmpeg.exe").write_bytes(b"MZ")
        (bin_dir / "ffprobe.exe").write_bytes(b"MZ")
        return {"installed": ["ffmpeg"], "skipped": [], "errors": {}}

    monkeypatch.setattr("mydive.tools.ffmpeg.ensure_media_tools", fake_ensure_ff)

    def fake_find_ffmpeg(root_arg, explicit=None, explicit_probe=None):
        exe = Path(root_arg) / "ffmpeg" / "bin" / "ffmpeg.exe"
        if exe.is_file():
            return exe, exe.with_name("ffprobe.exe")
        return None, None

    monkeypatch.setattr("mydive.tools.ffmpeg.find_ffmpeg_executables", fake_find_ffmpeg)
    ff_calls: list[list[str]] = []

    def ff_runner(cmd, timeout):
        ff_calls.append(list(cmd))
        return SimpleNamespace(returncode=0, stdout="ffmpeg version n8.1", stderr="")

    ff_tool = FFmpegTool({"_root": str(root), "_cfg": cfg, "_runner": ff_runner})
    ff_result = ff_tool.run(action="version")
    assert not ff_result.is_error and "ffmpeg version n8.1" in ff_result.text
    assert ensure_calls[-1] == ("ffmpeg", ("ffmpeg",))
    assert ff_calls[-1][0].lower().endswith("ffmpeg.exe")


def _fake_ffmpeg_root(tmp_path: Path) -> Path:
    root = tmp_path
    bin_dir = root / "ffmpeg" / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    (bin_dir / "ffmpeg.exe").write_bytes(b"MZ")
    (bin_dir / "ffprobe.exe").write_bytes(b"MZ")
    return root


class _FakeFFmpegRunner:
    def __init__(self):
        self.cmds: list[list[str]] = []
        self.concat_content = ""

    def __call__(self, cmd: list[str], timeout: float):
        self.cmds.append(list(cmd))
        exe = Path(cmd[0]).name.lower()
        stdout = ""
        if exe == "ffprobe.exe":
            stdout = '{"streams":[{"codec_type":"video","width":640,"height":480}],"format":{"duration":"2.0"}}'
        elif "-version" in cmd:
            stdout = "ffmpeg version n8.1"
        elif "-f" in cmd and "concat" in cmd:
            list_path = Path(cmd[cmd.index("-i") + 1])
            self.concat_content = list_path.read_text(encoding="utf-8")
        if exe == "ffmpeg.exe" and "-version" not in cmd and not (cmd[-1] == "-"):
            out = Path(cmd[-1])
            if out.suffix:
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_bytes(b"fake-media")
        return SimpleNamespace(returncode=0, stdout=stdout, stderr="")


def test_ffmpeg_actions_build_commands_and_outputs(tmp_path: Path):
    root = _fake_ffmpeg_root(tmp_path)
    for name in ("in.mp4", "in2.mp4", "audio.wav"):
        (root / name).write_bytes(b"media")
    runner = _FakeFFmpegRunner()
    tool = FFmpegTool({"_root": str(root), "_runner": runner})
    ffmpeg, ffprobe = find_ffmpeg_executables(root)
    assert ffmpeg == root / "ffmpeg" / "bin" / "ffmpeg.exe"
    assert ffprobe == root / "ffmpeg" / "bin" / "ffprobe.exe"

    info = tool.run(action="info", input_path="in.mp4")
    assert not info.is_error and '"width":640' in info.text
    assert runner.cmds[-1][0].endswith("ffprobe.exe")

    version = tool.run(action="version")
    assert not version.is_error and "n8.1" in version.text

    converted = tool.run(
        action="convert",
        input_path="in.mp4",
        output_path="out/converted.webm",
        width=1280,
        height=720,
        video_codec="libvpx-vp9",
        audio_codec="libopus",
        crf=30,
        preset="fast",
        fps=24,
        start_s=1.5,
        duration_s=4,
    )
    assert not converted.is_error
    cmd = runner.cmds[-1]
    assert "-ss" in cmd and cmd[cmd.index("-ss") + 1] == "1.5"
    assert cmd[cmd.index("-i") + 1] == str((root / "in.mp4").resolve())
    assert cmd[cmd.index("-t") + 1] == "4.0"
    assert cmd[cmd.index("-vf") + 1] == "scale=1280:720"
    assert cmd[cmd.index("-c:v") + 1] == "libvpx-vp9"
    assert cmd[cmd.index("-c:a") + 1] == "libopus"
    assert cmd[cmd.index("-crf") + 1] == "30"
    assert cmd[cmd.index("-preset") + 1] == "fast"
    assert cmd[cmd.index("-r") + 1] == "24"
    assert (root / "out" / "converted.webm").is_file()

    audio = tool.run(
        action="extract_audio",
        input_path="in.mp4",
        output_path="out/sound.mp3",
        bitrate="192k",
        sample_rate=44100,
        channels=2,
        start_s=0.5,
        duration_s=3,
    )
    assert not audio.is_error
    cmd = runner.cmds[-1]
    assert cmd[cmd.index("-c:a") + 1] == "libmp3lame"
    assert "-vn" in cmd and cmd[cmd.index("-b:a") + 1] == "192k"
    assert cmd[cmd.index("-ar") + 1] == "44100" and cmd[cmd.index("-ac") + 1] == "2"
    assert (root / "out" / "sound.mp3").is_file()

    frame = tool.run(
        action="extract_frame",
        input_path="in.mp4",
        output_path="out/frame.png",
        time_s=2.5,
        width=640,
        height=-2,
        quality=3,
    )
    assert not frame.is_error
    cmd = runner.cmds[-1]
    assert cmd[cmd.index("-ss") + 1] == "2.5"
    assert cmd[cmd.index("-frames:v") + 1] == "1"
    assert cmd[cmd.index("-vf") + 1] == "scale=640:-2"
    assert (root / "out" / "frame.png").is_file()

    gif = tool.run(
        action="gif",
        input_path="in.mp4",
        output_path="out/anim.gif",
        start_s=1,
        duration_s=2.5,
        fps=10,
        width=320,
    )
    assert not gif.is_error
    cmd = runner.cmds[-1]
    vf = cmd[cmd.index("-vf") + 1]
    assert "fps=10" in vf and "scale=320:-1" in vf and "palettegen" in vf and "paletteuse" in vf
    assert (root / "out" / "anim.gif").is_file()

    trimmed = tool.run(
        action="trim", input_path="in.mp4", output_path="out/cut.mp4", start_s=1, end_s=3.5, copy=True
    )
    assert not trimmed.is_error
    cmd = runner.cmds[-1]
    assert cmd[cmd.index("-ss") + 1] == "1.0"
    assert cmd[cmd.index("-t") + 1] == "2.5"
    assert "-c" in cmd and cmd[cmd.index("-c") + 1] == "copy"

    trimmed_re = tool.run(
        action="trim", input_path="in.mp4", output_path="out/cut2.mp4", start_s=0, duration_s=2
    )
    assert not trimmed_re.is_error
    cmd = runner.cmds[-1]
    assert cmd[cmd.index("-c:v") + 1] == "libx264" and cmd[cmd.index("-c:a") + 1] == "aac"

    concat = tool.run(
        action="concat", input_paths=["in.mp4", "in2.mp4"], output_path="out/joined.mp4"
    )
    assert not concat.is_error
    assert "in.mp4" in runner.concat_content and "in2.mp4" in runner.concat_content
    assert (root / "out" / "joined.mp4").is_file()

    raw = tool.run(action="run", args=["-i", "in.mp4", "-f", "null", "-"])
    assert not raw.is_error
    assert "-hide_banner" in runner.cmds[-1] and runner.cmds[-1][-1] == "-"


def test_ffmpeg_errors_and_missing(tmp_path: Path, monkeypatch):
    root = _fake_ffmpeg_root(tmp_path)
    (root / "in.mp4").write_bytes(b"x")
    failing = FFmpegTool(
        {
            "_root": str(root),
            "_runner": lambda cmd, timeout: SimpleNamespace(returncode=2, stdout="", stderr="bad input"),
        }
    )
    res = failing.run(action="convert", input_path="in.mp4", output_path="out.mp4")
    assert res.is_error and "bad input" in res.text

    monkeypatch.setattr("mydive.tools.ffmpeg.find_ffmpeg_executables", lambda *a, **k: (None, None))
    missing = FFmpegTool({"_root": str(tmp_path / "empty"), "_ffmpeg_path": str(tmp_path / "nope.exe")})
    with pytest.raises(RuntimeError, match="FFmpeg"):
        missing.run(action="version")



class _FrameFFmpegRunner:
    def __init__(self):
        self.cmds: list[list[str]] = []

    def __call__(self, cmd: list[str], timeout: float):
        self.cmds.append(list(cmd))
        out = Path(cmd[-1])
        if "%" in out.name:
            for index in (1, 2):
                candidate = out.with_name(out.name.replace("%04d", f"{index:04d}"))
                candidate.parent.mkdir(parents=True, exist_ok=True)
                candidate.write_bytes(b"frame")
        elif out.suffix and cmd[-1] != "-":
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(b"media")
        return SimpleNamespace(returncode=0, stdout="", stderr="")


def test_ffmpeg_extract_frames_and_batch(tmp_path: Path):
    root = _fake_ffmpeg_root(tmp_path)
    for name in ("in.mp4", "in2.mp4"):
        (root / name).write_bytes(b"media")
    runner = _FrameFFmpegRunner()
    tool = FFmpegTool({"_root": str(root), "_runner": runner})
    frames = tool.run(
        action="extract_frames",
        input_path="in.mp4",
        output_dir="frames",
        interval_s=2,
        start_s=1,
        duration_s=4,
        width=320,
    )
    assert not frames.is_error
    assert (root / "frames" / "frame-0001.jpg").is_file()
    assert (root / "frames" / "frame-0002.jpg").is_file()
    cmd = runner.cmds[-1]
    assert cmd[cmd.index("-ss") + 1] == "1.0"
    assert cmd[cmd.index("-t") + 1] == "4.0"
    vf = cmd[cmd.index("-vf") + 1]
    assert "fps=0.5" in vf and "scale=320:-2" in vf
    assert "Frames: 2" in frames.text

    batch = tool.run(
        action="batch",
        output_dir="batch-out",
        jobs=[
            {"action": "extract_frames", "input_path": "in.mp4", "interval_s": 1},
            {"action": "extract_frames", "input_path": "in2.mp4", "interval_s": 0.5},
            {"action": "trim", "input_path": "in.mp4", "start_s": 0, "duration_s": 1},
            {"action": "trim", "input_path": "in2.mp4", "start_s": 0, "duration_s": 2},
        ],
    )
    assert not batch.is_error and "errors=0" in batch.text
    out_dir = root / "batch-out"
    assert (out_dir / "frames-01" / "frame-0001.jpg").is_file()
    assert (out_dir / "frames-02" / "frame-0001.jpg").is_file()
    clips = sorted(p.name for p in out_dir.glob("*.mp4"))
    assert len(clips) == 2
    assert "Output dir:" in batch.text
