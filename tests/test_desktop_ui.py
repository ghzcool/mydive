"""Offscreen Qt tests for the indicator and settings dialog (no display required)."""

import os
import shutil
import time
import types
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication  # noqa: E402

from mydive.config import Config  # noqa: E402
from mydive.desktop.indicator import IndicatorWindow  # noqa: E402
from mydive.desktop.settings_dialog import SettingsDialog  # noqa: E402
from mydive.desktop.state import STATES  # noqa: E402


@pytest.fixture(scope="session")
def qapp():
    app = QApplication.instance() or QApplication([])
    return app


AUTOSTART_CALLS: list[tuple[bool, object]] = []


@pytest.fixture(autouse=True)
def _stub_autostart(monkeypatch):
    AUTOSTART_CALLS.clear()
    monkeypatch.setattr("mydive.desktop.settings_dialog.is_autostart_enabled", lambda: False)
    monkeypatch.setattr(
        "mydive.desktop.settings_dialog.set_autostart",
        lambda enabled, config_path=None: AUTOSTART_CALLS.append((enabled, config_path)),
    )
    yield


def test_indicator_renders_all_states(qapp):
    window = IndicatorWindow()
    for state in STATES:
        detail = "screenshot" if state == "acting" else ""
        window.set_state(state, detail)
        window.show()
        qapp.processEvents()
        assert window.state() == state
        assert window.detail() == detail
        pixmap = window.grab()
        assert not pixmap.isNull()
        assert window.pill_width() == 240
        assert (pixmap.width(), pixmap.height()) == (240, 46)
        window.hide()
    window.set_pill_width(320)
    assert window.pill_width() == 320
    window.set_pill_width(50)
    assert window.pill_width() == 180
    window.set_pill_width(9999)
    assert window.pill_width() == 460
    window.set_pill_width(240)
    window.set_opacity_level(0.5)
    assert window.opacity_level() == pytest.approx(0.5)
    window.set_opacity_level(5.0)
    assert window.opacity_level() == pytest.approx(1.0)
    window.show_with_fade(10)
    qapp.processEvents()
    window.fade_out(0, 10)
    window.hide_now()
    assert window.isVisible() is False
    window.set_state("acting", "opencode")
    assert window.detail() == "opencode"
    window.set_context(0.65)
    assert window.context_ratio() == pytest.approx(0.65)
    assert not window.grab().isNull()
    window.set_context(1.5)
    assert window.context_ratio() == pytest.approx(1.0)
    window.close()


def test_indicator_auto_hide_fade_hides_and_fallback_never_leaves_it_visible(qapp):
    window = IndicatorWindow()
    window.show_with_fade(0)
    qapp.processEvents()
    assert window.isVisible() is True
    window.fade_out(0, 80)
    deadline = time.monotonic() + 1.0
    while time.monotonic() < deadline and window.isVisible():
        qapp.processEvents()
        time.sleep(0.01)
    assert window.isVisible() is False
    assert window.is_fading_out() is False

    # Even if the opacity animation never reports finished, the failsafe hides the window.
    window.show_with_fade(0)
    qapp.processEvents()
    window.fade_out(0, 10000)
    assert window.is_fading_out() is True
    window._finish_fade_out()
    assert window.isVisible() is False
    assert window.is_fading_out() is False

    # A queued fade-out cancelled by a new state/show does not hide the indicator.
    window.show_with_fade(0)
    qapp.processEvents()
    window.fade_out(600, 450)
    window.cancel_fade()
    window.set_state("speaking")
    qapp.processEvents()
    assert window.isVisible() is True
    window.hide_now()
    window.close()


def test_indicator_renders_input_level_meter_and_clears_it(qapp):
    window = IndicatorWindow()
    window.set_state("listening")
    window.set_input_level(0.75)
    assert window.input_level() == pytest.approx(0.75)
    pixmap = window.grab()
    assert not pixmap.isNull()
    window.set_input_level(5.0)
    assert window.input_level() == pytest.approx(1.0)
    window.set_input_level(-1.0)
    assert window.input_level() == pytest.approx(0.0)
    # Leaving listening clears the meter, and explicit None hides it.
    window.set_state("thinking")
    assert window.input_level() is None
    window.set_state("listening")
    window.set_input_level(0.4)
    window.set_input_level(None)
    assert window.input_level() is None
    window.close()


def _temp_project(tmp_path: Path) -> Path:
    repo_root = Path(__file__).resolve().parents[1]
    for name in ("config.toml", ".env.example"):
        source = repo_root / name
        if source.is_file():
            shutil.copy(source, tmp_path / name)
    if not (tmp_path / "config.toml").is_file():
        (tmp_path / "config.toml").write_text('[llm]\nactive = "opencode"\n', encoding="utf-8")
    (tmp_path / ".env").write_text("# local\nOPENCODE_API_KEY=old-key\n", encoding="utf-8")
    return tmp_path


def test_desktop_controller_suppresses_notifications_when_disabled(tmp_path: Path):
    from types import SimpleNamespace

    from mydive.desktop.app import DesktopController

    shown: list[object] = []
    controller = SimpleNamespace(
        cfg=Config({"desktop": {"notifications": False}}, tmp_path),
        tray=SimpleNamespace(showMessage=lambda *args: shown.append(("tray", args))),
        companion=SimpleNamespace(publish_notification=lambda text: shown.append(("companion", text))),
        activity=SimpleNamespace(add=lambda line: None),
        _icon=lambda state: None,
    )
    controller._notifications_enabled = lambda: DesktopController._notifications_enabled(controller)
    controller._show_tray_message = lambda *args: DesktopController._show_tray_message(controller, *args)
    DesktopController._show_tray_message(controller, "MyDive", "скрыто", None, 1000)
    DesktopController._on_notification(controller, "фоновая задача")
    assert shown == []

    controller.cfg = Config({"desktop": {"notifications": True}}, tmp_path)
    DesktopController._show_tray_message(controller, "MyDive", "видно", None, 1000)
    DesktopController._on_notification(controller, "фоновая задача")
    assert len(shown) == 3
    assert shown[0][0] == "tray" and shown[1][0] == "companion" and shown[2][0] == "tray"


def test_settings_dialog_saves_selected_modules(qapp, tmp_path: Path, monkeypatch):
    project = _temp_project(tmp_path)
    config_path = project / "config.toml"
    for key in ("OPENCODE_API_KEY", "LOCAL_LLM_API_KEY", "OPENAI_API_KEY"):
        monkeypatch.setenv(key, "")
    cfg = Config.load(config_path)
    dialog = SettingsDialog(cfg, config_path)
    from PySide6.QtCore import Qt

    assert dialog.windowFlags() & Qt.WindowType.WindowMinimizeButtonHint

    # Switch providers via the combo boxes.
    dialog._llm_combo.setCurrentIndex(dialog._llm_combo.findData("local"))
    dialog._stt_combo.setCurrentIndex(dialog._stt_combo.findData("openai"))
    dialog._tts_combo.setCurrentIndex(dialog._tts_combo.findData("voxcpm2"))
    assert dialog._llm_stack.currentIndex() == dialog._llm_combo.currentIndex()

    dialog._llm_pages["local"]["model"].setCurrentText("my-local-model")
    dialog._llm_pages["local"]["base_url"].setCurrentText("http://127.0.0.1:9999/v1")
    stt_model = dialog._stt_pages["openai"]["model"]
    stt_model.setCurrentIndex(stt_model.findData("gpt-4o-transcribe"))
    dialog._stt_pages["openai"]["base_url"].setCurrentText("https://stt.example/v1")
    dialog._tts_pages["voxcpm2"]["script_path"].setCurrentText("C:/vox/speak.ps1")
    dialog._tts_pages["voxcpm2"]["mode"].setCurrentIndex(dialog._tts_pages["voxcpm2"]["mode"].findData("design"))
    dialog._tts_pages["voxcpm2"]["description"].setText("Calm voice")
    dialog._speak_replies.setChecked(False)
    dialog._silence_ms.setValue(1500)
    dialog._start_timeout_s.setValue(4.5)
    dialog._wake_phrase.setText("Джарвис")
    dialog._wake_aliases.setText("джарвис, jarvis")
    dialog._autostart.setChecked(True)
    dialog._pause_hotkey.setText("Ctrl+Shift+Space")
    dialog._wake_phrase.setText("Джарвис")
    dialog._context_window.setValue(64000)
    dialog._compact_ratio.setValue(80)
    dialog._max_steps.setValue(55)
    dialog._reasoning_effort.setCurrentIndex(dialog._reasoning_effort.findData("high"))
    dialog._wake_phrase.setText("Джарвис")
    dialog._indicator_width.setValue(280)
    dialog._indicator_opacity.setValue(70)
    dialog._indicator_enabled.setChecked(False)
    dialog._indicator_auto_hide.setChecked(False)
    dialog._desktop_notifications.setChecked(False)

    keys = {(cat, prov, env): edit for cat, prov, env, edit in dialog._key_fields}
    keys[("llm", "local", "LOCAL_LLM_API_KEY")].setText("local-secret")
    keys[("stt", "openai", "OPENAI_API_KEY")].setText("openai-secret")

    # Validation passes and saves without showing modal dialogs.
    updates, env_updates = dialog._collect()
    assert dialog._validate(updates) is None
    dialog.accept()

    saved = Config.load(config_path)
    assert saved.get("llm.active") == "local"
    assert saved.get("llm.local.model") == "my-local-model"
    assert saved.get("llm.local.base_url") == "http://127.0.0.1:9999/v1"
    assert saved.get("stt.active") == "openai"
    assert saved.get("stt.openai.model") == "gpt-4o-transcribe"
    assert saved.get("tts.active") == "voxcpm2"
    assert saved.get("tts.voxcpm2.script_path") == "C:/vox/speak.ps1"
    assert saved.get("tts.voxcpm2.mode") == "design"
    assert saved.get("tts.voxcpm2.description") == "Calm voice"
    assert saved.get("voice.speak_replies") is False
    assert saved.get("audio.silence_ms") == 1500
    assert saved.get("audio.start_timeout_s") == 4.5
    assert saved.get("wake.vosk.phrase") == "Джарвис"
    assert saved.get("wake.vosk.aliases") == ["джарвис", "jarvis"]
    assert saved.get("desktop.pause_hotkey") == "ctrl+shift+space"
    assert saved.get("llm.context_window_tokens") == 64000
    assert saved.get("llm.compact_at_ratio") == 0.8
    assert saved.get("desktop.indicator_width") == 280
    assert saved.get("desktop.indicator_opacity") == 0.7
    assert saved.get("desktop.indicator_enabled") is False
    assert saved.get("desktop.indicator_auto_hide") is False
    assert saved.get("desktop.notifications") is False
    assert saved.get("llm.max_steps") == 55
    assert saved.get("llm.reasoning_effort") == "high"

    env_text = (project / ".env").read_text(encoding="utf-8")
    assert "LOCAL_LLM_API_KEY=local-secret" in env_text
    assert "OPENAI_API_KEY=openai-secret" in env_text
    assert "OPENCODE_API_KEY=old-key" in env_text
    assert env_updates["LOCAL_LLM_API_KEY"] == "local-secret"
    # New keys are applied to the process environment too.
    assert os.environ["LOCAL_LLM_API_KEY"] == "local-secret"
    assert AUTOSTART_CALLS == [(True, config_path)]
    dialog.close()


def test_settings_indicator_show_and_smooth_fade_checkboxes_are_separate(qapp, tmp_path: Path):
    project = _temp_project(tmp_path)
    config_path = project / "config.toml"
    cfg = Config.load(config_path)
    dialog = SettingsDialog(cfg, config_path)
    assert dialog._indicator_enabled.isChecked() is True
    assert dialog._indicator_auto_hide.isChecked() is True
    assert dialog._indicator_auto_hide.isEnabled() is True
    dialog._indicator_enabled.setChecked(False)
    assert dialog._indicator_auto_hide.isEnabled() is False
    assert dialog._indicator_auto_hide.isChecked() is True
    updates, _env = dialog._collect()
    assert updates["desktop"]["indicator_enabled"] is False
    assert updates["desktop"]["indicator_auto_hide"] is True
    dialog._indicator_enabled.setChecked(True)
    dialog._indicator_auto_hide.setChecked(False)
    updates, _env = dialog._collect()
    assert updates["desktop"]["indicator_enabled"] is True
    assert updates["desktop"]["indicator_auto_hide"] is False
    dialog.close()


def test_indicator_visibility_setting_migrates_legacy_qsettings_and_persists(tmp_path: Path):
    from mydive.desktop.app import DesktopController

    class FakeQSettings:
        def __init__(self, values):
            self.values = dict(values)
            self.saved = {}

        def value(self, key, default=None):
            return self.values.get(key, default)

        def setValue(self, key, value):
            self.saved[key] = value
            self.values[key] = value

    class FakeActivity:
        def add(self, line):
            pass

    def make_controller(cfg, qsettings):
        controller = types.SimpleNamespace(
            cfg=cfg,
            config_path=config_path,
            qsettings=qsettings,
            activity=FakeActivity(),
        )
        for name in (
            "_config_has_indicator_enabled",
            "_persist_indicator_enabled",
            "_migrate_legacy_indicator_visibility",
        ):
            setattr(controller, name, getattr(DesktopController, name).__get__(controller, object))
        return controller

    config_path = tmp_path / "config.toml"
    config_path.write_text('[desktop]\nlanguage = "ru"\n', encoding="utf-8")
    cfg = Config.load(config_path)
    controller = make_controller(cfg, FakeQSettings({"indicator_visible": False}))
    DesktopController._migrate_legacy_indicator_visibility(controller)
    assert cfg.get("desktop.indicator_enabled") is False
    assert Config.load(config_path).get("desktop.indicator_enabled") is False

    # An explicit config value wins over the legacy QSettings key.
    config_path.write_text("[desktop]\nindicator_enabled = true\n", encoding="utf-8")
    cfg2 = Config.load(config_path)
    controller2 = make_controller(cfg2, FakeQSettings({"indicator_visible": False}))
    DesktopController._migrate_legacy_indicator_visibility(controller2)
    assert cfg2.get("desktop.indicator_enabled") is True
    assert Config.load(config_path).get("desktop.indicator_enabled") is True


def test_settings_tool_supports_indicator_visibility_and_fade(tmp_path: Path):
    from mydive.tools.settings import SettingsTool

    config_path = tmp_path / "config.toml"
    config_path.write_text(
        "[desktop]\nindicator_enabled = true\nindicator_auto_hide = true\n",
        encoding="utf-8",
    )
    tool = SettingsTool({"_root": str(tmp_path), "_config_path": "config.toml"})
    result = tool.run(
        action="set",
        changes={
            "desktop.indicator_enabled": False,
            "desktop.indicator_auto_hide": False,
        },
    )
    assert not result.is_error
    saved = Config.load(config_path)
    assert saved.get("desktop.indicator_enabled") is False
    assert saved.get("desktop.indicator_auto_hide") is False
    summary = tool.run(action="get").text
    assert "indicator_enabled" in summary
    assert "indicator_auto_hide" in summary


def test_settings_speech_tab_merges_recognition_pages_and_tinyasr(qapp, tmp_path: Path, monkeypatch):
    project = _temp_project(tmp_path)
    config_path = project / "config.toml"
    starts: list[tuple[Any, str, str]] = []
    states: dict[str, dict[str, Any]] = {}

    def fake_state(root, model, language=""):
        if model in states:
            return dict(states[model])
        return {"state": "missing", "downloaded": 0, "total": 100, "error": ""}

    monkeypatch.setattr("mydive.desktop.settings_dialog.tinyasr_download_state", fake_state)
    monkeypatch.setattr(
        "mydive.desktop.settings_dialog.start_tinyasr_download",
        lambda root, model, language="": starts.append((root, str(model), str(language)))
        or {"state": "downloading"},
    )
    cfg = Config.load(config_path)
    dialog = SettingsDialog(cfg, config_path)
    tab_names = [dialog.tabs.tabText(i) for i in range(dialog.tabs.count())]
    assert "Распознавание речи" in tab_names
    assert "Пробуждение и голос" not in tab_names
    assert len(tab_names) == 9
    dialog.select_tab("voice")
    assert dialog.tabs.currentIndex() == 1
    tab_widget = dialog.tabs.currentWidget().widget()
    for widget in (
        dialog._stt_combo,
        dialog._listening_mode,
        dialog._wake_phrase,
        dialog._wake_model_path,
        dialog._voice_language,
    ):
        assert tab_widget.isAncestorOf(widget)
    assert not hasattr(dialog, "_continuous_whisper_model")

    assert dialog._stt_combo.findData("tinyasr") >= 0
    assert dialog._wake_model_path.isEnabled() is True
    dialog._stt_combo.setCurrentIndex(dialog._stt_combo.findData("tinyasr"))
    assert dialog._wake_model_path.isEnabled() is False
    assert dialog._wake_phrase.isEnabled() is True
    assert "TinyASR" in dialog._wake_models_note.text()
    assert starts and starts[-1][1] == "en-ru-uk" and starts[-1][2] == "ru"
    assert dialog._tinyasr_language_combo.currentData() == "ru"
    dialog._tinyasr_model_combo.setCurrentIndex(dialog._tinyasr_model_combo.findData("fr-de"))
    assert dialog._tinyasr_language_combo.currentData() == "fr"
    assert "de" in [dialog._tinyasr_language_combo.itemData(i) for i in range(dialog._tinyasr_language_combo.count())]
    dialog._tinyasr_language_combo.setCurrentIndex(dialog._tinyasr_language_combo.findData("de"))
    dialog._tinyasr_threads_spin.setValue(3)
    updates, _env = dialog._collect()
    assert updates["stt"]["active"] == "tinyasr"
    assert updates["stt"]["tinyasr"] == {"model": "fr-de", "language": "de", "threads": 3}
    assert dialog._validate(updates) is None

    states["fr-de"] = {"state": "downloading", "downloaded": 50, "total": 100, "error": ""}
    dialog._update_tinyasr_status()
    assert "50%" in dialog._tinyasr_status_label.text()
    assert dialog._tinyasr_progress.value() == 50
    states["fr-de"] = {"state": "ready", "downloaded": 42000000, "total": 42000000, "error": ""}
    dialog._update_tinyasr_status()
    assert "готова" in dialog._tinyasr_status_label.text().lower()

    dialog.accept()
    saved = Config.load(config_path)
    assert saved.get("stt.active") == "tinyasr"
    assert saved.get("stt.tinyasr.model") == "fr-de"
    assert saved.get("stt.tinyasr.language") == "de"
    assert saved.get("stt.tinyasr.threads") == 3
    dialog._whisper_timer.stop()
    dialog._tinyasr_timer.stop()
    dialog.close()


def test_settings_tool_supports_tinyasr(tmp_path: Path):
    from mydive.tools.settings import SettingsTool

    config_path = tmp_path / "config.toml"
    config_path.write_text('[stt]\nactive = "local_whisper"\n', encoding="utf-8")
    tool = SettingsTool({"_root": str(tmp_path), "_config_path": "config.toml"})
    result = tool.run(
        action="set",
        changes={
            "stt.active": "tinyasr",
            "stt.tinyasr.model": "en-ru-uk",
            "stt.tinyasr.language": "ru",
            "stt.tinyasr.threads": 2,
        },
    )
    assert not result.is_error
    saved = Config.load(config_path)
    assert saved.get("stt.active") == "tinyasr"
    assert saved.get("stt.tinyasr.model") == "en-ru-uk"
    assert saved.get("stt.tinyasr.language") == "ru"
    assert saved.get("stt.tinyasr.threads") == 2
    summary = tool.run(action="get").text
    assert "tinyasr" in summary


def test_settings_dialog_validation_and_tts_pages(qapp, tmp_path: Path):
    project = _temp_project(tmp_path)
    config_path = project / "config.toml"
    cfg = Config.load(config_path)
    dialog = SettingsDialog(cfg, config_path)

    dialog._tts_combo.setCurrentIndex(dialog._tts_combo.findData("sapi"))
    sapi_combo = dialog._tts_pages["sapi"]["voice"]
    sapi_values = [sapi_combo.itemData(i) for i in range(sapi_combo.count())]
    target_voice = next((v for v in sapi_values if v and "Irina" in str(v)), sapi_values[-1])
    sapi_combo.setCurrentIndex(sapi_combo.findData(target_voice))
    updates, _env = dialog._collect()
    assert dialog._validate(updates) is None
    saved_tts = updates["tts"]
    assert saved_tts["active"] == "sapi"
    assert saved_tts["sapi"]["voice"] == target_voice

    # Piper fast local TTS page (voice is a select with known voices).
    dialog._tts_combo.setCurrentIndex(dialog._tts_combo.findData("piper"))
    piper_voice = dialog._tts_pages["piper"]["voice"]
    piper_voice.setCurrentIndex(piper_voice.findData("ru_RU-dmitri-medium"))
    dialog._tts_pages["piper"]["model_dir"].setCurrentText("models/piper")
    updates, _env = dialog._collect()
    assert dialog._validate(updates) is None
    assert updates["tts"]["active"] == "piper"
    assert updates["tts"]["piper"]["voice"] == "ru_RU-dmitri-medium"
    dialog._tts_pages["piper"]["model_dir"].setCurrentText("")
    updates, _env = dialog._collect()
    assert dialog._validate(updates) is not None
    dialog._tts_pages["piper"]["model_dir"].setCurrentText("models/piper")
    dialog._tts_pages["piper"]["voice"].setCurrentIndex(piper_voice.findData("ru_RU-irina-medium"))
    dialog._tts_combo.setCurrentIndex(dialog._tts_combo.findData("sapi"))

    # Invalid active provider is rejected by validation.
    dialog._llm_pages["local"]["base_url"].setEditText("")
    dialog._llm_combo.setCurrentIndex(dialog._llm_combo.findData("local"))
    updates, _env = dialog._collect()
    assert dialog._validate(updates) is not None

    # Clearing the wake phrase is rejected.
    dialog._wake_phrase.setText("")
    dialog._llm_pages["local"]["base_url"].setCurrentText("http://x/v1")
    updates, _env = dialog._collect()
    assert dialog._validate(updates) is not None

    # Invalid hotkey is rejected; empty disables the hotkey and is valid.
    dialog._wake_phrase.setText("алиса")
    dialog._pause_hotkey.setText("ctrl+alt+")
    updates, _env = dialog._collect()
    assert "горячая" in (dialog._validate(updates) or "").lower()
    dialog._pause_hotkey.setText("")
    updates, _env = dialog._collect()
    assert dialog._validate(updates) is None
    assert updates["desktop"]["pause_hotkey"] == ""
    dialog.close()


def test_settings_dialog_changing_wake_phrase_replaces_default_alias(qapp, tmp_path: Path):
    project = _temp_project(tmp_path)
    config_path = project / "config.toml"
    cfg = Config.load(config_path)
    dialog = SettingsDialog(cfg, config_path)
    try:
        assert dialog._wake_phrase.text() == "компьютер"
        assert dialog._wake_aliases.text() == "компьютер"
        # The user edits only the phrase field; the untouched old default alias
        # must be replaced so the previous wake phrase no longer lingers.
        dialog._wake_phrase.setText("пятница")
        updates, _env = dialog._collect()
        assert dialog._validate(updates) is None
        assert updates["wake"]["vosk"]["phrase"] == "пятница"
        assert updates["wake"]["vosk"]["aliases"] == ["пятница"]
    finally:
        dialog.close()


def test_settings_dialog_wake_model_presets_and_status(qapp, tmp_path: Path, monkeypatch):
    project = _temp_project(tmp_path)
    config_path = project / "config.toml"
    cfg = Config.load(config_path)
    dialog = SettingsDialog(cfg, config_path)
    try:
        combo = dialog._wake_model_path
        choices = [combo.itemText(i) for i in range(combo.count())]
        assert "models/vosk-model-small-ru-0.22" in choices
        assert "models/vosk-model-ru-0.22" in choices
        assert "models/vosk-model-ru-0.42" in choices
        combo.setCurrentText("models/vosk-model-ru-0.42")
        dialog._update_wake_model_status()
        assert "не найдена" in dialog._wake_model_status.text().lower()
        updates, _env = dialog._collect()
        assert updates["wake"]["vosk"]["model_path"] == "models/vosk-model-ru-0.42"
        assert dialog._validate(updates) is None

        started: list[str] = []
        monkeypatch.setattr(
            "mydive.desktop.settings_dialog.start_wake_model_download",
            lambda cfg_arg, chosen: started.append(str(chosen)),
        )
        dialog._start_wake_model_download()
        assert started == ["models/vosk-model-ru-0.42"]

        target = project / "models" / "vosk-model-ru-0.42"
        (target / "conf").mkdir(parents=True)
        dialog._update_wake_model_status()
        assert "установлена" in dialog._wake_model_status.text().lower()
        assert not dialog._wake_download_button.isEnabled()
    finally:
        dialog.close()
