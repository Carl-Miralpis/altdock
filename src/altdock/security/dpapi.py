"""Windows DPAPI (current-user scope) behind a small, testable interface.

DPAPI ties the ciphertext to the signed-in Windows user, so a copied database file
is useless on another account or machine. It does *not* protect against malware that
already runs as the same user; see docs/THREAT_MODEL.md.

Only the standard library (``ctypes``) is used. The module imports cleanly on every
platform; constructing :class:`WindowsDpapi` off Windows raises
:class:`~altdock.errors.UnsupportedPlatformError`.
"""

from __future__ import annotations

import ctypes
import sys
from typing import Protocol

from altdock.errors import ProtectionError, UnsupportedPlatformError

CRYPTPROTECT_UI_FORBIDDEN = 0x1


class DataProtector(Protocol):
    """Anything that can encrypt/decrypt bytes bound to a local identity."""

    def protect(self, data: bytes, *, entropy: bytes = b"") -> bytes: ...

    def unprotect(self, blob: bytes, *, entropy: bytes = b"") -> bytes: ...


class _DataBlob(ctypes.Structure):
    """The Win32 DATA_BLOB structure."""

    _fields_ = [
        ("cbData", ctypes.c_uint32),
        ("pbData", ctypes.POINTER(ctypes.c_char)),
    ]


def _make_blob(data: bytes) -> tuple[_DataBlob, ctypes.Array[ctypes.c_char]]:
    """Wrap ``data`` in a DATA_BLOB. The returned buffer must outlive the blob."""
    buf = ctypes.create_string_buffer(data, max(len(data), 1))
    blob = _DataBlob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    return blob, buf


if sys.platform == "win32":

    class WindowsDpapi:
        """DataProtector backed by ``CryptProtectData`` / ``CryptUnprotectData``."""

        def __init__(self) -> None:
            crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            blob_ptr = ctypes.POINTER(_DataBlob)

            crypt32.CryptProtectData.argtypes = [
                blob_ptr,
                ctypes.c_wchar_p,
                blob_ptr,
                ctypes.c_void_p,
                ctypes.c_void_p,
                ctypes.c_uint32,
                blob_ptr,
            ]
            crypt32.CryptProtectData.restype = ctypes.c_int
            crypt32.CryptUnprotectData.argtypes = [
                blob_ptr,
                ctypes.c_void_p,
                blob_ptr,
                ctypes.c_void_p,
                ctypes.c_void_p,
                ctypes.c_uint32,
                blob_ptr,
            ]
            crypt32.CryptUnprotectData.restype = ctypes.c_int
            kernel32.LocalFree.argtypes = [ctypes.c_void_p]
            kernel32.LocalFree.restype = ctypes.c_void_p

            self._crypt32 = crypt32
            self._kernel32 = kernel32

        def protect(self, data: bytes, *, entropy: bytes = b"") -> bytes:
            # The *_buf locals keep the ctypes buffers alive for the duration of the call.
            in_blob, in_buf = _make_blob(data)
            ent_blob, ent_buf = _make_blob(entropy)
            out_blob = _DataBlob()
            ok = self._crypt32.CryptProtectData(
                ctypes.byref(in_blob),
                None,
                ctypes.byref(ent_blob) if entropy else None,
                None,
                None,
                CRYPTPROTECT_UI_FORBIDDEN,
                ctypes.byref(out_blob),
            )
            if not ok:
                raise ProtectionError(f"CryptProtectData failed (Win32 error {self._last()}).")
            return self._take(out_blob, wipe=False)

        def unprotect(self, blob: bytes, *, entropy: bytes = b"") -> bytes:
            in_blob, in_buf = _make_blob(blob)
            ent_blob, ent_buf = _make_blob(entropy)
            out_blob = _DataBlob()
            ok = self._crypt32.CryptUnprotectData(
                ctypes.byref(in_blob),
                None,
                ctypes.byref(ent_blob) if entropy else None,
                None,
                None,
                CRYPTPROTECT_UI_FORBIDDEN,
                ctypes.byref(out_blob),
            )
            if not ok:
                raise ProtectionError(f"CryptUnprotectData failed (Win32 error {self._last()}).")
            return self._take(out_blob, wipe=True)

        @staticmethod
        def _last() -> int:
            return ctypes.get_last_error()

        def _take(self, blob: _DataBlob, *, wipe: bool) -> bytes:
            """Copy a system-allocated output blob into bytes and free it."""
            try:
                return ctypes.string_at(blob.pbData, blob.cbData)
            finally:
                if wipe:
                    ctypes.memset(blob.pbData, 0, blob.cbData)
                self._kernel32.LocalFree(ctypes.cast(blob.pbData, ctypes.c_void_p))

else:

    class WindowsDpapi:
        """Placeholder so imports work off Windows; it cannot be instantiated."""

        def __init__(self) -> None:
            raise UnsupportedPlatformError("Windows DPAPI is only available on Windows.")

        def protect(self, data: bytes, *, entropy: bytes = b"") -> bytes:
            raise UnsupportedPlatformError("Windows DPAPI is only available on Windows.")

        def unprotect(self, blob: bytes, *, entropy: bytes = b"") -> bytes:
            raise UnsupportedPlatformError("Windows DPAPI is only available on Windows.")
