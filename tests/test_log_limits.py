"""Tests for bounded log files and line limits."""

from __future__ import annotations

import faulthandler
import time
from pathlib import Path

import mydive.desktop.activity as activity
from mydive.config import Config
from mydive.llm.base import LLMClient, LLMResponse
from mydive.log_files import BoundedLogStream, tail_lines, trim_log_file
from mydive.tools.logs import LogsTool


def test_tail_lines_and_trim_log_file(tmp_path: Path):
    path = tmp_path / "sample.log"
    path.write_text("\n".join(f"line-{i}" for i in range(1, 21)) + "\n", encoding="utf-8")
    assert tail_lines(path, 3) == ["line-18", "line-19", "line-20"]
    kept = trim_log_file(path, 10, keep_lines=4)
    assert kept == ["line-17", "line-18", "line-19", "line-20"]
    assert path.read_text(encoding="utf-8").splitlines() == kept


def test_bounded_log_stream_trims_on_startup_and_runtime(tmp_path: Path):
    path = tmp_path / "desktop.log"
    path.write_text("\n".join(f"old-{i}" for i in range(20)) + "\n", encoding="utf-8")
    stream = BoundedLogStream(path, max_lines=5)
    try:
        startup_lines = path.read_text(encoding="utf-8").splitlines()
        assert len(startup_lines) <= 5 and startup_lines[-1] == "old-19"
        for i in range(12):
            stream.write(f"new-{i}\n")
            stream.flush()
        lines = path.read_text(encoding="utf-8").splitlines()
        assert len(lines) <= 5
        assert lines[-1] == "new-11"
        assert "old-19" not in lines
    finally:
        stream.close()


def test_activity_log_trims_file_at_startup_and_runtime(tmp_path: Path):
    path = tmp_path / "activity.log"
    path.write_text("\n".join(f"old-{i}" for i in range(30)) + "\n", encoding="utf-8")
    log = activity.ActivityLog(path, max_lines=10)
    assert len(path.read_text(encoding="utf-8").splitlines()) <= 10
    assert len(log.lines()) <= 10
    for i in range(25):
        log.add(f"new-{i}")
    lines = path.read_text(encoding="utf-8").splitlines()
    assert len(lines) <= 10
    assert lines[-1].endswith("new-24")
    assert "old-0" not in "\n".join(lines)


def test_crash_log_is_line_bounded(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(activity, "CRASH_LOG_MAX_LINES", 5)
    old_stream = activity._CRASH_STREAM
    old_path = activity._CRASH_PATH
    old_count = activity._CRASH_LINE_COUNT
    try:
        path = activity.install_crash_logging(tmp_path / "logs")
        for i in range(12):
            activity.write_crash_log(f"crash-{i}")
        lines = path.read_text(encoding="utf-8").splitlines()
        assert len(lines) <= 5
        assert "crash-11" in lines[-1]
        assert not any("crash-0 " in line for line in lines)
    finally:
        stream = activity._CRASH_STREAM
        if stream is not None:
            try:
                stream.close()
            except Exception:  # noqa: BLE001
                pass
        activity._CRASH_STREAM = old_stream
        activity._CRASH_PATH = old_path
        activity._CRASH_LINE_COUNT = old_count
        try:
            if old_stream is not None:
                faulthandler.enable(file=old_stream, all_threads=True)
            else:
                faulthandler.disable()
        except Exception:  # noqa: BLE001
            pass


def test_child_session_log_file_is_bounded(tmp_path: Path, monkeypatch):
    from mydive.child_sessions import ChildSessionManager

    monkeypatch.setattr("mydive.child_sessions.CHILD_LOG_MAX_LINES", 4)

    class EchoLLM(LLMClient):
        def complete(self, messages, tools=None, session_id=None):
            return LLMResponse(content="Готово")

    monkeypatch.setattr("mydive.child_sessions.create_llm", lambda cfg: EchoLLM())
    cfg = Config(
        {
            "llm": {"max_steps": 4, "context_window_tokens": 100000},
            "images": {"enabled": False},
            "memory": {"path": ".mydive/memory.md"},
            "skills": {"path": ".mydive/skills.md", "auto_learn": False},
        },
        tmp_path,
    )
    manager = ChildSessionManager(cfg)
    try:
        started = manager.start_task(task="Задача", tools=[], role="worker")
        sid = started["session_id"]
        deadline = time.monotonic() + 5
        while manager.get_session(sid)["state"] == "running" and time.monotonic() < deadline:
            time.sleep(0.02)
        for i in range(12):
            manager._add_session_log(sid, f"chat-{i}")
        path = manager._session_log_path(sid)
        lines = path.read_text(encoding="utf-8").splitlines()
        assert len(lines) <= 4
        assert lines[-1].endswith("chat-11")
    finally:
        manager.close()


def test_logs_tool_reads_bounded_tail(tmp_path: Path, monkeypatch):
    monkeypatch.setattr("mydive.tools.logs.LOG_TOOL_MAX_LINES", 5)
    log_dir = tmp_path / "logs"
    log_dir.mkdir()
    (log_dir / "activity.log").write_text(
        "\n".join(f"line-{i}" for i in range(20)) + "\n",
        encoding="utf-8",
    )
    result = LogsTool({"_root": str(tmp_path)}).run(name="activity", tail=0)
    assert "file_truncated_to=5" in result.text
    assert "line-19" in result.text
    assert "line-0\n" not in result.text and "line-14" not in result.text


def test_logs_tool_uses_5000_char_cap_by_default(tmp_path: Path):
    from mydive.tools import logs as logs_mod

    assert logs_mod.LOG_TOOL_MAX_CHARS == 5000


def test_logs_tool_output_is_char_bounded(tmp_path: Path, monkeypatch):
    monkeypatch.setattr("mydive.tools.logs.LOG_TOOL_MAX_CHARS", 500)
    log_dir = tmp_path / "logs"
    log_dir.mkdir()
    lines = [f"line-{i}:" + ("x" * 120) for i in range(20)]
    (log_dir / "activity.log").write_text("\n".join(lines) + "\n", encoding="utf-8")
    result = LogsTool({"_root": str(tmp_path)}).run(name="activity", tail=0)
    assert "output_truncated=" in result.text
    body = result.text.split("---", 1)[1]
    assert len(body) <= 510
    assert "line-19:" in body
    assert "line-0:" not in body
