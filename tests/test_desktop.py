import threading
import time
from pathlib import Path

from mydive.config import Config
from mydive.desktop.service import AssistantService
from mydive.desktop.settings_store import save_settings, update_env_file
from mydive.desktop.state import STATES, display_text, state_info


# --- state labels -------------------------------------------------------

def test_state_labels():
    assert display_text("waiting_wake") == "Жду «Алиса»"
    assert display_text("waiting_wake", "", "джарвис") == "Жду «Джарвис»"
    assert display_text("waiting_wake", "", "  мой  ассистент ") == "Жду «Мой ассистент»"
    assert display_text("listening") == "Слушаю…"
    assert display_text("thinking") == "Думаю…"
    assert display_text("acting") == "Выполняю…"
    assert display_text("acting", "screenshot") == "Выполняю: снимок экрана"
    assert display_text("acting", "opencode") == "Выполняю: OpenCode"
    assert display_text("paused") == "Пауза"
    assert display_text("unknown_state") == "Жду «Алиса»"
    assert display_text("error", "x" * 100).startswith("Ошибка: ")
    assert len(display_text("error", "x" * 100)) <= 70
    assert state_info("thinking")["color"].startswith("#")
    for name in ("waiting_wake", "listening", "thinking", "acting", "speaking", "paused", "error"):
        assert name in STATES


# --- settings persistence ----------------------------------------------

def test_update_env_file_preserves_and_updates(tmp_path: Path):
    env = tmp_path / ".env"
    env.write_text("# comment\nOPENCODE_API_KEY=old\nOTHER=keep\n", encoding="utf-8")
    update_env_file(env, {"OPENCODE_API_KEY": "new", "OPENROUTER_API_KEY": "r"})
    lines = env.read_text(encoding="utf-8").splitlines()
    assert "# comment" in lines
    assert "OPENCODE_API_KEY=new" in lines
    assert "OTHER=keep" in lines
    assert "OPENROUTER_API_KEY=r" in lines
    assert not any(line.startswith("OPENCODE_API_KEY=old") for line in lines)


def test_save_settings_preserves_comments_and_other_sections(tmp_path: Path):
    config = tmp_path / "config.toml"
    config.write_text(
        "# top comment\n"
        "[llm]\n"
        'active = "opencode"  # keep inline\n'
        "max_steps = 12\n"
        "\n[llm.opencode]\n"
        'model = "old-model"\n'
        'base_url = "https://old"\n'
        "\n[custom]\n"
        'value = "untouched"\n',
        encoding="utf-8",
    )
    env = tmp_path / ".env"
    env.write_text("OPENCODE_API_KEY=old\n", encoding="utf-8")

    updates = {
        "llm": {
            "active": "openrouter",
            "opencode": {"model": "new-model", "base_url": "https://new", "api_key_env": "OPENCODE_API_KEY"},
            "openrouter": {"model": "or-model", "base_url": "https://or", "api_key_env": "OPENROUTER_API_KEY"},
        },
        "tts": {"active": "sapi", "sapi": {"voice": "Irina"}},
    }
    save_settings(config, updates, env, {"OPENCODE_API_KEY": "fresh", "OPENROUTER_API_KEY": "or-key"})

    text = config.read_text(encoding="utf-8")
    assert "# top comment" in text
    assert "# keep inline" in text
    cfg = Config.load(config)
    assert cfg.get("llm.active") == "openrouter"
    assert cfg.get("llm.max_steps") == 12
    assert cfg.get("llm.opencode.model") == "new-model"
    assert cfg.get("llm.openrouter.model") == "or-model"
    assert cfg.get("tts.active") == "sapi"
    assert cfg.get("tts.sapi.voice") == "Irina"
    assert cfg.get("custom.value") == "untouched"
    env_text = env.read_text(encoding="utf-8")
    assert "OPENCODE_API_KEY=fresh" in env_text and "OPENROUTER_API_KEY=or-key" in env_text


def test_save_settings_ignores_blank_env_updates(tmp_path: Path):
    config = tmp_path / "config.toml"
    config.write_text("[llm]\nactive = \"opencode\"\n", encoding="utf-8")
    env = tmp_path / ".env"
    env.write_text("OPENCODE_API_KEY=keep\n", encoding="utf-8")
    save_settings(config, {"llm": {"active": "local"}}, env, {"OPENCODE_API_KEY": "   ", "NEW_KEY": ""})
    assert "OPENCODE_API_KEY=keep" in env.read_text(encoding="utf-8")


# --- background service ------------------------------------------------

class FakeAssistant:
    def __init__(self, should_continue, on_state, script):
        self.should_continue = should_continue
        self.on_state = on_state
        self.script = list(script)
        self.calls = 0

    def run_once(self):
        if not self.should_continue():
            return False
        self.calls += 1
        self.on_state("waiting_wake", "")
        item = self.script.pop(0) if self.script else ("idle", 0.02)
        if isinstance(item, tuple) and item[0] == "sleep":
            time.sleep(item[1])
        elif isinstance(item, tuple) and item[0] == "state":
            self.on_state(item[1], item[2])
        return True

    def notify(self, text):
        pass


def _wait_until(predicate, timeout=3.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


def test_service_runs_pause_resume_stop(tmp_path: Path):
    states: list[tuple[str, str]] = []
    factory_calls: list[dict] = []
    mic_levels: list[float | None] = []

    def factory(cfg, **kwargs):
        factory_calls.append(kwargs)
        return FakeAssistant(kwargs["should_continue"], kwargs["on_state"], [])

    cfg = Config({}, tmp_path)
    service = AssistantService(
        cfg,
        on_state=lambda s, d="": states.append((s, d)),
        on_mic_level=mic_levels.append,
        assistant_factory=factory,
    )
    service.start()
    try:
        assert _wait_until(lambda: len(states) >= 2)
        service.pause()
        assert service.is_paused
        assert ("paused", "") in states
        time.sleep(0.15)
        count_after_pause = len(states)
        # While paused, only "paused" state emissions may happen.
        assert all(s == "paused" for s, _ in states[count_after_pause - 1 :])
        service.resume()
        assert not service.is_paused
        assert _wait_until(lambda: any(s == "waiting_wake" for s, _ in states[count_after_pause:]))
    finally:
        service.stop()
    assert not service.is_running
    assert factory_calls and callable(factory_calls[0]["should_continue"])
    assert callable(factory_calls[0]["on_mic_level"])


def test_service_start_error_reports_state_and_error(tmp_path: Path):
    states: list[tuple[str, str]] = []
    errors: list[str] = []

    def factory(cfg, **kwargs):
        raise RuntimeError("missing model")

    service = AssistantService(
        Config({}, tmp_path),
        on_state=lambda s, d="": states.append((s, d)),
        on_error=errors.append,
        assistant_factory=factory,
    )
    service.start()
    assert _wait_until(lambda: bool(errors))
    assert states[-1][0] == "error"
    assert "missing model" in states[-1][1]
    assert errors and "missing model" in errors[0]
    service.stop()
    assert not service.is_running


def test_service_reloads_when_settings_change_requested(tmp_path: Path):
    created: list[Path] = []

    class ReloadingAssistant(FakeAssistant):
        def __init__(self, cfg, kwargs):
            super().__init__(kwargs["should_continue"], kwargs["on_state"], [])
            self.reload_requested = False
            self.cfg = cfg
            self.closed = False

        def run_once(self):
            self.reload_requested = True
            return True

        def close(self):
            self.closed = True

    instances: list[ReloadingAssistant] = []

    def factory(cfg, **kwargs):
        created.append(cfg.root)
        inst = ReloadingAssistant(cfg, kwargs)
        instances.append(inst)
        return inst

    service = AssistantService(Config({}, tmp_path), assistant_factory=factory)
    service.start()
    try:
        assert _wait_until(lambda: len(created) >= 2)
        assert instances[0].closed is True
    finally:
        service.stop()


def test_service_mute_state_updates_assistant_and_persists_across_restart(tmp_path: Path):
    created: list[FakeAssistant] = []

    class MuteAssistant(FakeAssistant):
        def __init__(self, should_continue, on_state, script):
            super().__init__(should_continue, on_state, script)
            self.muted = False
            self.mute_calls: list[bool] = []

        def set_muted(self, value):
            self.muted = bool(value)
            self.mute_calls.append(self.muted)

        def run_once(self):
            if not self.should_continue():
                return False
            time.sleep(0.02)
            return True

        def close(self):
            pass

    def factory(cfg, **kwargs):
        inst = MuteAssistant(kwargs["should_continue"], kwargs["on_state"], [])
        created.append(inst)
        return inst

    service = AssistantService(Config({}, tmp_path / "a"), assistant_factory=factory)
    service.start()
    try:
        assert _wait_until(lambda: len(created) == 1)
        assert service.is_muted is False
        assert service.set_muted(True) is True
        assert service.is_muted is True
        assert _wait_until(lambda: created[0].muted)
        service.restart(Config({}, tmp_path / "b"))
        assert _wait_until(lambda: len(created) == 2)
        assert _wait_until(lambda: created[1].muted)
        assert service.toggle_muted() is False
        assert service.is_muted is False
        assert _wait_until(lambda: not created[1].muted)
    finally:
        service.stop()
    assert not service.is_running


def test_service_reload_calls_on_config_reloaded(tmp_path: Path):
    config_path = tmp_path / "config.toml"
    config_path.write_text("[desktop]\nindicator_enabled = true\n", encoding="utf-8")
    reloads: list[bool] = []
    created: list[object] = []

    class ReloadingAssistant:
        def __init__(self, should_continue):
            self.should_continue = should_continue
            self.reload_requested = False

        def run_once(self):
            if not self.should_continue():
                return False
            self.reload_requested = True
            return True

        def close(self):
            pass

    def factory(cfg, **kwargs):
        inst = ReloadingAssistant(kwargs["should_continue"])
        created.append(inst)
        return inst

    service = AssistantService(
        Config.load(config_path),
        on_config_reloaded=lambda: reloads.append(True),
        assistant_factory=factory,
    )
    service.start()
    try:
        assert _wait_until(lambda: len(created) >= 2)
        assert reloads
    finally:
        service.stop()


def test_service_restart_uses_new_config(tmp_path: Path):
    created: list[Path] = []

    def factory(cfg, **kwargs):
        created.append(cfg.root)
        return FakeAssistant(kwargs["should_continue"], kwargs["on_state"], [])

    service = AssistantService(Config({}, tmp_path / "a"), assistant_factory=factory)
    service.start()
    try:
        assert _wait_until(lambda: len(created) == 1)
        service.restart(Config({}, tmp_path / "b"))
        assert _wait_until(lambda: len(created) == 2)
        assert created == [tmp_path / "a", tmp_path / "b"]
        assert service.is_running
    finally:
        service.stop()
