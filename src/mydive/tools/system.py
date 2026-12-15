"""Direct system actions: volume, media keys, clipboard and lock."""

from __future__ import annotations

import sys
from typing import Any

from .base import Tool, ToolResult


class SystemTool(Tool):
    name = "system"
    description = (
        "Perform direct system actions without mouse/keyboard: change or mute system volume, "
        "send media keys (play/pause, next, previous, stop), read/write clipboard, or lock the workstation."
    )
    parameters = {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": ["volume", "media", "clipboard_get", "clipboard_set", "lock"],
                "description": "System action.",
            },
            "volume_action": {
                "type": "string",
                "enum": ["up", "down", "set", "mute", "unmute", "toggle", "status"],
                "description": "Volume operation for action='volume'.",
            },
            "value": {
                "type": "number",
                "description": "Target volume percentage 0-100 for volume_action='set'.",
            },
            "media_action": {
                "type": "string",
                "enum": ["play_pause", "next", "previous", "stop"],
                "description": "Media key for action='media'.",
            },
            "text": {"type": "string", "description": "Clipboard text for action='clipboard_set'."},
        },
        "required": ["action"],
    }

    def __init__(self, options: dict[str, Any] | None = None):
        super().__init__(options)
        self.volume_step = float(self.options.get("volume_step", 0.1))

    # --- volume ---------------------------------------------------------
    @staticmethod
    def _endpoint_volume():
        if sys.platform != "win32":
            raise RuntimeError("Volume control is implemented for Windows only")
        from pycaw.pycaw import AudioUtilities

        speakers = AudioUtilities.GetSpeakers()
        # pycaw 20260927 exposes AudioDevice.EndpointVolume directly.
        endpoint = getattr(speakers, "EndpointVolume", None)
        if endpoint is not None:
            return endpoint
        # Older pycaw releases returned a raw IMMDevice with Activate().
        from ctypes import POINTER, cast

        from comtypes import CLSCTX_ALL
        from pycaw.pycaw import IAudioEndpointVolume

        interface = speakers.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
        return cast(interface, POINTER(IAudioEndpointVolume))

    def _volume(self, volume_action: str, value: Any = None) -> ToolResult:
        endpoint = self._endpoint_volume()
        current = float(endpoint.GetMasterVolumeLevelScalar())
        muted = bool(endpoint.GetMute())

        if volume_action == "status":
            return ToolResult(text=f"Volume: {round(current * 100)}% {'(muted)' if muted else ''}".strip())
        if volume_action == "up":
            new = min(1.0, current + self.volume_step)
            endpoint.SetMasterVolumeLevelScalar(new, None)
            return ToolResult(text=f"Volume increased to {round(new * 100)}%.")
        if volume_action == "down":
            new = max(0.0, current - self.volume_step)
            endpoint.SetMasterVolumeLevelScalar(new, None)
            return ToolResult(text=f"Volume decreased to {round(new * 100)}%.")
        if volume_action == "set":
            if value is None:
                raise ValueError("'value' is required for volume_action='set'")
            new = max(0.0, min(1.0, float(value) / 100.0))
            endpoint.SetMasterVolumeLevelScalar(new, None)
            if muted and new > 0:
                endpoint.SetMute(False, None)
            return ToolResult(text=f"Volume set to {round(new * 100)}%.")
        if volume_action == "mute":
            endpoint.SetMute(True, None)
            return ToolResult(text="Volume muted.")
        if volume_action == "unmute":
            endpoint.SetMute(False, None)
            return ToolResult(text="Volume unmuted.")
        if volume_action == "toggle":
            endpoint.SetMute(not muted, None)
            return ToolResult(text="Volume muted." if not muted else "Volume unmuted.")
        raise ValueError(f"Unsupported volume_action: {volume_action}")

    # --- media ----------------------------------------------------------
    @staticmethod
    def _send_key(vk: int) -> None:
        if sys.platform != "win32":
            raise RuntimeError("Media keys are implemented for Windows only")
        import ctypes

        user32 = ctypes.windll.user32
        user32.keybd_event(vk, 0, 0, 0)
        user32.keybd_event(vk, 0, 2, 0)

    def _media(self, media_action: str) -> ToolResult:
        keys = {"play_pause": 0xB3, "next": 0xB0, "previous": 0xB1, "stop": 0xB2}
        if media_action not in keys:
            raise ValueError(f"Unsupported media_action: {media_action}")
        self._send_key(keys[media_action])
        return ToolResult(text=f"Media key sent: {media_action}.")

    # --- dispatch -------------------------------------------------------
    def run(self, action: str, **kwargs: Any) -> ToolResult:
        action = str(action).lower()
        if action == "volume":
            return self._volume(str(kwargs.get("volume_action") or "status"), kwargs.get("value"))
        if action == "media":
            return self._media(str(kwargs.get("media_action") or ""))
        if action == "clipboard_get":
            import pyperclip

            try:
                text = pyperclip.paste()
            except Exception as exc:  # noqa: BLE001
                raise RuntimeError(f"Clipboard does not contain readable text: {exc}") from exc
            return ToolResult(text=f"Clipboard text:\n{text}")
        if action == "clipboard_set":
            text = kwargs.get("text")
            if text is None:
                raise ValueError("'text' is required for action='clipboard_set'")
            import pyperclip

            pyperclip.copy(str(text))
            return ToolResult(text=f"Clipboard set ({len(str(text))} characters).")
        if action == "lock":
            if sys.platform != "win32":
                raise RuntimeError("Lock is implemented for Windows only")
            import ctypes

            ctypes.windll.user32.LockWorkStation()
            return ToolResult(text="Workstation locked.")
        raise ValueError(f"Unsupported system action: {action}")
