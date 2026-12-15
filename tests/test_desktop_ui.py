"""Offscreen Qt tests for the indicator and settings dialog (no display required)."""

import os
import shutil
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
        assert (pixmap.width(), pixmap.height()) == (300, 46)
        window.hide()
    window.set_state("acting", "opencode")
    assert window.detail() == "opencode"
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


def test_settings_dialog_saves_selected_modules(qapp, tmp_path: Path, monkeypatch):
    project = _temp_project(tmp_path)
    config_path = project / "config.toml"
    for key in ("OPENCODE_API_KEY", "LOCAL_LLM_API_KEY", "OPENAI_API_KEY"):
        monkeypatch.setenv(key, "")
    cfg = Config.load(config_path)
    dialog = SettingsDialog(cfg, config_path)

    # Switch providers via the combo boxes.
    dialog._llm_combo.setCurrentIndex(dialog._llm_combo.findData("local"))
    dialog._stt_combo.setCurrentIndex(dialog._stt_combo.findData("openai"))
    dialog._tts_combo.setCurrentIndex(dialog._tts_combo.findData("voxcpm2"))
    assert dialog._llm_stack.currentIndex() == dialog._llm_combo.currentIndex()

    dialog._llm_pages["local"]["model"].setText("my-local-model")
    dialog._llm_pages["local"]["base_url"].setText("http://127.0.0.1:9999/v1")
    dialog._stt_pages["openai"]["model"].setText("whisper-large")
    dialog._stt_pages["openai"]["base_url"].setText("https://stt.example/v1")
    dialog._tts_pages["voxcpm2"]["script_path"].setText("C:/vox/speak.ps1")
    dialog._tts_pages["voxcpm2"]["mode"].setCurrentIndex(dialog._tts_pages["voxcpm2"]["mode"].findData("design"))
    dialog._tts_pages["voxcpm2"]["description"].setText("Calm voice")
    dialog._speak_replies.setChecked(False)
    dialog._silence_ms.setValue(1500)
    dialog._start_timeout_s.setValue(4.5)
    dialog._wake_phrase.setText("Джарвис")
    dialog._wake_aliases.setText("джарвис, jarvis")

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
    assert saved.get("stt.openai.model") == "whisper-large"
    assert saved.get("tts.active") == "voxcpm2"
    assert saved.get("tts.voxcpm2.script_path") == "C:/vox/speak.ps1"
    assert saved.get("tts.voxcpm2.mode") == "design"
    assert saved.get("tts.voxcpm2.description") == "Calm voice"
    assert saved.get("voice.speak_replies") is False
    assert saved.get("audio.silence_ms") == 1500
    assert saved.get("audio.start_timeout_s") == 4.5
    assert saved.get("wake.vosk.phrase") == "Джарвис"
    assert saved.get("wake.vosk.aliases") == ["джарвис", "jarvis"]

    env_text = (project / ".env").read_text(encoding="utf-8")
    assert "LOCAL_LLM_API_KEY=local-secret" in env_text
    assert "OPENAI_API_KEY=openai-secret" in env_text
    assert "OPENCODE_API_KEY=old-key" in env_text
    assert env_updates["LOCAL_LLM_API_KEY"] == "local-secret"
    # New keys are applied to the process environment too.
    assert os.environ["LOCAL_LLM_API_KEY"] == "local-secret"
    dialog.close()


def test_settings_dialog_validation_and_tts_pages(qapp, tmp_path: Path):
    project = _temp_project(tmp_path)
    config_path = project / "config.toml"
    cfg = Config.load(config_path)
    dialog = SettingsDialog(cfg, config_path)

    dialog._tts_combo.setCurrentIndex(dialog._tts_combo.findData("sapi"))
    dialog._tts_pages["sapi"]["voice"].setText("Irina")
    updates, _env = dialog._collect()
    assert dialog._validate(updates) is None
    saved_tts = updates["tts"]
    assert saved_tts["active"] == "sapi"
    assert saved_tts["sapi"]["voice"] == "Irina"

    # Invalid active provider is rejected by validation.
    dialog._llm_pages["local"]["base_url"].setText("")
    dialog._llm_combo.setCurrentIndex(dialog._llm_combo.findData("local"))
    updates, _env = dialog._collect()
    assert dialog._validate(updates) is not None

    # Clearing the wake phrase is rejected.
    dialog._wake_phrase.setText("")
    dialog._llm_pages["local"]["base_url"].setText("http://x/v1")
    updates, _env = dialog._collect()
    assert dialog._validate(updates) is not None
    dialog.close()
