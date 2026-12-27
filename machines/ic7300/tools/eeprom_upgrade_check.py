#!/usr/bin/env python3
"""Does an upgrade keep the user's settings, or reset them? Per setting, per release.

Built 22 Nov 2026. firmware-versions-diff.md said any signature mismatch at 0x3e80 makes
the firmware rewrite the EEPROM with its defaults, but the only runs behind that were
downgrades (eeprom_downgrade_check.py). The IC-9700 turned out to convert older layouts on
upgrade, and the 7300's body holds a table of older format signatures, so the question
had to be asked the other way round: put settings a person would notice into an old
release's EEPROM, then switch the newest release on over it.

    eeprom_upgrade_check.py --old 7300_114.dat [--old 7300_130.dat ...] --new 7300_142.dat
    bash -c '"$PY" machines/ic7300/tools/eeprom_upgrade_check.py \\
        --old private/ic7300/versions/7300_114.dat --new private/ic7300/versions/7300_142.dat'

Per --old release, on a private EEPROM file (never the panel's):
  1. the tracked factory image (1.42's format), its 0x3ec0 adjustment block set to the
     distinctive pattern the downgrade check uses;
  2. the old release switches on: finding a newer format it waits for POWER and rewrites
     the EEPROM in its own; it is switched off with POWER held;
  3. switched on again, the old release is given, over CI-V, settings nobody's defaults
     match: MY CALL (1A 05 0091), three SET-menu items, memory channel 07 with a name
     (1A 00), and VFO A's frequency and mode, read back to show it took them; then off;
  4. the new release switches on over that file, the settings are read back over CI-V,
     and it is switched off;
  5. it switches on once more and they are read again: what step 4 showed has to have
     been written in the new layout, not just held in RAM.
Each setting is reported "kept" if the new release reads back what step 3 set, otherwise
"reset" with what it read. The adjustment block, the signature at 0x3e80 and the number of
bytes step 4 changed are printed as well. SET-menu item numbers are the same in every
release (icom-docs ic7300/civ-commands.md: 1.40 added 0198 onwards at the end).

The frequency is the one thing the radio writes only at power-off (the 0x2000 ring), so
it shows whether a clean switch-off on the old release reached the new one.

First run, 22 Nov 2026 on the build host (1.14, 1.30 and 1.40 -> 1.42, about 31 minutes): every
setting kept on all three paths, through both 1.42 switch-ons; signature V4.81 after, the
adjustment block untouched. 1.42 changed 3,049 bytes of 1.14's V3.41 EEPROM and 3,057 of
1.30's V4.61 one (a real re-layout), but one byte of 1.40's V4.71 one: the signature's
digit, so V4.71 and V4.81 share a layout.
"""

from __future__ import annotations

import argparse
import contextlib
import io
import os
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from eeprom_downgrade_check import (BLOCK, SIGNATURE, build_flash, pattern,  # noqa: E402
                                    session)
from fw_smoke import bcd_freq, civ_reply, to_bcd  # noqa: E402

MEM_CH = (0x00, 0x07)
MEM_NAME = b"UPGRADE 07"
MY_CALL = b"G4UPG/TST"


def bcd2(n: int) -> list[int]:
    """A SET-menu value 0000-0255 as CI-V's two BCD bytes."""
    return [(n // 1000) << 4 | (n // 100) % 10, ((n // 10) % 10) << 4 | n % 10]


# (name, 1A 05 item as two BCD bytes, value bytes to set). Values chosen so that no
# release's default matches them: SSB RX bass 05 -> 08, beep level -> 37, TX delay HF
# OFF -> 25 ms.
MENU = [
    ("SSB RX bass (0002)", (0x00, 0x02), [0x08]),
    ("beep level (0021)", (0x00, 0x21), bcd2(37)),
    ("TX delay HF (0026)", (0x00, 0x26), [0x04]),
]
VFO_HZ, VFO_MODE = 21_012_340, 0x03          # 21.01234 MHz CW
MEM_HZ, MEM_MODE = 7_123_450, 0x00           # 7.12345 MHz LSB


def read_all(radio) -> dict:
    """Every setting this check uses, as the radio reports it now (None: no answer)."""
    out = {}
    r = civ_reply(radio, 0x1A, 0x05, 0x00, 0x91)
    out["MY CALL (0091)"] = r[4:].decode("latin-1").rstrip() if r and r[0] == 0x1A else None
    for name, item, _ in MENU:
        r = civ_reply(radio, 0x1A, 0x05, *item)
        out[name] = r[4:].hex() if r and r[0] == 0x1A else None
    r = civ_reply(radio, 0x1A, 0x00, *MEM_CH)
    if r and r[0] == 0x1A and len(r) >= 29:
        body = r[4:]       # after 1A 00 ch ch: select, freq(5), mode, ..., name(10)
        out["memory 07 freq"] = bcd_freq(body[1:6])
        out["memory 07 mode"] = body[6]
        out["memory 07 name"] = body[-10:].decode("latin-1").rstrip()
    else:
        for k in ("freq", "mode", "name"):
            out[f"memory 07 {k}"] = r.hex() if r else None
    r = civ_reply(radio, 0x03)
    out["VFO frequency"] = bcd_freq(r[1:]) if r and r[0] == 0x03 and len(r) >= 6 else None
    r = civ_reply(radio, 0x04)
    out["VFO mode"] = r[1] if r and r[0] == 0x04 and len(r) >= 2 else None
    return out


def wanted() -> dict:
    out = {"MY CALL (0091)": MY_CALL.decode()}
    out.update({name: bytes(v).hex() for name, _, v in MENU})
    out.update({"memory 07 freq": MEM_HZ, "memory 07 mode": MEM_MODE,
                "memory 07 name": MEM_NAME.decode().rstrip(),
                "VFO frequency": VFO_HZ, "VFO mode": VFO_MODE})
    return out


def set_all(radio) -> dict:
    """Step 3: what the old release read before, the acks, and what it reads after."""
    before = read_all(radio)
    acks = {}
    acks["MY CALL"] = civ_reply(radio, 0x1A, 0x05, 0x00, 0x91, *MY_CALL)
    for name, item, value in MENU:
        acks[name] = civ_reply(radio, 0x1A, 0x05, *item, *value)
    # Memory 07 the way the front panel fills one: the VFO's frequency and mode written
    # into the selected channel (09), then the name put into the frame the radio itself
    # reports. Writing the whole channel with 1A 00 from the manual's one-half layout was
    # tried first and answered NG on 1.14 and 1.30: the 7300's frame carries the channel's
    # frequency/mode/tone block twice (the second for split) before the name, so taking
    # the radio's own frame keeps this independent of that.
    acks["mem: VFO"] = civ_reply(radio, 0x07, 0x00)
    acks["mem: mode"] = civ_reply(radio, 0x06, MEM_MODE)
    acks["mem: freq"] = civ_reply(radio, 0x05, *to_bcd(MEM_HZ))
    acks["mem: select 07"] = civ_reply(radio, 0x08, *MEM_CH)
    acks["mem: back to VFO"] = civ_reply(radio, 0x07, 0x00)
    acks["mem: write"] = civ_reply(radio, 0x09)
    r = civ_reply(radio, 0x1A, 0x00, *MEM_CH)
    if r and r[0] == 0x1A and len(r) >= 14:
        acks["mem: name"] = civ_reply(radio, *r[:-10], *MEM_NAME)
    acks["VFO A"] = civ_reply(radio, 0x07, 0x00)
    acks["mode"] = civ_reply(radio, 0x06, VFO_MODE)
    acks["frequency"] = civ_reply(radio, 0x05, *to_bcd(VFO_HZ))
    radio.wait_guest(1.0)
    return {"before": before, "acks": {k: v.hex() if v else None for k, v in acks.items()},
            "after": read_all(radio)}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--old", type=Path, action="append", required=True, help="release to upgrade from")
    ap.add_argument("--new", type=Path, required=True, help="release to upgrade to")
    ap.add_argument("--icount", default="shift=1,sleep=off")
    ap.add_argument("--keep", type=Path, help="copy the EEPROM files here")
    args = ap.parse_args(argv)
    out_dir = args.keep or (Path(os.environ["RUNNER_OUT"]) if os.environ.get("RUNNER_OUT") else None)

    from build_riic_eeprom_image import build as build_eeprom

    want = wanted()
    bad = 0
    work = Path(tempfile.mkdtemp(prefix="eeup", dir=os.environ.get("TMPDIR")))
    try:
        new_flash = work / "new.bin"
        new_v = build_flash(args.new, new_flash)
        start = work / "start.img"
        with contextlib.redirect_stdout(io.StringIO()):
            build_eeprom(start, pwrk_hold=True)
        img = bytearray(start.read_bytes())
        img[BLOCK.start:BLOCK.stop] = pattern()
        start.write_bytes(img)

        for dat in args.old:
            flash = work / f"{dat.stem}.bin"
            v = build_flash(dat, flash)
            ee = work / f"{dat.stem}.img"
            shutil.copy(start, ee)
            log = lambda tag: work / f"qemu-{dat.stem}-{tag}.log"  # noqa: E731

            s = session(flash, ee, work, log("format"), args.icount)
            print(f"{v}: first switch-on {s}; signature {ee.read_bytes()[SIGNATURE]!r}", flush=True)
            s = session(flash, ee, work, log("set"), args.icount, during=set_all)
            d = s.pop("during", {})
            old = ee.read_bytes()
            print(f"{v}: settings session {s}; signature {old[SIGNATURE]!r}", flush=True)
            for k in want:
                print(f"    {k:22} default {d.get('before', {}).get(k)!r:>14}  "
                      f"set {want[k]!r:>14}  {v} reads {d.get('after', {}).get(k)!r}", flush=True)
            print(f"    acks {d.get('acks')}", flush=True)
            took = {k for k in want if d.get("after", {}).get(k) == want[k]}

            reads = []
            for n in (1, 2):
                s = session(new_flash, ee, work, log(f"new{n}"), args.icount, during=read_all)
                reads.append(s.pop("during", {}))
                b = ee.read_bytes()
                changed = sum(x != y for x, y in zip(old, b))
                print(f"{v} -> {new_v} switch-on {n}: {s}; signature {b[SIGNATURE]!r}, "
                      f"{changed} bytes changed since {v}, adjustment block "
                      f"{'= pattern' if b[BLOCK.start:BLOCK.stop] == pattern() else 'CHANGED'}",
                      flush=True)
            for k in want:
                r1, r2 = reads[0].get(k), reads[1].get(k)
                verdict = ("kept" if r1 == r2 == want[k] else
                           "not set on the old release" if k not in took else
                           f"reset/changed (reads {r1!r}, then {r2!r})")
                bad += verdict != "kept"
                print(f"    {v} -> {new_v}  {k:22} {verdict}", flush=True)
            if out_dir:
                out_dir.mkdir(parents=True, exist_ok=True)
                shutil.copy(ee, out_dir / f"{dat.stem}_then_{args.new.stem}.img")
    finally:
        shutil.rmtree(work, ignore_errors=True)
    print(f"{bad} setting(s) not kept")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
