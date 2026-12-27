#!/usr/bin/env python3
"""Knock on the emulated IC-9700's LAN control port: "are you there", and "are you ready".

The radio's remote server (RS-BA1 / wfview protocol, UDP control port 50001 by default) answers
a 16-byte control packet. Header, all little-endian (notes/bring-up.md gate 27; dispatcher
main @0x2020355c in E1.50):

    +0  u32 length (0x10)   +4  u16 type   +6  u16 seq   +8  u32 sender id   +12 u32 receiver id

Type 3 is "are you there"; the radio answers type 4 ("I am here") with its own id as sender
and ours as receiver. Type 6 is "are you ready"; it answers type 6. This is the first step of
every client's connection and needs no login, so it shows the whole path works: the host's UDP
port forward, QEMU's user-mode network, the ETHER model, the firmware's IP stack and its server.

Usage (with the emulator started with a NIC forwarding the ports, e.g. panel.py serve
--net-fwd 50001, which forwards host UDP 50001-50003 to the radio's 50001-50003):

    lan_probe.py [--host 127.0.0.1] [--port 50001] [--timeout 5]

Exit status 0 when the radio answered both. Not a client: login, the serial and audio streams
are another tool's job.
"""
from __future__ import annotations

import argparse
import random
import socket
import struct
import sys
import time

TYPES = {0: "idle", 1: "retransmit", 3: "are you there", 4: "I am here", 5: "disconnect",
         6: "are you ready / ready"}


def packet(ptype: int, seq: int, mine: int, theirs: int) -> bytes:
    return struct.pack("<IHHII", 0x10, ptype, seq, mine, theirs)


def describe(data: bytes) -> str:
    if len(data) < 16:
        return f"{len(data)} bytes: {data.hex()}"
    length, ptype, seq, sender, receiver = struct.unpack_from("<IHHII", data)
    return (f"len={length:#x} type={ptype} ({TYPES.get(ptype, '?')}) seq={seq} "
            f"sender={sender:#010x} receiver={receiver:#010x}"
            + (f" +{len(data) - 16} bytes" if len(data) > 16 else ""))


def ask(sock: socket.socket, addr, ptype: int, mine: int, theirs: int, want: int,
        timeout: float) -> bytes | None:
    """Send one control packet, once a second, until a reply of type `want` or the timeout."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        sock.sendto(packet(ptype, 0, mine, theirs), addr)
        sock.settimeout(min(1.0, max(0.05, deadline - time.time())))
        try:
            while True:
                data, _ = sock.recvfrom(2048)
                print(f"  <- {describe(data)}")
                if len(data) >= 16 and struct.unpack_from("<H", data, 4)[0] == want:
                    return data
        except socket.timeout:
            continue
    return None


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=50001)
    ap.add_argument("--timeout", type=float, default=5.0, help="seconds per question")
    a = ap.parse_args()

    addr = (a.host, a.port)
    mine = random.getrandbits(32) | 1
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    print(f"-> are you there (type 3), our id {mine:#010x}, to {a.host}:{a.port}")
    here = ask(sock, addr, 3, mine, 0, 4, a.timeout)
    if not here:
        print("no answer")
        return 1
    radio = struct.unpack_from("<I", here, 8)[0]
    print(f"-> are you ready (type 6), radio id {radio:#010x}")
    ready = ask(sock, addr, 6, mine, radio, 6, a.timeout)
    if not ready:
        print("no ready reply")
        return 1
    # Leave the radio's session table as we found it.
    sock.sendto(packet(5, 0, mine, radio), addr)
    print("ok: the radio answered")
    return 0


if __name__ == "__main__":
    sys.exit(main())
