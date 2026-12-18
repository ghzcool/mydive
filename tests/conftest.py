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
