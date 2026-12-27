#!/usr/bin/env python3
"""Press each front key bit of a running `panel.py serve` and record what changes.

For each key bit (front registers 0x0d..0x11, the five the key scanner reads; only bits
with a key code): screenshot, hold --hold seconds, release, wait, screenshot. A bit that
changes the screen gets its after-shot saved as bit_NN.png and goes in the report. Then
it tries to put the screen back: EXIT (bit 5) up to three times, then the same key again
(for keys that toggle). The clock (top right) is masked out of the comparison.

Usage: keymap_sweep.py [--bits 0-39] [--hold S] [--out scratch/keymap]
Report: OUT/report.txt, one line per bit: changed pixels, restored or not.
"""
from __future__ import annotations

import argparse
import socket
import time
from pathlib import Path

from PIL import Image, ImageChops

HERE = Path(__file__).resolve().parent
WT = HERE.parents[2]
CTL = WT / "scratch/panel/ctl.sock"
CLOCK = (330, 0, 420, 18)               # masked: the clock ticks over during a sweep
EXIT_BIT = 12                           # code 0x0e; bit 5 (code 0x0c) is M.SCOPE
# Bits with a key code in main's table at 0x202f0028 (notes/front-panel.md).
KEY_BITS = [*range(0, 24), 26, 27, 28, *range(34, 40)]


class Panel:
    def __init__(self, path: Path):
        self.s = socket.socket(socket.AF_UNIX)
        self.s.connect(str(path))
        self.f = self.s.makefile("rw")

    def cmd(self, line: str) -> str:
        self.f.write(line + "\n")
        self.f.flush()
        r = self.f.readline().strip()
        if not r.startswith("ok"):
            raise RuntimeError(f"{line}: {r}")
        return r

    def shot(self, path: Path) -> Image.Image:
        self.cmd(f"shot {path}")
        im = Image.open(path).convert("RGB")
        im.load()
        im.paste((0, 0, 0), CLOCK)
        return im


def diff(a: Image.Image, b: Image.Image) -> int:
    return sum(1 for p in ImageChops.difference(a, b).convert("L").getdata() if p > 24)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--bits", default="0-39")
    ap.add_argument("--out", default=str(WT / "scratch/keymap"))
    ap.add_argument("--settle", type=float, default=1.5)
    ap.add_argument("--hold", type=float, default=0.8)
    ap.add_argument("--held-shot", action="store_true",
                    help="also screenshot while the key is held (XFC, LOCK act only then)")
    ap.add_argument("--only", default="", help="comma-separated bits instead of --bits")
    a = ap.parse_args()
    lo, _, hi = a.bits.partition("-")
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    p = Panel(CTL)
    tmp = out / "tmp.png"
    # The firmware sets its key snapshot to 0xff at times (main @0x2006ca74), which makes it
    # ignore the next press of each byte: send one all-clear frame per byte first, so the
    # snapshot matches the idle state before the sweep starts.
    for reg in range(0x0d, 0x12):
        p.cmd(f"reg {reg:02x} 00")
        time.sleep(0.5)
    base = p.shot(out / "baseline.png")
    rep = open(out / "report.txt", "a")
    bits = ([int(b) for b in a.only.split(",")] if a.only
            else [b for b in KEY_BITS if int(lo) <= b <= int(hi or lo)])
    for bit in bits:
        p.cmd(f"bit {bit} down")
        time.sleep(a.hold)
        if a.held_shot:
            held = p.shot(tmp)
            nh = diff(base, held)
            if nh:
                held.save(out / f"held_{bit:02d}.png")
            print(f"bit {bit:2d} held: {nh:6d} px", flush=True)
        p.cmd(f"bit {bit} up")
        time.sleep(a.settle)
        after = p.shot(tmp)
        n = diff(base, after)
        line = f"bit {bit:2d}: {n:6d} px"
        if n:
            after.save(out / f"bit_{bit:02d}.png")
            restored = "no"
            for how in ["exit", "exit", "exit", "again"]:
                b = EXIT_BIT if how == "exit" else bit
                p.cmd(f"bit {b} down")
                time.sleep(a.hold)
                p.cmd(f"bit {b} up")
                time.sleep(a.settle)
                if diff(base, p.shot(tmp)) == 0:
                    restored = how
                    break
            line += f", restored by {restored}"
            if restored == "no":
                base = p.shot(out / f"baseline_after_{bit:02d}.png")
        print(line, flush=True)
        rep.write(line + "\n")
        rep.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
