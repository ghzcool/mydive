from mydive.tools.base import ToolRegistry, ToolResult
from mydive.tools.input_queue import InputQueueTool


class FakeMouse:
    def __init__(self, fail_on=None):
        self.calls = []
        self.fail_on = fail_on

    def run(self, action, **kwargs):
        self.calls.append((action, kwargs))
        if self.fail_on == action:
            return ToolResult(text="mouse failed", is_error=True)
        return ToolResult(text=f"mouse {action} ok")


class FakeKeyboard:
    def __init__(self, fail_on=None):
        self.calls = []
        self.fail_on = fail_on

    def run(self, action, **kwargs):
        self.calls.append((action, kwargs))
        if self.fail_on == action:
            raise RuntimeError("keyboard boom")
        return ToolResult(text=f"keyboard {action} ok")


def test_input_queue_runs_ordered_sequence_in_one_call():
    tool = InputQueueTool({})
    mouse, keyboard = FakeMouse(), FakeKeyboard()
    tool._mouse, tool._keyboard = mouse, keyboard
    result = tool.run(
        actions=[
            {"action": "click", "x": 100, "y": 200},
            {"action": "hotkey", "keys": ["ctrl", "a"]},
            {"action": "type", "text": "привет"},
            {"action": "press", "key": "enter"},
            {"action": "wait", "ms": 1},
            {"action": "scroll", "clicks": -3, "x": 50, "y": 60},
        ],
        delay_ms=0,
    )
    assert not result.is_error
    assert "executed 6/6 actions" in result.text
    assert mouse.calls == [("click", {"x": 100, "y": 200}), ("scroll", {"x": 50, "y": 60, "clicks": -3})]
    assert keyboard.calls == [("hotkey", {"keys": ["ctrl", "a"]}), ("type", {"text": "привет"}), ("press", {"key": "enter"})]


def test_input_queue_stop_on_error_and_continue():
    tool = InputQueueTool({})
    tool._mouse = FakeMouse(fail_on="click")
    tool._keyboard = FakeKeyboard()
    res = tool.run(actions=[{"action": "click", "x": 1, "y": 2}, {"action": "press", "key": "enter"}], delay_ms=0)
    assert res.is_error and "executed 1/2" in res.text
    assert tool._keyboard.calls == []

    tool._mouse = FakeMouse(fail_on="click")
    tool._keyboard = FakeKeyboard(fail_on="type")
    res2 = tool.run(
        actions=[
            {"action": "click", "x": 1, "y": 2},
            {"action": "type", "text": "x"},
            {"action": "press", "key": "enter"},
        ],
        delay_ms=0,
        stop_on_error=False,
    )
    assert res2.is_error and "executed 2/3" in res2.text and "errors=2" in res2.text
    assert tool._keyboard.calls[-1] == ("press", {"key": "enter"})


def test_input_queue_validation_and_cancel():
    tool = InputQueueTool({})
    for bad in ([], "nope"):
        try:
            tool.run(actions=bad)
        except ValueError:
            pass
        else:
            raise AssertionError("expected ValueError")
    res = tool.run(actions=[{"action": "bogus"}], delay_ms=0)
    assert res.is_error and "unknown action" in res.text
    import threading
    import time

    tool._mouse = FakeMouse()
    holder = {}

    def worker():
        holder["res"] = tool.run(
            actions=[{"action": "wait", "ms": 500}, {"action": "click", "x": 5, "y": 5}], delay_ms=0
        )

    thread = threading.Thread(target=worker)
    thread.start()
    time.sleep(0.05)
    tool.cancel()
    thread.join(timeout=2.0)
    assert not thread.is_alive()
    assert "cancelled" in holder["res"].text.lower()
    assert tool._mouse.calls == []


def test_input_queue_registered_in_default_registry(tmp_path):
    from mydive.config import Config
    from mydive.tools import build_default_registry

    cfg = Config.load(tmp_path / "missing.toml") if False else Config({}, tmp_path)
    reg = build_default_registry(cfg)
    assert "input_queue" in reg.names()
    assert "mouse" in reg.names() and "keyboard" in reg.names()
