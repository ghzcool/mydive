"""Build zipped dependency packs (playwright/vosk/onnxruntime/ctranslate2/piper_tts) for resources-v1."""

from __future__ import annotations

import importlib.util
import os
import shutil
import sys
import zipfile
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[1]
OUT_DIR = ROOT / "deps"
PACKAGES = ["playwright", "vosk", "onnxruntime", "ctranslate2", "piper_tts"]


def package_dir(name: str) -> Path:
    spec = importlib.util.find_spec(name)
    if spec is None or not spec.submodule_search_locations:
        raise RuntimeError(f"package not installed: {name}")
    return Path(list(spec.submodule_search_locations)[0]).resolve()


def _include(package: str, rel: PurePosixPath) -> bool:
    parts = rel.parts
    if not parts:
        return False
    if any(part == "__pycache__" or part.endswith((".pyc", ".pyo")) for part in parts):
        return False
    if package == "piper_tts":
        if parts[0] in {"hebrew", "lithuanian", "train", "img", "templates"}:
            return False
        if rel.as_posix() == "tashkeel/model.onnx":
            return False
        # Keep all espeak-ng-data dictionaries: espeakbridge loads/checks
        # multiple dictionaries (e.g. en_dict) during initialization/phonemization;
        # a trimmed dictionary set caused native access violations in get_phonemes().
    if package == "vosk":
        if parts[0] in {"transcriber"}:
            return False
    return True


def build_pack(name: str) -> Path:
    source = package_dir(name)
    top = source.parent
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    target = OUT_DIR / f"{name}.zip"
    tmp = target.with_suffix(".zip.tmp")
    if tmp.exists():
        tmp.unlink()
    count = 0
    raw = 0
    with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for file in sorted(source.rglob("*")):
            if not file.is_file() or file.is_symlink():
                continue
            rel = PurePosixPath(file.relative_to(source).as_posix())
            if not _include(name, rel):
                continue
            arcname = f"{name}/{rel.as_posix()}"
            archive.write(file, arcname)
            count += 1
            raw += file.stat().st_size
    os.replace(tmp, target)
    print(
        f"built {target.relative_to(ROOT)}: {count} files, "
        f"{raw / (1024 * 1024):.1f} MB -> {target.stat().st_size / (1024 * 1024):.1f} MB"
    )
    return target


def main() -> int:
    only = sys.argv[1:]
    names = only or PACKAGES
    for name in names:
        if name not in PACKAGES:
            print(f"unknown pack {name!r}; known: {', '.join(PACKAGES)}")
            return 2
        build_pack(name)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
