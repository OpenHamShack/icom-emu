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

from .engine import RecipeError, h
from .tables import require_feature
from .radios.ic7300.discovery import (diode, region_diodes, find_scan, find_remap, movw_movt_r0,
                                     REGIONS, scan_override)


def _find(words, sig, lo=0, hi=None):
    hi = len(words)-len(sig) if hi is None else min(hi,len(words)-len(sig))
    pairs=[(int(v,16),int(m,16)) for v,m in sig]
    first,mask=pairs[0]
    return [i for i in range(lo,hi+1) if words[i]&mask==first and all(words[i+k]&m==v for k,(v,m) in enumerate(pairs))]


def _scan(body, table, diodes):
    base = int(table['body_base'],16)
    words = struct.unpack_from(f'<{len(body)//4}I',body)
    heads = _find(words,table['scan_head'])
    if len(heads)!=1: raise RecipeError('scan signature must match once','E_TABLE')
    tails = _find(words,table['scan_tail'],heads[0],heads[0]+64)
    if len(tails)!=1: raise RecipeError('scan tail must match once','E_TABLE')
    fn=base+4*heads[0]; ldr=tails[0]+1
    literal=base+4*ldr+8+(words[ldr]&0xfff)
    off=literal-(fn+8)
    if not 0<=off<0x1000: raise RecipeError('scan literal out of reach','E_TABLE')
    new=struct.pack('<I',0xe59f1000|off)+movw_movt_r0(diodes)+struct.pack('<2I',0xe5810000,0xe12fff1e)
    return fn,body[fn-base:fn-base+len(new)],new


def region_recipe(body: bytes, identity: dict, name: str) -> dict:
    table = require_feature(identity, 'region')
    region = table['regions_by_name'].get(name)
    if region is None: raise RecipeError(f'unknown region {name!r}', 'E_PARAMETER')
    number, code, plan = region['number'], region['code'], region['plan']
    diodes = int(table['common_diodes'],16) | sum(diode(n) for n in region['extra_diodes'])
    fn, old, new = _scan(body, table, diodes)
    return {
        "fwmod": 1,
        "id": f"region-{name}",
        "title": f"Band plan: {name.upper()} ({number})",
        "summary": f"Transmit band plan of the {name.upper()} version ({number}, region code "
                   f"{code}): {plan}. Overrides the configuration diode scan with that "
                   f"version's diodes ({diodes:#08x}).",
        "group": "region",
        "restricted": False,
        "default": "off",
        "warnings": [table["region_warning"]],
        "firmware": [identity],
        "generator": {"name": "region", "version": 1, "params": {"region": name}},
        "ops": [{"op": "replace_bytes", "space": "body", "addr": h(fn),
                 "expect": old.hex(), "new": new.hex(),
                 "note": f"diode_matrix_scan: store {diodes:#08x} instead of scanning"}],
    }


def gc_tx_recipe(body: bytes, identity: dict) -> dict:
    table = require_feature(identity, 'gc-tx')
    words=struct.unpack_from(f'<{len(body)//4}I',body)
    offset=table['remap_offset']//4
    hits=[i for i in _find(words,table['remap']) if i+offset<len(words) and words[i+offset]==int(table['mov_stock'],16)]
    if len(hits)!=1: raise RecipeError('TX remap signature must match once','E_TABLE')
    site=int(table['body_base'],16)+4*(hits[0]+offset)
    return {
        "fwmod": 1,
        "id": "gc-tx",
        "title": "General-coverage transmit (0.1-74.8 MHz)",
        "summary": "The firmware equivalent of removing D422: the TX-table selector picks the "
                   "continuous 0.1-74.8 MHz table instead of the region's band plan. Receive "
                   "is unchanged (already 0.03-74.8 MHz).",
        "restricted": True,
        "default": "off",
        "warnings": [table["general_warning"]],
        "firmware": [identity],
        "generator": {"name": "gc-tx", "version": 1, "params": {}},
        "ops": [{"op": "replace_bytes", "space": "body", "addr": h(site),
                 "expect": struct.pack("<I", int(table["mov_stock"],16)).hex(),
                 "new": struct.pack("<I", int(table["mov_general"],16)).hex(),
                 "note": "TX-table remap: D419+D422 fitted -> selector 3 (0.1-74.8 MHz)"}],
    }
