"""Android companion pairing, encrypted RPC server and tunnel support."""

from .crypto import AuthError, ReplayGuard, open_envelope, seal_envelope
from .hub import CompanionHub
from .pairing import PairingPayload, build_pairing_uri, parse_pairing_uri, qr_png_bytes
from .server import CompanionServer
from .service import CompanionService
from .tunnel import TunnelManager

__all__ = [
    "AuthError",
    "CompanionHub",
    "CompanionServer",
    "CompanionService",
    "PairingPayload",
    "ReplayGuard",
    "TunnelManager",
    "build_pairing_uri",
    "open_envelope",
    "parse_pairing_uri",
    "qr_png_bytes",
    "seal_envelope",
]
