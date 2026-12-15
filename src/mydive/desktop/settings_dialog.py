"""Settings dialog: choose LLM / STT / TTS / wake providers and edit options."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QSlider,
    QSpinBox,
    QStackedWidget,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from .. import __version__
from ..config import Config
from .autostart import autostart_command, is_autostart_enabled, set_autostart
from .hotkey import parse_hotkey
from .settings_store import save_settings

DEFAULTS: dict[tuple[str, str], dict[str, Any]] = {
    ("llm", "opencode"): {
        "base_url": "https://opencode.ai/inference/go/openai/v1",
        "model": "deepseek-v4.1-flash",
        "api_key_env": "OPENCODE_API_KEY",
    },
    ("llm", "openrouter"): {
        "base_url": "https://openrouter.ai/api/v1",
        "model": "deepseek/deepseek-v4.1-flash",
        "api_key_env": "OPENROUTER_API_KEY",
    },
    ("llm", "local"): {
        "base_url": "http://127.0.0.1:1234/v1",
        "model": "qwen/qwen3.6-35b-a3b",
        "api_key_env": "LOCAL_LLM_API_KEY",
    },
    ("stt", "local_whisper"): {
        "model": "small",
        "device": "auto",
        "compute_type": "auto",
        "language": "ru",
    },
    ("stt", "openai"): {
        "base_url": "https://api.openai.com/v1",
        "model": "whisper-1",
        "api_key_env": "OPENAI_API_KEY",
        "language": "ru",
    },
    ("tts", "macvox"): {
        "base_url": "http://10.100.1.77:8080",
        "voice": "hazel",
        "mode": "clone",
        "format": "wav",
        "api_key_env": "MACVOX_API_KEY",
    },
    ("tts", "voxcpm2"): {
        "script_path": "~/.config/opencode/skills/speak-text-vox/scripts/speak.ps1",
        "mode": "",
        "device": "",
        "description": "",
    },
    ("tts", "openai"): {
        "base_url": "https://api.openai.com/v1",
        "model": "gpt-4o-mini-tts",
        "voice": "alloy",
        "api_key_env": "OPENAI_API_KEY",
    },
    ("tts", "sapi"): {"voice": ""},
    ("tts", "piper"): {
        "voice": "ru_RU-irina-medium",
        "model_dir": "models/piper",
        "device": "cpu",
        "length_scale": 1.0,
    },
}

LLM_CHOICES = [
    ("opencode", "OpenCode Go (подписка)"),
    ("openrouter", "OpenRouter"),
    ("local", "Локальная модель (OpenAI API)"),
]
STT_CHOICES = [
    ("local_whisper", "Локальный faster-whisper"),
    ("openai", "OpenAI-совместимый API (облако / сервер)"),
]
TTS_CHOICES = [
    ("macvox", "MacVox (HTTP API)"),
    ("piper", "Piper (локальный, быстрый, CPU)"),
    ("voxcpm2", "VoxCPM2 (локальный скрипт)"),
    ("openai", "OpenAI-совместимый API (облако / сервер)"),
    ("sapi", "Windows SAPI (офлайн)"),
]


class SettingsDialog(QDialog):
    def __init__(self, cfg: Config, config_path: Path, parent: QWidget | None = None):
        super().__init__(parent)
        self.cfg = cfg
        self.config_path = Path(config_path)
        self.env_path = cfg.root / ".env"
        self.setWindowTitle("Настройки MyDive")
        self.resize(680, 620)

        root_layout = QVBoxLayout(self)
        self.tabs = QTabWidget(self)
        root_layout.addWidget(self.tabs)

        self._key_fields: list[tuple[str, str, str, QLineEdit]] = []
        self._llm_combo = QComboBox(self)
        self._llm_stack = QStackedWidget(self)
        self._llm_pages: dict[str, dict[str, Any]] = {}
        self._stt_combo = QComboBox(self)
        self._stt_stack = QStackedWidget(self)
        self._stt_pages: dict[str, dict[str, Any]] = {}
        self._tts_combo = QComboBox(self)
        self._tts_stack = QStackedWidget(self)
        self._tts_pages: dict[str, dict[str, Any]] = {}

        self._build_llm_tab()
        self._build_stt_tab()
        self._build_tts_tab()
        self._build_voice_tab()
        self._build_system_tab()
        self._build_about_tab()

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel,
            self,
        )
        save_button = buttons.button(QDialogButtonBox.StandardButton.Save)
        if save_button is not None:
            save_button.setText("Сохранить")
        cancel_button = buttons.button(QDialogButtonBox.StandardButton.Cancel)
        if cancel_button is not None:
            cancel_button.setText("Отмена")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        root_layout.addWidget(buttons)

    # --- helpers --------------------------------------------------------
    def _val(self, category: str, provider: str, key: str) -> Any:
        default = DEFAULTS.get((category, provider), {}).get(key, "")
        value = self.cfg.get(f"{category}.{provider}.{key}", default)
        return default if value is None else value

    def _new_page(self) -> tuple[QWidget, QFormLayout]:
        page = QWidget(self)
        form = QFormLayout(page)
        form.setContentsMargins(16, 16, 16, 16)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        return page, form

    def _line(self, value: Any = "") -> QLineEdit:
        edit = QLineEdit(self)
        edit.setText("" if value is None else str(value))
        return edit

    def _combo(self, choices: list[tuple[str, str]], current: Any) -> QComboBox:
        combo = QComboBox(self)
        for value, label in choices:
            combo.addItem(label, value)
        current_str = "" if current is None else str(current)
        index = combo.findData(current_str)
        if index < 0:
            combo.addItem(current_str or "(по умолчанию)", current_str)
            index = combo.count() - 1
        combo.setCurrentIndex(index)
        return combo

    def _key_edit(self, category: str, provider: str) -> QLineEdit:
        env_name = str(self._val(category, provider, "api_key_env") or "")
        edit = QLineEdit(self)
        edit.setEchoMode(QLineEdit.EchoMode.Password)
        if env_name and os.environ.get(env_name):
            edit.setPlaceholderText(f"сохранён в {env_name} (пусто — не менять)")
        else:
            edit.setPlaceholderText(env_name or "не требуется")
        self._key_fields.append((category, provider, env_name, edit))
        return edit

    def _provider_tab(
        self,
        title: str,
        choices: list[tuple[str, str]],
        active: str,
        pages: dict[str, dict[str, Any]],
        builder,
        hint: str,
    ) -> QWidget:
        tab = QWidget(self)
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(12, 12, 12, 12)
        top = QFormLayout()
        combo = QComboBox(self)
        for value, label in choices:
            combo.addItem(label, value)
        index = combo.findData(active)
        if index < 0:
            index = 0
        combo.setCurrentIndex(index)
        top.addRow(title, combo)
        layout.addLayout(top)
        info = QLabel(hint, tab)
        info.setWordWrap(True)
        info.setStyleSheet("color: #666;")
        layout.addWidget(info)
        stack = QStackedWidget(tab)
        layout.addWidget(stack, 1)
        for value, _label in choices:
            page, form = self._new_page()
            pages[value] = builder(page, form, value)
            stack.addWidget(page)
        stack.setCurrentIndex(index)

        def _changed(i: int) -> None:
            stack.setCurrentIndex(i)

        combo.currentIndexChanged.connect(_changed)
        # Expose combo/stack through the pages dict convention used by _build_* methods.
        pages["__combo__"] = combo  # type: ignore[assignment]
        pages["__stack__"] = stack  # type: ignore[assignment]
        return tab

    # --- tabs -----------------------------------------------------------
    def _build_llm_tab(self) -> None:
        def builder(page: QWidget, form: QFormLayout, value: str) -> dict[str, Any]:
            model = self._line(self._val("llm", value, "model"))
            base_url = self._line(self._val("llm", value, "base_url"))
            api_key = self._key_edit("llm", value)
            form.addRow("Модель:", model)
            form.addRow("Base URL:", base_url)
            form.addRow("API-ключ:", api_key)
            if value == "opencode":
                note = QLabel(
                    "Ключ подписки OpenCode Go хранится в локальном .env (переменная OPENCODE_API_KEY) и не попадает в git.",
                    page,
                )
                note.setWordWrap(True)
                note.setStyleSheet("color: #666;")
                form.addRow("", note)
            elif value == "local":
                note = QLabel(
                    "Любой локальный OpenAI-совместимый сервер: LM Studio, vLLM, Ollama и т.п. Ключ обычно не нужен.",
                    page,
                )
                note.setWordWrap(True)
                note.setStyleSheet("color: #666;")
                form.addRow("", note)
            return {"model": model, "base_url": base_url, "api_key": api_key}

        active = str(self.cfg.get("llm.active", "opencode") or "opencode")
        tab = self._provider_tab(
            "Провайдер LLM:",
            LLM_CHOICES,
            active,
            self._llm_pages,
            builder,
            "Выберите, какая языковая модель выполняет команды. Настройки каждого провайдера сохраняются отдельно.",
        )
        self._llm_combo = self._llm_pages["__combo__"]  # type: ignore[assignment]
        self._llm_stack = self._llm_pages["__stack__"]  # type: ignore[assignment]
        context_form = QFormLayout()
        context_form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        self._context_window = QSpinBox(tab)
        self._context_window.setRange(2000, 2000000)
        self._context_window.setSingleStep(1000)
        self._context_window.setSuffix(" токенов")
        self._context_window.setValue(int(self.cfg.get("llm.context_window_tokens", 32000)))
        self._compact_ratio = QSpinBox(tab)
        self._compact_ratio.setRange(30, 95)
        self._compact_ratio.setSingleStep(5)
        self._compact_ratio.setSuffix(" %")
        self._compact_ratio.setValue(int(round(float(self.cfg.get("llm.compact_at_ratio", 0.7)) * 100)))
        context_form.addRow("Окно контекста сессии:", self._context_window)
        context_form.addRow("Сжимать сессию при заполнении:", self._compact_ratio)
        tab.layout().addLayout(context_form)
        context_note = QLabel(
            "Заполнение сессии показывается полосой в индикаторе и в меню трея. "
            "При достижении порога старые сообщения автоматически суммируются, а сохранённая память подставляется заново.",
            tab,
        )
        context_note.setWordWrap(True)
        context_note.setStyleSheet("color: #666;")
        tab.layout().addWidget(context_note)
        self.tabs.addTab(tab, "LLM")

    def _build_stt_tab(self) -> None:
        def builder(page: QWidget, form: QFormLayout, value: str) -> dict[str, Any]:
            if value == "local_whisper":
                model = self._line(self._val("stt", value, "model"))
                device = self._combo(
                    [("auto", "Авто (CUDA, если доступна)"), ("cuda", "CUDA (GPU)"), ("cpu", "CPU")],
                    self._val("stt", value, "device"),
                )
                compute = self._combo(
                    [("auto", "Авто"), ("float16", "float16"), ("int8", "int8")],
                    self._val("stt", value, "compute_type"),
                )
                language = self._line(self._val("stt", value, "language"))
                form.addRow("Модель:", model)
                form.addRow("Устройство:", device)
                form.addRow("Тип вычислений:", compute)
                form.addRow("Язык (пусто = авто):", language)
                note = QLabel(
                    "Локальный faster-whisper. Модель скачивается при первом запуске в models/whisper. "
                    "Примеры: small, medium, large-v3-turbo.",
                    page,
                )
                note.setWordWrap(True)
                note.setStyleSheet("color: #666;")
                form.addRow("", note)
                return {
                    "model": model,
                    "device": device,
                    "compute_type": compute,
                    "language": language,
                }
            base_url = self._line(self._val("stt", value, "base_url"))
            model = self._line(self._val("stt", value, "model"))
            language = self._line(self._val("stt", value, "language"))
            api_key = self._key_edit("stt", value)
            form.addRow("Base URL:", base_url)
            form.addRow("Модель:", model)
            form.addRow("Язык:", language)
            form.addRow("API-ключ:", api_key)
            return {"base_url": base_url, "model": model, "language": language, "api_key": api_key}

        active = str(self.cfg.get("stt.active", "local_whisper") or "local_whisper")
        tab = self._provider_tab(
            "Распознавание речи:",
            STT_CHOICES,
            active,
            self._stt_pages,
            builder,
            "Модуль «голос → текст». Можно использовать локальный faster-whisper или OpenAI-совместимый сервис.",
        )
        self._stt_combo = self._stt_pages["__combo__"]  # type: ignore[assignment]
        self._stt_stack = self._stt_pages["__stack__"]  # type: ignore[assignment]
        self.tabs.addTab(tab, "Распознавание речи")

    def _build_tts_tab(self) -> None:
        def builder(page: QWidget, form: QFormLayout, value: str) -> dict[str, Any]:
            if value == "macvox":
                base_url = self._line(self._val("tts", value, "base_url"))
                voice = self._line(self._val("tts", value, "voice"))
                mode = self._line(self._val("tts", value, "mode"))
                fmt = self._combo(
                    [(x, x) for x in ("wav", "mp3", "flac", "ogg", "opus", "m4a")],
                    self._val("tts", value, "format"),
                )
                api_key = self._key_edit("tts", value)
                form.addRow("Base URL:", base_url)
                form.addRow("Голос:", voice)
                form.addRow("Режим:", mode)
                form.addRow("Формат:", fmt)
                form.addRow("API-ключ (необязательно):", api_key)
                return {"base_url": base_url, "voice": voice, "mode": mode, "format": fmt, "api_key": api_key}
            if value == "voxcpm2":
                script = self._line(self._val("tts", value, "script_path"))
                mode = self._combo(
                    [("", "По умолчанию из скрипта"), ("design", "design"), ("reference", "reference")],
                    self._val("tts", value, "mode"),
                )
                device = self._combo(
                    [("", "По умолчанию из скрипта"), ("cuda", "cuda"), ("cpu", "cpu")],
                    self._val("tts", value, "device"),
                )
                description = self._line(self._val("tts", value, "description"))
                form.addRow("Скрипт VoxCPM2:", script)
                form.addRow("Режим:", mode)
                form.addRow("Устройство:", device)
                form.addRow("Описание голоса:", description)
                note = QLabel("Локальный VoxCPM2 через существующий скрипт speak-text-vox. Требует установленный runtime.", page)
                note.setWordWrap(True)
                note.setStyleSheet("color: #666;")
                form.addRow("", note)
                return {"script_path": script, "mode": mode, "device": device, "description": description}
            if value == "openai":
                base_url = self._line(self._val("tts", value, "base_url"))
                model = self._line(self._val("tts", value, "model"))
                voice = self._line(self._val("tts", value, "voice"))
                api_key = self._key_edit("tts", value)
                form.addRow("Base URL:", base_url)
                form.addRow("Модель:", model)
                form.addRow("Голос:", voice)
                form.addRow("API-ключ:", api_key)
                return {"base_url": base_url, "model": model, "voice": voice, "api_key": api_key}
            if value == "piper":
                voice = self._line(self._val("tts", value, "voice"))
                voice.setPlaceholderText("ru_RU-irina-medium / ru_RU-dmitri-medium")
                model_dir = self._line(self._val("tts", value, "model_dir"))
                device = self._combo(
                    [("cpu", "CPU (быстро, минимум ресурсов)"), ("cuda", "CUDA (если доступна)")],
                    self._val("tts", value, "device"),
                )
                length_scale = QDoubleSpinBox(page)
                length_scale.setRange(0.5, 2.0)
                length_scale.setDecimals(2)
                length_scale.setSingleStep(0.05)
                length_scale.setValue(float(self._val("tts", value, "length_scale")))
                form.addRow("Голос:", voice)
                form.addRow("Папка моделей:", model_dir)
                form.addRow("Устройство:", device)
                form.addRow("Скорость речи (length_scale):", length_scale)
                note = QLabel(
                    "Piper — быстрый локальный нейросетевой синтез (ONNX) на CPU: заметно лучше SAPI и намного легче VoxCPM2. "
                    "Модели скачиваются: python -m mydive download-models piper.",
                    page,
                )
                note.setWordWrap(True)
                note.setStyleSheet("color: #666;")
                form.addRow("", note)
                return {
                    "voice": voice,
                    "model_dir": model_dir,
                    "device": device,
                    "length_scale": length_scale,
                }
            # sapi
            voice = self._line(self._val("tts", value, "voice"))
            form.addRow("Голос (пусто = авто):", voice)
            note = QLabel(
                "Встроенный синтез Windows (System.Speech), работает офлайн. Для кириллицы автоматически выбирается русский голос.",
                page,
            )
            note.setWordWrap(True)
            note.setStyleSheet("color: #666;")
            form.addRow("", note)
            return {"voice": voice}

        active = str(self.cfg.get("tts.active", "macvox") or "macvox")
        tab = self._provider_tab(
            "Синтез речи:",
            TTS_CHOICES,
            active,
            self._tts_pages,
            builder,
            "Модуль «текст → голос». Смена провайдера применяется сразу после сохранения и перезапуска ассистента.",
        )
        self._tts_combo = self._tts_pages["__combo__"]  # type: ignore[assignment]
        self._tts_stack = self._tts_pages["__stack__"]  # type: ignore[assignment]
        self.tabs.addTab(tab, "Синтез речи")

    def _build_voice_tab(self) -> None:
        tab = QWidget(self)
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(12, 12, 12, 12)
        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)

        self._wake_phrase = self._line(self._val("wake", "vosk", "phrase"))
        aliases = self._val("wake", "vosk", "aliases")
        if isinstance(aliases, (list, tuple)):
            aliases_text = ", ".join(str(a) for a in aliases)
        else:
            aliases_text = str(aliases or "")
        self._wake_aliases = self._line(aliases_text)
        self._wake_model_path = self._line(
            self._val("wake", "vosk", "model_path")
        )
        model_status = QLabel(tab)
        try:
            resolved = self.cfg.resolve_path(str(self._wake_model_path.text()))
            if resolved.exists():
                model_status.setText(f"Модель найдена: {resolved}")
                model_status.setStyleSheet("color: #2e7d32;")
            else:
                model_status.setText(
                    "Модель не найдена. Скачайте: uv run python -m mydive download-models"
                )
                model_status.setStyleSheet("color: #c62828;")
        except Exception:  # noqa: BLE001
            model_status.setText("")
        model_status.setWordWrap(True)
        form.addRow("Кодовое слово:", self._wake_phrase)
        form.addRow("Доп. варианты (через запятую):", self._wake_aliases)
        form.addRow("Путь к модели Vosk:", self._wake_model_path)
        form.addRow("", model_status)

        self._speak_replies = QCheckBox("Озвучивать ответы ассистента голосом", tab)
        self._speak_replies.setChecked(bool(self.cfg.get("voice.speak_replies", True)))
        form.addRow("", self._speak_replies)
        self._voice_language = self._line(self.cfg.get("voice.language", ""))
        self._voice_language.setPlaceholderText("ru (пусто = авто)")
        form.addRow("Язык команд:", self._voice_language)

        self._start_timeout_s = QDoubleSpinBox(tab)
        self._start_timeout_s.setRange(1.0, 30.0)
        self._start_timeout_s.setDecimals(1)
        self._start_timeout_s.setSingleStep(0.5)
        self._start_timeout_s.setSuffix(" с")
        self._start_timeout_s.setValue(float(self.cfg.get("audio.start_timeout_s", 6.0)))
        form.addRow("Ждать команду после кодового слова:", self._start_timeout_s)

        self._silence_ms = QSpinBox(tab)
        self._silence_ms.setRange(300, 10000)
        self._silence_ms.setSingleStep(100)
        self._silence_ms.setSuffix(" мс")
        self._silence_ms.setValue(int(self.cfg.get("audio.silence_ms", 1200)))
        form.addRow("Пауза в конце команды (конец записи):", self._silence_ms)

        self._max_command_s = QSpinBox(tab)
        self._max_command_s.setRange(5, 120)
        self._max_command_s.setSuffix(" с")
        self._max_command_s.setValue(int(self.cfg.get("audio.max_command_s", 20)))
        form.addRow("Максимальная длина команды:", self._max_command_s)

        self._rms_threshold = QDoubleSpinBox(tab)
        self._rms_threshold.setRange(0.005, 0.5)
        self._rms_threshold.setDecimals(3)
        self._rms_threshold.setSingleStep(0.005)
        self._rms_threshold.setValue(float(self.cfg.get("audio.rms_threshold", 0.02)))
        form.addRow("Порог громкости микрофона:", self._rms_threshold)
        layout.addLayout(form)
        hint = QLabel(
            "Ассистент постоянно слушает микрофон и ждёт кодовое слово. После него записывает команду до паузы.",
            tab,
        )
        hint.setWordWrap(True)
        hint.setStyleSheet("color: #666;")
        layout.addWidget(hint)
        layout.addStretch(1)
        self.tabs.addTab(tab, "Пробуждение и голос")

    def _build_system_tab(self) -> None:
        tab = QWidget(self)
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(16, 16, 16, 16)
        self._autostart = QCheckBox("Запускать MyDive при входе в Windows", tab)
        try:
            self._autostart.setChecked(is_autostart_enabled())
        except Exception:  # noqa: BLE001
            self._autostart.setChecked(False)
        layout.addWidget(self._autostart)

        note = QLabel(
            "При включении параметр добавляется в автозагрузку текущего пользователя "
            "(реестр Windows: HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run). "
            "Настройка применяется сразу при сохранении.",
            tab,
        )
        note.setWordWrap(True)
        note.setStyleSheet("color: #666;")
        layout.addWidget(note)

        cmd_label = QLabel(f"Команда запуска:\n{autostart_command(self.config_path)}", tab)
        cmd_label.setWordWrap(True)
        cmd_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        cmd_label.setStyleSheet("color: #666;")
        layout.addWidget(cmd_label)

        hotkey_form = QFormLayout()
        self._pause_hotkey = self._line(self.cfg.get("desktop.pause_hotkey", "ctrl+alt+m"))
        self._pause_hotkey.setPlaceholderText("ctrl+alt+m (пусто = выключено)")
        hotkey_form.addRow("Глобальная горячая клавиша паузы:", self._pause_hotkey)
        layout.addLayout(hotkey_form)
        hotkey_note = QLabel(
            "Например: ctrl+alt+m, ctrl+shift+space. Клавиша работает из любого приложения. "
            "Пустое значение отключает горячую клавишу.",
            tab,
        )
        hotkey_note.setWordWrap(True)
        hotkey_note.setStyleSheet("color: #666;")
        layout.addWidget(hotkey_note)

        indicator_form = QFormLayout()
        self._indicator_width = QSpinBox(tab)
        self._indicator_width.setRange(180, 460)
        self._indicator_width.setSingleStep(10)
        self._indicator_width.setSuffix(" px")
        self._indicator_width.setValue(int(self.cfg.get("desktop.indicator_width", 240)))
        indicator_form.addRow("Ширина индикатора:", self._indicator_width)

        from PySide6.QtWidgets import QSlider

        opacity_row = QWidget(tab)
        opacity_layout = QHBoxLayout(opacity_row)
        opacity_layout.setContentsMargins(0, 0, 0, 0)
        self._indicator_opacity = QSlider(Qt.Orientation.Horizontal, opacity_row)
        self._indicator_opacity.setRange(25, 100)
        self._indicator_opacity.setValue(int(round(float(self.cfg.get("desktop.indicator_opacity", 0.85)) * 100)))
        self._opacity_label = QLabel(f"{self._indicator_opacity.value()}%", opacity_row)
        self._opacity_label.setMinimumWidth(42)
        self._indicator_opacity.valueChanged.connect(lambda v: self._opacity_label.setText(f"{v}%"))
        opacity_layout.addWidget(self._indicator_opacity, 1)
        opacity_layout.addWidget(self._opacity_label)
        indicator_form.addRow("Прозрачность индикатора:", opacity_row)

        self._indicator_auto_hide = QCheckBox(
            "Показывать индикатор при изменении состояния и плавно скрывать в ожидании", tab
        )
        self._indicator_auto_hide.setChecked(bool(self.cfg.get("desktop.indicator_auto_hide", True)))
        indicator_form.addRow("", self._indicator_auto_hide)
        layout.addLayout(indicator_form)
        layout.addStretch(1)
        self.tabs.addTab(tab, "Система")

    def _build_about_tab(self) -> None:
        tab = QWidget(self)
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(16, 16, 16, 16)
        text = QLabel(
            f"<b>MyDive {__version__}</b><br><br>"
            "Голосовой ассистент для Windows: слушает кодовое слово, распознаёт команду, "
            "выполняет действия через LLM-агента и инструменты (экран, мышь, клавиатура, "
            "системные действия, терминал, OpenCode) и отвечает голосом.<br><br>"
            "Настройки сохраняются в <code>config.toml</code>. API-ключи сохраняются только "
            "в локальном файле <code>.env</code> (он в .gitignore и не попадает в git).<br><br>"
            "Индикатор на экране можно перетаскивать мышью; двойной клик открывает настройки. "
            "Правый клик по индикатору или иконке в трее открывает меню.<br><br>"
            "Наведите на индикатор: «Жду «Алиса»» — ожидание кодового слова, «Слушаю…» — запись "
            "команды, «Думаю…» — запрос к LLM, «Выполняю…» — выполнение инструмента, "
            "«Говорю…» — озвучивание ответа."
        )
        text.setWordWrap(True)
        text.setTextFormat(Qt.TextFormat.RichText)
        layout.addWidget(text)
        layout.addStretch(1)
        self.tabs.addTab(tab, "О программе")

    # --- collect & save -------------------------------------------------
    def _collect(self) -> tuple[dict[str, Any], dict[str, str]]:
        updates: dict[str, Any] = {}
        env_updates: dict[str, str] = {}

        llm_active = str(self._llm_combo.currentData())
        llm_sections: dict[str, Any] = {
            "active": llm_active,
            "context_window_tokens": int(self._context_window.value()),
            "compact_at_ratio": round(float(self._compact_ratio.value()) / 100.0, 3),
        }
        for name in ("opencode", "openrouter", "local"):
            page = self._llm_pages[name]
            llm_sections[name] = {
                "model": page["model"].text().strip(),
                "base_url": page["base_url"].text().strip(),
            }
        updates["llm"] = llm_sections

        stt_active = str(self._stt_combo.currentData())
        stt_sections: dict[str, Any] = {"active": stt_active}
        lw = self._stt_pages["local_whisper"]
        stt_sections["local_whisper"] = {
            "model": lw["model"].text().strip(),
            "device": str(lw["device"].currentData()),
            "compute_type": str(lw["compute_type"].currentData()),
            "language": lw["language"].text().strip(),
        }
        oa = self._stt_pages["openai"]
        stt_sections["openai"] = {
            "base_url": oa["base_url"].text().strip(),
            "model": oa["model"].text().strip(),
            "language": oa["language"].text().strip(),
        }
        updates["stt"] = stt_sections

        tts_active = str(self._tts_combo.currentData())
        tts_sections: dict[str, Any] = {"active": tts_active}
        mac = self._tts_pages["macvox"]
        tts_sections["macvox"] = {
            "base_url": mac["base_url"].text().strip(),
            "voice": mac["voice"].text().strip(),
            "mode": mac["mode"].text().strip(),
            "format": str(mac["format"].currentData()),
        }
        vox = self._tts_pages["voxcpm2"]
        tts_sections["voxcpm2"] = {
            "script_path": vox["script_path"].text().strip(),
            "mode": str(vox["mode"].currentData()),
            "device": str(vox["device"].currentData()),
            "description": vox["description"].text().strip(),
        }
        toa = self._tts_pages["openai"]
        tts_sections["openai"] = {
            "base_url": toa["base_url"].text().strip(),
            "model": toa["model"].text().strip(),
            "voice": toa["voice"].text().strip(),
        }
        sapi = self._tts_pages["sapi"]
        tts_sections["sapi"] = {"voice": sapi["voice"].text().strip()}
        piper = self._tts_pages["piper"]
        tts_sections["piper"] = {
            "voice": piper["voice"].text().strip(),
            "model_dir": piper["model_dir"].text().strip(),
            "device": str(piper["device"].currentData()),
            "length_scale": round(float(piper["length_scale"].value()), 3),
        }
        updates["tts"] = tts_sections

        aliases = [a.strip() for a in self._wake_aliases.text().split(",") if a.strip()]
        updates["wake"] = {
            "vosk": {
                "phrase": self._wake_phrase.text().strip(),
                "aliases": aliases,
                "model_path": self._wake_model_path.text().strip(),
            }
        }
        updates["voice"] = {
            "speak_replies": bool(self._speak_replies.isChecked()),
            "language": self._voice_language.text().strip(),
        }
        updates["audio"] = {
            "start_timeout_s": float(self._start_timeout_s.value()),
            "silence_ms": int(self._silence_ms.value()),
            "max_command_s": int(self._max_command_s.value()),
            "rms_threshold": float(self._rms_threshold.value()),
        }
        hotkey_spec = self._pause_hotkey.text().strip().lower()
        updates["desktop"] = {
            "pause_hotkey": hotkey_spec,
            "indicator_width": int(self._indicator_width.value()),
            "indicator_opacity": round(float(self._indicator_opacity.value()) / 100.0, 2),
            "indicator_auto_hide": bool(self._indicator_auto_hide.isChecked()),
        }

        for category, provider, env_name, edit in self._key_fields:
            text = edit.text().strip()
            if text and env_name:
                env_updates[env_name] = text
                section = updates.setdefault(category, {}).setdefault(provider, {})
                section["api_key_env"] = env_name
                # Preserve existing active for categories not overwritten above.
        return updates, env_updates

    @staticmethod
    def _validate(updates: dict[str, Any]) -> str | None:
        llm = updates["llm"]
        active = llm["active"]
        if not llm[active].get("model") or not llm[active].get("base_url"):
            return "Укажите модель и Base URL для выбранного провайдера LLM."
        stt = updates["stt"]
        active = stt["active"]
        if active == "local_whisper":
            if not stt[active].get("model"):
                return "Укажите модель faster-whisper."
        elif not stt[active].get("model") or not stt[active].get("base_url"):
            return "Укажите модель и Base URL для выбранного провайдера распознавания речи."
        tts = updates["tts"]
        active = tts["active"]
        if active == "macvox" and not tts[active].get("base_url"):
            return "Укажите Base URL сервера MacVox."
        if active == "voxcpm2" and not tts[active].get("script_path"):
            return "Укажите путь к скрипту VoxCPM2."
        if active == "openai" and (not tts[active].get("model") or not tts[active].get("base_url")):
            return "Укажите модель и Base URL для выбранного провайдера синтеза речи."
        if active == "piper" and (not tts[active].get("voice") or not tts[active].get("model_dir")):
            return "Укажите голос Piper и папку моделей."
        if not updates["wake"]["vosk"].get("phrase"):
            return "Укажите кодовое слово для пробуждения."
        hotkey_spec = str(updates.get("desktop", {}).get("pause_hotkey", "") or "").strip()
        if hotkey_spec:
            try:
                parse_hotkey(hotkey_spec)
            except ValueError as exc:
                return f"Некорректная горячая клавиша: {exc}"
        phrase_norm = str(updates["wake"]["vosk"].get("phrase", "")).strip().lower()
        aliases = [str(a).strip().lower() for a in updates["wake"]["vosk"].get("aliases", []) if str(a).strip()]
        if aliases and phrase_norm not in aliases:
            # Keep the primary phrase first so the indicator/UI reflects what is actually active.
            updates["wake"]["vosk"]["aliases"] = [phrase_norm] + [a for a in aliases if a != phrase_norm]
        return None

    def accept(self) -> None:  # noqa: D401 - Qt override
        updates, env_updates = self._collect()
        error = self._validate(updates)
        if error:
            QMessageBox.warning(self, "Настройки MyDive", error)
            return
        try:
            save_settings(self.config_path, updates, self.env_path, env_updates)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, "Настройки MyDive", f"Не удалось сохранить настройки:\n{exc}")
            return
        # Config.load_dotenv does not override existing environment values, so apply
        # freshly entered keys directly for this process as well.
        for key, value in env_updates.items():
            if str(value).strip():
                os.environ[key] = str(value)
        try:
            set_autostart(bool(self._autostart.isChecked()), self.config_path)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(
                self,
                "Настройки MyDive",
                f"Настройки сохранены, но не удалось изменить автозапуск:\n{exc}",
            )
        super().accept()
