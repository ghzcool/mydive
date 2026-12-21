"""End-to-end encryption for the MyDive Android companion protocol.

The phone and the desktop share a random 256-bit pairing key embedded in the
pairing QR code.  Every request and response is a JSON envelope whose payload is
encrypted and authenticated with AES-256-GCM using direction-specific keys
derived with HKDF-SHA256.  The relay/tunnel only sees opaque ciphertext, the
protocol version and timestamps/nonces.  This module has no dependency on the
Android project; the Java implementation mirrors the exact byte formats.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import threading
import time
from collections import OrderedDict
from typing import Any

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

PROTOCOL_VERSION = 1
KEY_BYTES = 32
NONCE_BYTES = 12
MAX_CLOCK_SKEW_S = 300
_HKDF_SALT = b"mydive-companion-v1"
_REQUEST_INFO = b"request"
_RESPONSE_INFO = b"response"


class AuthError(ValueError):
    """Raised when an encrypted companion envelope is invalid or unauthorized."""


def generate_key() -> bytes:
    return os.urandom(KEY_BYTES)


def b64u_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def b64u_decode(text: str) -> bytes:
    raw = str(text or "").strip()
    if not raw or any(ch not in "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_" for ch in raw):
        raise AuthError("invalid base64url value")
    pad = "=" * ((4 - len(raw) % 4) % 4)
    try:
        return base64.urlsafe_b64decode((raw + pad).encode("ascii"))
    except Exception as exc:  # noqa: BLE001
        raise AuthError("invalid base64url value") from exc


def derive_key(secret: bytes, direction: str) -> bytes:
    """HKDF-SHA256 (single 32-byte output) matching the Android implementation."""
    raw = bytes(secret)
    if len(raw) != KEY_BYTES:
        raise AuthError("pairing key must be 32 bytes")
    info = _REQUEST_INFO if direction == "request" else _RESPONSE_INFO
    prk = hmac.new(_HKDF_SALT, raw, hashlib.sha256).digest()
    return hmac.new(prk, info + b"\x01", hashlib.sha256).digest()[:KEY_BYTES]


def _aad(kind: str, version: int, ts: int, nonce_text: str) -> bytes:
    return f"mydive-companion|{kind}|{int(version)}|{int(ts)}|{nonce_text}".encode("ascii")


def seal_envelope(
    secret: bytes,
    payload: dict[str, Any],
    *,
    direction: str = "request",
    now: float | None = None,
    nonce: bytes | None = None,
) -> dict[str, Any]:
    """Encrypt a JSON payload into a signed companion envelope."""
    ts = int(time.time() if now is None else now)
    nonce_bytes = os.urandom(NONCE_BYTES) if nonce is None else bytes(nonce)
    if len(nonce_bytes) != NONCE_BYTES:
        raise ValueError("nonce must be 12 bytes")
    nonce_text = b64u_encode(nonce_bytes)
    kind = "req" if direction == "request" else "resp"
    key = derive_key(secret, direction)
    plaintext = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    ciphertext = AESGCM(key).encrypt(
        nonce_bytes, plaintext, _aad(kind, PROTOCOL_VERSION, ts, nonce_text)
    )
    return {
        "v": PROTOCOL_VERSION,
        "ts": ts,
        "nonce": nonce_text,
        "data": b64u_encode(ciphertext),
    }


def open_envelope(
    secret: bytes,
    envelope: Any,
    *,
    direction: str = "request",
    now: float | None = None,
    max_skew_s: float = MAX_CLOCK_SKEW_S,
) -> dict[str, Any]:
    """Decrypt and verify a companion envelope; raises AuthError on any failure."""
    if not isinstance(envelope, dict):
        raise AuthError("envelope must be an object")
    try:
        version = int(envelope.get("v"))
        ts = int(envelope.get("ts"))
    except (TypeError, ValueError) as exc:
        raise AuthError("invalid envelope header") from exc
    if version != PROTOCOL_VERSION:
        raise AuthError("unsupported protocol version")
    nonce_text = str(envelope.get("nonce") or "")
    nonce = b64u_decode(nonce_text)
    if len(nonce) != NONCE_BYTES:
        raise AuthError("invalid nonce")
    data = b64u_decode(str(envelope.get("data") or ""))
    if not data:
        raise AuthError("missing encrypted payload")
    current = time.time() if now is None else float(now)
    if abs(current - ts) > max(0.0, float(max_skew_s)):
        raise AuthError("envelope timestamp is outside the allowed window")
    kind = "req" if direction == "request" else "resp"
    key = derive_key(secret, direction)
    try:
        plaintext = AESGCM(key).decrypt(
            nonce, data, _aad(kind, version, ts, nonce_text)
        )
    except InvalidTag as exc:
        raise AuthError("authentication failed") from exc
    except Exception as exc:  # noqa: BLE001
        raise AuthError("decryption failed") from exc
    try:
        payload = json.loads(plaintext.decode("utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise AuthError("invalid payload JSON") from exc
    if not isinstance(payload, dict):
        raise AuthError("payload must be a JSON object")
    return payload


class ReplayGuard:
    """Bounded cache of recently accepted nonces (rejects replayed envelopes)."""

    def __init__(self, *, ttl_s: float = 900.0, max_items: int = 4096):
        self.ttl_s = max(60.0, float(ttl_s))
        self.max_items = max(16, int(max_items))
        self._items: "OrderedDict[str, float]" = OrderedDict()
        self._lock = threading.Lock()

    def accept(self, nonce: str, *, now: float | None = None) -> bool:
        current = time.monotonic() if now is None else float(now)
        key = str(nonce or "")
        if not key:
            return False
        with self._lock:
            # Prune expired entries from the oldest side.
            cutoff = current - self.ttl_s
            while self._items:
                oldest_key, oldest_seen = next(iter(self._items.items()))
                if oldest_seen >= cutoff and len(self._items) <= self.max_items:
                    break
                self._items.pop(oldest_key, None)
            if key in self._items:
                return False
            self._items[key] = current
            while len(self._items) > self.max_items:
                self._items.popitem(last=False)
            return True

    def clear(self) -> None:
        with self._lock:
            self._items.clear()


__all__ = [
    "AuthError",
    "KEY_BYTES",
    "MAX_CLOCK_SKEW_S",
    "NONCE_BYTES",
    "PROTOCOL_VERSION",
    "ReplayGuard",
    "b64u_decode",
    "b64u_encode",
    "derive_key",
    "generate_key",
    "open_envelope",
    "seal_envelope",
]
