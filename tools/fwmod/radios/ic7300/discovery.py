"""Frequency-coverage recipes: a market version's band plan, and general-coverage TX.

Both work on the configuration diode matrix the firmware reads at boot
(notes/diode-matrix.md, notes/band-plans.md), in firmware, so no diode is touched:

**Region** rewrites the head of diode_matrix_scan (0x2003bb88 in 1.42) so that, instead of
driving port 5 and reading the matrix, it stores a constant: the diodes a <region> radio has
fitted, by the service manual's parts list. Every consumer reads the scan result from that one
global, so the radio then behaves exactly as that version does, which the emulator can show
by comparing it with stock firmware on a board fitted as that version (machines/ic7300's
`-M region=`). Five instructions, in place:

    ldr  r1, =scan_result     ; the literal the stock function stores through
    movw r0, #lo16(diodes)
    movt r0, #hi16(diodes)
    str  r0, [r1]
    bx   lr

The rest of the function becomes unreachable; nothing else changes. Rejected: masking the
real scan (keep the radio's own diodes, change a few) needs two more instructions than the
function's tail has room for, so it would need a code cave, and in-image caves are not
proven free (gen_profile.py says why); a constant also makes "region" mean one thing, the
shipped version, whatever board it runs on. Rejected too: rewriting the 16-byte
region-code table (0x20198a40), which moves the region code but not Japan's D420/D423 or the
EUR group's D417, so the result would match no version that exists.

**General-coverage TX** is the firmware equivalent of removing D422. FUN_2003bd34 turns
D419/D422 into the TX-table selector and maps "both fitted" (every shipping radio) to 0, the
region's own table, with `mov r0, #0`. Making that `mov r0, #3` selects the table
D422's removal selects, 0x201989ec: 0.1-29.999999 and 30-74.8 MHz, continuous. One word. It
composes with a region recipe (that keeps both diodes fitted) and works without one.

**Receive needs nothing.** Every version already receives 0.03-74.8 MHz (D416 opens
general-coverage RX on the two versions whose own table is narrower), so there is no
"widen RX" recipe, and nobody should build one.
"""

from __future__ import annotations

import struct

from .codec import BODY_BASE
from ...errors import RecipeError
from ...engine import h

# Diodes every version fits (service manual parts list, untagged lines), as scan bits:
# D(401 + 3k + r) is bit 8r + k (notes/diode-matrix.md, "Confirmed bit layout").
def diode(n: int) -> int:
    k, r = divmod(n - 401, 3)
    return 1 << (8 * r + k)


EVERY_VERSION = sum(diode(n) for n in (401, 403, 405, 408, 411, 414, 416, 419, 422))

# name: (version number, the diodes beyond EVERY_VERSION, region code, TX plan in words).
# The plans are notes/band-plans.md's tables with D402's 40 m clamp applied (all shipping
# radios), i.e. what the radio transmits on.
REGIONS = {
    "usa": ("#02", (), 0, "160-6 m incl. 60 m channels; no 4 m"),
    "jap": ("#01", (420, 423), 0, "as USA, plus Japan's 4630 kHz emergency mode"),
    "eur": ("#03", (410, 417), 2, "160-6 m (6 m 50-52 MHz) and 4 m 70.0-70.5 MHz"),
    "itr": ("#05", (407, 417), 3, "as EUR, 160 m from 1.830 MHz"),
    "esp": ("#06", (407, 413, 417), 4, "as EUR, 160 m 1.810-1.850, 4 m 70.150-70.250 MHz"),
    "tpe": ("#07", (407, 410), 5, "channelised 80 m and 6 m, 30 m 10.130-10.150; no 4 m"),
    "kor": ("#08", (407, 410, 413), 6, "narrow 160/80 m; 6 m 50-54 MHz; no 4 m"),
    "exp": ("#12", (404, 413), 7, "as USA, 160 m from 1.810 MHz"),
}

REGION_WARNING = (
    "Choose the region your licence covers. Transmitting outside your licence is illegal and "
    "is the operator's responsibility. This makes the radio use another market version's "
    "transmit band plan; receive is unchanged (0.03-74.8 MHz on every version).")
GC_TX_WARNING = (
    "Transmitting outside your licence is illegal and is the operator's responsibility. This "
    "lets the radio transmit anywhere from 0.1 to 74.8 MHz, including frequencies outside the "
    "amateur bands. Keep it off unless you hold a licence or authority that covers where you "
    "will transmit.")

# The scan function's head and tail, with each pc-relative offset wildcarded so the same
# signature finds it in any release (the selector bytes are identical in 1.11-1.42).
SCAN_HEAD = [(0xE92D4FF8, 0xFFFFFFFF),   # push {r3-fp, lr}
             (0xE3A00000, 0xFFFFFFFF),   # mov r0, #0
             (0xE58D0000, 0xFFFFFFFF),   # str r0, [sp]
             (0xE3A04001, 0xFFFFFFFF),   # mov r4, #1
             (0xE59F7000, 0xFFFFF000),   # ldr r7, [pc, #x]   (port 5's base)
             (0xE1D7A1B4, 0xFFFFFFFF)]   # ldrh sl, [r7, #20]
SCAN_TAIL = [(0xE1C7A1B4, 0xFFFFFFFF),   # strh sl, [r7, #20]   (port 5 restored)
             (0xE59F1000, 0xFFFFF000),   # ldr r1, [pc, #y]     (=scan_result)
             (0xE59D0000, 0xFFFFFFFF),   # ldr r0, [sp]
             (0xE5810000, 0xFFFFFFFF),   # str r0, [r1]
             (0xE8BD8FF8, 0xFFFFFFFF)]   # pop {r3-fp, pc}
REMAP = [(0xE92D4001, 0xFFFFFFFF),       # push {r0, lr}
         (0xE59D0000, 0xFFFFFFFF),       # ldr r0, [sp]
         (0xE7E013D0, 0xFFFFFFFF),       # ubfx r1, r0, #7, #1   (D422)
         (0xE7E00350, 0xFFFFFFFF),       # ubfx r0, r0, #6, #1   (D419)
         (0xE0810080, 0xFFFFFFFF)]       # add r0, r1, r0, lsl #1
REMAP_BOTH_FITTED = 0x2C                 # `mov r0, #0`: selector 3 (both fitted) -> 0
MOV_R0_0, MOV_R0_3 = 0xE3A00000, 0xE3A00003


def _words(body: bytes) -> list[int]:
    return list(struct.unpack_from(f"<{len(body) // 4}I", body))


def _find(words: list[int], sig: list[tuple[int, int]], lo: int = 0, hi: int | None = None,
          what: str = "") -> list[int]:
    hi = len(words) - len(sig) if hi is None else min(hi, len(words) - len(sig))
    first, fmask = sig[0]
    out = []
    for i in range(lo, hi + 1):
        if words[i] & fmask == first and all(words[i + k] & m == v
                                             for k, (v, m) in enumerate(sig)):
            out.append(i)
    return out


def find_scan(body: bytes) -> tuple[int, int]:
    """(diode_matrix_scan's address, the address of its scan_result literal)."""
    words = _words(body)
    heads = _find(words, SCAN_HEAD)
    if len(heads) != 1:
        raise RecipeError(f"diode_matrix_scan: {len(heads)} matches for its signature, wanted 1")
    tails = _find(words, SCAN_TAIL, heads[0], heads[0] + 64)
    if len(tails) != 1:
        raise RecipeError("diode_matrix_scan's store of the result was not found")
    ldr = tails[0] + 1
    literal = BODY_BASE + 4 * ldr + 8 + (words[ldr] & 0xFFF)
    return BODY_BASE + 4 * heads[0], literal


def find_remap(body: bytes) -> int:
    """The `mov r0, #0` in FUN_2003bd34 that maps "D419 and D422 fitted" to the region table."""
    words = _words(body)
    hits = [i for i in _find(words, REMAP)
            if words[i + REMAP_BOTH_FITTED // 4] == MOV_R0_0]
    if len(hits) != 1:
        raise RecipeError(f"TX-table remap: {len(hits)} matches for its signature, wanted 1")
    return BODY_BASE + 4 * hits[0] + REMAP_BOTH_FITTED


def movw_movt_r0(v: int) -> bytes:
    lo, hi = v & 0xFFFF, v >> 16
    return struct.pack("<2I", 0xE3000000 | (lo >> 12) << 16 | (lo & 0xFFF),
                       0xE3400000 | (hi >> 12) << 16 | (hi & 0xFFF))


def scan_override(body: bytes, diodes: int) -> tuple[int, bytes, bytes]:
    """(address, stock bytes, new bytes) of the five-instruction head."""
    fn, literal = find_scan(body)
    off = literal - (fn + 8)
    if not 0 <= off < 0x1000:
        raise RecipeError("scan_result's literal is out of reach of the new head")
    new = struct.pack("<I", 0xE59F1000 | off) + movw_movt_r0(diodes) + \
        struct.pack("<2I", 0xE5810000, 0xE12FFF1E)
    old = body[fn - BODY_BASE: fn - BODY_BASE + len(new)]
    return fn, bytes(old), new


def region_diodes(name: str) -> int:
    if name not in REGIONS:
        raise RecipeError(f"region {name!r}: expected one of {', '.join(REGIONS)}")
    return EVERY_VERSION | sum(diode(n) for n in REGIONS[name][1])
