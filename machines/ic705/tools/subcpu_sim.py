#!/usr/bin/env python3
"""Stand-in for the IC-705 sub CPU (IC901, STM32L051) on the main CPU's SCIF3.

A prototype, run as a separate process on a QEMU socket chardev, so the
protocol can be worked out quickly before it becomes a C board model behind
the SCIF board-peer hook. It logs every frame the main CPU sends and answers
each one with a status report.

Frame format, from 705E140's SCIF3 receive parser (0x20120cac):
  FC                start of frame
  FF n              escape: the data byte is n + 0xF0 (n = 0x0B..0x0F, so
                    FB..FF can travel inside a frame)
  FE                end of frame. It always clears the driver's busy flag.
                    With >= 1 data byte after the first, those bytes are
                    copied into the 54-byte status mirror at
                    driver+0x73+offset, where offset is the first payload
                    byte (< 0x36).
So a report is FC <offset> <bytes...> FE. BI1BIF's J140 trace answered with
FC 00 39 FE, i.e. status[0] = 0x39; what the 54 bytes mean is still open.

Usage: subcpu_sim.py SOCKET_PATH [--log FILE]
Start QEMU with: -serial null -serial null -serial null -serial unix:SOCKET_PATH
(QEMU connects as the client, so start this first.)
"""

from __future__ import annotations

import argparse
import os
import select
import socket
import sys
import time

START, END, ESC = 0xFC, 0xFE, 0xFF


def encode(payload: bytes) -> bytes:
    out = bytearray([START])
    for b in payload:
        if b >= 0xFB:
            out += bytes([ESC, b - 0xF0])
        else:
            out.append(b)
    out.append(END)
    return bytes(out)


class Report:
    """The sub CPU's view of the radio, sent as the status mirror."""

    def __init__(self):
        self.status = bytearray(0x36)
        self.status[0] = 0x39      # value BI1BIF's trace used; meaning unknown

    # The parser drops a frame once its decoded length reaches 0x38 (FC +
    # offset + 54 bytes would hit exactly that, at 0x20120cfc), so the
    # report goes out as frames of at most CHUNK data bytes.
    CHUNK = 27

    def frames(self) -> bytes:
        out = bytearray()
        for off in range(0, len(self.status), self.CHUNK):
            out += encode(bytes([off]) + bytes(self.status[off:off + self.CHUNK]))
        return bytes(out)

    def reply_to(self, frame: bytes) -> bytes:
        return self.frames()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("socket")
    ap.add_argument("--log")
    ap.add_argument("--period", type=float, default=0.02,
                    help="seconds between unprompted reports (the main CPU listens first)")
    a = ap.parse_args()
    if os.path.exists(a.socket):
        os.unlink(a.socket)
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(a.socket)
    srv.listen(1)
    log = open(a.log, "w") if a.log else sys.stdout
    conn, _ = srv.accept()
    t0 = time.monotonic()
    report = Report()
    frame = bytearray()
    in_frame = False
    next_report = time.monotonic()
    sent = 0
    while True:
        now = time.monotonic()
        if now >= next_report:
            # The main CPU enables SCIF3 receive and waits for the sub CPU to
            # speak first (busy state 2 at 0x20121e38), so reports go out
            # unprompted, as the real part presumably does on its own tick.
            conn.sendall(report.reply_to(b""))
            sent += 1
            if sent in (1, 10, 100) or sent % 1000 == 0:
                print(f"{now-t0:9.3f} sent report #{sent}", file=log, flush=True)
            next_report = now + a.period
        r, _, _ = select.select([conn], [], [], max(0.0, next_report - time.monotonic()))
        if not r:
            continue
        data = conn.recv(4096)
        if not data:
            break
        for b in data:
            if b == START:
                frame, in_frame = bytearray([b]), True
                continue
            if not in_frame:
                print(f"{time.monotonic()-t0:9.3f} stray {b:02x}", file=log, flush=True)
                continue
            frame.append(b)
            if b == END:
                in_frame = False
                print(f"{time.monotonic()-t0:9.3f} rx {frame.hex(' ')}", file=log, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
