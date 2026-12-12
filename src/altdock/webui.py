"""A tiny local web server for the desktop UI (standard library only, loopback only).

Security model, because this is a server that can start and stop things:

* It binds to 127.0.0.1 only, on a random port.
* Opening the UI uses a one-time bootstrap code (valid once, for a few minutes). The server
  answers it with an HttpOnly, SameSite=Strict session cookie, so the long-lived token is
  never in a URL, a command line, or readable by page scripts.
* Every request must carry the right ``Host`` header (blocks DNS-rebinding), and every request
  except the bootstrap page must carry the session cookie.
* Mutations must be ``application/json`` with a small body (blocks cross-site form posts).
* There is no CORS, and no endpoint returns a cookie, password or ticket.
"""

from __future__ import annotations

import hmac
import json
import re
import secrets
import subprocess  # noqa: S404
import sys
import threading
import time
import webbrowser
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from altdock.app import AppService
from altdock.auth.browser import find_browser
from altdock.errors import AccountNotFoundError, AltDockError
from altdock.processes import NO_WINDOW

COOKIE_NAME = "altdock_session"
MAX_BODY_BYTES = 64 * 1024
BOOT_LIFETIME = 300.0
STATIC_FILES = {"app.js": "text/javascript", "style.css": "text/css", "icon.png": "image/png"}
_ACCOUNT_ROUTE = re.compile(r"/api/accounts/(\d{1,10})/(check|remove)")
_AVATAR_ROUTE = re.compile(r"/api/avatars/(\d{1,10})")
_WINDOW_ROUTE = re.compile(r"/api/windows/(tile|cascade|minimize|restore|next|gather)")
_CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
    "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
)


class UiServer:
    def __init__(self, app: AppService, *, host: str = "127.0.0.1", port: int = 0) -> None:
        if host != "127.0.0.1":
            raise ValueError("The UI server only binds to 127.0.0.1.")
        self.app = app
        self._token = secrets.token_urlsafe(32)
        self._boot_code = secrets.token_urlsafe(16)
        self._boot_expires = time.monotonic() + BOOT_LIFETIME
        self._boot_used = False
        self._boot_lock = threading.Lock()
        self.reopen_secret = secrets.token_urlsafe(24)
        self.httpd = ThreadingHTTPServer((host, port), _make_handler(self))
        self.httpd.daemon_threads = True
        self.port: int = self.httpd.server_address[1]
        self.allowed_hosts = {f"127.0.0.1:{self.port}", f"localhost:{self.port}"}

    @property
    def url(self) -> str:
        """The one-time URL that opens the UI."""
        return f"http://127.0.0.1:{self.port}/?boot={self._boot_code}"

    def consume_boot(self, code: str) -> bool:
        with self._boot_lock:
            valid = (
                not self._boot_used
                and time.monotonic() < self._boot_expires
                and hmac.compare_digest(code.encode(), self._boot_code.encode())
            )
            if valid:
                self._boot_used = True
            return valid

    def new_boot_url(self) -> str:
        """Replace the bootstrap code with a fresh one-time code and return its link."""
        with self._boot_lock:
            self._boot_code = secrets.token_urlsafe(16)
            self._boot_used = False
            self._boot_expires = time.monotonic() + BOOT_LIFETIME
        return self.url

    def reopen_ok(self, value: str | None) -> bool:
        expected = self.reopen_secret.encode()
        return value is not None and hmac.compare_digest(value.encode(), expected)

    def token_ok(self, value: str | None) -> bool:
        return value is not None and hmac.compare_digest(value.encode(), self._token.encode())

    def cookie_header(self) -> str:
        return f"{COOKIE_NAME}={self._token}; HttpOnly; SameSite=Strict; Path=/"

    def serve_forever(self) -> None:
        self.httpd.serve_forever(poll_interval=0.25)

    def request_shutdown(self) -> None:
        threading.Thread(target=self.httpd.shutdown, daemon=True).start()

    def close(self) -> None:
        self.httpd.server_close()


def _read_static(name: str) -> bytes:
    try:
        return resources.files("altdock.web").joinpath(name).read_bytes()
    except (ModuleNotFoundError, FileNotFoundError, OSError):
        # e.g. a packaged exe where the data files sit next to the bundled code
        base = Path(getattr(sys, "_MEIPASS", Path(__file__).parent.parent))
        for candidate in (base / "altdock" / "web" / name, Path(__file__).parent / "web" / name):
            if candidate.is_file():
                return candidate.read_bytes()
        raise


def _make_handler(ui: UiServer) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        server_version = "altdock"
        sys_version = ""

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return  # request lines are not logged

        # -- plumbing ------------------------------------------------------

        def _send(
            self, status: int, body: bytes, content_type: str, extra: dict[str, str] | None = None
        ) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            if not extra or "Cache-Control" not in extra:
                self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy", _CSP)
            for key, value in (extra or {}).items():
                self.send_header(key, value)
            self.end_headers()
            self.wfile.write(body)

        def _json(self, status: int, payload: Any) -> None:
            self._send(status, json.dumps(payload).encode(), "application/json")

        def _text(self, status: int, text: str) -> None:
            self._send(status, text.encode(), "text/plain; charset=utf-8")

        def _authorized(self) -> bool:
            jar: SimpleCookie = SimpleCookie()
            try:
                jar.load(self.headers.get("Cookie", ""))
            except Exception:  # noqa: BLE001 - a malformed cookie header simply isn't authorized
                return False
            morsel = jar.get(COOKIE_NAME)
            return ui.token_ok(morsel.value if morsel else None)

        def _body(self) -> dict[str, Any] | None:
            """The JSON body, or ``None`` after having already sent an error response."""
            if not self.headers.get("Content-Type", "").lower().startswith("application/json"):
                self._json(415, {"error": "Requests must be application/json."})
                return None
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                length = -1
            if length < 0 or length > MAX_BODY_BYTES:
                self._json(413, {"error": "Request body too large."})
                return None
            try:
                data = json.loads(self.rfile.read(length) or b"{}")
            except ValueError:
                self._json(400, {"error": "Invalid JSON."})
                return None
            if not isinstance(data, dict):
                self._json(400, {"error": "Expected a JSON object."})
                return None
            return data

        # -- routing -------------------------------------------------------

        def do_GET(self) -> None:  # noqa: N802
            self._dispatch("GET")

        def do_POST(self) -> None:  # noqa: N802
            self._dispatch("POST")

        def _dispatch(self, method: str) -> None:
            try:
                if self.headers.get("Host") not in ui.allowed_hosts:
                    self._text(403, "Forbidden")
                    return
                parts = urlsplit(self.path)
                if method == "GET" and parts.path == "/":
                    self._index(parts.query)
                    return
                if method == "POST" and parts.path == "/reopen":
                    self._reopen()
                    return
                if method == "POST" and parts.path == "/quit":
                    self._quit()
                    return
                if not self._authorized():
                    self._json(401, {"error": "Not authorized. Open altdock from its shortcut."})
                    return
                if method == "GET" and parts.path.startswith("/static/"):
                    name = parts.path.removeprefix("/static/")
                    if name in STATIC_FILES:
                        self._send(200, _read_static(name), STATIC_FILES[name])
                        return
                if parts.path.startswith("/api/"):
                    self._api(method, parts.path, parts.query)
                    return
                self._json(404, {"error": "Not found."})
            except (BrokenPipeError, ConnectionError):
                return
            except Exception:  # noqa: BLE001 - never send internals to the client
                self._json(500, {"error": "Internal error."})

        def _reopen(self) -> None:
            """Hand a second ``altdock ui`` a fresh one-time link (it must know the secret)."""
            if not ui.reopen_ok(self.headers.get("X-Altdock-Reopen")):
                self._json(401, {"error": "Not authorized."})
                return
            self._json(200, {"url": ui.new_boot_url()})

        def _quit(self) -> None:
            """Let ``altdock quit`` stop a running altdock (it needs the same secret as reopen)."""
            if not ui.reopen_ok(self.headers.get("X-Altdock-Reopen")):
                self._json(401, {"error": "Not authorized."})
                return
            ui.app.stop_run()
            self._json(200, {"ok": True})
            ui.request_shutdown()

        def _index(self, query: str) -> None:
            code = parse_qs(query).get("boot", [""])[0]
            if code and ui.consume_boot(code):
                self._send(
                    200,
                    _read_static("index.html"),
                    "text/html; charset=utf-8",
                    {"Set-Cookie": ui.cookie_header()},
                )
            elif self._authorized():
                self._send(200, _read_static("index.html"), "text/html; charset=utf-8")
            else:
                self._text(403, "Open altdock from its Start menu shortcut.")

        def _api(self, method: str, path: str, query: str) -> None:
            app = ui.app
            try:
                if method == "GET" and path == "/api/state":
                    self._json(200, app.state())
                elif method == "GET" and _AVATAR_ROUTE.fullmatch(path):
                    match = _AVATAR_ROUTE.fullmatch(path)
                    assert match is not None  # noqa: S101 - just matched above
                    image = app.avatar_png(int(match.group(1)))
                    if image is None:
                        self._json(404, {"error": "No avatar available."})
                    else:  # public picture, safe to keep in the browser for a while
                        cache = {"Cache-Control": "private, max-age=3600"}
                        self._send(200, image, "image/png", cache)
                elif method == "GET" and path == "/api/events":
                    raw = parse_qs(query).get("since", ["0"])[0]
                    self._json(200, app.events_since(int(raw) if raw.isdigit() else 0))
                elif method == "POST":
                    body = self._body()
                    if body is not None:
                        self._post(app, path, body)
                else:
                    self._json(404, {"error": "Not found."})
            except AccountNotFoundError as exc:
                self._json(404, {"error": str(exc)})
            except AltDockError as exc:
                self._json(400, {"error": str(exc)})

        def _post(self, app: AppService, path: str, body: dict[str, Any]) -> None:
            account = _ACCOUNT_ROUTE.fullmatch(path)
            if account:
                account_id, action = int(account.group(1)), account.group(2)
                if action == "check":
                    self._json(200, app.check_session(account_id))
                else:
                    app.remove_account(account_id)
                    self._json(200, {"ok": True})
            elif path == "/api/accounts/order":
                self._json(200, app.set_account_order(body.get("ids")))
            elif _WINDOW_ROUTE.fullmatch(path):
                match = _WINDOW_ROUTE.fullmatch(path)
                assert match is not None  # noqa: S101 - just matched above
                self._json(200, app.window_action(match.group(1)))
            elif path == "/api/autostart":
                self._json(200, app.set_autostart(body.get("enabled")))
            elif path == "/api/alerts":
                self._json(200, app.set_webhook(body.get("webhook")))
            elif path == "/api/alerts/test":
                self._json(200, app.test_alert())
            elif path == "/api/login/start":
                app.start_login()
                self._json(200, {"ok": True})
            elif path == "/api/run/start":
                app.start_run(
                    body.get("account_ids", []),
                    body.get("place_id"),
                    keepalive_minutes=body.get("keepalive_minutes", 8),
                    keepalive_action=body.get("keepalive_action"),
                    leave_running=bool(body.get("leave_running", False)),
                    server_mode=body.get("server_mode"),
                    private_server=body.get("private_server"),
                )
                self._json(200, {"ok": True})
            elif path == "/api/run/stop":
                app.stop_run()
                self._json(200, {"ok": True})
            elif path == "/api/settings":
                self._json(200, app.set_settings(body))
            elif path == "/api/lowres":
                result = app.lowres(
                    body.get("fps"),
                    potato=bool(body.get("potato", False)),
                    restore=bool(body.get("restore", False)),
                )
                self._json(200, result)
            elif path == "/api/shutdown":
                app.stop_run()
                self._json(200, {"ok": True})
                ui.request_shutdown()
            else:
                self._json(404, {"error": "Not found."})

    return Handler


def open_app_window(url: str, profile_dir: Path) -> None:
    """Open the UI in its own app-style window (Edge/Chrome ``--app``), else the browser."""
    try:
        exe = find_browser()
    except AltDockError:
        webbrowser.open(url)
        return
    profile_dir.mkdir(parents=True, exist_ok=True)
    subprocess.Popen(  # noqa: S603
        [
            str(exe),
            f"--app={url}",
            f"--user-data-dir={profile_dir}",
            "--no-first-run",
            "--no-default-browser-check",
            "--window-size=1100,780",
        ],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=NO_WINDOW,
    )
