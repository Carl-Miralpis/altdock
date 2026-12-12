"""A scriptable fake WebSocket/DevTools server for testing the client."""

from __future__ import annotations

import base64
import hashlib
import json
import socket
import struct
import threading
import time
from collections.abc import Callable
from typing import Any

_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
Handler = Callable[["FakeWsServer", dict[str, Any]], None]


def _recv_exact(sock: socket.socket, count: int) -> bytes:
    data = b""
    while len(data) < count:
        chunk = sock.recv(count - len(data))
        if not chunk:
            raise ConnectionError("closed")
        data += chunk
    return data


class FakeWsServer:
    def __init__(self, handler: Handler, *, bad_accept: bool = False) -> None:
        self._handler = handler
        self._bad_accept = bad_accept
        self.pongs: list[bytes] = []
        self.request_path = ""
        self._listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._listener.bind(("127.0.0.1", 0))
        self._listener.listen(1)
        self.port: int = self._listener.getsockname()[1]
        self._conn: socket.socket | None = None
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    # -- server-side helpers used by handlers --------------------------------

    def send_frame(self, opcode: int, payload: bytes, *, fin: bool = True) -> None:
        assert self._conn is not None
        header = bytes([(0x80 if fin else 0) | opcode])
        n = len(payload)
        if n < 126:
            header += bytes([n])
        elif n < 65536:
            header += bytes([126]) + struct.pack("!H", n)
        else:
            header += bytes([127]) + struct.pack("!Q", n)
        self._conn.sendall(header + payload)

    def send_json(self, obj: dict[str, Any]) -> None:
        self.send_frame(0x1, json.dumps(obj).encode())

    # -- internals ----------------------------------------------------------

    def _run(self) -> None:
        try:
            conn, _ = self._listener.accept()
        except OSError:
            return
        self._conn = conn
        try:
            request = b""
            while b"\r\n\r\n" not in request:
                request += conn.recv(4096)
            text = request.decode()
            self.request_path = text.split(" ")[1]
            key = next(
                line.split(":", 1)[1].strip()
                for line in text.split("\r\n")
                if line.lower().startswith("sec-websocket-key")
            )
            digest = hashlib.sha1((key + _GUID).encode()).digest()  # noqa: S324
            accept = base64.b64encode(digest).decode()
            if self._bad_accept:
                accept = "AAAA"
            conn.sendall(
                (
                    "HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n"
                    f"Connection: Upgrade\r\nSec-WebSocket-Accept: {accept}\r\n\r\n"
                ).encode()
            )
            while True:
                b1, b2 = _recv_exact(conn, 2)
                opcode = b1 & 0x0F
                length = b2 & 0x7F
                if length == 126:
                    (length,) = struct.unpack("!H", _recv_exact(conn, 2))
                elif length == 127:
                    (length,) = struct.unpack("!Q", _recv_exact(conn, 8))
                mask = _recv_exact(conn, 4)  # clients MUST mask
                payload = bytes(b ^ mask[i & 3] for i, b in enumerate(_recv_exact(conn, length)))
                if opcode == 0x8:
                    return
                if opcode == 0xA:
                    self.pongs.append(payload)
                elif opcode == 0x1:
                    self._handler(self, json.loads(payload))
        except (ConnectionError, OSError):
            return
        finally:
            conn.close()

    def wait_for_pongs(self, timeout: float = 2.0) -> list[bytes]:
        deadline = time.monotonic() + timeout
        while not self.pongs and time.monotonic() < deadline:
            time.sleep(0.01)
        return self.pongs

    def close(self) -> None:
        self._listener.close()
        if self._conn is not None:
            self._conn.close()
