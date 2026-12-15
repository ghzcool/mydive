"""Logging configuration for MyDive."""

from __future__ import annotations

import logging
import sys
from pathlib import Path


def setup_logging(level: str = "INFO", log_file: Path | None = None) -> None:
    handlers: list[logging.Handler] = [logging.StreamHandler(sys.stderr)]
    if log_file is not None:
        log_file.parent.mkdir(parents=True, exist_ok=True)
        handlers.append(logging.FileHandler(log_file, encoding="utf-8"))
    resolved = getattr(logging, level.upper(), logging.INFO)
    logging.basicConfig(
        level=resolved,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        handlers=handlers,
        force=True,
    )
    # Keep third-party HTTP client chatter out of the console unless debugging.
    for noisy in ("httpx", "httpx2", "openai", "httpcore"):
        logging.getLogger(noisy).setLevel(logging.DEBUG if resolved <= logging.DEBUG else logging.WARNING)
    for own in ("mydive.tools.base", "mydive.agent"):
        logging.getLogger(own).setLevel(logging.DEBUG if resolved <= logging.DEBUG else logging.WARNING)
