"""Tests for per-automation sessions, settings scroll/keep-open and proactive notices."""

from __future__ import annotations

import json
import time
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from mydive.agent import default_system_prompt
from mydive.app import build_agent
from mydive.automation import (
    AutomationStore,
    AutomationTask,
    automation_session_info,
    automation_session_path,
    compact_automation_session,
    reset_automation_session,
)
from mydive.config import Config
from mydive.llm.base import LLMClient, LLMResponse


@pytest.fixture(scope="module")
def qapp():
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


def _temp_config(tmp_path: Path) -> Path:
    import shutil

    source = Path(__file__).resolve().parents[1] / "config.toml"
    target = tmp_path / "config.toml"
    shutil.copy(source, target)
    return target


@pytest.fixture(autouse=True)
def _stub_autostart(monkeypatch):
    monkeypatch.setattr("mydive.desktop.settings_dialog.is_autostart_enabled", lambda: False)
    monkeypatch.setattr(
        "mydive.desktop.settings_dialog.set_autostart",
        lambda enabled, config_path=None: None,
    )


class _StatefulLLM(LLMClient):
    def __init__(self):
        self.calls = 0

    def complete(self, messages, tools=None, session_id=None):
        self.calls += 1
        return LLMResponse(content=f"Ответ #{self.calls}; история={len(messages)}")


def test_automation_task_persist_session_flag_roundtrip(tmp_path: Path):
    store = AutomationStore(tmp_path / "automations.json")
    task = store.add(
        AutomationTask("", "Задача", "Сделай что-то", "interval", interval_minutes=5),
        datetime(2026, 12, 15, 10, 0, 0),
    )
    assert task.persist_session is True
    # Old JSON without the field defaults to persisting its own session.
    old_data = {"id": "old", "title": "Old", "prompt": "x", "schedule_type": "daily", "time": "09:00"}
    assert AutomationTask.from_dict(old_data).persist_session is True
    updated = store.update(task.id, {"persist_session": False})
    assert updated.persist_session is False
    assert store.load()[0].persist_session is False
    # Toggle back via update.
    assert store.update(task.id, {"persist_session": True}).persist_session is True


def test_automation_session_info_and_reset(tmp_path: Path):
    path = automation_session_path(tmp_path, "task1")
    assert not automation_session_info(tmp_path, "task1")["exists"]
    path.parent.mkdir(parents=True, exist_ok=True)
    messages = [
        {"role": "user", "content": "Привет " * 50},
        {"role": "assistant", "content": "Ответ " * 50},
    ]
    path.write_text(
        json.dumps({"version": 1, "saved_at": "2026-12-17T10:00:00", "compacted_summary": "", "messages": messages}),
        encoding="utf-8",
    )
    info = automation_session_info(tmp_path, "task1", context_window_tokens=10000)
    assert info["exists"] is True and info["messages"] == 2
    assert info["tokens"] > 0 and 0 < info["percent"] < 100
    assert info["saved_at"] == "2026-12-17T10:00:00"
    assert reset_automation_session(tmp_path, "task1") is True
    assert not path.exists()
    assert reset_automation_session(tmp_path, "task1") is False


def test_build_agent_uses_explicit_session_path_and_compact_ratio(tmp_path: Path, monkeypatch):
    config_path = _temp_config(tmp_path)
    cfg = Config.load(config_path)
    session_path = tmp_path / "automation-session.json"
    llm = _StatefulLLM()
    registry = __import__("mydive.tools.base", fromlist=["ToolRegistry"]).ToolRegistry()
    agent1 = build_agent(
        cfg,
        llm=llm,
        registry=registry,
        persist_session=False,
        session_path=session_path,
        compact_at_ratio=0.71,
    )
    assert agent1.compact_at_ratio == pytest.approx(0.71)
    assert agent1.session_path == session_path.resolve()
    assert agent1.run("первый запуск") == "Ответ #1; история=2"
    assert session_path.is_file()
    agent1.close()
    # A second agent using the same session path continues the conversation.
    llm2 = _StatefulLLM()
    agent2 = build_agent(
        cfg,
        llm=llm2,
        registry=__import__("mydive.tools.base", fromlist=["ToolRegistry"]).ToolRegistry(),
        persist_session=False,
        session_path=session_path,
    )
    answer = agent2.run("второй запуск")
    assert llm2.calls == 1 and "история=" in answer
    messages = json.loads(session_path.read_text(encoding="utf-8"))["messages"]
    assert any("первый запуск" in str(m.get("content")) for m in messages)
    assert any("второй запуск" in str(m.get("content")) for m in messages)
    agent2.close()


def test_compact_automation_session_delegates_to_agent(tmp_path: Path, monkeypatch):
    config_path = _temp_config(tmp_path)
    cfg = Config.load(config_path)
    path = automation_session_path(cfg.root, "t1")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"messages": [{"role": "user", "content": "x"}]}), encoding="utf-8")
    captured = {}

    class FakeAgent:
        def compact_context(self):
            return "Сессия сжата тестом."

        def close(self):
            captured["closed"] = True

    def fake_build_agent(cfg_arg, **kwargs):
        captured["kwargs"] = kwargs
        return FakeAgent()

    monkeypatch.setattr("mydive.app.build_agent", fake_build_agent)
    result = compact_automation_session(cfg, "t1")
    assert result == "Сессия сжата тестом."
    assert captured["kwargs"]["session_path"] == path
    assert captured["kwargs"]["persist_session"] is False
    assert captured["kwargs"]["compact_at_ratio"] == pytest.approx(0.7)
    assert captured.get("closed") is True
    with pytest.raises(ValueError):
        compact_automation_session(cfg, "missing")


def test_automation_edit_dialog_and_settings_session_ui(qapp, tmp_path: Path, monkeypatch):
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QScrollArea

    from mydive.desktop.settings_dialog import AutomationEditDialog, SettingsDialog

    config_path = _temp_config(tmp_path)
    cfg = Config.load(config_path)
    store = AutomationStore(cfg.resolve_path(cfg.get("automation.path", ".mydive/automations.json")))
    task = store.add(
        AutomationTask("", "Проверка", "Сделай отчёт", "daily", time="09:00", persist_session=True),
        datetime(2026, 12, 15, 10, 0, 0),
    )
    # Unsaved/old dialog default and edit load/collect.
    dialog_edit = AutomationEditDialog(None, None)
    dialog_edit._prompt.setPlainText("Сделай что-то")
    data = dialog_edit.collect()
    assert data["persist_session"] is True
    dialog_edit.close()
    dialog_edit2 = AutomationEditDialog(None, task)
    assert dialog_edit2._persist_session.isChecked() is True
    dialog_edit2._persist_session.setChecked(False)
    assert dialog_edit2.collect()["persist_session"] is False
    dialog_edit2.close()

    # Saved session status appears in the automation table.
    session_path = automation_session_path(cfg.root, task.id)
    session_path.parent.mkdir(parents=True, exist_ok=True)
    session_path.write_text(
        json.dumps(
            {
                "messages": [
                    {"role": "user", "content": "сделай отчёт " * 30},
                    {"role": "assistant", "content": "отчёт готов " * 30},
                ]
            }
        ),
        encoding="utf-8",
    )
    dialog = SettingsDialog(cfg, config_path)
    try:
        # Automations moved from Settings to the «Активность и журнал» window.
        assert dialog.tabs.count() >= 9
        for index in range(dialog.tabs.count()):
            assert isinstance(dialog.tabs.widget(index), QScrollArea)
        tab_names = [dialog.tabs.tabText(i) for i in range(dialog.tabs.count())]
        assert "Автоматизация" not in tab_names
        saved_signals: list[int] = []
        dialog.settings_saved.connect(lambda: saved_signals.append(1))

        from mydive.desktop.activity import ActivityLog, LogWindow

        window = LogWindow(
            ActivityLog(tmp_path / "activity.log"),
            config=cfg,
            config_path=config_path,
        )
        try:
            assert window.tabs.tabText(3) == "Автоматизация"
            row = next(
                r
                for r in range(window._automation_table.rowCount())
                if window._automation_table.item(r, 0).data(Qt.ItemDataRole.UserRole) == task.id
            )
            session_text = window._automation_table.item(row, 5).text()
            assert "сообщ." in session_text and "%" in session_text
            window._automation_table.selectRow(row)

            # Reset session button.
            window._reset_automation_session()
            assert not session_path.exists()
            assert "сброшена" in window._automation_status_label.text()
            assert window._automation_table.item(row, 5).text() == "нет"

            # Manual compact runs in a worker and reports the result.
            session_path.write_text(json.dumps({"messages": [{"role": "user", "content": "x"}]}), encoding="utf-8")
            monkeypatch.setattr("mydive.automation.compact_automation_session", lambda cfg_arg, tid: "Сжато вручную.")
            window._compact_automation_session()
            deadline = time.monotonic() + 3
            while window._automation_compact_busy and time.monotonic() < deadline:
                qapp.processEvents()
                window._update_automation_session_result()
                time.sleep(0.02)
            assert "Сжато вручную" in window._automation_status_label.text()
        finally:
            window.close()

        # Save keeps the dialog open and emits settings_saved.
        dialog.show()
        qapp.processEvents()
        assert dialog.isVisible()
        dialog.accept()
        qapp.processEvents()
        assert dialog.isVisible() is True
        assert saved_signals == [1]
        assert "сохранены" in dialog._save_status_label.text().lower()
    finally:
        dialog.close()


def test_prompt_requires_proactive_announce_before_long_tasks():
    prompt = default_system_prompt()
    assert "before any multi-step or time-consuming task" in prompt
    assert "call `announce`" in prompt
    assert "what you are about to do" in prompt
