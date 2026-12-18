"""Direct system actions: volume, media keys, clipboard/history, brightness, Bluetooth and lock."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

from ..clipboard_history import ClipboardHistory
from ..proc import hidden_process_kwargs
from .base import Tool, ToolResult


def _run_ps_json(script: str, timeout: float = 20.0) -> Any:
    """Run a hidden PowerShell script returning one JSON object line."""
    full_script = (
        "$ErrorActionPreference='Stop'; "
        "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8; "
        "$OutputEncoding=[System.Text.Encoding]::UTF8; "
        + script
    )
    proc = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", full_script],
        capture_output=True,
        timeout=timeout,
        **hidden_process_kwargs(),
    )
    stdout = (proc.stdout or b"").decode("utf-8-sig", errors="replace").strip()
    stderr = (proc.stderr or b"").decode("utf-8-sig", errors="replace").strip()
    if proc.returncode != 0:
        detail = (stderr or stdout or f"exit {proc.returncode}")[-600:]
        raise RuntimeError(f"PowerShell command failed: {detail}")
    lines = [line.strip() for line in stdout.splitlines() if line.strip()]
    if not lines:
        return {}
    for line in reversed(lines):
        try:
            return json.loads(line)
        except Exception:  # noqa: BLE001
            continue
    raise RuntimeError(f"PowerShell returned non-JSON output: {stdout[-400:]}")


def _ps_quote(value: Any) -> str:
    return "'" + str(value or "").replace("'", "''") + "'"


class SystemTool(Tool):
    name = "system"
    description = (
        "Perform direct system actions without mouse/keyboard: system volume and per-device volume "
        "(audio_devices to list outputs, optional device name/index), media keys, clipboard get/set plus "
        "clipboard history/quick pick, screen brightness (get/set/up/down), Bluetooth device status/list and "
        "enable/disable, or lock the workstation. Network/Wi-Fi settings are intentionally not included."
    )
    parameters = {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": [
                    "volume",
                    "audio_devices",
                    "media",
                    "clipboard_get",
                    "clipboard_set",
                    "clipboard_history",
                    "clipboard_pick",
                    "clipboard_clear_history",
                    "lock",
                    "brightness",
                    "bluetooth",
                ],
                "description": "System action.",
            },
            "volume_action": {
                "type": "string",
                "enum": ["up", "down", "set", "mute", "unmute", "toggle", "status"],
                "description": "Volume operation for action='volume'.",
            },
            "device": {
                "type": "string",
                "description": "Optional output device name substring or 1-based index for action='volume' (also Bluetooth device filter).",
            },
            "value": {
                "type": "number",
                "description": "Target percentage 0-100 for volume/brightness set.",
            },
            "media_action": {
                "type": "string",
                "enum": ["play_pause", "next", "previous", "stop"],
                "description": "Media key for action='media'.",
            },
            "text": {"type": "string", "description": "Clipboard text for action='clipboard_set'."},
            "query": {"type": "string", "description": "Substring filter for clipboard_history or clipboard_pick."},
            "index": {"type": "integer", "description": "1-based clipboard history entry index for clipboard_pick."},
            "limit": {"type": "integer", "description": "Maximum clipboard_history entries (default 20)."},
            "brightness_action": {
                "type": "string",
                "enum": ["get", "status", "set", "up", "down"],
                "description": "Brightness operation for action='brightness' (default get).",
            },
            "step": {"type": "number", "description": "Brightness step in percent for up/down (default 10)."},
            "bluetooth_action": {
                "type": "string",
                "enum": ["list", "status", "enable", "disable", "on", "off"],
                "description": "Bluetooth operation for action='bluetooth'.",
            },
        },
        "required": ["action"],
    }

    def __init__(self, options: dict[str, Any] | None = None):
        super().__init__(options)
        self.volume_step = float(self.options.get("volume_step", 0.1))
        self._root = Path(str(self.options.get("_root", "."))).expanduser()
        history_path = str(self.options.get("_history_path", "") or "").strip()
        if history_path:
            path = Path(history_path).expanduser()
            if not path.is_absolute():
                path = self._root / path
        else:
            path = self._root / ".mydive" / "clipboard_history.json"
        self._history = ClipboardHistory(path)

    # --- volume ---------------------------------------------------------
    @staticmethod
    def _device_endpoint(device: Any):
        endpoint = getattr(device, "EndpointVolume", None)
        if endpoint is not None:
            return endpoint
        from ctypes import POINTER, cast

        from comtypes import CLSCTX_ALL
        from pycaw.pycaw import IAudioEndpointVolume

        interface = device.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
        return cast(interface, POINTER(IAudioEndpointVolume))

    @classmethod
    def _output_devices(cls) -> list[Any]:
        if sys.platform != "win32":
            return []
        from pycaw.pycaw import AudioUtilities

        try:
            from pycaw.constants import EDataFlow

            data_flow = EDataFlow.eRender.value
        except Exception:  # noqa: BLE001
            data_flow = 0
        devices = AudioUtilities.GetAllDevices(data_flow=data_flow)
        return [device for device in devices if getattr(device, "FriendlyName", "")]

    @classmethod
    def _resolve_output_device(cls, device: str | None = None) -> tuple[str, Any]:
        if sys.platform != "win32":
            raise RuntimeError("Volume control is implemented for Windows only")
        wanted = str(device or "").strip()
        if not wanted or wanted.lower() == "default":
            from pycaw.pycaw import AudioUtilities

            speakers = AudioUtilities.GetSpeakers()
            name = str(getattr(speakers, "FriendlyName", "") or "default output")
            return name, cls._device_endpoint(speakers)
        devices = cls._output_devices()
        if not devices:
            raise RuntimeError("no audio output devices found")
        if wanted.isdigit():
            index = int(wanted)
            if index < 1 or index > len(devices):
                raise ValueError(f"audio device index {index} out of range (1..{len(devices)})")
            selected = devices[index - 1]
        else:
            needle = wanted.lower()
            matches = [d for d in devices if needle in str(getattr(d, "FriendlyName", "")).lower()]
            if not matches:
                names = "; ".join(f"{i}. {getattr(d, 'FriendlyName', '?')}" for i, d in enumerate(devices, start=1))
                raise ValueError(f"audio output device matching {wanted!r} not found; available: {names}")
            selected = matches[0]
        name = str(getattr(selected, "FriendlyName", "") or "output")
        return name, cls._device_endpoint(selected)

    def _volume(self, volume_action: str, value: Any = None, device: str | None = None) -> ToolResult:
        name, endpoint = self._resolve_output_device(device)
        current = float(endpoint.GetMasterVolumeLevelScalar())
        muted = bool(endpoint.GetMute())
        suffix = f" [{name}]" if str(device or "").strip() else ""
        if volume_action == "status":
            return ToolResult(text=f"Volume{suffix}: {round(current * 100)}% {'(muted)' if muted else ''}".strip())
        if volume_action == "up":
            new = min(1.0, current + self.volume_step)
            endpoint.SetMasterVolumeLevelScalar(new, None)
            return ToolResult(text=f"Volume increased to {round(new * 100)}%{suffix}.")
        if volume_action == "down":
            new = max(0.0, current - self.volume_step)
            endpoint.SetMasterVolumeLevelScalar(new, None)
            return ToolResult(text=f"Volume decreased to {round(new * 100)}%{suffix}.")
        if volume_action == "set":
            if value is None:
                raise ValueError("'value' is required for volume_action='set'")
            new = max(0.0, min(1.0, float(value) / 100.0))
            endpoint.SetMasterVolumeLevelScalar(new, None)
            if muted and new > 0:
                endpoint.SetMute(False, None)
            return ToolResult(text=f"Volume set to {round(new * 100)}%{suffix}.")
        if volume_action == "mute":
            endpoint.SetMute(True, None)
            return ToolResult(text=f"Volume muted{suffix}.")
        if volume_action == "unmute":
            endpoint.SetMute(False, None)
            return ToolResult(text=f"Volume unmuted{suffix}.")
        if volume_action == "toggle":
            endpoint.SetMute(not muted, None)
            return ToolResult(text=(f"Volume muted{suffix}." if not muted else f"Volume unmuted{suffix}."))
        raise ValueError(f"Unsupported volume_action: {volume_action}")

    def _list_audio_devices(self) -> ToolResult:
        devices = self._output_devices()
        if not devices:
            return ToolResult(text="No audio output devices found.")
        lines = [f"Audio output devices ({len(devices)}):"]
        for index, device in enumerate(devices, start=1):
            name = str(getattr(device, "FriendlyName", "") or "?")
            detail = ""
            try:
                endpoint = self._device_endpoint(device)
                pct = round(float(endpoint.GetMasterVolumeLevelScalar()) * 100)
                muted = bool(endpoint.GetMute())
                detail = f" — {pct}%{' (muted)' if muted else ''}"
            except Exception:  # noqa: BLE001
                detail = ""
            lines.append(f"{index}. {name}{detail}")
        return ToolResult(text="\n".join(lines))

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

    # --- brightness -----------------------------------------------------
    @staticmethod
    def _brightness_get() -> int:
        script = (
            "$m=Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightness | Select-Object -First 1; "
            "if (-not $m) { throw 'no brightness-capable display found' }; "
            "[pscustomobject]@{current=[int]$m.CurrentBrightness} | ConvertTo-Json -Compress"
        )
        data = _run_ps_json(script)
        if not isinstance(data, dict) or data.get("current") is None:
            raise RuntimeError("could not read display brightness")
        return max(0, min(100, int(data["current"])))

    @staticmethod
    def _brightness_set(value: int) -> int:
        level = max(0, min(100, int(value)))
        script = (
            "$m=Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightnessMethods | Select-Object -First 1; "
            "if (-not $m) { throw 'no brightness-capable display found' }; "
            f"$null=Invoke-CimMethod -InputObject $m -MethodName WmiSetBrightness -Arguments @{{Timeout=1; Brightness=[byte]{level}}}; "
            f"[pscustomobject]@{{current={level}}} | ConvertTo-Json -Compress"
        )
        data = _run_ps_json(script)
        current = data.get("current") if isinstance(data, dict) else None
        return level if current is None else max(0, min(100, int(current)))

    def _brightness(self, action: str, value: Any = None, step: Any = None) -> ToolResult:
        op = str(action or "get").strip().lower()
        if op in {"get", "status", "current"}:
            current = self._brightness_get()
            return ToolResult(text=f"Brightness: {current}%.")
        if op in {"up", "down"}:
            delta = int(round(float(step))) if step not in (None, "") else 10
            current = self._brightness_get()
            target = max(0, min(100, current + delta if op == "up" else current - delta))
            level = self._brightness_set(target)
            return ToolResult(text=f"Brightness {'increased' if op == 'up' else 'decreased'} to {level}%.")
        if op == "set":
            if value is None:
                raise ValueError("'value' is required for brightness_action='set'")
            target = int(round(float(value)))
            if target < 0 or target > 100:
                raise ValueError("brightness value must be between 0 and 100")
            level = self._brightness_set(target)
            return ToolResult(text=f"Brightness set to {level}%.")
        raise ValueError(f"Unsupported brightness_action: {action}")

    # --- Bluetooth ------------------------------------------------------
    def _bluetooth_list(self) -> ToolResult:
        script = (
            "$devs=@(Get-PnpDevice -Class Bluetooth -ErrorAction Stop | "
            "Select-Object FriendlyName,Status,Present,InstanceId); "
            "[pscustomobject]@{devices=$devs} | ConvertTo-Json -Depth 4 -Compress"
        )
        data = _run_ps_json(script)
        devices: list[Any] = []
        if isinstance(data, dict):
            raw = data.get("devices")
            if isinstance(raw, list):
                devices = raw
            elif isinstance(raw, dict):
                devices = [raw]
        elif isinstance(data, list):
            devices = data
        if not devices:
            return ToolResult(text="No Bluetooth devices found.")
        lines = [f"Bluetooth devices ({len(devices)}):"]
        for dev in devices:
            if not isinstance(dev, dict):
                continue
            name = str(dev.get("FriendlyName") or dev.get("InstanceId") or "?")
            status = str(dev.get("Status") or ("Present" if dev.get("Present") else "Unknown"))
            lines.append(f"- {name} [{status}]")
        return ToolResult(text="\n".join(lines))

    def _bluetooth_set(self, enable: bool, device: str | None = None) -> ToolResult:
        enable_flag = "true" if enable else "false"
        filter_expr = ""
        if device and str(device).strip():
            safe_device = str(device).strip().replace("'", "''")
            filter_expr = f"($_.FriendlyName -like '*{safe_device}*') -and "
        script = (
            "$ErrorActionPreference='Stop'; "
            f"$dev=Get-PnpDevice -Class Bluetooth | Where-Object {{ {filter_expr}($_.FriendlyName -match 'Radio|Adapter|Bluetooth|Адаптер') }} | Select-Object -First 1; "
            "if (-not $dev) { $dev=Get-PnpDevice -Class Bluetooth | Select-Object -First 1 }; "
            "if (-not $dev) { throw 'no Bluetooth device found' }; "
            + ("Enable-PnpDevice -InstanceId $dev.InstanceId -Confirm:$false; " if enable else "Disable-PnpDevice -InstanceId $dev.InstanceId -Confirm:$false; ")
            + f"[pscustomobject]@{{device=[string]$dev.FriendlyName; enabled={enable_flag}}} | ConvertTo-Json -Compress"
        )
        data = _run_ps_json(script)
        name = str(data.get("device") or device or "Bluetooth") if isinstance(data, dict) else str(device or "Bluetooth")
        return ToolResult(text=f"Bluetooth {'enabled' if enable else 'disabled'}: {name}.")

    def _bluetooth(self, action: str, device: str | None = None) -> ToolResult:
        op = str(action or "list").strip().lower()
        if op in {"list", "status", "info"}:
            return self._bluetooth_list()
        if op in {"enable", "on"}:
            return self._bluetooth_set(True, device)
        if op in {"disable", "off"}:
            return self._bluetooth_set(False, device)
        raise ValueError(f"Unsupported bluetooth_action: {action}")

    # --- clipboard ------------------------------------------------------
    @staticmethod
    def _clipboard_get_text() -> str:
        import pyperclip

        return str(pyperclip.paste() or "")

    @staticmethod
    def _clipboard_set_text(text: str) -> None:
        import pyperclip

        pyperclip.copy(str(text))

    def _clipboard_history(self, query: str | None = None, limit: Any = 20) -> ToolResult:
        entries = self._history.search(query, limit=20 if limit is None else int(limit))
        if not entries:
            return ToolResult(text="Clipboard history is empty." if not query else f"No clipboard history matches {query!r}.")
        lines = [f"Clipboard history ({len(entries)} entries; newest first):"]
        for entry in entries:
            lines.append(f"{entry['index']}. {entry['preview']}")
        return ToolResult(text="\n".join(lines))

    def _clipboard_pick(self, index: Any = None, query: str | None = None) -> ToolResult:
        if index is None and not query:
            raise ValueError("index or query is required for clipboard_pick")
        text = self._history.pick(
            index=int(index) if index not in (None, "") else None,
            query=query,
        )
        self._clipboard_set_text(text)
        self._history.add(text)
        return ToolResult(text=f"Clipboard set from history ({len(text)} characters):\n{text}")

    # --- dispatch -------------------------------------------------------
    def run(self, action: str, **kwargs: Any) -> ToolResult:
        action = str(action).lower()
        if action == "volume":
            return self._volume(
                str(kwargs.get("volume_action") or "status"),
                kwargs.get("value"),
                kwargs.get("device"),
            )
        if action == "audio_devices":
            return self._list_audio_devices()
        if action == "brightness":
            return self._brightness(
                str(kwargs.get("brightness_action") or "get"),
                kwargs.get("value"),
                kwargs.get("step"),
            )
        if action == "bluetooth":
            return self._bluetooth(str(kwargs.get("bluetooth_action") or "list"), kwargs.get("device"))
        if action == "media":
            return self._media(str(kwargs.get("media_action") or ""))
        if action == "clipboard_get":
            text = self._clipboard_get_text()
            self._history.add(text)
            return ToolResult(text=f"Clipboard text:\n{text}")
        if action == "clipboard_set":
            text = kwargs.get("text")
            if text is None:
                raise ValueError("'text' is required for action='clipboard_set'")
            self._clipboard_set_text(str(text))
            self._history.add(str(text))
            return ToolResult(text=f"Clipboard set ({len(str(text))} characters).")
        if action == "clipboard_history":
            return self._clipboard_history(kwargs.get("query"), kwargs.get("limit"))
        if action == "clipboard_pick":
            return self._clipboard_pick(kwargs.get("index"), kwargs.get("query"))
        if action == "clipboard_clear_history":
            count = self._history.clear()
            return ToolResult(text=f"Cleared {count} clipboard history entries.")
        if action == "lock":
            if sys.platform != "win32":
                raise RuntimeError("Lock is implemented for Windows only")
            import ctypes

            ctypes.windll.user32.LockWorkStation()
            return ToolResult(text="Workstation locked.")
        raise ValueError(f"Unsupported system action: {action}")
