import io
import logging

from altdock.logging_setup import configure_logging
from altdock.security.redact import REDACTED, redact
from tests.conftest import FAKE_COOKIE


def test_full_cookie_value_is_redacted() -> None:
    out = redact(f"loaded {FAKE_COOKIE} ok")
    assert "FAKEFAKEFAKE" not in out
    assert REDACTED in out


def test_roblosecurity_assignment_is_redacted() -> None:
    out = redact(".ROBLOSECURITY=abc123def")
    assert "abc123def" not in out


def test_keyed_values_are_redacted() -> None:
    assert redact("login password=hunter2 user=bob") == f"login password={REDACTED} user=bob"
    assert "abc.def" not in redact("Authorization: Bearer abc.def")
    assert "tok123" not in redact('{"token": "tok123"}')


def test_clean_text_is_untouched() -> None:
    text = "Launching account Alt_01 into place 1234"
    assert redact(text) == text


def test_configured_logger_redacts_messages_and_tracebacks() -> None:
    stream = io.StringIO()
    handler = configure_logging(logging.INFO, stream=stream)
    logger = logging.getLogger("altdock.test_redact")
    try:
        logger.info("cookie=%s", FAKE_COOKIE)
        try:
            raise ValueError(f"bad cookie={FAKE_COOKIE}")
        except ValueError:
            logger.exception("boom password=hunter2")
    finally:
        logging.getLogger().removeHandler(handler)
    output = stream.getvalue()
    assert "FAKEFAKEFAKE" not in output
    assert "hunter2" not in output
    assert REDACTED in output


def test_launch_uris_and_tickets_are_redacted() -> None:
    uri = "roblox-player:1+launchmode:play+gameinfo:SECRETTICKET+launchtime:1+placelauncherurl:x"
    assert "SECRETTICKET" not in redact(f"opening {uri} now")
    assert "SECRETTICKET" not in redact("ticket=SECRETTICKET")
    assert "SECRETTICKET" not in redact("gameinfo:SECRETTICKET")
