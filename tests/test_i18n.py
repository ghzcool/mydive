from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from mydive.i18n import (
    SUPPORTED_LANGUAGES,
    SUPPORTED_CODES,
    detect_system_language,
    get_language,
    resolve_ui_language,
    set_language,
    tr,
    translate_text,
)
from mydive.desktop.state import display_text


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


def test_language_resolution_supports_codes_system_locale_and_english_fallback(monkeypatch):
    assert SUPPORTED_CODES >= {"en", "ru", "es", "de", "fr", "it", "pt", "uk", "tr", "zh", "ja", "ko", "bg"}
    assert resolve_ui_language("en") == "en"
    assert resolve_ui_language("ru") == "ru"
    assert resolve_ui_language("", system_language="de") == "de"
    assert resolve_ui_language("system", system_language="es") == "es"
    # Unsupported system language falls back to English.
    assert resolve_ui_language("", system_language="xx") == "en"
    assert resolve_ui_language("unknown-code") == "en"
    monkeypatch.setenv("MYDIVE_LANGUAGE", "fr")
    assert detect_system_language() == "fr"
    monkeypatch.setenv("MYDIVE_LANGUAGE", "pt-BR")
    assert detect_system_language() == "pt"
    assert resolve_ui_language("") == "pt"
    monkeypatch.setenv("MYDIVE_LANGUAGE", "bg-BG")
    assert detect_system_language() == "bg"
    assert resolve_ui_language("") == "bg"


def test_core_ui_strings_are_translated_for_all_supported_languages():
    sample_keys = [
        "Настройки…",
        "Активные сессии",
        "Ошибка",
        "Очистить контекст",
        "Сохранить",
        "Закрыть",
        "Системный язык",
    ]
    for code, _name in SUPPORTED_LANGUAGES:
        set_language(code)
        for key in sample_keys:
            translated = tr(key)
            assert translated
            if code != "ru" and not (code == "bg" and key == "Настройки…"):
                assert translated != key, (code, key)
    set_language("zh")
    assert tr("Система") == "系统"
    set_language("en")
    assert tr("Система") == "System"
    assert tr("Настройки MyDive") == "MyDive Settings"
    assert tr("Системный язык") == "System language"
    assert translate_text("Система", "de") == "System"
    assert translate_text("Система", "zh") == "系统"
    assert translate_text("Настройки MyDive", "bg") == "Настройки на MyDive"
    assert translate_text("Система", "bg") == "Система"
    assert translate_text("Слушаю…", "bg") == "Слушам…"
    # Missing catalog entry falls back to English, then to the source string.
    assert translate_text("Система", "es") == "Sistema"
    set_language("ru")
    assert tr("Настройки MyDive") == "Настройки MyDive"
    assert translate_text("Система", "ru") == "Система"


def test_state_labels_follow_current_language():
    set_language("en")
    assert display_text("listening") == "Listening…"
    assert display_text("acting", "screenshot") == "Running: screenshot"
    assert display_text("waiting_wake", wake_phrase="компьютер") == "Waiting for “Компьютер”"
    set_language("es")
    assert display_text("listening") == "Escuchando…"
    set_language("de")
    assert display_text("thinking") == "Denke nach…"
    set_language("bg")
    assert display_text("listening") == "Слушам…"
    assert display_text("acting", "keyboard") == "Изпълнявам: клавиатура"
    set_language("ru")
    assert display_text("listening") == "Слушаю…"


def test_settings_system_tab_has_language_selector_and_saves_it(qapp, tmp_path: Path, monkeypatch):
    from mydive.config import Config
    from mydive.desktop.settings_dialog import SettingsDialog

    repo_root = Path(__file__).resolve().parents[1]
    shutil.copy(repo_root / "config.toml", tmp_path / "config.toml")
    config_path = tmp_path / "config.toml"
    text = config_path.read_text(encoding="utf-8").replace(
        'language = "ru"', 'language = "en"'
    )
    config_path.write_text(text, encoding="utf-8")
    (tmp_path / ".env").write_text("OPENCODE_API_KEY=test\n", encoding="utf-8")
    monkeypatch.setattr("mydive.desktop.settings_dialog.set_autostart", lambda *_a, **_k: None)
    monkeypatch.setattr(
        "mydive.desktop.settings_dialog.start_whisper_download", lambda *_a, **_k: None
    )
    dialog = SettingsDialog(Config.load(config_path), config_path)
    try:
        assert get_language() == "en"
        assert dialog.windowTitle() == "MyDive Settings"
        tab_names = [dialog.tabs.tabText(i) for i in range(dialog.tabs.count())]
        assert "System" in tab_names and "Speech recognition" in tab_names
        assert dialog._ui_language.currentData() == "en"
        combo_codes = {dialog._ui_language.itemData(i) for i in range(dialog._ui_language.count())}
        assert "" in combo_codes and "en" in combo_codes and "ru" in combo_codes and "zh" in combo_codes
        assert dialog._autostart.text() == "Start MyDive when signing in to Windows"
        assert dialog._screenshot_grid.text().startswith("Draw a 100 px coordinate grid")
        # System option label includes the resolved system language name.
        assert dialog._ui_language.itemText(0).startswith("System language (")

        # Switch to German and save: config gets the code and the runtime language changes.
        dialog._ui_language.setCurrentIndex(dialog._ui_language.findData("de"))
        dialog.accept()
        saved = Config.load(config_path)
        assert saved.get("desktop.language") == "de"
        assert dialog.language_changed is True
        assert get_language() == "de"
    finally:
        dialog.close()

    # A newly opened dialog is fully built in German.
    dialog2 = SettingsDialog(Config.load(config_path), config_path)
    try:
        assert get_language() == "de"
        assert dialog2.windowTitle() == "MyDive-Einstellungen"
        assert dialog2._autostart.text() == "MyDive bei der Windows-Anmeldung starten"
        tab_names = [dialog2.tabs.tabText(i) for i in range(dialog2.tabs.count())]
        assert "System" in tab_names and "Spracherkennung" in tab_names
    finally:
        dialog2.close()


def test_settings_language_validation(qapp, tmp_path: Path):
    from mydive.config import Config
    from mydive.desktop.settings_dialog import SettingsDialog

    repo_root = Path(__file__).resolve().parents[1]
    shutil.copy(repo_root / "config.toml", tmp_path / "config.toml")
    config_path = tmp_path / "config.toml"
    dialog = SettingsDialog(Config.load(config_path), config_path)
    try:
        updates, _env = dialog._collect()
        assert updates["desktop"]["language"] == "ru"
        updates["desktop"]["language"] = "xx"
        assert "язык" in (dialog._validate(updates) or "").lower()
    finally:
        dialog.close()


def test_settings_tool_supports_ui_language(tmp_path: Path, monkeypatch):
    from mydive.config import Config
    from mydive.tools.settings import SettingsTool

    repo_root = Path(__file__).resolve().parents[1]
    config_path = tmp_path / "config.toml"
    shutil.copy(repo_root / "config.toml", config_path)
    monkeypatch.setenv("OPENCODE_API_KEY", "x")
    tool = SettingsTool({"_root": str(tmp_path), "_config_path": str(config_path)})
    result = tool.run(action="set", changes={"ui.language": "es"})
    assert "desktop.language = 'es'" in result.text
    assert Config.load(config_path).get("desktop.language") == "es"
    result = tool.run(action="set", path="desktop.language", value="system")
    assert Config.load(config_path).get("desktop.language") == ""
    with pytest.raises(ValueError):
        tool.run(action="set", path="desktop.language", value="xx")


def test_installer_language_defaults_and_writes_ui_and_recognition_language():
    repo_root = Path(__file__).resolve().parents[1]
    iss = (repo_root / "installer" / "mydive.iss").read_text(encoding="utf-8")
    # Installer wizard translations for popular Inno Setup languages.
    for language in ("english", "russian", "spanish", "german", "french", "italian", "portuguese", "ukrainian", "turkish", "bulgarian"):
        assert f'Name: "{language}"' in iss
    # Custom language page offers all app languages and detects the system language
    # with an English fallback.
    for label in ("English", "Русский", "Español", "Deutsch", "Français", "Italiano", "Português", "Українська", "Türkçe", "中文", "日本語", "한국어", "Български"):
        assert f"'{label}'" in iss
    assert "12: Result := 'bg';" in iss
    assert "else if Primary = 'bg' then Result := 'bg'" in iss
    assert "'bulgarian': Result := 'bg';" in iss
    assert "DetectSystemLanguageCode" in iss
    assert "RegQueryStringValue(HKCU, 'Control Panel\\International', 'LocaleName'" in iss
    assert "else\n    Result := 'en';" in iss
    assert "LanguageCombo.ItemIndex := LanguageIndexForCode(DetectSystemLanguageCode);" in iss
    # The selected language is written to the UI language and both STT providers.
    assert "ReplaceTomlValue(Lines, 'desktop', 'language', TomlQuote(LangCode));" in iss
    assert "ReplaceTomlValue(Lines, 'stt.local_whisper', 'language', TomlQuote(LangCode));" in iss
    assert "ReplaceTomlValue(Lines, 'stt.openai', 'language', TomlQuote(LangCode));" in iss
    example = (repo_root / "config.example.toml").read_text(encoding="utf-8")
    assert 'language = ""' in example
    assert "[stt.local_whisper]" in example and "[stt.openai]" in example
