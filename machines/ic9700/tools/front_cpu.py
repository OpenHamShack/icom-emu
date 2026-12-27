#!/usr/bin/env python3
"""A stand-in for the IC-9700's front-unit CPU, on the far end of SCIF4.

The 9700's main CPU talks to its front unit over SCIF4 (async), using the
same framing the IC-7300 uses on SCIF3: FE <type> <data...> FD, with 0xFF
escaping the next byte (sent as byte - 0xF0, see frame()). Captured from 9700E150 at
power-on:

    FE F0 FD                      identify, repeated until answered
    FE 00 <full status> FD        main CPU's own state, type = register offset
    FE 01 01 FD

The main CPU keeps a register file at 0x2047a01c that front-unit frames fill,
the frame type being the register offset. At power-up it builds a version
string from registers 7..12 as "R7.R8R9-R10R11R12" and compares it with
"2.00-000" (main @0x2005c900); a mismatch is what puts "Updating FRONT CPU
firmware" on screen. So this stand-in answers the identify and reports
version 2.00-000.

Everything goes through QEMU's real SCIF receive path (a socket chardev on
SCIF4), not by writing guest RAM, so it stays valid whatever firmware build
runs. Start QEMU with `-M icom-ic9700,front-cpu=external` and SCIF4 as
`-serial unix:PATH,server,nowait` (the fifth -serial) and run this against
PATH, or use FrontCPU from another tool.

Since 22 Nov the machine has this built in (hw/ic9700_front.c), with the
input waits panel.py used to do, worked through `-chardev socket,id=fpctl`.
This file stays as the protocol reference and for boot_probe.py/watch.py,
whose regression baselines were taken with it.
"""
from __future__ import annotations

import argparse
import socket
import threading
import time

FE, FD, ESC = 0xFE, 0xFD, 0xFF
VERSION = b"200000"         # registers 7..12 -> "2.00-000"

# The register file as main @0x2007bff4 initialises its copy at power-up (0x2047a03c),
# which is also the front unit's idle state: 0x0d-0x13 key bits (none down), 0x14/0x16
# touch X/Y big-endian with 9999 meaning "not touching", 0x18-0x1b knob counters, and
# 0x1c-0x1f two big-endian 0x180 values (pots, probably).
IDLE = bytes([0] + [0x20] * 12 + [0] * 7 + [0x27, 0x0f, 0x27, 0x0f] + [0] * 4
             + [0x01, 0x80, 0x01, 0x80])
KEY_BASE, KEY_BYTES = 0x0d, 7
TOUCH, NO_TOUCH = 0x14, 9999


def frame(ftype: int, data: bytes = b"") -> bytes:
    # FD, FE and FF go as FF 0D, FF 0E, FF 0F: main's receive ISR (9700E150 @0x2007b7f8)
    # adds 0xF0 to the byte after FF and drops the whole frame unless that byte is 0D-0F.
    # This used to send byte - 0x10 (FF ED..EF), so any register value of FD-FF was lost:
    # MULTI turned back past 0 (0xFF), the dial counter below 0, a pot at full scale.
    out = bytearray([FE])
    for b in bytes([ftype]) + data:
        if b >= FD:
            out += bytes([ESC, b - 0xF0])
        else:
            out.append(b)
    out.append(FD)
    return bytes(out)


class FrontCPU:
    def __init__(self, path: str, log=print):
        self.path = path
        self.log = log
        self.sock: socket.socket | None = None
        self.rx = bytearray()
        self.frames_in = 0
        self.stop = False
        self.regs = bytearray(IDLE)
        self.lock = threading.Lock()

    def connect(self, timeout: float = 20) -> None:
        t0 = time.time()
        while True:
            try:
                s = socket.socket(socket.AF_UNIX)
                s.connect(self.path)
                self.sock = s
                return
            except OSError:
                if time.time() - t0 > timeout:
                    raise
                time.sleep(0.1)

    def send(self, data: bytes) -> None:
        assert self.sock
        with self.lock:
            self.sock.sendall(data)

    # Input: each call updates the register mirror and sends the changed registers.
    def set_regs(self, reg: int, data: bytes) -> None:
        self.regs[reg:reg + len(data)] = data
        self.send(frame(reg, data))
        self.log(f"front-cpu -> reg {reg:02x} = {data.hex(' ')}")

    def key_bit(self, bit: int, down: bool) -> None:
        byte, mask = KEY_BASE + bit // 8, 1 << (bit % 8)
        v = self.regs[byte] | mask if down else self.regs[byte] & ~mask
        self.set_regs(byte, bytes([v]))

    def touch(self, x: int, y: int, down: bool) -> None:
        if not down:
            x = y = NO_TOUCH
        self.set_regs(TOUCH, x.to_bytes(2, "big") + y.to_bytes(2, "big"))

    def on_frame(self, f: bytes) -> None:
        self.frames_in += 1
        ftype = f[0] if f else None
        if self.frames_in <= 40 or ftype not in (0xF0, 0xF1):
            self.log(f"front-cpu <- {f.hex(' ')}")
        if ftype == 0xF0:
            # Acknowledge the identify, then report the version registers.
            self.send(frame(0xF0))
            self.send(frame(7, VERSION))
            self.log(f"front-cpu -> F0 ack + version {VERSION.decode()}")


    def run(self) -> None:
        self.connect()
        assert self.sock
        self.sock.settimeout(0.5)
        buf = bytearray()
        esc = False
        in_frame = False
        while not self.stop:
            try:
                chunk = self.sock.recv(4096)
            except socket.timeout:
                continue
            except OSError:
                break
            if not chunk:
                break
            for b in chunk:
                if b == FE:
                    buf.clear()
                    in_frame, esc = True, False
                elif not in_frame:
                    continue
                elif b == FD:
                    in_frame = False
                    self.on_frame(bytes(buf))
                elif b == ESC:
                    esc = True
                else:
                    buf.append((b + 0x10) & 0xFF if esc else b)
                    esc = False

    def start(self) -> threading.Thread:
        t = threading.Thread(target=self.run, daemon=True)
        t.start()
        return t


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("path", help="unix socket QEMU serves SCIF4 on")
    a = ap.parse_args()
    FrontCPU(a.path).run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
