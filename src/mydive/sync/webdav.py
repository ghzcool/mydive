"""WebDAV sync module (Nextcloud, ownCloud, Yandex.Disk WebDAV, Synology, etc.)."""

from __future__ import annotations

from typing import Any
from urllib.parse import quote

import httpx

from .base import SyncClient, optional_secret, secret_from_env


class WebDAVSyncClient(SyncClient):
    name = "webdav"
    label = "WebDAV (Nextcloud, ownCloud, Yandex.Disk, Synology)"

    def __init__(self, options: dict[str, Any] | None = None):
        super().__init__(options)
        self.base_url = str(self.options.get("base_url", "") or "").strip().rstrip("/")
        self.remote_dir = str(self.options.get("remote_dir", "MyDive") or "").strip().strip("/")
        self.username = str(self.options.get("username", "") or "").strip()
        self.password_env = str(self.options.get("password_env", "SYNC_WEBDAV_PASSWORD") or "").strip()
        self.timeout_s = float(self.options.get("timeout_s", 30) or 30)
        self._client = self.options.get("_client")
        self._own_client: httpx.Client | None = None
        self._dir_ready = False

    def _http(self) -> httpx.Client:
        if self._client is not None:
            return self._client
        if self._own_client is None:
            if not self.base_url:
                raise RuntimeError("sync.webdav.base_url is not configured")
            auth = None
            if self.username:
                password = secret_from_env(self.password_env, "WebDAV sync")
                auth = (self.username, password)
            self._own_client = httpx.Client(auth=auth, timeout=self.timeout_s, follow_redirects=True)
        return self._own_client

    def _url(self, doc: str, suffix: str = "") -> str:
        if not self.base_url:
            raise RuntimeError("sync.webdav.base_url is not configured")
        parts: list[str] = []
        if self.remote_dir:
            parts.extend(quote(part, safe="") for part in self.remote_dir.split("/") if part)
        filename = self.document_filename(doc)
        if suffix:
            filename += suffix
        parts.append(quote(filename, safe=""))
        return self.base_url + "/" + "/".join(parts)

    def _ensure_remote_dir(self) -> None:
        if self._dir_ready:
            return
        client = self._http()
        if not self.base_url or not self.remote_dir:
            self._dir_ready = True
            return
        current = self.base_url
        for part in [p for p in self.remote_dir.split("/") if p]:
            current += "/" + quote(part, safe="")
            try:
                response = client.request("MKCOL", current)
                if response.status_code >= 400 and response.status_code not in {405, 409, 301, 302, 403}:
                    # Some WebDAV servers reject MKCOL globally; PUT will report the real error.
                    pass
            except Exception:  # noqa: BLE001 - PUT below will surface the failure
                pass
        self._dir_ready = True

    def pull(self, doc: str) -> bytes | None:
        url = self._url(doc)
        response = self._http().get(url)
        if response.status_code == 404:
            return None
        if 200 <= response.status_code < 300:
            return response.content
        detail = response.text[:200] if response.text else ""
        raise RuntimeError(f"WebDAV GET failed ({response.status_code}) for {url}: {detail}")

    def upload(self, doc: str, data: bytes) -> None:
        url = self._url(doc)
        client = self._http()
        self._ensure_remote_dir()
        response = client.put(url, content=data, headers={"Content-Type": "text/markdown; charset=utf-8"})
        if response.status_code in {404, 409}:
            self._dir_ready = False
            self._ensure_remote_dir()
            response = client.put(url, content=data, headers={"Content-Type": "text/markdown; charset=utf-8"})
        if not 200 <= response.status_code < 300:
            detail = response.text[:200] if response.text else ""
            raise RuntimeError(f"WebDAV PUT failed ({response.status_code}) for {url}: {detail}")

    def status(self) -> dict[str, Any]:
        info = super().status()
        info.update(
            {
                "base_url": self.base_url,
                "remote_dir": self.remote_dir,
                "username": self.username,
                "password_set": bool(optional_secret(self.password_env)),
            }
        )
        return info

    def close(self) -> None:
        if self._own_client is not None:
            try:
                self._own_client.close()
            except Exception:  # noqa: BLE001
                pass
            self._own_client = None
