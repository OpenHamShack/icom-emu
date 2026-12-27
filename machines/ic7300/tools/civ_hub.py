#!/usr/bin/env python3
"""Share an emulated radio's CI-V port over TCP with any number of clients, like a CI-V bus.

QEMU's socket chardev takes one client at a time, but a real CI-V line is a shared bus: a
logger, wfview and a script can all hang on it. This hub keeps the one connection to QEMU (the
UNIX socket the machine's CI-V SCIF is attached to) and serves raw CI-V bytes on a TCP port.
Everything the radio sends goes to every client. A client's bytes go to the radio a whole
frame at a time (FE FE ... FD), so two clients talking at once can't interleave inside a
frame. A real bus would garble them; the firmware's own collision handling isn't what anyone
is testing here.

The IC-7300 machine models the single-wire bus echo on SCIF0 (scif "echo"), so every client
also sees the frames the others send, as it would on a real CI-V line. Hamlib copes with that.

    civ_hub.py UNIX_SOCK --listen 127.0.0.1:50073

Hamlib can use the port directly, because a rig path of host:port is a raw TCP port:
    rigctl  -m 3073 -r 127.0.0.1:50073 f
    rigctld -m 3073 -r 127.0.0.1:50073 -T 127.0.0.1 -t 4573   # for flrig, WSJT-X, loggers

It's generic: any radio's CI-V socket works, so the 9700/705/7610 machines can use it too.
No authentication: bind to a private network address or localhost, never the LAN.
"""

from __future__ import annotations

import argparse
import selectors
import socket
import sys
import threading
import time


class CivHub:
    """Bridge one upstream UNIX socket to many TCP clients. Runs in a background thread."""

    def __init__(self, upstream_path: str, host: str, port: int, radio: int = 0x94):
        self.upstream_path = upstream_path
        self.radio = radio
        self.listener = socket.create_server((host, port), reuse_port=False)
        self.listener.setblocking(False)
        self.clients: dict[socket.socket, bytearray] = {}
        self.up: socket.socket | None = None
        self.sel = selectors.DefaultSelector()
        self.sel.register(self.listener, selectors.EVENT_READ, "accept")
        self.thread = threading.Thread(target=self._run, daemon=True, name="civ-hub")
        # One command on the bus at a time (see _pump).
        self.queue: list[bytes] = []
        self.busy_until = 0.0
        self.upbuf = bytearray()

    def start(self) -> "CivHub":
        self.thread.start()
        return self

    def _connect_upstream(self) -> None:
        # QEMU creates the chardev socket a moment after it starts, and recreates nothing if
        # the hub reconnects, so retry rather than fail: the hub may start before the guest.
        while self.up is None:
            try:
                s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                s.connect(self.upstream_path)
                s.setblocking(False)
                self.up = s
                self.sel.register(s, selectors.EVENT_READ, "up")
            except OSError:
                time.sleep(0.5)

    def _drop(self, c: socket.socket) -> None:
        # A client can be dropped twice in one pass: the fan-out of the radio's bytes drops it
        # when a send fails, and its own read event, already in this pass's select() list,
        # then finds the socket closed (2026-11-23: a client that went away while the radio
        # was talking took the hub thread down with "Invalid file descriptor: -1").
        if c not in self.clients:
            return
        self.sel.unregister(c)
        self.clients.pop(c, None)
        c.close()

    # Bus arbitration (2026-11-22). The emulated CI-V is the single-wire REMOTE bus: a frame
    # that arrives while the radio is still answering another collides (the firmware jams
    # with FC and repeats), and the answers come back mangled -- 14.1 MHz read as 141 kHz,
    # 1 in 4 reads once rigctld and rf_bridge.py shared the hub. usb_link.py solved the
    # same thing for its port by waiting for each answer; the hub now does it for every
    # client: a client's frame waits in a queue until the radio has answered the previous
    # one (any frame from the radio's address that is not the echo) or ANSWER_TIMEOUT has
    # passed. Broadcasts still reach every client as before.
    ANSWER_TIMEOUT = 0.25

    def _pump(self) -> None:
        if self.queue and time.monotonic() >= self.busy_until:
            frame = self.queue.pop(0)
            self.up.sendall(frame)
            self.busy_until = time.monotonic() + self.ANSWER_TIMEOUT

    def _from_radio(self, data: bytes) -> None:
        self.upbuf += data
        while True:
            start = self.upbuf.find(b"\xfe\xfe")
            if start < 0:
                del self.upbuf[:-1 if self.upbuf.endswith(b"\xfe") else len(self.upbuf)]
                return
            end = self.upbuf.find(b"\xfd", start)
            if end < 0:
                del self.upbuf[:start]
                return
            f = bytes(self.upbuf[start:end + 1])
            del self.upbuf[:end + 1]
            # FE FE dst src ...: an answer has the radio as source; the echo of a client's
            # command has the radio as destination.
            if len(f) >= 5 and f[3] == self.radio:
                self.busy_until = 0.0

    def _run(self) -> None:
        self._connect_upstream()
        while True:
            wait = None
            if self.queue:
                wait = max(0.0, self.busy_until - time.monotonic())
            for key, _ in self.sel.select(wait):
                what = key.data
                if what == "accept":
                    c, _ = self.listener.accept()
                    c.setblocking(False)
                    c.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                    self.clients[c] = bytearray()
                    self.sel.register(c, selectors.EVENT_READ, "client")
                elif what == "up":
                    data = self.up.recv(4096)
                    if not data:          # QEMU went away
                        return
                    self._from_radio(data)
                    for c in list(self.clients):
                        try:
                            c.sendall(data)
                        except OSError:
                            self._drop(c)
                else:
                    c = key.fileobj
                    if c not in self.clients:
                        continue          # dropped earlier in this pass (see _drop)
                    try:
                        data = c.recv(4096)
                    except OSError:
                        data = b""
                    if not data:
                        self._drop(c)
                        continue
                    buf = self.clients[c]
                    buf += data
                    # Queue complete frames only; drop junk before a preamble so a stray
                    # byte can't wedge the buffer.
                    while True:
                        start = buf.find(b"\xfe\xfe")
                        if start < 0:
                            # Keep a lone trailing FE: it may be half of the next preamble.
                            del buf[:-1 if buf.endswith(b"\xfe") else len(buf)]
                            break
                        end = buf.find(b"\xfd", start)
                        if end < 0:
                            del buf[:start]
                            break
                        self.queue.append(bytes(buf[start:end + 1]))
                        del buf[:end + 1]
            self._pump()


def parse_hostport(s: str) -> tuple[str, int]:
    host, _, port = s.rpartition(":")
    return host or "127.0.0.1", int(port)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("upstream", help="the UNIX socket QEMU's CI-V chardev listens on")
    ap.add_argument("--listen", default="127.0.0.1:50073", help="HOST:PORT for clients")
    ap.add_argument("--radio", default="0x94", help="the radio's CI-V address, for telling "
                    "its answers from the echo (default 0x94, the IC-7300; the IC-9700 is 0xA2)")
    args = ap.parse_args()
    host, port = parse_hostport(args.listen)
    hub = CivHub(args.upstream, host, port, radio=int(args.radio, 0)).start()
    print(f"CI-V hub: {args.upstream} <-> tcp {host}:{port}", flush=True)
    try:
        hub.thread.join()
    except KeyboardInterrupt:
        pass
    sys.exit(0)


if __name__ == "__main__":
    main()
