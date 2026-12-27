#!/usr/bin/env python3
"""Check both IC-705 USB serial bridges using stock 705E140, with no real radio.

Runs civ_check's full checks on A, then exercises B's descriptor-selected bulk
pipes through QEMU's qtest MMIO socket: known binary bytes both ways, a blocked
B backend while CI-V on A continues, and exact delivery when B resumes reading. The
transport probe temporarily masks only B's pipe interrupts and supplies its IN
packets through D1FIFO. It does not claim to emulate DV/RTTY or a GPS receiver.
All firmware-derived logs/screens stay under --out (default private/ic705/runs).

Usage: usbb_check.py [--firmware DIR] [--out DIR] [--secs 600]
"""
from __future__ import annotations

import argparse
import os
import re
import shlex
import subprocess
import time
from pathlib import Path

import civ_check
import probe_boot
from chardev_io import Endpoint

USB = 0xE8010000


class Qtest:
    def __init__(self, path: Path):
        self.s = Endpoint(path)
        self.buf = b""

    def commands(self, *lines: str) -> list[str]:
        self.s.sendall(("\n".join(lines) + "\n").encode())
        replies = []
        for _ in lines:
            while b"\n" not in self.buf:
                chunk = self.s.recv(4096)
                if not chunk:
                    raise RuntimeError("qtest disconnected")
                self.buf += chunk
            line, self.buf = self.buf.split(b"\n", 1)
            line = line.decode().strip()
            if not line.startswith("OK"):
                raise RuntimeError(f"qtest: {line!r}")
            replies.append(line)
        return replies

    def read(self, offset: int) -> int:
        return int(self.commands(f"readw {USB + offset:#x}")[0].split()[1], 0)

    def write(self, offset: int, value: int) -> None:
        self.commands(f"writew {USB + offset:#x} {value:#x}")


def connect(path: Path) -> Endpoint:
    return Endpoint(path)


def transport(r, q, mmio, civ, bsock: Path) -> None:
    def vms():
        return q.cmd("qom-get", path="/machine", property="vclock-ms")["return"]

    def wait_ms(ms=30):
        end, deadline = vms() + ms, time.monotonic() + 10
        while vms() < end:
            if time.monotonic() > deadline:
                raise TimeoutError("guest clock stopped while B was blocked")
            time.sleep(0.01)

    # Firmware descriptor parsing is logged by the host; do not assume B's EP numbers.
    log = (r.dir / "qemu.log").read_text()
    matches = re.findall(r"CDC function (\d+): interface (\d+), bulk IN (\d+), bulk OUT (\d+)", log)
    ports = {int(f): (int(iface), int(epin), int(epout)) for f, iface, epin, epout in matches}
    if not r.check("both CDC functions enumerated", 0 in ports and 1 in ports, str(ports)):
        return
    _, epin, epout = ports[1]
    q.cmd("stop")
    saved_sel = mmio.read(0x64)
    pipes = {}
    for n in range(1, 16):
        mmio.write(0x64, n)
        cfg = mmio.read(0x68)
        if cfg >> 14:
            pipes[(cfg & 15, bool(cfg & 0x10))] = n
    inp, outp = pipes[(epin, True)], pipes[(epout, False)]
    mask = (1 << inp) | (1 << outp)
    saved = {off: mmio.read(off) for off in (0x36, 0x38, 0x3A, 0x2C)}
    # The probe owns only B's pipes; A's IRQs and the firmware keep running.
    for off in (0x36, 0x38, 0x3A):
        mmio.write(off, saved[off] & ~mask)
    inctr, outctr = 0x70 + 2 * (inp - 1), 0x70 + 2 * (outp - 1)
    mmio.write(inctr, 1)          # PID_BUF
    mmio.write(0x64, saved_sel)
    q.cmd("cont")

    def stage(data: bytes) -> None:
        q.cmd("stop")
        if mmio.read(inctr) & 0x4000:
            raise RuntimeError("overwriting a pending B IN packet")
        mmio.write(0x2C, inp | 0x0800)  # D1FIFO, 32-bit, little endian
        # Leave the final short word at its real width. BVAL commits the packet.
        words = [f"writel {USB + 0x1C:#x} {int.from_bytes(data[i:i+4], 'little'):#x}"
                 for i in range(0, len(data) - len(data) % 4, 4)]
        words += [f"writeb {USB + 0x1C:#x} {b}" for b in data[len(data) - len(data) % 4:]]
        mmio.commands(*words)
        mmio.write(0x2E, 0x8000)
        q.cmd("cont")
        wait_ms()

    b = connect(bsock)
    try:
        incoming = b"USB-B OUT: \x00\x01\xfe\xfd\xff independent\r\n"
        mmio.write(0x2C, outp | 0x8800)  # RCNT, 32-bit
        b.sendall(incoming)
        deadline = time.monotonic() + 10
        while not mmio.read(0x2E) & 0x2000:
            if time.monotonic() > deadline:
                raise TimeoutError("no B OUT packet")
            time.sleep(0.01)
        count = mmio.read(0x2E) & 0x0FFF
        data = b"".join(int(x.split()[1], 0).to_bytes(4, "little") for x in
                        mmio.commands(*[f"readl {USB + 0x1C:#x}" for _ in range((count + 3) // 4)]))
        r.check("B chardev bytes reach its bulk OUT FIFO", data[:count] == incoming, data[:count].hex())
        mmio.write(0x2E, 0x4000)  # BCLR
        outgoing = b"USB-B IN: \xff\xfd\xfe\x01\x00 independent\r\n"
        stage(outgoing)
        got = bytearray()
        while len(got) < len(outgoing):
            chunk = b.recv(len(outgoing) - len(got))
            if not chunk:
                break
            got.extend(chunk)
        r.check("B bulk IN reaches its chardev exactly", got == outgoing, got.hex())
    except BaseException:
        b.close()
        raise
    # Stop reading B until its backend and bounded TX queue fill. The next
    # packet must stay in the USB plane, without blocking QEMU or dropping it.
    packets = []
    for i in range(4096):         # cap at 2 MiB, beyond a local socket's buffer
        data = bytes((i + j) & 255 for j in range(512))
        packets.append(data)
        stage(data)
        if mmio.read(inctr) & 0x4000:
            break
    pending = bool(mmio.read(inctr) & 0x4000)
    r.check("unread B retains its pending USB packet", pending, f"after {len(packets) * 512} bytes")
    for payload, want in (((0x19, 0x00), b"\x19\x00\xa4"), ((0x04,), None), ((0x03,), None)):
        rep = civ.cmd(*payload)
        r.check(f"A answers {bytes(payload).hex(' ')} while B is blocked",
                rep == want if want else rep.startswith(bytes(payload)), rep.hex(" "))
    try:
        expected, got = b"".join(packets), bytearray()
        while len(got) < len(expected):
            chunk = b.recv(len(expected) - len(got))
            if not chunk:
                break
            got.extend(chunk)
        r.check("B resumes with all queued bytes in order", got == expected, f"{len(got)} bytes")
        wait_ms()
        r.check("B USB packet acknowledged after drain", not mmio.read(inctr) & 0x4000)
    finally:
        b.close()
    # Restore the firmware's register selection and interrupt enables.
    q.cmd("stop")
    mmio.write(0x46, 0xFFFF & ~mask)
    mmio.write(0x48, 0xFFFF & ~mask)
    mmio.write(0x4A, 0xFFFF & ~mask)
    mmio.write(outctr, 1)
    for off, value in saved.items():
        mmio.write(off, value)
    q.cmd("cont")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--firmware", type=Path)
    ap.add_argument("--out", type=Path)
    ap.add_argument("--secs", type=int, default=600)
    ap.add_argument("--pipe", action="store_true", help="use FIFOs instead of local sockets")
    a = ap.parse_args()
    if a.pipe:
        os.environ["ICOM_QMP_PIPE"] = "1"
    if a.out:
        a.out = a.out.resolve()
    r = civ_check.Run(a, prefix="usbb")
    flash, fpga = probe_boot.PRIVATE / "flash.bin", None
    if a.firmware:
        flash, fpga = a.firmware.resolve() / "flash.bin", a.firmware.resolve() / "fpga-flash.bin"
    qemu = next(p for p in probe_boot.QEMU_CANDIDATES if p.exists())
    qs, cs, bs, ts = (r.dir / n for n in ("qmp.sock", "civ.sock", "usbb.sock", "qtest.sock"))
    def backend(path, name):
        if a.pipe:
            probe_boot.chardev_backend(path, True)
            return f"pipe,id={name},path={path}"
        return f"socket,id={name},path={path},server=on,wait=off"

    qtest = probe_boot.chardev_backend(ts, a.pipe)
    cmd = [str(qemu), "-M", "icom-ic705", "-display", "none", "-kernel", str(flash),
           "-serial", "none", "-monitor", "none", "-qmp", probe_boot.qmp_backend(qs),
           "-chardev", backend(cs, "civ"), "-chardev", backend(bs, "usbb"),
           "-qtest", qtest, "-qtest-log", str(r.dir / "qtest.log"),
           *probe_boot.board_args(fpga_flash=fpga, flash=flash)]
    (r.dir / "cmd").write_text(shlex.join(cmd) + "\n")
    print(f"run dir: {r.dir}", flush=True)
    env = dict(os.environ, RZA1H_DEBUG="usb")
    proc = subprocess.Popen(cmd, env=env, stdout=open(r.dir / "qemu.log", "w"), stderr=subprocess.STDOUT)
    try:
        q = probe_boot.Qmp(qs)
        if not a.pipe:
            q.s.settimeout(10)
        start, vms = time.monotonic(), 0
        while time.monotonic() - start < a.secs and proc.poll() is None:
            vms = q.cmd("qom-get", path="/machine", property="vclock-ms").get("return", 0)
            if vms >= civ_check.MAIN_SCREEN_VMS:
                break
            time.sleep(0.5)
        if r.check("boot to the main screen", proc.poll() is None and vms >= civ_check.MAIN_SCREEN_VMS,
                   f"guest {vms} ms"):
            civ = civ_check.Civ(cs, r.log)
            civ_check.checks(r, civ, q)
            transport(r, q, Qtest(ts), civ, bs)
            civ.close()
        q.cmd("quit")
    except (OSError, RuntimeError, civ_check.CivError) as e:
        r.check("USB serial check completed", False, str(e))
    finally:
        if proc.poll() is None:
            proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
        r.logf.close()
    failed = sum(not ok for _, ok, _ in r.results)
    print(f"{len(r.results) - failed}/{len(r.results)} passed; log {r.dir / 'civ.log'}")
    return int(bool(failed))


if __name__ == "__main__":
    raise SystemExit(main())
