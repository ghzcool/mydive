"""Visual states of the assistant shared by the tray icon and the overlay indicator."""

from __future__ import annotations

from typing import Any

from ..i18n import tr

STATES: dict[str, dict[str, Any]] = {
    "waiting_wake": {"label": "Жду «Алиса»", "color": "#4a90d9", "pulse": False},
    "listening": {"label": "Слушаю…", "color": "#2ecc71", "pulse": True},
    "thinking": {"label": "Думаю…", "color": "#f39c12", "pulse": True},
    "acting": {"label": "Выполняю…", "color": "#9b59b6", "pulse": True},
    "speaking": {"label": "Говорю…", "color": "#1abc9c", "pulse": True},
    "paused": {"label": "Пауза", "color": "#7f8c8d", "pulse": False},
    "error": {"label": "Ошибка", "color": "#e74c3c", "pulse": False},
}

TOOL_LABELS_RU = {
    "screenshot": "снимок экрана",
    "mouse": "мышь",
    "keyboard": "клавиатура",
    "windows": "окна",
    "system": "система",
    "shell": "терминал",
    "opencode": "OpenCode",
}

# Colors for active child-session circles above the indicator; each color
# reflects what that child is doing right now.
CHILD_TOOL_COLORS: dict[str, str] = {
    "browser": "#3498db",
    "webui": "#2e86de",
    "opencode": "#8e44ad",
    "shell": "#e67e22",
    "ffmpeg": "#e67e22",
    "imagemagick": "#e67e22",
    "screenshot": "#16a085",
    "mouse": "#16a085",
    "keyboard": "#16a085",
    "input_queue": "#16a085",
    "windows": "#16a085",
    "window_input": "#16a085",
    "imagegen": "#e84393",
    "overlay": "#fd79a8",
    "notify": "#e84393",
    "memory": "#00b894",
    "skills": "#00b894",
    "sync": "#00b894",
    "read_file": "#27ae60",
    "write_file": "#27ae60",
    "edit_file": "#27ae60",
    "search_files": "#27ae60",
    "batch_files": "#27ae60",
    "logs": "#27ae60",
    "speak": "#1abc9c",
    "announce": "#fdcb6e",
    "ask_user": "#fdcb6e",
    "child_sessions": "#6c5ce7",
    "state": "#636e72",
    "automations": "#a29bfe",
    "emergency": "#e74c3c",
}
CHILD_THINKING_COLOR = "#f39c12"
CHILD_RUNNING_COLOR = "#9b59b6"


def child_activity_info(info: dict[str, Any] | None) -> dict[str, str]:
    """Describe a child session's current activity (key, localized label, circle color)."""
    data = info if isinstance(info, dict) else {}
    tool = str(data.get("current_tool") or "").strip().lower()
    phase = str(data.get("phase") or "").strip().lower()
    if tool:
        color = CHILD_TOOL_COLORS.get(tool, CHILD_RUNNING_COLOR)
        label = tr(TOOL_LABELS_RU.get(tool, tool))
        return {"key": tool, "label": label, "color": color}
    if phase in {"thinking", ""}:
        return {"key": "thinking", "label": tr("Думаю…"), "color": CHILD_THINKING_COLOR}
    return {"key": phase or "running", "label": tr("Выполняю…"), "color": CHILD_RUNNING_COLOR}


def state_info(state: str) -> dict[str, Any]:
    return STATES.get(state, STATES["waiting_wake"])


def wake_display_name(phrase: str | None) -> str:
    value = " ".join(str(phrase or "").split()).strip() or "алиса"
    return value[:1].upper() + value[1:]


def display_text(state: str, detail: str = "", wake_phrase: str | None = None) -> str:
    """Return the localized label shown in the indicator and tray."""
    info = state_info(state)
    if state == "waiting_wake":
        wake = wake_display_name(wake_phrase or (detail if detail.startswith("wake:") else "алиса"))
        return tr("Жду «{}»",).format(wake)
    label = tr(str(info["label"]))
    detail = (detail or "").strip()
    if not detail:
        return label
    if state == "acting":
        tool = tr(TOOL_LABELS_RU.get(detail.lower(), detail))
        return tr("Выполняю: {}").format(tool)
    if state == "error":
        short = detail.replace("\n", " ")
        if len(short) > 60:
            short = short[:57] + "…"
        return tr("Ошибка: {}").format(short)
    return label
