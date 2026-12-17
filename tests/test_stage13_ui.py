"""Tests for stage 13 UI: Piper voice downloads, memory editor, sync settings, guide."""

from __future__ import annotations

import json
import os
import re
import shutil
import time
from pathlib import Path
from typing import Any

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication  # noqa: E402

from mydive.config import Config  # noqa: E402
from mydive.desktop.settings_dialog import SettingsDialog  # noqa: E402
from mydive.guide import user_guide_index  # noqa: E402
from mydive.memory import MemoryStore, SkillStore  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture(autouse=True)
def _stub_autostart(monkeypatch):
    monkeypatch.setattr("mydive.desktop.settings_dialog.is_autostart_enabled", lambda: False)
    monkeypatch.setattr(
        "mydive.desktop.settings_dialog.set_autostart",
        lambda enabled, config_path=None: None,
    )


def _temp_config(tmp_path: Path) -> Path:
    source = Path(__file__).resolve().parents[1] / "config.toml"
    target = tmp_path / "config.toml"
    shutil.copy(source, target)
    return target


def test_piper_voice_download_module(tmp_path: Path, monkeypatch):
    from mydive.tts import piper_voices

    piper_voices.reset_states()
    calls: list[tuple[str, Path]] = []

    def fake_download(voice: str, dest: Path, force_redownload: bool = False) -> str:
        calls.append((voice, dest))
        dest.mkdir(parents=True, exist_ok=True)
        (dest / f"{voice}.onnx").write_bytes(b"onnx")
        (dest / f"{voice}.onnx.json").write_text("{}", encoding="utf-8")
        return voice

    try:
        import piper_tts.download_voices as dv  # type: ignore[import-not-found]

        monkeypatch.setattr(dv, "download_voice", fake_download)
    except Exception:  # pragma: no cover - environment without piper
        pytest.skip("piper_tts is not installed")
    model_dir = tmp_path / "models" / "piper"
    assert piper_voices.is_voice_installed(model_dir, "ru_RU-denis-medium") is False
    with pytest.raises(ValueError):
        piper_voices.start_voice_download(model_dir, "../bad")
    state = piper_voices.start_voice_download(model_dir, "ru_RU-denis-medium")
    assert state["state"] == "downloading"
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        state = piper_voices.get_voice_state(model_dir, "ru_RU-denis-medium")
        if state["state"] != "downloading":
            break
        time.sleep(0.02)
    assert state["state"] == "ready" and state["path"].endswith("ru_RU-denis-medium.onnx")
    assert calls and calls[0][0] == "ru_RU-denis-medium"
    assert piper_voices.installed_voices(model_dir) == ["ru_RU-denis-medium"]
    # Already installed returns ready immediately without a new download.
    state2 = piper_voices.start_voice_download(model_dir, "ru_RU-denis-medium")
    assert state2["state"] == "ready" and len(calls) == 1


def test_settings_piper_download_ui(qapp, tmp_path: Path, monkeypatch):
    config_path = _temp_config(tmp_path)
    dialog = SettingsDialog(Config.load(config_path), config_path)
    try:
        dialog._tts_combo.setCurrentIndex(dialog._tts_combo.findData("piper"))
        page = dialog._tts_pages["piper"]
        assert "download_voice" in page and "download_button" in page
        assert page["voice"].findData("en_US-lessac-medium") >= 0
        calls: list[tuple[str, str]] = []

        def fake_start(model_dir, voice):
            calls.append((str(model_dir), voice))
            return {"state": "downloading", "voice": voice}

        monkeypatch.setattr("mydive.desktop.settings_dialog.piper_voice_store.start_voice_download", fake_start)
        page["download_voice"].setCurrentText("en_US-lessac-medium")
        page["download_button"].click()
        assert calls and calls[0][1] == "en_US-lessac-medium"
        assert "Скачивание голоса" in page["download_status"].text()
        updates, _env = dialog._collect()
        assert dialog._validate(updates) is None
        assert updates["tts"]["piper"]["voice"] == "ru_RU-irina-medium"
    finally:
        dialog.close()


def test_settings_memory_editor_loads_and_saves(qapp, tmp_path: Path):
    config_path = _temp_config(tmp_path)
    memory_path = tmp_path / ".mydive" / "memory.md"
    skills_path = tmp_path / ".mydive" / "skills.md"
    MemoryStore(memory_path).save("Пользователя зовут Павел")
    SkillStore(skills_path).save("Сначала проверить свежий скриншот")
    dialog = SettingsDialog(Config.load(config_path), config_path)
    try:
        assert "Павел" in dialog._memory_edit.toPlainText()
        assert "скриншот" in dialog._skills_edit.toPlainText()
        dialog._memory_edit.setPlainText("Пользователя зовут Павел\nОтвечать кратко\n\nОтвечать кратко")
        dialog._skills_edit.setPlainText("Всегда проверять результат")
        dialog.select_tab("memory")
        assert dialog.tabs.tabText(dialog.tabs.currentIndex()) == "Память и навыки"
        dialog.accept()
    finally:
        dialog.close()
    assert MemoryStore(memory_path).load() == ["Пользователя зовут Павел", "Отвечать кратко"]
    assert SkillStore(skills_path).load() == ["Всегда проверять результат"]


def test_settings_sync_tab_validation_and_save(qapp, tmp_path: Path, monkeypatch):
    config_path = _temp_config(tmp_path)
    dialog = SettingsDialog(Config.load(config_path), config_path)
    try:
        dialog.select_tab("sync")
        assert dialog.tabs.tabText(dialog.tabs.currentIndex()) == "Синхронизация"
        dialog._sync_combo.setCurrentIndex(dialog._sync_combo.findData("folder"))
        dialog._sync_pages["folder"]["folder_path"].setText("")
        updates, _env = dialog._collect()
        assert updates["sync"]["active"] == "folder"
        assert dialog._validate(updates) is not None

        # WebDAV requires base URL and writes secret to env updates when entered.
        dialog._sync_combo.setCurrentIndex(dialog._sync_combo.findData("webdav"))
        dialog._sync_pages["webdav"]["base_url"].setCurrentText("")
        updates, _env = dialog._collect()
        assert dialog._validate(updates) is not None
        dialog._sync_pages["webdav"]["base_url"].setCurrentText("https://dav.example/remote")
        env_edit, secret_edit = dialog._sync_secret_fields[0]
        secret_edit.setText("dav-password")
        updates, env_updates = dialog._collect()
        assert dialog._validate(updates) is None
        env_name = updates["sync"]["webdav"]["password_env"]
        assert env_updates[env_name] == "dav-password"

        # S3 and Git validation.
        dialog._sync_combo.setCurrentIndex(dialog._sync_combo.findData("s3"))
        updates, _env = dialog._collect()
        assert dialog._validate(updates) is not None
        dialog._sync_pages["s3"]["endpoint"].setCurrentText("https://s3.example.com")
        dialog._sync_pages["s3"]["bucket"].setText("my-bucket")
        updates, _env = dialog._collect()
        assert dialog._validate(updates) is None
        dialog._sync_combo.setCurrentIndex(dialog._sync_combo.findData("git"))
        updates, _env = dialog._collect()
        assert dialog._validate(updates) is not None

        # Save folder sync configuration.
        dialog._sync_combo.setCurrentIndex(dialog._sync_combo.findData("folder"))
        dialog._sync_pages["folder"]["folder_path"].setText(str(tmp_path / "cloud" / "MyDive"))
        dialog._sync_interval.setValue(15)
        dialog._sync_on_startup.setChecked(True)
        dialog._sync_on_change.setChecked(False)
        dialog._sync_file_skills.setChecked(False)
        dialog.accept()
    finally:
        dialog.close()
    saved = Config.load(config_path)
    assert saved.get("sync.active") == "folder"
    assert saved.get("sync.folder.folder_path") == str(tmp_path / "cloud" / "MyDive")
    assert saved.get("sync.interval_minutes") == 15
    assert saved.get("sync.on_change") is False
    assert saved.get("sync.files") == ["memory"]


def test_settings_memory_editor_with_folder_sync_migrates(qapp, tmp_path: Path):
    config_path = _temp_config(tmp_path)
    # Prepare local memory before switching to folder sync.
    local_memory = tmp_path / ".mydive" / "memory.md"
    MemoryStore(local_memory).save("Старая память")
    cloud = tmp_path / "cloud"
    dialog = SettingsDialog(Config.load(config_path), config_path)
    try:
        dialog.select_tab("sync")
        dialog._sync_combo.setCurrentIndex(dialog._sync_combo.findData("folder"))
        dialog._sync_pages["folder"]["folder_path"].setText(str(cloud))
        dialog.accept()
    finally:
        dialog.close()
    # Existing local memory was migrated into the selected folder.
    assert (cloud / "memory.md").is_file()
    assert "Старая память" in (cloud / "memory.md").read_text(encoding="utf-8")
    new_cfg = Config.load(config_path)
    from mydive.sync import resolve_store_paths

    paths = resolve_store_paths(new_cfg)
    assert paths["memory"] == cloud / "memory.md"
    dialog2 = SettingsDialog(new_cfg, config_path)
    try:
        assert "Старая память" in dialog2._memory_edit.toPlainText()
        dialog2._memory_edit.setPlainText("Новая память в облаке")
        dialog2.accept()
    finally:
        dialog2.close()
    assert "Новая память в облаке" in (cloud / "memory.md").read_text(encoding="utf-8")


def test_user_guide_has_friendly_content_and_images():
    index = user_guide_index()
    assert index.is_file(), index
    html = index.read_text(encoding="utf-8")
    for phrase in (
        "Что такое MyDive?",
        "Как начать работу",
        "Примеры полезных команд",
        "Блоки на экране",
        "Генерация картинок",
        "Интерактивные страницы",
        "Работа в фоне",
        "Память, навыки и синхронизация",
        "Если что-то не работает",
    ):
        assert phrase in html
    assert "font-size: 20px" in html or "font-size:20px" in html
    images = re.findall(r'<img[^>]+src="([^"]+)"', html)
    assert images and all((index.parent / src).is_file() for src in images)
