"""Settings dialog: choose LLM / STT / TTS / wake providers and edit options."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from PySide6.QtCore import QDateTime, Qt, QTime, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QGuiApplication
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDateTimeEdit,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QFrame,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSlider,
    QSpinBox,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QTimeEdit,
    QVBoxLayout,
    QWidget,
)

from .. import __version__
from ..proc import hidden_process_kwargs
from ..audio.capture import list_input_devices, system_default_input_key
from ..config import Config
from ..i18n import (
    SUPPORTED_LANGUAGES,
    get_language,
    language_name,
    localize_widget_tree,
    normalize_language_code,
    resolve_ui_language,
    set_language,
    tr,
    translate_text,
)
from ..images.sdcpp_runtime import sdcpp_runtime_status as zimage_runtime_status
from ..images.zimage_models import (
    ZIMAGE_PROFILE_CHOICES,
    format_bytes as format_image_bytes,
    get_download_state as zimage_download_state,
    start_download as start_zimage_download,
)
from ..stt.whisper_models import format_bytes, get_state as whisper_download_state, start_download as start_whisper_download
from ..stt.tinyasr_models import (
    DEFAULT_MODEL as TINYASR_DEFAULT_MODEL,
    TINYASR_MODEL_IDS,
    get_state as tinyasr_download_state,
    language_label as tinyasr_language_label,
    model_label as tinyasr_model_label,
    model_languages as tinyasr_model_languages,
    resolve_model_id as resolve_tinyasr_model_id,
    resolve_model_language as resolve_tinyasr_language,
    start_download as start_tinyasr_download,
)
from ..memory import MemoryStore, SkillStore
from ..models import (
    VOSK_WAKE_MODELS,
    start_wake_model_download,
    wake_model_download_state,
    wake_model_preset,
)
from ..mcp import MCPManager, MCPTrustError
from ..runtime.continuous import DEFAULT_CONTINUOUS_FILTER_CRITERION
from ..sync import SYNC_CHOICES, resolve_store_paths, sync_all, sync_status
from ..tts import piper_voices as piper_voice_store
from .autostart import autostart_command, is_autostart_enabled, set_autostart
from .automation_ui import AutomationEditDialog
from .hotkey import parse_hotkey
from .mcp_ui import MCPServerEditDialog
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
    ("stt", "tinyasr"): {
        "model": TINYASR_DEFAULT_MODEL,
        "language": "ru",
        "threads": 0,
        "download_root": "models/tinyasr",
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
    ("tts", "openrouter"): {
        "base_url": "https://openrouter.ai/api/v1",
        "model": "fish-audio/s3-pro:free",
        "voice": "",
        "instructions": "",
        "reference_audio": "",
        "reference_text": "",
        "reference_image": "",
        "speed": 1.0,
        "sample_rate": 44100,
        "api_key_env": "OPENROUTER_API_KEY",
    },
    ("tts", "sapi"): {"voice": ""},
    ("tts", "piper"): {
        "voice": "ru_RU-irina-medium",
        "model_dir": "models/piper",
        "device": "cpu",
        "length_scale": 1.0,
    },
    ("images", "zimage"): {
        "model_profile": "q4_k_s",
        "models_dir": "models",
    },
    ("images", "openrouter"): {
        "base_url": "https://openrouter.ai/api/v1",
        "model": "recraft/recraft-v4.1-flash-v2",
        "api_key_env": "OPENROUTER_API_KEY",
    },
}

IMAGE_CHOICES = [
    ("zimage", "Z-Image (локально)"),
    ("openrouter", "OpenRouter (облако)"),
]
IMAGE_MAX_PIXELS_CHOICES = [
    ("262144", "512×512 — 262 144 пикс. (по умолчанию)"),
    ("409600", "640×640 — 409 600 пикс."),
    ("589824", "768×768 — 589 824 пикс."),
    ("1048576", "1024×1024 — 1 048 576 пикс."),
    ("2359296", "1536×1536 — 2 359 296 пикс."),
    ("4194304", "2048×2048 — 4 194 304 пикс."),
]
OPENROUTER_IMAGE_MODEL_PRESETS = [
    "recraft/recraft-v4.1-flash-v2",
    "google/gemini-3-pro-image",
    "openai/gpt-image-2",
    "black-forest-labs/flux.2-pro",
    "bytedance-seed/seedream-4.5",
    "qwen/qwen-image-3",
    "x-ai/grok-imagine-image-2.0",
    "recraft/recraft-v4.1",
    "microsoft/mai-image-2.7",
]

LLM_CHOICES = [
    ("opencode", "OpenCode Go (подписка)"),
    ("openrouter", "OpenRouter"),
    ("local", "Локальная модель (OpenAI API)"),
]
STT_CHOICES = [
    ("local_whisper", "Локальный faster-whisper"),
    ("tinyasr", "TinyASR (локальный, компактный)"),
    ("openai", "OpenAI-совместимый API (облако / сервер)"),
]
TTS_CHOICES = [
    ("macvox", "MacVox (HTTP API)"),
    ("piper", "Piper (локальный, быстрый, CPU)"),
    ("openrouter", "OpenRouter (облако: Fish Audio, HeyGen и др.)"),
    ("voxcpm2", "VoxCPM2 (локальный скрипт)"),
    ("openai", "OpenAI-совместимый API (облако / сервер)"),
    ("sapi", "Windows SAPI (офлайн)"),
]
OPENROUTER_TTS_MODELS = [
    "fish-audio/s3-pro:free",
    "fish-audio/s2.1-pro-free:free",
    "heygen/heygen-voice-1-turbo:free",
]
OPENROUTER_TTS_VOICES = [
    "nadine",
    "tabitha",
    "bram",
    "gareth",
    "noelle",
    "meredith",
    "sabrina",
    "lucian",
    "weston",
    "vincent",
    "soren",
    "elowen",
    "jocelyn",
    "marielle",
    "corinne",
    "kieran",
    "hugh",
    "ewan",
    "jonah",
    "iona",
    "cecily",
    "simon",
    "felicity",
    "rory",
]
LANGUAGES = [
    ("", "Авто (определить язык)"),
    ("ru", "Русский"),
    ("en", "English"),
    ("de", "Deutsch"),
    ("fr", "Français"),
    ("es", "Español"),
    ("it", "Italiano"),
    ("uk", "Українська"),
    ("tr", "Türkçe"),
    ("zh", "中文"),
    ("ja", "日本語"),
    ("bg", "Български"),
]
WHISPER_MODELS = [
    ("small", "small — по умолчанию (быстрый и точный)"),
    ("whisper-large-v3-turbo", "whisper-large-v3-turbo — точнее, требует больше ресурсов"),
    ("tiny", "tiny — самый быстрый"),
    ("base", "base — быстрый"),
    ("medium", "medium — точнее, медленнее"),
    ("large-v3", "large-v3 — максимальное качество"),
]
SCREENSHOT_RESIZE_CHOICES = [
    ("0", "Оригинал (без ресайза)"),
    ("1920", "1920 px"),
    ("1600", "1600 px (по умолчанию)"),
    ("1280", "1280 px"),
    ("1024", "1024 px"),
    ("800", "800 px"),
]
PIPER_VOICES = [
    ("ru_RU-irina-medium", "ru_RU-irina-medium — Ирина (женский)"),
    ("ru_RU-dmitri-medium", "ru_RU-dmitri-medium — Дмитрий (мужской)"),
    ("ru_RU-denis-medium", "ru_RU-denis-medium — Денис"),
    ("ru_RU-ruslan-medium", "ru_RU-ruslan-medium — Руслан"),
    ("uk_UA-ukrainian_tts-medium", "uk_UA-ukrainian_tts-medium — украинский"),
    ("en_US-lessac-medium", "en_US-lessac-medium — English (US)"),
    ("en_US-amy-medium", "en_US-amy-medium — English (US)"),
    ("en_GB-alan-medium", "en_GB-alan-medium — English (UK)"),
    ("de_DE-thorsten-medium", "de_DE-thorsten-medium — Deutsch"),
    ("fr_FR-siwis-medium", "fr_FR-siwis-medium — Français"),
    ("es_ES-davefx-medium", "es_ES-davefx-medium — Español"),
    ("it_IT-riccardo-x_low", "it_IT-riccardo-x_low — Italiano"),
    ("pl_PL-darkman-medium", "pl_PL-darkman-medium — Polski"),
    ("tr_TR-dfki-medium", "tr_TR-dfki-medium — Türkçe"),
]
OPENAI_TTS_VOICES = ["alloy", "ash", "ballad", "coral", "echo", "fable", "nova", "onyx", "sage", "shimmer", "verse"]
REASONING_CHOICES = [
    ("none", "none — выключено (быстрее всего)"),
    ("", "Авто (по умолчанию модели)"),
    ("minimal", "minimal — минимальное размышление"),
    ("low", "low — быстро"),
    ("medium", "medium"),
    ("high", "high — глубже"),
    ("max", "max — максимум"),
]


class SettingsDialog(QDialog):
    settings_saved = Signal()

    def __init__(
        self,
        cfg: Config,
        config_path: Path,
        parent: QWidget | None = None,
        *,
        initial_tab: str | None = None,
        mcp_manager: Any = None,
    ):
        super().__init__(parent)
        self.cfg = cfg
        self.config_path = Path(config_path)
        self.env_path = cfg.root / ".env"
        self._mcp_manager = mcp_manager if mcp_manager is not None else MCPManager(cfg)
        self._mcp_owns_manager = mcp_manager is None
        stored_language = self.cfg.get("desktop.language", None)
        if stored_language is not None:
            set_language(stored_language)
        else:
            # Keep the current runtime language when a minimal config omits the key.
            set_language(get_language())
        self._language_before = get_language()
        self._sync_result: dict[str, Any] | None = None
        self._sync_busy = False
        self._sync_secret_fields: list[tuple[QLineEdit, QLineEdit]] = []
        self.language_changed = False
        self.setWindowTitle("Настройки MyDive")
        self.setWindowFlags(
            self.windowFlags()
            | Qt.WindowType.WindowMinimizeButtonHint
            | Qt.WindowType.WindowSystemMenuHint
        )
        screen = QGuiApplication.primaryScreen()
        if screen is not None:
            avail = screen.availableGeometry()
            width = max(520, min(820, avail.width() - 60))
            height = max(420, min(760, avail.height() - 60))
            self.resize(width, height)
        else:
            self.resize(780, 720)
        self._sapi_cache: list[str] | None = None
        self._key_fields: list[tuple[str, str, str, QLineEdit]] = []
        self._llm_pages: dict[str, Any] = {}
        self._stt_pages: dict[str, Any] = {}
        self._tts_pages: dict[str, Any] = {}
        self._images_pages: dict[str, Any] = {}
        self._tab_keys: list[str] = []
        self._initial_store_paths = resolve_store_paths(cfg)
        self._initial_memory = MemoryStore(self._initial_store_paths["memory"]).load()
        self._initial_skills = SkillStore(self._initial_store_paths["skills"]).load()

        root_layout = QVBoxLayout(self)
        self.tabs = QTabWidget(self)
        root_layout.addWidget(self.tabs)
        self._build_llm_tab()
        self._build_stt_tab()
        self._build_tts_tab()
        self._build_images_tab()
        self._build_memory_tab()
        self._build_sync_tab()
        self._build_mcp_tab()
        self._build_system_tab()
        self._build_about_tab()
        self._whisper_timer = QTimer(self)
        self._whisper_timer.setInterval(300)
        self._whisper_timer.timeout.connect(self._update_whisper_status)
        self._whisper_timer.start()
        self._tinyasr_timer = QTimer(self)
        self._tinyasr_timer.setInterval(300)
        self._tinyasr_timer.timeout.connect(self._update_tinyasr_status)
        self._tinyasr_timer.start()
        self._image_timer = QTimer(self)
        self._image_timer.setInterval(400)
        self._image_timer.timeout.connect(self._update_zimage_status)
        self._image_timer.start()
        self._piper_timer = QTimer(self)
        self._piper_timer.setInterval(350)
        self._piper_timer.timeout.connect(self._update_piper_download_status)
        self._piper_timer.start()
        self._sync_timer = QTimer(self)
        self._sync_timer.setInterval(300)
        self._sync_timer.timeout.connect(self._update_sync_status_from_worker)
        self._sync_timer.start()
        self._wake_timer = QTimer(self)
        self._wake_timer.setInterval(300)
        self._wake_timer.timeout.connect(self._update_wake_model_status)
        self._wake_timer.start()
        if initial_tab:
            self.select_tab(initial_tab)

        self._save_status_label = QLabel("", self)
        self._save_status_label.setWordWrap(True)
        self._save_status_label.setStyleSheet("color: #2e7d32;")
        root_layout.addWidget(self._save_status_label)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel, self)
        save_button = buttons.button(QDialogButtonBox.StandardButton.Save)
        if save_button is not None:
            save_button.setText("Сохранить")
        cancel_button = buttons.button(QDialogButtonBox.StandardButton.Cancel)
        if cancel_button is not None:
            cancel_button.setText("Закрыть")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        root_layout.addWidget(buttons)
        localize_widget_tree(self)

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

    def _add_tab(self, tab: QWidget, title: str) -> None:
        scroll = QScrollArea(self.tabs)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        scroll.setWidget(tab)
        self.tabs.addTab(scroll, title)

    def _line(self, value: Any = "") -> QLineEdit:
        edit = QLineEdit(self)
        edit.setText("" if value is None else str(value))
        return edit

    def _combo(self, choices: list[tuple[str, str]], current: Any) -> QComboBox:
        """Non-editable select; keeps the current value selectable even if unknown."""
        combo = QComboBox(self)
        for value, label in choices:
            combo.addItem(label, value)
        current_str = "" if current is None else str(current)
        index = combo.findData(current_str)
        if index < 0:
            combo.addItem(f"{current_str} (текущее)" if current_str else "(по умолчанию)", current_str)
            index = combo.count() - 1
        combo.setCurrentIndex(index)
        return combo

    def _editable_combo(self, values: list[str], current: Any) -> QComboBox:
        """Dropdown with valid presets; allows a custom value via typing (with hint tooltip)."""
        combo = QComboBox(self)
        combo.setEditable(True)
        combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        combo.setToolTip("Выберите значение из списка или введите своё.")
        current_str = "" if current is None else str(current).strip()
        seen: set[str] = set()
        ordered: list[str] = []
        for value in [current_str, *values]:
            text = str(value).strip()
            if text and text not in seen:
                seen.add(text)
                ordered.append(text)
        for text in ordered:
            combo.addItem(text, text)
        if current_str and combo.findText(current_str) < 0:
            combo.setEditText(current_str)
        elif current_str:
            combo.setCurrentText(current_str)
        return combo

    def _text_of(self, widget: Any) -> str:
        if isinstance(widget, QComboBox):
            return widget.currentText().strip()
        return widget.text().strip()

    @staticmethod
    def _data_of(combo: QComboBox) -> str:
        data = combo.currentData()
        return "" if data is None else str(data)

    def _key_edit(self, category: str, provider: str) -> QLineEdit:
        env_name = str(self._val(category, provider, "api_key_env") or "")
        edit = QLineEdit(self)
        edit.setEchoMode(QLineEdit.EchoMode.Password)
        if env_name and os.environ.get(env_name):
            edit.setPlaceholderText(
                tr("сохранён в {} (пусто — не менять)").format(env_name)
            )
        else:
            edit.setPlaceholderText(env_name or tr("не требуется"))
        self._key_fields.append((category, provider, env_name, edit))
        return edit

    @staticmethod
    def _fetch_macvox_voices(base_url: str) -> list[str]:
        url = base_url.rstrip("/") + "/api/voices"
        try:
            with urllib.request.urlopen(url, timeout=1.5) as response:
                payload = json.loads(response.read().decode("utf-8", errors="replace"))
            voices = payload.get("voices", []) if isinstance(payload, dict) else []
            return [str(v.get("name")) for v in voices if isinstance(v, dict) and v.get("name")]
        except Exception:  # noqa: BLE001 - server may be offline; keep current/default voice
            return []

    def _sapi_voice_names(self) -> list[str]:
        if self._sapi_cache is not None:
            return self._sapi_cache
        names: list[str] = []
        try:
            script = (
                "Add-Type -AssemblyName System.Speech; "
                "$s=New-Object System.Speech.Synthesis.SpeechSynthesizer; "
                "$s.GetInstalledVoices() | ForEach-Object { $_.VoiceInfo.Name }"
            )
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-Command", script],
                capture_output=True,
                timeout=8,
                **hidden_process_kwargs(),
            )
            names = [line.strip() for line in proc.stdout.decode("utf-8", errors="replace").splitlines() if line.strip()]
        except Exception:  # noqa: BLE001
            names = []
        self._sapi_cache = names
        return names

    def _provider_tab(self, title, choices, active, pages, builder, hint) -> QWidget:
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
        combo.currentIndexChanged.connect(lambda i: stack.setCurrentIndex(i))
        pages["__combo__"] = combo
        pages["__stack__"] = stack
        return tab

    # --- tabs -----------------------------------------------------------
    def _build_llm_tab(self) -> None:
        model_presets = {
            "opencode": ["deepseek-v4.1-flash"],
            "openrouter": [
                "deepseek/deepseek-v4.1-flash",
                "deepseek/deepseek-v4-pro",
                "deepseek/deepseek-v4-flash",
                "deepseek/deepseek-chat",
            ],
            "local": ["qwen/qwen3.6-35b-a3b"],
        }
        url_presets = {
            "opencode": ["https://opencode.ai/inference/go/openai/v1"],
            "openrouter": ["https://openrouter.ai/api/v1"],
            "local": ["http://127.0.0.1:1234/v1", "http://127.0.0.1:11434/v1", "http://127.0.0.1:8000/v1"],
        }

        def builder(page: QWidget, form: QFormLayout, value: str) -> dict[str, Any]:
            model = self._editable_combo(model_presets[value], self._val("llm", value, "model"))
            base_url = self._editable_combo(url_presets[value], self._val("llm", value, "base_url"))
            api_key = self._key_edit("llm", value)
            form.addRow("Модель:", model)
            form.addRow("Base URL:", base_url)
            form.addRow("API-ключ:", api_key)
            if value == "opencode":
                note_text = "Ключ подписки OpenCode Go хранится в локальном .env (OPENCODE_API_KEY) и не попадает в git."
            elif value == "local":
                note_text = "Локальный OpenAI-совместимый сервер (LM Studio, vLLM, Ollama). Ключ обычно не нужен."
            else:
                note_text = "Ключ OpenRouter хранится в локальном .env (OPENROUTER_API_KEY)."
            note = QLabel(note_text, page)
            note.setWordWrap(True)
            note.setStyleSheet("color: #666;")
            form.addRow("", note)
            return {"model": model, "base_url": base_url, "api_key": api_key}

        active = str(self.cfg.get("llm.active", "opencode") or "opencode")
        tab = self._provider_tab(
            "Провайдер LLM:", LLM_CHOICES, active, self._llm_pages, builder,
            "Выберите, какая языковая модель выполняет команды. Настройки каждого провайдера сохраняются отдельно.",
        )
        self._llm_combo = self._llm_pages["__combo__"]
        self._llm_stack = self._llm_pages["__stack__"]
        context_form = QFormLayout()
        context_form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        self._max_steps = QSpinBox(tab)
        self._max_steps.setRange(1, 20000)
        self._max_steps.setSingleStep(50)
        self._max_steps.setValue(int(self.cfg.get("llm.max_steps", 200)))
        self._max_steps.setToolTip("Сколько действий (шагов LLM и вызовов инструментов) разрешено на одну команду, максимум 20000.")
        self._reasoning_effort = self._combo(
            REASONING_CHOICES, str(self.cfg.get("llm.reasoning_effort", "high") or "")
        )
        self._reasoning_effort.setToolTip("none полностью выключает размышления; меньше — быстрее ответ, больше — глубже рассуждения.")
        self._context_window = QSpinBox(tab)
        self._context_window.setRange(2000, 2000000)
        self._context_window.setSingleStep(1000)
        self._context_window.setSuffix(" токенов")
        self._context_window.setValue(int(self.cfg.get("llm.context_window_tokens", 250000)))
        self._compact_ratio = QSpinBox(tab)
        self._compact_ratio.setRange(30, 95)
        self._compact_ratio.setSingleStep(5)
        self._compact_ratio.setSuffix(" %")
        self._compact_ratio.setValue(int(round(float(self.cfg.get("llm.compact_at_ratio", 0.9)) * 100)))
        context_form.addRow("Максимум действий за запрос:", self._max_steps)
        context_form.addRow("Усилие размышления (reasoning):", self._reasoning_effort)
        context_form.addRow("Окно контекста сессии:", self._context_window)
        context_form.addRow("Сжимать сессию при заполнении:", self._compact_ratio)
        tab.layout().addLayout(context_form)
        context_note = QLabel(
            "Заполнение сессии показывается полосой в индикаторе и в меню трея. При достижении порога старые сообщения "
            "автоматически суммируются, а сохранённая память подставляется заново.",
            tab,
        )
        context_note.setWordWrap(True)
        context_note.setStyleSheet("color: #666;")
        tab.layout().addWidget(context_note)
        self._add_tab(tab, "LLM")

    def _build_stt_tab(self) -> None:
        def builder(page: QWidget, form: QFormLayout, value: str) -> dict[str, Any]:
            if value == "local_whisper":
                model = self._combo(WHISPER_MODELS, self._val("stt", value, "model"))
                device = self._combo(
                    [("auto", "Авто (CUDA, если доступна)"), ("cuda", "CUDA (GPU)"), ("cpu", "CPU")],
                    self._val("stt", value, "device"),
                )
                compute = self._combo(
                    [("auto", "Авто"), ("float16", "float16"), ("int8", "int8")],
                    self._val("stt", value, "compute_type"),
                )
                language = self._combo(LANGUAGES, self._val("stt", value, "language"))
                status_label = QLabel(page)
                status_label.setWordWrap(True)
                progress = QProgressBar(page)
                progress.setRange(0, 100)
                progress.setTextVisible(False)
                progress.setFixedHeight(12)
                progress.setVisible(False)
                form.addRow("Модель:", model)
                form.addRow("Устройство:", device)
                form.addRow("Тип вычислений:", compute)
                form.addRow("Язык:", language)
                form.addRow("Готовность модели:", status_label)
                form.addRow("", progress)
                note = QLabel(
                    "Локальный faster-whisper. Модель скачивается сразу после выбора в этом окне в папку models/whisper; "
                    "прогресс и готовность показаны выше.",
                    page,
                )
                note.setWordWrap(True)
                note.setStyleSheet("color: #666;")
                form.addRow("", note)
                self._whisper_model_combo = model
                self._whisper_status_label = status_label
                self._whisper_progress = progress
                download_root = str(self.cfg.get("stt.local_whisper.download_root", "models/whisper"))
                self._whisper_download_root = self.cfg.resolve_path(download_root)
                model.currentIndexChanged.connect(self._on_whisper_model_changed)
                self._update_whisper_status()
                return {"model": model, "device": device, "compute_type": compute, "language": language}
            if value == "tinyasr":
                current_model = str(
                    self._val("stt", value, "model") or TINYASR_DEFAULT_MODEL
                )
                model_choices = [
                    (mid, tinyasr_model_label(mid)) for mid in TINYASR_MODEL_IDS
                ]
                model = self._combo(model_choices, current_model)
                language = QComboBox(page)
                threads = QSpinBox(page)
                threads.setRange(0, 64)
                threads.setSingleStep(1)
                threads.setSpecialValueText(tr("Авто"))
                threads.setValue(int(self._val("stt", value, "threads") or 0))
                threads.setToolTip(
                    tr("Количество потоков CPU для TinyASR; «Авто» выбирает до 4 потоков.")
                )
                status_label = QLabel(page)
                status_label.setWordWrap(True)
                progress = QProgressBar(page)
                progress.setRange(0, 100)
                progress.setTextVisible(False)
                progress.setFixedHeight(12)
                progress.setVisible(False)
                form.addRow("Модель:", model)
                form.addRow("Язык:", language)
                form.addRow("Потоки CPU:", threads)
                form.addRow("Готовность модели:", status_label)
                form.addRow("", progress)
                note = QLabel(
                    "Локальный TinyASR: компактные модели (~30–38 МБ) для 75 языков, быстрый CPU-инференс. "
                    "Модель и Silero VAD скачиваются после выбора в папку models/tinyasr; для автоопределения языка "
                    "дополнительно скачивается tinylid (~4 МБ).",
                    page,
                )
                note.setWordWrap(True)
                note.setStyleSheet("color: #666;")
                form.addRow("", note)
                self._tinyasr_model_combo = model
                self._tinyasr_language_combo = language
                self._tinyasr_threads_spin = threads
                self._tinyasr_status_label = status_label
                self._tinyasr_progress = progress
                download_root = str(
                    self._val("stt", value, "download_root") or "models/tinyasr"
                )
                self._tinyasr_download_root = self.cfg.resolve_path(download_root)
                self._populate_tinyasr_languages(
                    str(model.currentData() or ""),
                    str(self._val("stt", value, "language") or ""),
                )
                model.currentIndexChanged.connect(self._on_tinyasr_model_changed)
                language.currentIndexChanged.connect(self._on_tinyasr_selection_changed)
                self._update_tinyasr_status()
                return {
                    "model": model,
                    "language": language,
                    "threads": threads,
                }
            base_url = self._editable_combo(
                ["https://api.openai.com/v1", "http://127.0.0.1:8000/v1"], self._val("stt", value, "base_url")
            )
            model = self._combo(
                [("whisper-1", "whisper-1"), ("gpt-4o-mini-transcribe", "gpt-4o-mini-transcribe"), ("gpt-4o-transcribe", "gpt-4o-transcribe")],
                self._val("stt", value, "model"),
            )
            language = self._combo(LANGUAGES, self._val("stt", value, "language"))
            api_key = self._key_edit("stt", value)
            form.addRow("Base URL:", base_url)
            form.addRow("Модель:", model)
            form.addRow("Язык:", language)
            form.addRow("API-ключ:", api_key)
            return {"base_url": base_url, "model": model, "language": language, "api_key": api_key}

        active = str(self.cfg.get("stt.active", "local_whisper") or "local_whisper")
        tab = QWidget(self)
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(12, 12, 12, 12)
        top = QFormLayout()
        combo = QComboBox(tab)
        for value, label in STT_CHOICES:
            combo.addItem(label, value)
        index = combo.findData(active)
        if index < 0:
            index = 0
        combo.setCurrentIndex(index)
        top.addRow("Распознавание речи:", combo)
        layout.addLayout(top)
        info = QLabel(
            "Модуль «голос → текст»: локальный faster-whisper, компактный TinyASR или OpenAI-совместимый сервис.",
            tab,
        )
        info.setWordWrap(True)
        info.setStyleSheet("color: #666;")
        layout.addWidget(info)
        stack = QStackedWidget(tab)
        for value, _label in STT_CHOICES:
            page, form = self._new_page()
            self._stt_pages[value] = builder(page, form, value)
            stack.addWidget(page)
        stack.setCurrentIndex(index)
        combo.currentIndexChanged.connect(lambda i: stack.setCurrentIndex(i))
        combo.currentIndexChanged.connect(self._on_stt_provider_changed)
        self._stt_pages["__combo__"] = combo
        self._stt_pages["__stack__"] = stack
        self._stt_combo = combo
        self._stt_stack = stack
        layout.addWidget(stack)
        self._add_voice_controls(tab, layout)
        self._add_tab(tab, "Распознавание речи")

    def _populate_tinyasr_languages(self, model_id: str, current: Any = "") -> None:
        combo = getattr(self, "_tinyasr_language_combo", None)
        if combo is None:
            return
        combo.blockSignals(True)
        combo.clear()
        combo.addItem(tr("Авто (определить язык)"), "")
        for code in tinyasr_model_languages(str(model_id or "")):
            combo.addItem(tinyasr_language_label(code), code)
        requested = str(current or "").strip()
        index = combo.findData(requested) if requested else 0
        if index < 0 and requested:
            try:
                resolved = resolve_tinyasr_language(str(model_id), requested)
            except ValueError:
                resolved = None
            if resolved is not None:
                index = combo.findData(resolved)
        if index < 0:
            index = 1 if combo.count() > 1 else 0
        combo.setCurrentIndex(index)
        combo.blockSignals(False)

    def _on_tinyasr_model_changed(self, _index: int = 0) -> None:
        combo = getattr(self, "_tinyasr_model_combo", None)
        if combo is None:
            return
        language_combo = getattr(self, "_tinyasr_language_combo", None)
        current = language_combo.currentData() if language_combo is not None else ""
        self._populate_tinyasr_languages(str(combo.currentData() or ""), current)
        self._on_tinyasr_selection_changed()

    def _on_tinyasr_selection_changed(self, _index: int = 0) -> None:
        combo = getattr(self, "_tinyasr_model_combo", None)
        root = getattr(self, "_tinyasr_download_root", None)
        if combo is None or root is None:
            return
        model_id = str(combo.currentData() or "")
        language_combo = getattr(self, "_tinyasr_language_combo", None)
        language = str(language_combo.currentData() or "") if language_combo is not None else ""
        if model_id:
            try:
                state = tinyasr_download_state(root, model_id, language)
                if state.get("state") in {"missing", "error"}:
                    start_tinyasr_download(root, model_id, language)
            except Exception:  # noqa: BLE001 - UI status reports errors
                pass
        self._update_tinyasr_status()

    def _on_stt_provider_changed(self, _index: int = 0) -> None:
        combo = getattr(self, "_stt_combo", None)
        if combo is not None and str(combo.currentData() or "") == "tinyasr":
            self._on_tinyasr_selection_changed()

    def _update_tinyasr_status(self) -> None:
        combo = getattr(self, "_tinyasr_model_combo", None)
        label = getattr(self, "_tinyasr_status_label", None)
        progress = getattr(self, "_tinyasr_progress", None)
        root = getattr(self, "_tinyasr_download_root", None)
        if combo is None or label is None or progress is None or root is None:
            return
        model = str(combo.currentData() or "")
        if not model:
            label.setText("")
            progress.setVisible(False)
            return
        language_combo = getattr(self, "_tinyasr_language_combo", None)
        language = str(language_combo.currentData() or "") if language_combo is not None else ""
        state = tinyasr_download_state(root, model, language)
        status = str(state.get("state", "missing"))
        if status == "ready":
            size = int(state.get("downloaded") or state.get("total") or 0)
            label.setText(
                tr("Модель «{}» готова ✓{}").format(
                    model, f" ({format_bytes(size)})" if size else ""
                )
            )
            label.setStyleSheet("color: #2e7d32;")
            progress.setVisible(False)
        elif status == "downloading":
            downloaded = int(state.get("downloaded") or 0)
            total = int(state.get("total") or 0)
            if total > 0:
                percent = max(0, min(100, int(downloaded * 100 / total)))
                progress.setRange(0, 100)
                progress.setValue(percent)
                label.setText(
                    tr("Скачивается модель «{}»: {}% ({} из {})").format(
                        model, percent, format_bytes(downloaded), format_bytes(total)
                    )
                )
            else:
                progress.setRange(0, 0)
                label.setText(
                    tr("Скачивается модель «{}»: {}").format(
                        model, format_bytes(downloaded)
                    )
                )
            label.setStyleSheet("color: #1565c0;")
            progress.setVisible(True)
        elif status == "error":
            label.setText(
                tr("Ошибка загрузки модели «{}»: {}").format(
                    model, state.get("error") or tr("неизвестная ошибка")
                )
            )
            label.setStyleSheet("color: #c62828;")
            progress.setVisible(False)
        else:
            label.setText(
                tr("Модель «{}» не загружена — загрузка начнётся после выбора модели или сохранения настроек.").format(
                    model
                )
            )
            label.setStyleSheet("color: #666;")
            progress.setVisible(False)

    def _on_whisper_model_changed(self, _index: int = 0) -> None:
        combo = getattr(self, "_whisper_model_combo", None)
        if combo is None:
            return
        model = str(combo.currentData() or "")
        root = getattr(self, "_whisper_download_root", None)
        if not model or root is None:
            return
        state = whisper_download_state(root, model)
        if state.get("state") in {"missing", "error"}:
            start_whisper_download(root, model)
        self._update_whisper_status()

    def _on_continuous_whisper_model_changed(self, _index: int = 0) -> None:
        mode = getattr(self, "_listening_mode", None)
        if mode is not None and mode.currentData() != "continuous_whisper":
            return
        combo = getattr(self, "_continuous_whisper_model", None)
        root = getattr(self, "_continuous_whisper_download_root", None)
        if combo is None or root is None:
            return
        model = str(combo.currentData() or "")
        if not model:
            return
        state = whisper_download_state(root, model)
        if state.get("state") in {"missing", "error"}:
            start_whisper_download(root, model)
        self._update_continuous_whisper_status()

    def _sync_listening_mode_ui(self, *_args: Any) -> None:
        combo = getattr(self, "_listening_mode", None)
        if combo is None:
            return
        continuous = combo.currentData() == "continuous_whisper"
        for widget in getattr(self, "_wake_mode_widgets", []):
            try:
                widget.setEnabled(not continuous)
            except Exception:  # noqa: BLE001
                pass
        for widget in getattr(self, "_continuous_mode_widgets", []):
            try:
                widget.setEnabled(continuous)
            except Exception:  # noqa: BLE001
                pass
        if continuous:
            self._on_continuous_whisper_model_changed()
        self._update_continuous_whisper_status()

    def _update_continuous_whisper_status(self) -> None:
        label = getattr(self, "_continuous_whisper_status", None)
        progress = getattr(self, "_continuous_whisper_progress", None)
        combo = getattr(self, "_continuous_whisper_model", None)
        root = getattr(self, "_continuous_whisper_download_root", None)
        if label is None or progress is None or combo is None or root is None:
            return
        model = str(combo.currentData() or "")
        if not model:
            label.setText("")
            progress.setVisible(False)
            return
        state = whisper_download_state(root, model)
        status = str(state.get("state", "missing"))
        if status == "ready":
            size = int(state.get("downloaded") or state.get("total") or 0)
            label.setText(
                tr("Модель «{}» готова ✓{}").format(
                    model, f" ({format_bytes(size)})" if size else ""
                )
            )
            label.setStyleSheet("color: #2e7d32;")
            progress.setVisible(False)
        elif status == "downloading":
            downloaded = int(state.get("downloaded") or 0)
            total = int(state.get("total") or 0)
            if total > 0:
                percent = max(0, min(100, int(downloaded * 100 / total)))
                progress.setRange(0, 100)
                progress.setValue(percent)
                label.setText(
                    tr("Скачивается модель «{}»: {}% ({} из {})").format(
                        model, percent, format_bytes(downloaded), format_bytes(total)
                    )
                )
            else:
                progress.setRange(0, 0)
                label.setText(
                    tr("Скачивается модель «{}»: {}").format(model, format_bytes(downloaded))
                )
            label.setStyleSheet("color: #1565c0;")
            progress.setVisible(True)
        elif status == "error":
            label.setText(
                tr("Ошибка загрузки модели «{}»: {}").format(
                    model, state.get("error") or tr("неизвестная ошибка")
                )
            )
            label.setStyleSheet("color: #c62828;")
            progress.setVisible(False)
        else:
            label.setText(
                tr("Модель «{}» не загружена — загрузка начнётся после включения непрерывного слушания или выбора модели.").format(
                    model
                )
            )
            label.setStyleSheet("color: #666;")
            progress.setVisible(False)

    def _update_whisper_status(self) -> None:
        combo = getattr(self, "_whisper_model_combo", None)
        label = getattr(self, "_whisper_status_label", None)
        progress = getattr(self, "_whisper_progress", None)
        root = getattr(self, "_whisper_download_root", None)
        if combo is None or label is None or progress is None or root is None:
            return
        model = str(combo.currentData() or "")
        if not model:
            return
        state = whisper_download_state(root, model)
        status = str(state.get("state", "missing"))
        if status == "ready":
            size = int(state.get("downloaded") or state.get("total") or 0)
            label.setText(
                tr("Модель «{}» готова ✓{}").format(
                    model, f" ({format_bytes(size)})" if size else ""
                )
            )
            label.setStyleSheet("color: #2e7d32;")
            progress.setVisible(False)
        elif status == "downloading":
            downloaded = int(state.get("downloaded") or 0)
            total = int(state.get("total") or 0)
            if total > 0:
                percent = max(0, min(100, int(downloaded * 100 / total)))
                progress.setRange(0, 100)
                progress.setValue(percent)
                label.setText(
                    tr("Скачивается модель «{}»: {}% ({} из {})").format(
                        model, percent, format_bytes(downloaded), format_bytes(total)
                    )
                )
            else:
                progress.setRange(0, 0)
                label.setText(
                    tr("Скачивается модель «{}»: {}").format(model, format_bytes(downloaded))
                )
            label.setStyleSheet("color: #1565c0;")
            progress.setVisible(True)
        elif status == "error":
            label.setText(
                tr("Ошибка загрузки модели «{}»: {}").format(
                    model, state.get("error") or tr("неизвестная ошибка")
                )
            )
            label.setStyleSheet("color: #c62828;")
            progress.setVisible(False)
        else:
            label.setText(
                tr("Модель «{}» не загружена — начнётся загрузка после выбора модели.").format(model)
            )
            label.setStyleSheet("color: #666;")
            progress.setVisible(False)
        self._update_continuous_whisper_status()

    def _build_tts_tab(self) -> None:
        def builder(page: QWidget, form: QFormLayout, value: str) -> dict[str, Any]:
            if value == "macvox":
                base_text = str(self._val("tts", value, "base_url"))
                base_url = self._editable_combo(["http://10.100.1.77:8080"], base_text)
                current_voice = str(self._val("tts", value, "voice") or "hazel")
                voices = self._fetch_macvox_voices(base_text)
                for fallback in (current_voice, "hazel"):
                    if fallback not in voices:
                        voices.append(fallback)
                voice = self._combo([(v, v) for v in voices], current_voice)
                mode = self._combo([("clone", "clone (клон голоса)"), ("design", "design (описание голоса)")], self._val("tts", value, "mode"))
                fmt = self._combo([(x, x) for x in ("wav", "mp3", "flac", "ogg", "opus", "m4a")], self._val("tts", value, "format"))
                api_key = self._key_edit("tts", value)
                form.addRow("Base URL:", base_url)
                form.addRow("Голос (с сервера MacVox):", voice)
                form.addRow("Режим:", mode)
                form.addRow("Формат:", fmt)
                form.addRow("API-ключ (необязательно):", api_key)
                hint = "Список голосов загружается с сервера MacVox; при недоступности доступен текущий голос/hazel."
                note = QLabel(hint, page)
                note.setWordWrap(True)
                note.setStyleSheet("color: #666;")
                form.addRow("", note)
                return {"base_url": base_url, "voice": voice, "mode": mode, "format": fmt, "api_key": api_key}
            if value == "voxcpm2":
                script = self._editable_combo(
                    ["~/.config/opencode/skills/speak-text-vox/scripts/speak.ps1"],
                    self._val("tts", value, "script_path"),
                )
                mode = self._combo([("", "По умолчанию из скрипта"), ("design", "design"), ("reference", "reference")], self._val("tts", value, "mode"))
                device = self._combo([("", "По умолчанию из скрипта"), ("cuda", "cuda"), ("cpu", "cpu")], self._val("tts", value, "device"))
                description = self._line(self._val("tts", value, "description"))
                description.setPlaceholderText("Например: спокойный женский голос, чёткая дикция")
                form.addRow("Скрипт VoxCPM2:", script)
                form.addRow("Режим:", mode)
                form.addRow("Устройство:", device)
                form.addRow("Описание голоса:", description)
                note = QLabel("Локальный VoxCPM2 через скрипт speak-text-vox. Требует установленный runtime.", page)
                note.setWordWrap(True)
                note.setStyleSheet("color: #666;")
                form.addRow("", note)
                return {"script_path": script, "mode": mode, "device": device, "description": description}
            if value == "openai":
                base_url = self._editable_combo(["https://api.openai.com/v1"], self._val("tts", value, "base_url"))
                model = self._combo(
                    [("gpt-4o-mini-tts", "gpt-4o-mini-tts"), ("tts-1", "tts-1"), ("tts-1-hd", "tts-1-hd")],
                    self._val("tts", value, "model"),
                )
                voice = self._combo([(v, v) for v in OPENAI_TTS_VOICES], self._val("tts", value, "voice"))
                api_key = self._key_edit("tts", value)
                form.addRow("Base URL:", base_url)
                form.addRow("Модель:", model)
                form.addRow("Голос:", voice)
                form.addRow("API-ключ:", api_key)
                return {"base_url": base_url, "model": model, "voice": voice, "api_key": api_key}
            if value == "openrouter":
                base_url = self._editable_combo(
                    ["https://openrouter.ai/api/v1"], self._val("tts", value, "base_url")
                )
                model = self._editable_combo(
                    OPENROUTER_TTS_MODELS, self._val("tts", value, "model")
                )
                model.setToolTip(
                    "Модель OpenRouter TTS: fish-audio/s3-pro:free, fish-audio/s2.1-pro-free:free, "
                    "heygen/heygen-voice-1-turbo:free или введите ID другой модели вручную."
                )
                voice_value = str(self._val("tts", value, "voice") or "")
                voice = self._editable_combo(OPENROUTER_TTS_VOICES, voice_value)
                if voice.lineEdit() is not None:
                    voice.lineEdit().setPlaceholderText("по умолчанию / ID голоса (напр. nadine)")
                instructions = self._line(self._val("tts", value, "instructions"))
                instructions.setPlaceholderText("напр.: говори тепло и негромко, как сказочник")
                reference_audio = self._editable_combo(
                    ["", "artifacts/audio/sample.wav"],
                    self._val("tts", value, "reference_audio"),
                )
                reference_audio.setToolTip(
                    "Клонирование голоса: путь к локальному WAV/MP3 (до 15 МБ) или публичный https:// URL образца речи."
                )
                reference_text = self._line(self._val("tts", value, "reference_text"))
                reference_text.setPlaceholderText("транскрипт образца речи (необязательно)")
                reference_image = self._editable_combo(
                    ["", "artifacts/images/portrait.png"],
                    self._val("tts", value, "reference_image"),
                )
                reference_image.setToolTip(
                    "Дизайн голоса по изображению или картинка сцены: путь к JPEG/PNG/WebP или https:// URL."
                )
                speed = QDoubleSpinBox(page)
                speed.setRange(0.5, 2.0)
                speed.setDecimals(2)
                speed.setSingleStep(0.05)
                speed.setValue(float(self._val("tts", value, "speed")))
                speed.setToolTip("Множитель скорости для моделей, которые его поддерживают; HeyGen только 1.0.")
                sample_rate = self._combo(
                    [
                        ("44100", "44100 Гц (Fish Audio / HeyGen)"),
                        ("24000", "24000 Гц"),
                        ("48000", "48000 Гц"),
                        ("22050", "22050 Гц"),
                        ("16000", "16000 Гц"),
                    ],
                    str(self._val("tts", value, "sample_rate") or 44100),
                )
                api_key = self._key_edit("tts", value)
                form.addRow("Base URL:", base_url)
                form.addRow("Модель TTS:", model)
                form.addRow("Голос (готовый / ID):", voice)
                form.addRow("Инструкции / интонация / дизайн:", instructions)
                form.addRow("Референс для клонирования (WAV/MP3 или URL):", reference_audio)
                form.addRow("Транскрипт референса:", reference_text)
                form.addRow("Изображение для дизайна/сцены:", reference_image)
                form.addRow("Скорость:", speed)
                form.addRow("Частота PCM:", sample_rate)
                form.addRow("API-ключ (OpenRouter):", api_key)
                note = QLabel(
                    "OpenRouter TTS (/audio/speech): готовые голоса, клонирование по референсу (WAV/MP3 путь "
                    "или URL + необязательный транскрипт), дизайн/интонация через инструкции и изображение "
                    "(поддерживается моделями вроде Seed Audio для дизайна или HeyGen для сцены вместе с "
                    "референсом). В ответе возвращается PCM, который оборачивается в WAV. Ассистент может "
                    "на лету использовать разные голоса/интонации/клоны через инструмент speak. Ключ "
                    "OPENROUTER_API_KEY общий с OpenRouter LLM/генерацией изображений.",
                    page,
                )
                note.setWordWrap(True)
                note.setStyleSheet("color: #666;")
                form.addRow("", note)
                return {
                    "base_url": base_url,
                    "model": model,
                    "voice": voice,
                    "instructions": instructions,
                    "reference_audio": reference_audio,
                    "reference_text": reference_text,
                    "reference_image": reference_image,
                    "speed": speed,
                    "sample_rate": sample_rate,
                    "api_key": api_key,
                }
            if value == "piper":
                model_dir_text = str(self._val("tts", value, "model_dir") or "models/piper")
                resolved_dir = self.cfg.resolve_path(model_dir_text)
                installed_ids = piper_voice_store.installed_voices(resolved_dir)
                presets = [vid for vid, _label in PIPER_VOICES]
                for vid in installed_ids:
                    if vid not in presets:
                        presets.append(vid)
                current_voice = str(self._val("tts", value, "voice") or "ru_RU-irina-medium")
                voice = self._editable_combo(presets, current_voice)
                voice.setToolTip("Голос Piper. Можно выбрать из списка или ввести ID голоса и скачать его ниже.")
                model_dir = self._editable_combo(["models/piper"], model_dir_text)
                device = self._combo(
                    [("cpu", "CPU (быстро, достаточно процессора)"), ("cuda", "CUDA (если есть видеокарта)")],
                    self._val("tts", value, "device"),
                )
                length_scale = QDoubleSpinBox(page)
                length_scale.setRange(0.5, 2.0)
                length_scale.setDecimals(2)
                length_scale.setSingleStep(0.05)
                length_scale.setValue(float(self._val("tts", value, "length_scale")))
                length_scale.setToolTip("Медленность речи: 1.0 — обычная; чем выше значение, тем медленнее речь (0.5 — быстро, 2.0 — медленно).")
                form.addRow("Голос:", voice)
                form.addRow("Папка моделей:", model_dir)
                form.addRow("Устройство:", device)
                form.addRow("Медленность речи (length_scale):", length_scale)
                installed_note = QLabel(page)
                installed_note.setWordWrap(True)
                installed_note.setStyleSheet("color: #666;")
                form.addRow("", installed_note)
                download_row = QWidget(page)
                dl_layout = QHBoxLayout(download_row)
                dl_layout.setContentsMargins(0, 0, 0, 0)
                download_voice = self._editable_combo(
                    presets,
                    str(self._val("tts", value, "voice") or "ru_RU-denis-medium"),
                )
                download_voice.setToolTip(
                    "Выберите голос или введите ID голоса Piper (например en_US-lessac-medium) и нажмите «Скачать голос»."
                )
                download_button = QPushButton("Скачать голос", page)
                dl_layout.addWidget(download_voice, 1)
                dl_layout.addWidget(download_button)
                form.addRow("Дополнительные голоса Piper:", download_row)
                download_status = QLabel("Голоса Piper скачиваются с Hugging Face в папку моделей.", page)
                download_status.setWordWrap(True)
                download_status.setStyleSheet("color: #666;")
                download_progress = QProgressBar(page)
                download_progress.setRange(0, 0)
                download_progress.setFixedHeight(10)
                download_progress.setTextVisible(False)
                download_progress.setVisible(False)
                form.addRow("", download_status)
                form.addRow("", download_progress)
                page_data: dict[str, Any] = {
                    "voice": voice,
                    "model_dir": model_dir,
                    "device": device,
                    "length_scale": length_scale,
                    "download_voice": download_voice,
                    "download_button": download_button,
                    "download_status": download_status,
                    "download_progress": download_progress,
                    "installed_note": installed_note,
                }

                def update_installed_note() -> None:
                    target = self.cfg.resolve_path(self._text_of(model_dir) or "models/piper")
                    installed_list = piper_voice_store.installed_voices(target)
                    parts = [f"{vid}: {'✓' if vid in installed_list else '-'}" for vid in presets[:10]]
                    extra = [vid for vid in installed_list if vid not in presets[:10]]
                    parts.extend(f"{vid}: ✓" for vid in extra)
                    installed_note.setText(
                        tr("Piper — быстрый локальный синтез речи (CPU). Голоса: {}").format(
                            ", ".join(parts)
                        )
                    )

                page_data["update_installed_note"] = update_installed_note
                update_installed_note()

                def on_download() -> None:
                    chosen = self._text_of(download_voice)
                    if not chosen:
                        download_status.setText(tr("Укажите ID голоса, например ru_RU-denis-medium."))
                        download_status.setStyleSheet("color: #c62828;")
                        return
                    target_dir = self.cfg.resolve_path(self._text_of(model_dir) or "models/piper")
                    try:
                        piper_voice_store.start_voice_download(target_dir, chosen)
                    except Exception as exc:  # noqa: BLE001
                        download_status.setText(tr("Ошибка: {}").format(exc))
                        download_status.setStyleSheet("color: #c62828;")
                        return
                    page_data["_last_download_dir"] = target_dir
                    page_data["_last_download_voice"] = chosen
                    download_status.setText(tr("Скачивание голоса «{}»...").format(chosen))
                    download_status.setStyleSheet("color: #1565c0;")
                    download_progress.setVisible(True)
                    download_progress.setRange(0, 0)

                download_button.clicked.connect(on_download)
                model_dir.currentTextChanged.connect(lambda _text: update_installed_note())
                return page_data
            # sapi
            choices = [("", "Авто (русский голос для кириллицы)")] + [(name, name) for name in self._sapi_voice_names()]
            current_sapi = str(self._val("tts", value, "voice") or "")
            voice = self._combo(choices, current_sapi)
            form.addRow("Голос (установленные в Windows):", voice)
            note = QLabel("Встроенный синтез Windows (System.Speech), работает офлайн. По умолчанию голос выбирается по языку текста.", page)
            note.setWordWrap(True)
            note.setStyleSheet("color: #666;")
            form.addRow("", note)
            return {"voice": voice}

        active = str(self.cfg.get("tts.active", "macvox") or "macvox")
        tab = self._provider_tab(
            "Синтез речи:", TTS_CHOICES, active, self._tts_pages, builder,
            "Модуль «текст → голос». Смена провайдера применяется сразу после сохранения и перезапуска ассистента.",
        )
        self._tts_combo = self._tts_pages["__combo__"]
        self._tts_stack = self._tts_pages["__stack__"]
        self._add_tab(tab, "Синтез речи")

    def _build_images_tab(self) -> None:
        def builder(page: QWidget, form: QFormLayout, value: str) -> dict[str, Any]:
            if value == "zimage":
                profile = self._combo(ZIMAGE_PROFILE_CHOICES, self._val("images", value, "model_profile"))
                models_dir = self._editable_combo(["models"], self._val("images", value, "models_dir"))
                status_label = QLabel(page)
                status_label.setWordWrap(True)
                progress = QProgressBar(page)
                progress.setRange(0, 100)
                progress.setTextVisible(False)
                progress.setFixedHeight(12)
                progress.setVisible(False)
                runtime_status_label = QLabel(page)
                runtime_status_label.setWordWrap(True)
                buttons_row = QWidget(page)
                buttons_layout = QHBoxLayout(buttons_row)
                buttons_layout.setContentsMargins(0, 0, 0, 0)
                download_btn = QPushButton("Скачать выбранную модель", buttons_row)
                refresh_btn = QPushButton("Обновить статус", buttons_row)
                buttons_layout.addWidget(download_btn)
                buttons_layout.addWidget(refresh_btn)
                buttons_layout.addStretch(1)
                form.addRow("Модель Z-Image:", profile)
                form.addRow("Папка моделей:", models_dir)
                form.addRow("Готовность модели:", status_label)
                form.addRow("", progress)
                form.addRow("Runtime stable-diffusion.cpp:", runtime_status_label)
                form.addRow("", buttons_row)
                note = QLabel(
                    "Модель Z-Image генерируется локально через stable-diffusion.cpp (GGUF, CUDA): "
                    "загружается в память по команде load или при генерации и выгружается командой unload. "
                    "Модели не входят в установщик: выбранный профиль скачивается с Hugging Face в общую "
                    "папку models (кнопкой или автоматически при первой генерации). Runtime stable-diffusion.cpp "
                    "входит в поставку MyDive и запускается из комплекта программы.",
                    page,
                )
                note.setWordWrap(True)
                note.setStyleSheet("color: #666;")
                form.addRow("", note)
                self._zimage_profile = profile
                self._zimage_models_dir = models_dir
                self._zimage_status_label = status_label
                self._zimage_progress = progress
                self._zimage_download_btn = download_btn
                self._zimage_runtime_status_label = runtime_status_label
                profile.currentIndexChanged.connect(lambda _i=0: self._update_zimage_status())
                models_dir.currentTextChanged.connect(lambda _t="": self._update_zimage_status())
                download_btn.clicked.connect(self._download_zimage_clicked)
                refresh_btn.clicked.connect(self._update_zimage_status)
                self._update_zimage_status()
                return {
                    "model_profile": profile,
                    "models_dir": models_dir,
                }
            base_url = self._editable_combo(
                ["https://openrouter.ai/api/v1"], self._val("images", value, "base_url")
            )
            model = self._editable_combo(
                OPENROUTER_IMAGE_MODEL_PRESETS, self._val("images", value, "model")
            )
            api_key = self._key_edit("images", value)
            form.addRow("Base URL:", base_url)
            form.addRow("Модель генерации:", model)
            form.addRow("API-ключ (OpenRouter):", api_key)
            note = QLabel(
                "Облачная генерация через OpenRouter Images API. Модель можно выбрать из списка или ввести "
                "ID вручную; используется ключ OPENROUTER_API_KEY (тот же, что для LLM OpenRouter).",
                page,
            )
            note.setWordWrap(True)
            note.setStyleSheet("color: #666;")
            form.addRow("", note)
            return {"base_url": base_url, "model": model, "api_key": api_key}

        active = str(self.cfg.get("images.active", "zimage") or "zimage")
        tab = self._provider_tab(
            "Генерация изображений:",
            IMAGE_CHOICES,
            active,
            self._images_pages,
            builder,
            "Модуль «текст → картинка»: локальный Z-Image-Turbo (stable-diffusion.cpp) или облачный OpenRouter. "
            "Настройки каждого провайдера сохраняются отдельно.",
        )
        self._images_combo = self._images_pages["__combo__"]
        self._images_stack = self._images_pages["__stack__"]
        self._images_enabled = QCheckBox("Включить генерацию изображений", tab)
        self._images_enabled.setChecked(bool(self.cfg.get("images.enabled", False)))
        self._images_enabled.setToolTip(
            "Если выключено, инструмент imagegen не подключается к ассистенту, и на просьбу нарисовать "
            "картинку он отвечает, что генерация изображений отключена (включается в Настройки → "
            "«Генерация изображений»)."
        )
        self._images_max_pixels = self._combo(
            IMAGE_MAX_PIXELS_CHOICES,
            str(int(self.cfg.get("images.max_pixels", 262144) or 262144)),
        )
        self._images_max_pixels.setToolTip(
            "Максимальное разрешение задаётся числом пикселей (ширина × высота). Ассистент может сам "
            "выбирать пропорции изображения, но общее количество пикселей не превысит выбранное значение; "
            "превышающие запросы масштабируются пропорционально."
        )
        max_pixels_form = QFormLayout()
        max_pixels_form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        max_pixels_form.addRow("Максимальное разрешение (пикселей):", self._images_max_pixels)
        tab_layout = tab.layout()
        if isinstance(tab_layout, QVBoxLayout):
            tab_layout.insertWidget(0, self._images_enabled)
            tab_layout.insertLayout(1, max_pixels_form)
        self._add_tab(tab, "Генерация изображений")

    def _image_models_path(self, text: str | None = None) -> Path:
        if text is None:
            text = self._text_of(self._zimage_models_dir)
        value = str(text or "").strip() or "models"
        return self.cfg.resolve_path(value)

    def _download_zimage_clicked(self) -> None:
        combo = getattr(self, "_zimage_profile", None)
        if combo is None:
            return
        profile = str(combo.currentData() or "q4_k_s")
        root = self._image_models_path()
        try:
            start_zimage_download(root, profile)
        except Exception as exc:  # noqa: BLE001 - show download error in the status label
            try:
                label = self._zimage_status_label
                label.setText(tr("Не удалось начать загрузку модели «{}»: {}").format(profile, exc))
                label.setStyleSheet("color: #c62828;")
            except Exception:  # noqa: BLE001
                pass
            return
        self._update_zimage_status()

    def _update_zimage_runtime_status(self, runtime: dict[str, Any]) -> None:
        label = getattr(self, "_zimage_runtime_status_label", None)
        if label is None:
            return
        if bool(runtime.get("available")):
            runtime_dir = str(runtime.get("runtime_dir", "") or "")
            suffix = f" ({runtime_dir})" if runtime_dir else ""
            label.setText(tr("Runtime stable-diffusion.cpp: готов ✓") + suffix)
            label.setStyleSheet("color: #2e7d32;")
        else:
            missing = ", ".join(str(name) for name in runtime.get("missing", []) or [])
            label.setText(
                tr(
                    "Runtime stable-diffusion.cpp не найден: {}. Переустановите или обновите MyDive."
                ).format(missing or "sd-server.exe")
            )
            label.setStyleSheet("color: #c62828;")

    def _update_zimage_status(self) -> None:
        combo = getattr(self, "_zimage_profile", None)
        label = getattr(self, "_zimage_status_label", None)
        progress = getattr(self, "_zimage_progress", None)
        models_edit = getattr(self, "_zimage_models_dir", None)
        if combo is None or label is None or progress is None or models_edit is None:
            return
        profile = str(combo.currentData() or "q4_k_s")
        runtime: dict[str, Any] = {"available": False, "missing": ["sdcpp"]}
        try:
            runtime = zimage_runtime_status(self.cfg.root)
            self._update_zimage_runtime_status(runtime)
            models_path = self._image_models_path(self._text_of(models_edit))
            state = zimage_download_state(models_path, profile)
        except Exception as exc:  # noqa: BLE001 - status label must never crash the dialog
            label.setText(tr("Не удалось проверить модель «{}»: {}").format(profile, exc))
            label.setStyleSheet("color: #c62828;")
            progress.setVisible(False)
            return
        status = str(state.get("state", "missing"))
        runtime_ok = bool(runtime.get("available"))
        if runtime_ok:
            runtime_note = tr("runtime ✓")
        else:
            missing = ", ".join(str(name) for name in runtime.get("missing", []))
            runtime_note = tr("нет пакетов: {}").format(missing or "imagegen")
        if status == "ready":
            size = int(state.get("total") or 0)
            label.setText(
                tr("Модель «{}» готова ✓ ({}) · {}").format(
                    profile, format_image_bytes(size), runtime_note
                )
            )
            label.setStyleSheet("color: #2e7d32;" if runtime_ok else "color: #ef6c00;")
            progress.setVisible(False)
        elif status == "downloading":
            downloaded = int(state.get("downloaded") or 0)
            total = int(state.get("total") or 0)
            if total > 0:
                percent = max(0, min(100, int(downloaded * 100 / total)))
                progress.setRange(0, 100)
                progress.setValue(percent)
                label.setText(
                    tr("Скачивается модель «{}»: {}% ({} из {}) · {}").format(
                        profile,
                        percent,
                        format_image_bytes(downloaded),
                        format_image_bytes(total),
                        runtime_note,
                    )
                )
            else:
                progress.setRange(0, 0)
                label.setText(
                    tr("Скачивается модель «{}»: {} · {}").format(
                        profile, format_image_bytes(downloaded), runtime_note
                    )
                )
            label.setStyleSheet("color: #1565c0;")
            progress.setVisible(True)
        elif status == "error":
            label.setText(
                tr("Ошибка загрузки модели «{}»: {} · {}").format(
                    profile, state.get("error") or tr("неизвестная ошибка"), runtime_note
                )
            )
            label.setStyleSheet("color: #c62828;")
            progress.setVisible(False)
        else:
            total = int(state.get("total") or 0)
            label.setText(
                tr("Модель «{}» не загружена (нужно {}) · {}").format(
                    profile, format_image_bytes(total), runtime_note
                )
            )
            label.setStyleSheet("color: #666;" if runtime_ok else "color: #ef6c00;")
            progress.setVisible(False)

    def _input_device_choices(self, current: str) -> list[tuple[str, str]]:
        choices: list[tuple[str, str]] = [("", "Системный по умолчанию (следовать за системой)")]
        default_name = ""
        try:
            key = system_default_input_key()
            if key is not None:
                default_name = str(key[1] or "")
        except Exception:  # noqa: BLE001 - PortAudio may be unavailable
            default_name = ""
        try:
            devices = list_input_devices()
        except Exception:  # noqa: BLE001
            devices = []
        seen: set[str] = set()
        for dev in devices:
            name = str(dev.get("name", "") or "").strip()
            if not name or name in seen:
                continue
            seen.add(name)
            label = name
            host = str(dev.get("hostapi", "") or "").strip()
            if host:
                label += f" — {host}"
            if default_name and name == default_name:
                label += " (системный по умолчанию)"
            choices.append((name, label))
        if current and current not in {value for value, _label in choices}:
            choices.append((current, f"{current} (текущее)"))
        return choices

    def _populate_input_devices(self, current: str | None = None) -> None:
        if current is None:
            if hasattr(self, "_input_device"):
                current = str(self._input_device.currentData() or "")
            else:
                current = str(self.cfg.get("audio.input_device", "") or "")
        choices = self._input_device_choices(current)
        combo = self._input_device
        combo.blockSignals(True)
        combo.clear()
        for value, label in choices:
            combo.addItem(label, value)
        index = combo.findData(current)
        if index < 0:
            index = 0
        combo.setCurrentIndex(index)
        combo.blockSignals(False)

    def _open_guide(self) -> None:
        try:
            from ..guide import open_user_guide

            if not open_user_guide(self):
                QMessageBox.information(
                    self,
                    "Инструкция",
                    "Не удалось открыть инструкцию. Файл: docs/user_guide/index.html",
                )
        except Exception as exc:  # noqa: BLE001
            QMessageBox.information(self, "Инструкция", f"Не удалось открыть инструкцию: {exc}")

    def select_tab(self, name: str) -> None:
        mapping = {
            "llm": 0,
            "stt": 1,
            "voice": 1,
            "tts": 2,
            "images": 3,
            "memory": 4,
            "sync": 5,
            "mcp": 6,
            "system": 7,
            "about": 8,
        }
        key = str(name or "").strip().lower()
        index = mapping.get(key)
        if index is None or index < 0 or index >= self.tabs.count():
            return
        self.tabs.setCurrentIndex(index)

    def _wake_model_choice(self) -> str:
        combo = getattr(self, "_wake_model_path", None)
        return self._text_of(combo) if combo is not None else ""

    def _start_wake_model_download(self) -> None:
        chosen = self._wake_model_choice()
        status_label = getattr(self, "_wake_model_status", None)
        if not chosen:
            if status_label is not None:
                status_label.setText(tr("Укажите путь или выберите модель Vosk."))
                status_label.setStyleSheet("color: #c62828;")
            return
        try:
            start_wake_model_download(self.cfg, chosen)
        except Exception as exc:  # noqa: BLE001
            if status_label is not None:
                status_label.setText(tr("Ошибка запуска загрузки модели Vosk: {}").format(exc))
                status_label.setStyleSheet("color: #c62828;")
            return
        self._update_wake_model_status()

    def _update_wake_model_status(self) -> None:
        combo = getattr(self, "_wake_model_path", None)
        status_label = getattr(self, "_wake_model_status", None)
        progress = getattr(self, "_wake_model_progress", None)
        button = getattr(self, "_wake_download_button", None)
        if combo is None or status_label is None or progress is None:
            return
        chosen = self._text_of(combo)
        if not chosen:
            status_label.setText(tr("Укажите путь или выберите модель Vosk."))
            status_label.setStyleSheet("color: #c62828;")
            progress.setVisible(False)
            if button is not None:
                button.setEnabled(True)
                button.setText(tr("Скачать модель"))
            return
        state = wake_model_download_state(self.cfg, chosen)
        status = str(state.get("state") or "missing")
        preset = wake_model_preset(chosen)
        name = str(preset["name"]) if preset else chosen
        if status == "downloading":
            downloaded = int(state.get("downloaded") or 0)
            total = int(state.get("total") or 0)
            if total > 0:
                percent = max(0, min(100, int(downloaded * 100 / total)))
                progress.setRange(0, 100)
                progress.setValue(percent)
                status_label.setText(
                    tr("Скачивается модель Vosk «{}»: {}% ({} из {})").format(
                        name, percent, format_bytes(downloaded), format_bytes(total)
                    )
                )
            else:
                progress.setRange(0, 0)
                status_label.setText(
                    tr("Скачивается модель Vosk «{}»: {}").format(name, format_bytes(downloaded))
                )
            status_label.setStyleSheet("color: #1565c0;")
            progress.setVisible(True)
            if button is not None:
                button.setEnabled(False)
                button.setText(tr("Скачивается…"))
        elif status == "ready":
            resolved = str(state.get("path") or self.cfg.resolve_path(chosen))
            status_label.setText(tr("Модель Vosk установлена: {}").format(resolved))
            status_label.setStyleSheet("color: #2e7d32;")
            progress.setVisible(False)
            if button is not None:
                button.setEnabled(False)
                button.setText(tr("Модель установлена"))
        elif status == "error":
            status_label.setText(
                tr("Ошибка загрузки модели Vosk «{}»: {}").format(
                    name, state.get("error") or tr("неизвестная ошибка")
                )
            )
            status_label.setStyleSheet("color: #c62828;")
            progress.setVisible(False)
            if button is not None:
                button.setEnabled(True)
                button.setText(tr("Скачать модель"))
        else:
            status_label.setText(
                tr(
                    "Модель Vosk не найдена. Нажмите «Скачать модель» или выполните: "
                    "uv run python -m mydive download-models wake {}"
                ).format(name)
            )
            status_label.setStyleSheet("color: #c62828;")
            progress.setVisible(False)
            if button is not None:
                button.setEnabled(True)
                button.setText(tr("Скачать модель"))

    def _update_piper_download_status(self) -> None:
        page = self._tts_pages.get("piper")
        if not isinstance(page, dict):
            return
        voice = str(page.get("_last_download_voice") or "").strip()
        target_dir = page.get("_last_download_dir")
        if not voice or target_dir is None:
            return
        state = piper_voice_store.get_voice_state(target_dir, voice)
        status_label = page.get("download_status")
        progress = page.get("download_progress")
        if status_label is None:
            return
        status = str(state.get("state") or "missing")
        resolved = str(state.get("resolved_voice") or voice)
        if status == "downloading":
            status_label.setText(tr("Скачивание голоса «{}»...").format(voice))
            status_label.setStyleSheet("color: #1565c0;")
            if progress is not None:
                progress.setVisible(True)
                progress.setRange(0, 0)
        elif status == "ready":
            status_label.setText(
                tr("Голос «{}» установлен: {}").format(resolved, state.get("path") or target_dir)
            )
            status_label.setStyleSheet("color: #2e7d32;")
            if progress is not None:
                progress.setVisible(False)
            update_note = page.get("update_installed_note")
            if callable(update_note):
                update_note()
            voice_combo = page.get("voice")
            if voice_combo is not None and hasattr(voice_combo, "findData"):
                if voice_combo.findData(resolved) < 0:
                    voice_combo.addItem(resolved, resolved)
            page["_last_download_voice"] = ""
        elif status == "error":
            status_label.setText(
                tr("Не удалось скачать голос «{}»: {}").format(
                    voice, state.get("error") or tr("ошибка")
                )
            )
            status_label.setStyleSheet("color: #c62828;")
            if progress is not None:
                progress.setVisible(False)
            page["_last_download_voice"] = ""

    def _build_memory_tab(self) -> None:
        tab = QWidget(self)
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(14, 14, 14, 14)
        hint = QLabel(
            "Здесь можно посмотреть и отредактировать долговременную память и выученные навыки. "
            "Пишите по одной записи на строку; пустые строки игнорируются. Изменения сохраняются кнопкой «Сохранить».",
            tab,
        )
        hint.setWordWrap(True)
        hint.setStyleSheet("color: #555;")
        layout.addWidget(hint)
        self._memory_paths_label = QLabel(tab)
        self._memory_paths_label.setWordWrap(True)
        self._memory_paths_label.setStyleSheet("color: #666;")
        self._memory_paths_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self._memory_paths_label)
        paths_text = tr("Память: {}\nНавыки: {}").format(
            self._initial_store_paths["memory"], self._initial_store_paths["skills"]
        )
        self._memory_paths_label.setText(paths_text)
        memory_label = QLabel("Долговременная память (факты, имя, предпочтения):", tab)
        layout.addWidget(memory_label)
        self._memory_edit = QPlainTextEdit(tab)
        self._memory_edit.setPlaceholderText("Одна запись на строку, например:\nПользователя зовут Павел\nОтвечать кратко и по-русски")
        self._memory_edit.setPlainText("\n".join(self._initial_memory))
        layout.addWidget(self._memory_edit, 1)
        skills_label = QLabel("Выученные общие навыки:", tab)
        layout.addWidget(skills_label)
        self._skills_edit = QPlainTextEdit(tab)
        self._skills_edit.setPlaceholderText("Одна запись на строку — общие полезные приёмы и правила.")
        self._skills_edit.setPlainText("\n".join(self._initial_skills))
        layout.addWidget(self._skills_edit, 1)
        self._add_tab(tab, "Память и навыки")

    @staticmethod
    def _sync_env_password_edit(env_value: str, placeholder: str) -> QLineEdit:
        edit = QLineEdit()
        edit.setEchoMode(QLineEdit.EchoMode.Password)
        edit.setPlaceholderText(placeholder)
        if env_value and os.environ.get(env_value):
            edit.setPlaceholderText(
                tr("задано в {} (пусто — не менять)").format(env_value)
            )
        return edit

    def _build_sync_tab(self) -> None:
        tab = QWidget(self)
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(14, 14, 14, 14)
        hint = QLabel(
            "Синхронизация памяти и навыков между компьютерами. «Папка на диске» хранит файлы прямо в выбранной "
            "папке — подойдёт папка Google Drive, OneDrive, Dropbox, Яндекс.Диска или сетевая папка. "
            "WebDAV, S3 и Git — облачные модули; можно добавить свой модуль через точку расширения mydive.sync.",
            tab,
        )
        hint.setWordWrap(True)
        hint.setStyleSheet("color: #555;")
        layout.addWidget(hint)
        top_form = QFormLayout()
        active = str(self.cfg.get("sync.active", "local") or "local")
        self._sync_combo = self._combo(SYNC_CHOICES, active)
        top_form.addRow("Способ синхронизации:", self._sync_combo)
        files_value = self.cfg.get("sync.files", ["memory", "skills"])
        if isinstance(files_value, str):
            files_list = [p.strip().lower() for p in files_value.split(",") if p.strip()]
        elif isinstance(files_value, (list, tuple)):
            files_list = [str(p).strip().lower() for p in files_value]
        else:
            files_list = ["memory", "skills"]
        files_row = QWidget(tab)
        files_layout = QHBoxLayout(files_row)
        files_layout.setContentsMargins(0, 0, 0, 0)
        self._sync_file_memory = QCheckBox("Память", files_row)
        self._sync_file_memory.setChecked("memory" in files_list)
        self._sync_file_skills = QCheckBox("Навыки", files_row)
        self._sync_file_skills.setChecked("skills" in files_list)
        files_layout.addWidget(self._sync_file_memory)
        files_layout.addWidget(self._sync_file_skills)
        files_layout.addStretch(1)
        top_form.addRow("Что синхронизировать:", files_row)
        self._sync_on_startup = QCheckBox("Синхронизировать при запуске", tab)
        self._sync_on_startup.setChecked(bool(self.cfg.get("sync.on_startup", True)))
        self._sync_on_change = QCheckBox("Отправлять изменения сразу после сохранения памяти/навыков", tab)
        self._sync_on_change.setChecked(bool(self.cfg.get("sync.on_change", True)))
        top_form.addRow("", self._sync_on_startup)
        top_form.addRow("", self._sync_on_change)
        self._sync_interval = QSpinBox(tab)
        self._sync_interval.setRange(1, 1440)
        self._sync_interval.setSuffix(" мин")
        self._sync_interval.setValue(int(float(self.cfg.get("sync.interval_minutes", 10) or 10)))
        top_form.addRow("Периодическая синхронизация:", self._sync_interval)
        layout.addLayout(top_form)

        self._sync_stack = QStackedWidget(tab)
        self._sync_pages: dict[str, dict[str, Any]] = {}

        # local
        local_page = QWidget(tab)
        local_layout = QVBoxLayout(local_page)
        local_label = QLabel(
            "Без синхронизации: память и навыки хранятся только в папке .mydive на этом компьютере.",
            local_page,
        )
        local_label.setWordWrap(True)
        local_layout.addWidget(local_label)
        local_layout.addStretch(1)
        self._sync_pages["local"] = {}
        self._sync_stack.addWidget(local_page)

        # folder
        folder_page = QWidget(tab)
        folder_form = QFormLayout(folder_page)
        folder_form.setContentsMargins(0, 8, 0, 0)
        folder_row = QWidget(folder_page)
        folder_row_layout = QHBoxLayout(folder_row)
        folder_row_layout.setContentsMargins(0, 0, 0, 0)
        folder_path = QLineEdit(folder_row)
        folder_path.setText(str(self.cfg.get("sync.folder.folder_path", "") or ""))
        folder_path.setPlaceholderText("Например: G:/My Drive/MyDive или C:/Users/Имя/OneDrive/MyDive")
        browse_btn = QPushButton("Выбрать…", folder_row)
        folder_row_layout.addWidget(folder_path, 1)
        folder_row_layout.addWidget(browse_btn)
        folder_form.addRow("Папка для хранения:", folder_row)
        folder_note = QLabel(
            "Файлы memory.md и skills.md будут лежать прямо в этой папке. Если в папке уже включена синхронизация "
            "(Google Drive, OneDrive, Dropbox, Яндекс.Диск), они автоматически попадут в облако.",
            folder_page,
        )
        folder_note.setWordWrap(True)
        folder_note.setStyleSheet("color: #666;")
        folder_form.addRow("", folder_note)
        self._sync_pages["folder"] = {"folder_path": folder_path}
        self._sync_stack.addWidget(folder_page)

        def choose_folder() -> None:
            start = folder_path.text().strip() or str(Path.home())
            chosen = QFileDialog.getExistingDirectory(self, "Выберите папку для синхронизации", start)
            if chosen:
                folder_path.setText(chosen)

        browse_btn.clicked.connect(choose_folder)

        # webdav
        webdav_page = QWidget(tab)
        wd_form = QFormLayout(webdav_page)
        wd_form.setContentsMargins(0, 8, 0, 0)
        wd_url = self._editable_combo(
            ["https://webdav.yandex.ru", "https://cloud.example.com/remote.php/dav/files/USER"],
            self.cfg.get("sync.webdav.base_url", ""),
        )
        wd_dir = self._line(self.cfg.get("sync.webdav.remote_dir", "MyDive"))
        wd_user = self._line(self.cfg.get("sync.webdav.username", ""))
        wd_pass_env = self._line(self.cfg.get("sync.webdav.password_env", "SYNC_WEBDAV_PASSWORD"))
        wd_pass = self._sync_env_password_edit(str(wd_pass_env.text().strip()), "пароль WebDAV")
        self._sync_secret_fields.append((wd_pass_env, wd_pass))
        wd_timeout = QSpinBox(webdav_page)
        wd_timeout.setRange(5, 300)
        wd_timeout.setSuffix(" с")
        wd_timeout.setValue(int(float(self.cfg.get("sync.webdav.timeout_s", 30) or 30)))
        wd_form.addRow("Base URL WebDAV:", wd_url)
        wd_form.addRow("Папка на сервере:", wd_dir)
        wd_form.addRow("Логин:", wd_user)
        wd_form.addRow("Имя переменной пароля:", wd_pass_env)
        wd_form.addRow("Пароль (в .env):", wd_pass)
        wd_form.addRow("Таймаут:", wd_timeout)
        wd_note = QLabel(
            "Подходит для Nextcloud, ownCloud, Яндекс.Диска (WebDAV), Synology и других WebDAV-серверов. "
            "Пароль хранится только в локальном .env.",
            webdav_page,
        )
        wd_note.setWordWrap(True)
        wd_note.setStyleSheet("color: #666;")
        wd_form.addRow("", wd_note)
        self._sync_pages["webdav"] = {
            "base_url": wd_url,
            "remote_dir": wd_dir,
            "username": wd_user,
            "password_env": wd_pass_env,
            "timeout_s": wd_timeout,
        }
        self._sync_stack.addWidget(webdav_page)

        # s3
        s3_page = QWidget(tab)
        s3_form = QFormLayout(s3_page)
        s3_form.setContentsMargins(0, 8, 0, 0)
        s3_endpoint = self._editable_combo(
            ["https://s3.amazonaws.com", "http://127.0.0.1:9000", "https://storage.yandexcloud.net"],
            self.cfg.get("sync.s3.endpoint", ""),
        )
        s3_bucket = self._line(self.cfg.get("sync.s3.bucket", ""))
        s3_prefix = self._line(self.cfg.get("sync.s3.prefix", "mydive"))
        s3_region = self._line(self.cfg.get("sync.s3.region", "us-east-1"))
        s3_key_env = self._line(self.cfg.get("sync.s3.access_key_env", "SYNC_S3_ACCESS_KEY"))
        s3_secret_env = self._line(self.cfg.get("sync.s3.secret_key_env", "SYNC_S3_SECRET_KEY"))
        s3_token_env = self._line(self.cfg.get("sync.s3.session_token_env", "SYNC_S3_SESSION_TOKEN"))
        s3_access = self._sync_env_password_edit(str(s3_key_env.text().strip()), "access key")
        s3_secret = self._sync_env_password_edit(str(s3_secret_env.text().strip()), "secret key")
        self._sync_secret_fields.append((s3_key_env, s3_access))
        self._sync_secret_fields.append((s3_secret_env, s3_secret))
        s3_path_style = QCheckBox("Path-style URL (MinIO, R2 и большинство S3-совместимых хранилищ)", s3_page)
        s3_path_style.setChecked(bool(self.cfg.get("sync.s3.path_style", True)))
        s3_timeout = QSpinBox(s3_page)
        s3_timeout.setRange(5, 300)
        s3_timeout.setSuffix(" с")
        s3_timeout.setValue(int(float(self.cfg.get("sync.s3.timeout_s", 30) or 30)))
        s3_form.addRow("Endpoint:", s3_endpoint)
        s3_form.addRow("Bucket:", s3_bucket)
        s3_form.addRow("Prefix (папка):", s3_prefix)
        s3_form.addRow("Region:", s3_region)
        s3_form.addRow("Имя переменной Access Key:", s3_key_env)
        s3_form.addRow("Access Key (в .env):", s3_access)
        s3_form.addRow("Имя переменной Secret Key:", s3_secret_env)
        s3_form.addRow("Secret Key (в .env):", s3_secret)
        s3_form.addRow("Имя переменной Session Token:", s3_token_env)
        s3_form.addRow("", s3_path_style)
        s3_form.addRow("Таймаут:", s3_timeout)
        s3_note = QLabel("Подходит для AWS S3, MinIO, Cloudflare R2 и других S3-совместимых сервисов. Ключи хранятся только в .env.", s3_page)
        s3_note.setWordWrap(True)
        s3_note.setStyleSheet("color: #666;")
        s3_form.addRow("", s3_note)
        self._sync_pages["s3"] = {
            "endpoint": s3_endpoint,
            "bucket": s3_bucket,
            "prefix": s3_prefix,
            "region": s3_region,
            "access_key_env": s3_key_env,
            "secret_key_env": s3_secret_env,
            "session_token_env": s3_token_env,
            "path_style": s3_path_style,
            "timeout_s": s3_timeout,
        }
        self._sync_stack.addWidget(s3_page)

        # git
        git_page = QWidget(tab)
        git_form = QFormLayout(git_page)
        git_form.setContentsMargins(0, 8, 0, 0)
        git_url = self._line(self.cfg.get("sync.git.repo_url", ""))
        git_url.setPlaceholderText("git@github.com:user/mydive-memory.git или https://...")
        git_dir = self._editable_combo([".mydive/sync-repo"], self.cfg.get("sync.git.repo_dir", ".mydive/sync-repo"))
        git_remote = self._line(self.cfg.get("sync.git.remote", "origin"))
        git_branch = self._line(self.cfg.get("sync.git.branch", "main"))
        git_remote_dir = self._line(self.cfg.get("sync.git.remote_dir", "mydive"))
        git_timeout = QSpinBox(git_page)
        git_timeout.setRange(5, 600)
        git_timeout.setSuffix(" с")
        git_timeout.setValue(int(float(self.cfg.get("sync.git.timeout_s", 60) or 60)))
        git_form.addRow("URL репозитория:", git_url)
        git_form.addRow("Локальная папка клона:", git_dir)
        git_form.addRow("Remote:", git_remote)
        git_form.addRow("Ветка:", git_branch)
        git_form.addRow("Папка в репозитории:", git_remote_dir)
        git_form.addRow("Таймаут:", git_timeout)
        git_note = QLabel(
            "Файлы памяти и навыков коммитятся и отправляются в приватный Git-репозиторий. Для доступа используйте "
            "настроенный SSH-ключ или git credential helper.",
            git_page,
        )
        git_note.setWordWrap(True)
        git_note.setStyleSheet("color: #666;")
        git_form.addRow("", git_note)
        self._sync_pages["git"] = {
            "repo_url": git_url,
            "repo_dir": git_dir,
            "remote": git_remote,
            "branch": git_branch,
            "remote_dir": git_remote_dir,
            "timeout_s": git_timeout,
        }
        self._sync_stack.addWidget(git_page)

        layout.addWidget(self._sync_stack, 1)
        index = self._sync_combo.findData(active)
        self._sync_stack.setCurrentIndex(max(0, index))
        self._sync_combo.currentIndexChanged.connect(self._sync_stack.setCurrentIndex)

        sync_controls = QHBoxLayout()
        self._sync_now_button = QPushButton("Синхронизировать сейчас", tab)
        self._sync_now_button.clicked.connect(self._sync_now_clicked)
        self._sync_status_label = QLabel(tab)
        self._sync_status_label.setWordWrap(True)
        self._sync_status_label.setStyleSheet("color: #555;")
        self._sync_status_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        sync_controls.addWidget(self._sync_now_button)
        sync_controls.addWidget(self._sync_status_label, 1)
        layout.addLayout(sync_controls)
        self._refresh_sync_status_label()
        self._add_tab(tab, "Синхронизация")

    def _format_sync_status(self, info: dict[str, Any]) -> str:
        active = str(info.get("active") or "local")
        label = str(info.get("label") or active)
        paths = info.get("local_paths") or {}
        lines = [tr("Сейчас: {}").format(label)]
        if "error" in info:
            lines.append(tr("Ошибка конфигурации: {}").format(info["error"]))
        if paths:
            lines.append(tr("Память: {}").format(paths.get("memory", "")))
            lines.append(tr("Навыки: {}").format(paths.get("skills", "")))
        provider = info.get("provider_status")
        if isinstance(provider, dict):
            if provider.get("folder_path"):
                lines.append(tr("Папка: {}").format(provider.get("folder_path")))
            elif provider.get("base_url"):
                lines.append(f"WebDAV: {provider.get('base_url')} /{provider.get('remote_dir', '')}")
            elif provider.get("endpoint"):
                lines.append(f"S3: {provider.get('endpoint')} / {provider.get('bucket')}/{provider.get('prefix', '')}")
            elif provider.get("repo_url"):
                lines.append(f"Git: {provider.get('repo_url')} ({provider.get('branch', '')})")
        yes = tr("да")
        no = tr("нет")
        lines.append(
            tr("При запуске: {}; при изменении: {}; период: {} мин").format(
                yes if info.get("on_startup") else no,
                yes if info.get("on_change") else no,
                info.get("interval_minutes", 0),
            )
        )
        return "\n".join(lines)

    def _refresh_sync_status_label(self) -> None:
        try:
            info = sync_status(self.cfg)
        except Exception as exc:  # noqa: BLE001
            self._sync_status_label.setText(tr("Статус синхронизации: {}").format(exc))
            return
        self._sync_status_label.setText(self._format_sync_status(info))

    def _sync_now_clicked(self) -> None:
        if self._sync_busy:
            return
        self._sync_busy = True
        self._sync_now_button.setEnabled(False)
        self._sync_status_label.setText(tr("Синхронизация выполняется (используются сохранённые настройки)..."))
        try:
            cfg = Config.load(self.config_path) if self.config_path.is_file() else self.cfg
        except Exception:
            cfg = self.cfg

        def worker() -> None:
            logs: list[str] = []
            try:
                report = sync_all(cfg, on_log=logs.append)
            except Exception as exc:  # noqa: BLE001
                report = {"provider": "?", "ok": False, "files": [], "message": f"{type(exc).__name__}: {exc}"}
            self._sync_result = {"report": report, "logs": logs, "cfg": cfg}

        threading.Thread(target=worker, daemon=True, name="mydive-settings-sync").start()

    def _update_sync_status_from_worker(self) -> None:
        if self._sync_result is None:
            return
        payload = self._sync_result
        self._sync_result = None
        self._sync_busy = False
        button = getattr(self, "_sync_now_button", None)
        if button is not None:
            button.setEnabled(True)
        report = payload.get("report") or {}
        lines: list[str] = []
        if report.get("ok"):
            files = report.get("files") or []
            if files:
                parts = []
                for entry in files:
                    action = entry.get("action")
                    name = entry.get("name")
                    err = entry.get("error")
                    parts.append(
                        f"{name}: {tr('ошибка — {}').format(err) if err else action}"
                    )
                lines.append(tr("Синхронизация завершена: {}").format("; ".join(parts)))
            else:
                lines.append(
                    str(report.get("message") or tr("Синхронизация завершена: изменений нет."))
                )
        else:
            lines.append(
                tr("Синхронизация не выполнена: {}").format(
                    report.get("message") or tr("ошибка")
                )
            )
        for entry in report.get("files") or []:
            if entry.get("conflict_path"):
                lines.append(
                    tr("Конфликт по {}: сохранена копия {}").format(
                        entry.get("name"), entry.get("conflict_path")
                    )
                )
        self._sync_status_label.setText("\n".join(lines))

    def _build_mcp_tab(self) -> None:
        page = QWidget(self)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(16, 16, 16, 16)
        note = QLabel(
            "MCP-серверы (Model Context Protocol) — сторонние локальные или удалённые серверы, "
            "которые дают ассистенту свои инструменты, ресурсы и промпты. Перед установкой и "
            "подключением каждая конфигурация обязательно проверяется по доверенным источникам "
            "(официальный реестр MCP, npm/PyPI, GitHub, OSV), а подключение и установка выполняются "
            "только после вашего подтверждения. Опасные серверы блокируются.",
            page,
        )
        note.setWordWrap(True)
        note.setStyleSheet("color: #555;")
        layout.addWidget(note)
        table = QTableWidget(0, 5, page)
        table.setHorizontalHeaderLabels(
            ["Сервер", "Транспорт / адрес", "Статус", "Проверка", "Инструменты"]
        )
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.verticalHeader().setVisible(False)
        table.horizontalHeader().setStretchLastSection(True)
        table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        table.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        table.setMinimumHeight(170)
        layout.addWidget(table, 1)
        buttons_row = QWidget(page)
        buttons = QHBoxLayout(buttons_row)
        buttons.setContentsMargins(0, 0, 0, 0)
        add_btn = QPushButton("Добавить сервер…", buttons_row)
        edit_btn = QPushButton("Изменить…", buttons_row)
        delete_btn = QPushButton("Удалить", buttons_row)
        check_btn = QPushButton("Проверить безопасность", buttons_row)
        connect_btn = QPushButton("Подключить", buttons_row)
        disconnect_btn = QPushButton("Отключить", buttons_row)
        refresh_btn = QPushButton("Обновить", buttons_row)
        for btn in (
            add_btn,
            edit_btn,
            delete_btn,
            check_btn,
            connect_btn,
            disconnect_btn,
            refresh_btn,
        ):
            buttons.addWidget(btn)
        buttons.addStretch(1)
        layout.addWidget(buttons_row)
        status = QLabel("", page)
        status.setWordWrap(True)
        status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        status.setStyleSheet("color: #555;")
        layout.addWidget(status)
        self._mcp_table = table
        self._mcp_status_label = status
        self._mcp_add_btn = add_btn
        self._mcp_edit_btn = edit_btn
        self._mcp_delete_btn = delete_btn
        self._mcp_check_btn = check_btn
        self._mcp_connect_btn = connect_btn
        self._mcp_disconnect_btn = disconnect_btn
        self._mcp_refresh_btn = refresh_btn
        add_btn.clicked.connect(self._mcp_add_clicked)
        edit_btn.clicked.connect(self._mcp_edit_clicked)
        delete_btn.clicked.connect(self._mcp_delete_clicked)
        check_btn.clicked.connect(self._mcp_check_clicked)
        connect_btn.clicked.connect(self._mcp_connect_clicked)
        disconnect_btn.clicked.connect(self._mcp_disconnect_clicked)
        refresh_btn.clicked.connect(self._mcp_refresh_clicked)
        table.doubleClicked.connect(lambda _idx: self._mcp_edit_clicked())
        self._refresh_mcp_table()
        self._add_tab(page, "MCP-серверы")

    @staticmethod
    def _mcp_verdict_label(verdict: str) -> str:
        return {
            "verified": "проверен",
            "caution": "требует внимания",
            "unverified": "не подтверждён",
            "blocked": "заблокирован",
        }.get(str(verdict or "").lower(), "не проверен")

    def _selected_mcp_server_id(self) -> str:
        table = getattr(self, "_mcp_table", None)
        if table is None:
            return ""
        row = table.currentRow()
        if row < 0:
            return ""
        item = table.item(row, 0)
        if item is None:
            return ""
        return str(item.data(Qt.ItemDataRole.UserRole) or "")

    def _set_mcp_status(self, text: str, color: str = "#555") -> None:
        label = getattr(self, "_mcp_status_label", None)
        if label is not None:
            label.setText(text)
            label.setStyleSheet(f"color: {color};")

    def _refresh_mcp_table(self) -> None:
        table = getattr(self, "_mcp_table", None)
        manager = getattr(self, "_mcp_manager", None)
        if table is None or manager is None:
            return
        selected = self._selected_mcp_server_id()
        try:
            servers = manager.list_servers()
        except Exception as exc:  # noqa: BLE001 - UI must stay alive
            servers = []
            self._set_mcp_status(
                tr("Не удалось прочитать список MCP-серверов: {}").format(exc), "#c62828"
            )
        table.setRowCount(len(servers))
        selected_row = -1
        for row, server in enumerate(servers):
            sid = str(server.get("id") or "")
            name = str(server.get("name") or sid)
            name_item = QTableWidgetItem(f"{name} ({sid})")
            name_item.setData(Qt.ItemDataRole.UserRole, sid)
            table.setItem(row, 0, name_item)
            transport = str(server.get("transport") or "stdio")
            if transport == "http":
                target = str(server.get("url") or "")
            else:
                target = " ".join(
                    [str(server.get("command") or ""), *[str(a) for a in (server.get("args") or [])]]
                ).strip()
            table.setItem(row, 1, QTableWidgetItem(f"{transport}: {target}"[:140]))
            connected = bool(server.get("connected"))
            if not bool(server.get("enabled", True)):
                state = "выключен"
            elif connected:
                state = "подключён"
            elif str(server.get("state") or "") == "error":
                state = "ошибка"
            else:
                state = "отключён"
            table.setItem(row, 2, QTableWidgetItem(state))
            trust = server.get("trust") if isinstance(server.get("trust"), dict) else {}
            table.setItem(
                row, 3, QTableWidgetItem(self._mcp_verdict_label(str(trust.get("verdict") or "")))
            )
            table.setItem(row, 4, QTableWidgetItem(str(int(server.get("tool_count") or 0))))
            if sid == selected:
                selected_row = row
        if selected_row >= 0:
            table.selectRow(selected_row)
        if not servers and not self._mcp_status_label.text():
            self._set_mcp_status(
                "MCP-серверы не добавлены. Нажмите «Добавить сервер…» или попросите ассистента найти сервер в каталоге MCP."
            )

    def _format_mcp_report(self, report: dict[str, Any]) -> str:
        verdict = str(report.get("verdict") or "unverified")
        lines = [
            f"Проверка безопасности: {self._mcp_verdict_label(verdict)} "
            f"(оценка {report.get('score', 0)}). {report.get('summary', '')}".strip()
        ]
        findings = report.get("findings") if isinstance(report.get("findings"), list) else []
        for item in findings[:8]:
            if not isinstance(item, dict):
                continue
            status = {"ok": "✓", "warning": "⚠", "error": "✕"}.get(str(item.get("status")), "•")
            lines.append(f"{status} {item.get('source', '')}: {item.get('message', '')}")
        return "\n".join(lines)

    def _confirm_mcp_action(self, title: str, text: str) -> bool:
        answer = QMessageBox.question(
            self,
            title,
            text,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        return answer == QMessageBox.StandardButton.Yes

    def _save_mcp_candidate(self, candidate: dict[str, Any], *, existing_id: str | None = None) -> bool:
        manager = self._mcp_manager
        try:
            report = manager.check_server(candidate, force=True, persist=False)
        except Exception as exc:  # noqa: BLE001
            self._set_mcp_status(tr("Не удалось проверить MCP-сервер: {}").format(exc), "#c62828")
            return False
        if str(report.get("verdict")) == "blocked":
            text = self._format_mcp_report(report)
            self._set_mcp_status(text, "#c62828")
            QMessageBox.warning(
                self,
                tr("Проверка MCP-сервера"),
                tr("Установка заблокирована проверкой безопасности:\n{}").format(text),
            )
            return False
        action = tr("Изменить") if existing_id else tr("Установить")
        name = str(candidate.get("name") or candidate.get("id") or candidate.get("command") or candidate.get("url") or "MCP")
        reason = (
            f"{action} MCP-сервер «{name}»?\n\n"
            f"{self._format_mcp_report(report)}\n\n"
            "Подтвердите действие: сервер сможет выполнять свои инструменты на этом компьютере/в сети."
        )
        if not self._confirm_mcp_action(tr("Подтверждение MCP-сервера"), reason):
            self._set_mcp_status(tr("Действие с MCP-сервером отменено."), "#ef6c00")
            return False
        try:
            if existing_id:
                manager.update_server(
                    existing_id, candidate, trust_report=report, confirmed=True
                )
                saved_id = existing_id
            else:
                saved = manager.add_server(candidate, trust_report=report, confirmed=True)
                saved_id = str(saved.get("id") or "")
        except MCPTrustError as exc:
            self._set_mcp_status(str(exc), "#c62828")
            QMessageBox.warning(self, tr("Проверка MCP-сервера"), str(exc))
            return False
        except Exception as exc:  # noqa: BLE001
            self._set_mcp_status(tr("Не удалось сохранить MCP-сервер: {}").format(exc), "#c62828")
            QMessageBox.warning(self, tr("MCP-серверы"), tr("Не удалось сохранить MCP-сервер:\n{}").format(exc))
            return False
        self._refresh_mcp_table()
        self._set_mcp_status(
            tr("MCP-сервер «{}» сохранён ({}). Проверка: {}.").format(
                saved_id,
                "изменён" if existing_id else "добавлен",
                self._mcp_verdict_label(str(report.get("verdict") or "")),
            ),
            "#2e7d32",
        )
        return True

    def _mcp_add_clicked(self) -> None:
        dialog = MCPServerEditDialog(self, cfg=self.cfg, manager=self._mcp_manager)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self._save_mcp_candidate(dialog.values())

    def _mcp_edit_clicked(self) -> None:
        sid = self._selected_mcp_server_id()
        if not sid:
            self._set_mcp_status(tr("Выберите MCP-сервер в таблице."), "#ef6c00")
            return
        try:
            existing = self._mcp_manager.get_server(sid)
        except Exception as exc:  # noqa: BLE001
            self._set_mcp_status(str(exc), "#c62828")
            return
        dialog = MCPServerEditDialog(self, cfg=self.cfg, server=existing, manager=self._mcp_manager)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            candidate = dialog.values()
            candidate["id"] = sid
            self._save_mcp_candidate(candidate, existing_id=sid)

    def _mcp_delete_clicked(self) -> None:
        sid = self._selected_mcp_server_id()
        if not sid:
            self._set_mcp_status(tr("Выберите MCP-сервер в таблице."), "#ef6c00")
            return
        if not self._confirm_mcp_action(
            tr("Удаление MCP-сервера"),
            tr("Удалить MCP-сервер «{}» из настроек? Подключение будет закрыто.").format(sid),
        ):
            return
        try:
            self._mcp_manager.remove_server(sid, confirmed=True)
            self._set_mcp_status(tr("MCP-сервер «{}» удалён.").format(sid), "#2e7d32")
        except Exception as exc:  # noqa: BLE001
            self._set_mcp_status(str(exc), "#c62828")
        self._refresh_mcp_table()

    def _mcp_check_clicked(self) -> None:
        sid = self._selected_mcp_server_id()
        if not sid:
            self._set_mcp_status(tr("Выберите MCP-сервер в таблице."), "#ef6c00")
            return
        try:
            report = self._mcp_manager.check_server(sid, force=True)
        except Exception as exc:  # noqa: BLE001
            self._set_mcp_status(tr("Не удалось проверить MCP-сервер: {}").format(exc), "#c62828")
            return
        blocked = str(report.get("verdict")) == "blocked"
        self._set_mcp_status(
            self._format_mcp_report(report), "#c62828" if blocked else "#2e7d32"
        )
        self._refresh_mcp_table()

    def _mcp_connect_clicked(self) -> None:
        sid = self._selected_mcp_server_id()
        if not sid:
            self._set_mcp_status(tr("Выберите MCP-сервер в таблице."), "#ef6c00")
            return
        try:
            status = self._mcp_manager.server_status(sid)
            if status.get("connected"):
                self._set_mcp_status(tr("MCP-сервер «{}» уже подключён.").format(sid), "#2e7d32")
                return
            report = self._mcp_manager.ensure_trust(sid, force=True)
        except Exception as exc:  # noqa: BLE001
            self._set_mcp_status(str(exc), "#c62828")
            return
        if str(report.get("verdict")) == "blocked":
            text = self._format_mcp_report(report)
            self._set_mcp_status(text, "#c62828")
            QMessageBox.warning(self, tr("Проверка MCP-сервера"), text)
            return
        if not self._confirm_mcp_action(
            tr("Подключение MCP-сервера"),
            tr("Подключить MCP-сервер «{}»?\n\n{}").format(sid, self._format_mcp_report(report)),
        ):
            self._set_mcp_status(tr("Подключение MCP-сервера отменено."), "#ef6c00")
            return
        try:
            connected = self._mcp_manager.connect_server(
                sid, trust_report=report, confirmed=True
            )
            self._set_mcp_status(
                tr("MCP-сервер «{}» подключён; инструментов: {}.").format(
                    sid, connected.get("tool_count", 0)
                ),
                "#2e7d32",
            )
        except Exception as exc:  # noqa: BLE001
            self._set_mcp_status(tr("Ошибка подключения MCP-сервера: {}").format(exc), "#c62828")
        self._refresh_mcp_table()

    def _mcp_disconnect_clicked(self) -> None:
        sid = self._selected_mcp_server_id()
        if not sid:
            self._set_mcp_status(tr("Выберите MCP-сервер в таблице."), "#ef6c00")
            return
        try:
            self._mcp_manager.disconnect_server(sid)
            self._set_mcp_status(tr("MCP-сервер «{}» отключён.").format(sid), "#2e7d32")
        except Exception as exc:  # noqa: BLE001
            self._set_mcp_status(str(exc), "#c62828")
        self._refresh_mcp_table()

    def _mcp_refresh_clicked(self) -> None:
        self._refresh_mcp_table()

    def _add_voice_controls(self, tab: QWidget, layout: QVBoxLayout) -> None:
        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        self._listening_mode = self._combo(
            [
                ("wake_word", tr("Пробуждение по кодовому слову (Vosk)")),
                ("continuous_whisper", tr("Непрерывное слушание (Whisper)")),
            ],
            str(self.cfg.get("audio.listening_mode", "wake_word") or "wake_word"),
        )
        self._continuous_whisper_model = self._combo(
            WHISPER_MODELS,
            str(self.cfg.get("audio.continuous.model", "small") or "small"),
        )
        self._continuous_whisper_model.setToolTip(
            tr("Модель faster-whisper для непрерывного слушания на CPU (int8). Модель скачивается в папку models/whisper.")
        )
        self._continuous_whisper_download_root = self.cfg.resolve_path(
            str(self.cfg.get("stt.local_whisper.download_root", "models/whisper") or "models/whisper")
        )
        self._continuous_whisper_status = QLabel(tab)
        self._continuous_whisper_status.setWordWrap(True)
        self._continuous_whisper_progress = QProgressBar(tab)
        self._continuous_whisper_progress.setRange(0, 100)
        self._continuous_whisper_progress.setTextVisible(False)
        self._continuous_whisper_progress.setFixedHeight(12)
        self._continuous_whisper_progress.setVisible(False)
        criterion_text = str(self.cfg.get("audio.continuous.filter_criterion", "") or "")
        if not criterion_text.strip():
            criterion_text = DEFAULT_CONTINUOUS_FILTER_CRITERION
        self._continuous_filter_criterion = QPlainTextEdit(tab)
        self._continuous_filter_criterion.setPlainText(criterion_text)
        self._continuous_filter_criterion.setPlaceholderText(
            tr("Опишите, что считать запросом к MyDive, а что игнорировать. Пустое поле использует встроенный критерий.")
        )
        self._continuous_filter_criterion.setFixedHeight(110)
        self._continuous_filter_criterion.setToolTip(
            tr(
                "Текст передаётся текущей LLM из настроек (с выключенным размышлением) вместе с распознанной фразой. "
                "Модель должна отфильтровать явно неподходящее, переспросить сомнительное и сразу выполнить явные команды."
            )
        )
        continuous_note = QLabel(
            tr(
                "Непрерывное слушание: речь нарезается по голосовой паузе, распознаётся локальным faster-whisper на CPU, "
                "затем текущая LLM из настроек решает: отфильтровать, переспросить или сразу выполнить. "
                "Модель предупреждается о возможных созвучных ошибках распознавания и должна предполагать, что хотел сказать пользователь; "
                "если непонятно — переспрашивает. Пустой критерий использует встроенный."
            ),
            tab,
        )
        continuous_note.setWordWrap(True)
        continuous_note.setStyleSheet("color: #666;")
        form.addRow("Режим слушания:", self._listening_mode)
        form.addRow("Модель Whisper (непрерывное слушание):", self._continuous_whisper_model)
        form.addRow("Готовность модели:", self._continuous_whisper_status)
        form.addRow("", self._continuous_whisper_progress)
        form.addRow("Критерий фильтрации голосовых запросов (LLM):", self._continuous_filter_criterion)
        form.addRow("", continuous_note)
        self._wake_phrase = self._line(self._val("wake", "vosk", "phrase"))
        self._wake_phrase.setPlaceholderText("например: алиса")
        aliases = self._val("wake", "vosk", "aliases")
        if isinstance(aliases, (list, tuple)):
            initial_aliases = [str(a).strip() for a in aliases if str(a).strip()]
            aliases_text = ", ".join(initial_aliases)
        else:
            aliases_text = str(aliases or "")
            initial_aliases = [a.strip() for a in aliases_text.split(",") if a.strip()]
        self._initial_wake_phrase = str(self._val("wake", "vosk", "phrase") or "").strip()
        self._initial_wake_aliases = initial_aliases
        self._wake_aliases = self._line(aliases_text)
        self._wake_aliases.setPlaceholderText("дополнительные варианты, через запятую")
        self._wake_model_path = self._editable_combo(
            [str(item["path"]) for item in VOSK_WAKE_MODELS],
            self._val("wake", "vosk", "model_path"),
        )
        self._wake_model_path.setToolTip(
            tr(
                "Модель Vosk для распознавания кодового слова. Полные модели ru-0.22 и ru-0.42 точнее "
                "и реже дают ложные срабатывания, но занимают больше места и оперативной памяти. "
                "Можно выбрать вариант из списка или указать свой путь к папке модели."
            )
        )
        wake_models_note = QLabel(
            tr(
                "Доступные модели: small-ru-0.22 (~46 МБ) — быстрая, по умолчанию; "
                "ru-0.22 (~1.5 ГБ) — полная, меньше ложных срабатываний; "
                "ru-0.42 (~1.9 ГБ) — новая полная, максимальная точность. "
                "Большие модели требуют 2–3 ГБ ОЗУ и дольше загружаются при старте."
            ),
            tab,
        )
        wake_models_note.setWordWrap(True)
        wake_models_note.setStyleSheet("color: #666;")
        wake_download_row = QWidget(tab)
        wake_dl_layout = QHBoxLayout(wake_download_row)
        wake_dl_layout.setContentsMargins(0, 0, 0, 0)
        self._wake_download_button = QPushButton(tr("Скачать модель"), wake_download_row)
        self._wake_download_button.clicked.connect(self._start_wake_model_download)
        wake_dl_layout.addWidget(self._wake_download_button)
        wake_dl_layout.addStretch(1)
        self._wake_model_status = QLabel(tab)
        self._wake_model_status.setWordWrap(True)
        self._wake_model_progress = QProgressBar(tab)
        self._wake_model_progress.setRange(0, 100)
        self._wake_model_progress.setTextVisible(False)
        self._wake_model_progress.setFixedHeight(12)
        self._wake_model_progress.setVisible(False)
        self._wake_model_path.currentTextChanged.connect(lambda _text: self._update_wake_model_status())
        self._update_wake_model_status()
        self._wake_mode_widgets = [
            self._wake_phrase,
            self._wake_aliases,
            self._wake_model_path,
            wake_download_row,
            self._wake_model_status,
            self._wake_model_progress,
        ]
        self._continuous_mode_widgets = []
        self._listening_mode.currentIndexChanged.connect(self._sync_listening_mode_ui)
        self._continuous_whisper_model.currentIndexChanged.connect(
            self._on_continuous_whisper_model_changed
        )
        self._sync_listening_mode_ui()
        form.addRow("Кодовое слово:", self._wake_phrase)
        form.addRow("Доп. варианты (через запятую):", self._wake_aliases)
        form.addRow("Модель распознавания Vosk:", self._wake_model_path)
        form.addRow("", wake_models_note)
        form.addRow("Загрузка модели:", wake_download_row)
        form.addRow("", self._wake_model_status)
        form.addRow("", self._wake_model_progress)

        self._speak_replies = QCheckBox("Озвучивать ответы ассистента голосом", tab)
        self._speak_replies.setChecked(bool(self.cfg.get("voice.speak_replies", True)))
        form.addRow("", self._speak_replies)
        self._speak_progress = QCheckBox("Озвучивать этапы работы (короткие оповещения о прогрессе)", tab)
        self._speak_progress.setChecked(bool(self.cfg.get("voice.speak_progress", True)))
        form.addRow("", self._speak_progress)
        self._voice_language = self._combo(LANGUAGES, self.cfg.get("voice.language", ""))
        form.addRow("Язык команд:", self._voice_language)

        self._start_timeout_s = QDoubleSpinBox(tab)
        self._start_timeout_s.setRange(1.0, 30.0)
        self._start_timeout_s.setDecimals(1)
        self._start_timeout_s.setSingleStep(0.5)
        self._start_timeout_s.setSuffix(" с")
        self._start_timeout_s.setValue(float(self.cfg.get("audio.start_timeout_s", 6.0)))
        form.addRow("Ждать команду после кодового слова:", self._start_timeout_s)

        self._clarify_timeout_s = QDoubleSpinBox(tab)
        self._clarify_timeout_s.setRange(1.0, 60.0)
        self._clarify_timeout_s.setDecimals(1)
        self._clarify_timeout_s.setSingleStep(0.5)
        self._clarify_timeout_s.setSuffix(" с")
        self._clarify_timeout_s.setValue(float(self.cfg.get("audio.clarify_timeout_s", 10.0)))
        self._clarify_timeout_s.setToolTip(
            "Сколько ждать ответ на уточняющий вопрос ассистента; если ответа нет — он продолжит сам."
        )
        form.addRow("Ждать ответ на вопрос:", self._clarify_timeout_s)

        self._silence_ms = QSpinBox(tab)
        self._silence_ms.setRange(300, 10000)
        self._silence_ms.setSingleStep(100)
        self._silence_ms.setSuffix(" мс")
        self._silence_ms.setValue(int(self.cfg.get("audio.silence_ms", 2000)))
        self._silence_ms.setToolTip(
            tr(
                "Пауза в конце команды: завершает запись после кодового слова и используется как длительность "
                "голосовой паузы, завершающей фразу, в режиме непрерывного слушания."
            )
        )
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
        layout.addStretch(1)

    def _build_system_tab(self) -> None:
        tab = QWidget(self)
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(16, 16, 16, 16)
        language_form = QFormLayout()
        stored_language = str(self.cfg.get("desktop.language", "") or "").strip().lower()
        if stored_language in {"system", "auto", "default"}:
            stored_language = ""
        if stored_language and stored_language not in {code for code, _name in SUPPORTED_LANGUAGES}:
            stored_language = normalize_language_code(stored_language)
        resolved_language = resolve_ui_language(stored_language)
        language_choices = [
            ("", tr("Системный язык") + f" ({language_name(resolved_language)})"),
            *[(code, name) for code, name in SUPPORTED_LANGUAGES],
        ]
        self._ui_language = self._combo(language_choices, stored_language)
        language_form.addRow("Язык интерфейса:", self._ui_language)
        layout.addLayout(language_form)
        language_note = QLabel(
            "Язык интерфейса и подсказок. При установке выбранный язык также задаёт язык распознавания речи; "
            "здесь язык распознавания можно изменить отдельно на вкладке «Распознавание речи».",
            tab,
        )
        language_note.setWordWrap(True)
        language_note.setStyleSheet("color: #666;")
        layout.addWidget(language_note)

        mic_form = QFormLayout()
        mic_row = QWidget(tab)
        mic_layout = QHBoxLayout(mic_row)
        mic_layout.setContentsMargins(0, 0, 0, 0)
        self._input_device = QComboBox(mic_row)
        self._input_device.setToolTip(
            "Системный по умолчанию автоматически подхватывает смену микрофона в Windows и подключение нового микрофона."
        )
        self._input_device_refresh = QPushButton("Обновить список", mic_row)
        self._input_device_refresh.clicked.connect(lambda: self._populate_input_devices())
        mic_layout.addWidget(self._input_device, 1)
        mic_layout.addWidget(self._input_device_refresh)
        self._populate_input_devices(str(self.cfg.get("audio.input_device", "") or ""))
        mic_form.addRow("Микрофон:", mic_row)
        layout.addLayout(mic_form)
        mic_note = QLabel(
            "Ассистент постоянно слушает выбранный микрофон и ждёт кодовое слово; после него записывает команду до паузы. "
            "При выборе «Системный по умолчанию» смена микрофона в Windows и подключение нового микрофона подхватываются автоматически.",
            tab,
        )
        mic_note.setWordWrap(True)
        mic_note.setStyleSheet("color: #666;")
        layout.addWidget(mic_note)
        self._autostart = QCheckBox("Запускать MyDive при входе в Windows", tab)
        try:
            self._autostart.setChecked(is_autostart_enabled())
        except Exception:  # noqa: BLE001
            self._autostart.setChecked(False)
        layout.addWidget(self._autostart)
        note = QLabel(
            "При включении параметр добавляется в автозагрузку текущего пользователя "
            "(HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run). Настройка применяется сразу при сохранении.",
            tab,
        )
        note.setWordWrap(True)
        note.setStyleSheet("color: #666;")
        layout.addWidget(note)
        cmd_label = QLabel(tr("Команда запуска:\n{}").format(autostart_command(self.config_path)), tab)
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
            "Например: ctrl+alt+m, ctrl+shift+space. Клавиша работает из любого приложения. Пустое значение отключает горячую клавишу.",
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

        self._indicator_enabled = QCheckBox("Показывать индикатор", tab)
        self._indicator_enabled.setChecked(bool(self.cfg.get("desktop.indicator_enabled", True)))
        self._indicator_enabled.setToolTip(
            "Показывать плавающий индикатор состояния на экране. Если выключено, индикатор скрыт. "
            "То же действие есть в меню трея «Показать индикатор»."
        )
        indicator_form.addRow("", self._indicator_enabled)
        self._indicator_auto_hide = QCheckBox(
            "Плавно скрывать индикатор в ожидании", tab
        )
        self._indicator_auto_hide.setChecked(bool(self.cfg.get("desktop.indicator_auto_hide", True)))
        self._indicator_auto_hide.setToolTip(
            "Показывать индикатор при смене состояния и плавно скрывать его в ожидании команды. "
            "Если выключено, индикатор остаётся видимым постоянно."
        )
        self._indicator_auto_hide.setEnabled(self._indicator_enabled.isChecked())
        self._indicator_enabled.toggled.connect(self._indicator_auto_hide.setEnabled)
        indicator_form.addRow("", self._indicator_auto_hide)
        layout.addLayout(indicator_form)

        self._desktop_notifications = QCheckBox(
            "Показывать уведомления (трей, тосты Windows и фоновые оповещения)", tab
        )
        self._desktop_notifications.setChecked(bool(self.cfg.get("desktop.notifications", True)))
        self._desktop_notifications.setToolTip(
            "Отключает всплывающие уведомления трея, тосты инструмента notify и фоновые оповещения. "
            "События и ошибки по-прежнему записываются в журнал."
        )
        layout.addWidget(self._desktop_notifications)

        screenshot_form = QFormLayout()
        current_resize = str(int(self.cfg.get("tools.screenshot.max_width", 1600)))
        resize_choices = list(SCREENSHOT_RESIZE_CHOICES)
        if current_resize not in {value for value, _ in resize_choices}:
            resize_choices.append((current_resize, f"{current_resize} px"))
        self._screenshot_resize = self._combo(resize_choices, current_resize)
        self._screenshot_resize.setToolTip(
            "Максимальная ширина скриншота, отправляемого модели; 0 — без ресайза (оригинал)."
        )
        screenshot_form.addRow("Ресайз скриншотов:", self._screenshot_resize)
        self._screenshot_grid = QCheckBox(
            "По умолчанию рисовать координатную сетку с подписями в экранных пикселях (розовая, полупрозрачная)",
            tab,
        )
        self._screenshot_grid.setChecked(bool(self.cfg.get("tools.screenshot.grid", True)))
        screenshot_form.addRow("", self._screenshot_grid)
        self._screenshot_grid_step = QSpinBox(tab)
        self._screenshot_grid_step.setRange(0, 1000)
        self._screenshot_grid_step.setSingleStep(10)
        self._screenshot_grid_step.setSuffix(" px")
        self._screenshot_grid_step.setSpecialValueText(tr("Авто (≈40–60 px на кадре)"))
        self._screenshot_grid_step.setValue(int(self.cfg.get("tools.screenshot.grid_step", 0) or 0))
        self._screenshot_grid_step.setToolTip(
            "Шаг сетки в экранных пикселях; 0 — подбирать автоматически, чтобы линии на уменьшенном кадре шли примерно через 40–60 px."
        )
        screenshot_form.addRow("Шаг сетки:", self._screenshot_grid_step)
        self._screenshot_label_font = QSpinBox(tab)
        self._screenshot_label_font.setRange(12, 48)
        self._screenshot_label_font.setSingleStep(1)
        self._screenshot_label_font.setSuffix(" px")
        self._screenshot_label_font.setValue(int(self.cfg.get("tools.screenshot.label_font_px", 12) or 12))
        self._screenshot_label_font.setToolTip("Размер шрифта подписей сетки на итоговом изображении (не меньше 12 px).")
        screenshot_form.addRow("Размер подписей сетки:", self._screenshot_label_font)
        self._screenshot_crosshair = QCheckBox("По умолчанию рисовать перекрестье в позиции курсора", tab)
        self._screenshot_crosshair.setChecked(bool(self.cfg.get("tools.screenshot.crosshair", False)))
        screenshot_form.addRow("", self._screenshot_crosshair)
        layout.addLayout(screenshot_form)
        layout.addStretch(1)
        self._add_tab(tab, "Система")

    def _build_about_tab(self) -> None:
        tab = QWidget(self)
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(16, 16, 16, 16)
        text = QLabel(
            f"<b>MyDive {__version__}</b><br><br>"
            + tr(
                "Голосовой ассистент для Windows: слушает кодовое слово, распознаёт команду, выполняет действия через "
                "LLM-агента и инструменты (экран, мышь, клавиатура, браузер, память, настройки, терминал, OpenCode) и отвечает голосом."
            )
            + "<br><br>"
            + tr(
                "Во время выполнения задачи можно сказать: «кодовое слово, стоп» — остановить задачу; "
                "«кодовое слово, ещё нужно …» — дополнить задачу; «кодовое слово, не надо … вместо этого …» — изменить её."
            )
            + "<br><br>"
            + tr(
                "Настройки сохраняются в <code>config.toml</code>. API-ключи сохраняются только в локальном <code>.env</code>."
            )
            + "<br><br>"
            + tr(
                "Индикатор можно перетаскивать; двойной клик открывает настройки, правый клик — меню; "
                "кнопки на индикаторе открывают журнал и останавливают текущую задачу. В журнале есть кнопки очистки и сжатия контекста."
            )
        )
        text.setWordWrap(True)
        text.setTextFormat(Qt.TextFormat.RichText)
        layout.addWidget(text)
        guide_btn = QPushButton("Открыть инструкцию для пользователя", tab)
        guide_btn.clicked.connect(self._open_guide)
        layout.addWidget(guide_btn)
        layout.addStretch(1)
        self._add_tab(tab, "О программе")

    # --- collect & save -------------------------------------------------
    def _collect(self) -> tuple[dict[str, Any], dict[str, str]]:
        updates: dict[str, Any] = {}
        env_updates: dict[str, str] = {}

        llm_active = str(self._llm_combo.currentData())
        llm_sections: dict[str, Any] = {
            "active": llm_active,
            "max_steps": int(self._max_steps.value()),
            "reasoning_effort": self._data_of(self._reasoning_effort),
            "context_window_tokens": int(self._context_window.value()),
            "compact_at_ratio": round(float(self._compact_ratio.value()) / 100.0, 3),
        }
        for name in ("opencode", "openrouter", "local"):
            page = self._llm_pages[name]
            llm_sections[name] = {
                "model": self._text_of(page["model"]),
                "base_url": self._text_of(page["base_url"]),
            }
        updates["llm"] = llm_sections

        stt_active = str(self._stt_combo.currentData())
        stt_sections: dict[str, Any] = {"active": stt_active}
        lw = self._stt_pages["local_whisper"]
        stt_sections["local_whisper"] = {
            "model": self._data_of(lw["model"]),
            "device": self._data_of(lw["device"]),
            "compute_type": self._data_of(lw["compute_type"]),
            "language": self._data_of(lw["language"]),
        }
        ta = self._stt_pages["tinyasr"]
        stt_sections["tinyasr"] = {
            "model": self._data_of(ta["model"]),
            "language": self._data_of(ta["language"]),
            "threads": int(ta["threads"].value()),
        }
        oa = self._stt_pages["openai"]
        stt_sections["openai"] = {
            "base_url": self._text_of(oa["base_url"]),
            "model": self._data_of(oa["model"]),
            "language": self._data_of(oa["language"]),
        }
        updates["stt"] = stt_sections

        tts_active = str(self._tts_combo.currentData())
        tts_sections: dict[str, Any] = {"active": tts_active}
        mac = self._tts_pages["macvox"]
        tts_sections["macvox"] = {
            "base_url": self._text_of(mac["base_url"]),
            "voice": self._data_of(mac["voice"]),
            "mode": self._data_of(mac["mode"]),
            "format": self._data_of(mac["format"]),
        }
        vox = self._tts_pages["voxcpm2"]
        tts_sections["voxcpm2"] = {
            "script_path": self._text_of(vox["script_path"]),
            "mode": self._data_of(vox["mode"]),
            "device": self._data_of(vox["device"]),
            "description": vox["description"].text().strip(),
        }
        toa = self._tts_pages["openai"]
        tts_sections["openai"] = {
            "base_url": self._text_of(toa["base_url"]),
            "model": self._data_of(toa["model"]),
            "voice": self._data_of(toa["voice"]),
        }
        tor = self._tts_pages["openrouter"]
        tts_sections["openrouter"] = {
            "base_url": self._text_of(tor["base_url"]),
            "model": self._text_of(tor["model"]),
            "voice": self._text_of(tor["voice"]),
            "instructions": tor["instructions"].text().strip(),
            "reference_audio": self._text_of(tor["reference_audio"]),
            "reference_text": tor["reference_text"].text().strip(),
            "reference_image": self._text_of(tor["reference_image"]),
            "speed": round(float(tor["speed"].value()), 3),
            "sample_rate": int(self._data_of(tor["sample_rate"]) or 44100),
        }
        sapi = self._tts_pages["sapi"]
        tts_sections["sapi"] = {"voice": self._data_of(sapi["voice"])}
        piper = self._tts_pages["piper"]
        tts_sections["piper"] = {
            "voice": self._text_of(piper["voice"]),
            "model_dir": self._text_of(piper["model_dir"]),
            "device": self._data_of(piper["device"]),
            "length_scale": round(float(piper["length_scale"].value()), 3),
        }
        updates["tts"] = tts_sections

        images_active = str(self._images_combo.currentData())
        images_sections: dict[str, Any] = {
            "enabled": bool(self._images_enabled.isChecked()),
            "active": images_active,
            "max_pixels": int(self._data_of(self._images_max_pixels) or 262144),
        }
        zimage_page = self._images_pages["zimage"]
        images_sections["zimage"] = {
            "model_profile": str(zimage_page["model_profile"].currentData() or "q4_k_s"),
            "models_dir": self._text_of(zimage_page["models_dir"]),
        }
        openrouter_page = self._images_pages["openrouter"]
        images_sections["openrouter"] = {
            "base_url": self._text_of(openrouter_page["base_url"]),
            "model": self._text_of(openrouter_page["model"]),
        }
        updates["images"] = images_sections

        sync_active = self._data_of(self._sync_combo)
        sync_files: list[str] = []
        if self._sync_file_memory.isChecked():
            sync_files.append("memory")
        if self._sync_file_skills.isChecked():
            sync_files.append("skills")
        sync_section: dict[str, Any] = {
            "active": sync_active,
            "on_startup": bool(self._sync_on_startup.isChecked()),
            "on_change": bool(self._sync_on_change.isChecked()),
            "interval_minutes": int(self._sync_interval.value()),
            "files": sync_files,
            "folder": {
                "folder_path": self._sync_pages["folder"]["folder_path"].text().strip(),
            },
            "webdav": {
                "base_url": self._text_of(self._sync_pages["webdav"]["base_url"]),
                "remote_dir": self._sync_pages["webdav"]["remote_dir"].text().strip(),
                "username": self._sync_pages["webdav"]["username"].text().strip(),
                "password_env": self._sync_pages["webdav"]["password_env"].text().strip(),
                "timeout_s": int(self._sync_pages["webdav"]["timeout_s"].value()),
            },
            "s3": {
                "endpoint": self._text_of(self._sync_pages["s3"]["endpoint"]),
                "bucket": self._sync_pages["s3"]["bucket"].text().strip(),
                "prefix": self._sync_pages["s3"]["prefix"].text().strip(),
                "region": self._sync_pages["s3"]["region"].text().strip(),
                "access_key_env": self._sync_pages["s3"]["access_key_env"].text().strip(),
                "secret_key_env": self._sync_pages["s3"]["secret_key_env"].text().strip(),
                "session_token_env": self._sync_pages["s3"]["session_token_env"].text().strip(),
                "path_style": bool(self._sync_pages["s3"]["path_style"].isChecked()),
                "timeout_s": int(self._sync_pages["s3"]["timeout_s"].value()),
            },
            "git": {
                "repo_url": self._sync_pages["git"]["repo_url"].text().strip(),
                "repo_dir": self._text_of(self._sync_pages["git"]["repo_dir"]),
                "remote": self._sync_pages["git"]["remote"].text().strip(),
                "branch": self._sync_pages["git"]["branch"].text().strip(),
                "remote_dir": self._sync_pages["git"]["remote_dir"].text().strip(),
                "timeout_s": int(self._sync_pages["git"]["timeout_s"].value()),
            },
        }
        updates["sync"] = sync_section

        phrase = self._wake_phrase.text().strip()
        aliases = [a.strip() for a in self._wake_aliases.text().split(",") if a.strip()]
        old_phrase = str(getattr(self, "_initial_wake_phrase", "") or "").strip()
        old_aliases = list(getattr(self, "_initial_wake_aliases", []) or [])
        if phrase and old_phrase and phrase.lower() != old_phrase.lower() and old_aliases:
            if [a.lower() for a in aliases] == [a.lower() for a in old_aliases]:
                replaced: list[str] = []
                for alias in old_aliases:
                    target = phrase if alias.lower() == old_phrase.lower() else alias
                    if target.lower() not in [item.lower() for item in replaced]:
                        replaced.append(target)
                if phrase.lower() not in [item.lower() for item in replaced]:
                    replaced.insert(0, phrase)
                aliases = replaced
        updates["wake"] = {
            "vosk": {
                "phrase": phrase,
                "aliases": aliases,
                "model_path": self._text_of(self._wake_model_path),
            }
        }
        updates["voice"] = {
            "speak_replies": bool(self._speak_replies.isChecked()),
            "language": self._data_of(self._voice_language),
            "speak_progress": bool(self._speak_progress.isChecked()),
        }
        updates["audio"] = {
            "input_device": str(self._input_device.currentData() or ""),
            "start_timeout_s": float(self._start_timeout_s.value()),
            "clarify_timeout_s": float(self._clarify_timeout_s.value()),
            "silence_ms": int(self._silence_ms.value()),
            "max_command_s": int(self._max_command_s.value()),
            "rms_threshold": float(self._rms_threshold.value()),
            "listening_mode": str(self._listening_mode.currentData() or "wake_word"),
            "continuous": {
                "model": str(self._continuous_whisper_model.currentData() or "small"),
                "filter_criterion": self._continuous_filter_criterion.toPlainText().strip(),
            },
        }
        updates["tools"] = {
            "screenshot": {
                "max_width": int(self._data_of(self._screenshot_resize) or "0"),
                "grid": bool(self._screenshot_grid.isChecked()),
                "crosshair": bool(self._screenshot_crosshair.isChecked()),
                "grid_step": int(self._screenshot_grid_step.value()),
                "label_font_px": int(self._screenshot_label_font.value()),
            }
        }
        hotkey_spec = self._pause_hotkey.text().strip().lower()
        updates["desktop"] = {
            "language": str(self._ui_language.currentData() or ""),
            "pause_hotkey": hotkey_spec,
            "indicator_width": int(self._indicator_width.value()),
            "indicator_opacity": round(float(self._indicator_opacity.value()) / 100.0, 2),
            "indicator_enabled": bool(self._indicator_enabled.isChecked()),
            "indicator_auto_hide": bool(self._indicator_auto_hide.isChecked()),
            "notifications": bool(self._desktop_notifications.isChecked()),
        }
        for category, provider, env_name, edit in self._key_fields:
            text = edit.text().strip()
            if text and env_name:
                env_updates[env_name] = text
                section = updates.setdefault(category, {}).setdefault(provider, {})
                section["api_key_env"] = env_name
        for env_edit, secret_edit in self._sync_secret_fields:
            env_name = env_edit.text().strip()
            secret = secret_edit.text().strip()
            if env_name and secret:
                env_updates[env_name] = secret
        return updates, env_updates

    @staticmethod
    def _validate(updates: dict[str, Any]) -> str | None:
        llm = updates["llm"]
        active = llm["active"]
        if not llm[active].get("model") or not llm[active].get("base_url"):
            return "Выберите модель и Base URL для выбранного провайдера LLM."
        stt = updates["stt"]
        active = stt["active"]
        if active == "local_whisper":
            if not stt[active].get("model"):
                return "Выберите модель faster-whisper."
        elif active == "tinyasr":
            try:
                model_id = resolve_tinyasr_model_id(
                    stt[active].get("model"), stt[active].get("language")
                )
                resolve_tinyasr_language(model_id, stt[active].get("language"))
            except ValueError as exc:
                return str(exc)
        elif not stt[active].get("model") or not stt[active].get("base_url"):
            return "Выберите модель и Base URL для выбранного провайдера распознавания речи."
        tts = updates["tts"]
        active = tts["active"]
        if active == "macvox" and not tts[active].get("base_url"):
            return "Укажите Base URL сервера MacVox."
        if active == "voxcpm2" and not tts[active].get("script_path"):
            return "Выберите путь к скрипту VoxCPM2."
        if active == "openai" and (not tts[active].get("model") or not tts[active].get("base_url")):
            return "Выберите модель и Base URL для провайдера синтеза речи."
        if active == "openrouter" and (not tts[active].get("model") or not tts[active].get("base_url")):
            return "Выберите модель и Base URL для TTS OpenRouter."
        if active == "piper" and (not tts[active].get("voice") or not tts[active].get("model_dir")):
            return "Выберите голос Piper и папку моделей."
        images = updates.get("images", {})
        if bool(images.get("enabled", True)):
            images_active = str(images.get("active", "zimage") or "zimage")
            if images_active == "zimage":
                zimage = images.get("zimage", {})
                if not zimage.get("model_profile") or not zimage.get("models_dir"):
                    return "Выберите модель Z-Image и укажите папку моделей."
            elif images_active == "openrouter":
                openrouter = images.get("openrouter", {})
                if not openrouter.get("base_url") or not openrouter.get("model"):
                    return "Выберите модель и Base URL для генерации изображений через OpenRouter."
        audio = updates.get("audio", {})
        listening_mode = str(audio.get("listening_mode", "wake_word") or "wake_word")
        if listening_mode not in {"wake_word", "continuous_whisper"}:
            return "Неподдерживаемый режим слушания."
        if listening_mode == "continuous_whisper":
            continuous = audio.get("continuous", {})
            if not str(continuous.get("model", "") or "").strip():
                return "Выберите модель Whisper для непрерывного слушания."
        else:
            if not updates["wake"]["vosk"].get("phrase"):
                return "Укажите кодовое слово для пробуждения."
            if not str(updates["wake"]["vosk"].get("model_path", "") or "").strip():
                return "Выберите модель распознавания Vosk."
        sync = updates.get("sync", {})
        sync_active = str(sync.get("active", "local") or "local")
        if sync_active != "local":
            if not sync.get("files"):
                return "Выберите, что синхронизировать: память и/или навыки."
            if sync_active == "folder":
                if not str(sync.get("folder", {}).get("folder_path", "") or "").strip():
                    return "Укажите папку для хранения памяти и навыков."
            elif sync_active == "webdav":
                if not str(sync.get("webdav", {}).get("base_url", "") or "").strip():
                    return "Укажите Base URL сервера WebDAV."
            elif sync_active == "s3":
                if not str(sync.get("s3", {}).get("endpoint", "") or "").strip():
                    return "Укажите Endpoint S3-хранилища."
                if not str(sync.get("s3", {}).get("bucket", "") or "").strip():
                    return "Укажите Bucket S3-хранилища."
            elif sync_active == "git":
                if not str(sync.get("git", {}).get("repo_url", "") or "").strip():
                    return "Укажите URL Git-репозитория для синхронизации."
        language_code = str(updates.get("desktop", {}).get("language", "") or "").strip().lower()
        if language_code and language_code not in {code for code, _name in SUPPORTED_LANGUAGES}:
            return "Неподдерживаемый язык интерфейса."
        hotkey_spec = str(updates.get("desktop", {}).get("pause_hotkey", "") or "").strip()
        if hotkey_spec:
            try:
                parse_hotkey(hotkey_spec)
            except ValueError as exc:
                return tr("Некорректная горячая клавиша: {}").format(exc)
        phrase_norm = str(updates["wake"]["vosk"].get("phrase", "")).strip().lower()
        aliases = [str(a).strip().lower() for a in updates["wake"]["vosk"].get("aliases", []) if str(a).strip()]
        if aliases and phrase_norm not in aliases:
            updates["wake"]["vosk"]["aliases"] = [phrase_norm] + [a for a in aliases if a != phrase_norm]
        return None

    @staticmethod
    def _normalize_edit_lines(text: str) -> list[str]:
        result: list[str] = []
        for raw in str(text or "").splitlines():
            item = " ".join(raw.split()).strip()
            if item.startswith(("- ", "* ")):
                item = item[2:].strip()
            if item and item not in result:
                result.append(item)
        return result

    def _apply_memory_edits(self) -> None:
        try:
            new_cfg = Config.load(self.config_path) if self.config_path.is_file() else self.cfg
            new_paths = resolve_store_paths(new_cfg)
            old_paths = self._initial_store_paths
            for doc, key in (("memory", "memory.md"), ("skills", "skills.md")):
                old = old_paths.get(doc)
                new = new_paths.get(doc)
                if old and new and str(old) != str(new) and not new.exists() and old.is_file():
                    try:
                        new.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(old, new)
                    except OSError:
                        pass
            memory_lines = self._normalize_edit_lines(self._memory_edit.toPlainText())
            skill_lines = self._normalize_edit_lines(self._skills_edit.toPlainText())
            changed: list[str] = []
            if memory_lines != list(self._initial_memory):
                MemoryStore(new_paths["memory"]).replace(memory_lines)
                changed.append("memory")
            if skill_lines != list(self._initial_skills):
                SkillStore(new_paths["skills"]).replace(skill_lines)
                changed.append("skills")
            self.cfg = new_cfg
            self._initial_store_paths = new_paths
            self._initial_memory = MemoryStore(new_paths["memory"]).load()
            self._initial_skills = SkillStore(new_paths["skills"]).load()
            if hasattr(self, "_memory_paths_label"):
                self._memory_paths_label.setText(
                    tr("Память: {}\nНавыки: {}").format(new_paths["memory"], new_paths["skills"])
                )
            if changed and bool(new_cfg.get("sync.on_change", True)):
                from ..sync import schedule_document_push

                for doc in changed:
                    schedule_document_push(new_cfg, doc)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(
                self,
                tr("Настройки MyDive"),
                tr("Не удалось сохранить память/навыки:\n{}").format(exc),
            )

    def accept(self) -> None:  # noqa: D401 - Qt override
        updates, env_updates = self._collect()
        error = self._validate(updates)
        if error:
            QMessageBox.warning(
                self,
                tr("Настройки MyDive"),
                translate_text(error),
            )
            return
        try:
            save_settings(self.config_path, updates, self.env_path, env_updates)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(
                self,
                tr("Настройки MyDive"),
                tr("Не удалось сохранить настройки:\n{}").format(exc),
            )
            return
        for key, value in env_updates.items():
            if str(value).strip():
                os.environ[key] = str(value)
        try:
            set_autostart(bool(self._autostart.isChecked()), self.config_path)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(
                self,
                tr("Настройки MyDive"),
                tr("Настройки сохранены, но не удалось обновить автозапуск:\n{}").format(exc),
            )
        if str(updates.get("stt", {}).get("active", "")) == "local_whisper":
            model = str(updates["stt"]["local_whisper"].get("model") or "")
            root = getattr(self, "_whisper_download_root", None)
            if model and root is not None:
                state = whisper_download_state(root, model)
                if state.get("state") in {"missing", "error"}:
                    start_whisper_download(root, model)
        if str(updates.get("stt", {}).get("active", "")) == "tinyasr":
            tinyasr_page = updates["stt"].get("tinyasr", {})
            model = str(tinyasr_page.get("model") or "")
            language = str(tinyasr_page.get("language") or "")
            root = getattr(self, "_tinyasr_download_root", None)
            if model and root is not None:
                state = tinyasr_download_state(root, model, language)
                if state.get("state") in {"missing", "error"}:
                    start_tinyasr_download(root, model, language)
        audio_updates = updates.get("audio", {})
        if str(audio_updates.get("listening_mode", "wake_word")) == "continuous_whisper":
            continuous_model = str(audio_updates.get("continuous", {}).get("model") or "")
            root = getattr(self, "_continuous_whisper_download_root", None)
            if continuous_model and root is not None:
                state = whisper_download_state(root, continuous_model)
                if state.get("state") in {"missing", "error"}:
                    start_whisper_download(root, continuous_model)
        self._apply_memory_edits()
        new_language = resolve_ui_language(str(updates.get("desktop", {}).get("language", "") or ""))
        if new_language != self._language_before:
            set_language(new_language)
            self.language_changed = True
        self._save_status_label.setText(tr("Настройки сохранены. Окно можно закрыть или продолжить редактирование."))
        self.settings_saved.emit()

    def _stop_timers(self) -> None:
        for name in (
            "_whisper_timer",
            "_tinyasr_timer",
            "_image_timer",
            "_piper_timer",
            "_sync_timer",
            "_children_timer",
        ):
            timer = getattr(self, name, None)
            if timer is not None:
                timer.stop()

    def done(self, result: int) -> None:  # noqa: D401 - Qt override
        self._stop_timers()
        if getattr(self, "_mcp_owns_manager", False) and getattr(self, "_mcp_manager", None) is not None:
            try:
                self._mcp_manager.close()
            except Exception:  # noqa: BLE001
                pass
        super().done(result)
