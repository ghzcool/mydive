"""Tests for in-app runtime wheel download / extraction / progress."""

from __future__ import annotations

import threading
import time
import zipfile
from pathlib import Path

from mydive.images import runtime_installer as ri


def test_wheel_selection_and_torch_index_parsing():
    files = [
        {
            "packagetype": "bdist_wheel",
            "filename": "demo-1.0-py3-none-any.whl",
            "url": "https://example.invalid/demo-any.whl",
            "digests": {"sha256": "aaa"},
            "size": 10,
        },
        {
            "packagetype": "bdist_wheel",
            "filename": "demo-1.0-cp312-cp312-win_amd64.whl",
            "url": "https://example.invalid/demo-win.whl",
            "digests": {"sha256": "bbb"},
            "size": 20,
        },
        {"packagetype": "sdist", "filename": "demo-1.0.tar.gz"},
    ]
    chosen = ri._select_wheel_file(files)
    assert chosen is not None
    assert chosen["filename"] == "demo-1.0-cp312-cp312-win_amd64.whl"
    assert ri._select_wheel_file([files[2]]) is None

    torch_html = (
        '<a href="https://download-r2.pytorch.org/whl/cu128/'
        'torch-2.11.0%2Bcu128-cp312-cp312-win_amd64.whl#sha256=abc123">x</a>'
    )
    found = ri._parse_torch_index(torch_html, "2.11.0+cu128")
    assert found is not None
    assert found["filename"] == "torch-2.11.0+cu128-cp312-cp312-win_amd64.whl"
    assert found["sha256"] == "abc123"
    assert found["url"].endswith(
        "torch-2.11.0%2Bcu128-cp312-cp312-win_amd64.whl"
    )
    assert ri._parse_torch_index(torch_html, "9.9.9") is None


def test_plan_runtime_packages_only_selects_missing_modules(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("MYDIVE_IMAGEGEN_SITE", str(tmp_path / "site"))
    monkeypatch.setattr(
        ri,
        "_module_available",
        lambda module: module in {"torch", "numpy", "PIL"},
    )
    selected = ri.plan_runtime_packages()
    modules = {entry[2] for entry in selected}
    assert "torch" not in modules and "numpy" not in modules and "PIL" not in modules
    assert "diffusers" in modules and "transformers" in modules and "safetensors" in modules


def _fake_entries():
    return [
        ("fake-a", "1.0", "fake_a", "pypi"),
        ("fake-b", "2.0", "fake_b", "pypi"),
    ]


def _fake_specs():
    return {
        "fake-a": {
            "name": "fake-a",
            "version": "1.0",
            "module": "fake_a",
            "filename": "fake_a-1.0-py3-none-any.whl",
            "url": "https://example.invalid/fake_a.whl",
            "sha256": "",
            "size": 120,
        },
        "fake-b": {
            "name": "fake-b",
            "version": "2.0",
            "module": "fake_b",
            "filename": "fake_b-2.0-py3-none-any.whl",
            "url": "https://example.invalid/fake_b.whl",
            "sha256": "",
            "size": 80,
        },
    }


def _fake_download(spec, cache_dir: Path, on_bytes=None, cancel_event=None, *, client=None):
    cache_dir.mkdir(parents=True, exist_ok=True)
    path = cache_dir / spec["filename"]
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(
            f"{spec['module']}/__init__.py",
            f"VALUE = {spec['name']!r}\n",
        )
    if on_bytes is not None:
        on_bytes(int(spec["size"]))
    return path


def test_install_runtime_packages_downloads_extracts_and_reports_progress(tmp_path: Path, monkeypatch):
    target = tmp_path / "imagegen-site"
    monkeypatch.setenv("MYDIVE_IMAGEGEN_SITE", str(target))
    specs = _fake_specs()
    monkeypatch.setattr(ri, "resolve_wheel_spec", lambda entry, **kwargs: specs[entry[0]])
    monkeypatch.setattr(ri, "download_wheel", _fake_download)
    events: list[dict] = []
    result = ri.install_runtime_packages(
        _fake_entries(),
        target_dir=target,
        progress=events.append,
    )
    assert result["state"] == "done"
    assert result["percent"] == 100
    assert (target / "fake_a" / "__init__.py").is_file()
    assert (target / "fake_b" / "__init__.py").is_file()
    assert "VALUE = 'fake-a'" in (target / "fake_a" / "__init__.py").read_text(encoding="utf-8")
    assert (target / ".ready").is_file()
    assert not (target / ".downloads").exists()
    stages = [event.get("stage") for event in events]
    assert "resolving" in stages
    assert "downloading" in stages
    assert "extracting" in stages
    assert stages[-1] == "done"
    assert events[-1]["percent"] == 100
    assert any(event.get("downloaded_bytes", 0) > 0 for event in events)


def test_install_runtime_packages_cancel_leaves_no_ready_marker(tmp_path: Path, monkeypatch):
    target = tmp_path / "imagegen-site"
    monkeypatch.setenv("MYDIVE_IMAGEGEN_SITE", str(target))
    specs = _fake_specs()
    monkeypatch.setattr(ri, "resolve_wheel_spec", lambda entry, **kwargs: specs[entry[0]])
    cancel_event = threading.Event()

    def cancelling_download(spec, cache_dir, on_bytes=None, cancel_event_arg=None, *, client=None, **kwargs):
        if on_bytes is not None:
            on_bytes(10)
        cancel_event.set()
        raise ri.InstallCancelled()

    monkeypatch.setattr(ri, "download_wheel", cancelling_download)
    result = ri.install_runtime_packages(
        _fake_entries(),
        target_dir=target,
        cancel_event=cancel_event,
    )
    assert result["state"] == "cancelled"
    assert result["cancelled"] is True
    assert not (target / ".ready").exists()
    assert not (target / "fake_a").exists()


def test_extract_wheel_rejects_unsafe_paths(tmp_path: Path):
    wheel = tmp_path / "bad.whl"
    with zipfile.ZipFile(wheel, "w") as archive:
        archive.writestr("../escape.txt", "x")
    try:
        ri.extract_wheel(wheel, tmp_path / "target")
    except RuntimeError as exc:
        assert "unsafe path" in str(exc)
    else:
        raise AssertionError("unsafe wheel member was extracted")


def test_install_runtime_packages_fails_if_modules_missing_after_extract(tmp_path: Path, monkeypatch):
    target = tmp_path / "imagegen-site"
    monkeypatch.setenv("MYDIVE_IMAGEGEN_SITE", str(target))
    specs = _fake_specs()
    monkeypatch.setattr(ri, "resolve_wheel_spec", lambda entry, **kwargs: specs[entry[0]])

    def empty_download(spec, cache_dir, on_bytes=None, cancel_event=None, *, client=None):
        cache_dir.mkdir(parents=True, exist_ok=True)
        path = cache_dir / spec["filename"]
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr("unrelated.txt", "x")
        return path

    monkeypatch.setattr(ri, "download_wheel", empty_download)
    monkeypatch.setattr(ri, "_module_available", lambda module: False)
    result = ri.install_runtime_packages(_fake_entries(), target_dir=target)
    assert result["state"] == "error"
    assert "still missing" in result["error"]
    assert not (target / ".ready").exists()


def test_background_install_updates_global_status(tmp_path: Path, monkeypatch):
    target = tmp_path / "imagegen-site"
    monkeypatch.setenv("MYDIVE_IMAGEGEN_SITE", str(target))
    specs = _fake_specs()
    monkeypatch.setattr(ri, "plan_runtime_packages", lambda: _fake_entries())
    monkeypatch.setattr(ri, "resolve_wheel_spec", lambda entry, **kwargs: specs[entry[0]])
    monkeypatch.setattr(ri, "download_wheel", _fake_download)
    ri._reset_runtime_install_state_for_tests()
    try:
        assert ri.start_runtime_install() is True
        deadline = time.monotonic() + 5
        status = ri.runtime_install_status()
        while status.get("state") == "running" and time.monotonic() < deadline:
            time.sleep(0.02)
            status = ri.runtime_install_status()
        assert status["state"] == "done"
        assert status["percent"] == 100
        assert status["total_packages"] == 2
        assert (target / ".ready").is_file()
        assert status["finished_at"] > 0
    finally:
        ri._reset_runtime_install_state_for_tests()
