# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for the MyDive Windows desktop application (onedir, windowed)."""

from pathlib import Path

from PyInstaller.utils.hooks import collect_all, collect_submodules

ROOT = Path(SPECPATH).parent

datas = [
    (str(ROOT / "config.example.toml"), "."),
    (str(ROOT / "chrome-extension"), "chrome-extension"),
    (str(ROOT / "docs" / "user_guide"), "docs/user_guide"),
]
binaries = []
hiddenimports = collect_submodules("mydive") + [
    # Dependencies of dependency-pack packages kept in the bundle:
    "srt",
    "requests",
    "greenlet",
    "pyee",
    "psutil",
    # Stdlib modules imported dynamically by the external optional imagegen runtime
    # (torch/diffusers/transformers) loaded from imagegen-site. PyInstaller only
    # bundles stdlib modules it can see from static analysis, so include these
    # explicitly (timeit is imported by torch._strobelight.cli_function_profiler).
    "timeit",
    "pickletools",
    "pstats",
    "cProfile",
    "filecmp",
    "doctest",
    "unittest",
    "decimal",
    "numbers",
    "fractions",
    "statistics",
    "binascii",
    "cmath",
    "mmap",
    "select",
    "array",
    "struct",
    "itertools",
    "zlib",
    "gzip",
    "bz2",
    "lzma",
    "sqlite3",
    "ctypes",
    "ctypes.util",
]

# Packages imported lazily by MyDive modules or loaded dynamically at runtime.
collect_packages = [
    "faster_whisper",
    "tokenizers",
    "huggingface_hub",
    "pycaw",
    "comtypes",
    "sounddevice",
    "_sounddevice_data",
    "pyautogui",
    "pyscreeze",
    "pytweening",
    "mouseinfo",
    "pygetwindow",
    "pyperclip",
    "mss",
    "openai",
    "tomlkit",
    "cryptography",
    "qrcode",
    "tqdm",
]
for package in collect_packages:
    try:
        pkg_datas, pkg_binaries, pkg_hidden = collect_all(package)
        datas += pkg_datas
        binaries += pkg_binaries
        hiddenimports += pkg_hidden
    except Exception as exc:  # noqa: BLE001 - optional package may be absent
        print(f"[mydive.spec] collect_all({package}) skipped: {exc}")

a = Analysis(
    [str(ROOT / "packaging" / "desktop_entry.py")],
    pathex=[str(ROOT / "src")],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    runtime_hooks=[],
    excludes=[
        "tkinter",
        "pytest",
        "_pytest",
        "matplotlib",
        # Moved to separate resources-v1 dependency packs (see scripts/build_dependency_packs.py):
        "playwright",
        "vosk",
        "onnxruntime",
        "ctranslate2",
        "piper_tts",
        # Excluded: PyAV is only needed for audio-file decoding (MyDive passes numpy arrays);
        # hf_xet is an optional Hugging Face download accelerator.
        "av",
        "hf_xet",
        # Optional local imagegen runtime (requirements-imagegen.txt): installed by the user
        # into imagegen-site, not bundled (torch CUDA alone is >2 GB and would bloat the installer).
        "torch",
        "torchvision",
        "torchaudio",
        "diffusers",
        "transformers",
        "accelerate",
        "safetensors",
        "gguf",
        "kernels",
        # Qt/PySide6 is delivered as a dependency pack in resources-v1 (keeps the installer small).
        "shiboken6",
        *collect_submodules("PySide6"),
    ],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="MyDive",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=str(ROOT / "assets" / "mydive.ico"),
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="MyDive",
)
