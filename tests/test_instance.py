import http.server
import json
import threading
from pathlib import Path

from altdock.instance import quit_existing, read_lock, remove_lock, reopen_existing, write_lock
from altdock.security.vault import Vault
from altdock.webui import UiServer
from tests.test_app import make_app
from tests.test_webui import Client


def serve(tmp_path: Path, vault: Vault) -> tuple[UiServer, threading.Thread]:
    app, _ = make_app(tmp_path, vault)
    server = UiServer(app)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread


def test_lock_file_roundtrip_and_validation(tmp_path: Path) -> None:
    assert read_lock(tmp_path) is None
    write_lock(tmp_path, 51234, "a-long-enough-secret")
    info = read_lock(tmp_path)
    assert info is not None and (info.port, info.secret) == (51234, "a-long-enough-secret")
    remove_lock(tmp_path)
    remove_lock(tmp_path)  # removing twice is fine
    assert read_lock(tmp_path) is None
    for bad in (
        "not json",
        '{"port": true, "secret": "a-long-enough"}',
        '{"port": 0, "secret": "a-long-enough"}',
        '{"port": 99999, "secret": "a-long-enough"}',
        '{"port": 5000, "secret": "short"}',
        "[]",
    ):
        (tmp_path / "ui.lock").write_text(bad)
        assert read_lock(tmp_path) is None


def test_a_second_launch_gets_a_fresh_one_time_link_from_the_running_server(
    tmp_path: Path, vault: Vault
) -> None:
    server, _ = serve(tmp_path, vault)
    try:
        old_url = server.url
        write_lock(tmp_path, server.port, server.reopen_secret)
        url = reopen_existing(tmp_path)
        assert url is not None and url.startswith(f"http://127.0.0.1:{server.port}/?boot=")
        assert url != old_url
        client = Client(server)
        assert client.request("GET", old_url.split(f":{server.port}")[1], cookie=False)[0] == 403
        assert client.request("GET", url.split(f":{server.port}")[1], cookie=False)[0] == 200
    finally:
        server.httpd.shutdown()
        server.close()


def test_a_wrong_secret_or_a_missing_server_means_nothing_is_running(
    tmp_path: Path, vault: Vault
) -> None:
    server, _ = serve(tmp_path, vault)
    try:
        write_lock(tmp_path, server.port, "the-wrong-secret-value")
        assert reopen_existing(tmp_path) is None
        port = server.port
    finally:
        server.httpd.shutdown()
        server.close()
    write_lock(tmp_path, port, "a-long-enough-secret")  # stale: nothing listens there now
    assert reopen_existing(tmp_path) is None


def test_a_server_that_answers_with_a_foreign_link_is_not_trusted(tmp_path: Path) -> None:
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802
            body = json.dumps({"url": "http://evil.example/steal"}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args: object) -> None:
            pass

    httpd = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        write_lock(tmp_path, httpd.server_address[1], "a-long-enough-secret")
        assert reopen_existing(tmp_path) is None
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_the_reopen_endpoint_needs_the_secret_and_the_right_host(
    tmp_path: Path, vault: Vault
) -> None:
    server, _ = serve(tmp_path, vault)
    try:
        client = Client(server)
        assert client.request("POST", "/reopen", cookie=False)[0] == 401
        wrong = {"X-Altdock-Reopen": "nope"}
        assert client.request("POST", "/reopen", headers=wrong, cookie=False)[0] == 401
        right = {"X-Altdock-Reopen": server.reopen_secret}
        assert client.request("POST", "/reopen", headers=right, cookie=False)[0] == 200
        bad_host = {**right, "Host": "evil.example"}
        assert client.request("POST", "/reopen", headers=bad_host, cookie=False)[0] == 403
    finally:
        server.httpd.shutdown()
        server.close()


def test_quit_stops_the_running_server_and_needs_the_secret(tmp_path: Path, vault: Vault) -> None:
    server, thread = serve(tmp_path, vault)
    try:
        client = Client(server)
        assert client.request("POST", "/quit", cookie=False)[0] == 401
        assert (
            client.request("POST", "/quit", headers={"X-Altdock-Reopen": "no"}, cookie=False)[0]
            == 401
        )
        assert thread.is_alive()
        write_lock(tmp_path, server.port, server.reopen_secret)
        assert quit_existing(tmp_path) is True
        thread.join(3)
        assert not thread.is_alive()
    finally:
        server.close()


def test_quit_with_nothing_running_is_false(tmp_path: Path) -> None:
    assert quit_existing(tmp_path) is False
    write_lock(tmp_path, 9, "a-long-enough-secret")  # stale lock: nobody listens on port 9
    assert quit_existing(tmp_path) is False
