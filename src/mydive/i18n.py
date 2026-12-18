"""Interface localization helpers and runtime language selection.

UI source strings are written in Russian. ``translate_text``/``tr`` look up the
current interface language in the bundled catalogs, falling back to English
for untranslated entries and then to the source text.  The default interface
language follows the system locale with an English fallback.
"""

from __future__ import annotations

import ctypes
import locale
import os
import re
from typing import Any

from .i18n_catalog import CATALOGS, EN

DEFAULT_LANGUAGE = "en"
SOURCE_LANGUAGE = "ru"
SYSTEM_LANGUAGE_VALUES = {"", "system", "auto", "default"}

# Popular interface and speech-recognition languages.
SUPPORTED_LANGUAGES: list[tuple[str, str]] = [
    ("en", "English"),
    ("ru", "Русский"),
    ("es", "Español"),
    ("de", "Deutsch"),
    ("fr", "Français"),
    ("it", "Italiano"),
    ("pt", "Português"),
    ("uk", "Українська"),
    ("tr", "Türkçe"),
    ("zh", "中文"),
    ("ja", "日本語"),
    ("ko", "한국어"),
    ("bg", "Български"),
]
SUPPORTED_CODES = {code for code, _name in SUPPORTED_LANGUAGES}
_CODE_BY_LANGID = {
    0x09: "en",
    0x19: "ru",
    0x0A: "es",
    0x07: "de",
    0x0C: "fr",
    0x10: "it",
    0x16: "pt",
    0x22: "uk",
    0x1F: "tr",
    0x04: "zh",
    0x11: "ja",
    0x12: "ko",
    0x02: "bg",
}
_LOCALE_ALIASES = {
    "russian": "ru",
    "english": "en",
    "german": "de",
    "french": "fr",
    "spanish": "es",
    "italian": "it",
    "portuguese": "pt",
    "ukrainian": "uk",
    "turkish": "tr",
    "chinese": "zh",
    "japanese": "ja",
    "korean": "ko",
    "bulgarian": "bg",
}
_current_language = DEFAULT_LANGUAGE  # resolved from the system locale below once helpers exist


def language_names() -> dict[str, str]:
    return dict(SUPPORTED_LANGUAGES)


def language_name(code: str) -> str:
    target = normalize_language_code(code)
    for item_code, name in SUPPORTED_LANGUAGES:
        if item_code == target:
            return name
    return "English"


def normalize_language_code(value: Any) -> str:
    text = str(value or "").strip().lower().replace("_", "-")
    if not text:
        return ""
    primary = text.split("-", 1)[0]
    if primary in _LOCALE_ALIASES:
        primary = _LOCALE_ALIASES[primary]
    return primary


def detect_system_language() -> str:
    """Return the supported language matching the system locale (fallback: en)."""
    for env_name in ("MYDIVE_LANGUAGE", "LANG", "LC_ALL", "LC_MESSAGES"):
        code = normalize_language_code(os.environ.get(env_name))
        if code in SUPPORTED_CODES:
            return code
    if os.name == "nt":
        try:
            buffer = ctypes.create_unicode_buffer(85)
            length = ctypes.windll.kernel32.GetUserDefaultLocaleName(buffer, 85)
            if length:
                code = normalize_language_code(buffer.value)
                if code in SUPPORTED_CODES:
                    return code
        except Exception:  # noqa: BLE001 - locale detection must never break startup
            pass
    try:
        loc = locale.getlocale()[0] or ""
        if loc:
            code = normalize_language_code(loc.split(".")[0])
            if code in SUPPORTED_CODES:
                return code
    except Exception:  # noqa: BLE001
        pass
    if os.name == "nt":
        try:
            lcid = int(ctypes.windll.kernel32.GetUserDefaultUILanguage()) & 0x3FF
            code = _CODE_BY_LANGID.get(lcid)
            if code in SUPPORTED_CODES:
                return code
        except Exception:  # noqa: BLE001
            pass
    return DEFAULT_LANGUAGE


def resolve_ui_language(value: Any = None, *, system_language: str | None = None) -> str:
    """Resolve a config value (code or system/empty) to a supported code."""
    text = str(value or "").strip().lower()
    if text in SYSTEM_LANGUAGE_VALUES:
        if system_language is not None:
            code = normalize_language_code(system_language)
            return code if code in SUPPORTED_CODES else DEFAULT_LANGUAGE
        return detect_system_language()
    code = normalize_language_code(text)
    return code if code in SUPPORTED_CODES else DEFAULT_LANGUAGE


def get_language() -> str:
    return _current_language


def set_language(value: Any = None, *, system_language: str | None = None) -> str:
    global _current_language
    _current_language = resolve_ui_language(value, system_language=system_language)
    return _current_language


def translate_text(text: str, language: str | None = None) -> str:
    """Translate one UI string into ``language`` (or the current language)."""
    if not text or not isinstance(text, str):
        return text
    code = normalize_language_code(language) if language else _current_language
    if code == SOURCE_LANGUAGE:
        return text
    if code not in SUPPORTED_CODES:
        code = DEFAULT_LANGUAGE
    catalog = CATALOGS.get(code, {})
    translated = catalog.get(text)
    if translated is not None:
        return translated
    translated = EN.get(text)
    if translated is not None:
        return translated
    return text


def tr(text: str, /, **kwargs: Any) -> str:
    """Translate a UI string for the current language and format placeholders."""
    translated = translate_text(text)
    if kwargs:
        try:
            return translated.format(**kwargs)
        except Exception:  # noqa: BLE001 - keep the translated text on bad format args
            return translated
    return translated


def _translate_widget_text(widget: Any) -> None:
    from PySide6.QtWidgets import (
        QAbstractButton,
        QComboBox,
        QGroupBox,
        QLabel,
        QLineEdit,
        QPlainTextEdit,
        QTabWidget,
        QTableWidget,
        QTextEdit,
    )

    if isinstance(widget, QTabWidget):
        for index in range(widget.count()):
            current = widget.tabText(index)
            translated = translate_text(current)
            if translated != current:
                widget.setTabText(index, translated)
    elif isinstance(widget, QTableWidget):
        model = widget.model()
        if model is not None:
            from PySide6.QtCore import Qt

            for column in range(model.columnCount()):
                value = model.headerData(column, Qt.Orientation.Horizontal)
                if isinstance(value, str):
                    translated = translate_text(value)
                    if translated != value:
                        model.setHeaderData(column, Qt.Orientation.Horizontal, translated)
    elif isinstance(widget, QComboBox):
        for index in range(widget.count()):
            current = widget.itemText(index)
            translated = translate_text(current)
            if translated != current:
                widget.setItemText(index, translated)
    elif isinstance(widget, (QLabel, QAbstractButton, QGroupBox)):
        current = widget.text()
        translated = translate_text(current)
        if translated != current:
            widget.setText(translated)
    if isinstance(widget, (QLineEdit, QPlainTextEdit, QTextEdit)):
        current = widget.placeholderText()
        translated = translate_text(current)
        if translated != current:
            widget.setPlaceholderText(translated)
    # Spin box suffixes such as " токенов", " с", " мс".
    from PySide6.QtWidgets import QDoubleSpinBox, QSpinBox

    if isinstance(widget, (QSpinBox, QDoubleSpinBox)):
        current = widget.suffix()
        translated = translate_text(current)
        if translated != current:
            widget.setSuffix(translated)
    tips = [(widget.toolTip(), widget.setToolTip), (widget.statusTip(), widget.setStatusTip)]
    for current, setter in tips:
        if current:
            translated = translate_text(current)
            if translated != current:
                setter(translated)


def localize_widget_tree(root: Any) -> None:
    """Translate all existing widget texts in a widget tree in place."""
    if root is None:
        return
    try:
        from PySide6.QtWidgets import QWidget
    except Exception:  # noqa: BLE001 - Qt is optional for non-desktop helpers
        return
    if get_language() == SOURCE_LANGUAGE:
        return
    try:
        title = root.windowTitle()
        if title:
            translated = translate_text(title)
            if translated != title:
                root.setWindowTitle(translated)
    except Exception:  # noqa: BLE001
        pass
    widgets = [root]
    try:
        widgets.extend(root.findChildren(QWidget))
    except Exception:  # noqa: BLE001
        pass
    for widget in widgets:
        try:
            _translate_widget_text(widget)
        except Exception:  # noqa: BLE001 - localization must never break UI creation
            continue


def localize_actions(actions: Any) -> None:
    """Translate a sequence of QAction texts and tooltips."""
    for action in actions or []:
        try:
            current = action.text()
            translated = translate_text(current)
            if translated != current:
                action.setText(translated)
            tip = action.toolTip()
            if tip:
                translated_tip = translate_text(tip)
                if translated_tip != tip:
                    action.setToolTip(translated_tip)
        except Exception:  # noqa: BLE001
            continue


def template(pattern: str, **values: Any) -> str:
    """Translate a template string containing ``{name}`` placeholders."""
    text = translate_text(pattern)
    try:
        return text.format(**values)
    except Exception:  # noqa: BLE001
        return text


__all__ = [
    "CATALOGS",
    "DEFAULT_LANGUAGE",
    "SUPPORTED_LANGUAGES",
    "SUPPORTED_CODES",
    "detect_system_language",
    "get_language",
    "language_name",
    "language_names",
    "localize_actions",
    "localize_widget_tree",
    "normalize_language_code",
    "resolve_ui_language",
    "set_language",
    "template",
    "tr",
    "translate_text",
]

# Resolve the initial interface language from the system locale (English fallback).
_current_language = detect_system_language()

_ = re  # keep re import available for future callers/extensions
