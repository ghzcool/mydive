"""Tests for new system/audio/process/notify/window-input/screenshot/overlay/batch tools."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from mydive.tools.file_tools import BatchFilesTool
from mydive.tools.memory import MemoryTool
from mydive.tools.notify import NotifyTool
from mydive.tools.processes import ProcessesTool
from mydive.tools.screenshot import ScreenshotBurstTool
from mydive.tools.skills import SkillsTool
from mydive.tools.system import SystemTool
from mydive.tools.window_input import WindowInputTool


@pytest.fixture(scope="module")
def qapp():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


def test_temp_paths_use_system_temp():
    from mydive.temp_paths import make_temp_dir, make_temp_file, tool_temp_root

    root = tool_temp_root()
    assert str(root).startswith(tempfile.gettempdir())
    d = make_temp_dir(prefix="pytest-")
    f = make_temp_file(prefix="pytest-", suffix=".txt")
    try:
        assert d.is_dir() and str(d).startswith(str(root))
        assert f.is_file() and str(f).startswith(str(root))
    finally:
        try:
            d.rmdir()
        except OSError:
            pass
        f.unlink(missing_ok=True)


def test_system_brightness_bluetooth_and_device_volume(monkeypatch, tmp_path):
    calls: list[str] = []

    def fake_ps(script: str, timeout: float = 20.0):
        calls.append(script)
        if "WmiMonitorBrightnessMethods" in script:
            value = 50
            for part in script.split("Brightness=[byte]")[1:]:
                digits = ""
                for ch in part:
                    if ch.isdigit():
                        digits += ch
                    else:
                        break
                if digits:
                    value = int(digits)
                    break
            return {"current": value}
        if "WmiMonitorBrightness" in script:
            return {"current": 40}
        if "Enable-PnpDevice" in script or "Disable-PnpDevice" in script:
            return {"device": "Bluetooth Radio", "enabled": True}
        if "Get-PnpDevice -Class Bluetooth" in script:
            return {"devices": [{"FriendlyName": "Bluetooth Radio", "Status": "OK"}]}
        return {}

    monkeypatch.setattr("mydive.tools.system._run_ps_json", fake_ps)
    tool = SystemTool({"_root": str(tmp_path)})
    assert "40%" in tool.run(action="brightness").text
    set_result = tool.run(action="brightness", brightness_action="set", value=50)
    assert "50%" in set_result.text
    assert "WmiSetBrightness" in calls[-1]
    up_result = tool.run(action="brightness", brightness_action="up", step=5)
    assert "45%" in up_result.text
    with pytest.raises(ValueError):
        tool.run(action="brightness", brightness_action="set", value=120)
    listed = tool.run(action="bluetooth", bluetooth_action="list").text
    assert "Bluetooth Radio" in listed and "OK" in listed
    assert "enabled" in tool.run(action="bluetooth", bluetooth_action="enable").text.lower()
    assert "Disable-PnpDevice" in calls[-1] or "Enable-PnpDevice" in calls[-1]

    class FakeEndpoint:
        def __init__(self):
            self.scalar = 0.25
            self.muted = False

        def GetMasterVolumeLevelScalar(self):
            return self.scalar

        def SetMasterVolumeLevelScalar(self, value, _ctx):
            self.scalar = value

        def GetMute(self):
            return self.muted

        def SetMute(self, value, _ctx):
            self.muted = value

    endpoint = FakeEndpoint()

    class FakeDevice:
        FriendlyName = "TV Speakers"
        EndpointVolume = endpoint

    monkeypatch.setattr(SystemTool, "_resolve_output_device", staticmethod(lambda device=None: ("TV Speakers", endpoint)))
    monkeypatch.setattr(SystemTool, "_output_devices", staticmethod(lambda: [FakeDevice()]))
    assert "TV Speakers" in tool.run(action="audio_devices").text
    assert "25%" in tool.run(action="volume", volume_action="status", device="TV").text
    assert "80%" in tool.run(action="volume", volume_action="set", value=80, device="TV").text
    assert abs(endpoint.scalar - 0.8) < 0.001


def test_system_clipboard_history_and_quick_pick(tmp_path, monkeypatch):
    clip = {"text": ""}

    def fake_get():
        return clip["text"]

    def fake_set(text):
        clip["text"] = text

    monkeypatch.setattr(SystemTool, "_clipboard_get_text", staticmethod(fake_get))
    monkeypatch.setattr(SystemTool, "_clipboard_set_text", staticmethod(fake_set))
    tool = SystemTool({"_root": str(tmp_path)})
    tool.run(action="clipboard_set", text="first copied text")
    tool.run(action="clipboard_set", text="second copied text")
    tool.run(action="clipboard_set", text="first copied text")
    history = tool.run(action="clipboard_history").text
    assert "first copied text" in history and "second copied text" in history
    assert "1. first copied text" in history
    picked = tool.run(action="clipboard_pick", index=2)
    assert "second copied text" in picked.text and clip["text"] == "second copied text"
    found = tool.run(action="clipboard_pick", query="first")
    assert clip["text"] == "first copied text" and "first copied text" in found.text
    # History persists across tool instances.
    tool2 = SystemTool({"_root": str(tmp_path)})
    assert "first copied text" in tool2.run(action="clipboard_history").text
    assert "Cleared 2" in tool2.run(action="clipboard_clear_history").text
    assert "empty" in tool2.run(action="clipboard_history").text.lower()


def test_record_audio_input_and_output_loopback(monkeypatch, tmp_path):
    created: list[tuple[str, str, bool]] = []

    class FakeRecorder:
        def __init__(self, mic, rate, channels):
            self.mic = mic
            self.rate = rate
            self.channels = channels

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def record(self, numframes):
            return np.zeros((numframes, self.channels), dtype=np.float32)

    class FakeMic:
        def __init__(self, name, id_, isloopback):
            self.name = name
            self.id = id_
            self.isloopback = isloopback

        def recorder(self, samplerate=44100, channels=1):
            configured = SimpleNamespace(rate=samplerate, channels=channels)
            return FakeRecorder(configured, samplerate, channels)

    class FakeSpeaker:
        def __init__(self, name, id_):
            self.name = name
            self.id = id_

    speakers = [FakeSpeaker("Fake Speakers", "spk-1")]
    loop_mic = FakeMic("Fake Speakers", "spk-1", True)
    input_mic = FakeMic("Fake Microphone", "mic-1", False)

    fake_sc = SimpleNamespace(
        all_speakers=lambda: speakers,
        default_speaker=lambda: speakers[0],
        get_microphone=lambda id=None, include_loopback=False: (
            created.append(("get_microphone", str(id), bool(include_loopback))) or loop_mic
        ),
        all_microphones=lambda include_loopback=False: [input_mic],
        default_microphone=lambda: input_mic,
    )
    monkeypatch.setitem(sys.modules, "soundcard", fake_sc)
    from mydive.tools.audio_record import RecordAudioTool

    tool = RecordAudioTool({"_root": str(tmp_path)})
    out = tool.run(source="output", duration_s=0.05, sample_rate=8000, channels=1)
    assert "Fake Speakers" in out.text and "output audio" in out.text
    path = Path(out.text.split(" to ")[1].split(" (")[0])
    try:
        assert path.is_file() and path.suffix == ".wav"
        assert str(path).startswith(tempfile.gettempdir())
        assert created and created[0][2] is True
        import wave

        with wave.open(str(path), "rb") as wav:
            assert wav.getframerate() == 8000 and wav.getnframes() == 400
    finally:
        path.unlink(missing_ok=True)
    explicit = tmp_path / "in.wav"
    res = tool.run(source="input", duration_s=0.02, sample_rate=8000, output_path=str(explicit))
    assert explicit.is_file() and "input audio" in res.text


def test_processes_list_and_kill(monkeypatch):
    entries = [
        {"pid": 1234, "name": "HangingApp.exe", "memory_mb": 250.0, "status": "running", "titles": ["Hanging App"], "responding": False},
        {"pid": 888, "name": "notepad.exe", "memory_mb": 20.0, "status": "running", "titles": ["notes.txt"], "responding": True},
        {"pid": 50, "name": "critical.exe", "memory_mb": 5.0, "status": "running", "titles": [], "responding": True},
    ]
    monkeypatch.setattr(ProcessesTool, "_process_entries", staticmethod(lambda: entries))
    killed: list[tuple[int, bool]] = []
    monkeypatch.setattr(
        ProcessesTool,
        "_terminate_pid",
        staticmethod(lambda pid, force=True: killed.append((int(pid), bool(force))) or "killed"),
    )
    tool = ProcessesTool({})
    listed = tool.run(action="list", filter="hang")
    assert "HangingApp.exe" in listed.text and "NOT RESPONDING" in listed.text
    assert "notepad.exe" not in listed.text
    result = tool.run(action="kill", title="Hanging")
    assert "killed" in result.text and killed == [(1234, True)]
    graceful = tool.run(action="close", pid=888, force=False)
    assert "notepad.exe" in graceful.text and killed[-1] == (888, False)
    protected = tool.run(action="kill", pid=50)
    assert "Skipped protected process" in protected.text
    with pytest.raises(ValueError):
        tool.run(action="kill", name="does-not-exist")


def test_notify_tool_toast_and_fallback():
    shown: list[tuple[str, str]] = []
    tool = NotifyTool({"_toast": lambda title, msg: shown.append((title, msg)) or True})
    result = tool.run(message="Пора пить чай", title="Напоминание")
    assert "Desktop notification shown" in result.text
    assert shown == [("Напоминание", "Пора пить чай")]
    with pytest.raises(ValueError):
        tool.run(message="  ")

    fallback: list[str] = []
    tool2 = NotifyTool({"_toast": lambda title, msg: (_ for _ in ()).throw(RuntimeError("no toast")), "_notify": fallback.append})
    res2 = tool2.run(message="Fallback message")
    assert "callback" in res2.text.lower() and fallback and "Fallback message" in fallback[0]


@pytest.mark.skipif(os.name != "nt", reason="window_input is Windows-only")
def test_window_input_posts_messages_without_focus(monkeypatch):
    import mydive.tools.window_input as wi

    posted: list[tuple[int, int, int]] = []

    class FakeUser32:
        def PostMessageW(self, hwnd, msg, wparam, lparam):
            posted.append((int(msg), int(wparam), int(lparam)))
            return 1

        def MapVirtualKeyW(self, vk, _kind):
            return 0

        def ChildWindowFromPointEx(self, hwnd, point, flags):
            return 0

        def ClientToScreen(self, hwnd, pt_ref):
            return 1

        def ScreenToClient(self, hwnd, pt_ref):
            return 1

    fake = FakeUser32()
    monkeypatch.setattr(wi, "find_window_by_title", lambda title: SimpleNamespace(_hWnd=999, title="Test window"))
    monkeypatch.setattr(wi.ctypes, "windll", SimpleNamespace(user32=fake))
    tool = WindowInputTool({})
    result = tool.run(
        title="Test",
        delay_ms=0,
        actions=[
            {"action": "type", "text": "Hi"},
            {"action": "key", "key": "Enter"},
            {"action": "hotkey", "keys": ["ctrl", "a"]},
            {"action": "click", "x": 10, "y": 20},
        ],
    )
    assert not result.is_error and "executed 4/4" in result.text
    messages = [m for m, _, _ in posted]
    assert 0x0102 in messages  # WM_CHAR
    assert ord("H") in [w for m, w, _ in posted if m == 0x0102]
    assert 0x0100 in messages and 0x0101 in messages  # key down/up
    assert 0x0201 in messages and 0x0202 in messages  # left button down/up
    assert all(True for _ in posted)


def test_screenshot_burst_tool(monkeypatch, tmp_path):
    size = (100, 80)

    class FakeShot:
        def __init__(self):
            self.size = size
            self.rgb = bytes([10, 20, 30]) * (size[0] * size[1])

    class FakeMSS:
        monitors = [
            {"left": 0, "top": 0, "width": 100, "height": 80},
            {"left": 0, "top": 0, "width": 100, "height": 80},
        ]

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def grab(self, bbox):
            assert bbox["width"] == 100 and bbox["height"] == 80
            return FakeShot()

    monkeypatch.setitem(sys.modules, "mss", SimpleNamespace(mss=lambda: FakeMSS()))
    out_dir = tmp_path / "burst"
    tool = ScreenshotBurstTool({"_root": str(tmp_path)})
    result = tool.run(frames=2, fps=10, scale=0.5, output_dir=str(out_dir))
    assert not result.is_error and "Captured 2 frame" in result.text
    files = sorted(out_dir.glob("frame-*.jpg"))
    assert len(files) == 2
    from PIL import Image

    with Image.open(files[0]) as img:
        assert img.size == (50, 40)
    # Default output dir is under system temp.
    default_result = tool.run(frames=1, fps=5, scale=0.5)
    assert not default_result.is_error
    path = Path(default_result.text.split("Frames:\n- ")[1].splitlines()[0])
    try:
        assert str(path).startswith(tempfile.gettempdir())
        assert path.is_file()
    finally:
        path.unlink(missing_ok=True)
        try:
            path.parent.rmdir()
        except OSError:
            pass


def test_overlay_batch_and_auto_height_anchor(qapp, tmp_path):
    from mydive.desktop.overlay import OverlayManager
    from mydive.tools.overlay import OverlayTool

    manager = OverlayManager(root=tmp_path)
    try:
        tool = OverlayTool({"_overlay": manager})
        tool_result = tool.run(
            action="batch",
            blocks=[
                {"text": "Alpha\nBeta", "width": 220, "auto_height": True, "anchor": "top-left", "margin": 8},
                {"text": "Second block", "x": 50, "y": 60, "width": 200, "height": 90},
            ],
        )
        assert not tool_result.is_error
        data = json.loads(tool_result.text)
        assert data["count"] == 2 and data["errors"] == 0
        first, second = data["results"]
        assert first["id"] != second["id"]
        assert first["auto_height"] is True and first["anchor"] == "top-left"
        assert first["height"] == first["actual_height"] > 0
        assert (second["x"], second["y"], second["width"], second["height"]) == (50, 60, 200, 90)
        updated = json.loads(
            tool.run(
                action="batch_update",
                blocks=[{"id": second["id"], "text": "Updated", "x": 70, "y": 80}],
            ).text
        )
        assert updated["errors"] == 0 and updated["results"][0]["x"] == 70
        assert updated["results"][0]["y"] == 80
        failed = json.loads(tool.run(action="batch_update", blocks=[{"id": "missing", "text": "x"}]).text)
        assert failed["errors"] == 1 and "error" in failed["results"][0]
    finally:
        manager.close_all()


def test_batch_files_read_write_edit_list_and_info(tmp_path):
    tool = BatchFilesTool({"_root": str(tmp_path)})
    written = tool.run(
        operations=[
            {"action": "write", "path": "a.txt", "content": "Alpha\nBeta\nGamma\n"},
            {"action": "write", "path": "sub/b.txt", "content": "Привет\nМир\n", "encoding": "utf-8"},
            {"action": "write", "path": "cp.txt", "content": "Привет\n", "encoding": "cp1251"},
        ]
    )
    assert not written.is_error and "errors=0" in written.text
    read = tool.run(operations=[{"action": "read", "path": "a.txt", "start_line": 2, "end_line": 3}])
    assert "Beta" in read.text and "Gamma" in read.text and "Alpha" not in read.text
    edited = tool.run(operations=[{"action": "edit", "path": "a.txt", "old": "Beta", "new": "BETA"}])
    assert not edited.is_error and "BETA" in (tmp_path / "a.txt").read_text(encoding="utf-8")
    listed = tool.run(operations=[{"action": "list_dir", "path": "."}])
    assert "a.txt" in listed.text and "utf-8" in listed.text and "cp1251" in listed.text
    assert "[DIR]  sub" in listed.text
    info = tool.run(action="read", paths=["a.txt", "sub/b.txt"])
    assert "Batch files: 2" in info.text and "BETA" in info.text and "Привет" in info.text
    multiple_dirs = tool.run(
        operations=[
            {"action": "list_dir", "path": "."},
            {"action": "list_dir", "path": "sub"},
            {"action": "file_info", "path": "cp.txt"},
            {"action": "search", "path": ".", "query": "BETA"},
        ]
    )
    assert "Directory:" in multiple_dirs.text
    assert "Encoding: cp1251" in multiple_dirs.text
    assert "a.txt:2: BETA" in multiple_dirs.text
    with pytest.raises(ValueError):
        tool.run(action="write", paths=["a.txt"])


def test_tool_error_hints_and_unknown_tool():
    from mydive.tools.base import Tool, ToolRegistry, ToolResult

    class MissingFileTool(Tool):
        name = "missing_file"
        description = "test"
        parameters = {"type": "object", "properties": {}}

        def run(self) -> ToolResult:
            raise FileNotFoundError("C:/nope/missing.txt")

    class BadValueTool(Tool):
        name = "bad_value"
        description = "test"
        parameters = {"type": "object", "properties": {}}

        def run(self) -> ToolResult:
            raise ValueError("value must be between 0 and 100")

    registry = ToolRegistry()
    registry.register(MissingFileTool())
    registry.register(BadValueTool())
    missing = registry.execute("missing_file", {})
    assert missing.is_error and "FileNotFoundError" in missing.text
    assert "Hint:" in missing.text and "path" in missing.text.lower()
    bad = registry.execute("bad_value", {})
    assert bad.is_error and "Hint:" in bad.text and "valid" in bad.text.lower()
    unknown = registry.execute("does_not_exist", {})
    assert unknown.is_error and "unknown tool" in unknown.text and "Hint:" in unknown.text
    assert "missing_file" in unknown.text


def test_shell_temp_deletion_skips_dangerous_confirmation(tmp_path):
    from mydive.tools.shell import ShellTool

    tool = ShellTool({})
    temp_target = Path(tempfile.gettempdir()) / "MyDive" / "pytest-remove-me"
    for command in (
        f'Remove-Item -Recurse -Force "{temp_target}"',
        f"Remove-Item -Recurse -Force {temp_target}",
        f'rd /s /q "%TEMP%\\MyDive\\pytest-remove-me"',
        f'Remove-Item -Recurse -ErrorAction SilentlyContinue "$env:TEMP\\MyDive\\pytest-remove-me"',
    ):
        assert tool.requires_confirmation({"command": command}) is None, command
    for command in (
        r'Remove-Item -Recurse -Force "C:\Users\Public\important"',
        f'Remove-Item -Recurse -Force "{temp_target}"; Remove-Item -Recurse -Force "C:\\Users\\Public\\important"',
        r'del /f /q "C:\Users\Public\important"',
    ):
        assert tool.requires_confirmation({"command": command}) is not None, command
    assert tool.requires_confirmation({"command": f'del /f /q "{temp_target}"'}) is None


def test_memory_and_skills_batch_operations(tmp_path):
    memory = MemoryTool({"_root": str(tmp_path)})
    res = memory.run(
        action="batch",
        operations=[
            {"action": "save", "content": "Always use the dark theme for all applications on this computer"},
            {"action": "save", "content": "Always use the dark theme for all applications on this computer please"},
            {"action": "save", "content": "User lives in Tallinn"},
        ],
    )
    assert "errors=0" in res.text
    items = memory.store.load()
    assert len(items) == 2 and any("please" in item for item in items)
    from mydive.memory import entry_id

    dark_id = entry_id(next(item for item in items if "dark theme" in item))
    tallinn = next(item for item in items if "Tallinn" in item)
    res2 = memory.run(
        action="batch",
        operations=[
            {"action": "replace", "id": dark_id, "new_content": "Always use the dark theme for all applications"},
            {"action": "delete", "id": entry_id(tallinn)},
        ],
    )
    assert "errors=0" in res2.text
    assert memory.store.load() == ["Always use the dark theme for all applications"]
    skills = SkillsTool({"_root": str(tmp_path)})
    res3 = skills.run(
        action="batch",
        operations=[
            {"action": "save", "content": "Check the screenshot scale before clicking."},
            {"action": "save", "content": "Check the screenshot scale before clicking carefully."},
            {"action": "delete", "contents": ["screenshot scale"]},
        ],
    )
    assert "errors=0" in res3.text and skills.store.load() == []
