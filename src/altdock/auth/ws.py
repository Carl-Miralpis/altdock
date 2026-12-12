"""A minimal RFC 6455 WebSocket client, restricted to loopback addresses.

altdock only needs to talk to the Chromium DevTools endpoint it launched itself on
127.0.0.1, so this client refuses any other host. Keeping it in the standard library
means the project still has zero runtime dependencies.
"""

from __future__ import annotations

import base64
import hashlib
import os
import socket
import struct

from altdock.errors import WebSocketError

_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost"})
MAX_MESSAGE_BYTES = 32 * 1024 * 1024

OP_CONTINUATION = 0x0
OP_TEXT = 0x1
OP_BINARY = 0x2
OP_CLOSE = 0x8
OP_PING = 0x9
OP_PONG = 0xA


class WebSocket:
    """A connected client WebSocket. Not thread-safe."""

    def __init__(self, host: str, port: int, path: str, *, timeout: float = 10.0) -> None:
        if host not in LOOPBACK_HOSTS:
            raise WebSocketError("WebSocket connections are limited to loopback addresses.")
        self._buffer = b""
        self._closed = False
        try:
            self._sock = socket.create_connection((host, port), timeout=timeout)
        except OSError as exc:
            raise WebSocketError(f"Could not connect to {host}:{port}: {exc}") from exc
        try:
            self._handshake(host, port, path)
        except BaseException:
            self._sock.close()
            raise

    # -- public API ------------------------------------------------------

    def send_text(self, text: str) -> None:
        self._send_frame(OP_TEXT, text.encode("utf-8"))

    def recv_text(self) -> str:
        """Return the next complete text message, answering pings along the way."""
        parts: list[bytes] = []
        total = 0
        while True:
            fin, opcode, payload = self._read_frame()
            if opcode == OP_PING:
                self._send_frame(OP_PONG, payload)
                continue
            if opcode == OP_PONG:
                continue
            if opcode == OP_CLOSE:
                self._closed = True
                raise WebSocketError("The browser closed the connection.")
            if opcode == OP_BINARY:
                raise WebSocketError("Unexpected binary message.")
            if opcode == OP_TEXT:
                if parts:
                    raise WebSocketError("Protocol error: new message inside a fragmented one.")
            elif opcode != OP_CONTINUATION or not parts:
                raise WebSocketError("Protocol error: unexpected frame.")
            parts.append(payload)
            total += len(payload)
            if total > MAX_MESSAGE_BYTES:
                raise WebSocketError("Message too large.")
            if fin:
                try:
                    return b"".join(parts).decode("utf-8")
                except UnicodeDecodeError as exc:
                    raise WebSocketError("Message was not valid UTF-8.") from exc

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self._send_frame(OP_CLOSE, b"", force=True)
        except (OSError, WebSocketError):
            pass
        finally:
            self._sock.close()

    # -- internals -------------------------------------------------------

    def _handshake(self, host: str, port: int, path: str) -> None:
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        request = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {host}:{port}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n\r\n"
        )
        try:
            self._sock.sendall(request.encode("ascii"))
        except OSError as exc:
            raise WebSocketError(f"Handshake failed: {exc}") from exc

        while b"\r\n\r\n" not in self._buffer:
            if len(self._buffer) > 16384:
                raise WebSocketError("Handshake response too large.")
            self._fill()
        head, _, rest = self._buffer.partition(b"\r\n\r\n")
        self._buffer = rest

        lines = head.decode("latin-1").split("\r\n")
        if len(lines[0].split(" ", 2)) < 2 or lines[0].split(" ", 2)[1] != "101":
            raise WebSocketError(f"WebSocket upgrade refused: {lines[0]!r}")
        headers = {}
        for line in lines[1:]:
            name, _, value = line.partition(":")
            headers[name.strip().lower()] = value.strip()
        digest = hashlib.sha1((key + _GUID).encode("ascii")).digest()  # noqa: S324
        expected = base64.b64encode(digest).decode()
        if headers.get("sec-websocket-accept") != expected:
            raise WebSocketError("WebSocket handshake failed: bad accept key.")

    def _fill(self) -> None:
        try:
            chunk = self._sock.recv(65536)
        except OSError as exc:  # includes timeouts
            raise WebSocketError(f"Connection error: {exc}") from exc
        if not chunk:
            raise WebSocketError("Connection closed by the browser.")
        self._buffer += chunk

    def _recv_exact(self, count: int) -> bytes:
        while len(self._buffer) < count:
            self._fill()
        data, self._buffer = self._buffer[:count], self._buffer[count:]
        return data

    def _read_frame(self) -> tuple[bool, int, bytes]:
        b1, b2 = self._recv_exact(2)
        fin = bool(b1 & 0x80)
        opcode = b1 & 0x0F
        masked = bool(b2 & 0x80)
        length = b2 & 0x7F
        if length == 126:
            (length,) = struct.unpack("!H", self._recv_exact(2))
        elif length == 127:
            (length,) = struct.unpack("!Q", self._recv_exact(8))
        if length > MAX_MESSAGE_BYTES:
            raise WebSocketError("Frame too large.")
        mask = self._recv_exact(4) if masked else b""
        payload = self._recv_exact(length)
        if masked:
            payload = bytes(b ^ mask[i & 3] for i, b in enumerate(payload))
        return fin, opcode, payload

    def _send_frame(self, opcode: int, payload: bytes, *, force: bool = False) -> None:
        if self._closed and not force:
            raise WebSocketError("The connection is closed.")
        length = len(payload)
        header = bytes([0x80 | opcode])
        if length < 126:
            header += bytes([0x80 | length])
        elif length < 65536:
            header += bytes([0x80 | 126]) + struct.pack("!H", length)
        else:
            header += bytes([0x80 | 127]) + struct.pack("!Q", length)
        mask = os.urandom(4)
        masked = bytes(b ^ mask[i & 3] for i, b in enumerate(payload))
        try:
            self._sock.sendall(header + mask + masked)
        except OSError as exc:
            raise WebSocketError(f"Send failed: {exc}") from exc
