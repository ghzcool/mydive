import sys
from pathlib import Path

from mydive.desktop import autostart


def test_autostart_command_dev_mode(monkeypatch, tmp_path: Path):
    monkeypatch.delattr(sys, "frozen", raising=False)
    fake_python = tmp_path / "Scripts" / "python.exe"
    fake_python.parent.mkdir(parents=True)
    fake_python.write_text("", encoding="utf-8")
    fake_pythonw = fake_python.with_name("pythonw.exe")
    fake_pythonw.write_text("", encoding="utf-8")
    monkeypatch.setattr(sys, "executable", str(fake_python))
    cfg = tmp_path / "config.toml"
    cfg.write_text("", encoding="utf-8")
    cmd = autostart.autostart_command(cfg)
    assert str(fake_pythonw) in cmd
    assert "-m mydive desktop" in cmd
    assert f'--config "{cfg.resolve()}"' in cmd


def test_autostart_command_frozen(monkeypatch, tmp_path: Path):
    exe = tmp_path / "MyDive.exe"
    exe.write_text("", encoding="utf-8")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(exe))
    assert autostart.autostart_command() == f'"{exe.resolve()}"'


def test_set_autostart_enable_disable(monkeypatch, tmp_path: Path):
    store: dict[str, str] = {}

    def fake_get(name):
        return store.get(name)

    def fake_set(name, command):
        store[name] = command

    def fake_delete(name):
        store.pop(name, None)

    monkeypatch.setattr(autostart.sys, "platform", "win32")
    monkeypatch.setattr(autostart, "_get_run_value", fake_get)
    monkeypatch.setattr(autostart, "_set_run_value", fake_set)
    monkeypatch.setattr(autostart, "_delete_run_value", fake_delete)
    monkeypatch.delenv("MYDIVE_TEST_FROZEN", raising=False)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "MyDive.exe"))

    assert autostart.is_autostart_enabled() is False
    assert autostart.get_autostart_command() is None
    autostart.set_autostart(True)
    assert autostart.AUTOSTART_NAME in store
    assert autostart.is_autostart_enabled() is True
    assert autostart.get_autostart_command() == store[autostart.AUTOSTART_NAME]
    autostart.set_autostart(False)
    assert autostart.AUTOSTART_NAME not in store
    assert autostart.is_autostart_enabled() is False
    # Deleting a missing value is harmless.
    autostart.set_autostart(False)


def test_autostart_non_windows(monkeypatch):
    monkeypatch.setattr(autostart.sys, "platform", "linux")
    assert autostart.is_autostart_enabled() is False
    try:
        autostart.set_autostart(True)
    except RuntimeError:
        pass
    else:
        raise AssertionError("expected RuntimeError on non-Windows")
