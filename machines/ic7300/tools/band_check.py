#!/usr/bin/env python3
"""Check which frequencies the IC-7300 accepts and transmits on, per market version.

Built 23 Nov 2026 with ic7300.c's diode matrix. The firmware takes its band plan from the
configuration diodes it scans at boot (notes/diode-matrix.md, notes/band-plans.md); before
the matrix was modelled it saw no diodes at all and refused everything above 30 MHz. This
boots stock firmware headless once per board and drives it as an operator would:

  CI-V 05     set 0.5, 1.9, 3.6, 7.1, 14.1, 28.5, 50.1, 52 and 70.1 MHz; 05 must answer FB
              where the board receives and FA where it doesn't, and 03 must read the new
              frequency back (or the old one after an FA).
  the dial    from 29.999 MHz, 200 counts of MAIN DIAL over the front panel's socket: past
              30 MHz on a stock board. This is the front panel, not CI-V, so a CI-V-only
              fault and a radio-wide one tell apart.
  TX          keyed at 50.1 MHz at 50 % (50 W) and 70.1 MHz at 100 % (50 W, 4 m's maximum)
              in RTTY (a carrier): the PA model says whether the firmware let it key, and
              with what power. Every version receives 0.03-74.8 MHz; what differs is
              transmit, and 70 MHz is in the EUR/ITR/ESP plans only.

Boards: the default (EUR, as a UK radio), `region=usa`, and `diodes=0` (the old, unmodelled
matrix: every diode absent), which must still show the fault, so the check is known to
detect it. Screens go to --out (default $RUNNER_OUT, or a scratch directory). Exits 0 when
every check passes. About two minutes on the build host:
    bash -c '"$PY" machines/ic7300/tools/band_check.py'

Transmit: the emulated radio only. Nothing radiates; it is unkeyed after every key-up.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fpctl_check import Civ, Fpctl, Qmp  # noqa: E402
from qemu_launch import FLASH, HERE, QEMU, RTC_PINNED, free_tcp_port  # noqa: E402

PY = sys.executable
TOOLS = Path(__file__).resolve().parent
FREQS = (500_000, 1_900_000, 3_600_000, 7_100_000, 14_100_000, 28_500_000,
         50_100_000, 52_000_000, 70_100_000)

# (name, -M option or None, receives above 30 MHz, transmits on 50.1, transmits on 70.1)
BOARDS = (
    ("eur", None, True, True, True),
    ("usa", "region=usa", True, True, False),
    ("no-diodes", "diodes=0", False, None, None),
)


def kv(text: str) -> dict:
    return dict(w.split("=", 1) for w in text.split() if "=" in w)


def bcd_freq(hz: int) -> bytes:
    return bytes.fromhex(f"{hz:010d}")[::-1]


def run_board(board: tuple, eeprom: Path, out: Path, icount: str) -> list[str]:
    """Boot one board and check it; return the report lines (PASS/FAIL ...)."""
    name, opt, vhf_rx, tx50, tx70 = board
    lines: list[str] = []
    fails = 0
    work = Path(tempfile.mkdtemp(prefix="band-"))
    civ_port = free_tcp_port()
    cmd = [str(QEMU), "-M", "icom-ic7300", "-display", "none", "-kernel", str(FLASH),
           "-monitor", "none", "-M", f"eeprom-image={eeprom}", "-icount", icount,
           *RTC_PINNED, "-serial", f"tcp:127.0.0.1:{civ_port},server=on,wait=off",
           "-qmp", f"unix:{work / 'q.sock'},server,nowait",
           "-chardev", f"socket,id=fpctl,path={work / 'fp.sock'},server=on,wait=off"]
    if opt:
        cmd += ["-M", opt]
    proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=open(out / f"qemu-{name}.log", "w"))
    civ = None

    def check(what: str, ok: bool, detail) -> None:
        nonlocal fails
        lines.append(f"{'PASS' if ok else 'FAIL'}  [{name}] {what}: {detail}")
        fails += not ok

    try:
        q = Qmp(work / "q.sock")
        fp = Fpctl(work / "fp.sock")

        def vms() -> int:
            return int(q.cmd("qom-get", path="/machine", property="vclock-ms")["return"])

        def wait_vms(ms: int) -> None:
            end, deadline = vms() + ms, time.time() + 600
            while vms() < end and time.time() < deadline:
                time.sleep(0.1)

        wait_vms(28000)
        civ = Civ(civ_port)
        diodes = q.cmd("qom-get", path="/machine", property="diodes")["return"]
        check("radio up (CI-V 03 answers)", len(civ.ask(b"\x03")) >= 6,
              f"diodes {diodes:#08x}")
        check("RTTY mode", civ.ask(b"\x06\x04") == b"\xfb", "06 04 -> FB")

        for hz in FREQS:
            before = civ.freq()
            r = civ.ask(b"\x05" + bcd_freq(hz))
            wait_vms(300)
            now = civ.freq()
            want = hz < 30_000_000 or vhf_rx
            ok = (r == b"\xfb" and now == hz) if want else (r == b"\xfa" and now == before)
            check(f"{hz / 1e6:g} MHz {'accepted' if want else 'refused'} (05, 03)", ok,
                  f"05 -> {r.hex()}, 03 -> {now}")

        civ.ask(b"\x05" + bcd_freq(29_999_000))
        wait_vms(300)
        fp.cmd("enc MAIN_DIAL 200 exact")
        wait_vms(500)
        now = civ.freq()
        check(f"dial from 29.999 MHz {'crosses' if vhf_rx else 'stays below'} 30 MHz",
              (now == 30_001_000) if vhf_rx else (now < 30_000_000), f"03 -> {now}")
        q.cmd("screendump", filename=str(work / "s.ppm"))
        Image.open(work / "s.ppm").save(out / f"{name}-dial.png")

        # (frequency, RF POWER, transmits, watts): RF POWER is kept per band group, so each
        # is set after the move. 50 % on 6 m is 50 W of its 100 W; 4 m's full power is 50 W.
        for hz, rf, want, watts in ((50_100_000, 128, tx50, 50), (70_100_000, 255, tx70, 50)):
            if want is None:
                continue
            civ.ask(b"\x05" + bcd_freq(hz))
            wait_vms(500)
            civ.ask(b"\x14\x0a" + bytes.fromhex(f"{rf:04d}"))
            wait_vms(300)
            civ.ask(b"\x1c\x00\x01")
            try:
                wait_vms(800)
                pa = kv(q.cmd("qom-get", path="/machine/dsp", property="tx-meters")["return"])
            finally:
                civ.ask(b"\x1c\x00\x00")
                wait_vms(500)
            keyed = pa.get("tx") == "1"
            po = float(pa.get("po", "0W").rstrip("W"))
            check(f"{hz / 1e6:g} MHz, RF POWER {rf}/255: "
                  f"{f'{watts} W' if want else 'TX inhibited'}",
                  keyed == want and (not want or abs(po - watts) < 5),
                  f"PA tx={pa.get('tx')} po={pa.get('po')}")
    except (OSError, RuntimeError, KeyError) as e:
        check("ran to the end", False, f"{e.__class__.__name__}: {e}")
    finally:
        if civ:
            try:
                civ.ask(b"\x1c\x00\x00")
            except (OSError, RuntimeError):
                pass
        proc.kill()
    lines.append(f"[{name}] {fails} failure(s)")
    return lines


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, default=Path(os.environ.get("RUNNER_OUT") or
                                                     tempfile.mkdtemp(prefix="band-")))
    ap.add_argument("--icount", default="shift=1,sleep=off")
    a = ap.parse_args()
    a.out.mkdir(parents=True, exist_ok=True)
    if not FLASH.exists():
        subprocess.run([PY, str(TOOLS / "build_flash.py")], check=True, stdout=subprocess.DEVNULL)
    eeprom = HERE / "riic2_eeprom.img"     # the auto-boot image, built as it is everywhere
    if not eeprom.exists():
        subprocess.run([PY, str(TOOLS / "build_riic_eeprom_image.py")], check=True,
                       stdout=subprocess.DEVNULL)
    # one emulator per board, at once: each boot is independent, and three in a row would
    # triple the run for nothing
    with ThreadPoolExecutor(len(BOARDS)) as pool:
        reports = list(pool.map(lambda b: run_board(b, eeprom, a.out, a.icount), BOARDS))
    fails = 0
    for lines in reports:
        print("\n".join(lines), flush=True)
        fails += sum(line.startswith("FAIL") for line in lines)
    print(f"{'PASS' if not fails else 'FAIL'}: band check, {fails} failure(s); screens in {a.out}")
    return 1 if fails else 0


if __name__ == "__main__":
    raise SystemExit(main())
