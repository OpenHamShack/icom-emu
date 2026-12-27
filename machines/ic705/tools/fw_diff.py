#!/usr/bin/env python3
"""Cross-version analysis of every IC-705 release: regenerates the tables in
notes/firmware-versions-diff.md from the private firmware files.

    fw_diff.py decode [--jobs N] [--out DIR]   decode every .dat (heavy: run on the build host)
    fw_diff.py parts                           container parts, hashes and sizes (table 1)

The firmware stays private. Inputs are private/ic705/firmware/ (dat/, main/, MANIFEST.json);
decoded parts go to private/ic705/firmware/analysis/<release>/ (or --out). Nothing this
prints contains Icom bytes: hashes (truncated), sizes, offsets and version strings only.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import json
import os
import struct
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
sys.path.insert(0, str(HERE / "byof"))
sys.path.insert(0, str(HERE))


def private_dir() -> Path:
    p = REPO / "private" / "ic705" / "firmware"
    return p if p.exists() else Path.home() / "icom-emu" / "private" / "ic705" / "firmware"


FW = private_dir()
ANALYSIS = FW / "analysis"


def releases() -> list[str]:
    """E then J, each in version order (the order the tables use)."""
    names = [p.stem for p in (FW / "dat").glob("705*.dat")]
    return sorted(names, key=lambda n: (n[3], n[4:]))


def sha(b: bytes, n: int = 8) -> str:
    return hashlib.sha256(b).hexdigest()[:n]


# ---------------------------------------------------------------------------------------
# decode

# Decoded artifacts kept per release. The ELF wrappers, the LZSS streams and the full
# clear body are dropped: the body is 10 MB per release and only its regions' hashes are
# needed, which body_regions() records before it is thrown away.
KEEP = ("bootstrap.bin", "aux1.application.bin", "aux2.application.bin", "dsp.image.bin",
        "wlan.image.bin", "main.application.bin", "manifest.json")


def body_regions(body: bytes) -> dict:
    """Hashes of the decoded main domain's regions (705E140 offsets; see the note's
    section 1 for how each was identified). Boundaries that move are found, not assumed."""
    csize, osize = struct.unpack_from("<II", body, 0x10000)
    out = {}

    def put(name, a, e):
        out[name] = dict(off=hex(a), size=e - a, sha=hashlib.sha256(body[a:e]).hexdigest())

    put("bootstrap", 0, 0x4000)
    put("loader", 0x4000, 0x10000)
    put("boot64k", 0, 0x10000)
    put("main_lzss", 0x10000, 0x10008 + csize)
    put("aux_embedded", 0x262000, 0x26b000)
    put("gfx", 0x26b000, 0x5f0000)
    put("slot_pad", 0x5f0000, 0x600000)
    # Constant region: a length-prefixed TrueType font, a second one 4-aligned after it,
    # then padding and a 16-byte tag in the last bytes of the domain.
    f1 = struct.unpack_from("<I", body, 0x600000)[0]
    a2 = (0x600004 + f1 + 3) & ~3
    f2 = struct.unpack_from("<I", body, a2)[0]
    put("font1", 0x600000, 0x600004 + f1)
    put("font2", a2, a2 + 4 + f2)
    put("const_rest", a2 + 4 + f2, len(body) - 16)
    out["tag"] = body[-16:].decode("ascii", "replace")
    out["main_out"] = osize
    return out


def decode_one(rel: str, out: Path) -> dict:
    from ic705_decode import decode_file
    import build_flash

    d = out / rel
    raw = (FW / "dat" / f"{rel}.dat").read_bytes()
    with tempfile.TemporaryDirectory() as tmp:
        t = Path(tmp)
        decode_file(FW / "dat" / f"{rel}.dat", t)
        d.mkdir(parents=True, exist_ok=True)
        body = (t / "main_body.clear.bin").read_bytes()
        for name in KEEP:
            if (t / name).exists():
                (d / name).write_bytes((t / name).read_bytes())
    info = dict(release=rel, header=build_flash.header_chips(raw), footer=raw[-2:].hex(),
                size=len(raw), regions=body_regions(body))
    (d / "regions.json").write_text(json.dumps(info, indent=1) + "\n")
    return info


def cmd_decode(a) -> int:
    out = Path(a.out or os.environ.get("RUNNER_OUT") or ANALYSIS)
    rels = releases()
    with concurrent.futures.ProcessPoolExecutor(a.jobs) as ex:
        for info in ex.map(decode_one, rels, [out] * len(rels)):
            print(info["release"], info["regions"]["tag"], flush=True)
    return 0


# ---------------------------------------------------------------------------------------
# CI-V command table

BASE = 0x20005000


def main_image(rel: str) -> bytes:
    return (FW / "main" / f"{rel}.main.bin").read_bytes()


def words(b: bytes):
    n = len(b) // 4
    return struct.unpack(f"<{n}I", b[:n * 4])


def civ_table(b: bytes) -> dict:
    """The CI-V dispatcher and its command table. The dispatcher is the IC-7300's design
    (cmp rN,#41 / ldr r2,=table / add r0,r2,r0,lsl #3): 8-byte entries {handler base index,
    subcommand length, pointer to an FD-terminated subcommand list}."""
    w = words(b)
    for i in range(len(w) - 6):
        if ((w[i] & 0xffffff00) == 0xe3500000 and w[i + 5] == 0xe0820180
                and (w[i + 4] & 0xfffff000) == 0xe59f2000):
            ncmd = w[i] & 0xff
            lit = BASE + 4 * (i + 4) + 8 + (w[i + 4] & 0xfff)
            table = w[(lit - BASE) // 4]
            cmds = {}
            for c in range(ncmd):
                o = table - BASE + 8 * c
                base, ln = b[o], b[o + 1]
                p = struct.unpack_from("<I", b, o + 4)[0]
                if not base and not p:
                    continue
                subs = []
                if p:
                    q = p - BASE
                    while b[q] != 0xfd and len(subs) < 300:
                        subs.append(b[q:q + ln].hex())
                        q += ln
                cmds[f"{c:02x}"] = dict(base=base, ln=ln, subs=subs)
            return dict(dispatch=BASE + 4 * i, table=table, ncmd=ncmd, cmds=cmds)
    raise ValueError("CI-V dispatcher not found")


def civ_keys(t: dict) -> set:
    out = set()
    for c, v in t["cmds"].items():
        out |= {f"{c} {s}" for s in v["subs"]} if v["subs"] else {c}
    return out


def civ_handlers(b: bytes, t: dict) -> dict:
    """(cmd sub) -> its 16-byte handler entry {flags, set, read, precheck}. The handler
    table's address is the literal the dispatcher loads before 'add r0,r0,r2,lsl #4'."""
    w = lambda a: struct.unpack_from("<I", b, a - BASE)[0]
    H = None
    for a in range(t["dispatch"], t["dispatch"] + 0x200, 4):
        if (w(a) & 0xff7ff000) == 0xe51f0000 and (w(a + 4) & 0xfff0fff0) == 0xe0804200:
            off = w(a) & 0xfff
            H = w(a + 8 + (off if w(a) & 0x00800000 else -off))
            break
    if H is None:
        return {}
    out = {}
    for c, v in t["cmds"].items():
        for k, s in enumerate(v["subs"] or [None]):
            out[c + (f" {s}" if s else "")] = struct.unpack_from("<4I", b, H - BASE + 16 * (v["base"] + k))
    return dict(htab=H, h=out)


# ---------------------------------------------------------------------------------------
# updater: how the main flash is written


def bl_target(x, at):
    off = x & 0xffffff
    off -= 0x1000000 if off & 0x800000 else 0
    return at + 8 + 4 * off


def updater_writes(b: bytes) -> dict:
    """The updater's 64 KiB block writer and what it is asked to write. 705E140: the writer
    0x20069af0 reads a block, descrambles it, memcmp()s it with the flash (mapped at
    0x18000000) and erases and programs the block only when they differ; the update
    sequence (0x2006dab0) calls it for flash 0 with length 0x10000 (bootstrap and loader),
    then for the inactive slot (length 0x5f0000) and the constant region."""
    w = words(b)
    writer = None
    for i in range(len(w) - 8):
        # orr r1, rN, #0x18000000 ; mov r2, #0x10000 ; blx memcmp ; cmp r0, #0 ; beq skip
        if ((w[i] & 0xfff0f000) == 0xe3801000 and (w[i] & 0xfff) == 0x306
                and w[i + 1] == 0xe3a02801 and (w[i + 2] >> 25) == 0x7d
                and w[i + 3] == 0xe3500000 and (w[i + 4] >> 24) == 0x0a):
            # the function containing it: the nearest push {.., lr} above
            k = i
            while k > 0 and (w[k] & 0xffff4000) != 0xe92d4000:
                k -= 1
            writer = dict(compare=BASE + 4 * i, func=BASE + 4 * k)
            break
    calls = []
    if writer:
        for i in range(len(w)):
            if (w[i] >> 24) == 0xeb and bl_target(w[i], BASE + 4 * i) == writer["func"]:
                # the r1/r2 immediates set up in the eight instructions before the call
                args = {}
                for x in w[max(0, i - 8):i]:
                    if (x & 0xfff00000) == 0xe3a00000:          # mov rd, #imm
                        rd = (x >> 12) & 15
                        rot = ((x >> 8) & 15) * 2
                        imm = x & 0xff
                        args[rd] = ((imm >> rot) | (imm << (32 - rot))) & 0xffffffff
                calls.append(dict(at=BASE + 4 * i, flash=args.get(1), length=args.get(2)))
    return dict(writer=writer, calls=calls)


# ---------------------------------------------------------------------------------------
# settings (EEPROM) layout


def settings_layout(b: bytes) -> dict:
    """The settings signature this image writes to EEPROM 0x3fcc0, the older signatures listed
    beside the SD settings paths, and the table of settings blocks {RAM, shadow, EEPROM,
    size} (the IC-9700's design: 705E140 0x202de924, five entries)."""
    import re
    w = words(b)
    ram = lambda v: 0x20300000 <= v < 0x20a00000
    blocks = None
    for i in range(len(w) - 20):
        k, ent = i, []
        while (k + 3 < len(w) and ram(w[k]) and ram(w[k + 1]) and 0x30000 <= w[k + 2] < 0x40000
               and 0 < w[k + 3] < 0x8000):
            ent.append((w[k + 2], w[k + 3]))
            k += 4
        if len(ent) >= 4:
            blocks = dict(table=BASE + 4 * i, blocks=ent)
            break
    chip1 = b.find(b"Chip1")
    # the signature follows the two 64-byte per-chip records ("...Chip2", "...Chip1")
    own = b[chip1 - 16 + 64:chip1 - 16 + 80].decode("ascii", "replace") if chip1 > 0 else None
    setting = b.find(b"C:\\IC-705\\Setting")
    olds = [m.group().decode() for m in re.finditer(rb"SX4075 V\d\.\d\d-[EJ]00", b[setting - 0x200:setting])]
    return dict(signature=own, loadable=olds, **(blocks or {}))


# ---------------------------------------------------------------------------------------
# functions: boundaries, position-independent fingerprints, matching
#
# The method is the IC-9700's (machines/ic9700/notes/firmware-versions-diff.md, section 3),
# which was calibrated there: a function starts at an ARM push {..,lr} or at a BL target
# reached from at least two call sites (literal-pool words decode as BL, and trusting single
# callers produced dozens of false changes per release); code ends where the CI-V table
# begins. Fingerprints mask every immediate that changes when code moves.


def is_addr(v):
    return 0x20000000 <= v < 0x21000000


def norm(x):
    if (x >> 25) & 7 == 5:
        return x & 0xff000000                    # B/BL
    if (x & 0x0e5f0000) == 0x041f0000:
        return x & 0xfffff000                    # LDR literal
    if (x & 0x0fef0000) == 0x028f0000:
        return x & 0xfffff000                    # ADR
    if (x & 0x0f3f0e00) == 0x0d1f0a00:
        return x & 0xffffff00                    # VLDR literal
    if (x & 0x0ff00000) in (0x03000000, 0x03400000):
        return x & 0xfff0f000                    # MOVW/MOVT
    if is_addr(x):
        return 0xA0A0A0A0
    return x


def cstr(b, a):
    o = a - BASE
    if not 0 <= o < len(b):
        return None
    e = b.find(b"\0", o, o + 80)
    if e <= o + 3:
        return None
    s = b[o:e]
    return s.decode() if all(32 <= c < 127 for c in s) else None


def functions(b: bytes, code_end: int) -> list:
    w = words(b)
    n = len(w)
    starts, callers = set(), {}
    for i, x in enumerate(w):
        if (x & 0xffff4000) == 0xe92d4000:
            starts.add(i)
        if (x >> 24) == 0xeb:
            off = x & 0xffffff
            off -= 0x1000000 if off & 0x800000 else 0
            t = i + 2 + off
            if 0 <= t < n:
                starts.add(t)
                callers[t] = callers.get(t, 0) + 1
    cend = (code_end - BASE) // 4
    starts = sorted(s for s in starts if s < cend and
                    ((w[s] & 0xffff4000) == 0xe92d4000 or callers.get(s, 0) >= 2))
    out = []
    for k, s in enumerate(starts):
        e = starts[k + 1] if k + 1 < len(starts) else cend
        body = w[s:e]
        hw = list(struct.unpack(f"<{2 * len(body)}H", struct.pack(f"<{len(body)}I", *body)))
        for q in range(len(hw) - 1):        # Thumb-2 BL/BLX immediates
            if (hw[q] & 0xf800) == 0xf000 and (hw[q + 1] & 0xd000) in (0xd000, 0xc000):
                hw[q] = 0xf000
                hw[q + 1] &= 0xd000
        nb = [norm(x) for x in struct.unpack(f"<{len(body)}I", struct.pack(f"<{len(hw)}H", *hw))]
        # the embedded "1.xx" version text
        nb = [0x56455253 if (x & 0xff00ff00) == 0x31002e00 or (x & 0x00ff00ff) == 0x002e0031 else x
              for x in nb]
        h = hashlib.sha1(struct.pack(f"<{len(nb)}I", *nb)).hexdigest()[:16]
        strs, calls = [], []
        for j, x in enumerate(body):
            if (x & 0x0f7f0000) == 0x051f0000 and (x >> 28) != 0xf:
                off = x & 0xfff
                li = s + j + 2 + (off if x & 0x00800000 else -off) // 4
                if 0 <= li < n:
                    st = cstr(b, w[li])
                    if st:
                        strs.append(st)
            if (x >> 24) == 0xeb:
                off = x & 0xffffff
                off -= 0x1000000 if off & 0x800000 else 0
                calls.append(BASE + 4 * (s + j + 2 + off))
        out.append(dict(a=BASE + 4 * s, size=4 * (e - s), h=h, sig=bytes((x >> 20) & 0xff for x in body),
                        strs=strs, calls=calls, ncall=callers.get(s, 0)))
    return out


def lis(pairs):
    import bisect
    tails, tid, prev = [], [], [-1] * len(pairs)
    for k, (i, j) in enumerate(pairs):
        p = bisect.bisect_left(tails, j)
        if p == len(tails):
            tails.append(j)
            tid.append(k)
        else:
            tails[p] = j
            tid[p] = k
        prev[k] = tid[p - 1] if p > 0 else -1
    out, k = [], tid[-1] if tid else -1
    while k != -1:
        out.append(pairs[k])
        k = prev[k]
    return out[::-1]


def similarity(a, b):
    import difflib
    la, lb = len(a["sig"]), len(b["sig"])
    if abs(la - lb) > max(la, lb) * 0.6:
        return 0
    s = difflib.SequenceMatcher(None, a["sig"], b["sig"], autojunk=False)
    r = s.quick_ratio()
    return r if r < 0.5 else s.ratio()


def match(A, B):
    """Pair unique fingerprints, keep the longest order-preserving chain as anchors, then pair
    the gaps in order where opcode-class similarity is at least 0.55."""
    from collections import defaultdict
    ha, hb = defaultdict(list), defaultdict(list)
    for i, f in enumerate(A):
        ha[f["h"]].append(i)
    for j, f in enumerate(B):
        hb[f["h"]].append(j)
    pairs = []
    for h, la in ha.items():
        lb = hb.get(h)
        if lb and len(la) == len(lb):
            pairs += list(zip(la, lb))
    pairs.sort()
    anchors = lis(pairs)
    M = {i: (j, "same") for i, j in anchors}
    bounds = [(-1, -1)] + anchors + [(len(A), len(B))]
    for (i0, j0), (i1, j1) in zip(bounds, bounds[1:]):
        ga, gb = list(range(i0 + 1, i1)), list(range(j0 + 1, j1))
        jb = 0
        for i in ga:
            best = (0.55, None)
            for jj in range(jb, min(len(gb), jb + 20)):
                s = similarity(A[i], B[gb[jj]])
                if s > best[0]:
                    best = (s, jj)
            if best[1] is not None:
                M[i] = (gb[best[1]], "changed")
                jb = best[1] + 1
    for i, (j, t) in list(M.items()):
        if t == "changed" and A[i]["h"] == B[j]["h"]:
            M[i] = (j, "same")
    mb = {j for j, _ in M.values()}
    return dict(M=M, added=[j for j in range(len(B)) if j not in mb],
                removed=[i for i in range(len(A)) if i not in M])


def classify(ba, bb, A, B, M):
    """Changed pairs split into trivial (same size, at most two normalised words differ)
    and substantive."""
    triv, sub = [], []
    for i, (j, t) in M.items():
        if t != "changed":
            continue
        fa, fb = A[i], B[j]
        if fa["size"] == fb["size"]:
            wa = struct.unpack_from(f"<{fa['size'] // 4}I", ba, fa["a"] - BASE)
            wb = struct.unpack_from(f"<{fb['size'] // 4}I", bb, fb["a"] - BASE)
            if sum(norm(x) != norm(y) for x, y in zip(wa, wb)) <= 2:
                triv.append((i, j))
                continue
        sub.append((i, j))
    return triv, sub


def funcs_path(rel):
    return ANALYSIS / rel / "funcs.pkl"


def load_funcs(rel):
    import pickle
    return pickle.load(open(funcs_path(rel), "rb"))


def funcs_one(rel, out):
    import pickle
    b = main_image(rel)
    t = civ_table(b)
    f = functions(b, t["table"])
    d = out / rel
    d.mkdir(parents=True, exist_ok=True)
    pickle.dump(f, open(d / "funcs.pkl", "wb"))
    civ = dict(dispatch=t["dispatch"], table=t["table"], ncmd=t["ncmd"], cmds=t["cmds"],
               handlers={k: list(v) for k, v in civ_handlers(b, t).get("h", {}).items()},
               htab=civ_handlers(b, t).get("htab"))
    (d / "civ.json").write_text(json.dumps(civ) + "\n")
    return rel, len(f)


def pairs_wanted(rels):
    """Consecutive releases in each region, E vs J of the same version (the noise floor),
    and every release against 705E140 (for the anchor table)."""
    out = []
    for reg in "EJ":
        r = [x for x in rels if x[3] == reg]
        out += list(zip(r, r[1:]))
    out += [(f"705J{x[4:]}", x) for x in rels if x[3] == "E" and f"705J{x[4:]}" in rels]
    out += [(x, "705E140") for x in rels if x != "705E140"]
    seen, uniq = set(), []
    for p in out:
        if p not in seen:
            seen.add(p)
            uniq.append(p)
    return uniq


def match_one(a, b, src, out):
    import pickle
    A = pickle.load(open(src / a / "funcs.pkl", "rb"))
    B = pickle.load(open(src / b / "funcs.pkl", "rb"))
    m = match(A, B)
    triv, sub = classify(main_image(a), main_image(b), A, B, m["M"])
    m.update(trivial=triv, substantive=sub)
    (out / "match").mkdir(parents=True, exist_ok=True)
    pickle.dump(m, open(out / "match" / f"{a}_{b}.pkl", "wb"))
    same = sum(1 for _, t in m["M"].values() if t == "same")
    return a, b, same, len(triv), len(sub), len(m["added"]), len(m["removed"])


def cmd_funcs(a) -> int:
    out = Path(a.out or os.environ.get("RUNNER_OUT") or ANALYSIS)
    rels = releases()
    with concurrent.futures.ProcessPoolExecutor(a.jobs) as ex:
        for rel, n in ex.map(funcs_one, rels, [out] * len(rels)):
            print(rel, n, "functions", flush=True)
        pairs = pairs_wanted(rels)
        futs = [ex.submit(match_one, x, y, out, out) for x, y in pairs]
        for f in concurrent.futures.as_completed(futs):
            print("match %s %s same %d trivial %d subst %d added %d removed %d" % f.result(), flush=True)
    return 0


# ---------------------------------------------------------------------------------------
# tables for the note


def dsp_segments(d: bytes) -> list:
    """Non-erased runs of the FPGA/DSP configuration flash, in 4 KiB steps."""
    out, start = [], None
    for o in range(0, len(d), 0x1000):
        used = d[o:o + 0x1000] != b"\xff" * 0x1000
        if used and start is None:
            start = o
        if not used and start is not None:
            out.append((start, o))
            start = None
    if start is not None:
        out.append((start, len(d)))
    return out


def cmd_tables(a) -> int:
    import pickle
    rels = releases()
    print("## parts (sha256[:8] / size)\n")
    print("| release | hdr main/sub/DV/DSP rec0,2,1 | boot+loader | main image | gfx | fonts | sub CPU aux1/aux2 "
          "| DV DSP fw | IF DSP prog | FPGA | DSP data | WLAN |")
    print("|" + "---|" * 12)
    prev = {}
    for r in rels:
        d = ANALYSIS / r
        info = json.loads((d / "regions.json").read_text())
        g = info["regions"]
        h = info["header"]
        main = main_image(r)
        dsp = (d / "dsp.image.bin").read_bytes()
        seg = {s: dsp[s:e] for s, e in dsp_segments(dsp)}
        part = lambda off: next((v for k, v in seg.items() if k <= off < k + len(v)), b"")
        aux = [(d / n).read_bytes() if (d / n).exists() else None
               for n in ("aux1.application.bin", "aux2.application.bin")]
        wl = (d / "wlan.image.bin").read_bytes()
        cells = dict(
            boot=g["boot64k"]["sha"][:8], main=f"{sha(main)} {len(main):#x}", gfx=g["gfx"]["sha"][:8],
            fonts=g["font1"]["sha"][:4] + "/" + g["font2"]["sha"][:4],
            aux="/".join(sha(x) for x in aux) if aux[0] else "(absent)",
            dv=f"{sha(part(0x10000))} {len(part(0x10000)):#x}", ifdsp=sha(part(0x40000)),
            fpga=sha(part(0x80000)), dspdata=sha(part(0x180000)), wlan=f"{sha(wl)} {len(wl):#x}")
        mark = lambda k: f"**{cells[k]}**" if prev.get(r[3], {}).get(k) not in (None, cells[k]) else cells[k]
        print(f"| {r[3:]} | {h['hdr0']} {h['subcpu'] or '-'} {h['dvdsp']} {h['dsp0']},{h['dsp2']},{h['dsp1']} | "
              + " | ".join(mark(k) for k in ("boot", "main", "gfx", "fonts", "aux", "dv", "ifdsp", "fpga",
                                              "dspdata", "wlan")) + " |")
        prev[r[3]] = cells
    print("\n## settings\n")
    for r in rels:
        s = settings_layout(main_image(r))
        print(r, s["signature"], " ".join(f"{e:x}:{n:x}" for e, n in s.get("blocks", [])),
              "converts:", ",".join(x[8:12] for x in s["loadable"]))
    print("\n## CI-V table\n")
    for reg in "EJ":
        rr = [x for x in rels if x[3] == reg]
        for x, y in zip([None] + rr, rr):
            t = civ_table(main_image(y))
            add = sorted(civ_keys(t) - civ_keys(civ_table(main_image(x)))) if x else []
            rem = sorted(civ_keys(civ_table(main_image(x))) - civ_keys(t)) if x else []
            print(y, f"dispatch {t['dispatch']:#x} table {t['table']:#x} entries {len(civ_keys(t))}",
                  "added", add, "removed", rem)
    print("\n## function matches (same, trivial, substantive, added, removed)\n")
    for x, y in pairs_wanted(rels):
        f = ANALYSIS / "match" / f"{x}_{y}.pkl"
        if f.exists():
            m = pickle.load(open(f, "rb"))
            same = sum(1 for _, t in m["M"].values() if t == "same")
            print(x, y, same, len(m["trivial"]), len(m["substantive"]), len(m["added"]), len(m["removed"]))
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("decode")
    p.add_argument("--jobs", type=int, default=os.cpu_count())
    p.add_argument("--out")
    p.set_defaults(fn=cmd_decode)
    p = sub.add_parser("funcs", help="function fingerprints and matches (heavy: a build host)")
    p.add_argument("--jobs", type=int, default=os.cpu_count())
    p.add_argument("--out")
    p.set_defaults(fn=cmd_funcs)
    p = sub.add_parser("tables", help="print the note's tables from the decoded files")
    p.set_defaults(fn=cmd_tables)
    a = ap.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    raise SystemExit(main())
