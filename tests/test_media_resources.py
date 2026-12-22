"""Tests for portable media tool resources (ImageMagick, FFmpeg)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import httpx
import pytest

from mydive import media_resources


def test_media_tool_status_and_install_idempotent(tmp_path: Path, monkeypatch):
    root = tmp_path / "data"
    assert media_resources.media_tool_status(root)["missing"] == ["imagemagick", "ffmpeg"]

    downloads: list[tuple[str, Path, dict]] = []

    def fake_download(url, dest, **kwargs):
        downloads.append((url, Path(dest), kwargs))
        Path(dest).parent.mkdir(parents=True, exist_ok=True)
        Path(dest).write_bytes(b"archive")
        return Path(dest)

    def fake_extract(archive, dest):
        dest = Path(dest)
        if archive.name.endswith(".7z"):
            target = dest / "ImageMagick-portable"
            target.mkdir(parents=True)
            (target / "magick.exe").write_bytes(b"MZmagick")
        else:
            target = dest / "ffmpeg-build"
            (target / "bin").mkdir(parents=True)
            (target / "bin" / "ffmpeg.exe").write_bytes(b"MZffmpeg")
            (target / "bin" / "ffprobe.exe").write_bytes(b"MZffprobe")

    monkeypatch.setattr(media_resources, "_download_file", fake_download)
    monkeypatch.setattr(media_resources, "_extract_archive", fake_extract)
    monkeypatch.setattr(
        media_resources,
        "ffmpeg_archive_info",
        lambda client=None: {"url": "https://example.test/ffmpeg.zip", "sha256": "a" * 64, "size": 7},
    )

    result = media_resources.ensure_media_tools(root)
    assert result["installed"] == ["imagemagick", "ffmpeg"]
    assert result["skipped"] == [] and result["errors"] == {}
    assert (root / "imagemagick" / "magick.exe").is_file()
    assert (root / "ffmpeg" / "bin" / "ffmpeg.exe").is_file()
    assert (root / "ffmpeg" / "bin" / "ffprobe.exe").is_file()
    assert result["status"]["missing"] == [] and result["status"]["imagemagick_ok"]
    assert result["status"]["ffmpeg_ok"]
    assert len(downloads) == 2
    assert downloads[0][0] == media_resources.IMAGEMAGICK_URL
    assert downloads[0][2]["expected_sha256"] == media_resources.IMAGEMAGICK_SHA256
    assert downloads[1][0] == "https://example.test/ffmpeg.zip"
    # Temp staging folders are cleaned up.
    assert not [p for p in root.iterdir() if p.name.startswith((".imagemagick-", ".ffmpeg-"))]

    again = media_resources.ensure_media_tools(root)
    assert again["installed"] == [] and again["skipped"] == ["imagemagick", "ffmpeg"]
    assert len(downloads) == 2


def test_ensure_media_tools_failure_is_isolated(tmp_path: Path, monkeypatch):
    root = tmp_path / "data"

    def fake_download(url, dest, **kwargs):
        if "ImageMagick" in url:
            raise RuntimeError("network blocked")
        Path(dest).parent.mkdir(parents=True, exist_ok=True)
        Path(dest).write_bytes(b"zip")
        return Path(dest)

    def fake_extract(archive, dest):
        target = Path(dest) / "ffmpeg-build"
        (target / "bin").mkdir(parents=True)
        (target / "bin" / "ffmpeg.exe").write_bytes(b"MZffmpeg")
        (target / "bin" / "ffprobe.exe").write_bytes(b"MZffprobe")

    monkeypatch.setattr(media_resources, "_download_file", fake_download)
    monkeypatch.setattr(media_resources, "_extract_archive", fake_extract)
    monkeypatch.setattr(
        media_resources,
        "ffmpeg_archive_info",
        lambda client=None: {"url": "https://example.test/ffmpeg.zip", "sha256": "", "size": 0},
    )
    result = media_resources.ensure_media_tools(root)
    assert result["installed"] == ["ffmpeg"]
    assert result["errors"] and "imagemagick" in result["errors"]
    assert "network blocked" in result["errors"]["imagemagick"]
    assert result["status"]["imagemagick_ok"] is False and result["status"]["ffmpeg_ok"] is True


def test_media_download_verifies_hash_and_size(tmp_path: Path):
    data = b"portable-media-archive"

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=data, headers={"content-length": str(len(data))})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    sha = hashlib.sha256(data).hexdigest()
    dest = tmp_path / "media.bin"
    result = media_resources._download_file(
        "https://example.test/media.bin",
        dest,
        expected_sha256=sha,
        expected_size=len(data),
        client=client,
    )
    assert result == dest and dest.read_bytes() == data

    bad = tmp_path / "bad.bin"
    with pytest.raises(RuntimeError, match="sha256 mismatch"):
        media_resources._download_file(
            "https://example.test/media.bin",
            bad,
            expected_sha256="0" * 64,
            client=client,
        )
    assert not bad.exists() and not bad.with_name("bad.bin.part").exists()

    wrong_size = tmp_path / "wrong.bin"
    with pytest.raises(RuntimeError, match="size mismatch"):
        media_resources._download_file(
            "https://example.test/media.bin",
            wrong_size,
            expected_size=len(data) + 1,
            client=client,
        )
    assert not wrong_size.exists() and not wrong_size.with_name("wrong.bin.part").exists()


def test_ffmpeg_archive_info_lookup_and_fallback():
    def handler(request: httpx.Request) -> httpx.Response:
        document = {
            "assets": [
                {"name": "other.zip", "browser_download_url": "https://example/other.zip"},
                {
                    "name": media_resources.FFMPEG_ASSET_NAME,
                    "browser_download_url": "https://example/ffmpeg.zip",
                    "digest": "sha256:" + ("b" * 64),
                    "size": 12345,
                },
            ]
        }
        return httpx.Response(200, json=document)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    info = media_resources.ffmpeg_archive_info(client)
    assert info == {
        "url": "https://example/ffmpeg.zip",
        "sha256": "b" * 64,
        "size": 12345,
    }

    def failing(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"error": "down"})

    client2 = httpx.Client(transport=httpx.MockTransport(failing))
    fallback = media_resources.ffmpeg_archive_info(client2)
    assert fallback["url"] == media_resources.FFMPEG_FALLBACK_URL
    assert fallback["sha256"] == ""


def test_7z_extraction_prefers_7zr_and_falls_back_to_tar(tmp_path: Path, monkeypatch):
    archive = tmp_path / "ImageMagick.7z"
    archive.write_bytes(b"7z")
    dest = tmp_path / "extract"
    calls: list[str] = []

    def fake_7zr_download(url, dest_path, **kwargs):
        calls.append(url)
        Path(dest_path).parent.mkdir(parents=True, exist_ok=True)
        Path(dest_path).write_bytes(b"MZ7zr")
        assert kwargs["expected_sha256"] == media_resources.SEVENZIP_SHA256
        assert kwargs["expected_size"] == media_resources.SEVENZIP_SIZE
        return Path(dest_path)

    def fake_tool(tool, arch, out):
        calls.append(f"tool:{Path(tool).name}")
        Path(out).mkdir(parents=True, exist_ok=True)
        (Path(out) / "magick.exe").write_bytes(b"MZ")

    monkeypatch.setattr(media_resources, "_download_file", fake_7zr_download)
    monkeypatch.setattr(media_resources, "_extract_7z_with_tool", fake_tool)
    media_resources._extract_archive(archive, dest)
    assert calls == [media_resources.SEVENZIP_URL, "tool:7zr.exe"]
    assert (dest / "magick.exe").is_file()

    calls.clear()

    def fail_7zr(tool, arch, out):
        raise RuntimeError("7zr failed")

    def fake_tar(arch, out):
        calls.append("tar")
        Path(out).mkdir(parents=True, exist_ok=True)
        (Path(out) / "magick.exe").write_bytes(b"MZ")

    monkeypatch.setattr(media_resources, "_download_file", fake_7zr_download)
    monkeypatch.setattr(media_resources, "_extract_7z_with_tool", fail_7zr)
    monkeypatch.setattr(media_resources, "_extract_7z_with_system_tar", fake_tar)
    dest2 = tmp_path / "extract2"
    media_resources._extract_archive(archive, dest2)
    assert calls == [media_resources.SEVENZIP_URL, "tar"] and (dest2 / "magick.exe").is_file()

    ps = (Path(__file__).resolve().parents[1] / "installer" / "install_resources.ps1").read_text(encoding="utf-8")
    assert "https://www.7-zip.org/a/7zr.exe" in ps
    assert media_resources.SEVENZIP_SHA256 in ps
    assert 'Join-Path $env:SystemRoot "System32\\tar.exe"' in ps
    assert "Expand-Archive -LiteralPath $ffArchive" in ps
