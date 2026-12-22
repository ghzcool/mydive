"""Publish local model files as the separate (prerelease) GitHub resources release + incremental manifest."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import httpx

from mydive.resources import (
    RESOURCES_RELEASE_NAME,
    RESOURCES_TAG,
    asset_name_for_path,
    build_manifest,
    local_resource_paths,
)

REPO = "ghzcool/mydive"
API = "https://api.github.com"
BASE_URL = f"https://github.com/{REPO}/releases/download/{RESOURCES_TAG}/"


def _token() -> str:
    token = os.environ.get("GITHUB_TOKEN", "").strip()
    if token:
        return token
    proc = subprocess.run(
        ["git", "credential", "fill"],
        input="protocol=https\nhost=github.com\n\n",
        capture_output=True,
        text=True,
        check=True,
    )
    for line in proc.stdout.splitlines():
        if line.startswith("password="):
            return line.split("=", 1)[1].strip()
    raise RuntimeError("no GitHub token in GITHUB_TOKEN or git credentials")


def _chunks(path: Path, size: int = 1024 * 1024):
    with path.open("rb") as fh:
        while True:
            block = fh.read(size)
            if not block:
                break
            yield block


def main() -> int:
    token = _token()
    version = sys.argv[1] if len(sys.argv) > 1 else "1.0.0"
    root = Path(__file__).resolve().parents[1]
    headers = {"Authorization": f"Bearer {token}", "User-Agent": "mydive-publish-resources", "Accept": "application/vnd.github+json"}
    client = httpx.Client(headers=headers, timeout=httpx.Timeout(connect=30.0, read=3600.0, write=3600.0, pool=30.0), follow_redirects=True)

    rel_resp = client.get(f"{API}/repos/{REPO}/releases/tags/{RESOURCES_TAG}")
    if rel_resp.status_code == 404:
        resp = client.post(
            f"{API}/repos/{REPO}/releases",
            json={
                "tag_name": RESOURCES_TAG,
                "name": RESOURCES_RELEASE_NAME,
                "body": "Separate resource pack for MyDive: Vosk wake model and Piper voices. "
                        "Downloaded/updated incrementally by the installer and app manifest.",
                "prerelease": True,
                "draft": False,
                "make_latest": "false",
            },
        )
        resp.raise_for_status()
        release = resp.json()
        print("created resources release", release["id"])
    else:
        rel_resp.raise_for_status()
        release = rel_resp.json()
        if not release.get("prerelease"):
            client.patch(f"{API}/repos/{REPO}/releases/{release['id']}", json={"prerelease": True}).raise_for_status()
        print("using existing resources release", release["id"])

    paths = local_resource_paths(root)
    manifest_version, _base, files = None, None, None
    manifest = build_manifest(root, version, BASE_URL, paths)
    by_asset = {a["name"]: a for a in release.get("assets", [])}

    uploaded = 0
    skipped = 0
    for entry in manifest["files"]:
        asset_name = entry["asset"]
        expected_digest = "sha256:" + entry["sha256"]
        existing = by_asset.get(asset_name)
        if existing and str(existing.get("digest", "")).lower() == expected_digest:
            skipped += 1
            continue
        if existing:
            client.delete(f"{API}/repos/{REPO}/releases/assets/{existing['id']}").raise_for_status()
        file_path = root / entry["path"]
        upload_url = f"https://uploads.github.com/repos/{REPO}/releases/{release['id']}/assets?name={asset_name}"
        print(f"uploading {entry['path']} ({entry['size']} bytes) ...")
        up = client.post(
            upload_url,
            headers={"Content-Type": "application/octet-stream", "Content-Length": str(entry["size"])},
            content=_chunks(file_path),
        )
        up.raise_for_status()
        data = up.json()
        if data.get("state") != "uploaded":
            raise RuntimeError(f"upload failed for {asset_name}: {data.get('state')}")
        uploaded += 1

    # Upload/replace the manifest asset itself.
    manifest_bytes = json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8")
    existing_manifest = by_asset.get("resources-manifest.json")
    if existing_manifest:
        client.delete(f"{API}/repos/{REPO}/releases/assets/{existing_manifest['id']}").raise_for_status()
    up = client.post(
        f"https://uploads.github.com/repos/{REPO}/releases/{release['id']}/assets?name=resources-manifest.json",
        headers={"Content-Type": "application/json", "Content-Length": str(len(manifest_bytes))},
        content=manifest_bytes,
    )
    up.raise_for_status()
    print(
        f"manifest version {version}: {len(manifest['files'])} files; "
        f"uploaded={uploaded} unchanged={skipped}; url={BASE_URL}resources-manifest.json"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
