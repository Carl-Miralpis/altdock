"""The vault turns secret strings into opaque, versioned blobs and back."""

from __future__ import annotations

from altdock.errors import ProtectionError, VaultError
from altdock.security.dpapi import DataProtector, WindowsDpapi
from altdock.security.secret import Secret

_PREFIX = b"AD1:"
# App-specific entropy gives domain separation: another program using DPAPI as the
# same user cannot decrypt altdock blobs by accident. It is not a secret.
DEFAULT_ENTROPY = b"altdock/v1/vault"


class Vault:
    """Seal and open secrets with a :class:`DataProtector`."""

    def __init__(self, protector: DataProtector, *, entropy: bytes = DEFAULT_ENTROPY) -> None:
        self._protector = protector
        self._entropy = entropy

    def seal(self, secret: str) -> bytes:
        """Encrypt ``secret`` into a blob safe to store in the database."""
        if not secret:
            raise VaultError("Refusing to seal an empty secret.")
        protected = self._protector.protect(secret.encode("utf-8"), entropy=self._entropy)
        return _PREFIX + protected

    def open(self, blob: bytes) -> Secret:
        """Decrypt a blob produced by :meth:`seal`."""
        if not blob.startswith(_PREFIX):
            raise VaultError("Unrecognised vault blob format.")
        try:
            raw = self._protector.unprotect(blob[len(_PREFIX) :], entropy=self._entropy)
        except ProtectionError as exc:
            raise VaultError(
                "Could not decrypt vault entry (different Windows user or machine, "
                "or corrupted data)."
            ) from exc
        try:
            return Secret(raw.decode("utf-8"))
        except UnicodeDecodeError as exc:
            raise VaultError("Vault entry decrypted to invalid text.") from exc


def default_vault() -> Vault:
    """Build the production vault (Windows DPAPI, current user)."""
    return Vault(WindowsDpapi())
