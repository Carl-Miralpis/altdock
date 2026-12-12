import json
import threading
from unittest import mock

import pytest

from altdock.alerts import AlertService, parse_webhook, post_webhook, sanitize
from altdock.errors import ValidationError
from altdock.security.redact import redact
from altdock.security.secret import Secret
from tests.test_hotkeys import wait_for

HOOK = "https://discord.com/api/webhooks/123456789012345678/abcdefghijklmnopqrstuvwxyz0123456789"


@pytest.mark.parametrize(
    "host", ["discord.com", "discordapp.com", "ptb.discord.com", "canary.discord.com"]
)
def test_genuine_webhook_addresses_are_accepted(host: str) -> None:
    url = HOOK.replace("discord.com", host)
    assert parse_webhook(f"  {url} ") == url


@pytest.mark.parametrize(
    "bad",
    [
        None,
        5,
        "",
        "   ",
        "not a url",
        HOOK.replace("https", "http"),
        HOOK.replace("discord.com", "evil.example"),
        HOOK.replace("discord.com", "discord.com.evil.example"),
        HOOK.replace("discord.com", "evildiscord.com"),
        HOOK.replace("discord.com", "user@discord.com"),
        HOOK.replace("discord.com", "discord.com:8443"),
        HOOK + "?wait=true",
        HOOK + "#x",
        HOOK.replace("/webhooks/", "/other/"),
        "https://discord.com/api/webhooks/1/short",
    ],
)
def test_anything_that_is_not_a_discord_webhook_is_refused(bad: object) -> None:
    with pytest.raises(ValidationError, match="Discord webhook URL"):
        parse_webhook(bad)


def test_messages_are_scrubbed_before_they_are_posted() -> None:
    cookie = "_|WARNING:-DO-NOT-SHARE-THIS.--Sharing-this-will-allow-someone-to-log-in|_ABC123"
    cleaned = sanitize(f"hello @everyone \x00 {cookie} {HOOK} " + "x" * 500)
    assert "@everyone" not in cleaned and "@\u200beveryone" in cleaned  # no pings
    assert "ABC123" not in cleaned and "webhooks/1234" not in cleaned and "\x00" not in cleaned
    assert len(cleaned) <= 300
    assert redact(f"error posting to {HOOK}") == "error posting to [REDACTED]"


def test_posting_goes_only_to_a_discord_webhook_and_never_follows_redirects() -> None:
    from altdock.alerts import _NoRedirect

    assert _NoRedirect().redirect_request() is None
    with pytest.raises(ValidationError):
        post_webhook("https://evil.example/api/webhooks/1/x", b"{}")  # refused before any request
    response = mock.MagicMock()
    response.__enter__.return_value.status = 204
    response.__enter__.return_value.read.return_value = b""
    opener = mock.MagicMock()
    opener.open.return_value = response
    with mock.patch("altdock.alerts.urllib.request.build_opener", return_value=opener) as build:
        assert post_webhook(HOOK, b'{"a":1}') == (204, b"")
    assert isinstance(build.call_args.args[0](), type(_NoRedirect()))
    request = opener.open.call_args.args[0]
    assert request.get_method() == "POST" and request.data == b'{"a":1}'
    assert request.get_header("Content-type") == "application/json"


class FakeDiscord:
    def __init__(self, *statuses: int) -> None:
        self.statuses = list(statuses) or [204]
        self.sent: list[tuple[str, dict]] = []
        self.event = threading.Event()

    def __call__(self, url: str, body: bytes) -> tuple[int, bytes]:
        self.sent.append((url, json.loads(body)))
        self.event.set()
        status = self.statuses.pop(0) if len(self.statuses) > 1 else self.statuses[0]
        return status, b'{"retry_after": 0.5}' if status == 429 else b""


def service(
    discord: FakeDiscord, *, enabled: bool = True, relaunch: bool = False, hook: bool = True
):
    clock = [0.0]
    sleeps: list[float] = []
    svc = AlertService(discord, sleep=sleeps.append, clock=lambda: clock[0])
    svc.configure(Secret(HOOK) if hook else None, enabled=enabled, relaunch=relaunch)
    return svc, clock, sleeps


def test_an_alert_is_a_plain_message_that_cannot_ping_anyone() -> None:
    discord = FakeDiscord()
    svc, _, _ = service(discord)
    svc.notify("stopped", "Alt_One was stopped: This account joined from another device.")
    assert discord.event.wait(2.0)
    svc.stop()
    url, payload = discord.sent[0]
    assert url == HOOK
    assert payload == {
        "username": "altdock",
        "content": "Alt_One was stopped: This account joined from another device.",
        "allowed_mentions": {"parse": []},
    }


def test_nothing_is_sent_when_alerts_are_off_or_no_webhook_is_saved_or_the_kind_is_unknown() -> (
    None
):
    for kwargs in ({"enabled": False}, {"hook": False}):
        discord = FakeDiscord()
        svc, _, _ = service(discord, **kwargs)
        svc.notify("stopped", "x")
        svc.stop()
        assert discord.sent == []
    discord = FakeDiscord()
    svc, _, _ = service(discord)
    svc.notify("mystery", "x")
    svc.stop()
    assert discord.sent == []


def test_relaunch_messages_are_only_sent_if_asked_for() -> None:
    quiet, loud = FakeDiscord(), FakeDiscord()
    for discord, relaunch in ((quiet, False), (loud, True)):
        svc, _, _ = service(discord, relaunch=relaunch)
        svc.notify("relaunch", "Alt_One dropped; relaunching.")
        svc.notify("gave_up", "Alt_One gave up.")
        svc.stop()
    assert [p["content"] for _, p in quiet.sent] == ["Alt_One gave up."]
    assert sorted(p["content"] for _, p in loud.sent) == [
        "Alt_One dropped; relaunching.",
        "Alt_One gave up.",
    ]


def test_the_same_message_is_not_repeated_within_a_minute() -> None:
    discord = FakeDiscord()
    svc, clock, _ = service(discord)
    svc.notify("expired", "Alt_One expired.")
    svc.notify("expired", "Alt_One expired.")
    clock[0] = 30
    svc.notify("expired", "Alt_One expired.")
    clock[0] = 100
    svc.notify("expired", "Alt_One expired.")  # a minute later it is news again
    svc.stop()
    assert len(discord.sent) == 2


def test_problems_with_discord_are_reported_in_plain_words() -> None:
    for status, words in (
        (404, "may have been deleted"),
        (0, "Could not reach Discord"),
        (500, "HTTP 500"),
    ):
        svc, _, _ = service(FakeDiscord(status))
        ok, message = svc.send_test()
        assert not ok and words in message and words in (svc.last_error or "")
    svc, _, _ = service(FakeDiscord(204))
    assert (
        svc.send_test() == (True, "Test message sent. Check your Discord channel.")
        and svc.last_error is None
    )
    assert service(FakeDiscord(), hook=False)[0].send_test() == (False, "Save a webhook first.")


def test_a_rate_limit_is_waited_out_once() -> None:
    svc, _, sleeps = service(FakeDiscord(429, 204))
    assert svc.send_test()[0] is True and sleeps == [0.5]  # waited as Discord asked, then succeeded
    svc, _, sleeps = service(FakeDiscord(429, 429))
    ok, message = svc.send_test()
    assert not ok and "rate limiting" in message  # but it does not loop forever


def test_a_flood_of_alerts_never_blocks_the_caller() -> None:
    gate = threading.Event()

    def stuck(url: str, body: bytes) -> tuple[int, bytes]:
        gate.wait(5)
        return 204, b""

    svc = AlertService(stuck, sleep=lambda s: None)
    svc.configure(Secret(HOOK), enabled=True, relaunch=True)
    for i in range(200):
        svc.notify("stopped", f"message {i}")  # returns at once even though Discord hangs
    gate.set()
    svc.stop()


def test_a_sender_that_misbehaves_does_not_break_alerts() -> None:
    calls: list[int] = []

    def broken(url: str, body: bytes) -> tuple[int, bytes]:
        calls.append(1)
        raise RuntimeError("boom")

    svc = AlertService(broken, sleep=lambda s: None)
    svc.configure(Secret(HOOK), enabled=True, relaunch=False)
    svc.notify("stopped", "one")
    svc.notify("expired", "two")
    assert wait_for(lambda: len(calls) == 2)  # the worker survived the first failure
    assert svc.last_error == "Could not reach Discord."
    svc.stop()


def test_stopping_never_hangs_when_discord_hangs_and_the_queue_is_full() -> None:
    import time

    gate = threading.Event()

    def stuck(url: str, body: bytes) -> tuple[int, bytes]:
        gate.wait(10)
        return 204, b""

    svc = AlertService(stuck, sleep=lambda s: None)
    svc.configure(Secret(HOOK), enabled=True, relaunch=True)
    for i in range(200):
        svc.notify("stopped", f"message {i}")
    start = time.monotonic()
    svc.stop()
    assert time.monotonic() - start < 6
    gate.set()


def test_update_alerts_are_delivered_even_without_the_relaunch_option() -> None:
    discord = FakeDiscord()
    svc, _, _ = service(discord, relaunch=False)
    svc.notify("update", "Roblox keeps closing every client.")
    svc.stop()
    assert [p["content"] for _, p in discord.sent] == ["Roblox keeps closing every client."]
