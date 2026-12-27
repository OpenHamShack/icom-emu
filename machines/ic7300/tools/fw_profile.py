#!/usr/bin/env python3
"""Find, in any IC-7300 release, the firmware addresses the machine models were written against.

Built 22 Nov 2026 for booting the older releases (1.11-1.41). A handful of the models in
machines/ic7300/hw read or write the firmware's own memory at fixed addresses: the
front-panel and DSP responders deliver a reply by filling in a driver structure whose
pointer sits in a literal pool (frontpanel.c, dsp.c), the RF input pokes the S-meter
calibration (rf.c). (The transmitter read RF POWER here too until 2026-11-23; it now reads
the DAC the firmware sets it through.) Those addresses were all found
in 1.42, and every release moves them: on 1.30 0x200b1c84 is the middle of some other
function, so the DSP responder would read garbage for its structure pointer and write the
reply somewhere random. The machine therefore carries a per-version table
(machines/ic7300/hw/fw_profile.c), and this tool is how that table was made, so a
correction or a new address can be carried to every version the same way.

How: each 1.42 address is a word in a literal pool, or a RAM address that literal-pool words
point at. Around each such word, 1.42's code is compared with every position of the other
release, ignoring what a rebuild changes (branch offsets, pc-relative offsets, and any word
that is itself an address in the firmware's range). The best-scoring position is that
literal pool in the other release; its word is the value there. A RAM address is found
through every literal that holds it in 1.42 and must come out the same through all of them,
and a score below MIN_SCORE is reported rather than guessed. Nothing Icom wrote is stored
here: the signatures come from the user's own 1.42 file at run time.

Usage:
    fw_profile.py REF_1.42.dat OTHER.dat [...]   prints each release's table row
    fw_profile.py --c REF.dat OTHER.dat [...]    the same as C initialisers for fw_profile.c
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

import numpy as np

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / "tools"))
from icom_fw import container, dsp_chunks  # noqa: E402

BASE = 0x20005000           # body.bin's load address (CLAUDE.md)
WINDOW = 24                 # words compared on each side of the literal
MIN_SCORE = 0.45            # see vote(); real matches score 0.5-1.0, wrong ones under 0.4
RAM_LO, RAM_HI = 0x20300000, 0x20800000   # where the firmware's data lives
VERSION_RE = re.compile(rb"IC-7300 Ver\x00(\d+\.\d+)")

# 1.42's addresses, as the hw models name them. "lit" = the address of a literal-pool word
# (the model reads the pointer stored there); "ram" = a RAM address (found through the
# literals that hold it).
FIELDS = [
    ("scif3_frame_buf_ptr", "lit", 0x20037584),   # frontpanel.c SCIF3_FRAME_BUF_PTR_ADDR
    ("scif3_status_ptr", "lit", 0x20037588),      # frontpanel.c SCIF3_STATUS_PTR_ADDR
    ("scif3_desc_ptr", "lit", 0x2003758C),        # frontpanel.c SCIF3_DESC_PTR_ADDR
    ("scif5_struct_ptr", "lit", 0x200B1C84),      # dsp.c SCIF5_STRUCT_PTR_ADDR
    ("smeter_cal", "ram", 0x203DEE04),            # rf.c SMETER_CAL_ADDR
    ("pre_pwrk_pc", "code", 0x20029B18),          # tools: the WFI the radio waits in when off
    ("ui_tick", "ram", 0x203FC60F),               # webpanel.py UI_TICK
]


def body_of(path: Path) -> tuple[str, bytes, bytes]:
    data = path.read_bytes()
    if data[:2] == b"PK":
        import io
        import zipfile
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            data = z.read(next(n for n in z.namelist() if n.lower().endswith(".dat")))
    body = container.parse(data).body.decompressed
    m = VERSION_RE.search(body)
    if not m:
        raise SystemExit(f"{path}: not an IC-7300 release")
    return m.group(1).decode(), body, data


def words(body: bytes) -> np.ndarray:
    return np.frombuffer(body[: len(body) // 4 * 4], dtype="<u4")


def masks(w: np.ndarray) -> np.ndarray:
    """Per word, the bits a rebuild leaves alone (0 where relocation changes them)."""
    m = np.full(w.shape, 0xFFFFFFFF, dtype=np.uint32)
    cond = w >> 28
    branch = (cond != 0xF) & (((w >> 25) & 7) == 0b101)                 # b / bl
    blx = (cond == 0xF) & (((w >> 25) & 7) == 0b101)                     # blx imm
    pcrel_ldst = (((w >> 26) & 3) == 1) & (((w >> 16) & 0xF) == 15)     # ldr/str [pc, #]
    pcrel_alu = ((w & 0x0FEF0000) == 0x028F0000) | ((w & 0x0FEF0000) == 0x024F0000)  # add/sub rX, pc, #
    m[branch | blx] = 0xFF000000
    m[pcrel_ldst | pcrel_alu] = 0xFFFFF000
    m[(w >= 0x20000000) & (w < 0x20800000)] = 0                         # addresses in the image/RAM
    return m


def locate(ref_w, ref_m, tgt_w, tgt_m, ref_index: int) -> tuple[int, float]:
    """Index in tgt of the word matching ref_w[ref_index], and the fraction that agreed."""
    lo, hi = ref_index - WINDOW, ref_index + WINDOW + 1
    n = len(tgt_w)
    score = np.zeros(n, dtype=np.int32)
    counted = 0
    for k in range(lo, hi):
        if k == ref_index or ref_m[k] == 0:
            continue
        counted += 1
        shift = k - ref_index
        want = ref_w[k] & ref_m[k]
        # tgt position p is compared at p + shift
        if shift >= 0:
            seg_w, seg_m = tgt_w[shift:], tgt_m[shift:]
            hit = (seg_w & ref_m[k]) == want
            score[: n - shift] += hit
        else:
            seg_w = tgt_w[: n + shift]
            hit = (seg_w & ref_m[k]) == want
            score[-shift:] += hit
    best = int(np.argmax(score))
    return best, score[best] / max(counted, 1)


def vote(rw, rm, tw, tm, value: int) -> tuple[int, float, list[int]]:
    """The other release's value for a 1.42 RAM address, through every literal holding it.

    Each literal is located on its own; the ones that land on a literal of the right kind (an
    address in RAM) vote with their score. Returns the winner, a confidence (its best single
    score, scaled by its share of the votes) and the positions of the literals that voted
    for it.
    """
    votes: dict[int, list[tuple[float, int]]] = {}
    for j in np.nonzero(rw == value)[0]:
        i, sc = locate(rw, rm, tw, tm, int(j))
        if RAM_LO <= int(tw[i]) < RAM_HI:
            votes.setdefault(int(tw[i]), []).append((sc, i))
    if not votes:
        return 0, 0.0, []
    total = sum(sc for v in votes.values() for sc, _ in v)
    win = max(votes, key=lambda v: sum(sc for sc, _ in votes[v]))
    share = sum(sc for sc, _ in votes[win]) / total
    return win, max(sc for sc, _ in votes[win]) * share, [i for _, i in votes[win]]


def profile(ref: bytes, tgt: bytes) -> dict:
    rw, tw = words(ref), words(tgt)
    rm, tm = masks(rw), masks(tw)
    out = {}
    for name, kind, addr in FIELDS:
        if kind == "code":
            i, sc = locate(rw, rm, tw, tm, (addr - BASE) // 4)
            out[name] = (BASE + 4 * i, sc)
        elif kind == "ram":
            val, sc, _ = vote(rw, rm, tw, tm, addr)
            out[name] = (val, sc)
        else:
            # a literal the model reads: located directly, and confirmed by the vote on the
            # value it holds in 1.42 (several literals hold the same pointer)
            i, sc = locate(rw, rm, tw, tm, (addr - BASE) // 4)
            val, vsc, where = vote(rw, rm, tw, tm, int(rw[(addr - BASE) // 4]))
            if i not in where:
                sc = 0.0
            out[name] = (BASE + 4 * i, max(sc, vsc) if i in where else 0.0)
    return out


def dsp_tags(data: bytes, body: bytes) -> tuple[str, str]:
    """What this release's DSP and FPGA identify as (fake_dsp.c's dsp_version_tag).

    DSP Program: the tag at the end of the DSP image this update file carries, which is what
    the DSP answers once the update has flashed it. FPGA: the main CPU's expected version
    (the ROM string dsp_fpga_identity_version_check compares, "3.16" on 1.42) plus Icom's
    published FPGA version as the second half ("1.13" from 1.14 on; 1.10, 1.11, 1.12 for
    1.11-1.13, per notes/firmware-versions.md): the bitstream carries no tag of its own.
    """
    prog = next(c for c in dsp_chunks.extract(data) if c.name == "dsp_program")
    prog_tag = prog.decompressed.rstrip(b"\xff")[-8:].decode()
    m = re.search(rb"(\d\.\d\d)\x00{4} {4}\x00{4}(\d\.\d\d)\x00{4}(\d\.\d\d)\x00{4}", body)
    fpga_expect = m.group(2).decode()
    fpga_icom = {"3.13": "1.10", "3.14": "1.11", "3.15": "1.12"}.get(fpga_expect, "1.13")
    # 4 chars per half, as the DSP sends them: "3.16" + "1.13" -> "31601130"
    return prog_tag, (fpga_expect + "0" + fpga_icom + "0").replace(".", "")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("ref", type=Path, help="the 1.42 update file (the addresses' origin)")
    ap.add_argument("others", type=Path, nargs="+")
    ap.add_argument("--c", action="store_true", help="print C initialisers")
    args = ap.parse_args(argv)
    rv, ref, _ = body_of(args.ref)
    if rv != "1.42":
        raise SystemExit(f"{args.ref} is {rv}; the reference must be 1.42")
    bad = 0
    for p in args.others:
        v, body, data = body_of(p)
        prof = profile(ref, body)
        prog, fpga = dsp_tags(data, body)
        low = [k for k, (_, sc) in prof.items() if sc < MIN_SCORE]
        bad += bool(low)
        if args.c:
            vals = ", ".join(f".{k} = 0x{a:08x}" for k, (a, _) in prof.items())
            va = BASE + VERSION_RE.search(body).start()
            print(f'    {{ "{v}", .version_addr = 0x{va:08x}, {vals}, .dsp_tag = "{prog}", .fpga_tag = "{fpga}" }},'
                  + (f"  /* LOW CONFIDENCE: {', '.join(low)} */" if low else ""))
        else:
            print(f"{v}: dsp {prog} fpga {fpga}")
            for k, (a, sc) in prof.items():
                print(f"  {k:20s} 0x{a:08x}  ({sc:.2f}){'  LOW' if sc < MIN_SCORE else ''}")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
