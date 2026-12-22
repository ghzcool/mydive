"""Direct local image viewer tool: returns image files to the model without screenshots."""

from __future__ import annotations

import io
import os
import subprocess
from pathlib import Path
from typing import Any

from ..media_resources import ensure_media_tools
from .base import ImageAttachment, Tool, ToolResult
from .imagemagick import find_magick_executable

DEFAULT_MAX_WIDTH = 1600
DEFAULT_MAX_HEIGHT = 1600
DEFAULT_JPEG_QUALITY = 85
MAX_IMAGES_PER_CALL = 8


def _int_option(value: Any, default: int, *, minimum: int = 0) -> int:
    if value is None or value == "":
        return int(default)
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"invalid integer option: {value!r}") from exc
    return max(minimum, number)


def _resize_image(image: Any, max_width: int, max_height: int) -> tuple[Any, bool]:
    from PIL import Image

    width, height = image.size
    scales: list[float] = []
    if max_width > 0 and width > max_width:
        scales.append(max_width / float(width))
    if max_height > 0 and height > max_height:
        scales.append(max_height / float(height))
    if not scales:
        return image, False
    scale = min(scales)
    new_size = (max(1, int(round(width * scale))), max(1, int(round(height * scale))))
    return image.resize(new_size, Image.Resampling.LANCZOS), True


def _encode_prepared(
    image: Any,
    *,
    format_name: str,
    original_size: tuple[int, int],
    source_mode: str,
    frames: int,
    max_width: int,
    max_height: int,
    jpeg_quality: int,
    via: str = "",
) -> dict[str, Any]:
    """Orient, flatten/keep alpha, resize and encode a prepared PIL image."""
    from PIL import Image, ImageOps

    oriented = ImageOps.exif_transpose(image)
    has_alpha = False
    rgba = None
    if oriented.mode in {"RGBA", "LA", "PA"} or (
        oriented.mode == "P" and "transparency" in oriented.info
    ):
        rgba = oriented.convert("RGBA")
        if rgba.getchannel("A").getextrema()[1] < 255:
            has_alpha = True
        oriented = rgba
    if has_alpha:
        output = oriented
        mime = "image/png"
        out_format = "PNG"
    else:
        if oriented.mode == "RGB":
            output = oriented
        else:
            output = oriented.convert("RGB")
        mime = "image/jpeg"
        out_format = "JPEG"
    output, resized = _resize_image(output, max_width, max_height)
    buffer = io.BytesIO()
    if mime == "image/png":
        output.save(buffer, format="PNG", compress_level=6)
    else:
        output.save(buffer, format="JPEG", quality=jpeg_quality, optimize=True)
    return {
        "data": buffer.getvalue(),
        "mime": mime,
        "width": output.size[0],
        "height": output.size[1],
        "original_width": original_size[0],
        "original_height": original_size[1],
        "format": format_name or "image",
        "mode": source_mode or "",
        "frames": int(frames or 1),
        "resized": resized,
        "via": via,
    }


def _load_via_pillow(
    path: Path,
    *,
    max_width: int,
    max_height: int,
    jpeg_quality: int,
) -> dict[str, Any]:
    from PIL import Image

    with Image.open(path) as image:
        format_name = str(image.format or path.suffix.lstrip(".") or "image").lower()
        frames = max(1, int(getattr(image, "n_frames", 1) or 1))
        try:
            image.seek(0)
        except Exception:  # noqa: BLE001 - single-frame images may reject seek
            pass
        original_size = (int(image.size[0]), int(image.size[1]))
        source_mode = str(image.mode or "")
        return _encode_prepared(
            image,
            format_name=format_name,
            original_size=original_size,
            source_mode=source_mode,
            frames=frames,
            max_width=max_width,
            max_height=max_height,
            jpeg_quality=jpeg_quality,
        )


def _image_magick_root_path(path: Path) -> str:
    # ImageMagick frame selector [0] reads the first frame/page of animated/multi-page files.
    return f"{path}[0]"


def _magick_convert_to_png(
    path: Path,
    *,
    root: Path,
    cfg: Any,
    max_width: int,
    max_height: int,
) -> bytes:
    from ..proc import hidden_process_kwargs

    explicit = ""
    if cfg is not None:
        explicit = str(cfg.get("tools.imagemagick.magick_path", "") or "")
    magick = find_magick_executable(root, explicit)
    install_error = ""
    if magick is None and cfg is not None:
        try:
            result = ensure_media_tools(root, tools=("imagemagick",))
            errors = result.get("errors") or {}
            if errors:
                install_error = "; ".join(f"{key}: {value}" for key, value in errors.items())
            magick = find_magick_executable(root, explicit)
        except Exception as exc:  # noqa: BLE001
            install_error = f"{type(exc).__name__}: {exc}"
    if magick is None:
        raise RuntimeError(
            "Pillow cannot decode this format and portable ImageMagick (magick.exe) is not installed"
            + (f" (auto-install failed: {install_error})" if install_error else "")
            + ". Update MyDive resources or set tools.imagemagick.magick_path."
        )
    timeout = 60.0
    if cfg is not None:
        try:
            timeout = max(5.0, float(cfg.get("tools.imagemagick.timeout_s", 60) or 60))
        except (TypeError, ValueError):
            timeout = 60.0
    command = [str(magick), _image_magick_root_path(path), "-auto-orient"]
    scales: list[str] = []
    if max_width > 0:
        scales.append(str(max_width))
    if max_height > 0:
        scales.append(str(max_height))
    if len(scales) == 2:
        geometry = f"{scales[0]}x{scales[1]}>"
    elif len(scales) == 1:
        geometry = f"{scales[0]}x>" if max_width > 0 else f"x{scales[0]}>"
    else:
        geometry = ""
    if geometry:
        command.extend(["-resize", geometry])
    command.extend(["-strip", "png:-"])
    try:
        proc = subprocess.run(
            command,
            capture_output=True,
            timeout=timeout,
            **hidden_process_kwargs(),
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"ImageMagick timed out after {timeout:g}s reading {path.name}") from exc
    if int(proc.returncode or 0) != 0:
        detail = (proc.stderr or proc.stdout or b"").decode("utf-8", "replace").strip()
        raise RuntimeError(f"ImageMagick failed to read {path.name}: {detail[:300]}")
    if not proc.stdout:
        raise RuntimeError(f"ImageMagick returned no image data for {path.name}")
    return bytes(proc.stdout)


def _load_via_imagemagick(
    path: Path,
    *,
    root: Path,
    cfg: Any,
    max_width: int,
    max_height: int,
    jpeg_quality: int,
) -> dict[str, Any]:
    from PIL import Image

    data = _magick_convert_to_png(
        path,
        root=root,
        cfg=cfg,
        max_width=max_width,
        max_height=max_height,
    )
    with Image.open(io.BytesIO(data)) as image:
        original_size = (int(image.size[0]), int(image.size[1]))
        fmt = path.suffix.lower().lstrip(".") or "image"
        source_mode = str(image.mode or "")
        return _encode_prepared(
            image,
            format_name=fmt,
            original_size=original_size,
            source_mode=source_mode,
            frames=1,
            max_width=0,
            max_height=0,
            jpeg_quality=jpeg_quality,
            via="ImageMagick",
        )


class ViewImageTool(Tool):
    name = "view_image"
    description = (
        "View local image file(s) directly as images for you to see in one action — no screenshot, "
        "overlay block or opening an app. Use this whenever you need to inspect an image file. "
        "Supports any image format: common formats via Pillow (PNG/JPEG/WebP/GIF/BMP/TIFF/ICO/...) "
        "and other formats (SVG/HEIC/PSD/RAW/...) via the portable ImageMagick fallback (auto-installed "
        "if missing). Pass `path` for one file or `paths` for up to 8 files; paths may be absolute or "
        "relative to the MyDive root. Images are EXIF-oriented and resized to fit max_width x max_height "
        "(default 1600x1600; 0 = no limit on that side). Animated/multi-page files return the first frame; "
        "brief metadata (format, original dimensions, frames, attached format/dimensions) is included."
    )
    parameters = {
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": "Image file path (absolute or relative to the MyDive root).",
            },
            "paths": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Optional list of image file paths to view in one call (up to 8).",
            },
            "max_width": {
                "type": "integer",
                "description": "Maximum returned image width in pixels (default tools.view_image.max_width or 1600; 0 = no width limit).",
            },
            "max_height": {
                "type": "integer",
                "description": "Maximum returned image height in pixels (default tools.view_image.max_height or 1600; 0 = no height limit).",
            },
        },
        "required": [],
    }

    def __init__(self, options: dict[str, Any] | None = None):
        super().__init__(options)
        self._options = dict(options or {})
        self._cfg = self._options.get("_cfg")
        cfg_root = getattr(self._cfg, "root", ".") if self._cfg is not None else "."
        self._root = Path(str(self._options.get("_root", cfg_root))).expanduser()

    def _configured(self, key: str, fallback: Any) -> Any:
        if key in self._options and self._options.get(key) not in (None, ""):
            return self._options.get(key)
        if self._cfg is not None:
            value = self._cfg.get(f"tools.view_image.{key}", None)
            if value not in (None, ""):
                return value
        return fallback

    def _resolve(self, value: Any) -> Path:
        raw = str(value or "").strip().strip('"')
        if not raw:
            raise ValueError("path must not be empty")
        expanded = os.path.expandvars(os.path.expanduser(raw))
        path = Path(expanded)
        if not path.is_absolute():
            path = self._root / path
        try:
            path = path.resolve()
        except OSError:
            pass
        if not path.exists():
            raise FileNotFoundError(f"image file not found: {path}")
        if not path.is_file():
            raise ValueError(f"not a file: {path}")
        return path

    def _view_one(
        self,
        value: Any,
        *,
        max_width: int,
        max_height: int,
        jpeg_quality: int,
    ) -> tuple[ImageAttachment, str]:
        path = self._resolve(value)
        file_size = path.stat().st_size
        pillow_error = ""
        info: dict[str, Any]
        try:
            info = _load_via_pillow(
                path,
                max_width=max_width,
                max_height=max_height,
                jpeg_quality=jpeg_quality,
            )
        except Exception as exc:  # noqa: BLE001 - unsupported format falls back to ImageMagick
            pillow_error = f"{type(exc).__name__}: {exc}"
            try:
                info = _load_via_imagemagick(
                    path,
                    root=self._root,
                    cfg=self._cfg,
                    max_width=max_width,
                    max_height=max_height,
                    jpeg_quality=jpeg_quality,
                )
            except Exception as im_exc:  # noqa: BLE001
                raise RuntimeError(
                    f"cannot read image {path.name}: {pillow_error}; ImageMagick fallback: "
                    f"{type(im_exc).__name__}: {im_exc}"
                ) from im_exc
        attachment = ImageAttachment(
            data=info["data"],
            mime=info["mime"],
            label=path.name,
        )
        via = f" via {info['via']}" if info.get("via") else ""
        resized = " resized" if info.get("resized") else ""
        frames = int(info.get("frames") or 1)
        frames_text = f", frames={frames} (first shown)" if frames > 1 else ""
        mode = info.get("mode") or "?"
        line = (
            f"Viewed {path}: {info.get('format', 'image')} {info.get('original_width', 0)}x"
            f"{info.get('original_height', 0)} mode={mode}{frames_text}, {file_size} bytes{via} -> "
            f"attached {info['mime']} {info['width']}x{info['height']}{resized}."
        )
        if pillow_error and info.get("via"):
            line += " (Pillow decode unavailable; used ImageMagick fallback.)"
        return attachment, line

    def run(
        self,
        path: str | None = None,
        paths: list[str] | None = None,
        max_width: int | None = None,
        max_height: int | None = None,
    ) -> ToolResult:
        values: list[Any] = []
        if path is not None:
            values.append(path)
        if paths is not None:
            if not isinstance(paths, (list, tuple)):
                raise ValueError("paths must be a list of file paths")
            values.extend(paths)
        if not values:
            raise ValueError("provide path or paths")
        if len(values) > MAX_IMAGES_PER_CALL:
            raise ValueError(f"at most {MAX_IMAGES_PER_CALL} images can be viewed in one call")
        width_limit = _int_option(
            max_width,
            _int_option(self._configured("max_width", DEFAULT_MAX_WIDTH), DEFAULT_MAX_WIDTH),
        )
        height_limit = _int_option(
            max_height,
            _int_option(self._configured("max_height", DEFAULT_MAX_HEIGHT), DEFAULT_MAX_HEIGHT),
        )
        quality = max(
            1,
            min(
                100,
                _int_option(
                    self._configured("jpeg_quality", DEFAULT_JPEG_QUALITY),
                    DEFAULT_JPEG_QUALITY,
                    minimum=1,
                ),
            ),
        )
        attachments: list[ImageAttachment] = []
        lines: list[str] = []
        errors = 0
        for value in values:
            try:
                attachment, line = self._view_one(
                    value,
                    max_width=width_limit,
                    max_height=height_limit,
                    jpeg_quality=quality,
                )
            except Exception as exc:  # noqa: BLE001 - report per-file failures
                errors += 1
                lines.append(f"Error viewing {value}: {type(exc).__name__}: {exc}")
                continue
            attachments.append(attachment)
            lines.append(line)
        if not attachments and not errors:
            errors = 1
            lines.append("Error: no images were read")
        return ToolResult(
            text="\n".join(lines),
            images=attachments,
            is_error=bool(errors and not attachments),
        )
