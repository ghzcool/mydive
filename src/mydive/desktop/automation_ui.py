"""Automation edit dialog shared by the activity/journal window."""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import QDateTime, Qt, QTime
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDateTimeEdit,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QSpinBox,
    QStackedWidget,
    QTimeEdit,
    QVBoxLayout,
    QWidget,
)

from ..automation import AutomationTask
from ..i18n import localize_widget_tree, tr


class AutomationEditDialog(QDialog):
    """Add/edit one automation task (one-time, daily or interval)."""

    def __init__(
        self,
        parent: QWidget | None,
        task: AutomationTask | None = None,
        *,
        title: str = "Автоматизация",
    ):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(580, 480)
        self._task = task
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self._title = QLineEdit(self)
        self._title.setPlaceholderText("Например: Напомнить позвонить маме")
        self._prompt = QPlainTextEdit(self)
        self._prompt.setPlaceholderText("Что сделать/сказать, когда задача сработает")
        self._prompt.setFixedHeight(90)
        self._type = QComboBox(self)
        self._type.addItem("Один раз", "once")
        self._type.addItem("Ежедневно", "daily")
        self._type.addItem("Каждые N минут", "interval")
        self._stack = QStackedWidget(self)
        once_page = QWidget(self)
        once_form = QFormLayout(once_page)
        once_form.setContentsMargins(0, 0, 0, 0)
        self._run_at = QDateTimeEdit(self)
        self._run_at.setCalendarPopup(True)
        self._run_at.setDisplayFormat("dd.MM.yyyy HH:mm")
        self._run_at.setDateTime(QDateTime.currentDateTime().addSecs(300))
        once_form.addRow("Когда запустить:", self._run_at)
        daily_page = QWidget(self)
        daily_form = QFormLayout(daily_page)
        daily_form.setContentsMargins(0, 0, 0, 0)
        self._time = QTimeEdit(self)
        self._time.setDisplayFormat("HH:mm")
        self._time.setTime(QTime(9, 0))
        daily_form.addRow("Время (каждый день):", self._time)
        interval_page = QWidget(self)
        interval_form = QFormLayout(interval_page)
        interval_form.setContentsMargins(0, 0, 0, 0)
        self._interval = QSpinBox(self)
        self._interval.setRange(1, 10080)
        self._interval.setValue(60)
        self._interval.setSuffix(" мин")
        interval_form.addRow("Интервал:", self._interval)
        self._stack.addWidget(once_page)
        self._stack.addWidget(daily_page)
        self._stack.addWidget(interval_page)
        self._type.currentIndexChanged.connect(self._stack.setCurrentIndex)
        self._speak = QCheckBox("Озвучивать результат голосом", self)
        self._speak.setChecked(True)
        self._persist_session = QCheckBox(
            "Сохранять сессию между запусками (история и автосжатие на 70%)", self
        )
        self._persist_session.setChecked(True)
        form.addRow("Название:", self._title)
        form.addRow("Задача:", self._prompt)
        form.addRow("Расписание:", self._type)
        form.addRow("", self._stack)
        form.addRow("", self._speak)
        form.addRow("", self._persist_session)
        layout.addLayout(form)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel, self
        )
        save_btn = buttons.button(QDialogButtonBox.StandardButton.Save)
        if save_btn is not None:
            save_btn.setText("Сохранить")
        cancel_btn = buttons.button(QDialogButtonBox.StandardButton.Cancel)
        if cancel_btn is not None:
            cancel_btn.setText("Отмена")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        localize_widget_tree(self)
        if task is not None:
            self._title.setText(task.title)
            self._prompt.setPlainText(task.prompt)
            index = self._type.findData(task.schedule_type)
            self._type.setCurrentIndex(max(0, index))
            if task.run_at:
                dt = QDateTime.fromString(task.run_at, Qt.DateFormat.ISODate)
                if dt.isValid():
                    self._run_at.setDateTime(dt)
            if task.time:
                parsed = QTime.fromString(task.time, "HH:mm")
                if parsed.isValid():
                    self._time.setTime(parsed)
            self._interval.setValue(max(1, int(task.interval_minutes or 60)))
            self._speak.setChecked(bool(task.speak))
            self._persist_session.setChecked(bool(getattr(task, "persist_session", True)))

    def collect(self) -> dict[str, Any]:
        prompt = self._prompt.toPlainText().strip()
        if not prompt:
            raise ValueError("Укажите задачу (что сделать).")
        title = self._title.text().strip() or prompt[:60]
        schedule_type = str(self._type.currentData())
        result: dict[str, Any] = {
            "title": title,
            "prompt": prompt,
            "schedule_type": schedule_type,
            "speak": bool(self._speak.isChecked()),
            "persist_session": bool(self._persist_session.isChecked()),
        }
        if schedule_type == "once":
            result["run_at"] = self._run_at.dateTime().toString("yyyy-MM-ddTHH:mm:ss")
        elif schedule_type == "daily":
            result["time"] = self._time.time().toString("HH:mm")
        else:
            result["interval_minutes"] = int(self._interval.value())
        return result

    def accept(self) -> None:  # noqa: D401
        try:
            self.collect()
        except ValueError as exc:
            QMessageBox.warning(self, self.windowTitle(), tr(str(exc)))
            return
        super().accept()


__all__ = ["AutomationEditDialog"]
