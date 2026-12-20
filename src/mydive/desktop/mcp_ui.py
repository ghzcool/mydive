"""Dialogs for managing configured MCP servers."""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from ..i18n import localize_widget_tree
from ..mcp import MCPManager


def _parse_key_values(text: str) -> dict[str, str]:
    result: dict[str, str] = {}
    for raw in str(text or "").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            raise ValueError(f"строка должна иметь вид KEY=value: {raw!r}")
        key, value = line.split("=", 1)
        key = key.strip()
        if not key:
            raise ValueError(f"пустой ключ в строке: {raw!r}")
        result[key] = value.strip()
    return result


def _format_key_values(values: Any) -> str:
    if not isinstance(values, dict):
        return ""
    return "\n".join(f"{key}={value}" for key, value in values.items())


class MCPServerEditDialog(QDialog):
    """Create/edit one MCP server configuration (trust check happens after accept)."""

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        cfg: Any = None,
        server: dict[str, Any] | None = None,
        manager: MCPManager | None = None,
    ):
        super().__init__(parent)
        self.cfg = cfg
        self.manager = manager
        self._editing_id = str((server or {}).get("id") or "").strip()
        self.setWindowTitle("Изменить MCP-сервер" if self._editing_id else "Добавить MCP-сервер")
        self.resize(640, 620)

        root = QVBoxLayout(self)
        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        self._form = form
        self.name_edit = QLineEdit(self)
        self.name_edit.setPlaceholderText("Например, filesystem или weather")
        self.id_edit = QLineEdit(self)
        self.id_edit.setPlaceholderText("латиница/цифры/-/_ (необязательно)")
        if self._editing_id:
            self.id_edit.setText(self._editing_id)
            self.id_edit.setEnabled(False)
        self.description_edit = QLineEdit(self)
        self.transport_combo = QComboBox(self)
        self.transport_combo.addItem("stdio (локальный процесс)", "stdio")
        self.transport_combo.addItem("http (Streamable HTTP)", "http")
        current_transport = str((server or {}).get("transport") or "stdio").lower()
        idx = self.transport_combo.findData(current_transport)
        self.transport_combo.setCurrentIndex(idx if idx >= 0 else 0)
        self.command_edit = QLineEdit(self)
        self.command_edit.setPlaceholderText("npx, uvx, python или путь к исполняемому файлу")
        self.args_edit = QPlainTextEdit(self)
        self.args_edit.setPlaceholderText("По одному аргументу на строку")
        self.args_edit.setFixedHeight(86)
        self.cwd_edit = QLineEdit(self)
        self.cwd_edit.setPlaceholderText("Рабочая папка (необязательно)")
        self.env_edit = QPlainTextEdit(self)
        self.env_edit.setPlaceholderText("KEY=value (по одному на строку; секреты можно брать из .env через ${VAR})")
        self.env_edit.setFixedHeight(64)
        self.url_edit = QLineEdit(self)
        self.url_edit.setPlaceholderText("https://example.com/mcp или http://127.0.0.1:8080/mcp")
        self.headers_edit = QPlainTextEdit(self)
        self.headers_edit.setPlaceholderText("Header=value (по одному на строку)")
        self.headers_edit.setFixedHeight(64)
        self.package_edit = QLineEdit(self)
        self.package_edit.setPlaceholderText("npm-пакет или имя PyPI-пакета")
        self.package_registry_combo = QComboBox(self)
        self.package_registry_combo.addItem("Определить автоматически", "")
        self.package_registry_combo.addItem("npm", "npm")
        self.package_registry_combo.addItem("PyPI", "pypi")
        self.version_edit = QLineEdit(self)
        self.source_url_edit = QLineEdit(self)
        self.source_url_edit.setPlaceholderText("https://github.com/... (используется проверкой доверия)")
        self.timeout_spin = QSpinBox(self)
        self.timeout_spin.setRange(1, 600)
        self.timeout_spin.setSuffix(" с")
        self.startup_spin = QSpinBox(self)
        self.startup_spin.setRange(1, 120)
        self.startup_spin.setSuffix(" с")
        self.enabled_cb = QCheckBox("Сервер включён", self)
        self.enabled_cb.setChecked(bool((server or {}).get("enabled", True)))
        note = QLabel(
            "Перед сохранением обязательна проверка безопасности по доверенным источникам "
            "(официальный реестр MCP, npm/PyPI, GitHub, OSV). Подключение и установка выполняются "
            "только после вашего подтверждения; опасные серверы блокируются.",
            self,
        )
        note.setWordWrap(True)
        note.setStyleSheet("color: #666;")

        form.addRow("Название:", self.name_edit)
        form.addRow("ID:", self.id_edit)
        form.addRow("Описание:", self.description_edit)
        form.addRow("Транспорт:", self.transport_combo)
        form.addRow("Команда:", self.command_edit)
        form.addRow("Аргументы:", self.args_edit)
        form.addRow("Рабочая папка:", self.cwd_edit)
        form.addRow("Переменные окружения:", self.env_edit)
        form.addRow("URL сервера:", self.url_edit)
        form.addRow("HTTP-заголовки:", self.headers_edit)
        form.addRow("Пакет:", self.package_edit)
        form.addRow("Реестр пакета:", self.package_registry_combo)
        form.addRow("Версия:", self.version_edit)
        form.addRow("Исходный репозиторий:", self.source_url_edit)
        form.addRow("Таймаут запроса:", self.timeout_spin)
        form.addRow("Таймаут запуска:", self.startup_spin)
        form.addRow("", self.enabled_cb)
        root.addLayout(form)
        root.addWidget(note)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel,
            self,
        )
        save = buttons.button(QDialogButtonBox.StandardButton.Save)
        if save is not None:
            save.setText("Сохранить")
        cancel = buttons.button(QDialogButtonBox.StandardButton.Cancel)
        if cancel is not None:
            cancel.setText("Отмена")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

        existing = dict(server or {})
        self.name_edit.setText(str(existing.get("name") or ""))
        self.description_edit.setText(str(existing.get("description") or ""))
        self.command_edit.setText(str(existing.get("command") or ""))
        args = existing.get("args") or []
        if isinstance(args, str):
            args = [args]
        self.args_edit.setPlainText("\n".join(str(a) for a in args))
        self.cwd_edit.setText(str(existing.get("cwd") or ""))
        self.env_edit.setPlainText(_format_key_values(existing.get("env") or {}))
        self.url_edit.setText(str(existing.get("url") or ""))
        self.headers_edit.setPlainText(_format_key_values(existing.get("headers") or {}))
        self.package_edit.setText(str(existing.get("package") or ""))
        registry = str(existing.get("package_registry") or "").lower()
        ridx = self.package_registry_combo.findData(registry)
        self.package_registry_combo.setCurrentIndex(ridx if ridx >= 0 else 0)
        self.version_edit.setText(str(existing.get("version") or ""))
        self.source_url_edit.setText(str(existing.get("source_url") or ""))
        self.timeout_spin.setValue(max(1, min(600, int(float(existing.get("timeout_s") or 60)))))
        self.startup_spin.setValue(
            max(1, min(120, int(float(existing.get("startup_timeout_s") or 30))))
        )
        self.transport_combo.currentIndexChanged.connect(lambda _i=0: self._sync_visibility())
        self._sync_visibility()
        localize_widget_tree(self)

    def _is_http(self) -> bool:
        return str(self.transport_combo.currentData() or "stdio") == "http"

    def _sync_visibility(self) -> None:
        is_http = self._is_http()
        form = self._form
        if isinstance(form, QFormLayout):
            for widget in (
                self.command_edit,
                self.args_edit,
                self.cwd_edit,
                self.env_edit,
            ):
                form.setRowVisible(widget, not is_http)
            for widget in (self.url_edit, self.headers_edit):
                form.setRowVisible(widget, is_http)

    @staticmethod
    def _args_lines(text: str) -> list[str]:
        return [line.strip() for line in str(text or "").splitlines() if line.strip()]

    def values(self) -> dict[str, Any]:
        transport = str(self.transport_combo.currentData() or "stdio")
        name = self.name_edit.text().strip()
        sid = self.id_edit.text().strip()
        if self._editing_id:
            sid = self._editing_id
        if not name:
            name = sid or self.command_edit.text().strip() or self.url_edit.text().strip() or "mcp"
        return {
            "id": sid,
            "name": name,
            "description": self.description_edit.text().strip(),
            "transport": transport,
            "command": self.command_edit.text().strip() if transport == "stdio" else "",
            "args": self._args_lines(self.args_edit.toPlainText()) if transport == "stdio" else [],
            "cwd": self.cwd_edit.text().strip() if transport == "stdio" else "",
            "env": _parse_key_values(self.env_edit.toPlainText()) if transport == "stdio" else {},
            "url": self.url_edit.text().strip() if transport == "http" else "",
            "headers": _parse_key_values(self.headers_edit.toPlainText()) if transport == "http" else {},
            "package": self.package_edit.text().strip(),
            "package_registry": str(self.package_registry_combo.currentData() or ""),
            "version": self.version_edit.text().strip(),
            "source_url": self.source_url_edit.text().strip(),
            "timeout_s": int(self.timeout_spin.value()),
            "startup_timeout_s": int(self.startup_spin.value()),
            "enabled": bool(self.enabled_cb.isChecked()),
        }

    def accept(self) -> None:  # noqa: D401 - Qt override
        try:
            values = self.values()
            if values["transport"] == "stdio" and not values["command"]:
                raise ValueError("Укажите команду запуска для stdio-сервера.")
            if values["transport"] == "http" and not str(values["url"]).lower().startswith(("http://", "https://")):
                raise ValueError("Укажите http(s) URL для HTTP-сервера.")
        except ValueError as exc:
            QMessageBox.warning(self, self.windowTitle(), str(exc))
            return
        super().accept()
