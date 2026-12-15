"""Visual states of the assistant shared by the tray icon and the overlay indicator."""

from __future__ import annotations

from typing import Any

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


def state_info(state: str) -> dict[str, Any]:
    return STATES.get(state, STATES["waiting_wake"])


def wake_display_name(phrase: str | None) -> str:
    value = " ".join(str(phrase or "").split()).strip() or "алиса"
    return value[:1].upper() + value[1:]


def display_text(state: str, detail: str = "", wake_phrase: str | None = None) -> str:
    """Return the Russian label shown in the indicator and tray."""
    info = state_info(state)
    if state == "waiting_wake":
        return f"Жду «{wake_display_name(wake_phrase or (detail if detail.startswith('wake:') else 'алиса'))}»"
    label = str(info["label"])
    detail = (detail or "").strip()
    if not detail:
        return label
    if state == "acting":
        tool = TOOL_LABELS_RU.get(detail.lower(), detail)
        return f"Выполняю: {tool}"
    if state == "error":
        short = detail.replace("\n", " ")
        if len(short) > 60:
            short = short[:57] + "…"
        return f"Ошибка: {short}"
    return label
