"""Tests for improved shell background/log/UTF-8 behavior, logs tool and window/screenshot helpers."""

from __future__ import annotations

import io
import json
import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace

from mydive.tools.logs import LogsTool
from mydive.tools.shell import ShellTool
from mydive.tools.windows import WindowsTool


def test_hidden_process_kwargs_hide_console_on_windows():
    import subprocess

    from mydive.proc import hidden_process_kwargs

    if os.name == "nt":
        kwargs = hidden_process_kwargs()
        assert kwargs["creationflags"] & subprocess.CREATE_NO_WINDOW
        assert kwargs["startupinfo"].wShowWindow == subprocess.SW_HIDE
        background = hidden_process_kwargs(new_process_group=True)
        assert background["creationflags"] & subprocess.CREATE_NO_WINDOW
        assert background["creationflags"] & subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        assert hidden_process_kwargs() == {}


def test_shell_default_output_cap_and_long_line_clipping(tmp_path):
    import os
    if os.name != "nt":
        return
    default_tool = ShellTool({"_root": str(tmp_path)})
    assert default_tool.max_output_chars == 6000
    tool = ShellTool(
        {"_root": str(tmp_path), "shell": "powershell", "timeout_s": 20, "max_output_chars": 1200}
    )
    result = tool.run("Write-Output ('x' * 3000)")
    assert not result.is_error
    assert "[line truncated:" in result.text
    assert len(result.text) < 2200


def test_shell_powershell_utf8_and_explicit_truncation(tmp_path):
    tool = ShellTool({"_root": str(tmp_path), "shell": "powershell", "timeout_s": 20, "max_output_chars": 80})
    result = tool.run("Write-Output 'Привет, UTF-8'")
    assert not result.is_error
    assert "Привет, UTF-8" in result.text
    long_result = tool.run("1..40 | ForEach-Object { 'line-' + $_ }")
    assert "truncated:" in long_result.text
    assert "stdout=yes" in long_result.text
    assert "chars omitted" in long_result.text
    cmd_result = tool.run("echo cmd-ok", shell="cmd")
    assert not cmd_result.is_error and "cmd-ok" in cmd_result.text


def test_shell_background_job_log_tail_filter_and_stop(tmp_path):
    tool = ShellTool({"_root": str(tmp_path), "shell": "powershell", "timeout_s": 20})
    started = tool.run(
        "Write-Output 'bg-first'; Start-Sleep -Milliseconds 250; Write-Output 'bg-second-Русский'",
        background=True,
    )
    assert not started.is_error
    job_id = next(line.split(": ", 1)[1] for line in started.text.splitlines() if line.startswith("job_id: "))
    log_path = next(line.split(": ", 1)[1] for line in started.text.splitlines() if line.startswith("log_path: "))
    assert Path(log_path).is_file()
    deadline = time.monotonic() + 5
    status_text = ""
    while time.monotonic() < deadline:
        status_text = tool.run(action="status", job_id=job_id).text
        if "status: exited" in status_text:
            break
        time.sleep(0.05)
    assert "status: exited" in status_text
    log = tool.run(action="read_log", job_id=job_id, filter="bg-second", tail=5)
    assert "bg-second-Русский" in log.text
    assert "bg-first" not in log.text
    listed = tool.run(action="list")
    assert job_id in listed.text

    sleeper = tool.run("Start-Sleep -Seconds 30", background=True)
    sleeper_id = next(line.split(": ", 1)[1] for line in sleeper.text.splitlines() if line.startswith("job_id: "))
    stopped = tool.run(action="stop", job_id=sleeper_id)
    assert "status: stopped" in stopped.text


def test_logs_tool_tail_and_filter(tmp_path):
    log_dir = tmp_path / "logs"
    log_dir.mkdir()
    (log_dir / "activity.log").write_text(
        "\n".join(["line-1", "ERROR voice loop failed", "line-3", "ERROR second failure"]),
        encoding="utf-8",
    )
    tool = LogsTool({"_root": str(tmp_path)})
    tailed = tool.run(name="activity", tail=2)
    assert "line-3" in tailed.text and "line-1" not in tailed.text
    filtered = tool.run(name="activity", filter="error")
    assert "ERROR voice loop failed" in filtered.text and "line-3" not in filtered.text
    assert "matched=2" in filtered.text


def test_windows_list_filter_and_get_window_rect(monkeypatch):
    class FakeGW:
        def getActiveWindowTitle(self):
            return "Active"

        def getAllTitles(self):
            return ["MyDive — Log", "Chrome — News", "Notepad"]

        def getAllWindows(self):
            return [
                SimpleNamespace(title="MyDive — Log", visible=True, left=10, top=20, width=300, height=200, _hWnd=1),
                SimpleNamespace(title="Chrome — News", visible=True, left=1, top=2, width=30, height=40, _hWnd=2),
            ]

    fake = FakeGW()
    monkeypatch.setattr(WindowsTool, "_gw", staticmethod(lambda: fake))
    tool = WindowsTool({})
    listed = tool.run(action="list", filter="log")
    assert "MyDive — Log" in listed.text and "Chrome" not in listed.text
    import mydive.tools.windows as win_mod

    monkeypatch.setattr(win_mod, "find_window_by_title", lambda title: fake.getAllWindows()[0])
    # Avoid Win32 GetWindowRect in this fake (no real HWND); use pygetwindow properties path.
    import os

    rect = win_mod.get_window_rect("MyDive")
    assert rect[2] > 0 and rect[3] > 0


def test_screenshot_area_by_window_title(monkeypatch):
    import mydive.tools.windows as win_mod
    from mydive.tools.screenshot import ScreenshotAreaTool

    monkeypatch.setattr(win_mod, "get_window_rect", lambda title: (10, 20, 60, 40))

    class FakeShot:
        def __init__(self):
            self.size = (60, 40)
            self.rgb = b"\x00" * (60 * 40 * 3)

    class FakeMSS:
        def __init__(self):
            self.monitors = [
                {"left": 0, "top": 0, "width": 100, "height": 100},
                {"left": 0, "top": 0, "width": 100, "height": 100},
            ]

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def grab(self, bbox):
            assert bbox == {"left": 10, "top": 20, "width": 60, "height": 40}
            return FakeShot()

    monkeypatch.setitem(sys.modules, "mss", SimpleNamespace(mss=lambda: FakeMSS()))
    tool = ScreenshotAreaTool({"grid": False, "crosshair": False, "jpeg_quality": 80})
    result = tool.run(window="My Window")
    assert not result.is_error and result.images
    assert "window='My Window'" in result.text
    assert "captured area 60x40 px at screen origin (10,20)" in result.text



def test_windows_geometry_move_resize_actions(monkeypatch):
    class FakeWindow:
        def __init__(self):
            self.title = "MyDive — Log"
            self.left = 10
            self.top = 20
            self.width = 300
            self.height = 200
            self.visible = True
            self._hWnd = 0

        def moveTo(self, x, y):
            self.left, self.top = int(x), int(y)

        def resizeTo(self, width, height):
            self.width, self.height = int(width), int(height)

    fake = FakeWindow()
    import mydive.tools.windows as win_mod

    monkeypatch.setattr(WindowsTool, "_find", staticmethod(lambda title: fake))
    tool = WindowsTool({})
    geom = json.loads(tool.run(action="geometry", title="MyDive").text)
    assert geom == {"window": "MyDive — Log", "x": 10, "y": 20, "width": 300, "height": 200}
    moved = json.loads(tool.run(action="move", title="MyDive", x=40, y=50).text)
    assert (moved["x"], moved["y"], moved["width"], moved["height"]) == (40, 50, 300, 200)
    resized = json.loads(tool.run(action="resize", title="MyDive", width=640, height=480).text)
    assert (resized["x"], resized["y"], resized["width"], resized["height"]) == (40, 50, 640, 480)
    both = json.loads(tool.run(action="set_geometry", title="MyDive", x=5, height=120).text)
    assert (both["x"], both["y"], both["width"], both["height"]) == (5, 50, 640, 120)


def test_screenshot_batch_window_target_by_title(monkeypatch):
    import mydive.tools.windows as win_mod
    from mydive.tools.screenshot import ScreenshotBatchTool

    monkeypatch.setattr(win_mod, "get_window_rect", lambda title: (10, 20, 60, 40))

    class FakeShot:
        def __init__(self):
            self.size = (60, 40)
            self.rgb = b"\x00" * (60 * 40 * 3)

    class FakeMSS:
        def __init__(self):
            self.monitors = [
                {"left": 0, "top": 0, "width": 100, "height": 100},
                {"left": 0, "top": 0, "width": 100, "height": 100},
            ]

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def grab(self, bbox):
            assert bbox == {"left": 10, "top": 20, "width": 60, "height": 40}
            return FakeShot()

    monkeypatch.setitem(sys.modules, "mss", SimpleNamespace(mss=lambda: FakeMSS()))
    tool = ScreenshotBatchTool({"grid": False, "crosshair": False})
    result = tool.run(targets=[{"label": "Log window", "window": "My Window"}])
    assert not result.is_error and result.images
    assert "Log window" in result.text and "window='My Window'" in result.text
    assert "captured area original 60x40 px at origin=(10,20)" in result.text
    assert result.images[0].label == "1:Log window"
