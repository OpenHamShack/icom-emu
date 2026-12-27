"""A minimal WebSocket client (RFC 6455), standard library only.

The RF sources (rf_sources.py) speak WebSocket to a KiwiSDR and to OpenHamShack Radio. The
emulator's virtualenv has no websocket package, and the subset needed is small: a client
handshake over plain TCP or TLS, masked text/binary frames out, unmasked frames in,
fragmentation, ping/pong and close. So it is written here rather than added as a dependency
that every checkout would then have to install. No extensions (permessage-deflate is not
offered, so the server never compresses).
"""

from __future__ import annotations

import base64
import os
import socket
import ssl
import struct
import urllib.parse

OP_CONT, OP_TEXT, OP_BIN, OP_CLOSE, OP_PING, OP_PONG = 0, 1, 2, 8, 9, 10


class WsClosed(Exception):
    pass


class WebSocket:
    def __init__(self, url: str, timeout: float = 10.0, headers: dict | None = None):
        u = urllib.parse.urlsplit(url)
        secure = u.scheme in ("wss", "https")
        port = u.port or (443 if secure else 80)
        sock = socket.create_connection((u.hostname, port), timeout=timeout)
        if secure:
            sock = ssl.create_default_context().wrap_socket(sock, server_hostname=u.hostname)
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self.sock = sock
        self.buf = bytearray()
        key = base64.b64encode(os.urandom(16)).decode()
        path = (u.path or "/") + (f"?{u.query}" if u.query else "")
        host = u.hostname if u.port is None else f"{u.hostname}:{u.port}"
        lines = [f"GET {path} HTTP/1.1", f"Host: {host}", "Upgrade: websocket",
                 "Connection: Upgrade", f"Sec-WebSocket-Key: {key}", "Sec-WebSocket-Version: 13"]
        lines += [f"{k}: {v}" for k, v in (headers or {}).items()]
        sock.sendall(("\r\n".join(lines) + "\r\n\r\n").encode())
        while b"\r\n\r\n" not in self.buf:
            self._fill()
        head, _, rest = bytes(self.buf).partition(b"\r\n\r\n")
        self.buf = bytearray(rest)
        status = head.split(b"\r\n", 1)[0]
        if b" 101 " not in status + b" ":
            raise ConnectionError(f"WebSocket upgrade refused: {status.decode(errors='replace')}")

    def _fill(self) -> None:
        d = self.sock.recv(65536)
        if not d:
            raise WsClosed("connection closed")
        self.buf += d

    def _need(self, n: int) -> bytes:
        while len(self.buf) < n:
            self._fill()
        out = bytes(self.buf[:n])
        del self.buf[:n]
        return out

    def send(self, data: bytes | str, opcode: int | None = None) -> None:
        if isinstance(data, str):
            data, opcode = data.encode(), opcode or OP_TEXT
        opcode = opcode or OP_BIN
        n = len(data)
        hdr = bytes([0x80 | opcode])
        if n < 126:
            hdr += bytes([0x80 | n])
        elif n < 65536:
            hdr += bytes([0x80 | 126]) + struct.pack(">H", n)
        else:
            hdr += bytes([0x80 | 127]) + struct.pack(">Q", n)
        mask = os.urandom(4)
        body = bytes(b ^ mask[i & 3] for i, b in enumerate(data))
        self.sock.sendall(hdr + mask + body)

    def recv(self) -> tuple[int, bytes]:
        """Next whole message as (opcode, payload); answers pings itself."""
        msg, first_op = bytearray(), None
        while True:
            b0, b1 = self._need(2)
            op, n = b0 & 0x0f, b1 & 0x7f
            if n == 126:
                n = struct.unpack(">H", self._need(2))[0]
            elif n == 127:
                n = struct.unpack(">Q", self._need(8))[0]
            mask = self._need(4) if b1 & 0x80 else None
            data = self._need(n)
            if mask:
                data = bytes(b ^ mask[i & 3] for i, b in enumerate(data))
            if op == OP_PING:
                self.send(data, OP_PONG)
                continue
            if op == OP_PONG:
                continue
            if op == OP_CLOSE:
                raise WsClosed(data[2:].decode(errors="replace") if len(data) > 2 else "closed")
            if op != OP_CONT:
                first_op = op
            msg += data
            if b0 & 0x80:
                return first_op or OP_BIN, bytes(msg)

    def close(self) -> None:
        try:
            self.send(struct.pack(">H", 1000), OP_CLOSE)
        except OSError:
            pass
        try:
            self.sock.close()
        except OSError:
            pass
