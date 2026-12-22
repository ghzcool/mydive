"""Desktop toast notifications (visible reminders on screen)."""

from __future__ import annotations

import os
import subprocess
from typing import Any

from ..proc import hidden_process_kwargs
from .base import Tool, ToolResult


def show_windows_toast(title: str, message: str, timeout: float = 15.0) -> bool:
    """Show a Windows toast notification via WinRT PowerShell (hidden)."""
    script = (
        "$ErrorActionPreference='Stop'; "
        "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] > $null; "
        "[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] > $null; "
        "$title=[System.Security.SecurityElement]::Escape($env:MYDIVE_NOTIFY_TITLE); "
        "$msg=[System.Security.SecurityElement]::Escape($env:MYDIVE_NOTIFY_MESSAGE); "
        "$xml=New-Object Windows.Data.Xml.Dom.XmlDocument; "
        "$xml.LoadXml(\"<toast><visual><binding template=`\"ToastText02`\"><text id=`\"1`\">$title</text>"
        "<text id=`\"2`\">$msg</text></binding></visual></toast>\"); "
        "$toast=New-Object Windows.UI.Notifications.ToastNotification $xml; "
        "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('MyDive').Show($toast)"
    )
    env = dict(os.environ)
    env["MYDIVE_NOTIFY_TITLE"] = str(title or "MyDive")
    env["MYDIVE_NOTIFY_MESSAGE"] = str(message or "")
    proc = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", script],
        capture_output=True,
        timeout=timeout,
        env=env,
        **hidden_process_kwargs(),
    )
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or b"").decode("utf-8", errors="replace").strip()[-500:]
        raise RuntimeError(f"Windows toast failed (exit {proc.returncode}): {detail}")
    return True


class NotifyTool(Tool):
    name = "notify"
    description = (
        "Show a visible desktop notification/toast on the user's screen (e.g. for reminders and automation "
        "results). Args: message (required), optional title (default 'MyDive'). The notification stays "
        "visible in the Windows notification area while the user is away from the PC. "
        "Respects desktop.notifications: when disabled, no toast is shown."
    )
    parameters = {
        "type": "object",
        "properties": {
            "title": {"type": "string", "description": "Notification title (default 'MyDive')."},
            "message": {"type": "string", "description": "Notification body text."},
        },
        "required": ["message"],
    }

    def __init__(self, options: dict[str, Any] | None = None):
        super().__init__(options)
        self._enabled = bool(self.options.get("_notifications_enabled", True))
        self._toast = self.options.get("_toast") or show_windows_toast
        self._notify = self.options.get("_notify")

    def run(self, message: str, title: str | None = None) -> ToolResult:
        body = str(message or "").strip()
        if not body:
            raise ValueError("message must not be empty")
        if not self._enabled:
            return ToolResult(
                text="Desktop notifications are disabled in settings (desktop.notifications = false); nothing was shown."
            )
        heading = str(title or "MyDive").strip() or "MyDive"
        try:
            result = self._toast(heading, body)
            if result is False:
                raise RuntimeError("toast implementation returned False")
        except Exception as exc:  # noqa: BLE001 - fallback to runtime notification callback
            callback = self._notify
            if callable(callback):
                try:
                    callback(f"{heading}: {body}")
                    return ToolResult(
                        text=f"Desktop notification shown via app notification callback: {heading} — {body[:160]}"
                    )
                except Exception as callback_exc:  # noqa: BLE001
                    raise RuntimeError(f"notification failed: {exc}; callback failed: {callback_exc}") from exc
            raise RuntimeError(f"could not show desktop notification: {exc}") from exc
        return ToolResult(text=f"Desktop notification shown: {heading} — {body[:200]}")
