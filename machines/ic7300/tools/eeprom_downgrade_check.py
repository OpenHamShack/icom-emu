#!/usr/bin/env python3
"""Does a downgrade keep the radio's adjustment block (EEPROM 0x3ec0..0x3f73)? PASS/FAIL.

Built 22 Nov 2026 to settle a disagreement between two notes: firmware-versions.md said
the 0x3ec0 block survives a downgrade, firmware-versions-diff.md said nobody knew. It
matters because that block is the radio's factory calibration (S-meter, Po, ALC, SWR;
build_riic_eeprom_image.tx_adjust() has the layout), and a downgrade that wiped it would
leave a real radio's meters reading nothing until it went back to Icom.

    eeprom_downgrade_check.py --new 7300_142.dat --old 7300_114.dat [--old 7300_130.dat ...]
    bash -c '"$PY" machines/ic7300/tools/eeprom_downgrade_check.py \
        --new private/ic7300/versions/7300_142.dat --old private/ic7300/versions/7300_114.dat'

What it does, per --old release, on a private EEPROM file:
  1. the tracked factory image, with every byte of 0x3ec0..0x3f73 set to a distinctive
     non-zero pattern (no factory block looks like it, so "survived" cannot be luck);
  2. the --new release switches on (POWER), runs, and is switched off with POWER held, as a
     person would: the EEPROM is then in the new release's format, the block as it left it;
  3. the --old release switches on the same file. Finding a format it doesn't know, it waits
     for POWER, then rewrites the EEPROM in its own format; it runs, and is switched off the
     same way;
  4. compare. The block passes if it is byte-identical before and after step 3.
It also prints the format signature at 0x3e80 after each step and how many bytes outside
the block step 3 changed, so the result shows the rewrite really happened.

First run, 22 Nov 2026 on the build host (1.42 -> 1.14 and 1.42 -> 1.30, about 9 minutes): both PASS.
1.14 rewrote 3,422 bytes and the signature to V3.41, 1.30 3,429 bytes and V4.61; the block was
untouched both times.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fw_smoke import Radio, power_up  # noqa: E402
from screenshot import qmp_cmd  # noqa: E402

TOOLS = Path(__file__).resolve().parent
BLOCK = range(0x3EC0, 0x3F74)          # the 0xb4-byte adjustment block
SIGNATURE = slice(0x3E80, 0x3E90)
POWER_BIT = 0x3E00                     # bit 7: set while on, cleared by a proper power-off


def pattern() -> bytes:
    # Every byte non-zero and different from its neighbours; not a plausible calibration.
    return bytes(((i * 37) + 0x5A) & 0xFF or 0xA5 for i in range(len(BLOCK)))


def build_flash(dat: Path, out: Path) -> str:
    r = subprocess.run([sys.executable, str(TOOLS / "build_flash.py"), "--dat", str(dat),
                        "--out", str(out), "--json"], capture_output=True, text=True, check=True)
    return json.loads(r.stdout)["version"]


def session(flash: Path, eeprom: Path, work: Path, log: Path, icount: str,
            during=None) -> dict:
    """Switch on with POWER, run a while, switch off with POWER held; what happened.

    `during(radio)`, if given, runs once the radio is up and before it is switched off
    (eeprom_upgrade_check.py sets and reads settings there); its result is "during".
    """
    # Radio waits for the QMP socket to appear; one left by the previous session would let
    # it connect before this QEMU is listening.
    for sock in ("q.sock", "fp.sock", "civ.sock"):
        (work / sock).unlink(missing_ok=True)
    radio = Radio(flash, eeprom, work, icount, log)
    try:
        freq, t = power_up(radio, True, 90)
        if freq is None:
            return {"on": False}
        radio.wait_guest(10.0)       # let the format rewrite and the first saves finish
        result = {"on": True, "boot_s": round(t, 1)}
        if during:
            result["during"] = during(radio)
            radio.wait_guest(3.0)    # the write-back pump sends 32 bytes a tick
        # Off the way webpanel.py does it: hold POWER until the LED goes out (the firmware
        # counts the 2 s itself), then give the EEPROM writes of the power-off path time.
        qmp_cmd(radio.qmp, "qom-set", path="/machine", property="pwrk-hold-ms", value=10000)
        start = radio.vclock()
        off = False
        while radio.vclock() - start < 15:
            led = qmp_cmd(radio.qmp, "qom-get", path="/machine/frontpanel",
                          property="power-led")["return"]
            if not led:
                off = True
                break
            radio.wait_guest(0.25)
        radio.wait_guest(5.0)
        result["off"] = off
        return result
    finally:
        radio.close()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--new", type=Path, required=True, help="update file the radio starts on")
    ap.add_argument("--old", type=Path, action="append", required=True, help="release to downgrade to")
    ap.add_argument("--icount", default="shift=1,sleep=off")
    ap.add_argument("--keep", type=Path, help="copy the EEPROM files here")
    args = ap.parse_args(argv)
    out_dir = args.keep or (Path(os.environ["RUNNER_OUT"]) if os.environ.get("RUNNER_OUT") else None)

    from build_riic_eeprom_image import build as build_eeprom
    import contextlib
    import io

    fails = 0
    work = Path(tempfile.mkdtemp(prefix="eedg", dir=os.environ.get("TMPDIR")))
    try:
        new_flash = work / "new.bin"
        new_v = build_flash(args.new, new_flash)
        start = work / "start.img"
        with contextlib.redirect_stdout(io.StringIO()):
            build_eeprom(start, pwrk_hold=True)
        img = bytearray(start.read_bytes())
        img[BLOCK.start:BLOCK.stop] = pattern()
        start.write_bytes(img)

        # Step 2 once; each --old release then starts from a copy of its result.
        on_new = work / "on_new.img"
        shutil.copy(start, on_new)
        s = session(new_flash, on_new, work, work / "qemu-new.log", args.icount)
        a = on_new.read_bytes()
        print(f"{new_v}: {s}; signature {a[SIGNATURE]!r}, power bit {a[POWER_BIT] >> 7}, "
              f"block {'= pattern' if a[BLOCK.start:BLOCK.stop] == pattern() else 'CHANGED'}", flush=True)
        if not s.get("on"):
            print("FAIL: the new release did not switch on")
            return 1

        for dat in args.old:
            flash = work / f"{dat.stem}.bin"
            v = build_flash(dat, flash)
            ee = work / f"{dat.stem}.img"
            shutil.copy(on_new, ee)
            s = session(flash, ee, work, work / f"qemu-{dat.stem}.log", args.icount)
            b = ee.read_bytes()
            outside = sum(x != y for i, (x, y) in enumerate(zip(a, b)) if i not in BLOCK)
            same = a[BLOCK.start:BLOCK.stop] == b[BLOCK.start:BLOCK.stop]
            ok = bool(s.get("on")) and same and b[SIGNATURE] != a[SIGNATURE]
            fails += not ok
            changed = [hex(BLOCK.start + i) for i in range(len(BLOCK))
                       if a[BLOCK.start + i] != b[BLOCK.start + i]]
            print(f"{'PASS' if ok else 'FAIL'} {new_v} -> {v}: {s}; signature {b[SIGNATURE]!r}, "
                  f"power bit {b[POWER_BIT] >> 7}, {outside} bytes changed outside the block, "
                  f"block {'unchanged' if same else f'{len(changed)} bytes changed, first {changed[:8]}'}",
                  flush=True)
            if out_dir:
                out_dir.mkdir(parents=True, exist_ok=True)
                shutil.copy(ee, out_dir / f"after_{dat.stem}.img")
        if out_dir:
            shutil.copy(on_new, out_dir / "after_new.img")
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return 1 if fails else 0


if __name__ == "__main__":
    raise SystemExit(main())
