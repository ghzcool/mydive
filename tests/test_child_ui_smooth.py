"""Tests for child-session UI update coalescing (smooth indicator redraws)."""

from __future__ import annotations

import os
import threading
import types

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")

from mydive.desktop.app import DesktopController  # noqa: E402


def test_child_state_notifications_are_coalesced():
    emitted: list[int] = []

    class FakeBridge:
        def child_state_changed(self):
            pass

    bridge = types.SimpleNamespace(
        child_state_changed=types.SimpleNamespace(emit=lambda: emitted.append(1))
    )
    controller = types.SimpleNamespace(
        _child_refresh_lock=threading.Lock(),
        _child_refresh_scheduled=False,
        bridge=bridge,
    )
    for _ in range(25):
        DesktopController._notify_child_state_changed(controller)
    assert len(emitted) == 1
    # The main-thread flush clears the guard; the next update emits once again.
    controller._child_refresh_scheduled = False
    for _ in range(10):
        DesktopController._notify_child_state_changed(controller)
    assert len(emitted) == 2


def test_child_dots_set_sessions_is_idempotent():
    from PySide6.QtWidgets import QApplication

    from mydive.desktop.indicator import ChildSessionDotsWindow

    app = QApplication.instance() or QApplication([])
    dots = ChildSessionDotsWindow()
    try:
        sessions = [{"session_id": "child-1", "state": "running", "phase": "thinking"}]
        dots.set_sessions(sessions)
        app.processEvents()
        before_rects = dots.circle_rects()
        visible = dots.isVisible()
        dots.set_sessions(sessions)
        app.processEvents()
        assert dots.circle_rects() == before_rects
        assert dots.isVisible() == visible
        dots.set_sessions([])
        assert dots.isVisible() is False
    finally:
        dots.close()
