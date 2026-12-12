"""Discord alerts: a message in your own Discord channel when an account needs you.

You create a *webhook* in Discord (channel settings, Integrations) and paste its URL into altdock.
What is sent is a short fixed sentence such as "Alt_One's Roblox session expired", never a cookie
or anything from the vault. This module is separate from the Roblox network code on purpose:
it can only reach Discord's webhook address, follows no redirects, and cannot ping anyone
(``allowed_mentions`` is empty). The webhook URL is a credential (anyone holding it can post to
your channel), so it is stored sealed like a login and never shown again.
"""

from __future__ import annotations

import contextlib
import json
import queue
import re
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit

from altdock import __version__
from altdock.errors import ValidationError
from altdock.security.redact import redact
from altdock.security.secret import Secret

WEBHOOK_HOSTS = frozenset(
    {"discord.com", "discordapp.com", "ptb.discord.com", "canary.discord.com"}
)
_WEBHOOK_PATH = re.compile(r"/api/webhooks/\d{5,25}/[A-Za-z0-9_-]{20,200}")
ALWAYS = frozenset(
    {"stopped", "expired", "gave_up", "internet", "update", "test"}
)  # never optional
OPTIONAL = frozenset({"relaunch"})  # only if "tell me about every relaunch" is on
MIN_GAP = 1.0  # seconds between messages (Discord allows about 30 a minute per webhook)
DUPLICATE_WINDOW = 60.0  # the same message is not sent twice within this many seconds
TIMEOUT = 10.0

Sender = Callable[[str, bytes], tuple[int, bytes]]  # (url, json body) -> (status, response body)


def parse_webhook(url: object) -> str:
    """Return the URL if it is a genuine Discord webhook address, else raise ValidationError."""
    problem = ValidationError(
        "Paste a Discord webhook URL (https://discord.com/api/webhooks/...). In Discord: channel "
        "settings, Integrations, Webhooks, New Webhook, Copy Webhook URL."
    )
    if not isinstance(url, str) or not url.strip():
        raise problem
    try:
        parts = urlsplit(url.strip())
    except ValueError as exc:
        raise problem from exc
    if (
        parts.scheme != "https"
        or (parts.hostname or "") not in WEBHOOK_HOSTS
        or parts.port not in (None, 443)
        or parts.username is not None
        or parts.query
        or parts.fragment
        or not _WEBHOOK_PATH.fullmatch(parts.path)
    ):
        raise problem
    return url.strip()


def sanitize(text: str, limit: int = 300) -> str:
    """Make text safe to post: no secrets, control characters or pings, and a bounded length."""
    cleaned = re.sub(r"[\x00-\x1f\x7f]", " ", redact(str(text)))
    cleaned = cleaned.replace("@", "@\u200b")  # a zero-width space defuses @everyone and mentions
    return cleaned[:limit]


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


def post_webhook(url: str, body: bytes) -> tuple[int, bytes]:
    """POST ``body`` to the webhook. Returns ``(0, b"")`` if Discord cannot be reached."""
    parse_webhook(url)  # defence in depth: nothing but a Discord webhook address is ever used
    request = urllib.request.Request(  # noqa: S310 - validated just above
        url,
        data=body,
        method="POST",
        headers={"Content-Type": "application/json", "User-Agent": f"altdock/{__version__}"},
    )
    opener = urllib.request.build_opener(_NoRedirect)
    try:
        with opener.open(request, timeout=TIMEOUT) as response:  # noqa: S310
            return int(response.status), bytes(response.read(2048))
    except urllib.error.HTTPError as exc:
        try:
            return int(exc.code), exc.read(2048)
        except OSError:
            return int(exc.code), b""
    except (urllib.error.URLError, OSError):
        return 0, b""


def describe(status: int) -> str:
    if status == 0:
        return "Could not reach Discord."
    if status in (401, 403, 404):
        return (
            f"Discord refused the webhook (HTTP {status}). "
            "It may have been deleted: make a new one."
        )
    if status == 429:
        return "Discord is rate limiting this webhook (HTTP 429)."
    return f"Discord answered HTTP {status}."


class AlertService:
    """Sends alerts from a background thread so a slow Discord never slows the supervisor."""

    def __init__(
        self,
        sender: Sender = post_webhook,
        *,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._sender, self._sleep, self._clock = sender, sleep, clock
        self._webhook: Secret | None = None
        self._enabled = False
        self._relaunch = False
        self._queue: queue.Queue[str | None] = queue.Queue(maxsize=50)
        self._recent: dict[str, float] = {}
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self.last_error: str | None = None

    def configure(self, webhook: Secret | None, *, enabled: bool, relaunch: bool) -> None:
        with self._lock:
            self._webhook, self._enabled, self._relaunch = webhook, enabled, relaunch

    def notify(self, kind: str, text: str) -> None:
        """Queue an alert (called from the supervisor; never blocks or raises)."""
        with self._lock:
            webhook, enabled, relaunch = self._webhook, self._enabled, self._relaunch
        if webhook is None or not enabled or (kind in OPTIONAL and not relaunch):
            return
        if kind not in ALWAYS and kind not in OPTIONAL:
            return
        message = sanitize(text)
        now = self._clock()
        if now - self._recent.get(message, -1e9) < DUPLICATE_WINDOW:
            return
        self._recent = {k: t for k, t in self._recent.items() if now - t < DUPLICATE_WINDOW}
        self._recent[message] = now
        try:
            self._queue.put_nowait(message)
        except queue.Full:
            return  # a flood of alerts: dropping the extras is better than blocking
        self._ensure_worker()

    def send_test(self) -> tuple[bool, str]:
        """Send a test message now and report the result (used by the UI's test button)."""
        with self._lock:
            webhook = self._webhook
        if webhook is None:
            return False, "Save a webhook first."
        error = self._deliver(webhook, "altdock test alert: this webhook works.")
        return error is None, error or "Test message sent. Check your Discord channel."

    def stop(self) -> None:
        """Stop the worker. Never blocks for long, even if Discord hangs or the queue is full."""
        thread, self._thread = self._thread, None
        if thread is None:
            return
        for _ in range(2):
            try:
                self._queue.put_nowait(None)
                break
            except queue.Full:  # make room for the stop signal: one unsent alert is dropped
                with contextlib.suppress(queue.Empty):
                    self._queue.get_nowait()
        thread.join(3.0)  # the thread is a daemon, so a hung request cannot keep altdock alive

    # -- worker ------------------------------------------------------------------

    def _ensure_worker(self) -> None:
        if self._thread is None or not self._thread.is_alive():
            self._thread = threading.Thread(target=self._run, name="altdock-alerts", daemon=True)
            self._thread.start()

    def _run(self) -> None:
        while True:
            message = self._queue.get()
            if message is None:
                return
            with self._lock:
                webhook = self._webhook
            if webhook is not None:
                self._deliver(webhook, message)  # never raises: see below
            self._sleep(MIN_GAP)

    def _deliver(self, webhook: Secret, message: str) -> str | None:
        body = json.dumps(
            {"username": "altdock", "content": sanitize(message), "allowed_mentions": {"parse": []}}
        ).encode()
        for attempt in range(2):
            try:
                status, response = self._sender(webhook.reveal(), body)
            except ValidationError as exc:
                self.last_error = str(exc)
                return self.last_error
            except Exception:  # noqa: BLE001 - a misbehaving sender must not kill the worker
                status, response = 0, b""
            if status in (200, 204):
                self.last_error = None
                return None
            if status == 429 and attempt == 0:
                self._sleep(self._retry_after(response))
                continue
            self.last_error = describe(status)
            return self.last_error
        self.last_error = describe(429)
        return self.last_error

    @staticmethod
    def _retry_after(response: bytes) -> float:
        try:
            return min(max(float(json.loads(response).get("retry_after", 2.0)), 0.5), 10.0)
        except (ValueError, AttributeError, TypeError):
            return 2.0
