# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for the MyDive Windows desktop application (onedir, windowed)."""

from pathlib import Path

from PyInstaller.utils.hooks import collect_all, collect_submodules

ROOT = Path(SPECPATH).parent

datas = [
    (str(ROOT / "config.example.toml"), "."),
    (str(ROOT / "chrome-extension"), "chrome-extension"),
]
binaries = []
hiddenimports = collect_submodules("mydive")

# Packages imported lazily by MyDive modules or loaded dynamically at runtime.
collect_packages = [
    "vosk",
    "faster_whisper",
    "ctranslate2",
    "tokenizers",
    "onnxruntime",
    "huggingface_hub",
    "playwright",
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
    "piper_tts",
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
    excludes=["tkinter", "pytest", "_pytest", "matplotlib"],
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
