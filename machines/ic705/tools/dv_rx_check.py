#!/usr/bin/env python3
"""Receive a synthetic D-STAR call through the IC-705's DV DSP SPI link.

Only emulator inputs are changed: CI-V selects DV, QOM queues decoded DSP
reports, and QMP reads RAM/screens to check the firmware's RX application.
No AMBE audio, GMSK, RF, or real radio is involved. Uses FIFO CI-V and stdio
QMP so local socket permission is unnecessary. Run with emu/.venv/bin/python3.
Screens/logs stay under private/ or --out; firmware bytes are never fixtures.
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import shlex
import subprocess
import time

from PIL import Image

import probe_boot
from civ_check import Civ, CivError, bcd_freq
from standby_check import Qmp


def header_crc(data: bytes) -> bytes:
    """D-STAR PFCS: reflected CCITT, FFFF initial/final XOR, low byte first."""
    crc = 0xffff
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = (crc >> 1) ^ (0x8408 if crc & 1 else 0)
    return (crc ^ 0xffff).to_bytes(2, "little")


def make_header(caller: str, rpt1: str, rpt2: str) -> bytes:
    """JARL radio header: flags, RPT2, RPT1, YOUR, MY, MY suffix, PFCS."""
    def call(text, size=8):
        value = text.encode("ascii")
        if not 1 <= len(value) <= size or any(c not in b" ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789/" for c in value):
            raise ValueError(f"invalid {size}-byte callsign: {text!r}")
        return value.ljust(size, b" ")

    data = bytes(3) + call(rpt2) + call(rpt1) + call("CQCQCQ") + call(caller) + b"EMU "
    return data + header_crc(data)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", type=Path, default=probe_boot.PRIVATE / "runs")
    ap.add_argument("--firmware", type=Path, help="build_flash.py --out-dir directory")
    ap.add_argument("--secs", type=int, default=600, help="total wall-clock cap")
    ap.add_argument("--caller", default="N0EMU")
    ap.add_argument("--rpt1", default="N0EMU  B")
    ap.add_argument("--rpt2", default="N0EMU  G")
    ap.add_argument("--message", default="HELLO FROM EMULATOR")
    a = ap.parse_args()
    header = make_header(a.caller, a.rpt1, a.rpt2)
    message = a.message.encode("ascii")
    if not 1 <= len(message) <= 20 or any(c < 32 or c > 126 for c in message):
        ap.error("--message must contain 1..20 printable ASCII characters")
    message = message.ljust(20, b" ")
    run = a.out.resolve() / time.strftime("dv-rx-%Y%m%d-%H%M%S")
    run.mkdir(parents=True)
    flash = a.firmware / "flash.bin" if a.firmware else probe_boot.PRIVATE / "flash.bin"
    fpga = a.firmware / "fpga-flash.bin" if a.firmware else None
    qemu = next(p for p in probe_boot.QEMU_CANDIDATES if p.exists())
    csock = run / "civ"
    probe_boot.chardev_backend(csock, True)
    cmd = [str(qemu), "-M", "icom-ic705", "-display", "none", "-kernel", str(flash),
           "-serial", "none", "-monitor", "none", "-qmp", "stdio",
           "-chardev", f"pipe,id=civ,path={csock}", *probe_boot.board_args(fpga_flash=fpga, flash=flash)]
    (run / "cmd").write_text(shlex.join(cmd) + "\n")
    print(f"run dir: {run}", flush=True)
    with (run / "qemu.log").open("w") as log, (run / "civ.log").open("w") as civlog:
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log,
                                env=dict(os.environ, RZA1H_DEBUG="dvdsp"))
        civ = None
        try:
            q = Qmp(proc, a.secs)

            def wait(ms):
                q.until(q.get("vclock-ms") + ms)

            def prop(name):
                return q.cmd("qom-get", path="/machine/dvdsp", property=name)

            def event(kind, data):
                q.cmd("qom-set", path="/machine/dvdsp", property="event",
                      value=bytes([kind, *data]).hex(" "))

            def ram(addr, size):
                path = run / "read.bin"
                q.cmd("pmemsave", val=addr, size=size, filename=str(path))
                data = path.read_bytes()
                path.unlink()
                return data

            def shot(name):
                path = run / f"{name}.ppm"
                q.cmd("screendump", filename=str(path))
                with Image.open(path) as im:
                    im.save(path.with_suffix(".png"))
                path.unlink()

            def check(name, ok):
                if not ok:
                    raise AssertionError(name)
                print(f"PASS: {name}", flush=True)

            q.until(20000)
            shot("main")
            check("DV DSP idle in USB", not prop("enabled"))
            try:
                event(0x02, b"\x08\x00")
            except RuntimeError:
                pass
            else:
                raise AssertionError("RX accepted outside DV")
            civ = Civ(csock, lambda s: (civlog.write(s + "\n"), civlog.flush()))
            check("CI-V selects 145.670 MHz", civ.cmd(0x05, *bcd_freq(145_670_000)) == b"\xfb")
            check("CI-V selects DV", civ.cmd(0x06, 0x17, 0x01) == b"\xfb")
            wait(1000)
            check("firmware reports DV mode", civ.cmd(0x04)[1] == 0x17)
            check("DV mode/configuration reached DSP", prop("enabled") and prop("configurations") >= 3)
            for bad in ("", "02 0", "02 08 00 00", "04 00", "ff 00", "08 zz"):
                try:
                    q.cmd("qom-set", path="/machine/dvdsp", property="event", value=bad)
                except RuntimeError:
                    pass
                else:
                    raise AssertionError(f"malformed event accepted: {bad!r}")
            check("malformed events rejected without queuing", prop("events") == 0)
            shot("dv")
            # Queue two unequal-sized reports together, exercising the 45-byte
            # transaction boundary (the header alone fills one transaction).
            event(0x02, b"\x08\x00")
            event(0x04, header + b"\x00")
            wait(500)
            check("DSP header consumed by firmware", ram(0x205d9e76, 41) == header)
            app = ram(0x203e23c1, 36)
            check("application caller and suffix", app[:12] == header[27:39])
            check("application RPT1/RPT2/YOUR", app[12:36] == header[11:19] + header[3:11] + header[19:27])
            shot("rx-header")
            # Type 08 is a descrambled pair of 3-byte slow-data fields plus
            # DSP status. Four blocks 40..43 carry five text bytes apiece.
            for i in range(4):
                event(0x08, bytes([0x40 + i]) + message[5 * i:5 * i + 5] + b"\x00")
                wait(100)
            wait(500)
            check("slow-data message assembled by firmware", ram(0x203e24a5, 20) == message)
            shot("rx-message")
            event(0x0c, b"\x00\x00")
            wait(2000)
            check("RX ended in firmware", ram(0x205d9e74, 1)[0] & 8 == 0)
            check("all seven DSP RX reports accepted", prop("events") == 7)
            shot("rx-end")

            def tap(x, y):
                for prop, value in (("x", x), ("y", y), ("pressed", True)):
                    q.cmd("qom-set", path="/machine/touch", property=prop, value=value)
                wait(200)
                q.cmd("qom-set", path="/machine/touch", property="pressed", value=False)
                wait(600)

            # MENU > page 2 > CD (RX HISTORY). The firmware reads the saved
            # EEPROM entry into the UI record at 0x203e2585 (0x20018144 /
            # 0x20221a08), separate from both SPI and current-call buffers.
            q.cmd("qom-set", path="/machine/subcpu", property="status", value="33:08")
            wait(200)
            q.cmd("qom-set", path="/machine/subcpu", property="status", value="33:00")
            wait(600)
            tap(275, 243)
            tap(240, 90)
            shot("rx-history")
            check("RX history contains a saved entry", 0 in ram(0x203ea549, 50))
            record = ram(0x203e2585, 0x45)
            (run / "history.bin").write_bytes(record)
            check("RX history caller and suffix", record[1:13] == header[27:39])
            check("RX history RPT1/RPT2/YOUR", record[13:37] == header[11:19] + header[3:11] + header[19:27])
            check("RX history slow-data message", record[0x31:0x45] == message)
            print(f"PASS: DV receive; screens and logs in {run}", flush=True)
            q.cmd("quit")
            return 0
        except (AssertionError, CivError, RuntimeError, TimeoutError) as e:
            print(f"FAIL: {e}; see {run}", flush=True)
            return 1
        finally:
            if civ:
                civ.close()
            if proc.poll() is None:
                proc.terminate()
            proc.wait(timeout=10)


if __name__ == "__main__":
    raise SystemExit(main())
