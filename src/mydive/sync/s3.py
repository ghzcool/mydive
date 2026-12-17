"""S3-compatible object storage sync module (AWS S3, MinIO, Cloudflare R2, Selectel)."""

from __future__ import annotations

import hashlib
import hmac
from datetime import datetime, timezone
from typing import Any
from urllib.parse import quote, urlsplit

import httpx

from .base import SyncClient, optional_secret, secret_from_env


def _hmac_sha256(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()


def _sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sign_s3_request(
    *,
    method: str,
    url: str,
    region: str,
    service: str,
    access_key: str,
    secret_key: str,
    payload_hash: str,
    now: datetime | None = None,
    session_token: str = "",
    extra_headers: dict[str, str] | None = None,
) -> dict[str, str]:
    """Build AWS Signature Version 4 headers for an S3 request."""
    timestamp = now or datetime.now(timezone.utc)
    amz_date = timestamp.strftime("%Y%m%dT%H%M%SZ")
    date_stamp = timestamp.strftime("%Y%m%d")
    parsed = urlsplit(url)
    host = parsed.netloc
    canonical_uri = quote(parsed.path or "/", safe="/-_.~")
    headers: dict[str, str] = {
        "host": host,
        "x-amz-content-sha256": payload_hash,
        "x-amz-date": amz_date,
    }
    if session_token:
        headers["x-amz-security-token"] = session_token
    for key, value in (extra_headers or {}).items():
        headers[key.lower()] = str(value).strip()
    sorted_keys = sorted(headers)
    canonical_headers = "".join(f"{key}:{headers[key].strip()}\n" for key in sorted_keys)
    signed_headers = ";".join(sorted_keys)
    canonical_query = parsed.query
    canonical_request = (
        f"{method.upper()}\n{canonical_uri}\n{canonical_query}\n"
        f"{canonical_headers}\n{signed_headers}\n{payload_hash}"
    )
    scope = f"{date_stamp}/{region}/{service}/aws4_request"
    string_to_sign = (
        f"AWS4-HMAC-SHA256\n{amz_date}\n{scope}\n{_sha256_hex(canonical_request.encode('utf-8'))}"
    )
    signing_key = _hmac_sha256(("AWS4" + secret_key).encode("utf-8"), date_stamp)
    signing_key = _hmac_sha256(signing_key, region)
    signing_key = _hmac_sha256(signing_key, service)
    signing_key = _hmac_sha256(signing_key, "aws4_request")
    signature = hmac.new(signing_key, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()
    authorization = (
        f"AWS4-HMAC-SHA256 Credential={access_key}/{scope}, "
        f"SignedHeaders={signed_headers}, Signature={signature}"
    )
    out = {k: v for k, v in headers.items() if k != "host"}
    out["Host"] = host
    out["Authorization"] = authorization
    return out


class S3SyncClient(SyncClient):
    name = "s3"
    label = "S3-совместимое хранилище (AWS S3, MinIO, Cloudflare R2)"

    def __init__(self, options: dict[str, Any] | None = None):
        super().__init__(options)
        self.endpoint = str(self.options.get("endpoint", "") or "").strip().rstrip("/")
        self.bucket = str(self.options.get("bucket", "") or "").strip()
        self.prefix = str(self.options.get("prefix", "mydive") or "").strip().strip("/")
        self.region = str(self.options.get("region", "us-east-1") or "us-east-1").strip()
        self.access_key_env = str(self.options.get("access_key_env", "SYNC_S3_ACCESS_KEY") or "")
        self.secret_key_env = str(self.options.get("secret_key_env", "SYNC_S3_SECRET_KEY") or "")
        self.session_token_env = str(self.options.get("session_token_env", "SYNC_S3_SESSION_TOKEN") or "")
        self.path_style = bool(self.options.get("path_style", True))
        self.timeout_s = float(self.options.get("timeout_s", 30) or 30)
        self._client = self.options.get("_client")
        self._own_client: httpx.Client | None = None

    def _http(self) -> httpx.Client:
        if self._client is not None:
            return self._client
        if self._own_client is None:
            self._own_client = httpx.Client(timeout=self.timeout_s, follow_redirects=True)
        return self._own_client

    def _object_url(self, doc: str) -> str:
        if not self.endpoint:
            raise RuntimeError("sync.s3.endpoint is not configured")
        if not self.bucket:
            raise RuntimeError("sync.s3.bucket is not configured")
        key_parts = [p for p in (self.prefix, self.document_filename(doc)) if p]
        key = "/".join(key_parts)
        if self.path_style:
            return f"{self.endpoint}/{quote(self.bucket, safe='')}/{quote(key, safe='/')}"
        parsed = urlsplit(self.endpoint)
        if not parsed.scheme or not parsed.netloc:
            raise RuntimeError(f"invalid sync.s3.endpoint: {self.endpoint!r}")
        return f"{parsed.scheme}://{self.bucket}.{parsed.netloc}/{quote(key, safe='/')}"

    def _headers(self, method: str, url: str, payload: bytes) -> dict[str, str]:
        access_key = secret_from_env(self.access_key_env, "S3 sync")
        secret_key = secret_from_env(self.secret_key_env, "S3 sync")
        session_token = optional_secret(self.session_token_env)
        return sign_s3_request(
            method=method,
            url=url,
            region=self.region,
            service="s3",
            access_key=access_key,
            secret_key=secret_key,
            payload_hash=_sha256_hex(payload),
            session_token=session_token,
        )

    def pull(self, doc: str) -> bytes | None:
        url = self._object_url(doc)
        headers = self._headers("GET", url, b"")
        response = self._http().request("GET", url, headers=headers)
        if response.status_code == 404:
            return None
        if 200 <= response.status_code < 300:
            return response.content
        detail = response.text[:200] if response.text else ""
        raise RuntimeError(f"S3 GET failed ({response.status_code}): {detail}")

    def upload(self, doc: str, data: bytes) -> None:
        url = self._object_url(doc)
        payload = bytes(data)
        headers = self._headers("PUT", url, payload)
        headers["Content-Type"] = "text/markdown; charset=utf-8"
        response = self._http().request("PUT", url, headers=headers, content=payload)
        if not 200 <= response.status_code < 300:
            detail = response.text[:200] if response.text else ""
            raise RuntimeError(f"S3 PUT failed ({response.status_code}): {detail}")

    def status(self) -> dict[str, Any]:
        info = super().status()
        info.update(
            {
                "endpoint": self.endpoint,
                "bucket": self.bucket,
                "prefix": self.prefix,
                "region": self.region,
                "access_key_set": bool(optional_secret(self.access_key_env)),
                "secret_key_set": bool(optional_secret(self.secret_key_env)),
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
