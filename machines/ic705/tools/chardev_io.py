#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Deadline-bounded socket/FIFO transport for local chardev checks."""
from __future__ import annotations

import os
import select
import socket
import time
from pathlib import Path


class Endpoint:
    def __init__(self, path: Path, timeout: float = 10):
        self.timeout = timeout
        self.pipe = Path(str(path) + ".in").exists()
        if self.pipe:
            self.rx = os.open(str(path) + ".out", os.O_RDONLY | os.O_NONBLOCK)
            self.tx = os.open(str(path) + ".in", os.O_WRONLY | os.O_NONBLOCK)
        else:
            self.s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            self.s.settimeout(timeout)
            self.s.connect(str(path))

    def sendall(self, data: bytes) -> None:
        if not self.pipe:
            self.s.sendall(data)
            return
        end = time.monotonic() + self.timeout
        while data:
            left = end - time.monotonic()
            if left <= 0 or not select.select([], [self.tx], [], left)[1]:
                raise TimeoutError("chardev write timed out")
            try:
                data = data[os.write(self.tx, data):]
            except BlockingIOError:
                pass

    def recv(self, size: int) -> bytes:
        if not self.pipe:
            return self.s.recv(size)
        if not select.select([self.rx], [], [], self.timeout)[0]:
            raise TimeoutError("chardev read timed out")
        return os.read(self.rx, size)

    def close(self) -> None:
        if self.pipe:
            os.close(self.rx)
            os.close(self.tx)
        else:
            self.s.close()
