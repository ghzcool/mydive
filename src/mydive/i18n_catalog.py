"""Bundled interface translation catalogs.

Source strings are Russian; ``EN`` maps them to English and ``CATALOGS`` holds
additional language catalogs.  Missing entries fall back to English automatically.
"""

from __future__ import annotations

from .i18n_en import EN
from .i18n_extra import CATALOGS as _EXTRA_CATALOGS

CATALOGS: dict[str, dict[str, str]] = {code: dict(values) for code, values in _EXTRA_CATALOGS.items()}
CATALOGS.setdefault("en", EN)

__all__ = ["CATALOGS", "EN"]
