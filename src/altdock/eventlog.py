"""A rotating, credential-redacted log file, so problems can be diagnosed after days of use."""

from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path

from altdock.paths import data_dir
from altdock.security.redact import RedactingFormatter

LOGGER_NAME = "altdock.events"
MAX_BYTES = 1_000_000
BACKUPS = 3


def log_path(directory: Path | None = None) -> Path:
    return (directory or data_dir()) / "logs" / "altdock.log"


def setup_file_logging(directory: Path | None = None) -> Path:
    """Start writing events to ``logs/altdock.log`` (1 MB x 4 files). Safe to call twice."""
    path = log_path(directory)
    path.parent.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger(LOGGER_NAME)
    already = any(
        isinstance(h, RotatingFileHandler) and Path(h.baseFilename) == path.resolve()
        for h in logger.handlers
    )
    if not already:
        handler = RotatingFileHandler(
            path, maxBytes=MAX_BYTES, backupCount=BACKUPS, encoding="utf-8"
        )
        handler.setFormatter(RedactingFormatter("%(asctime)s  %(message)s"))
        logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    logger.propagate = False
    return path


def close_file_logging() -> None:
    logger = logging.getLogger(LOGGER_NAME)
    for handler in list(logger.handlers):
        handler.close()
        logger.removeHandler(handler)


def log_event(line: str) -> None:
    """Record one event line (a no-op until :func:`setup_file_logging` has been called)."""
    logging.getLogger(LOGGER_NAME).info(line)
