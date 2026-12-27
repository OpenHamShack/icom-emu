#!/usr/bin/env python3
"""Reduce an emulated IC-7300 SD update to text: what the updater did to the flash, in order.

Input is the QEMU log of a run with RZA1H_DEBUG=spibsc (sd_update.py makes one), and
optionally the chip before and after and the chip build_flash.py makes from the new .dat.
Output, with no firmware bytes in it:

  - the first events in log order (status-register writes, erases, programs), which is where
    "write enable, then WRSR 0, before the first erase" shows or does not;
  - every status-register write, with the guest time and whether WEL was set when it ended;
  - the 64 KiB erases in order, grouped into runs, and whether any landed in sector 0 (the
    bootstrap, which has one copy) or the slot-marker sector at 0x7F0000, and when;
  - page programs: count, bytes, ranges, per region, and the marker's own program;
  - which regions differ before/after, whether "after" equals the new release's image in each,
    and what the 16-byte marker became (a hash and a printable count: it is Icom's text).

The 7300's layout (notes/firmware-update.md): bootstrap 0x0-0x10000, slot A from 0x10000,
slot B from 0x400000, marker at 0x7F0000 in an otherwise erased last 64 KiB. This is the
705's tool (machines/ic705/tools/flash_update_summary.py) with the 7300's map, plus the
event order, because the claims tested here (VK3TR's HB-7300, H2 and H3) are about order.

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

BOOT_END, SLOT_B, MARKER, FLASH_END = 0x10000, 0x400000, 0x7F0000, 0x800000
REGIONS = [
    ("bootstrap", 0x000000, BOOT_END),
    ("slot A", BOOT_END, SLOT_B),
    ("slot B", SLOT_B, MARKER),
    ("marker sector", MARKER, FLASH_END),
]
HEAD = 8        # how many events to show in log order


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


def parse(log: str):
    """(kind, vt, addr, size_or_value) per spibsc event, in log order."""
    events = []
    for line in log.splitlines():
        m = LINE.search(line)
        if not m:
            continue
        vt, msg = float(m.group(1)), m.group(2)
        if (e := ERASE.match(msg)):
            events.append(("erase", vt, int(e.group(2), 16), int(e.group(1)) * 1024))
        elif (p := PROG.match(msg)):
            events.append(("program", vt, int(p.group(2), 16), int(p.group(1))))
        elif (w := WRSR.match(msg)):
            events.append(("wrsr", vt, None, w.group(1) + w.group(2)))
    return events


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--log", type=Path, required=True)
    ap.add_argument("--before", type=Path)
    ap.add_argument("--after", type=Path)
    ap.add_argument("--expect", type=Path)
    a = ap.parse_args()

    events = parse(a.log.read_text(errors="replace"))
    erases = [e for e in events if e[0] == "erase"]
    progs = [e for e in events if e[0] == "program"]
    wrsr = [e for e in events if e[0] == "wrsr"]

    print(f"first {HEAD} events in log order:")
    for kind, vt, ad, x in events[:HEAD]:
        where = f" at 0x{ad:06x}" if ad is not None else ""
        print(f"  vt={vt:.3f} {kind}{where} {x}")
    print(f"status-register writes: {len(wrsr)} "
          f"(values: {sorted({w[3].split()[0] for w in wrsr})})")
    if wrsr and erases:
        before = sum(1 for w in wrsr if w[1] <= erases[0][1])
        print(f"  {before} before the first erase (the erase routine 0x20024bb8 sends WREN "
              f"and WRSR 0 once per call, then WREN + D8 per block)")
    print(f"erases: {len(erases)} "
          f"({sum(1 for e in erases if e[3] == 0x10000)} x 64K, "
          f"{sum(1 for e in erases if e[3] == 0x1000)} x 4K)")
    if erases:
        big = [e[2] for e in erases if e[3] == 0x10000]
        print(f"  64K runs in order: {fmt_runs(runs(big, 0x10000))}")
        print(f"  sector 0 (bootstrap) erased: "
              f"{[f'vt={e[1]:.3f}' for e in erases if e[2] < BOOT_END] or 'no'}")
        print(f"  marker sector 0x7F0000 erased: "
              f"{[f'vt={e[1]:.3f}' for e in erases if e[2] >= MARKER] or 'no'}")
        body = [e for e in erases if BOOT_END <= e[2] < MARKER]
        if body:
            print(f"  slot erases: first vt={body[0][1]:.3f}, last vt={body[-1][1]:.3f}")
    print(f"page programs: {len(progs)}, {sum(p[3] for p in progs)} bytes")
    if progs:
        pages = sorted({p[2] & ~0xff for p in progs})
        print("  ranges programmed (by page, sorted): "
              + ", ".join(f"0x{x:06x}-0x{y:06x}" for x, y in runs(pages, 0x100)))
        print("  programs per region: " + ", ".join(
            f"{n}: {sum(1 for p in progs if lo <= p[2] < hi)}" for n, lo, hi in REGIONS))
        for _, vt, ad, n in (p for p in progs if p[2] >= MARKER):
            print(f"  marker program vt={vt:.3f} at 0x{ad:06x}, {n} bytes")
        print(f"  first vt={progs[0][1]:.3f}, last vt={progs[-1][1]:.3f}")

    if a.before and a.after:
        b, c = a.before.read_bytes(), a.after.read_bytes()
        x = a.expect.read_bytes() if a.expect else None
        print("regions (before -> after):")
        for n, lo, hi in REGIONS:
            line = f"  {n:13s} 0x{lo:06x}-0x{hi:06x}: " \
                   f"{'unchanged' if b[lo:hi] == c[lo:hi] else 'CHANGED'}"
            if x is not None and n == "bootstrap":
                line += f"; == the new release's bootstrap: {c[lo:hi] == x[lo:hi]}"
            print(line)
        if x is not None:
            # build_flash.py puts the new release in slot A; an update puts it in whichever
            # slot was inactive, so compare the written slot with the image's slot A.
            span = SLOT_B - BOOT_END
            for n, lo in (("slot A", BOOT_END), ("slot B", SLOT_B)):
                n_ = min(span, MARKER - lo)
                print(f"  {n} == the new release's body: {c[lo:lo + n_] == x[BOOT_END:BOOT_END + n_]}")
        changed = [s for s in range(0, len(b), 0x10000) if b[s:s + 0x10000] != c[s:s + 0x10000]]
        print(f"  64K blocks whose content changed: {len(changed)}: "
              f"{fmt_runs(runs(changed, 0x10000))}")
        for tag, img in (("before", b), ("after", c)):
            m = img[MARKER:MARKER + 16]
            desc = "erased (slot A)" if m == b"\xff" * 16 else \
                f"sha256 {hashlib.sha256(m).hexdigest()[:12]}, " \
                f"{sum(32 <= ch < 127 for ch in m)}/16 printable"
            print(f"  marker 0x7F0000 {tag}: {desc}")
        erased = c[MARKER + 16:FLASH_END] == b"\xff" * (FLASH_END - MARKER - 16)
        print(f"  0x7F0010-0x800000 after: {'all erased' if erased else 'NOT erased'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
