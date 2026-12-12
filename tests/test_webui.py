import http.client
import json
import threading
import time
from pathlib import Path

import pytest

from altdock.security.vault import Vault
from altdock.storage.accounts import AccountRepository
from altdock.storage.db import connect
from altdock.webui import COOKIE_NAME, UiServer
from tests.conftest import FAKE_COOKIE
from tests.test_app import add_account, make_app


class Client:
    """A bare http.client wrapper that keeps the session cookie like a browser would."""

    def __init__(self, server: UiServer) -> None:
        self.server = server
        self.cookie: str | None = None

    def request(
        self,
        method: str,
        path: str,
        body: object | None = None,
        *,
        headers: dict[str, str] | None = None,
        cookie: bool = True,
        raw: bytes | None = None,
    ) -> tuple[int, dict[str, str], bytes]:
        conn = http.client.HTTPConnection("127.0.0.1", self.server.port, timeout=5)
        sent = dict(headers or {})
        if cookie and self.cookie:
            sent["Cookie"] = f"{COOKIE_NAME}={self.cookie}"
        data = raw
        if body is not None:
            data = json.dumps(body).encode()
            sent.setdefault("Content-Type", "application/json")
        conn.request(method, path, body=data, headers=sent)
        response = conn.getresponse()
        payload = response.read()
        result = (response.status, {k.lower(): v for k, v in response.getheaders()}, payload)
        conn.close()
        return result

    def login(self) -> None:
        status, headers, _ = self.request("GET", f"/?boot={self.server._boot_code}", cookie=False)
        assert status == 200
        self.cookie = headers["set-cookie"].split(";")[0].split("=", 1)[1]

    def json(self, method: str, path: str, body: object | None = None) -> tuple[int, dict]:
        sent = {} if body is None and method == "POST" else body  # the page always sends JSON
        status, _, payload = self.request(method, path, sent)
        return status, json.loads(payload)


@pytest.fixture
def ui(tmp_path: Path, vault: Vault):  # type: ignore[no-untyped-def]
    app, _ = make_app(tmp_path, vault)
    add_account(app, vault, tmp_path)
    server = UiServer(app)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server, Client(server), app, thread
    server.httpd.shutdown()
    server.close()


def test_the_server_only_binds_to_loopback(tmp_path: Path, vault: Vault) -> None:
    app, _ = make_app(tmp_path, vault)
    for host in ("0.0.0.0", "", "192.168.1.5", "localhost"):
        with pytest.raises(ValueError):
            UiServer(app, host=host)


def test_nothing_is_served_without_the_bootstrap_code(ui) -> None:  # type: ignore[no-untyped-def]
    _, client, _, _ = ui
    assert client.request("GET", "/", cookie=False)[0] == 403
    assert client.request("GET", "/?boot=wrong", cookie=False)[0] == 403
    assert client.request("GET", "/api/state", cookie=False)[0] == 401
    assert client.request("GET", "/static/app.js", cookie=False)[0] == 401


def test_the_bootstrap_code_works_once_and_sets_a_strict_httponly_cookie(ui) -> None:  # type: ignore[no-untyped-def]
    server, client, _, _ = ui
    status, headers, body = client.request("GET", f"/?boot={server._boot_code}", cookie=False)
    assert status == 200 and b"altdock" in body
    cookie = headers["set-cookie"]
    assert "HttpOnly" in cookie and "SameSite=Strict" in cookie
    assert client.request("GET", f"/?boot={server._boot_code}", cookie=False)[0] == 403  # reused
    client.cookie = cookie.split(";")[0].split("=", 1)[1]
    assert client.request("GET", "/")[0] == 200  # a page reload keeps working via the cookie


def test_an_expired_bootstrap_code_is_refused(ui) -> None:  # type: ignore[no-untyped-def]
    server, client, _, _ = ui
    server._boot_expires = time.monotonic() - 1
    assert client.request("GET", f"/?boot={server._boot_code}", cookie=False)[0] == 403


def test_a_wrong_cookie_or_host_is_refused(ui) -> None:  # type: ignore[no-untyped-def]
    _, client, _, _ = ui
    client.login()
    assert client.json("GET", "/api/state")[0] == 200
    client.cookie = "not-the-token"
    assert client.request("GET", "/api/state")[0] == 401
    client.login = lambda: None  # type: ignore[method-assign]
    good = Client(ui[0])
    good.cookie = None
    status, _, _ = good.request("GET", "/", headers={"Host": "evil.example"}, cookie=False)
    assert status == 403  # DNS-rebinding style request


def test_a_wrong_host_is_refused_even_with_a_valid_session(ui) -> None:  # type: ignore[no-untyped-def]
    _, client, _, _ = ui
    client.login()
    status, _, _ = client.request("GET", "/api/state", headers={"Host": "evil.example:80"})
    assert status == 403


def test_state_endpoint_returns_accounts_without_secrets(ui) -> None:  # type: ignore[no-untyped-def]
    _, client, _, _ = ui
    client.login()
    status, _, body = client.request("GET", "/api/state")
    text = body.decode()
    assert status == 200 and "Alt_One" in text
    assert "FAKEFAKEFAKE" not in text and "pw-secret" not in text


def test_responses_carry_security_headers_and_no_cors(ui) -> None:  # type: ignore[no-untyped-def]
    _, client, _, _ = ui
    client.login()
    _, headers, _ = client.request("GET", "/api/state")
    assert "default-src 'self'" in headers["content-security-policy"]
    assert headers["x-content-type-options"] == "nosniff" and headers["cache-control"] == "no-store"
    assert not any(k.startswith("access-control-") for k in headers)


def test_posts_must_be_small_json(ui) -> None:  # type: ignore[no-untyped-def]
    server, client, _, _ = ui
    client.login()
    assert (
        client.request(
            "POST",
            "/api/settings",
            raw=b"fps=20",
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )[0]
        == 415
    )
    assert (
        client.request("POST", "/api/settings", raw=b"{}", headers={"Content-Type": "text/plain"})[
            0
        ]
        == 415
    )
    assert (
        client.request(
            "POST", "/api/settings", raw=b"{nope", headers={"Content-Type": "application/json"}
        )[0]
        == 400
    )
    assert (
        client.request(
            "POST", "/api/settings", raw=b"[1]", headers={"Content-Type": "application/json"}
        )[0]
        == 400
    )
    conn = http.client.HTTPConnection("127.0.0.1", server.port, timeout=5)
    conn.putrequest("POST", "/api/settings")
    conn.putheader("Content-Type", "application/json")
    conn.putheader("Content-Length", "70000")  # larger than the limit, refused before reading
    conn.putheader("Cookie", f"{COOKIE_NAME}={client.cookie}")
    conn.endheaders()
    assert conn.getresponse().status == 413
    conn.close()


def test_settings_and_validation_errors_over_http(ui) -> None:  # type: ignore[no-untyped-def]
    _, client, _, _ = ui
    client.login()
    status, data = client.json("POST", "/api/settings", {"place_id": 555, "fps": 25})
    assert status == 200 and data["place_id"] == 555 and data["fps"] == 25
    status, data = client.json("POST", "/api/settings", {"fps": 0})
    assert status == 400 and "FPS cap" in data["error"]
    status, data = client.json("POST", "/api/run/start", {"account_ids": [1]})
    assert status == 400 and "Place ID" in data["error"]
    assert client.json("POST", "/api/accounts/999/check")[0] == 404


def test_check_remove_and_event_endpoints(ui) -> None:  # type: ignore[no-untyped-def]
    _, client, app, _ = ui
    client.login()
    status, data = client.json("POST", "/api/accounts/1/check")
    assert status == 200 and data["ok"]
    app.emit("hello")
    status, data = client.json("GET", "/api/events?since=0")
    assert status == 200 and data["lines"][-1]["text"] == "hello"
    assert client.json("POST", "/api/accounts/1/remove")[0] == 200
    assert client.json("GET", "/api/state")[1]["accounts"] == []


def test_unknown_routes_and_static_traversal_are_404(ui) -> None:  # type: ignore[no-untyped-def]
    _, client, _, _ = ui
    client.login()
    assert client.request("GET", "/nope")[0] == 404
    assert client.request("GET", "/api/nope")[0] == 404
    assert client.request("GET", "/static/../app.py")[0] == 404
    assert client.request("GET", "/static/secret.txt")[0] == 404
    assert client.request("GET", "/static/app.js")[0] == 200
    status, headers, body = client.request("GET", "/static/icon.png")
    assert status == 200 and headers["content-type"] == "image/png" and body[:4] == b"\x89PNG"
    assert client.request("GET", "/static/style.css")[0] == 200


def test_shutdown_endpoint_stops_the_server(ui) -> None:  # type: ignore[no-untyped-def]
    _, client, _, thread = ui
    client.login()
    assert client.json("POST", "/api/shutdown")[0] == 200
    thread.join(3)
    assert not thread.is_alive()


def test_the_page_has_no_inline_script_and_the_script_never_uses_innerhtml() -> None:
    from altdock.webui import _read_static

    html = _read_static("index.html").decode()
    js = _read_static("app.js").decode()
    assert '<script src="/static/app.js"></script>' in html
    assert "<script>" not in html and " onclick=" not in html and " style=" not in html
    assert "innerHTML" not in js and "outerHTML" not in js and "eval(" not in js


def test_static_files_fall_back_to_the_package_folder_when_resources_fail() -> None:
    from unittest import mock

    from altdock.webui import _read_static

    with mock.patch(
        "altdock.webui.resources.files", side_effect=ModuleNotFoundError("altdock.web")
    ):
        assert b"altdock" in _read_static("index.html")


def test_window_action_routes(ui) -> None:  # type: ignore[no-untyped-def]
    _, client, _, _ = ui
    client.login()
    status, data = client.json("POST", "/api/windows/tile")
    assert status == 400 and "Windows" in data["error"] or status == 200  # no Windows API here
    assert client.json("POST", "/api/windows/explode")[0] == 404
    assert client.request("GET", "/api/windows/tile")[0] == 404
    status, _, _ = client.request(
        "POST",
        "/api/windows/tile",
        cookie=False,
        raw=b"{}",
        headers={"Content-Type": "application/json"},
    )
    assert status == 401


def test_state_includes_the_hotkey_view_and_settings_accept_hotkeys(ui) -> None:  # type: ignore[no-untyped-def]
    _, client, _, _ = ui
    client.login()
    hotkeys = client.json("GET", "/api/state")[1]["hotkeys"]
    assert hotkeys["enabled"] is True and hotkeys["bindings"]["tile"]["binding"] == "Ctrl+Alt+T"
    status, data = client.json("POST", "/api/settings", {"hotkeys": {"tile": "ctrl+shift+t"}})
    assert status == 200 and data["hotkeys"]["tile"] == "Ctrl+Shift+T"
    assert client.json("POST", "/api/settings", {"hotkeys": {"tile": "T"}})[0] == 400


def test_autostart_and_server_routes(ui) -> None:  # type: ignore[no-untyped-def]
    _, client, _, _ = ui
    client.login()
    assert "autostart" in client.json("GET", "/api/state")[1]
    status, data = client.json("POST", "/api/autostart", {"enabled": "yes"})
    assert status == 400 and "true or false" in data["error"]
    status, data = client.json("POST", "/api/settings", {"server_mode": "same"})
    assert status == 200 and data["server_mode"] == "same"
    assert client.json("POST", "/api/settings", {"server_mode": "nowhere"})[0] == 400
    status, data = client.json(
        "POST", "/api/run/start", {"account_ids": [1], "place_id": 5, "server_mode": "private"}
    )
    assert status == 400 and "private server link" in data["error"]


def test_alert_routes_validate_and_never_echo_the_webhook(ui) -> None:  # type: ignore[no-untyped-def]
    _, client, _, _ = ui
    client.login()
    status, data = client.json("POST", "/api/alerts", {"webhook": "https://evil.example/x"})
    assert status == 400 and "Discord webhook URL" in data["error"]
    hook = (
        "https://discord.com/api/webhooks/123456789012345678/abcdefghijklmnopqrstuvwxyz0123456789"
    )
    status, data = client.json("POST", "/api/alerts", {"webhook": hook})
    assert status == 200 and data["has_webhook"] is True and "discord.com" not in json.dumps(data)
    state = client.json("GET", "/api/state")[1]
    assert state["alerts"]["has_webhook"] is True and "abcdefgh" not in json.dumps(state)
    status, data = client.json("POST", "/api/alerts/test", {})  # real sender is blocked off-network
    assert status == 200 and data["ok"] in (True, False)
    assert (
        client.json("POST", "/api/settings", {"alerts_enabled": True})[1]["alerts_enabled"] is True
    )


def test_an_avatar_is_served_as_a_cacheable_png_only_to_the_signed_in_page(
    tmp_path: Path, vault: Vault
) -> None:
    png = b"\x89PNG\r\n\x1a\nimage"
    app, _ = make_app(tmp_path, vault, fetch_avatar=lambda user_id: png if user_id == 9 else None)
    conn = connect(tmp_path / "app.db")
    repo = AccountRepository(conn, vault)
    with_avatar = repo.add("Has_Avatar", cookie=FAKE_COOKIE, roblox_user_id=9).id
    without = repo.add("No_Avatar", cookie=FAKE_COOKIE, roblox_user_id=10).id
    conn.close()
    server = UiServer(app)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        client = Client(server)
        assert client.request("GET", f"/api/avatars/{with_avatar}", cookie=False)[0] == 401
        client.login()
        status, headers, body = client.request("GET", f"/api/avatars/{with_avatar}")
        assert (status, body) == (200, png)
        assert headers["content-type"] == "image/png" and "max-age" in headers["cache-control"]
        assert client.request("GET", f"/api/avatars/{without}")[0] == 404
        assert client.request("GET", "/api/avatars/999")[0] == 404
        assert client.request("GET", "/api/avatars/abc")[0] == 404
    finally:
        server.httpd.shutdown()
        server.close()


def test_the_account_order_can_be_saved_through_the_page(ui) -> None:  # type: ignore[no-untyped-def]
    _, client, app, _ = ui
    client.login()
    account_id = app.accounts_view()[0]["id"]
    assert client.json("POST", "/api/accounts/order", {"ids": [account_id]}) == (200, {"ok": True})
    assert client.json("POST", "/api/accounts/order", {"ids": "nope"})[0] == 400
    assert client.json("POST", "/api/accounts/order", {"ids": [account_id, account_id]})[0] == 400
