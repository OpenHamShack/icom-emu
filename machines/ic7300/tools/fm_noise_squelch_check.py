#!/usr/bin/env python3
"""Check that stock firmware's FM noise squelch follows the RF source: PASS/FAIL.

    fm_noise_squelch_check.py [--dat private/ic7300/versions/7300_142.dat]
                              [--icount shift=1,sleep=off] [--dsp-raw on|off|both]
                              [--sql 60] [--strong -60] [--weak -122] [--settle 6]

Built 27 Dec 2026 with the fake DSP's FM noise answer (fake_dsp.c, "FM noise"). It boots stock
firmware headless (fw_smoke.py's Radio), with the machine's rf-chardev on a socket this tool
plays the live receiver's part on: it sends rf.c's 'L' frames (the passband level) the way
rf_bridge.py does, ten a second. Then it puts the radio in FM (CI-V 06 05 01), sets SQL
(CI-V 14 03) and steps the source through
  SQL 0, no source        open   (control: below the noise range the squelch never shuts)
  SQL --sql, no source    closed (no signal is all noise)
  strong signal           open
  weak signal             closed (a few dB over the noise floor: still noisy)
  strong signal           open
  source stops ('O')      closed
waiting up to --settle guest seconds for each. --sql 60 is in the noise-squelch range: the
decision (0x2004424c, read in code) is always open under 42, decides on noise alone for
42..84, and from 85 up wants the S-meter over its threshold as well. The CI-V level reaches
it unscaled (0x203902e3 reads back what 14 03 set).

What it judges by is the firmware's own state, read over QMP, never the emulator's:
  open    the squelch decision 0x2004424c keeps at 0x203902d9 (1 = open), and the word it
          sends the DSP, 0x00 bit 10 ("receive audio open", notes/dsp-protocol.md), from the
          RZA1H_DEBUG=dsp log;
  noise   the filtered noise reading at 0x2039024c the decision compares (>> 6), shown
          for the record.
Addresses are 1.42's. On main before the fake DSP's noise answer this fails: nothing feeds
0x2039024c, so the squelch can't follow the signal.

--dsp-raw both (the default) runs it twice, with the stock answer path and dsp-raw=on (OHS's).
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import re
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fw_smoke import Radio, civ_reply, power_up  # noqa: E402
from screenshot import hmp  # noqa: E402

TOOLS = Path(__file__).resolve().parent
REPO = TOOLS.parents[2]

# 1.42 RAM, read in code (notes/dsp-protocol.md "FM noise squelch")
SQL_OPEN = 0x203902D9    # 0x2004424c's decision, 1 = open
NOISE = 0x2039024C       # filtered noise, the decision uses >> 6
SQL_EFF = 0x203902E3     # the SQL level the decision uses (0x200443cc's scaling)


class RfSource:
    """Plays rf_bridge.py's part on rf.c's socket: an 'L' frame (dBm x 10) every 100 ms."""

    def __init__(self, path: Path):
        self.path, self.level, self.stop = path, None, False
        self.sock = None
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def set(self, dbm: float | None) -> None:
        if dbm is None and self.level is not None and self.sock:
            with contextlib.suppress(OSError):
                self.sock.sendall(b"RFO\0" + struct.pack("<I", 0))
        self.level = dbm

    def _run(self) -> None:
        while not self.stop:
            if self.sock is None:
                with contextlib.suppress(OSError):
                    s = socket.socket(socket.AF_UNIX)
                    s.connect(str(self.path))
                    self.sock = s
            elif self.level is not None:
                try:
                    self.sock.sendall(b"RFL\0" + struct.pack("<Ii", 4, round(self.level * 10)))
                except OSError:
                    self.sock = None
            time.sleep(0.1)

    def close(self) -> None:
        self.stop = True
        if self.sock:
            self.sock.close()


def xp(radio: Radio, addr: int, size: str) -> int:
    return int(hmp(radio.qmp, f"xp /1{size}x {addr:#x}").split(":")[1].split()[0], 16)


def link_open(log: Path) -> bool | None:
    """0x00 bit 10 in the last 0x00 word the firmware sent the DSP (the dsp debug log)."""
    last = None
    with open(log, errors="replace") as f:
        for line in f:
            m = re.search(r"cmd (00[0-9a-f]{6}) \[00 ", line)
            if m:
                last = int(m.group(1), 16)
    return None if last is None else bool(last & 0x400)


def state(radio: Radio, log: Path) -> tuple[bool | None, bool | None, int]:
    return bool(xp(radio, SQL_OPEN, "b")), link_open(log), xp(radio, NOISE, "h")


def bcd4(v: int) -> tuple[int, int]:
    d = f"{v:04d}"
    return int(d[0:2], 16), int(d[2:4], 16)


def expect(radio: Radio, log: Path, want: bool, settle: float) -> tuple[bool, str]:
    """Wait up to `settle` guest s for both observables to read `want`; how long it took."""
    start = radio.vclock()
    while True:
        fw, link, noise = state(radio, log)
        t = radio.vclock() - start
        if (fw == want and link == want) or t >= settle:
            break
        radio.wait_guest(0.1)
    ok = fw == want and link == want
    return ok, (f"want {'open' if want else 'closed'}: squelch {int(fw)}, link bit10 "
                f"{None if link is None else int(link)}, noise {noise:#06x} (>>6 = "
                f"{noise >> 6}) after {t:.1f} s")


def run_one(args, raw: bool) -> bool:
    work = Path(tempfile.mkdtemp(prefix="fmnoise", dir=os.environ.get("TMPDIR")))
    flash, eeprom = work / "flash.bin", work / "eeprom.img"
    out = subprocess.run([sys.executable, str(TOOLS / "build_flash.py"), "--dat", str(args.dat),
                          "--out", str(flash), "--json"], capture_output=True, text=True)
    version = json.loads(out.stdout or "{}").get("version", "?")
    if out.returncode or version != "1.42":
        print(f"FAIL build: {out.stdout or out.stderr} (the addresses are 1.42's)")
        shutil.rmtree(work, ignore_errors=True)
        return False
    from build_riic_eeprom_image import build as build_eeprom
    with contextlib.redirect_stdout(io.StringIO()):
        build_eeprom(eeprom, pwrk_hold=True)

    rf = work / "rf.sock"
    extra = ["-chardev", f"socket,id=rf,path={rf},server=on,wait=off", "-M", "rf-chardev=rf"]
    extra += ["-M", "dsp-raw=on"] if raw else []
    os.environ["RZA1H_DEBUG"] = "dsp"
    log = work / "qemu.log"
    radio = Radio(flash, eeprom, work, args.icount, log, extra=extra)
    src = RfSource(rf)
    tag = f"dsp-raw={'on' if raw else 'off'}"
    ok = True
    try:
        on = eeprom.read_bytes()[0x3E00] & 0x80
        freq, booted = power_up(radio, not on, args.boot_seconds)
        if freq is None:
            print(f"FAIL {tag} boot: no CI-V reply in {booted:.0f} s guest")
            return False
        radio.wait_guest(2.0)
        r = civ_reply(radio, 0x06, 0x05, 0x01)
        steps = [
            ("SQL 0, no source", 0, None, True),
            (f"SQL {args.sql}, no source", args.sql, None, False),
            (f"strong {args.strong} dBm", None, args.strong, True),
            (f"weak {args.weak} dBm", None, args.weak, False),
            (f"strong {args.strong} dBm", None, args.strong, True),
            ("source stopped", None, None, False),
        ]
        print(f"{tag}: FM -> {r.hex() if r else None}", flush=True)
        for name, sql, dbm, want in steps:
            if sql is not None:
                r = civ_reply(radio, 0x14, 0x03, *bcd4(sql))
                if r != b"\xfb":
                    print(f"FAIL {tag} {name}: 14 03 -> {r.hex() if r else None}")
                    ok = False
                    break
            src.set(dbm)
            good, detail = expect(radio, log, want, args.settle)
            ok = ok and good
            print(f"{'PASS' if good else 'FAIL'} {tag} {name} (SQL level "
                  f"{xp(radio, SQL_EFF, 'b')}): {detail}", flush=True)
    finally:
        src.close()
        radio.close()
        shutil.rmtree(work, ignore_errors=True)
    return ok


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dat", type=Path, default=REPO / "private/ic7300/versions/7300_142.dat")
    ap.add_argument("--icount", default="shift=1,sleep=off", help="'off' for no -icount")
    ap.add_argument("--dsp-raw", choices=("on", "off", "both"), default="both")
    ap.add_argument("--sql", type=int, default=60, help="CI-V 14 03 level, 0..255")
    ap.add_argument("--strong", type=float, default=-60, help="dBm")
    ap.add_argument("--weak", type=float, default=-122, help="dBm")
    ap.add_argument("--settle", type=float, default=6, help="guest seconds per step")
    ap.add_argument("--boot-seconds", type=float, default=60)
    args = ap.parse_args(argv)

    modes = {"on": [True], "off": [False], "both": [False, True]}[args.dsp_raw]
    ok = all([run_one(args, raw) for raw in modes])
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
