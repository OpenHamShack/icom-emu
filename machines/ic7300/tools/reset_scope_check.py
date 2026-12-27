#!/usr/bin/env python3
"""What stock 1.42's Partial Reset and All Reset really clear: plant settings, reset, read back.

    reset_scope_check.py [--dat private/ic7300/versions/7300_142.dat] [--reset partial,all]
                         [--shots DIR] [--out FILE.json]

Built 27 Dec 2026 for the docs work. The manual (p. 14-4) says Partial Reset resets operating
settings (VFO, menu contents) but keeps memory channels, MY CALL, the memory keyer, RTTY
memory, User Band Edge, REF Adjust, Fixed Edges and PRESET memory, and that All Reset clears
everything. The code read (notes/diode-matrix.md "Factory reset") has both resets call the
User Band Edge wipe (0x20045800), and the notes' Partial/All labels have been questioned. This
settles it by doing it, through the touch screen as a user would:

1. Boot a fresh EEPROM (the factory defaults image) and plant a non-default value in each item
   the manual names, by CI-V where the radio offers it: VFO frequency and mode, two menu items
   (SSB RX bass, band edge beep), REF Adjust (1A 05 0058), a Fixed Edge (1A 05 0112), user TX
   band edge 1 (1E 03), memory channel 5 (08 / 09), memory keyer M1 (1A 02). MY CALL has no
   CI-V command, so it is written into its live RAM (0x203de53c) over the gdbstub and left to the
   firmware's own settings write-back, which is what typing it does after the keystrokes.
   RTTY memory and PRESET memory are not planted (no CI-V; their RAM was not located).
2. Wait for the write-back, read every item back, keep that EEPROM as the "before" image.
3. For each reset: boot a copy of it, MENU > SET > Others > Reset > the reset's row > YES
   (All: NEXT, then YES), wait for the main screen and the write-back, read everything back,
   and diff the EEPROM against "before" by the firmware's own NVRAM regions (0x2018bf80).

An item counts as kept when its read-back after the reset equals the planted value.
The touch coordinates are 1.42's (480x272 LCD); --shots saves the screen after each touch so a
wrong one shows. -icount shift=1,sleep=off by default.
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fw_smoke import Radio, civ_reply, power_up, settled  # noqa: E402
import gdbrsp  # noqa: E402
from qemu_launch import gdb_args  # noqa: E402

TOOLS = Path(__file__).resolve().parent
REPO = TOOLS.parents[2]

# Planted straight into live RAM over the gdbstub (no CI-V reaches them) and left to the
# firmware's own write-back: (name, address, bytes).
# - MY CALL: g_my_call_text, 10 bytes ASCII (notes/ui-menu.md).
# - The 11 eight-byte slots 0x20045800 sets to 0xFFFFFFFF, which both resets call
#   (0x2002a50c) and notes/diode-matrix.md took for the User Band Edge list. 1E 03's edges live
#   elsewhere (0x203de24c), so whether these are wiped is a separate question; a fresh EEPROM
#   already holds 0xFF there, so they need a pattern for a wipe to show.
RAM_PLANTS = [("MY CALL (RAM 0x203de53c)", 0x203DE53C, b"G0DOC/TEST"),
              ("0x20045800 slots 0-1 (RAM 0x203ddcbc)", 0x203DDCBC,
               bytes.fromhex("40771b0050c31b00 c0270900c05c1500"))]

# EEPROM regions, g_nvram_region_table 0x2018bf80: (RAM base, EEPROM offset, length)
REGIONS = [(0x203DCED8, 0x0420, 0x129C), (0x203DE174, 0x16C0, 0x358),
           (0x203DE4CC, 0x1A20, 0x5E0), (0x203DEADC, 0x3AC0, 0x328)]

# MENU's SET tile, SET's page-down arrow, Others (fw_smoke.py's version path), then Others >
# Reset (row 3) and the reset's row; found from --explore screenshots of 1.42. Partial's
# dialog is "Partial Reset? YES/NO"; All's is "All Reset? Carefully read the next caution.
# CANCEL/NEXT", then the caution with YES in the same place as Partial's.
TO_RESET = "430,180 450,165 200,180 200,180"
PARTIAL_PATH = TO_RESET + " 200,55 232,191"
ALL_PATH = TO_RESET + " 200,117 357,191 232,191"

# (name, read command, set command(s)); set commands run in order, the read must answer.
PLANTS = [
    ("VFO frequency", (0x03,), [(0x07, 0x00), (0x05, 0x00, 0x50, 0x23, 0x07, 0x00)]),
    ("VFO mode", (0x04,), [(0x06, 0x03, 0x02)]),
    ("menu: SSB RX bass (1A 05 0002)", (0x1A, 0x05, 0x00, 0x02), [(0x1A, 0x05, 0x00, 0x02, 0x08)]),
    ("menu: band edge beep (1A 05 0024)", (0x1A, 0x05, 0x00, 0x24),
     [(0x1A, 0x05, 0x00, 0x24, 0x00)]),
    ("REF Adjust (1A 05 0058)", (0x1A, 0x05, 0x00, 0x58), [(0x1A, 0x05, 0x00, 0x58, 0x00, 0x37)]),
    ("Fixed Edge 0.03-1.6 MHz #1 (1A 05 0112)", (0x1A, 0x05, 0x01, 0x12),
     [(0x1A, 0x05, 0x01, 0x12, 0x00, 0x60, 0x00, 0x00, 0x40, 0x01)]),
    ("User Band Edge 1 (1E 03 01)", (0x1E, 0x03, 0x01),
     [(0x1E, 0x03, 0x01, 0x00, 0x00, 0x82, 0x01, 0x00, 0x2D, 0x00, 0x00, 0x95, 0x01, 0x00)]),
    ("memory channel 5", (0x1A, 0x00, 0x00, 0x05),
     [(0x08, 0x00, 0x05), (0x07, 0x00), (0x05, 0x00, 0x00, 0x22, 0x14, 0x00), (0x09,),
      (0x05, 0x00, 0x50, 0x23, 0x07, 0x00)]),
    ("memory keyer M1 (1A 02 01)", (0x1A, 0x02, 0x01),
     [(0x1A, 0x02, 0x01, *b"DOCS TEST KEYER")]),
]


def hexs(b: bytes | None) -> str | None:
    return None if b is None else b.hex(" ")


class Rig:
    def __init__(self, flash: Path, eeprom: Path, work: Path, icount: str, log: Path):
        gargs = gdb_args()
        self.radio = Radio(flash, eeprom, work, icount, log, extra=gargs)
        self.port = gdbrsp.DEFAULT_PORT
        self.eeprom = eeprom

    def boot(self, seconds: float, press: bool | None = None) -> bool:
        """Power up and wait for CI-V and a lit screen. An EEPROM saved while the radio was on
        carries the power bit (0x3e00 bit 7) and comes straight up, and pressing POWER then
        turns it off again; CI-V still answers in standby, so the first version of this tool
        drove the whole reset path into a dark screen and reported every item "kept"."""
        if press is None:
            press = not (self.eeprom.read_bytes()[0x3E00] & 0x80)
        freq, _ = power_up(self.radio, press, seconds)
        self.radio.wait_guest(3.0)
        if freq is None:
            return False
        img = settled(self.radio).convert("L")
        return img.getextrema()[1] > 0

    def mem(self, addr: int, data: bytes | None = None, n: int = 0) -> bytes:
        g = gdbrsp.GdbRsp(port=self.port)
        try:
            # QEMU halts the guest when a debugger connects, so the interrupt usually finds
            # it stopped already and gets no reply; '?' answers either way.
            g.interrupt()
            try:
                g.wait_stop(2)
            except TimeoutError:
                g.status()
            if data is not None:
                g.write_memory(addr, data)
                out = data
            else:
                out = g.read_memory(addr, n)
            g.cont()
        finally:
            g.close()
        return out

    def readback(self) -> dict:
        out = {}
        for name, rd, _ in PLANTS:
            out[name] = hexs(civ_reply(self.radio, *rd))
        for name, addr, data in RAM_PLANTS:
            out[name] = self.mem(addr, n=len(data)).hex(" ")
        return out

    def close(self) -> None:
        self.radio.close()


def region_of(off: int) -> str:
    for ram, ee, n in REGIONS:
        if ee <= off < ee + n:
            return f"region@{ee:#06x} (RAM {ram + off - ee:#x})"
    return "outside the NVRAM regions"


def ee_diff(a: bytes, b: bytes) -> list[dict]:
    """Runs of changed bytes, with the region (and RAM address) each starts in."""
    runs, i = [], 0
    while i < len(a):
        if a[i] != b[i]:
            j = i
            while j < len(a) and (a[j] != b[j] or (j + 1 < len(a) and a[j + 1] != b[j + 1])):
                j += 1
            runs.append({"offset": f"{i:#06x}", "len": j - i, "where": region_of(i),
                         "before": a[i:j][:24].hex(), "after": b[i:j][:24].hex()})
            i = j
        else:
            i += 1
    return runs


def touch_path(rig: Rig, path: list[tuple[int, int]], shots: Path | None, tag: str) -> None:
    rig.radio.press("MENU")
    if shots:
        rig.radio.screen().save(shots / f"{tag}_0_menu.png")
    for k, (x, y) in enumerate(path, 1):
        rig.radio.touch(x, y, settle=2.0)
        if shots:
            rig.radio.screen().save(shots / f"{tag}_{k}_{x}_{y}.png")


def parse_path(s: str) -> list[tuple[int, int]]:
    return [tuple(int(v) for v in p.split(",")) for p in s.split()] if s else []


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dat", type=Path, default=REPO / "private/ic7300/versions/7300_142.dat")
    ap.add_argument("--reset", default="partial,all")
    ap.add_argument("--partial-path", type=parse_path, default=parse_path(PARTIAL_PATH),
                    help="touches after MENU for Partial Reset (x,y x,y ...)")
    ap.add_argument("--all-path", type=parse_path, default=parse_path(ALL_PATH),
                    help="touches after MENU for All Reset")
    ap.add_argument("--explore", type=parse_path,
                    help="just boot, press MENU, do these touches with --shots, and stop")
    ap.add_argument("--shots", type=Path)
    ap.add_argument("--writeback", type=float, default=20, help="guest s for the EEPROM save")
    ap.add_argument("--icount", default="shift=1,sleep=off")
    ap.add_argument("--boot-seconds", type=float, default=90)
    ap.add_argument("--out", type=Path)
    ap.add_argument("--keep", action="store_true")
    args = ap.parse_args(argv)

    work = Path(tempfile.mkdtemp(prefix="rst", dir=os.environ.get("TMPDIR")))
    if args.shots:
        args.shots.mkdir(parents=True, exist_ok=True)
    flash, fresh = work / "flash.bin", work / "fresh.img"
    out = subprocess.run([sys.executable, str(TOOLS / "build_flash.py"), "--dat", str(args.dat),
                          "--out", str(flash), "--json"], capture_output=True, text=True)
    if out.returncode or json.loads(out.stdout).get("version") != "1.42":
        print(f"FAIL build: {out.stdout or out.stderr} (addresses are 1.42's)")
        return 1
    from build_riic_eeprom_image import build as build_eeprom
    with contextlib.redirect_stdout(io.StringIO()):
        build_eeprom(fresh, pwrk_hold=True)
    report: dict = {"plants": {}, "resets": {}}
    try:
        if args.explore is not None:
            rig = Rig(flash, fresh, work, args.icount, work / "explore.log")
            try:
                if not rig.boot(args.boot_seconds):
                    print("FAIL boot (no CI-V or dark screen)")
                touch_path(rig, args.explore, args.shots, "explore")
            finally:
                rig.close()
            return 0

        # --- plant and save
        before_img = work / "before.img"
        shutil.copy(fresh, before_img)
        rig = Rig(flash, before_img, work, args.icount, work / "plant.log")
        try:
            if not rig.boot(args.boot_seconds):
                print("FAIL boot")
                return 1
            defaults = rig.readback()
            for name, rd, sets in PLANTS:
                replies = [hexs(civ_reply(rig.radio, *c)) for c in sets]
                rig.radio.wait_guest(0.5)
                report["plants"][name] = {"default": defaults[name], "set": replies}
            for name, addr, data in RAM_PLANTS:
                rig.mem(addr, data)
                report["plants"][name] = {"default": defaults[name], "set": ["gdb write"]}
            rig.radio.wait_guest(args.writeback)
            planted = rig.readback()
        finally:
            rig.close()
        for name, v in planted.items():
            report["plants"][name]["planted"] = v
            d = report["plants"][name]["default"]
            print(f"plant {name}: default {d} -> {v}{'  (NOT CHANGED)' if v == d else ''}",
                  flush=True)
        before = before_img.read_bytes()

        # --- each reset from the same planted image
        for kind in args.reset.split(","):
            path = args.partial_path if kind == "partial" else args.all_path
            img = work / f"{kind}.img"
            shutil.copy(before_img, img)
            rig = Rig(flash, img, work, args.icount, work / f"{kind}.log")
            try:
                if not rig.boot(args.boot_seconds):
                    print(f"FAIL {kind}: boot")
                    continue
                touch_path(rig, path, args.shots, kind)
                # the reset reinitialises the radio; wait for the main screen and CI-V again
                rig.radio.wait_guest(5.0)
                ok = rig.boot(args.boot_seconds, press=False)
                if args.shots:
                    rig.radio.screen().save(args.shots / f"{kind}_after.png")
                settled(rig.radio)
                rig.radio.wait_guest(args.writeback)
                after = rig.readback()
            finally:
                rig.close()
            res = {"civ_back": ok, "items": {}, "eeprom": ee_diff(before, img.read_bytes())}
            print(f"\n== {kind} reset (CI-V back: {ok})")
            for name, v in after.items():
                p, d = planted[name], report["plants"][name]["default"]
                verdict = ("kept" if v == p else "back to default" if v == d else "changed")
                res["items"][name] = {"after": v, "verdict": verdict}
                print(f"  {name:42s} {verdict:16s} {v}")
            print(f"  EEPROM: {len(res['eeprom'])} changed runs, "
                  f"{sum(r['len'] for r in res['eeprom'])} bytes")
            for r in res["eeprom"]:
                print(f"    {r['offset']} +{r['len']:<4d} {r['where']}: "
                      f"{r['before'][:32]} -> {r['after'][:32]}")
            report["resets"][kind] = res
        if args.out:
            args.out.write_text(json.dumps(report, indent=1))
    finally:
        if args.keep:
            print(f"kept {work}")
        else:
            shutil.rmtree(work, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
