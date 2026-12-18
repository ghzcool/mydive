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
PACKAGES = ["playwright", "vosk", "onnxruntime", "ctranslate2", "piper_tts", "pyside6"]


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


def _include_pyside(rel: PurePosixPath) -> bool:
    parts = rel.parts
    if not parts:
        return False
    if any(part == "__pycache__" or part.endswith((".pyc", ".pyo", ".pyi")) for part in parts):
        return False
    if parts[0] in {"qml", "include", "typesystems", "metatypes", "doc", "scripts", "support", "lib", "QtAsyncio"}:
        return False
    if parts[0] == "translations":
        if len(parts) > 1 and parts[1] == "qtwebengine_locales":
            return True
        name = parts[-1].lower()
        return any(tag in name for tag in ("_ru", "_en"))
    if parts[0] == "resources":
        name = parts[-1].lower()
        return not (".debug." in name or "devtools_resources.pak" in name)
    if len(parts) == 1:
        low = parts[0].lower()
        if low in {
            "assistant.exe", "designer.exe", "linguist.exe", "qmlls.exe", "qmlformat.exe",
            "qmlcachegen.exe", "qmlprofiler.exe", "qmlscene.exe", "pyside6-rcc.exe",
            "pyside6-uic.exe", "pyside6-designer.exe", "pyside6-genpyi.exe",
            "pyside6-lupdate.exe", "pyside6-lrelease.exe", "shiboken6.exe",
        }:
            return False
        # Drop clearly unused Qt module binaries/pyds; keep WebEngine/Quick/Qml/
        # Multimedia and their dependencies for the desktop app.
        skip_prefixes = (
            "qt6quick3d", "qt63d", "qt6graphs", "qt6charts", "qt6datavisualization",
            "qt6designer", "qt6webview", "qt6texttospeech", "qt6sql", "qt6test",
            "qt6sensors", "qt6bluetooth", "qt6nfc", "qt6serialport", "qt6help",
            "qt6pdf", "qt6websockets", "qt6labs", "qt6shadertools", "qt6opengl.pyd",
            "qtquick3d", "qtgraphs", "qtcharts", "qt3d", "qtdatavisualization",
            "qtdesigner", "qtwebview", "qttexttospeech", "qtsql", "qttest",
            "qtsensors", "qtbluetooth", "qtnfc", "qtserialport", "qthelp",
            "qtpdf", "qtwebsockets", "qtquickcontrols2", "qtquickdialogs2",
            "qtquicktemplates2", "qtquicklayouts",
        )
        if any(low.startswith(prefix) for prefix in skip_prefixes):
            return False
    return True


def build_pyside6_pack() -> Path:
    pyside = package_dir("PySide6")
    shiboken = package_dir("shiboken6")
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    target = OUT_DIR / "pyside6.zip"
    tmp = target.with_suffix(".zip.tmp")
    if tmp.exists():
        tmp.unlink()
    count = 0
    raw = 0
    with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for package_name, source in (("PySide6", pyside), ("shiboken6", shiboken)):
            for file in sorted(source.rglob("*")):
                if not file.is_file() or file.is_symlink():
                    continue
                rel = PurePosixPath(file.relative_to(source).as_posix())
                if package_name == "PySide6":
                    if not _include_pyside(rel):
                        continue
                else:
                    if any(part == "__pycache__" or part.endswith((".pyc", ".pyo", ".pyi")) for part in rel.parts):
                        continue
                    if rel.parts and rel.parts[0] in {"include", "lib"}:
                        continue
                archive.write(file, f"{package_name}/{rel.as_posix()}")
                count += 1
                raw += file.stat().st_size
    os.replace(tmp, target)
    print(
        f"built {target.relative_to(ROOT)}: {count} files, "
        f"{raw / (1024 * 1024):.1f} MB -> {target.stat().st_size / (1024 * 1024):.1f} MB"
    )
    return target


def build_pack(name: str) -> Path:
    if name == "pyside6":
        return build_pyside6_pack()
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
