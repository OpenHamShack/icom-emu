#!/usr/bin/env python3
r"""Read the probe app's output and print it readably.

The probe (sdk/examples/probe/) sends every line twice: as CI-V frames on the radio's CI-V
port, and appended to \homebrew\probe.log on the SD card. This reads either.

    read_probe.py --serial /dev/ttyUSB0 [--baud 115200]   # the radio's USB CI-V port
    read_probe.py --unix SOCKET                            # the emulator's CI-V chardev
    read_probe.py --tcp HOST:PORT                          # a CI-V TCP bridge
    read_probe.py --raw capture.bin                        # bytes captured earlier (--save)
    read_probe.py --log probe.log                          # the SD-card log, copied off the card

Options: --save FILE keeps the raw bytes received; --lines prints the lines exactly as sent;
--until-exit stops at the probe's "exit" line; --timeout S stops after S seconds of reading.

The frame format (README.md, "Reading the output"): FE FE F0 <radio> 7F <kind> <seq> <text> FD.
<kind> is 'C' when the line continues in the next frame and 'L' on its last frame; <seq> is
0x30 + a frame counter mod 64, so a lost frame shows as a gap. Every other CI-V frame on the
port (the radio talking to real software) is ignored, as ham software ignores the probe's.

A line is "P <n> <ms> <tag> key=value ...", or "P <n> <ms> <tag>.why <text>" for the line
explaining what a measurement tells us, printed as a heading above the tag's first row. <n>
counts lines from 1, so a gap in it is a lost line.
"""

from __future__ import annotations

import argparse
import os
import select
import socket
import sys
import time
from dataclasses import dataclass, field

PROBE_TO, PROBE_CMD = 0xF0, 0x7F


@dataclass
class FrameReader:
    """Bytes in, the probe's lines out. Keeps partial frames and partial lines across feeds."""
    buf: bytearray = field(default_factory=bytearray)
    part: str = ""
    last_seq: int | None = None
    lost_frames: int = 0
    other_frames: int = 0
    skip: bool = False          # after a lost frame: drop the rest of the broken line

    def feed(self, data: bytes) -> list[str]:
        self.buf += data
        lines: list[str] = []
        while True:
            start = self.buf.find(b"\xfe\xfe")
            if start < 0:
                del self.buf[:max(0, len(self.buf) - 1)]    # keep a lone trailing FE
                return lines
            end = self.buf.find(b"\xfd", start)
            if end < 0:
                del self.buf[:start]
                return lines
            frame = bytes(self.buf[start + 2:end])
            del self.buf[:end + 1]
            while frame[:1] == b"\xfe":                     # a third preamble byte
                frame = frame[1:]
            if len(frame) < 5 or frame[0] != PROBE_TO or frame[2] != PROBE_CMD:
                self.other_frames += 1
                continue
            kind, seq, text = frame[3], frame[4] - 0x30, frame[5:].decode("ascii", "replace")
            if self.last_seq is not None and seq != (self.last_seq + 1) % 64:
                self.lost_frames += (seq - self.last_seq - 1) % 64
                self.part = ""
                self.skip = not text.startswith("P ")       # mid-line: its start is gone
            self.last_seq = seq
            self.part += text
            if kind == ord("L"):
                if not self.skip:
                    lines.append(self.part)
                self.part, self.skip = "", False


@dataclass
class Line:
    n: int
    ms: int
    tag: str
    why: str | None
    fields: dict[str, str]
    raw: str


def parse_line(s: str) -> Line | None:
    parts = s.split(" ", 4)
    if len(parts) < 4 or parts[0] != "P" or not parts[1].isdigit() or not parts[2].isdigit():
        return None
    n, ms, tag = int(parts[1]), int(parts[2]), parts[3]
    rest = parts[4] if len(parts) > 4 else ""
    if tag.endswith(".why"):
        return Line(n, ms, tag[:-4], rest, {}, s)
    fields = {}
    for tok in rest.split():
        k, _, v = tok.partition("=")
        fields[k] = v
    return Line(n, ms, tag, None, fields, s)


def human(key: str, val: str) -> str:
    """A few units made readable; everything else is shown as sent."""
    try:
        if key.endswith("_hz"):
            return f"{int(val) / 1e6:g} MHz"
        if key.endswith("_bytes") and int(val) >= 10000:
            return f"{int(val) / 1024:.1f} KiB"
    except ValueError:
        pass
    return val


class Printer:
    def __init__(self, raw_lines: bool):
        self.raw_lines = raw_lines
        self.last_n: int | None = None
        self.lost_lines = 0
        self.whys: dict[str, str] = {}
        self.exited = False

    def line(self, s: str) -> None:
        if self.raw_lines:
            print(s, flush=True)
        ln = parse_line(s.strip())
        if ln is None:
            if not self.raw_lines:
                print(f"?? {s!r}", flush=True)
            return
        if self.last_n is not None and ln.n > self.last_n + 1:
            self.lost_lines += ln.n - self.last_n - 1
            if not self.raw_lines:
                print(f"-- {ln.n - self.last_n - 1} line(s) missing before line {ln.n}")
        self.last_n = ln.n
        if ln.tag == "exit":
            self.exited = True
        if self.raw_lines:
            return
        if ln.why is not None:                              # shown before the tag's first row
            self.whys[ln.tag] = ln.why
            return
        why = self.whys.pop(ln.tag, None)
        if why:
            print(f"\n== {ln.tag}: {why}", flush=True)
        vals = "  ".join(f"{k}={human(k, v)}" for k, v in ln.fields.items())
        print(f"{ln.ms / 1000:9.3f}s  {ln.tag:<10} {vals}", flush=True)


def open_source(a) -> tuple[object, callable]:
    """(handle, read(timeout) -> bytes | None at end)."""
    if a.unix or a.tcp:
        if a.unix:
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            s.connect(a.unix)
        else:
            host, _, port = a.tcp.rpartition(":")
            s = socket.create_connection((host, int(port)))

        def rd(t: float):
            r, _, _ = select.select([s], [], [], t)
            if not r:
                return b""
            d = s.recv(4096)
            return d if d else None
        return s, rd
    if a.serial:
        import termios
        fd = os.open(a.serial, os.O_RDONLY | os.O_NOCTTY)
        attrs = termios.tcgetattr(fd)
        attrs[0] = attrs[1] = attrs[3] = 0                  # raw: no input/output/local processing
        attrs[2] = termios.CS8 | termios.CREAD | termios.CLOCAL
        speed = getattr(termios, f"B{a.baud}")
        attrs[4] = attrs[5] = speed
        termios.tcsetattr(fd, termios.TCSANOW, attrs)

        def rd(t: float):
            r, _, _ = select.select([fd], [], [], t)
            return os.read(fd, 4096) if r else b""
        return fd, rd
    path = a.raw
    data = open(path, "rb").read()
    sent = [False]

    def rd(t: float):
        if sent[0]:
            return None
        sent[0] = True
        return data
    return None, rd


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--serial", help="serial device (the radio's USB CI-V port)")
    src.add_argument("--unix", help="unix socket (the emulator's CI-V chardev)")
    src.add_argument("--tcp", help="HOST:PORT")
    src.add_argument("--raw", help="a file of raw bytes captured from the port")
    src.add_argument("--log", help="probe.log from the SD card")
    ap.add_argument("--baud", type=int, default=115200)
    ap.add_argument("--save", help="also write the raw bytes received to this file")
    ap.add_argument("--lines", action="store_true", help="print lines exactly as sent")
    ap.add_argument("--until-exit", action="store_true", help="stop at the probe's exit line")
    ap.add_argument("--timeout", type=float, help="stop after this many seconds")
    a = ap.parse_args()

    pr = Printer(a.lines)
    if a.log:
        with open(a.log, "r", encoding="ascii", errors="replace") as f:
            for s in f:
                if s.strip():
                    pr.line(s.rstrip("\r\n"))
        print(f"\n{pr.last_n or 0} lines, {pr.lost_lines} missing", file=sys.stderr)
        return 0

    fr = FrameReader()
    handle, rd = open_source(a)
    save = open(a.save, "wb") if a.save else None
    t0 = time.time()
    try:
        while not (a.timeout and time.time() - t0 > a.timeout):
            d = rd(0.5)
            if d is None:
                break
            if save and d:
                save.write(d)
                save.flush()
            for s in fr.feed(d):
                pr.line(s)
            if a.until_exit and pr.exited:
                break
    except KeyboardInterrupt:
        pass
    finally:
        if save:
            save.close()
    print(f"\n{pr.last_n or 0} lines; {pr.lost_lines} lines and {fr.lost_frames} frames missing; "
          f"{fr.other_frames} other CI-V frames ignored", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
