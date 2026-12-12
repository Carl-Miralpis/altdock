"""Scrub credentials out of text before it reaches a log."""

from __future__ import annotations

import logging
import re

REDACTED = "[REDACTED]"

# Full Roblox session cookie value, wherever it shows up.
_COOKIE_VALUE = re.compile(r"_\|WARNING:-DO-NOT-SHARE-THIS\.[^\s\"']+")
# A Discord webhook URL: anyone holding it can post to the channel.
_WEBHOOK = re.compile(
    r"https:[/]{2}(?:ptb\.|canary\.)?discord(?:app)?\.com/api/webhooks/\S+", re.IGNORECASE
)
# A whole roblox-player launch URI (it embeds a single-use login ticket).
_PLAYER_URI = re.compile(r"roblox-player:\S+", re.IGNORECASE)
# ".ROBLOSECURITY=<value>" / ".ROBLOSECURITY: <value>"
_ROBLOSECURITY = re.compile(r"(\.ROBLOSECURITY\s*[=:]\s*)[^\s;\"']+", re.IGNORECASE)
# key=value / key: value for common secret-bearing keys.
_KEYED = re.compile(
    r"((?:password|passwd|cookie|token|ticket|gameinfo|secret|authorization|x-csrf-token)"
    r"[\"']?\s*[=:]\s*[\"']?)"
    r"(?:Bearer\s+)?[^\s,;\"'}&]+",
    re.IGNORECASE,
)


def redact(text: str) -> str:
    """Return ``text`` with credential-looking values replaced by ``[REDACTED]``."""
    text = _COOKIE_VALUE.sub(REDACTED, text)
    text = _WEBHOOK.sub(REDACTED, text)
    text = _PLAYER_URI.sub(REDACTED, text)
    text = _ROBLOSECURITY.sub(rf"\1{REDACTED}", text)
    return _KEYED.sub(rf"\1{REDACTED}", text)


class RedactingFormatter(logging.Formatter):
    """A formatter that redacts the *final* output, including exception tracebacks."""

    def format(self, record: logging.LogRecord) -> str:
        return redact(super().format(record))
