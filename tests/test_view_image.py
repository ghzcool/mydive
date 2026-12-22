"""Tests for direct image-file viewing (view_image tool)."""

from __future__ import annotations

import io
from pathlib import Path

import pytest
from PIL import Image

from mydive.agent import MAIN_SESSION_TOOLS, default_system_prompt
from mydive.config import Config
from mydive.tools import BUILTIN_TOOL_CLASSES, build_default_registry
from mydive.tools.view_image import ViewImageTool
from mydive import tools as tools_module


def _png_bytes(size=(64, 32), color=(200, 20, 20)) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size, color).save(buffer, format="PNG")
    return buffer.getvalue()


def _make_image(path: Path, size=(64, 32), mode="RGB", fmt="PNG", color=(20, 120, 220)):
    if mode == "RGBA":
        image = Image.new("RGBA", size, (*color[:3], 0))
    else:
        image = Image.new(mode, size, color if mode == "RGB" else 128)
    image.save(path, format=fmt)
    return path


def test_view_image_reads_file_directly_without_screenshot(tmp_path: Path):
    path = _make_image(tmp_path / "pic.png", size=(64, 32))
    tool = ViewImageTool({"_root": str(tmp_path)})
    result = tool.run(path="pic.png")
    assert not result.is_error
    assert len(result.images) == 1
    attachment = result.images[0]
    assert attachment.label == "pic.png"
    assert attachment.mime == "image/jpeg"
    viewed = Image.open(io.BytesIO(attachment.data))
    assert viewed.size == (64, 32)
    assert "Viewed" in result.text and "64x32" in result.text
    assert "png" in result.text.lower() and "attached image/jpeg" in result.text
    assert "screenshot" not in result.text.lower()


def test_view_image_resizes_and_preserves_transparency(tmp_path: Path):
    large = _make_image(tmp_path / "large.png", size=(200, 100))
    tool = ViewImageTool({"_root": str(tmp_path)})
    resized = tool.run(path=str(large), max_width=50)
    assert not resized.is_error and resized.images
    out = Image.open(io.BytesIO(resized.images[0].data))
    assert out.size == (50, 25)
    assert "resized" in resized.text

    original = tool.run(path=str(large), max_width=0, max_height=0)
    assert Image.open(io.BytesIO(original.images[0].data)).size == (200, 100)

    transparent = _make_image(tmp_path / "alpha.png", size=(40, 30), mode="RGBA")
    alpha = tool.run(path=str(transparent))
    assert not alpha.is_error and alpha.images[0].mime == "image/png"
    decoded = Image.open(io.BytesIO(alpha.images[0].data))
    assert decoded.mode == "RGBA" and decoded.getpixel((0, 0))[3] == 0


def test_view_image_supports_gif_first_frame_and_multiple_paths(tmp_path: Path):
    first = Image.new("RGB", (30, 20), (255, 0, 0))
    second = Image.new("RGB", (30, 20), (0, 255, 0))
    gif_path = tmp_path / "anim.gif"
    first.save(gif_path, format="GIF", save_all=True, append_images=[second], duration=100, loop=0)
    other = _make_image(tmp_path / "second.webp", size=(20, 10), fmt="WEBP")

    tool = ViewImageTool({"_root": str(tmp_path)})
    result = tool.run(paths=["anim.gif", "second.webp"])
    assert not result.is_error and len(result.images) == 2
    assert "frames=2" in result.text and "first shown" in result.text
    assert [img.label for img in result.images] == ["anim.gif", "second.webp"]

    partial = tool.run(paths=["anim.gif", "missing.png"])
    assert not partial.is_error and len(partial.images) == 1
    assert "Error viewing" in partial.text and "missing.png" in partial.text

    missing = tool.run(path="missing.png")
    assert missing.is_error and not missing.images
    assert "Error viewing" in missing.text
    with pytest.raises(ValueError, match="provide path or paths"):
        tool.run()


def test_view_image_falls_back_to_imagemagick_for_unsupported_formats(tmp_path: Path, monkeypatch):
    exotic = tmp_path / "photo.heic"
    exotic.write_bytes(b"not-a-pillow-format")
    png = _png_bytes(size=(80, 40))
    calls: list[dict] = []

    def fake_pillow(path, **kwargs):
        raise OSError("cannot identify image file")

    def fake_magick(path, *, root, cfg, max_width, max_height):
        calls.append({"path": path, "root": root, "max_width": max_width, "max_height": max_height})
        return png

    monkeypatch.setattr("mydive.tools.view_image._load_via_pillow", fake_pillow)
    monkeypatch.setattr("mydive.tools.view_image._magick_convert_to_png", fake_magick)
    tool = ViewImageTool({"_root": str(tmp_path)})
    result = tool.run(path=str(exotic), max_width=100, max_height=100)
    assert not result.is_error and result.images
    assert calls and calls[0]["path"] == exotic
    assert "via ImageMagick" in result.text
    assert "Pillow decode unavailable" in result.text
    out = Image.open(io.BytesIO(result.images[0].data))
    assert out.size == (80, 40)


def test_view_image_magick_command_and_missing_tool_error(tmp_path: Path, monkeypatch):
    from mydive.tools import view_image

    exotic = tmp_path / "image.svg"
    exotic.write_text("<svg xmlns='http://www.w3.org/2000/svg'></svg>", encoding="utf-8")
    png = _png_bytes(size=(32, 16))
    command: list[str] = []

    def fake_find(root, explicit):
        return Path(r"C:\fake\magick.exe")

    def fake_run(args, **kwargs):
        command.extend(args)
        return type("Proc", (), {"returncode": 0, "stdout": png, "stderr": b""})()

    monkeypatch.setattr(view_image, "find_magick_executable", fake_find)
    monkeypatch.setattr(view_image.subprocess, "run", fake_run)
    tool = ViewImageTool({"_root": str(tmp_path)})
    result = tool.run(path=str(exotic), max_width=120, max_height=80)
    assert not result.is_error and result.images
    assert command[0] == r"C:\fake\magick.exe"
    assert command[1].endswith("image.svg[0]")
    assert "-auto-orient" in command and "120x80>" in command
    assert command[-1] == "png:-"

    monkeypatch.setattr(view_image, "find_magick_executable", lambda *args: None)
    monkeypatch.setattr(view_image, "_load_via_pillow", lambda *a, **k: (_ for _ in ()).throw(OSError("bad")))
    missing = tool.run(path=str(exotic))
    assert missing.is_error and "image.svg" in missing.text


def test_view_image_is_available_to_main_session_and_default_registry(tmp_path: Path):
    assert "view_image" in MAIN_SESSION_TOOLS
    assert "view_image" in BUILTIN_TOOL_CLASSES
    assert "view_image" in default_system_prompt()
    cfg = Config({"images": {"enabled": False}}, tmp_path)
    registry = build_default_registry(cfg)
    assert registry.get("view_image") is not None
    cfg2 = Config({"tools": {"view_image": {"max_width": 320, "max_height": 240, "jpeg_quality": 77}}}, tmp_path)
    tool = build_default_registry(cfg2).get("view_image")
    assert tool is not None
    assert tool._configured("max_width", 1600) == 320
    assert tool._configured("max_height", 1600) == 240
    assert tool._configured("jpeg_quality", 85) == 77
    assert tools_module.ViewImageTool is ViewImageTool


def test_view_image_attaches_image_to_model_turn(tmp_path: Path):
    from mydive.agent import Agent
    from mydive.llm.base import LLMClient, LLMResponse, ToolCall
    from mydive.tools.base import ToolRegistry

    path = _make_image(tmp_path / "seen.png", size=(24, 18))

    class OnceLLM(LLMClient):
        def __init__(self):
            self.calls = []

        def complete(self, messages, tools=None, session_id=None):
            self.calls.append(list(messages))
            if len(self.calls) == 1:
                return LLMResponse(tool_calls=[ToolCall(id="v1", name="view_image", arguments={"path": str(path)})])
            return LLMResponse(content="I see the image.")

    registry = ToolRegistry()
    registry.register(ViewImageTool({"_root": str(tmp_path)}))
    llm = OnceLLM()
    agent = Agent(llm, registry)
    assert agent.run("what is in seen.png?") == "I see the image."
    second = llm.calls[1]
    assert second[-2]["role"] == "tool" and "Viewed" in second[-2]["content"]
    image_message = second[-1]
    assert image_message["role"] == "user"
    assert image_message["content"][1]["type"] == "image_url"
    assert image_message["content"][1]["image_url"]["url"].startswith("data:image/jpeg;base64,")
