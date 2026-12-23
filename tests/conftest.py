"""Shared pytest fixtures."""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _reset_speech_coordinator():
    from mydive.speech import reset_speech_coordinator

    reset_speech_coordinator()
    yield
    reset_speech_coordinator()


@pytest.fixture(autouse=True)
def _default_ui_language():
    from mydive.i18n import get_language, set_language

    previous = get_language()
    set_language("ru")
    yield
    set_language(previous)


@pytest.fixture(autouse=True)
def _stub_settings_autostart(monkeypatch):
    """Settings dialog saves in tests must never touch the real Windows Run key."""
    import importlib.util

    if importlib.util.find_spec("PySide6") is None:
        return
    monkeypatch.setattr("mydive.desktop.settings_dialog.is_autostart_enabled", lambda: False)
    monkeypatch.setattr("mydive.desktop.settings_dialog.set_autostart", lambda *args, **kwargs: None)
