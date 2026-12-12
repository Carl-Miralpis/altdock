import http.server
import json
import threading
from typing import Any

import pytest

from altdock.auth.cdp import CdpConnection, fetch_browser_ws_path
from altdock.auth.ws import WebSocket
from altdock.errors import CdpError, WebSocketError
from tests.fake_ws import FakeWsServer


def _connect(server: FakeWsServer) -> CdpConnection:
    return CdpConnection(WebSocket("127.0.0.1", server.port, "/devtools/browser/abc"))


def _echo(server: FakeWsServer, req: dict[str, Any]) -> None:
    server.send_json({"id": req["id"], "result": {"echo": req["method"]}})


def test_handshake_and_call_round_trip() -> None:
    server = FakeWsServer(_echo)
    conn = _connect(server)
    assert conn.call("Test.hello") == {"echo": "Test.hello"}
    assert conn.call("Test.again") == {"echo": "Test.again"}
    assert server.request_path == "/devtools/browser/abc"
    conn.close()
    server.close()


def test_events_before_the_reply_are_ignored() -> None:
    def handler(server: FakeWsServer, req: dict[str, Any]) -> None:
        server.send_json({"method": "Some.event", "params": {}})
        server.send_json({"id": 999, "result": {"stale": True}})
        server.send_json({"id": req["id"], "result": {"ok": 1}})

    server = FakeWsServer(handler)
    conn = _connect(server)
    assert conn.call("X.y") == {"ok": 1}
    conn.close()
    server.close()


def test_large_message_uses_64_bit_length() -> None:
    def handler(server: FakeWsServer, req: dict[str, Any]) -> None:
        server.send_json({"id": req["id"], "result": {"blob": "x" * 200_000}})

    server = FakeWsServer(handler)
    conn = _connect(server)
    assert len(conn.call("Big.thing")["blob"]) == 200_000
    conn.close()
    server.close()


def test_large_request_is_masked_and_delivered() -> None:
    def handler(server: FakeWsServer, req: dict[str, Any]) -> None:
        server.send_json({"id": req["id"], "result": {"n": len(req["params"]["data"])}})

    server = FakeWsServer(handler)
    conn = _connect(server)
    assert conn.call("Big.in", {"data": "y" * 100_000}) == {"n": 100_000}
    conn.close()
    server.close()


def test_fragmented_messages_are_reassembled() -> None:
    def handler(server: FakeWsServer, req: dict[str, Any]) -> None:
        body = json.dumps({"id": req["id"], "result": {"v": "fragmented"}}).encode()
        third = len(body) // 3
        server.send_frame(0x1, body[:third], fin=False)
        server.send_frame(0x0, body[third : 2 * third], fin=False)
        server.send_frame(0x0, body[2 * third :], fin=True)

    server = FakeWsServer(handler)
    conn = _connect(server)
    assert conn.call("Frag.me") == {"v": "fragmented"}
    conn.close()
    server.close()


def test_server_ping_is_answered_with_pong() -> None:
    def handler(server: FakeWsServer, req: dict[str, Any]) -> None:
        server.send_frame(0x9, b"hi")
        _echo(server, req)

    server = FakeWsServer(handler)
    conn = _connect(server)
    conn.call("Ping.me")
    assert server.wait_for_pongs() == [b"hi"]
    conn.close()
    server.close()


def test_cdp_error_is_raised_with_message() -> None:
    def handler(server: FakeWsServer, req: dict[str, Any]) -> None:
        server.send_json({"id": req["id"], "error": {"code": -32000, "message": "nope"}})

    server = FakeWsServer(handler)
    conn = _connect(server)
    with pytest.raises(CdpError, match="nope"):
        conn.call("Bad.call")
    conn.close()
    server.close()


def test_close_frame_from_server_raises() -> None:
    def handler(server: FakeWsServer, req: dict[str, Any]) -> None:
        server.send_frame(0x8, b"")

    server = FakeWsServer(handler)
    conn = _connect(server)
    with pytest.raises(WebSocketError, match="closed"):
        conn.call("Any.thing")
    conn.close()
    server.close()


def test_bad_handshake_accept_key_is_rejected() -> None:
    server = FakeWsServer(_echo, bad_accept=True)
    with pytest.raises(WebSocketError, match="accept"):
        WebSocket("127.0.0.1", server.port, "/x")
    server.close()


def test_non_loopback_hosts_are_refused_before_connecting() -> None:
    with pytest.raises(WebSocketError, match="loopback"):
        WebSocket("example.com", 80, "/")
    with pytest.raises(WebSocketError, match="loopback"):
        WebSocket("192.168.1.10", 9222, "/")


def _serve_version(payload: bytes, status: int = 200) -> http.server.HTTPServer:
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            self.send_response(status)
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *args: object) -> None:
            pass

    httpd = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd


def test_fetch_browser_ws_path_parses_version_endpoint() -> None:
    body = json.dumps({"webSocketDebuggerUrl": "ws://127.0.0.1:1234/devtools/browser/abc-123"})
    httpd = _serve_version(body.encode())
    assert fetch_browser_ws_path(httpd.server_address[1]) == "/devtools/browser/abc-123"
    httpd.shutdown()


def test_fetch_browser_ws_path_rejects_odd_paths_and_errors() -> None:
    httpd = _serve_version(json.dumps({"webSocketDebuggerUrl": "ws://x/evil"}).encode())
    with pytest.raises(CdpError):
        fetch_browser_ws_path(httpd.server_address[1])
    httpd.shutdown()
    httpd = _serve_version(b"garbage")
    with pytest.raises(CdpError):
        fetch_browser_ws_path(httpd.server_address[1])
    httpd.shutdown()
    httpd = _serve_version(b"{}", status=500)
    with pytest.raises(CdpError):
        fetch_browser_ws_path(httpd.server_address[1])
    httpd.shutdown()


def test_fetch_browser_ws_path_when_nothing_is_listening() -> None:
    from altdock.auth.browser import free_loopback_port

    with pytest.raises(CdpError):
        fetch_browser_ws_path(free_loopback_port(), timeout=0.5)
