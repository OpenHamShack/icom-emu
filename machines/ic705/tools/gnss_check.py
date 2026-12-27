#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Check native GPS and the app_run.Gps SCIF2 stand-in against stock 705E140.

No network/sockets, guest RAM writes or CI-V setting commands. QMP uses stdio;
fpctl, USB CI-V and the optional external GPS use local pipe chardevs. Screens
contain Icom pixels and belong under private/ or an external --out directory.
"""
from __future__ import annotations

import argparse
import datetime as dt
import os
import re
import select
import shlex
import subprocess
import threading
import time
from pathlib import Path

from PIL import Image

import app_run
import civ_check
import probe_boot
from rf_power_check import Pipe, Qmp


class PipeGps(app_run.Gps):
    """Use the existing demo's receiver loops/sentences over a FIFO transport."""
    def __init__(self, radio, pipe):
        self.radio, self.lat, self.lon, self.alt = radio, 56.0, -3.2, 50.0
        self.running, self.commands = True, []
        self.pipe = pipe
        self.s = self
        self.threads = [threading.Thread(target=f, daemon=True) for f in (self._rx, self._tx)]
        for t in self.threads:
            t.start()

    def recv(self, size):
        while not self.radio.closing:
            if select.select([self.pipe.rx], [], [], 0.1)[0]:
                return os.read(self.pipe.rx, size)
        return b""

    def sendall(self, data):
        self.pipe.send(data)


class Run:
    def __init__(self, a, external):
        self.a, self.external = a, external
        self.out = a.out / ("external" if external else "native")
        self.out.mkdir(parents=True)
        self.lock = threading.Lock()
        self.closing = False
        self.base = dt.datetime(2026, 11, 21, 23, 59, 45, tzinfo=dt.timezone.utc)
        self.fp, self.civpipe = Pipe(self.out / "fp"), Pipe(self.out / "civ")
        self.gpspipe = Pipe(self.out / "gps") if external else None
        qemu = next(p for p in probe_boot.QEMU_CANDIDATES if p.exists())
        flash = probe_boot.PRIVATE / "flash.bin"
        cmd = [str(qemu), "-M", "icom-ic705", "-display", "none", "-kernel", str(flash),
               "-serial", "none", "-monitor", "none", "-qmp", "stdio",
               "-chardev", f"pipe,id=fpctl,path={self.out}/fp",
               "-chardev", f"pipe,id=civ,path={self.out}/civ",
               *probe_boot.board_args(flash=flash),
               "-rtc", "base=2026-11-21T23:59:45,clock=vm",
               "-global", "ic705-gnss.lat=56", "-global", "ic705-gnss.lon=-3.2",
               "-global", "ic705-gnss.alt=50", "-global", "ic705-gnss.fix=on"]
        if external:
            cmd += ["-serial", "none", "-chardev", f"pipe,id=gps,path={self.out}/gps",
                    "-serial", "chardev:gps"]
        (self.out / "cmd").write_text(shlex.join(cmd) + "\n")
        self.log = open(self.out / "qemu.log", "w")
        self.civlog = open(self.out / "civ.log", "w")
        self.proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=self.log, bufsize=0,
                                     env={**os.environ, "RZA1H_DEBUG": "gnss"})
        self.q = Qmp(self.proc)
        self.gps = PipeGps(self, self.gpspipe) if external else None
        self.civ = civ_check.Civ(self.out / "civ", lambda s: self.civlog.write(s + "\n"))

    def cmd(self, execute, **args):
        with self.lock:
            return self.q.cmd(execute, **args)

    def vms(self):
        return self.cmd("qom-get", path="/machine", property="vclock-ms")

    def utc(self):
        return self.base + dt.timedelta(milliseconds=self.vms())

    def wait(self, ms):
        end, deadline = self.vms() + ms, time.monotonic() + self.a.secs
        while self.vms() < end:
            if self.proc.poll() is not None or time.monotonic() > deadline:
                raise TimeoutError("guest wait timed out")
            time.sleep(0.03)

    def control(self, line):
        self.fp.send((line + "\n").encode())
        return self.fp.read_until(b"\n").decode().strip()

    def prop(self, name, value):
        self.cmd("qom-set", path="/machine/gnss", property=name, value=value)

    def position(self):
        return self.civ.cmd(0x23, 0, timeout=15)

    def shot(self, name):
        p = self.out / (name + ".ppm")
        self.cmd("screendump", filename=str(p))
        Image.open(p).save(p.with_suffix(".png"))
        p.unlink()

    def screen(self):
        for line in ("press MENU", "tap 275 243", "tap 145 185", "tap 120 240"):
            assert self.control(line) == "ok", line
            self.wait(650)

    def close(self):
        self.closing = True
        if self.gps:
            for t in self.gps.threads:
                t.join(timeout=2)
        self.civ.close()
        if self.proc.poll() is None:
            self.cmd("quit")
        self.proc.wait(timeout=10)
        for pipe in (self.fp, self.civpipe, self.gpspipe):
            if pipe:
                pipe.close()
        self.log.close()
        self.civlog.close()


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", type=Path, default=probe_boot.PRIVATE / "runs" / "gnss")
    ap.add_argument("--secs", type=int, default=600, help="wall cap per guest wait")
    ap.add_argument("--mode", choices=("native", "external", "both"), default="both")
    a = ap.parse_args()
    a.out = a.out.resolve() / time.strftime("%Y%m%d-%H%M%S")
    for external in (False, True):
        if a.mode != "both" and external != (a.mode == "external"):
            continue
        r = Run(a, external)
        print(f"artifacts: {r.out}", flush=True)
        try:
            r.wait(18000)
            assert r.cmd("qom-get", path="/machine/bt", property="lat") == 56
            assert r.cmd("qom-get", path="/machine/gnss", property="lon") == -3.2
            r.screen()
            r.shot("position-io86ja")
            position = r.position()
            print(f"{'external' if external else 'native'} CI-V 23 00: {position.hex(' ')}",
                  flush=True)
            expected = bytes.fromhex("23 00 56 00 00 00 01 00 03 12 00 00 00 00 05 00 00 00 00 00 00 00")
            assert len(position) == 29 and position[:22] == expected, "wrong fix or altitude"
            reported = dt.datetime.strptime(position[-7:].hex(), "%Y%m%d%H%M%S").replace(
                tzinfo=dt.timezone.utc)
            assert reported.date() == dt.date(2026, 11, 22), "RTC midnight did not roll over"
            assert 0 <= (r.utc() - reported).total_seconds() < 3, "GPS time differs from RTC"
            if not external:
                for name, value in (("lat", 91), ("lon", -181), ("alt", 100001)):
                    try:
                        r.prop(name, value)
                    except RuntimeError:
                        pass
                    else:
                        raise AssertionError(f"accepted invalid {name}")
                assert r.control("gps nan 0 0").startswith("err ")
                assert r.control("gps 0 181 0").startswith("err ")
                assert r.cmd("qom-get", path="/machine/gnss", property="lat") == 56
                assert r.control("gps off") == "ok"
                r.wait(10000)
                r.shot("fix-off")
                off = r.position()
                print(f"fix off CI-V: {off.hex(' ')}", flush=True)
                assert off[13:17] == b"\xff" * 4, "firmware still reports a fixed altitude"
                assert r.control("gps on") == "ok"
                r.wait(3000)
                assert r.position()[:22] == expected, "gps on lost the stored position"
                assert r.control("gps -33.9 151.2 -5.5") == "ok"
                r.wait(4000)
                r.shot("position-qf56oc")
                moved = r.position()
                print(f"moved CI-V: {moved.hex(' ')}", flush=True)
                assert moved[:17] == bytes.fromhex(
                    "23 00 33 54 00 00 00 01 51 12 00 00 01 00 00 55 01"), "wrong moved fix"
                r.prop("lat", 56)
                r.prop("lon", -3.2)
                r.prop("alt", 50)
                r.prop("fix", True)
                r.wait(4000)
                r.shot("qmp-restored-io86ja")
                assert r.position()[:22] == expected, "QMP position did not restore"
                r.cmd("stop")
                before = r.vms()
                time.sleep(1.1)
                assert r.vms() == before, "GPS clock advanced while paused"
                r.cmd("cont")
            else:
                assert "GSP" in r.gps.commands and "GSTP" in r.gps.commands
            r.log.flush()
            log = (r.out / "qemu.log").read_text()
            if external:
                assert "GPRMC" not in log and 'cmd "@' not in log, "built-in peer competed with chardev"
            else:
                epochs = re.findall(r"vt=(\d+)\.000000\] GPRMC,([^,]+),[AV],.*?,(\d{6}),,,[AN]", log)
                assert len(epochs) >= 20, "not enough native epochs"
                for sec, hms, date in epochs:
                    expected_time = r.base + dt.timedelta(seconds=int(sec))
                    assert hms == expected_time.strftime("%H%M%S.00")
                    assert date == expected_time.strftime("%d%m%y")
                seconds = [int(e[0]) for e in epochs]
                assert all(b == a + 1 for a, b in zip(seconds, seconds[1:])), "GPS cadence differs from 1 Hz"
            print(f"PASS: {'external app_run.Gps' if external else 'native GPS'}", flush=True)
        finally:
            r.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
