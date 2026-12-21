"""Compatibility helpers for optional heavy STT dependencies in the frozen build."""

from __future__ import annotations

import sys
import types


def ensure_pyav_compat() -> None:
    """Install a stub 'av' module when PyAV is not bundled.

    faster_whisper.audio imports PyAV at module load only for decoding audio files.
    MyDive always passes float32 numpy audio arrays to faster-whisper, so the stub
    keeps importing faster_whisper working without bundling the ~79 MB PyAV/FFmpeg libs.
    """
    try:
        import av  # noqa: F401
        return
    except Exception:  # noqa: BLE001 - PyAV excluded from the frozen bundle
        pass
    if "av" in sys.modules and sys.modules["av"] is not None:
        return
    class _AvUnavailable:
        """Attribute proxy that only fails when audio-file decoding is actually attempted."""

        def __init__(self, attribute: str = "av"):
            self._attribute = attribute

        def __getattr__(self, name: str) -> "_AvUnavailable":
            return _AvUnavailable(f"{self._attribute}.{name}")

        def __call__(self, *_args, **_kwargs):
            raise RuntimeError("PyAV is not bundled; only numpy audio input is supported")

    stub = types.ModuleType("av")
    stub.__spec__ = None  # type: ignore[attr-defined]
    stub.__loader__ = None  # type: ignore[attr-defined]
    stub.__package__ = "av"  # type: ignore[attr-defined]
    stub.__path__ = []  # type: ignore[attr-defined]
    stub.__file__ = ""  # type: ignore[attr-defined]

    def _stub_getattr(name: str):
        if name.startswith("__") and name.endswith("__"):
            raise AttributeError(name)
        return _AvUnavailable(name)

    stub.__getattr__ = _stub_getattr  # type: ignore[attr-defined]
    sys.modules["av"] = stub


def remove_frozen_stub_modules() -> list[str]:
    """Remove synthetic frozen-build stubs with empty ``__file__`` from ``sys.modules``.

    PyInstaller/torch initialization runs ``inspect`` against loaded modules. A
    synthetic stub (notably ``av``) with ``__file__ == ""`` and no spec/loader
    makes inspect/PyInstaller hooks fail with misleading circular-import errors.
    Remove such stubs before importing torch; PyAV is only optional for audio-file
    decoding and MyDive passes numpy audio directly.
    """
    removed: list[str] = []
    for name, module in list(sys.modules.items()):
        if module is None:
            continue
        try:
            origin = getattr(module, "__file__", None)
            spec = getattr(module, "__spec__", None)
            loader = getattr(module, "__loader__", None)
        except Exception:  # noqa: BLE001 - broken modules must not block cleanup
            continue
        if origin == "" and (spec is None or name == "av") and (loader is None or name == "av"):
            sys.modules.pop(name, None)
            removed.append(name)
    return removed
