import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication  # noqa: E402

from mydive.desktop.hotkey import (  # noqa: E402
    MOD_ALT,
    MOD_CONTROL,
    MOD_SHIFT,
    MOD_WIN,
    GlobalHotkeyMonitor,
    parse_hotkey,
)


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def test_parse_hotkey():
    assert parse_hotkey("ctrl+alt+m") == (MOD_CONTROL | MOD_ALT, ord("M"))
    assert parse_hotkey("Ctrl + Shift + Space") == (MOD_CONTROL | MOD_SHIFT, 0x20)
    assert parse_hotkey("win+f5") == (MOD_WIN, 0x74)
    assert parse_hotkey("alt+shift+f12") == (MOD_ALT | MOD_SHIFT, 0x7B)
    assert parse_hotkey("ctrl+enter") == (MOD_CONTROL, 0x0D)
    for bad in ("", "m", "ctrl+alt", "ctrl+a+b", "ctrl+unknown", "ctrl++"):
        with pytest.raises(ValueError):
            parse_hotkey(bad)


def test_hotkey_monitor_edge_detection(qapp):
    monitor = GlobalHotkeyMonitor("ctrl+alt+m")
    state = {0x11: False, 0x12: False, ord("M"): False}
    monitor._pressed = lambda vk: bool(state.get(vk, False))  # type: ignore[method-assign]
    fired: list[int] = []
    monitor.activated.connect(lambda: fired.append(1))

    assert monitor.poll_once() is False
    state[ord("M")] = True  # key alone without modifiers
    assert monitor.poll_once() is False
    state[0x11] = True
    state[0x12] = True
    assert monitor.poll_once() is True  # rising edge
    assert monitor.poll_once() is False  # still held
    state[ord("M")] = False
    assert monitor.poll_once() is False
    state[ord("M")] = True
    assert monitor.poll_once() is True  # second press
    assert len(fired) == 2


def test_hotkey_monitor_requires_all_modifiers(qapp):
    monitor = GlobalHotkeyMonitor("ctrl+shift+m")
    state = {0x11: True, 0x12: False, 0x10: False, ord("M"): True}
    monitor._pressed = lambda vk: bool(state.get(vk, False))  # type: ignore[method-assign]
    assert monitor.poll_once() is False
    state[0x10] = True
    assert monitor.poll_once() is True
