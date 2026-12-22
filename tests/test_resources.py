from pathlib import Path

import httpx

from mydive.resources import (
    asset_name_for_path,
    build_manifest,
    plan_resource_updates,
    resource_status,
    sync_resources,
)


def _client_for(files: dict[str, bytes]):
    def handler(request: httpx.Request) -> httpx.Response:
        name = request.url.path.rsplit("/", 1)[-1]
        if name not in files:
            return httpx.Response(404)
        return httpx.Response(200, content=files[name])

    return httpx.Client(transport=httpx.MockTransport(handler))


def test_local_resource_paths_includes_dependency_packs(tmp_path: Path):
    from mydive.resources import local_resource_paths

    (tmp_path / "deps").mkdir()
    (tmp_path / "deps" / "sdcpp.zip").write_bytes(b"zip")
    assert local_resource_paths(tmp_path) == ["deps/sdcpp.zip"]


def test_resources_manifest_plan_and_incremental_sync(tmp_path: Path):
    src = tmp_path / "source"
    (src / "models" / "piper").mkdir(parents=True)
    (src / "models" / "piper" / "voice.onnx").write_bytes(b"voice-v1")
    (src / "models" / "vosk").mkdir(parents=True)
    (src / "models" / "vosk" / "conf").write_bytes(b"conf-v1")
    manifest = build_manifest(src, "1.0.0", "https://example.test/resources/", [
        "models/piper/voice.onnx",
        "models/vosk/conf",
    ])
    assert manifest["version"] == "1.0.0" and len(manifest["files"]) == 2
    assert asset_name_for_path("models/vosk/conf") == "models__vosk__conf"

    server_files = {
        "models__piper__voice.onnx": b"voice-v1",
        "models__vosk__conf": b"conf-v1",
    }
    dest = tmp_path / "data"
    status = resource_status(manifest, dest)
    assert status["update_count"] == 2 and status["missing_files"] == 2
    assert len(plan_resource_updates(manifest, dest)) == 2
    client = _client_for(server_files)
    result = sync_resources(manifest, dest, client=client)
    assert result["downloaded_files"] == 2 and result["downloaded_bytes"] == 15
    assert (dest / "models/piper/voice.onnx").read_bytes() == b"voice-v1"
    assert resource_status(manifest, dest)["update_count"] == 0

    # Second run downloads nothing.
    result2 = sync_resources(manifest, dest, client=client)
    assert result2["downloaded_files"] == 0

    # Incremental change: only the changed voice file is downloaded.
    (src / "models" / "piper" / "voice.onnx").write_bytes(b"voice-v2-changed")
    manifest2 = build_manifest(src, "1.0.1", "https://example.test/resources/", [
        "models/piper/voice.onnx",
        "models/vosk/conf",
    ])
    server_files["models__piper__voice.onnx"] = b"voice-v2-changed"
    status2 = resource_status(manifest2, dest)
    assert status2["update_count"] == 1 and status2["changed_files"] == 1
    result3 = sync_resources(manifest2, dest, client=client)
    assert result3["downloaded_files"] == 1
    assert result3["paths"] == ["models/piper/voice.onnx"]
    assert (dest / "models/piper/voice.onnx").read_bytes() == b"voice-v2-changed"
    # Corrupted manifest hash is rejected and .part is cleaned up.
    bad = {"version": "1.0.2", "base_url": "https://example.test/resources/", "files": [
        {"path": "models/bad.bin", "asset": "models__bad.bin", "sha256": "0" * 64, "size": 3}
    ]}
    server_files["models__bad.bin"] = b"abc"
    try:
        sync_resources(bad, dest, client=client)
    except RuntimeError as exc:
        assert "sha256" in str(exc)
    else:
        raise AssertionError("expected hash mismatch")
    assert not (dest / "models/bad.bin").exists()
