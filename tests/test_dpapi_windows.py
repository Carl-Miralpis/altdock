"""Real DPAPI tests. They run only on Windows (CI's windows-latest job)."""

import sys

import pytest

from altdock.errors import ProtectionError, UnsupportedPlatformError
from altdock.security.dpapi import WindowsDpapi
from altdock.security.vault import default_vault

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="DPAPI needs Windows")


@windows_only
def test_dpapi_round_trip() -> None:
    dpapi = WindowsDpapi()
    blob = dpapi.protect(b"top secret", entropy=b"e")
    assert b"top secret" not in blob
    assert dpapi.unprotect(blob, entropy=b"e") == b"top secret"


@windows_only
def test_dpapi_wrong_entropy_fails() -> None:
    dpapi = WindowsDpapi()
    blob = dpapi.protect(b"top secret", entropy=b"right")
    with pytest.raises(ProtectionError):
        dpapi.unprotect(blob, entropy=b"wrong")


@windows_only
def test_default_vault_round_trip() -> None:
    vault = default_vault()
    assert vault.open(vault.seal("cookie-value")).reveal() == "cookie-value"


@pytest.mark.skipif(sys.platform == "win32", reason="only meaningful off Windows")
def test_dpapi_unavailable_off_windows() -> None:
    with pytest.raises(UnsupportedPlatformError):
        WindowsDpapi()
