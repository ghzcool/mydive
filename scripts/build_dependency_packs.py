"""Build zipped dependency packs (playwright/vosk/onnxruntime/ctranslate2/piper_tts/pyside6/sdcpp) for resources-v1."""

from __future__ import annotations

import importlib.util
import os
import shutil
import subprocess
import sys
import tarfile
import urllib.request
import zipfile
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[1]
OUT_DIR = ROOT / "deps"
PACKAGES = ["playwright", "vosk", "onnxruntime", "ctranslate2", "piper_tts", "pyside6", "tinyasr", "sdcpp"]
TINYASR_COMMIT = "c2e03f26442ab2e4b9e14c3919a85eede2f86d84"
TINYASR_SOURCE_URL = f"https://github.com/dkaraush/tinyasr/archive/{TINYASR_COMMIT}.tar.gz"
SDCPP_FILES = (
    "sd-server.exe",
    "sd-cli.exe",
    "stable-diffusion.dll",
    "cublas64_12.dll",
    "cublasLt64_12.dll",
    "cudart64_12.dll",
)
SDCPP_OPTIONAL_FILES = ("ggml.txt", "stable-diffusion.cpp.txt")


def _display_path(path: Path) -> str:
    try:
        return str(path.relative_to(ROOT))
    except ValueError:
        return str(path)


def build_sdcpp_pack(source_dir: Path | None = None, out_dir: Path | None = None) -> Path:
    """Pack the stable-diffusion.cpp runtime at the zip root for resources-v1."""
    source = Path(source_dir) if source_dir is not None else ROOT / "sdcpp"
    out = Path(out_dir) if out_dir is not None else OUT_DIR
    missing = [name for name in SDCPP_FILES if not (source / name).is_file()]
    if missing:
        raise RuntimeError(
            f"stable-diffusion.cpp runtime incomplete in {source}: missing {', '.join(missing)} "
            "(stage sdcpp/ in the repo or set MYDIVE_SDCPP_DIR before building packs)"
        )
    out.mkdir(parents=True, exist_ok=True)
    target = out / "sdcpp.zip"
    tmp = target.with_suffix(".zip.tmp")
    if tmp.exists():
        tmp.unlink()
    names = list(SDCPP_FILES) + [name for name in SDCPP_OPTIONAL_FILES if (source / name).is_file()]
    count = 0
    raw = 0
    try:
        with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
            for name in names:
                file = source / name
                archive.write(file, name)
                count += 1
                raw += file.stat().st_size
        os.replace(tmp, target)
    finally:
        if tmp.exists():
            tmp.unlink()
    print(
        f"built {_display_path(target)}: {count} files, "
        f"{raw / (1024 * 1024):.1f} MB -> {target.stat().st_size / (1024 * 1024):.1f} MB"
    )
    return target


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
        f"built {_display_path(target)}: {count} files, "
        f"{raw / (1024 * 1024):.1f} MB -> {target.stat().st_size / (1024 * 1024):.1f} MB"
    )
    return target


def _tinyasr_build_source() -> Path:
    cache_root = ROOT / "build" / "tinyasr-build"
    source_dir = cache_root / f"tinyasr-{TINYASR_COMMIT}"
    if not source_dir.is_dir():
        cache_root.mkdir(parents=True, exist_ok=True)
        archive = cache_root / f"tinyasr-{TINYASR_COMMIT}.tar.gz"
        if not archive.is_file():
            print(f"downloading tinyasr source {TINYASR_SOURCE_URL} ...")
            request = urllib.request.Request(
                TINYASR_SOURCE_URL, headers={"User-Agent": "mydive-build/1.0"}
            )
            tmp = archive.with_suffix(".tar.gz.part")
            with urllib.request.urlopen(request, timeout=180) as response, tmp.open("wb") as fh:
                shutil.copyfileobj(response, fh)
            os.replace(tmp, archive)
        with tarfile.open(archive, "r:gz") as tar:
            tar.extractall(cache_root, filter="data")
    if not source_dir.is_dir():
        raise RuntimeError(f"tinyasr source directory was not extracted: {source_dir}")
    return source_dir


def _tinyasr_dll() -> tuple[Path, Path | None]:
    env_dll = os.environ.get("MYDIVE_TINYASR_DLL", "").strip()
    candidates: list[Path] = []
    if env_dll:
        candidates.append(Path(env_dll).expanduser())
    candidates.extend(
        [
            ROOT / "tinyasr" / "tinyasr.dll",
            ROOT / "packaging" / "tinyasr" / "tinyasr.dll",
        ]
    )
    for candidate in candidates:
        if candidate.is_file():
            license_path = candidate.parent / "LICENSE"
            if not license_path.is_file():
                license_path = candidate.parent / "LICENSE-tinyasr.txt"
            return candidate, license_path if license_path.is_file() else None
    source_dir = _tinyasr_build_source()
    cargo = shutil.which("cargo")
    if not cargo:
        raise RuntimeError(
            "tinyasr.dll is not staged and cargo/Rust was not found. Install Rust "
            "(https://rustup.rs), place a built tinyasr.dll in tinyasr/, or set MYDIVE_TINYASR_DLL."
        )
    cargo_toml = source_dir / "Cargo.toml"
    text = cargo_toml.read_text(encoding="utf-8")
    if '"cdylib"' not in text:
        updated = text.replace(
            'crate-type = ["rlib", "staticlib"]',
            'crate-type = ["rlib", "staticlib", "cdylib"]',
        )
        if updated == text:
            raise RuntimeError(f"unable to update crate-type in {cargo_toml}")
        cargo_toml.write_text(updated, encoding="utf-8")
    print("building tinyasr.dll from pinned upstream source ...")
    subprocess.run(
        [cargo, "build", "--release", "--features", "c-api"],
        cwd=source_dir,
        check=True,
    )
    dll = source_dir / "target" / "release" / "tinyasr.dll"
    if not dll.is_file():
        raise RuntimeError(f"tinyasr.dll was not produced: {dll}")
    license_path = source_dir / "LICENSE"
    return dll, license_path if license_path.is_file() else None


def build_tinyasr_pack(out_dir: Path | None = None) -> Path:
    dll, license_path = _tinyasr_dll()
    out = Path(out_dir) if out_dir is not None else OUT_DIR
    out.mkdir(parents=True, exist_ok=True)
    target = out / "tinyasr.zip"
    tmp = target.with_suffix(".zip.tmp")
    if tmp.exists():
        tmp.unlink()
    try:
        with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
            archive.write(dll, "tinyasr.dll")
            if license_path is not None and license_path.is_file():
                archive.write(license_path, "LICENSE-tinyasr.txt")
        os.replace(tmp, target)
    finally:
        if tmp.exists():
            tmp.unlink()
    print(
        f"built {_display_path(target)}: tinyasr.dll "
        f"{dll.stat().st_size / (1024 * 1024):.1f} MB -> "
        f"{target.stat().st_size / (1024 * 1024):.1f} MB"
    )
    return target


def build_pack(name: str) -> Path:
    if name == "pyside6":
        return build_pyside6_pack()
    if name == "sdcpp":
        return build_sdcpp_pack()
    if name == "tinyasr":
        return build_tinyasr_pack()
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
        f"built {_display_path(target)}: {count} files, "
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
