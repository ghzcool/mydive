"""Pairing QR payloads and QR image rendering for the desktop companion."""

from __future__ import annotations

import io
import re
from dataclasses import dataclass
from urllib.parse import parse_qs, quote, urlencode, urlparse

from .crypto import KEY_BYTES, b64u_decode, b64u_encode, generate_key

PAIRING_SCHEME = "mydive"
PAIRING_HOST = "pair"
PAIRING_VERSION = 1
_ID_RE = re.compile(r"^[A-Za-z0-9_-]{4,64}$")
_LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1", "[::1]"}


@dataclass
class PairingPayload:
    desktop_id: str
    name: str
    url: str
    key: bytes
    version: int = PAIRING_VERSION
    mode: str = "cloudflare"

    def __post_init__(self) -> None:
        self.desktop_id = str(self.desktop_id or "").strip()
        self.name = " ".join(str(self.name or "").split()).strip()[:80] or "MyDive"
        self.url = str(self.url or "").strip().rstrip("/")
        self.key = bytes(self.key)
        self.version = int(self.version)
        self.mode = str(self.mode or "cloudflare").strip().lower()[:24] or "cloudflare"

    def uri(self) -> str:
        query = urlencode(
            {
                "v": str(self.version),
                "id": self.desktop_id,
                "name": self.name,
                "url": self.url,
                "key": b64u_encode(self.key),
                "mode": self.mode,
            },
            quote_via=quote,
            safe="",
        )
        return f"{PAIRING_SCHEME}://{PAIRING_HOST}?{query}"


def validate_public_url(url: str, *, mode: str = "cloudflare") -> str:
    """Validate/normalize the public endpoint; remote URLs must use HTTPS."""
    raw = str(url or "").strip().rstrip("/")
    parsed = urlparse(raw)
    if parsed.scheme not in {"https", "http"} or not parsed.netloc:
        raise ValueError("pairing URL must be an absolute http(s) URL")
    if parsed.username or parsed.password:
        raise ValueError("pairing URL must not contain credentials")
    if parsed.fragment:
        raise ValueError("pairing URL must not contain a fragment")
    host = (parsed.hostname or "").lower()
    if not host:
        raise ValueError("pairing URL must contain a host")
    if parsed.scheme != "https":
        # Only allow loopback HTTP for local development/tests; never LAN/public HTTP.
        if not (mode == "local" and host in _LOOPBACK_HOSTS):
            raise ValueError("pairing URL must use HTTPS")
    return raw


def build_pairing_uri(
    desktop_id: str,
    name: str,
    url: str,
    key: bytes,
    *,
    mode: str = "cloudflare",
) -> str:
    if not _ID_RE.match(str(desktop_id or "")):
        raise ValueError("desktop_id must be 4-64 characters [A-Za-z0-9_-]")
    if len(bytes(key)) != KEY_BYTES:
        raise ValueError("pairing key must be 32 bytes")
    clean_mode = str(mode or "cloudflare").strip().lower()
    clean_url = validate_public_url(url, mode=clean_mode)
    return PairingPayload(
        desktop_id=desktop_id,
        name=name,
        url=clean_url,
        key=key,
        mode=clean_mode,
    ).uri()


def parse_pairing_uri(uri: str) -> PairingPayload:
    """Parse and validate a ``mydive://pair?...`` QR payload."""
    raw = str(uri or "").strip()
    parsed = urlparse(raw)
    if parsed.scheme.lower() != PAIRING_SCHEME or parsed.netloc.lower() != PAIRING_HOST:
        raise ValueError("not a MyDive pairing QR code")
    query = parse_qs(parsed.query, keep_blank_values=False)
    try:
        version = int((query.get("v") or ["0"])[0])
    except ValueError as exc:
        raise ValueError("invalid pairing version") from exc
    if version != PAIRING_VERSION:
        raise ValueError(f"unsupported pairing version: {version}")
    desktop_id = str((query.get("id") or [""])[0]).strip()
    if not _ID_RE.match(desktop_id):
        raise ValueError("invalid desktop id in pairing QR")
    key_bytes = b64u_decode(str((query.get("key") or [""])[0]))
    if len(key_bytes) != KEY_BYTES:
        raise ValueError("invalid pairing key in QR")
    mode = str((query.get("mode") or ["cloudflare"])[0]).strip().lower() or "cloudflare"
    url = validate_public_url(str((query.get("url") or [""])[0]), mode=mode)
    name = " ".join(str((query.get("name") or ["MyDive"])[0]).split()).strip()[:80] or "MyDive"
    return PairingPayload(
        desktop_id=desktop_id,
        name=name,
        url=url,
        key=key_bytes,
        version=version,
        mode=mode,
    )


def qr_png_bytes(text: str, *, box_size: int = 8, border: int = 2) -> bytes:
    """Render a QR code PNG (uses the optional ``qrcode`` package)."""
    import qrcode

    qr = qrcode.QRCode(
        version=None,
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=max(2, int(box_size)),
        border=max(0, int(border)),
    )
    qr.add_data(str(text or ""))
    qr.make(fit=True)
    image = qr.make_image(fill_color="black", back_color="white")
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


__all__ = [
    "PAIRING_VERSION",
    "PairingPayload",
    "build_pairing_uri",
    "generate_key",
    "parse_pairing_uri",
    "qr_png_bytes",
    "validate_public_url",
]
