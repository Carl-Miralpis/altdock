"""Logging configuration with credential redaction on by default."""

from __future__ import annotations

import logging
from typing import TextIO

from altdock.security.redact import RedactingFormatter

_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"


def configure_logging(
    level: int = logging.INFO, *, stream: TextIO | None = None
) -> logging.Handler:
    """Attach a redacting handler to the root logger and return it."""
    handler = logging.StreamHandler(stream)
    handler.setFormatter(RedactingFormatter(_FORMAT))
    root = logging.getLogger()
    root.addHandler(handler)
    root.setLevel(level)
    return handler
