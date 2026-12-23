"""Tests for child-session scheduling: serialized conflicting tasks, parallel independent tasks."""

from __future__ import annotations

import threading
import time
from pathlib import Path

from mydive.child_sessions import ChildSessionManager
from mydive.config import Config
from mydive.llm.base import LLMClient, LLMResponse


def _cfg(tmp_path: Path, **extra: object) -> Config:
    data = {
        "llm": {"max_steps": 8, "context_window_tokens": 100000},
        "images": {"enabled": False},
        "memory": {"path": ".mydive/memory.md"},
        "skills": {"path": ".mydive/skills.md", "auto_learn": False},
    }
    data.update(extra)
    return Config(data, tmp_path)


def _wait_until(predicate, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.02)
    raise AssertionError("condition was not met in time")


class GateLLM(LLMClient):
    """Each task blocks on its own gate, keyed by the task marker in the prompt."""

    def __init__(self, names: list[str], *, release_immediately: set[str] | None = None):
        self.entered: dict[str, threading.Event] = {name: threading.Event() for name in names}
        self.gates: dict[str, threading.Event] = {name: threading.Event() for name in names}
        self.active: list[str] = []
        self.overlap = False
        self._lock = threading.Lock()
        for name in release_immediately or set():
            self.gates[name].set()

    def complete(self, messages, tools=None, session_id=None):
        prompt = str(messages[-1].get("content") or "")
        name = next(name for name in self.entered if name in prompt)
        self.entered[name].set()
        with self._lock:
            if self.active:
                self.overlap = True
            self.active.append(name)
        try:
            self.gates[name].wait(5)
            return LLMResponse(content=f"done {name}")
        finally:
            with self._lock:
                self.active.remove(name)


def test_same_profile_queues_in_one_session_and_runs_sequentially(tmp_path: Path, monkeypatch):
    llm = GateLLM(["task-a", "task-b"])
    monkeypatch.setattr("mydive.child_sessions.create_llm", lambda cfg: llm)
    reports: list[str] = []
    manager = ChildSessionManager(_cfg(tmp_path), on_report=lambda text, info: reports.append(text))
    try:
        first = manager.start_task(task="task-a", tools=["memory"], role="research")
        assert llm.entered["task-a"].wait(3)
        second = manager.start_task(task="task-b", tools=["memory"], role="research")
        assert second["session_id"] == first["session_id"]
        assert second["reused"] is True and second["queued"] is True
        assert not llm.entered["task-b"].wait(0.15)
        assert llm.overlap is False
        llm.gates["task-a"].set()
        assert llm.entered["task-b"].wait(3)
        llm.gates["task-b"].set()
        _wait_until(
            lambda: len(reports) >= 2
            and manager.get_session(first["session_id"])["state"] == "idle"
        )
        assert len(manager.list_sessions()) == 1
        assert llm.overlap is False
        assert [name for name in llm.entered if name in llm.entered] == ["task-a", "task-b"]
    finally:
        manager.close()


def test_independent_profiles_run_in_parallel(tmp_path: Path, monkeypatch):
    llm = GateLLM(["alpha-task", "beta-task"])
    monkeypatch.setattr("mydive.child_sessions.create_llm", lambda cfg: llm)
    manager = ChildSessionManager(_cfg(tmp_path))
    try:
        one = manager.start_task(task="alpha-task", tools=[], role="alpha")
        two = manager.start_task(task="beta-task", tools=[], role="beta")
        assert one["session_id"] != two["session_id"]
        assert two["queued"] is False
        # Both reach the LLM at the same time (parallel independent sessions).
        assert llm.entered["alpha-task"].wait(3)
        assert llm.entered["beta-task"].wait(3)
        assert llm.overlap is True
        llm.gates["alpha-task"].set()
        llm.gates["beta-task"].set()
        _wait_until(
            lambda: manager.get_session(one["session_id"])["state"] == "idle"
            and manager.get_session(two["session_id"])["state"] == "idle"
        )
    finally:
        manager.close()


def test_shared_resource_tools_serialize_across_different_profiles(tmp_path: Path, monkeypatch):
    llm = GateLLM(["browser-a", "browser-b"])
    monkeypatch.setattr("mydive.child_sessions.create_llm", lambda cfg: llm)
    manager = ChildSessionManager(_cfg(tmp_path))
    try:
        first = manager.start_task(task="browser-a", tools=["browser"], role="researcher")
        assert llm.entered["browser-a"].wait(3)
        second = manager.start_task(task="browser-b", tools=["browser"], role="auditor")
        assert second["session_id"] != first["session_id"]
        assert second["state"] == "queued" and second["queued"] is True
        assert [s["session_id"] for s in manager.list_active_sessions()] == [
            first["session_id"],
            second["session_id"],
        ]
        assert not llm.entered["browser-b"].wait(0.2)
        assert llm.overlap is False
        llm.gates["browser-a"].set()
        assert llm.entered["browser-b"].wait(3)
        llm.gates["browser-b"].set()
        _wait_until(
            lambda: manager.get_session(first["session_id"])["state"] == "idle"
            and manager.get_session(second["session_id"])["state"] == "idle"
        )
        assert llm.overlap is False
    finally:
        manager.close()


def test_shell_tools_run_in_parallel_across_different_profiles_but_imagegen_serializes(
    tmp_path: Path, monkeypatch
):
    llm = GateLLM(["shell-a", "shell-b", "gen-a", "gen-b"])
    monkeypatch.setattr("mydive.child_sessions.create_llm", lambda cfg: llm)
    manager = ChildSessionManager(_cfg(tmp_path, images={"enabled": True}))
    try:
        first = manager.start_task(task="shell-a", tools=["shell"], role="shell-worker-a")
        second = manager.start_task(task="shell-b", tools=["shell"], role="shell-worker-b")
        assert first["session_id"] != second["session_id"]
        assert llm.entered["shell-a"].wait(3) and llm.entered["shell-b"].wait(3)
        assert llm.overlap is True
        llm.gates["shell-a"].set()
        llm.gates["shell-b"].set()
        _wait_until(
            lambda: manager.get_session(first["session_id"])["state"] == "idle"
            and manager.get_session(second["session_id"])["state"] == "idle"
        )

        # Image generation stays exclusive because video memory is limited.
        llm.overlap = False
        gen_first = manager.start_task(task="gen-a", tools=["imagegen"], role="imagegen-a")
        assert llm.entered["gen-a"].wait(3)
        gen_second = manager.start_task(task="gen-b", tools=["imagegen"], role="imagegen-b")
        assert gen_second["session_id"] != gen_first["session_id"]
        assert gen_second["state"] == "queued" and gen_second["queued"] is True
        assert not llm.entered["gen-b"].wait(0.2)
        assert llm.overlap is False
        llm.gates["gen-a"].set()
        assert llm.entered["gen-b"].wait(3)
        llm.gates["gen-b"].set()
        _wait_until(
            lambda: manager.get_session(gen_first["session_id"])["state"] == "idle"
            and manager.get_session(gen_second["session_id"])["state"] == "idle"
        )
        assert llm.overlap is False
    finally:
        llm.gates["gen-a"].set()
        llm.gates["gen-b"].set()
        llm.gates["shell-a"].set()
        llm.gates["shell-b"].set()
        manager.close()


def test_max_concurrent_children_caps_parallel_sessions(tmp_path: Path, monkeypatch):
    llm = GateLLM(["one", "two", "three"])
    monkeypatch.setattr("mydive.child_sessions.create_llm", lambda cfg: llm)
    cfg = _cfg(tmp_path, child_sessions={"max_concurrent": 2})
    manager = ChildSessionManager(cfg)
    try:
        first = manager.start_task(task="one", tools=[], role="r1")
        second = manager.start_task(task="two", tools=[], role="r2")
        third = manager.start_task(task="three", tools=[], role="r3")
        assert llm.entered["one"].wait(3) and llm.entered["two"].wait(3)
        assert first["session_id"] != second["session_id"] != third["session_id"]
        assert third["state"] == "queued" and third["queued"] is True
        assert not llm.entered["three"].wait(0.2)
        llm.gates["one"].set()
        assert llm.entered["three"].wait(3)
        llm.gates["two"].set()
        llm.gates["three"].set()
        _wait_until(
            lambda: manager.get_session(third["session_id"])["state"] == "idle"
            and manager.get_session(second["session_id"])["state"] == "idle"
        )
    finally:
        manager.close()


def test_cancel_queued_session_clears_pending_tasks(tmp_path: Path, monkeypatch):
    llm = GateLLM(["busy", "queued"])
    monkeypatch.setattr("mydive.child_sessions.create_llm", lambda cfg: llm)
    manager = ChildSessionManager(_cfg(tmp_path))
    try:
        first = manager.start_task(task="busy", tools=["browser"], role="researcher")
        assert llm.entered["busy"].wait(3)
        second = manager.start_task(task="queued", tools=["browser"], role="auditor")
        assert second["state"] == "queued"
        cancelled = manager.cancel_session(second["session_id"])
        assert cancelled["cancelled"] is True
        assert manager.get_session(second["session_id"])["state"] == "idle"
        assert manager.get_session(second["session_id"])["queue_length"] == 0
        llm.gates["busy"].set()
        _wait_until(lambda: manager.get_session(first["session_id"])["state"] == "idle")
        assert not llm.entered["queued"].is_set()
    finally:
        manager.close()
