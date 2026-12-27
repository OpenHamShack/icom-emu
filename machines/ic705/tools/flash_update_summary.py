#!/usr/bin/env python3
"""Reduce an emulated IC-705 SD update to text: what the updater did to the flash.

Input is the QEMU log of a run with RZA1H_DEBUG=spibsc (sd_update.sh makes one), and
optionally the flash before and after and the flash the new release should give. Output
says, with no firmware bytes in it:

  - every status-register write, in order, with its guest time;
  - the 64 KiB erases in order, grouped into runs of consecutive sectors, and whether any
    landed on sector 0 (the bootstrap and loader) or the slot marker at 0xBF0000;
  - page programs: count, bytes, and the address ranges they covered;
  - which flash regions differ before/after, and whether "after" equals the image
    build_flash.py makes from the new .dat in each region (slot A, slot B, the constant
    region), and what the 16-byte marker at 0xBF0000 became (as a hash and its printable
    ASCII, which is Icom's own build-tag text, so only a hash is printed).

Why a separate tool: the claims being tested (BI1BIF's J140 trace: WRSR 0x42, 82 erases,
20,633 page programs, a marker at 0xBF0000, nothing between 0xBF0010 and 0xC00000) are
about counts and addresses, and the log is tens of thousands of lines.

    flash_update_summary.py --log qemu.log [--before a.bin --after b.bin --expect c.bin]
"""

from __future__ import annotations

import argparse
import hashlib
import re
from pathlib import Path

LINE = re.compile(r"\[rza1h:spibsc t=[\d.]+ vt=([\d.]+)\] (.*)")
ERASE = re.compile(r"erase (\d+)K at 0x([0-9a-f]+)")
PROG = re.compile(r"page program: (\d+) bytes at 0x([0-9a-f]+) up to 0x([0-9a-f]+)")
WRSR = re.compile(r"write status register: (0x[0-9a-f]+)(.*)")

REGIONS = [  # build_flash.py's layout
    ("bootstrap+loader", 0x000000, 0x010000),
    ("slot A", 0x010000, 0x600000),
    ("slot B", 0x600000, 0xBF0000),
    ("marker sector", 0xBF0000, 0xC00000),
    ("constant region", 0xC00000, 0xFC0000),
    ("top", 0xFC0000, 0x1000000),
]


def runs(addrs: list[int], step: int) -> list[tuple[int, int]]:
    """Consecutive addresses, in the order given, as (first, last+step) runs."""
    out: list[tuple[int, int]] = []
    for a in addrs:
        if out and a == out[-1][1]:
            out[-1] = (out[-1][0], a + step)
        else:
            out.append((a, a + step))
    return out


def fmt_runs(rs: list[tuple[int, int]]) -> str:
    return ", ".join(f"0x{a:06x}-0x{b:06x} ({(b - a) >> 16})" for a, b in rs)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--log", type=Path, required=True)
    ap.add_argument("--before", type=Path)
    ap.add_argument("--after", type=Path)
    ap.add_argument("--expect", type=Path)
    a = ap.parse_args()

    erases: list[tuple[float, int, int]] = []
    progs: list[tuple[float, int, int]] = []
    wrsr: list[tuple[float, str]] = []
    for line in a.log.read_text(errors="replace").splitlines():
        m = LINE.search(line)
        if not m:
            continue
        vt, msg = float(m.group(1)), m.group(2)
        if (e := ERASE.match(msg)):
            erases.append((vt, int(e.group(2), 16), int(e.group(1)) * 1024))
        elif (p := PROG.match(msg)):
            progs.append((vt, int(p.group(2), 16), int(p.group(1))))
        elif (w := WRSR.match(msg)):
            wrsr.append((vt, w.group(1) + w.group(2)))

    print(f"status-register writes: {len(wrsr)}")
    for vt, v in wrsr:
        print(f"  vt={vt:.3f} {v}")
    print(f"erases: {len(erases)} "
          f"({sum(1 for e in erases if e[2] == 0x10000)} x 64K, "
          f"{sum(1 for e in erases if e[2] == 0x1000)} x 4K)")
    if erases:
        print(f"  first vt={erases[0][0]:.3f}, last vt={erases[-1][0]:.3f}")
        big = [e[1] for e in erases if e[2] == 0x10000]
        print(f"  64K runs in order: {fmt_runs(runs(big, 0x10000))}")
        small = [e[1] for e in erases if e[2] == 0x1000]
        if small:
            print(f"  4K: {', '.join(f'0x{x:06x}' for x in small)}")
        print(f"  sector 0 erased: {any(e[1] < 0x10000 for e in erases)}")
        print(f"  marker sector 0xBF0000 erased: "
              f"{[f'vt={e[0]:.3f}' for e in erases if 0xBF0000 <= e[1] < 0xC00000]}")
    print(f"page programs: {len(progs)}, {sum(p[2] for p in progs)} bytes")
    if progs:
        pages = sorted({p[1] & ~0xff for p in progs})
        cover = runs(pages, 0x100)
        print("  ranges programmed (by page, sorted): "
              + ", ".join(f"0x{x:06x}-0x{y:06x}" for x, y in cover))
        print("  programs per region: " + ", ".join(
            f"{n}: {sum(1 for p in progs if lo <= p[1] < hi)}" for n, lo, hi in REGIONS))
        mk = [p for p in progs if 0xBF0000 <= p[1] < 0xC00000]
        for vt, ad, n in mk:
            print(f"  marker-sector program vt={vt:.3f} at 0x{ad:06x}, {n} bytes")
        print(f"  first vt={progs[0][0]:.3f}, last vt={progs[-1][0]:.3f}")

    if a.before and a.after:
        b, c = a.before.read_bytes(), a.after.read_bytes()
        x = a.expect.read_bytes() if a.expect else None
        print("regions (before -> after):")
        for n, lo, hi in REGIONS:
            same = b[lo:hi] == c[lo:hi]
            line = f"  {n:17s} 0x{lo:06x}-0x{hi:06x}: {'unchanged' if same else 'CHANGED'}"
            if x is not None:
                line += f"; after == new-release image: {c[lo:hi] == x[lo:hi]}"
                line += f"; before == new-release image: {b[lo:hi] == x[lo:hi]}"
            print(line)
        changed = [s for s in range(0, len(b), 0x10000) if b[s:s + 0x10000] != c[s:s + 0x10000]]
        print(f"  64K sectors whose content changed: {len(changed)}: "
              f"{fmt_runs(runs(changed, 0x10000))}")
        for tag, img in (("before", b), ("after", c)):
            m = img[0xBF0000:0xBF0010]
            desc = "erased" if m == b"\xff" * 16 else \
                f"sha256 {hashlib.sha256(m).hexdigest()[:12]}, " \
                f"{sum(32 <= ch < 127 for ch in m)}/16 printable"
            print(f"  marker 0xBF0000 {tag}: {desc}")
        rest = c[0xBF0010:0xC00000]
        state = "all erased" if rest == b"\xff" * len(rest) else "NOT erased"
        print(f"  0xBF0010-0xC00000 after: {state}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
