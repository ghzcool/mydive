"""ImageMagick agent tool backed by the portable ImageMagick downloaded during setup."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import Any, Callable

from ..media_resources import ensure_media_tools
from .base import Tool, ToolResult

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

_GRAVITY = {
    "northwest": "NorthWest",
    "nw": "NorthWest",
    "north": "North",
    "n": "North",
    "northeast": "NorthEast",
    "ne": "NorthEast",
    "west": "West",
    "w": "West",
    "center": "Center",
    "centre": "Center",
    "c": "Center",
    "east": "East",
    "e": "East",
    "southwest": "SouthWest",
    "sw": "SouthWest",
    "south": "South",
    "s": "South",
    "southeast": "SouthEast",
    "se": "SouthEast",
}


def find_magick_executable(
    root: str | Path | None = None,
    explicit: str | Path | None = None,
) -> Path | None:
    """Find portable ImageMagick (magick.exe) in explicit path, app data or dev repo."""
    root_path = Path(root).expanduser() if root is not None else None
    raw = str(explicit or "").strip().strip('"')
    if raw:
        candidate = Path(raw).expanduser()
        if not candidate.is_absolute() and root_path is not None:
            candidate = root_path / candidate
        if candidate.is_dir():
            candidate = candidate / "magick.exe"
        if candidate.is_file():
            return candidate
    candidates: list[Path] = []
    if root_path is not None:
        candidates.extend(
            [
                root_path / "imagemagick" / "magick.exe",
                root_path / "tools" / "imagemagick" / "magick.exe",
                root_path / "imagemagick.exe",
            ]
        )
        try:
            candidates.extend(sorted((root_path / "imagemagick").glob("*/magick.exe")))
        except OSError:
            pass
    repo_root = Path(__file__).resolve().parents[3]
    candidates.extend(
        [
            repo_root / "imagemagick" / "magick.exe",
            repo_root / "tools" / "imagemagick" / "magick.exe",
        ]
    )
    seen: set[str] = set()
    for candidate in candidates:
        key = str(candidate)
        if key in seen:
            continue
        seen.add(key)
        if candidate.is_file():
            return candidate
    found = shutil.which("magick.exe") or shutil.which("magick")
    return Path(found) if found else None


def _gravity(value: Any) -> str:
    text = str(value or "northwest").strip().lower()
    return _GRAVITY.get(text, str(value).strip() or "NorthWest")


class ImageMagickTool(Tool):
    name = "imagemagick"
    description = (
        "Manipulate images with the portable ImageMagick (magick.exe) that MyDive's installer downloads "
        "directly from the official ImageMagick release into the app data folder (no system installation "
        "required). Use it for image editing beyond generation: inspect metadata, convert formats, resize, "
        "crop, rotate, flip/mirror, add text/annotations, composite/overlay images, create montages/collages, "
        "or run arbitrary ImageMagick arguments. Paths may be absolute or relative to the MyDive root; output "
        "parent folders are created automatically. Actions: info (identify input_path/input_paths), convert "
        "(input_path -> output_path with optional format/geometry/width/height/quality/strip/background), "
        "resize (geometry or width/height, e.g. '800x600', '800x600!', '50%', '800x700>'), crop (width/height "
        "or geometry WxH+X+Y; x/y default 0, always +repage), rotate (angle degrees, optional background), "
        "flip (axis horizontal/vertical/both), annotate (text on image with x/y, gravity, font, font_size, "
        "color, background), composite (base input_path + overlay_path at x/y/gravity, optional geometry to "
        "resize overlay), montage (input_paths, tile like '3x2', geometry like '200x200+4+4', background), "
        "run (raw ImageMagick arguments in args; no shell is used), version. Prefer structured actions unless "
        "you need something custom via action='run'."
    )
    parameters = {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": [
                    "info",
                    "convert",
                    "resize",
                    "crop",
                    "rotate",
                    "flip",
                    "annotate",
                    "composite",
                    "montage",
                    "run",
                    "version",
                ],
                "description": "ImageMagick operation (default 'run' with args).",
            },
            "args": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Raw arguments for action='run' (passed directly to magick.exe, no shell).",
            },
            "input_path": {"type": "string", "description": "Input image path (base image for composite)."},
            "input_paths": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Multiple input images (montage; also accepted by info).",
            },
            "output_path": {"type": "string", "description": "Output image path (created; parent dirs auto-created)."},
            "overlay_path": {"type": "string", "description": "Overlay image for action='composite'."},
            "width": {"type": "integer", "description": "Target width in pixels (resize/crop)."},
            "height": {"type": "integer", "description": "Target height in pixels (resize/crop)."},
            "geometry": {
                "type": "string",
                "description": "ImageMagick geometry, e.g. '800x600', '800x600!', '50%', '800x700>', or crop 'WxH+X+Y'.",
            },
            "x": {"type": "integer", "description": "X offset/position in pixels (crop/annotate/composite)."},
            "y": {"type": "integer", "description": "Y offset/position in pixels (crop/annotate/composite)."},
            "angle": {"type": "number", "description": "Rotation angle in degrees (clockwise positive)."},
            "axis": {
                "type": "string",
                "enum": ["horizontal", "vertical", "both"],
                "description": "Flip axis: horizontal mirrors left-right (-flop), vertical flips top-bottom (-flip).",
            },
            "text": {"type": "string", "description": "Text for action='annotate'."},
            "font": {"type": "string", "description": "Font family or path for annotate."},
            "font_size": {"type": "integer", "description": "Font size in points for annotate (default 24)."},
            "color": {"type": "string", "description": "Text fill color for annotate (default '#FFFFFF')."},
            "background": {
                "type": "string",
                "description": "Background color (rotate/convert/composite/montage) e.g. '#11161f' or 'none'.",
            },
            "gravity": {
                "type": "string",
                "description": "Anchor: northwest/north/northeast/west/center/east/southwest/south/southeast.",
            },
            "tile": {"type": "string", "description": "Montage tile layout, e.g. '3x2' or '3x'."},
            "format": {"type": "string", "description": "Output format/extension for convert/montage, e.g. png, jpg, webp."},
            "quality": {"type": "integer", "description": "Output quality 1–100."},
            "strip": {"type": "boolean", "description": "Strip image metadata (-strip)."},
        },
        "required": ["action"],
    }

    def __init__(self, options: dict[str, Any] | None = None):
        super().__init__(options)
        self.options = dict(options or {})
        self._cfg = self.options.get("_cfg")
        self._root = Path(str(self.options.get("_root", getattr(self._cfg, "root", ".")))).expanduser()
        self._explicit = str(self.options.get("_magick_path", "") or "")
        if not self._explicit and self._cfg is not None:
            self._explicit = str(self._cfg.get("tools.imagemagick.magick_path", "") or "")
        self._runner: Callable[[list[str], float], Any] | None = self.options.get("_runner")
        timeout = self.options.get("timeout_s")
        if timeout is None and self._cfg is not None:
            timeout = self._cfg.get("tools.imagemagick.timeout_s", 60)
        self.timeout_s = float(timeout or 60)
        self._magick: Path | None = None

    def _magick_exe(self) -> Path:
        if self._magick is not None and self._magick.is_file():
            return self._magick
        found = find_magick_executable(self._root, self._explicit)
        if found is None and self._cfg is not None:
            install_error = ""
            try:
                result = ensure_media_tools(self._root, tools=("imagemagick",))
                errors = result.get("errors") or {}
                if errors:
                    install_error = "; ".join(f"{k}: {v}" for k, v in errors.items())
                found = find_magick_executable(self._root, self._explicit)
            except Exception as exc:  # noqa: BLE001
                install_error = f"{type(exc).__name__}: {exc}"
            if found is None:
                raise RuntimeError(
                    "Portable ImageMagick (magick.exe) is not installed and automatic download failed"
                    + (f": {install_error}" if install_error else "")
                    + ". Check the network connection or set tools.imagemagick.magick_path to magick.exe."
                )
        if found is None:
            raise RuntimeError(
                "Portable ImageMagick (magick.exe) is not installed. The MyDive installer downloads it "
                "from the official ImageMagick release during setup; reinstall resources or set "
                "tools.imagemagick.magick_path to magick.exe."
            )
        self._magick = found
        return found

    def _resolve(self, value: Any, *, label: str, must_exist: bool = False, make_parent: bool = False) -> Path:
        text = str(value or "").strip().strip('"')
        if not text:
            raise ValueError(f"{label} is required")
        path = Path(text).expanduser()
        if not path.is_absolute():
            path = self._root / path
        try:
            path = path.resolve()
        except OSError:
            pass
        if must_exist and not path.is_file():
            raise ValueError(f"{label} file not found: {path}")
        if make_parent:
            path.parent.mkdir(parents=True, exist_ok=True)
        return path

    @staticmethod
    def _format_path(path: Path, fmt: Any) -> Path:
        text = str(fmt or "").strip().lower().lstrip(".")
        if not text:
            return path
        if text == "jpeg":
            text = "jpg"
        current = path.suffix.lower().lstrip(".")
        if current == text or (text == "jpg" and current in {"jpg", "jpeg"}):
            return path
        return path.with_suffix("." + text)

    def _geometry(self, kwargs: dict[str, Any], *, required: bool = True) -> str:
        geometry = str(kwargs.get("geometry", "") or "").strip()
        if geometry:
            return geometry
        width = kwargs.get("width")
        height = kwargs.get("height")
        if width in (None, "") and height in (None, ""):
            if required:
                raise ValueError("geometry or width/height is required")
            return ""
        w = "" if width in (None, "") else str(int(width))
        h = "" if height in (None, "") else str(int(height))
        return f"{w}x{h}"

    @staticmethod
    def _quality(kwargs: dict[str, Any]) -> int | None:
        value = kwargs.get("quality")
        if value in (None, ""):
            return None
        try:
            number = int(value)
        except (TypeError, ValueError) as exc:
            raise ValueError("quality must be an integer 1-100") from exc
        if not 1 <= number <= 100:
            raise ValueError("quality must be between 1 and 100")
        return number

    def _run_command(self, cmd: list[str]) -> Any:
        if callable(self._runner):
            return self._runner(cmd, self.timeout_s)
        try:
            return subprocess.run(
                cmd,
                cwd=str(self._root) if self._root.is_dir() else None,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=self.timeout_s,
                creationflags=_CREATE_NO_WINDOW,
            )
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError(f"ImageMagick timed out after {self.timeout_s:.0f}s") from exc
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError(f"Failed to run ImageMagick: {type(exc).__name__}: {exc}") from exc

    @staticmethod
    def _result_error(result: Any) -> ToolResult | None:
        code = int(getattr(result, "returncode", 0) or 0)
        if code == 0:
            return None
        stdout = str(getattr(result, "stdout", "") or "").strip()
        stderr = str(getattr(result, "stderr", "") or "").strip()
        detail = stderr or stdout or f"exit code {code}"
        return ToolResult(text=f"ImageMagick failed (exit {code}): {detail[:2000]}", is_error=True)

    def _build_command(self, action: str, kwargs: dict[str, Any]) -> tuple[list[str], Path | None, bool]:
        """Return (command, output_path_or_None, expect_output)."""
        magick = str(self._magick_exe())
        if action in {"info", "identify"}:
            paths: list[Path] = []
            if kwargs.get("input_path"):
                paths.append(self._resolve(kwargs["input_path"], label="input_path", must_exist=True))
            raw_inputs = kwargs.get("input_paths")
            if isinstance(raw_inputs, list):
                for item in raw_inputs:
                    paths.append(self._resolve(item, label="input_paths", must_exist=True))
            if not paths:
                raise ValueError("input_path or input_paths is required for info")
            fmt = "%f: %m %wx%h %[colorspace] %z-bit\\n"
            return [magick, "identify", "-format", fmt, *[str(p) for p in paths]], None, False
        if action in {"version", "-version"}:
            return [magick, "-version"], None, False
        if action in {"run", "raw"}:
            raw_args = kwargs.get("args")
            if raw_args is None:
                raw_args = kwargs.get("arguments")
            if isinstance(raw_args, str):
                raise ValueError("args must be a list of strings for action='run'")
            if not isinstance(raw_args, list) or not raw_args:
                raise ValueError("args (non-empty list of strings) is required for action='run'")
            return [magick, *[str(a) for a in raw_args]], None, False

        if action in {"convert", "format"}:
            inp = self._resolve(kwargs.get("input_path"), label="input_path", must_exist=True)
            out = self._resolve(kwargs.get("output_path"), label="output_path", make_parent=True)
            out = self._format_path(out, kwargs.get("format"))
            cmd = [magick, str(inp)]
            geometry = self._geometry(kwargs, required=False)
            if geometry:
                cmd += ["-resize", geometry]
            background = str(kwargs.get("background", "") or "").strip()
            if background:
                cmd += ["-background", background, "-alpha", "remove", "-alpha", "off"]
            quality = self._quality(kwargs)
            if quality is not None:
                cmd += ["-quality", str(quality)]
            if kwargs.get("strip"):
                cmd.append("-strip")
            cmd.append(str(out))
            return cmd, out, True

        if action in {"resize", "scale"}:
            inp = self._resolve(kwargs.get("input_path"), label="input_path", must_exist=True)
            out = self._resolve(kwargs.get("output_path"), label="output_path", make_parent=True)
            out = self._format_path(out, kwargs.get("format"))
            geometry = self._geometry(kwargs, required=True)
            cmd = [magick, str(inp), "-resize", geometry]
            quality = self._quality(kwargs)
            if quality is not None:
                cmd += ["-quality", str(quality)]
            if kwargs.get("strip"):
                cmd.append("-strip")
            cmd.append(str(out))
            return cmd, out, True

        if action == "crop":
            inp = self._resolve(kwargs.get("input_path"), label="input_path", must_exist=True)
            out = self._resolve(kwargs.get("output_path"), label="output_path", make_parent=True)
            out = self._format_path(out, kwargs.get("format"))
            geometry = str(kwargs.get("geometry", "") or "").strip()
            if not geometry:
                width = kwargs.get("width")
                height = kwargs.get("height")
                if width in (None, "") or height in (None, ""):
                    raise ValueError("width and height (or geometry) are required for crop")
                x = int(kwargs.get("x", 0) or 0)
                y = int(kwargs.get("y", 0) or 0)
                geometry = f"{int(width)}x{int(height)}+{x}+{y}"
            cmd = [magick, str(inp), "-crop", geometry, "+repage"]
            quality = self._quality(kwargs)
            if quality is not None:
                cmd += ["-quality", str(quality)]
            if kwargs.get("strip"):
                cmd.append("-strip")
            cmd.append(str(out))
            return cmd, out, True

        if action == "rotate":
            inp = self._resolve(kwargs.get("input_path"), label="input_path", must_exist=True)
            out = self._resolve(kwargs.get("output_path"), label="output_path", make_parent=True)
            out = self._format_path(out, kwargs.get("format"))
            if kwargs.get("angle") in (None, ""):
                raise ValueError("angle is required for rotate")
            angle = float(kwargs["angle"])
            cmd = [magick, str(inp)]
            background = str(kwargs.get("background", "") or "").strip()
            if background:
                cmd += ["-background", background]
            cmd += ["-rotate", str(angle), "+repage"]
            quality = self._quality(kwargs)
            if quality is not None:
                cmd += ["-quality", str(quality)]
            if kwargs.get("strip"):
                cmd.append("-strip")
            cmd.append(str(out))
            return cmd, out, True

        if action == "flip":
            inp = self._resolve(kwargs.get("input_path"), label="input_path", must_exist=True)
            out = self._resolve(kwargs.get("output_path"), label="output_path", make_parent=True)
            out = self._format_path(out, kwargs.get("format"))
            axis = str(kwargs.get("axis", "horizontal") or "horizontal").strip().lower()
            cmd = [magick, str(inp)]
            if axis in {"horizontal", "h", "x"}:
                cmd.append("-flop")
            elif axis in {"vertical", "v", "y"}:
                cmd.append("-flip")
            elif axis in {"both", "hv", "vh"}:
                cmd += ["-flip", "-flop"]
            else:
                raise ValueError("axis must be horizontal, vertical or both")
            quality = self._quality(kwargs)
            if quality is not None:
                cmd += ["-quality", str(quality)]
            if kwargs.get("strip"):
                cmd.append("-strip")
            cmd.append(str(out))
            return cmd, out, True

        if action in {"annotate", "text"}:
            inp = self._resolve(kwargs.get("input_path"), label="input_path", must_exist=True)
            out = self._resolve(kwargs.get("output_path"), label="output_path", make_parent=True)
            out = self._format_path(out, kwargs.get("format"))
            text = str(kwargs.get("text", "") or "")
            if not text:
                raise ValueError("text is required for annotate")
            x = int(kwargs.get("x", 10) if kwargs.get("x") not in (None, "") else 10)
            y = int(kwargs.get("y", 10) if kwargs.get("y") not in (None, "") else 10)
            font_size = int(kwargs.get("font_size", 24) or 24)
            color = str(kwargs.get("color", "#FFFFFF") or "#FFFFFF")
            cmd = [magick, str(inp), "-gravity", _gravity(kwargs.get("gravity"))]
            font = str(kwargs.get("font", "") or "").strip()
            if font:
                cmd += ["-font", font]
            cmd += ["-pointsize", str(font_size), "-fill", color]
            background = str(kwargs.get("background", "") or "").strip()
            if background:
                cmd += ["-undercolor", background]
            cmd += ["-annotate", f"+{x}+{y}", text]
            quality = self._quality(kwargs)
            if quality is not None:
                cmd += ["-quality", str(quality)]
            if kwargs.get("strip"):
                cmd.append("-strip")
            cmd.append(str(out))
            return cmd, out, True

        if action == "composite":
            base = self._resolve(kwargs.get("input_path"), label="input_path", must_exist=True)
            overlay = self._resolve(kwargs.get("overlay_path"), label="overlay_path", must_exist=True)
            out = self._resolve(kwargs.get("output_path"), label="output_path", make_parent=True)
            out = self._format_path(out, kwargs.get("format"))
            x = int(kwargs.get("x", 0) if kwargs.get("x") not in (None, "") else 0)
            y = int(kwargs.get("y", 0) if kwargs.get("y") not in (None, "") else 0)
            cmd = [magick, str(base)]
            geometry = str(kwargs.get("geometry", "") or "").strip()
            if geometry:
                cmd += ["(", str(overlay), "-resize", geometry, ")"]
            else:
                cmd.append(str(overlay))
            cmd += [
                "-gravity",
                _gravity(kwargs.get("gravity", "northwest")),
                "-geometry",
                f"+{x}+{y}",
                "-composite",
            ]
            quality = self._quality(kwargs)
            if quality is not None:
                cmd += ["-quality", str(quality)]
            if kwargs.get("strip"):
                cmd.append("-strip")
            cmd.append(str(out))
            return cmd, out, True

        if action == "montage":
            raw_inputs = kwargs.get("input_paths")
            inputs: list[Path] = []
            if isinstance(raw_inputs, list):
                for item in raw_inputs:
                    inputs.append(self._resolve(item, label="input_paths", must_exist=True))
            elif kwargs.get("input_path"):
                inputs.append(self._resolve(kwargs["input_path"], label="input_path", must_exist=True))
            if not inputs:
                raise ValueError("input_paths is required for montage")
            out = self._resolve(kwargs.get("output_path"), label="output_path", make_parent=True)
            out = self._format_path(out, kwargs.get("format"))
            cmd = [magick, "montage", *[str(p) for p in inputs]]
            tile = str(kwargs.get("tile", "") or "").strip()
            if tile:
                cmd += ["-tile", tile]
            geometry = str(kwargs.get("geometry", "") or "").strip()
            if geometry:
                cmd += ["-geometry", geometry]
            background = str(kwargs.get("background", "") or "").strip()
            if background:
                cmd += ["-background", background]
            quality = self._quality(kwargs)
            if quality is not None:
                cmd += ["-quality", str(quality)]
            if kwargs.get("strip"):
                cmd.append("-strip")
            cmd.append(str(out))
            return cmd, out, True

        raise ValueError(f"Unsupported imagemagick action: {action}")

    def run(self, action: str = "run", **kwargs: Any) -> ToolResult:
        op = str(action or "run").strip().lower()
        if op in {"identify", "metadata"}:
            op = "info"
        elif op in {"scale"}:
            op = "resize"
        elif op in {"format"}:
            op = "convert"
        elif op in {"text"}:
            op = "annotate"
        elif op in {"raw", "command"}:
            op = "run"
        cmd, output_path, expect_output = self._build_command(op, kwargs)
        result = self._run_command(cmd)
        error = self._result_error(result)
        if error is not None:
            return error
        stdout = str(getattr(result, "stdout", "") or "").strip()
        stderr = str(getattr(result, "stderr", "") or "").strip()
        if expect_output:
            if output_path is not None and not output_path.is_file():
                return ToolResult(
                    text=(
                        f"ImageMagick reported success but did not create the output file: {output_path}"
                        + (f"\n{stderr}" if stderr else "")
                    ),
                    is_error=True,
                )
            lines = [f"ImageMagick {op} completed.", f"Saved: {output_path}"]
            if stdout:
                lines.append(stdout[:2000])
            return ToolResult(text="\n".join(lines))
        text = stdout or stderr or f"ImageMagick {op} completed."
        return ToolResult(text=text[:8000])
