"""Guardrail: only specific, reviewed modules may import networking libraries.

Every exception is listed here with the exact libraries it may use and why. Anything new
that imports a network module fails this test until it is deliberately added.
"""

import ast
from pathlib import Path

from altdock.auth.roblox_api import ALLOWED_HOSTS

FORBIDDEN = {
    "socket",
    "ssl",
    "http",
    "urllib",
    "urllib3",
    "requests",
    "httpx",
    "aiohttp",
    "websockets",
    "ftplib",
    "smtplib",
    "telnetlib",
    "xmlrpc",
}

# module (relative to src/altdock) -> network libraries it is allowed to import
ALLOWED: dict[str, set[str]] = {
    "auth/ws.py": {"socket"},  # loopback-only WebSocket; non-loopback hosts are refused
    "auth/cdp.py": {"http", "urllib"},  # DevTools discovery on 127.0.0.1; urllib.parse only
    "auth/browser.py": {"socket"},  # find a free 127.0.0.1 port
    "auth/roblox_api.py": {"urllib"},  # HTTPS to ALLOWED_HOSTS only, no redirects
    "alerts.py": {"urllib"},  # Discord webhook only: see parse_webhook, no redirects, no cookies
    "servers.py": {"urllib"},  # urllib.parse only: reading a link, no network
    "connectivity.py": {"socket"},  # TCP connect to auth.roblox.com:443, nothing is sent
    "instance.py": {"http"},  # reopen a running UI: 127.0.0.1 only
    "webui.py": {"http", "urllib"},  # the UI's own 127.0.0.1-only server; urllib.parse only
}

SRC = Path(__file__).resolve().parent.parent / "src" / "altdock"


def _imports(path: Path) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            found.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            found.add(node.module.split(".")[0])
    return found


def test_only_reviewed_modules_import_network_libraries() -> None:
    offenders: dict[str, set[str]] = {}
    for path in SRC.rglob("*.py"):
        rel = path.relative_to(SRC).as_posix()
        bad = (_imports(path) & FORBIDDEN) - ALLOWED.get(rel, set())
        if bad:
            offenders[rel] = bad
    assert not offenders, f"Unreviewed network imports: {offenders}"


def test_allowed_modules_exist() -> None:
    for rel in ALLOWED:
        assert (SRC / rel).is_file(), f"{rel} is listed in ALLOWED but does not exist"


def test_the_only_roblox_hosts_are_on_the_allow_list() -> None:
    assert all(host.endswith(".roblox.com") for host in ALLOWED_HOSTS)
    # Any hard-coded https URL in the source must point at roblox.com. The one exception is
    # Discord webhook addresses, and only in the alert module and the log redaction.
    import re

    discord_files = {"alerts.py", "redact.py"}
    for path in SRC.rglob("*.py"):
        for url in re.findall(r"https?://[^\s\"'<>)]+", path.read_text(encoding="utf-8")):
            discord_ok = path.name in discord_files and "discord" in url
            ok = "roblox.com" in url or "127.0.0.1" in url or "{" in url or discord_ok
            assert ok, f"unexpected URL {url} in {path.name}"
