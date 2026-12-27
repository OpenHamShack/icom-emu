#!/usr/bin/env python3
"""Boot the IC-705 with its USB CI-V port on a socket and check the radio answers CI-V.

The port is the radio's own: hw/rza1/usb.c runs the firmware's USB device stack against a
host stand-in that enumerates it and opens "Serial Port A (CI-V)", the first CDC-ACM
function (notes/bring-up.md "CI-V over USB"). Nothing here goes near a real radio: the
socket is a QEMU chardev in this run's directory.

Checks, each printed PASS or FAIL, exit 0 only if all pass:
  - every byte the radio sends parses as a CI-V frame, FE FE <to> <from> ... FD;
  - 19 00, transceiver ID: A4, the 705's default address;
  - 03 and 04, frequency and mode: the main screen's 14.100.000 USB;
  - 05, set frequency: FB, then 03 reads it back, the value appears in RAM at the
    addresses that held the old one (pmemsave before and after), and the frequency
    readout on the screen changes (screen-before.png, screen-after.png are kept);
  - 1A 00 on a call channel: a reply longer than one 64-byte USB packet;
  - undocumented 1A Dx reads: only those with a read handler and no set handler in the
    705E140 table at 0x202dab48 (D5, D6, D8, E4; D3 and D7 are set-only, so they are not
    sent); any well-formed answer passes, FA included;
  - research claim #6 (Hamlib: WFM can be set with 06 but not with 26): at 98 MHz and at
    14.1 MHz, from USB, 26 00 06 00 01 and 06 06 01, each followed by 04, and 26 01 (the
    unselected VFO) at 98 MHz. These pass on any well-formed answer; the answers and the
    mode read back are the result.

Usage: civ_check.py [--firmware DIR] [--out DIR] [--secs 600] [--extra QEMU-ARGS]
On the build host: bash -c '"$PY" machines/ic705/tools/civ_check.py --out $RUNNER_OUT'
"""

from __future__ import annotations

import argparse
import os
import select
import shlex
import socket
import subprocess
import time
from pathlib import Path

import probe_boot

RADIO, CTRL = 0xA4, 0xE0
MAIN_SCREEN_VMS = 35000     # the main screen is up by about 30 s of guest time
RAM_BASE, RAM_SIZE = 0x20000000, 10 * 1024 * 1024


def bcd_freq(hz: int) -> bytes:
    """Frequency as CI-V sends it: five BCD bytes, least significant pair first."""
    digits = f"{hz:010d}"
    return bytes(int(digits[8 - 2 * i:10 - 2 * i], 16) for i in range(5))


def freq_bcd(b: bytes) -> int:
    return int("".join(f"{x:02x}" for x in reversed(b)))


class CivError(Exception):
    pass


class Civ:
    """A CI-V controller (E0) on the radio's USB serial port, strict about framing."""

    def __init__(self, path: Path, log):
        self.pipe = Path(str(path) + ".in").exists()
        if self.pipe:
            self.rx = os.open(str(path) + ".out", os.O_RDONLY | os.O_NONBLOCK)
            self.tx = os.open(str(path) + ".in", os.O_WRONLY)
        else:
            self.s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            self.s.connect(str(path))
            self.s.settimeout(0.05)
        self.buf = b""
        self.log = log
        self.bad: list[str] = []        # anything that was not a well-formed frame
        self.frames_seen = 0

    def _pump(self) -> list[bytes]:
        try:
            if self.pipe:
                chunk = os.read(self.rx, 4096) if select.select([self.rx], [], [], 0.05)[0] else b""
            else:
                chunk = self.s.recv(4096)
            if chunk:
                self.log(f"  rx {chunk.hex(' ')}")
                self.buf += chunk
        except socket.timeout:
            pass
        out = []
        while True:
            if not self.buf:
                break
            if not self.buf.startswith(b"\xfe\xfe"):
                i = self.buf.find(b"\xfe\xfe")
                junk = self.buf if i < 0 else self.buf[:i]
                if junk == b"\xfe":
                    break           # the first half of a preamble; wait for more
                self.bad.append(f"bytes outside a frame: {junk.hex(' ')}")
                self.buf = b"" if i < 0 else self.buf[i:]
                continue
            end = self.buf.find(b"\xfd")
            if end < 0:
                break
            frame, self.buf = self.buf[:end + 1], self.buf[end + 1:]
            body = frame[2:-1]
            if len(body) < 3 or b"\xfe" in body:
                self.bad.append(f"malformed frame: {frame.hex(' ')}")
                continue
            self.frames_seen += 1
            out.append(body)
        return out

    def cmd(self, *payload: int, timeout: float = 3.0) -> bytes:
        """Send one command; return the reply body after <to> <from> (cmd, sub, data)."""
        frame = bytes([0xFE, 0xFE, RADIO, CTRL, *payload, 0xFD])
        self.log(f"  tx {frame.hex(' ')}")
        self.send(frame)
        t0 = time.time()
        while time.time() - t0 < timeout:
            for body in self._pump():
                to, frm = body[0], body[1]
                if to == RADIO and frm == CTRL:
                    continue            # USB echo back, if it is on
                if to == CTRL and frm == RADIO:
                    return body[2:]
                # anything else (transceive broadcasts to 00) is valid but not ours
        raise CivError(f"no reply to {bytes(payload).hex(' ')}")

    def send(self, frame: bytes) -> None:
        if self.pipe:
            while frame:
                frame = frame[os.write(self.tx, frame):]
        else:
            self.s.sendall(frame)

    def close(self) -> None:
        if self.pipe:
            os.close(self.rx)
            os.close(self.tx)
        else:
            self.s.close()


class Run:
    def __init__(self, a, prefix="civ"):
        self.a = a
        self.results: list[tuple[str, bool, str]] = []
        root = a.out or probe_boot.PRIVATE / "runs"
        self.dir = root / time.strftime(f"{prefix}-%Y%m%d-%H%M%S")
        self.dir.mkdir(parents=True)
        self.logf = open(self.dir / "civ.log", "w")

    def log(self, line: str) -> None:
        self.logf.write(line + "\n")
        self.logf.flush()

    def check(self, name: str, ok: bool, detail: str = "") -> bool:
        self.results.append((name, ok, detail))
        print(f"{'PASS' if ok else 'FAIL'}: {name}{' - ' + detail if detail else ''}", flush=True)
        self.log(f"{'PASS' if ok else 'FAIL'}: {name} {detail}")
        return ok


def ram(q: probe_boot.Qmp, path: Path) -> bytes:
    q.cmd("pmemsave", val=RAM_BASE, size=RAM_SIZE, filename=str(path))
    return path.read_bytes()


def u32_hits(mem: bytes, value: int) -> set[int]:
    pat, hits, i = value.to_bytes(4, "little"), set(), 0
    while (i := mem.find(pat, i)) >= 0:
        if i % 4 == 0:
            hits.add(RAM_BASE + i)
        i += 1
    return hits


def screen(q: probe_boot.Qmp, path: Path) -> None:
    q.cmd("screendump", filename=str(path))
    subprocess.run(["convert", str(path), str(path.with_suffix(".png"))], check=False)
    if path.with_suffix(".png").exists():
        path.unlink()


def checks(r: Run, civ: Civ, q: probe_boot.Qmp) -> None:
    def reply(*payload):
        try:
            return civ.cmd(*payload)
        except CivError as e:
            r.check(f"reply to {bytes(payload).hex(' ')}", False, str(e))
            return None

    # Transceiver ID.
    rep = reply(0x19, 0x00)
    if rep is not None:
        r.check("19 00 transceiver ID", rep == bytes([0x19, 0x00, RADIO]), rep.hex(" "))

    # Where a request lands in RAM (the USB stack's buffers, the CI-V input): search a
    # snapshot for the 19 00 request just sent. Logged for the notes, not checked.
    mem = ram(q, r.dir / "ram-id.bin")
    req = bytes([0xFE, 0xFE, RADIO, CTRL, 0x19, 0x00, 0xFD])
    where, i = [], 0
    while (i := mem.find(req, i)) >= 0:
        where.append(RAM_BASE + i)
        i += 1
    r.log("request 19 00 found in RAM at " + ", ".join(hex(a) for a in where))
    print("  (19 00 request in RAM at " + ", ".join(hex(a) for a in where) + ")", flush=True)
    (r.dir / "ram-id.bin").unlink()

    # Frequency and mode.
    rep = reply(0x03)
    f0 = None
    if rep is not None and len(rep) == 6 and rep[0] == 0x03:
        f0 = freq_bcd(rep[1:])
        r.check("03 read frequency", f0 == 14_100_000, f"{f0} Hz")
    elif rep is not None:
        r.check("03 read frequency", False, rep.hex(" "))
    rep = reply(0x04)
    if rep is not None:
        r.check("04 read mode", len(rep) == 3 and rep[0] == 0x04 and rep[1] == 0x01,
                f"{rep.hex(' ')} (01 = USB, then the filter)")

    # Set frequency, confirmed over CI-V, in RAM and on screen.
    new = 7_074_000
    before = ram(q, r.dir / "ram-before.bin")
    old_hits = u32_hits(before, f0 or 14_100_000)
    screen(q, r.dir / "screen-before.ppm")
    rep = reply(0x05, *bcd_freq(new))
    if rep is not None:
        r.check("05 set frequency 7.074 MHz", rep == b"\xfb", rep.hex(" "))
    rep = reply(0x03)
    if rep is not None:
        got = freq_bcd(rep[1:]) if len(rep) == 6 else None
        r.check("03 reads the new frequency", got == new, f"{got} Hz")
    time.sleep(1)
    after = ram(q, r.dir / "ram-after.bin")
    moved = sorted(a for a in old_hits
                   if int.from_bytes(after[a - RAM_BASE:a - RAM_BASE + 4], "little") == new)
    r.check("new frequency in RAM where the old one was", bool(moved),
            ", ".join(hex(a) for a in moved[:8]) + (f" (of {len(old_hits)} that held "
                                                    f"{f0 or 14_100_000})"))
    screen(q, r.dir / "screen-after.ppm")
    try:
        from PIL import Image, ImageChops
        # The frequency readout's box on the 480x272 main screen (14.100.00 / 7.074.00).
        box = (130, 55, 390, 110)
        a, b = (Image.open(r.dir / f"screen-{w}.png").convert("RGB").crop(box)
                for w in ("before", "after"))
        r.check("frequency readout on screen changed", ImageChops.difference(a, b).getbbox()
                is not None, "screen-before.png / screen-after.png")
    except (ImportError, OSError) as e:
        r.log(f"screen comparison skipped: {e}")
    (r.dir / "ram-before.bin").unlink()
    (r.dir / "ram-after.bin").unlink()

    # Undocumented 1A Dx reads (read handler only in 705E140's table).
    for sub in (0xD5, 0xD6, 0xD8, 0xE4):
        rep = reply(0x1A, sub)
        if rep is not None:
            ok = rep[:2] == bytes([0x1A, sub]) or rep in (b"\xfa", b"\xfb")
            r.check(f"1A {sub:02X} (undocumented, read)", ok, rep.hex(" "))

    # A reply longer than one 64-byte USB packet: the call channel 144 C1 (group 0100,
    # channel 0000), whose contents are preset, is 68 bytes of data after 1A 00.
    rep = reply(0x1A, 0x00, 0x01, 0x00, 0x00, 0x00)
    if rep is not None:
        r.check("1A 00 call channel read (reply longer than a USB packet)",
                rep[:2] == b"\x1a\x00" and len(rep) + 5 > 64, f"{len(rep) + 5}-byte frame")

    # Claim #6: WFM with 06 against 26. WFM exists only from 74.8 to 108 MHz, so try both
    # commands inside that range and outside it, each from USB, and 26 on the unselected
    # VFO as well (read back with 26 01).
    def hx(b):
        return b.hex(" ") if b else "none"

    for hz in (98_000_000, 14_100_000):
        rep = reply(0x05, *bcd_freq(hz))
        r.check(f"05 set {hz / 1e6:g} MHz", rep == b"\xfb", hx(rep))
        for name, cmd in (("26 00 06 00 01", (0x26, 0x00, 0x06, 0x00, 0x01)),
                          ("06 06 01", (0x06, 0x06, 0x01))):
            reply(0x06, 0x01, 0x01)            # start from USB
            rep = reply(*cmd)
            mode = reply(0x04)
            r.check(f"claim 6 at {hz / 1e6:g} MHz: WFM via {name} answered",
                    rep in (b"\xfa", b"\xfb"), f"{hx(rep)}; then 04: {hx(mode)}")
            r.log(f"claim6 {hz} {name}: {hx(rep)} mode {hx(mode)}")
    reply(0x05, *bcd_freq(98_000_000))
    reply(0x06, 0x01, 0x01)
    rep = reply(0x26, 0x01, 0x06, 0x00, 0x01)
    mode = reply(0x26, 0x01)
    r.check("claim 6 at 98 MHz: WFM via 26 01 06 00 01 (unselected VFO) answered",
            rep in (b"\xfa", b"\xfb"), f"{hx(rep)}; then 26 01: {hx(mode)}")

    r.check("every byte from the radio was a CI-V frame", not civ.bad,
            f"{civ.frames_seen} frames" + (f"; {civ.bad[:3]}" if civ.bad else ""))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--firmware", type=Path, help="a build_flash.py --out-dir directory")
    ap.add_argument("--out", type=Path, help="run directory parent (default private/ic705/runs)")
    ap.add_argument("--secs", type=int, default=600, help="wall-clock cap for the boot")
    ap.add_argument("--extra", default="")
    ap.add_argument("--pipe", action="store_true", help="use local FIFOs for CI-V and QMP")
    a = ap.parse_args()
    if a.pipe:
        os.environ["ICOM_QMP_PIPE"] = "1"
    r = Run(a)
    flash, fpga = probe_boot.PRIVATE / "flash.bin", None
    if a.firmware:
        flash, fpga = a.firmware / "flash.bin", a.firmware / "fpga-flash.bin"
    qemu = next(p for p in probe_boot.QEMU_CANDIDATES if p.exists())
    qsock, csock = r.dir / "qmp.sock", r.dir / "civ.sock"
    if a.pipe:
        probe_boot.chardev_backend(csock, True)
    civ_backend = (f"pipe,id=civ,path={csock}" if a.pipe else
                   f"socket,id=civ,path={csock},server=on,wait=off")
    cmd = [str(qemu), "-M", "icom-ic705", "-display", "none", "-kernel", str(flash),
           "-serial", "none", "-monitor", "none", "-qmp", probe_boot.qmp_backend(qsock),
           "-chardev", civ_backend,
           *probe_boot.board_args(fpga_flash=fpga, flash=flash), *shlex.split(a.extra)]
    (r.dir / "cmd").write_text(shlex.join(cmd) + "\n")
    print(f"run dir: {r.dir}", flush=True)
    proc = subprocess.Popen(cmd, stdout=open(r.dir / "qemu.log", "w"), stderr=subprocess.STDOUT)
    try:
        q = probe_boot.Qmp(qsock)
        t0 = time.time()
        while time.time() - t0 < a.secs:
            time.sleep(1)
            vms = q.cmd("qom-get", path="/machine", property="vclock-ms").get("return", 0)
            if vms >= MAIN_SCREEN_VMS or proc.poll() is not None:
                break
        if not r.check("boot to the main screen", proc.poll() is None and vms >= MAIN_SCREEN_VMS,
                       f"guest {vms} ms after {time.time() - t0:.0f} s"):
            return 1
        civ = Civ(csock, r.log)
        try:
            checks(r, civ, q)
        finally:
            civ.close()
        q.cmd("quit")
    finally:
        time.sleep(0.5)
        if proc.poll() is None:
            proc.kill()
    failed = [n for n, ok, _ in r.results if not ok]
    print(f"{len(r.results) - len(failed)}/{len(r.results)} passed; log {r.dir / 'civ.log'}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
