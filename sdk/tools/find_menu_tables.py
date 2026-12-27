#!/usr/bin/env python3
"""Find the IC-7300 menu tables and hook points in a firmware release, by signature.

    python3 sdk/tools/find_menu_tables.py [container.dat | body.bin] [--check]

Every address the homebrew loader patches to add menu entries (sdk/docs/ADDING-TO-MENUS.md) was
found by hand in 1.42. This finds each one again from things that do not move between releases
-- the strings a table points at, the shape of a record, a short run of instructions -- so the
guide's steps can be repeated on another release without a disassembler. It prints one line per
item: its name, the address found, and what anchored it.

--check compares the result with the 1.42 addresses build.py and hb/firmware.h use, and exits
non-zero on any difference: run it on 1.42 to show the signatures still find what was traced, and
on another release to see what moved.

Pure Python, no disassembler: the few ARM encodings needed (BL/B targets, a PC-relative LDR's
literal, PUSH) are decoded by hand below.
"""

from __future__ import annotations

import os
import re
import struct
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "tools"))
BASE = 0x20005000

# What 1.42 has (sdk/loader/build.py, sdk/include/hb/firmware.h, notes/ui-menu.md).
KNOWN_142 = {
    "g_settings_item_catalog": 0x2018ed48,
    "g_screen_descriptor_table": 0x2018fe24,
    "g_settings_category_registry": 0x201993e0,
    "registry[SD CARD]": 0x20199500,
    "SD CARD row list": 0x201990bc,
    "padding gap start": 0x20199758,
    "padding gap end": 0x201998cc,
    "g_system_command_table": 0x2018d9e0,
    "g_touch_zone_command_table": 0x2019d530,
    "MENU tile zone 0xe8": 0x2019e2b4,
    "menu_screen_draw": 0x20083568,
    "screen-draw switch: bl menu_screen_draw": 0x2008068c,
    "function_screen_draw": 0x20083f44,
    "screen-draw switch: bl function_screen_draw": 0x200806a0,
    "part_text": 0x200ac6e0,
    "ui redraw-all flag": 0x20390652,
    "menu draw state": 0x20403f64,
    "menu draw state (previous)": 0x20408db0,
    "menu tile handler (command 0x37)": 0x20034564,
    "key_beep": 0x2002fedc,
    "touch slot": 0x203901f2,
    "menu page": 0x203de193,
    "push_or_hold_arm": 0x2002fd44,
    "menu_open_screen": 0x20030d44,
}


class Image:
    def __init__(self, body: bytes):
        self.d = body

    def word(self, a: int) -> int:
        return struct.unpack_from("<I", self.d, a - BASE)[0]

    def find_all(self, pat: bytes, align: int = 1) -> list[int]:
        return [m.start() + BASE for m in re.finditer(re.escape(pat), self.d) if m.start() % align == 0]

    def find_one(self, pat: bytes, what: str, align: int = 1) -> int:
        hits = self.find_all(pat, align)
        if len(hits) != 1:
            raise LookupError(f"{what}: {len(hits)} matches, wanted 1")
        return hits[0]

    def cstr_addr(self, s: bytes) -> int:
        return self.find_one(b"\0" + s + b"\0", f"string {s!r}") + 1

    # ---- ARM (A32) decoding, just what the signatures need ----
    def branch_target(self, a: int) -> int | None:
        w = self.word(a)
        if (w >> 25) & 7 != 5 or w >> 28 == 0xF:
            return None
        off = w & 0xFFFFFF
        if off & 0x800000:
            off -= 1 << 24
        return a + 8 + off * 4

    def is_bl(self, a: int) -> bool:
        return (self.word(a) >> 24) & 0xF == 0xB and self.word(a) >> 28 != 0xF

    def ldr_literal(self, a: int) -> int | None:
        """The value an `ldr rX, [pc, #imm]` at `a` loads, or None."""
        w = self.word(a)
        if w & 0x0F7F0000 != 0x051F0000:
            return None
        imm = w & 0xFFF
        return self.word(a + 8 + (imm if w & 0x800000 else -imm))

    def ldr_literals(self, start: int, n_insns: int) -> list[tuple[int, int]]:
        out = []
        for a in range(start, start + 4 * n_insns, 4):
            v = self.ldr_literal(a)
            if v is not None:
                out.append((a, v))
        return out

    def function_start(self, a: int) -> int:
        """The nearest `push {..., lr}` at or before `a`."""
        while a > BASE:
            if self.word(a) & 0xFFFF4000 == 0xE92D4000:
                return a
            a -= 4
        raise LookupError("no push before %#x" % a)

    def bl_callers(self, target: int, lo: int = BASE, hi: int | None = None) -> list[int]:
        hi = hi or BASE + 0x190000
        return [a for a in range(lo, hi, 4) if self.is_bl(a) and self.branch_target(a) == target]


def find(img: Image) -> dict[str, tuple[int, str]]:
    r: dict[str, tuple[int, str]] = {}
    w = img.word

    # --- The SET-list engine -------------------------------------------------------------
    fu = img.cstr_addr(b"Firmware Update")
    recs = [a - 12 for a in img.find_all(struct.pack("<I", fu), 4) if w(a - 4) & 0xFFFF == 0x0700]
    if len(recs) != 1:
        raise LookupError(f"Firmware Update catalog record: {len(recs)} candidates")
    catalog = recs[0] - 18 * 20     # Firmware Update is catalog item 18 (notes/ui-menu.md)
    r["g_settings_item_catalog"] = (catalog, "record whose en is \"Firmware Update\", index 18")

    title, label = img.cstr_addr(b"SD CARD"), img.cstr_addr(b"\x06SD Card")
    sd_desc = img.find_one(struct.pack("<2I", title, label), "SD CARD descriptor", 4) - 8
    descs = sd_desc - (0x2F - 0x13) * 24
    r["g_screen_descriptor_table"] = (descs, "SD CARD's {title, row label} pair, screen 0x2f")

    fu_row = struct.pack("<I", 3 | 18 << 16)
    lists = [a - 5 * 4 for a in img.find_all(fu_row, 4)]
    entries = [e for l in lists for e in img.find_all(struct.pack("<2I", 8, l), 4)]
    if len(entries) != 1:
        raise LookupError(f"registry[SD CARD]: {len(entries)} candidates")
    sd_entry = entries[0]
    registry = sd_entry - 0x18 * 12
    r["g_settings_category_registry"] = (registry, "the {8, list} entry for category 0x18")
    r["registry[SD CARD]"] = (sd_entry, "count 8, list whose 6th row is catalog item 18")
    r["SD CARD row list"] = (w(sd_entry + 4), "")
    gap = registry + 0x4A * 12
    while w(gap) != 0:
        gap += 4
    end = gap
    while w(end) == 0:
        end += 4
    # A run of zeros is not a free gap: the next table may start with zero fields (in 1.42,
    # g_text_entry_field_table's first record does). The gap ends at the first address
    # anything in the image points at.
    refs = [v for v in struct.unpack_from(f"<{len(img.d) // 4}I", img.d) if gap <= v <= end]
    if refs:
        end = min(refs)
    r["padding gap start"] = (gap, "first zero word after the registry's 0x4a entries")
    r["padding gap end"] = (end, f"{end - gap} bytes: the zero run, cut at the first address "
                                 "any word in the image points at")

    # --- Touch zones and commands ----------------------------------------------------------
    pat = b"".join(struct.pack("<HBB", 0x37, k, 0) for k in range(10)) + \
        struct.pack("<HBB", 0x38, 0, 0) + struct.pack("<HBB", 0x38, 1, 0)
    zt = img.find_one(pat, "MENU's zone->command run", 4) - 0xE8 * 4
    r["g_touch_zone_command_table"] = (zt, "ten {0x37, slot 0..9} then {0x38, 0..1}, at zone 0xe8")
    z = img.find_one(struct.pack("<5H", 0xE8, 7, 96, 33, 122), "zone 0xe8 record", 2)
    r["MENU tile zone 0xe8"] = (img.find_one(struct.pack("<I", z), "zone list", 4),
                                "the zone list pointing at {0xe8, 7-96, 33-122}")

    hits = [a for a in img.find_all(struct.pack("<I", 0x36), 4)
            if all(w(a + 8 * k) == 0x36 + k for k in range(4))]
    if len(hits) != 1:
        raise LookupError(f"command table: {len(hits)} candidates")
    cmds = hits[0] - 0x36 * 8
    r["g_system_command_table"] = (cmds, "{id, handler} records with ids counting up")
    handler = w(cmds + 0x37 * 8 + 4)
    r["menu tile handler (command 0x37)"] = (handler, "g_system_command_table[0x37]")
    r["key_beep"] = (img.branch_target(handler + 4), "the handler's first bl")
    lits = [v for _, v in img.ldr_literals(handler, 8)]
    page_base = lits[0]
    ldrb = w(handler + 12)                                  # ldrb r1, [r0, #0x1f]
    r["menu page"] = (page_base + (ldrb & 0xFFF), "the handler's first literal + its ldrb offset")
    r["touch slot"] = (lits[1], "the handler's second literal")
    # The tile cases sit just before the handler, each `ldr r1, =action; mov r2, #0x25;
    # add r0, r1, #0; bl push_or_hold_arm`; the nearest is SCOPE's, whose action is
    # `push; mov r0, #8; bl menu_open_screen`.
    a = handler
    while not (w(a) == 0xE3A02025 and img.is_bl(a + 8)):
        a -= 4
    r["push_or_hold_arm"] = (img.branch_target(a + 8), "the tile cases' bl after mov r2, #0x25")
    action = img.ldr_literal(a - 4)
    if w(action + 4) & 0xFFFFFF00 != 0xE3A00000:
        raise LookupError("tile action does not start push; mov r0, #screen")
    r["menu_open_screen"] = (img.branch_target(action + 8),
                             f"SCOPE's action: mov r0, #{w(action + 4) & 0xff:#x}; bl")

    # --- Screen drawing --------------------------------------------------------------------
    sig = struct.pack("<3I", 0xE3A020DE, 0xE300114F, 0xE3A00001)   # mov r2,#0xde; movw r1,#0x14f; mov r0,#1
    menu_draw = img.function_start(img.find_one(sig, "SCOPE tile draw", 4))
    r["menu_screen_draw"] = (menu_draw, "function holding mov r2,#0xde; movw r1,#0x14f; mov r0,#1")
    callers = img.bl_callers(menu_draw)
    if len(callers) != 1:
        raise LookupError(f"bl menu_screen_draw: {len(callers)} callers")
    r["screen-draw switch: bl menu_screen_draw"] = (callers[0], "its only caller")
    fd = img.branch_target(callers[0] + 0x14)
    r["function_screen_draw"] = (fd, "the switch's next case, 0x14 bytes on")
    r["screen-draw switch: bl function_screen_draw"] = (callers[0] + 0x14, "")
    lits = [v for _, v in img.ldr_literals(menu_draw, 12)]
    r["ui redraw-all flag"] = (lits[0], "menu_screen_draw's 1st literal (ldrb; and r5, r0, #1)")
    r["menu draw state"] = (lits[1], "its 2nd literal (r4)")
    r["menu draw state (previous)"] = (lits[2], "its 3rd literal (r6)")
    a = menu_draw
    while not (w(a) == 0xE5902004 and w(a + 4) == 0xE3A00001 and img.is_bl(a + 8)):
        a += 4                                              # ldr r2, [r0, #4]; mov r0, #1; bl
    r["part_text"] = (img.branch_target(a + 8), "the title's bl: ldr r2, [r0, #4]; mov r0, #1; bl")
    return r


def load(path: Path) -> bytes:
    data = path.read_bytes()
    if path.suffix.lower() == ".dat":
        from icom_fw.container import parse
        return parse(data).body.decompressed
    return data


def main() -> None:
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    fw_dir = Path(os.environ.get("ICOM_FW_DIR", REPO / "private" / "ic7300"))
    path = Path(args[0]) if args else fw_dir / "7300_142.dat"
    found = find(Image(load(path)))
    bad = 0
    for name, (addr, how) in found.items():
        known = KNOWN_142.get(name)
        mark = "" if known is None else ("  =1.42" if known == addr else f"  1.42 has {known:#x}")
        bad += known is not None and known != addr
        print(f"{name:44s} {addr:#010x}{mark}{'  ' + how if how else ''}")
    if "--check" in sys.argv:
        print("all match 1.42" if not bad else f"{bad} differ from 1.42")
        sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
