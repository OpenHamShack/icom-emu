#!/usr/bin/env python3
"""Judge one regress_boot.sh run of the IC-9700: version table, main screen, reference.

Usage: regress_check.py OUT_DIR REFERENCE_PNG [--update]

Reads OUT_DIR/report.txt and OUT_DIR/lcd_GR2.png as boot_probe.py left them and
prints one PASS/FAIL line. Exit 0 pass, 1 fail. Kept apart from the shell script
because parsing an xp dump and comparing images is clumsy in bash, and so the
criteria can be tested against a saved run without booting anything.

The reference image is Icom-rendered pixels, so it lives under private/, never in
the repo. Unlike the 7300 check a hash will not do: the clock in the status bar
changes every run, and masking it needs the pixels.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

from PIL import Image, ImageChops

# Version strings the firmware copies into RAM during boot (main 2.10-E00, the
# sub/DSP and front-CPU versions after it). If they are wrong, the boot took a
# different path even when the screen looks right.
VERSION_TABLE = 0x204799DC
VERSIONS = {0x00: "2.10-E00", 0x08: "1.00-000", 0x10: "3.27", 0x2A: "3.62"}
# The status-bar clock counts from power-on in wall time, so it differs between runs.
CLOCK_MASK = (330, 0, 421, 19)          # x 330..420, y 0..18 inclusive
# A dialog or a half-drawn screen is mostly flat fills; the real main screen with its
# anti-aliased frequency digits and meter scales has several hundred colours.
MIN_COLOURS = 150
# Pixels allowed to differ from the reference outside the clock. Two clean runs
# differ by none; the slack covers a meter segment flickering on noise.
MAX_DIFF_PIXELS = 200
CHANNEL_THRESHOLD = 24                  # per-channel difference that counts as a change


def guest_bytes(report: str) -> dict[int, int]:
    """Byte map from `xp /Nwx` lines (little-endian words) in the report."""
    mem = {}
    for m in re.finditer(r"^([0-9a-f]{8}):((?: 0x[0-9a-f]{8})+)", report, re.M):
        addr = int(m.group(1), 16)
        for i, w in enumerate(m.group(2).split()):
            for j, b in enumerate(int(w, 16).to_bytes(4, "little")):
                mem[addr + 4 * i + j] = b
    return mem


def check_versions(report: str) -> str | None:
    mem = guest_bytes(report)
    for off, want in VERSIONS.items():
        a = VERSION_TABLE + off
        got = bytes(mem.get(a + i, 0) for i in range(len(want)))
        if a not in mem:
            return f"version table not dumped at 0x{a:08x}"
        if got != want.encode():
            return f"version at +0x{off:x} is {got!r}, expected {want!r}"
    return None


def masked(img: Image.Image) -> Image.Image:
    img = img.convert("RGB").copy()
    img.paste((0, 0, 0), CLOCK_MASK)
    return img


def main() -> int:
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    update = "--update" in sys.argv[1:]
    if len(args) != 2:
        print(__doc__.split("\n\n")[1])
        return 2
    out, ref = Path(args[0]), Path(args[1])
    report = (out / "report.txt").read_text(errors="replace") if (out / "report.txt").exists() else ""

    # (3) QEMU ran the whole time: boot_probe only reaches its PC summary after a clean stop.
    if "PC samples:" not in report:
        print("FAIL qemu-alive: QEMU exited early or the probe did not finish (see report.txt)")
        return 1
    # (1) Version table.
    err = check_versions(report)
    if err:
        print(f"FAIL versions: {err}")
        return 1
    # (2) Main screen.
    png = out / "lcd_GR2.png"
    if not png.exists():
        print("FAIL screen: no LCD capture (GR2 plane not enabled)")
        return 1
    img = Image.open(png).convert("RGB")
    if img.size != (480, 272):
        print(f"FAIL screen: capture is {img.size}, expected (480, 272)")
        return 1
    colours = len(img.getcolors(1 << 20) or ())
    if colours < MIN_COLOURS:
        print(f"FAIL screen: only {colours} colours (< {MIN_COLOURS}); dialog or blank screen")
        return 1
    if update or not ref.exists():
        ref.parent.mkdir(parents=True, exist_ok=True)
        img.save(ref)
        print(f"PASS: IC-9700 2.10-E00 main screen, reference {'updated' if update else 'created'} "
              f"({colours} colours) at {ref}")
        return 0
    diff = ImageChops.difference(masked(img), masked(Image.open(ref)))
    r, g, b = diff.split()
    worst = ImageChops.lighter(ImageChops.lighter(r, g), b)     # per-pixel max channel
    changed = sum(worst.histogram()[CHANNEL_THRESHOLD + 1:])
    if changed > MAX_DIFF_PIXELS:
        print(f"FAIL screen: {changed} pixels differ from the reference (> {MAX_DIFF_PIXELS})")
        return 1
    print(f"PASS: IC-9700 2.10-E00 versions and main screen match ({changed} px differ, "
          f"{colours} colours)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
