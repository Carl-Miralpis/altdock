import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path

from altdock.eventlog import LOGGER_NAME, close_file_logging, log_event, setup_file_logging


def test_events_are_written_to_the_log_file_with_credentials_redacted(tmp_path: Path) -> None:
    path = setup_file_logging(tmp_path)
    try:
        log_event("Launching Alt_One")
        log_event("failed, cookie=_|WARNING:-DO-NOT-SHARE-THIS.--FAKEFAKEFAKE")
        text = path.read_text(encoding="utf-8")
    finally:
        close_file_logging()
    assert path == tmp_path / "logs" / "altdock.log"
    assert "Launching Alt_One" in text
    assert "FAKEFAKEFAKE" not in text and "[REDACTED]" in text


def test_setup_is_idempotent_and_rotates(tmp_path: Path) -> None:
    try:
        setup_file_logging(tmp_path)
        setup_file_logging(tmp_path)
        handlers = [
            h for h in logging.getLogger(LOGGER_NAME).handlers if isinstance(h, RotatingFileHandler)
        ]
        assert len(handlers) == 1
        assert handlers[0].maxBytes == 1_000_000 and handlers[0].backupCount == 3
    finally:
        close_file_logging()


def test_logging_an_event_without_setup_is_harmless(tmp_path: Path) -> None:
    close_file_logging()
    log_event("nobody is listening")  # must not raise or create files
    assert list(tmp_path.iterdir()) == []
