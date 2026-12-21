"""Qt dialog showing the QR code and status for pairing the Android companion."""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ..companion.pairing import qr_png_bytes
from ..i18n import tr


class CompanionPairDialog(QDialog):
    """Shows a scannable pairing QR code that refreshes when the tunnel is ready."""

    def __init__(self, companion_service: Any, parent: QWidget | None = None):
        super().__init__(parent)
        self.service = companion_service
        self._last_uri = ""
        self._last_qr: QPixmap | None = None
        self.setWindowTitle(tr("Подключить телефон…"))
        self.setMinimumWidth(430)
        layout = QVBoxLayout(self)

        title = QLabel(tr("Приложение-компаньон MyDive для Android"), self)
        title.setStyleSheet("font-size: 15px; font-weight: 600;")
        layout.addWidget(title)

        self.info_label = QLabel(self)
        self.info_label.setWordWrap(True)
        self.info_label.setStyleSheet("color: #555;")
        layout.addWidget(self.info_label)

        self.qr_label = QLabel(self)
        self.qr_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.qr_label.setMinimumSize(300, 300)
        self.qr_label.setStyleSheet("background: white; border: 1px solid #ddd; border-radius: 8px;")
        layout.addWidget(self.qr_label, 1)

        self.status_label = QLabel(self)
        self.status_label.setWordWrap(True)
        layout.addWidget(self.status_label)

        self.uri_edit = QPlainTextEdit(self)
        self.uri_edit.setReadOnly(True)
        self.uri_edit.setMaximumHeight(64)
        self.uri_edit.setPlaceholderText(tr("Ссылка появится после запуска защищённого туннеля"))
        layout.addWidget(self.uri_edit)

        buttons = QHBoxLayout()
        self.copy_button = QPushButton(tr("Скопировать ссылку"), self)
        self.copy_button.clicked.connect(self._copy_uri)
        self.retry_button = QPushButton(tr("Перезапустить туннель"), self)
        self.retry_button.clicked.connect(self._retry_tunnel)
        self.rotate_button = QPushButton(tr("Новый ключ"), self)
        self.rotate_button.clicked.connect(self._rotate_key)
        close_button = QPushButton(tr("Закрыть"), self)
        close_button.clicked.connect(self.accept)
        buttons.addWidget(self.copy_button)
        buttons.addWidget(self.retry_button)
        buttons.addWidget(self.rotate_button)
        buttons.addStretch(1)
        buttons.addWidget(close_button)
        layout.addLayout(buttons)

        self._timer = QTimer(self)
        self._timer.setInterval(500)
        self._timer.timeout.connect(self.refresh)
        self._timer.start()
        self.refresh()

    # --- helpers ---------------------------------------------------------
    def _set_pixmap(self, pixmap: QPixmap) -> None:
        self.qr_label.setPixmap(
            pixmap.scaled(
                280,
                280,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
        )

    def _closeEvent_cleanup(self) -> None:
        try:
            self._timer.stop()
        except Exception:  # noqa: BLE001
            pass

    def closeEvent(self, event: Any) -> None:  # noqa: N802 - Qt override
        self._closeEvent_cleanup()
        super().closeEvent(event)

    def accept(self) -> None:  # noqa: D401 - Qt override
        self._closeEvent_cleanup()
        super().accept()

    # --- actions ---------------------------------------------------------
    def _copy_uri(self) -> None:
        uri = self.uri_edit.toPlainText().strip()
        if not uri:
            return
        try:
            QApplication.clipboard().setText(uri)
            self.status_label.setText(tr("Ссылка для подключения скопирована."))
        except Exception as exc:  # noqa: BLE001
            self.status_label.setText(tr("Не удалось скопировать ссылку: {}").format(exc))

    def _retry_tunnel(self) -> None:
        try:
            if hasattr(self.service, "retry_tunnel"):
                self.service.retry_tunnel()
        except Exception as exc:  # noqa: BLE001
            self.status_label.setText(tr("Не удалось перезапустить туннель: {}").format(exc))
        self.refresh()

    def _rotate_key(self) -> None:
        answer = QMessageBox.question(
            self,
            tr("Новый ключ подключения"),
            tr(
                "Создать новый ключ шифрования? Уже подключённые телефоны перестанут "
                "подключаться, пока вы не отсканируете новый QR-код."
            ),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            self.service.rotate_key()
            self._last_uri = ""
            self._last_qr = None
            self.status_label.setText(tr("Ключ обновлён. Отсканируйте новый QR-код на телефоне."))
        except Exception as exc:  # noqa: BLE001
            self.status_label.setText(tr("Не удалось обновить ключ: {}").format(exc))
        self.refresh()

    def refresh(self) -> None:
        try:
            status = self.service.status()
        except Exception as exc:  # noqa: BLE001
            self.status_label.setText(tr("Служба подключения недоступна: {}").format(exc))
            return
        enabled = bool(status.get("enabled"))
        uri = str(status.get("pairing_uri") or "")
        tunnel = status.get("tunnel") if isinstance(status.get("tunnel"), dict) else {}
        tunnel_status = str(tunnel.get("status") or "")
        error = str(status.get("error") or "")

        info = [
            tr("Имя компьютера: {}").format(status.get("name") or "MyDive"),
            tr("ID подключения: {}").format(status.get("desktop_id") or "—"),
            tr("Ключ: версия {}").format(status.get("key_version") or 1),
        ]
        if status.get("public_url"):
            info.append(tr("Адрес: {}").format(status.get("public_url")))
        self.info_label.setText("\n".join(info))

        self.copy_button.setEnabled(bool(uri))
        self.retry_button.setVisible(not bool(status.get("public_url")))
        self.retry_button.setEnabled(bool(enabled))
        self.uri_edit.setPlainText(uri)

        if not enabled:
            self.qr_label.clear()
            self.qr_label.setText(tr("Подключение телефона отключено в config.toml ([companion] enabled = true)."))
            self.status_label.setText(tr("Включите companion.enabled и перезапустите MyDive."))
            return
        if uri:
            if uri != self._last_uri or self._last_qr is None:
                try:
                    png = qr_png_bytes(uri)
                    pixmap = QPixmap()
                    if pixmap.loadFromData(png, "PNG"):
                        self._last_qr = pixmap
                        self._last_uri = uri
                except Exception as exc:  # noqa: BLE001
                    self.qr_label.clear()
                    self.qr_label.setText(tr("Не удалось построить QR-код: {}").format(exc))
                    self.status_label.setText(
                        tr("Ссылка готова, но для QR-кода нужен пакет qrcode ({})").format(exc)
                    )
                    return
            self._set_pixmap(self._last_qr)
            if status.get("phone_connected"):
                conn = tr("Телефон подключён ({}).").format(status.get("last_client") or "")
            elif status.get("last_seen_at"):
                conn = tr("Последнее подключение: {}").format(status.get("last_seen_iso") or "")
            else:
                conn = tr("Телефон ещё не подключался.")
            self.status_label.setText(
                tr("Отсканируйте QR-код в приложении MyDive Companion. Соединение защищено TLS и сквозным шифрованием AES-256-GCM.") + "\n" + conn
            )
            return

        self.qr_label.clear()
        self._last_uri = ""
        self._last_qr = None
        if error:
            self.status_label.setText(tr("Не удалось подготовить удалённое подключение: {}").format(error))
            self.qr_label.setText(tr("Нет защищённого адреса для QR-кода.\nПроверьте интернет или companion.public_url."))
        elif tunnel_status in {"starting", "downloading"}:
            progress = int(tunnel.get("progress") or 0)
            if progress > 0:
                self.status_label.setText(tr("Загрузка защищённого туннеля cloudflared: {}%…").format(progress))
            else:
                self.status_label.setText(tr("Запуск защищённого туннеля…"))
            self.qr_label.setText(tr("Подготовка подключения…"))
        else:
            self.status_label.setText(tr("Ожидание защищённого подключения…"))
            self.qr_label.setText(tr("Подготовка подключения…"))


__all__ = ["CompanionPairDialog"]
