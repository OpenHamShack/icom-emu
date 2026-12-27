#!/usr/bin/env python3
"""Which control feeds which slot of stock 1.42's DSP parameter table, by changing one at a time.

    dsp_table_sweep.py [--dat private/ic7300/versions/7300_142.dat] [--mode USB|CW|FM|...]
                       [--groups modes,levels,functions,menu,tx] (menu:FIRST-LAST for part)
                       [--settle 0.8] [--out FILE.json]

Built 27 Dec 2026 for the docs work on stock 1.42. The CPU keeps the DSP's live settings in a
24-word table at 0x20414c88 (built by dsp_cmd_table_init 0x200b1540, one word per DSP opcode:
00 01 20 22 23 24 25 27 40 41 42 43 44 48 49 4a 4b 4c 4d 4e 4f 61 62 6b, the 0x20 slot also
carrying 0x21 words) and dsp_param_sync_tick (0x200b11c0) sends a slot whenever it differs
from its shadow at +0x60. civ_dsp_sweep.py records the words on the link; this tool reads the
table itself over QMP before and after each change as well, so each word lands on its slot
even when the fake DSP's log would not say which, and a control that changes a slot the
firmware has not sent yet still shows.

Each step is read-modify-restore where CI-V can read the control back: read the value, set
another one (+1, else -1, in the item's own BCD width), then put the original back, so the
radio stays in one known state and each change differs from the last in one control only.
Groups:
  modes      every operating mode, the filters, data mode
  levels     14 01..14 17
  wide       14 xx to 0/64/192/255 with NR, NB, notch, monitor, VOX and COMP on
  functions  16 xx, 1A 03 / 1A 04, RIT
  menu       1A 05 0001..0216, every item the radio answers (CI-V/USB link items skipped)
  keys       SPEECH and a few plain key presses (announcer, beep)
  tx         the same TX-side levels and functions with PTT keyed (CI-V 1C 00 01)
  entries    the 25 records of the level-descriptor table at 0x20199fb0, one control each,
             with the setting byte each one targets (0x203de732..0x203de74c) read back as well;
             the TX-only ones again with PTT keyed, the CW and RTTY ones in their mode
  autotune   CW, then the AUTO TUNE key: the only time 0x4e (and C3, the DSP's tone offset)
             are in play
  entrywide  the entries a step of one does not move (COMP level, NR level, VOX gain,
             anti-VOX, CW pitch: each a coarser setting under a 0..255 CI-V level) to 0 and 255
  vox        the fake DSP's vox-trip / anti-vox-trip knobs with VOX on and off, reading the
             TX state (1C 00) and table slot 0 each time
  ovf        the fake DSP's adc-overflow knob on and off, with CI-V 15 07 and the RAM it
             passes through (0x203df1ce, 0x20390314) read each time
The radio boots in USB; --mode puts it in another mode first, for mode-dependent items.

Output: one line per step (label, CI-V, reply, table slots that changed, words logged on the
link), then per slot the steps that changed it. --out writes the same as JSON.
-icount shift=1,sleep=off by default; runs headless, about 20-40 min for every group.
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fw_smoke import Radio, civ_reply, power_up  # noqa: E402
from screenshot import hmp, qmp_cmd  # noqa: E402

TOOLS = Path(__file__).resolve().parent
REPO = TOOLS.parents[2]

TABLE = 0x20414C88       # 1.42: dsp_cmd_table_init's table, 24 words; shadow at +0x60
SLOTS = 24
# The level-descriptor table at 0x20199fb0 (26 records of 28 bytes, record 0 empty): what
# each record stores to. Read in 1.42 (setter 0x20046bf0), reported per step by "entries".
SETTINGS, SETTINGS_LEN = 0x203DE732, 27

MODES = {"LSB": 0x00, "USB": 0x01, "AM": 0x02, "CW": 0x03, "RTTY": 0x04, "FM": 0x05,
         "CW-R": 0x07, "RTTY-R": 0x08}

# 1A 05 items that change the link we are talking over (transceive, USB/CI-V routing, the
# USB control lines): skipped, a sweep that loses CI-V halfway reports nothing after it.
MENU_SKIP = set(range(71, 81))

# 14 xx levels the IC-7300 has (CI-V reference); 16 xx functions with their value range.
LEVELS = [0x01, 0x02, 0x03, 0x06, 0x07, 0x08, 0x09, 0x0a, 0x0b, 0x0c, 0x0d, 0x0e, 0x0f,
          0x10, 0x12, 0x15, 0x16, 0x17]
FUNCTIONS = {0x02: 2, 0x12: 3, 0x22: 1, 0x40: 1, 0x41: 1, 0x42: 1, 0x43: 1, 0x44: 1, 0x45: 1,
             0x46: 1, 0x47: 2, 0x48: 1, 0x4f: 1, 0x50: 1, 0x56: 1, 0x57: 2, 0x58: 2, 0x5d: 4}
TX_LEVELS = [0x0a, 0x0b, 0x0e, 0x0f, 0x15, 0x16, 0x17]
TX_FUNCTIONS = {0x44: 1, 0x45: 1, 0x46: 1, 0x58: 2}


def bcd_digits(data: bytes) -> str | None:
    s = data.hex()
    return s if s and s.isdigit() else None


def enc_bcd(v: int, width: int) -> list[int]:
    s = f"{v:0{width}d}"
    return [int(s[i:i + 2], 16) for i in range(0, width, 2)]


class Sweep:
    def __init__(self, radio: Radio, log: Path, settle: float):
        self.radio, self.log, self.settle = radio, log, settle
        self.pos = 0
        self.shot_dir: Path | None = None
        self.steps: list[dict] = []
        self.table = self.read_table()
        self.settings = self.read_settings()
        self.drain_log()

    def read_table(self) -> list[int]:
        out = hmp(self.radio.qmp, f"xp /{SLOTS}wx {TABLE:#x}")
        words = [int(t, 16) for line in out.splitlines() for t in line.split(":")[1].split()]
        return words[:SLOTS]

    def read_bytes(self, addr: int, n: int) -> list[int]:
        out = hmp(self.radio.qmp, f"xp /{n}bx {addr:#x}")
        return [int(t, 16) for line in out.splitlines() for t in line.split(":")[1].split()][:n]

    def read_settings(self) -> list[int]:
        return self.read_bytes(SETTINGS, SETTINGS_LEN)

    def drain_log(self) -> list[str]:
        with open(self.log, errors="replace") as f:
            f.seek(self.pos)
            text = f.read()
            self.pos = f.tell()
        return [m.group(1) for m in re.finditer(r"\] (cmd [0-9a-f]{8}[^\n]*)", text)]

    def cmd(self, *payload: int) -> bytes | None:
        return civ_reply(self.radio, *payload)

    def step(self, label: str, *payload: int, quiet: bool = False) -> bytes | None:
        """Send one command, wait, and record what moved in the table and on the link."""
        self.drain_log()
        before = self.table
        reply = self.cmd(*payload)
        self.radio.wait_guest(self.settle)
        after = self.read_table()
        words = self.drain_log()
        self.table = after
        changed = {i: (b, a) for i, (b, a) in enumerate(zip(before, after)) if a != b}
        sbefore, self.settings = self.settings, self.read_settings()
        moved = {SETTINGS + i: (b, a) for i, (b, a) in enumerate(zip(sbefore, self.settings))
                 if a != b}
        rec = {"label": label, "civ": bytes(payload).hex(" "),
               "reply": reply.hex(" ") if reply is not None else None,
               "slots": {str(i): [f"{b:08x}", f"{a:08x}"] for i, (b, a) in changed.items()},
               "settings": {f"{k:#x}": [b, a] for k, (b, a) in moved.items()},
               "link": [w.split()[1] for w in words]}
        self.steps.append(rec)
        if not quiet or changed or words or moved:
            sl = " ".join(f"[{i}] {b:08x}->{a:08x}" for i, (b, a) in changed.items()) or "-"
            st = " ".join(f"{k & 0xfff:03x}:{b}->{a}" for k, (b, a) in moved.items())
            print(f"{label:34s} {rec['civ']:24s} -> {rec['reply']}: {sl}  link "
                  f"{' '.join(rec['link']) or '-'}{'  set ' + st if st else ''}", flush=True)
        return reply

    def read_modify_restore(self, label: str, prefix: tuple[int, ...], lo: int = 0,
                            hi: int | None = None) -> None:
        """Read `prefix`, set a neighbouring value, put the original back."""
        r = self.cmd(*prefix)
        if r is None or r == b"\xfa" or not r.startswith(bytes(prefix)):
            print(f"{label:34s} {bytes(prefix).hex(' '):24s} -> "
                  f"{r.hex(' ') if r else None}: not readable, skipped", flush=True)
            return
        data = r[len(prefix):]
        digits = bcd_digits(data)
        if digits is None:
            print(f"{label:34s} read {data.hex(' ')}: not BCD, skipped", flush=True)
            return
        v, width = int(digits), len(digits)
        tried = [v + 1, v - 1] if hi is None else [x for x in (v + 1, v - 1, lo) if lo <= x <= hi]
        for alt in tried:
            if alt < 0 or alt >= 10 ** width:
                continue
            rep = self.step(f"{label} {v}->{alt}", *prefix, *enc_bcd(alt, width))
            if rep == b"\xfb":
                self.step(f"{label} {alt}->{v} (restore)", *prefix, *enc_bcd(v, width))
                return
        print(f"{label:34s} {v}: no other value accepted", flush=True)

    # --- groups -----------------------------------------------------------------------------

    def modes(self) -> None:
        for name, code in MODES.items():
            for fil in (1, 2, 3):
                self.step(f"mode {name} FIL{fil}", 0x06, code, fil)
        self.step("mode USB FIL2", 0x06, 0x01, 0x02)
        for d in (1, 2, 3, 0):
            self.step(f"data mode D{d}", 0x1a, 0x06, 0x01 if d else 0x00, d if d else 0x00)
        self.step("mode USB FIL2", 0x06, 0x01, 0x02)

    def levels(self, which=LEVELS, tag="") -> None:
        for sub in which:
            self.read_modify_restore(f"{tag}14 {sub:02x}", (0x14, sub), 0, 255)

    def wide(self) -> None:
        """Each level to the far end of its range and back, with the function it belongs to
        switched on: a step of one is inside a quantisation step for several of them (NR level,
        PBT, CW pitch), and NR/NB/notch/monitor/VOX levels only reach the DSP while on."""
        for on in ((0x16, 0x40, 0x01), (0x16, 0x22, 0x01), (0x16, 0x48, 0x01),
                   (0x16, 0x45, 0x01), (0x16, 0x46, 0x01), (0x16, 0x44, 0x01)):
            self.step(f"16 {on[1]:02x} on", *on)
        for sub in LEVELS:
            r = self.cmd(0x14, sub)
            if not r or not r.startswith(bytes((0x14, sub))) or bcd_digits(r[2:]) is None:
                continue
            v = int(r[2:].hex())
            for alt in ((0, 64, 192, 255) if sub not in (0x07, 0x08) else (0, 96, 160, 255)):
                self.step(f"14 {sub:02x} {v}->{alt}", 0x14, sub, *enc_bcd(alt, 4))
            self.step(f"14 {sub:02x} ->{v} (restore)", 0x14, sub, *enc_bcd(v, 4))
        for on in ((0x16, 0x40), (0x16, 0x22), (0x16, 0x48), (0x16, 0x45), (0x16, 0x46),
                   (0x16, 0x44)):
            self.step(f"16 {on[1]:02x} off (restore)", *on, 0x00)

    def functions(self, which=FUNCTIONS, tag="") -> None:
        for sub, top in which.items():
            self.read_modify_restore(f"{tag}16 {sub:02x}", (0x16, sub), 0, top)
        if not tag:
            self.read_modify_restore("1A 03 filter width", (0x1a, 0x03))
            self.read_modify_restore("1A 04 AGC time", (0x1a, 0x04))
            self.read_modify_restore("21 01 RIT on", (0x21, 0x01), 0, 1)
            self.step("21 00 RIT +500 Hz", 0x21, 0x00, 0x00, 0x05, 0x00)
            self.step("21 00 RIT 0", 0x21, 0x00, 0x00, 0x00, 0x00)

    def menu(self, first: int = 1, last: int = 216) -> None:
        for n in range(first, last + 1):
            if n in MENU_SKIP:
                continue
            hi, lo = divmod(n, 100)
            self.read_modify_restore(f"1A 05 {n:04d}", (0x1a, 0x05, int(f"{hi:02d}", 16),
                                                        int(f"{lo:02d}", 16)))

    def keys(self) -> None:
        """Front-panel keys with no CI-V equivalent: SPEECH (the announcer), and a plain key
        press, which beeps (Beep Level 1A 05 0021)."""
        for key, hold in (("SPEECH/LOCK", 0.15), ("RIT", 0.15), ("RIT", 0.15),
                          ("P.AMP/ATT", 0.15), ("P.AMP/ATT", 0.15), ("P.AMP/ATT", 0.15)):
            self.drain_log()
            before = self.table
            self.radio.press(key, hold_s=hold, settle=0.0)
            seen, words = [], []
            for _ in range(12):        # sample the table while the key's effect runs
                self.radio.wait_guest(0.25)
                t = self.read_table()
                seen += [(i, b, a) for i, (b, a) in enumerate(zip(before, t)) if a != b]
                before = t
            words = self.drain_log()
            self.table = before
            rec = {"label": f"key {key}", "civ": "", "reply": None,
                   "slots": {str(i): [f"{b:08x}", f"{a:08x}"] for i, b, a in seen},
                   "link": [w.split()[1] for w in words]}
            self.steps.append(rec)
            print(f"{'key ' + key:34s} {'':24s}    : "
                  f"{' '.join(f'[{i}] {b:08x}->{a:08x}' for i, b, a in seen) or '-'}  link "
                  f"{' '.join(rec['link']) or '-'}", flush=True)

    # (record numbers, CI-V prefix, range) for "entries"; record 0 of the table is empty
    ENTRIES_RX = [("1-3 RF power", (0x14, 0x0a), 0, 255), ("4 mic gain", (0x14, 0x0b), 0, 255),
                  ("5 COMP", (0x16, 0x44), 0, 1), ("6 COMP level", (0x14, 0x0e), 0, 255),
                  ("7 monitor", (0x16, 0x45), 0, 1), ("8 monitor gain", (0x14, 0x15), 0, 255),
                  ("12 NB level", (0x14, 0x12), 0, 255),
                  ("13 NB depth", (0x1a, 0x05, 0x01, 0x89), 0, 9),
                  ("14 NB width", (0x1a, 0x05, 0x01, 0x90), 0, 255),
                  ("15 NR level", (0x14, 0x06), 0, 255), ("16 notch pos", (0x14, 0x0d), 0, 255),
                  ("17-20 notch width", (0x16, 0x57), 0, 2),
                  ("21 VOX gain", (0x14, 0x16), 0, 255), ("22 anti-VOX", (0x14, 0x17), 0, 255),
                  ("23 VOX delay", (0x1a, 0x05, 0x01, 0x91), 0, 20),
                  ("24 VOX voice delay", (0x1a, 0x05, 0x01, 0x92), 0, 3)]
    ENTRIES_CW = [("9 key speed", (0x14, 0x0c), 0, 255), ("10 CW pitch", (0x14, 0x09), 0, 255),
                  ("25 BK-IN delay", (0x14, 0x0f), 0, 255)]
    ENTRIES_TX = [("1-3 RF power", (0x14, 0x0a), 0, 255), ("4 mic gain", (0x14, 0x0b), 0, 255),
                  ("6 COMP level", (0x14, 0x0e), 0, 255),
                  ("8 monitor gain", (0x14, 0x15), 0, 255)]
    ENTRY_FUNCS = ((0x16, 0x22), (0x16, 0x40), (0x16, 0x48), (0x16, 0x46), (0x16, 0x44),
                   (0x16, 0x45))

    def entries(self) -> None:
        """Each record of the level-descriptor table through its own control. NB, NR, manual
        notch, VOX, COMP and monitor are switched on first: their levels reach the DSP only
        while on, and an unchanged table would not say whether the record is dead or gated."""
        for f in self.ENTRY_FUNCS:
            self.step(f"16 {f[1]:02x} on", *f, 0x01)
        for lab, pre, lo, hi in self.ENTRIES_RX:
            self.read_modify_restore(f"entry {lab}", pre, lo, hi)
        self.step("PTT on", 0x1c, 0x00, 0x01)
        self.radio.wait_guest(1.0)
        for lab, pre, lo, hi in self.ENTRIES_TX:
            self.read_modify_restore(f"TX entry {lab}", pre, lo, hi)
        self.step("PTT off", 0x1c, 0x00, 0x00)
        for f in self.ENTRY_FUNCS:
            self.step(f"16 {f[1]:02x} off (restore)", *f, 0x00)
        self.step("mode CW", 0x06, MODES["CW"], 0x01)
        for lab, pre, lo, hi in self.ENTRIES_CW:
            self.read_modify_restore(f"CW entry {lab}", pre, lo, hi)
        self.step("mode RTTY", 0x06, MODES["RTTY"], 0x01)
        self.read_modify_restore("RTTY entry 11 twin peak", (0x16, 0x4f), 0, 1)
        self.step("mode USB", 0x06, MODES["USB"], 0x02)

    def entrywide(self) -> None:
        for f in ((0x16, 0x40), (0x16, 0x46), (0x16, 0x44)):
            self.step(f"16 {f[1]:02x} on", *f, 0x01)
        for lab, sub in (("6 COMP level", 0x0e), ("15 NR level", 0x06), ("21 VOX gain", 0x16),
                         ("22 anti-VOX", 0x17)):
            self.wide_one(f"entry {lab}", sub)
        for f in ((0x16, 0x40), (0x16, 0x46), (0x16, 0x44)):
            self.step(f"16 {f[1]:02x} off (restore)", *f, 0x00)
        self.step("mode CW", 0x06, MODES["CW"], 0x01)
        self.wide_one("CW entry 10 CW pitch", 0x09)
        self.step("mode USB", 0x06, MODES["USB"], 0x02)

    def wide_one(self, label: str, sub: int) -> None:
        r = self.cmd(0x14, sub)
        if not r or not r.startswith(bytes((0x14, sub))) or bcd_digits(r[2:]) is None:
            print(f"{label}: not readable", flush=True)
            return
        v = int(r[2:].hex())
        for alt in (0, 255):
            self.step(f"{label} {v}->{alt}", 0x14, sub, *enc_bcd(alt, 4))
        self.step(f"{label} ->{v} (restore)", 0x14, sub, *enc_bcd(v, 4))

    def vox(self) -> None:
        """VOX keyed from the DSP's side: C0 bit 5 (vox-trip) and bit 4 (anti-vox-trip), the
        path READ in 1.42 through 0x203def54/55 and 0x2006c698 to the TX request word."""
        def knob(name: str, on: bool) -> None:
            qmp_cmd(self.radio.qmp, "qom-set", path="/machine/dsp", property=name, value=on)

        def look(label: str) -> None:
            self.radio.wait_guest(0.5)
            r = self.cmd(0x1c, 0x00)
            t = self.read_table()[0]
            ram = self.read_bytes(0x203DEF54, 2) + self.read_bytes(0x203904C8, 1)
            rec = {"label": label, "civ": "1c 00", "reply": r.hex(" ") if r else None,
                   "slots": {"0": [f"{t:08x}", f"{t:08x}"]},
                   "ram": {"0x203def54": ram[0], "0x203def55": ram[1], "0x203904c8": ram[2]},
                   "link": [w.split()[1] for w in self.drain_log()]}
            self.steps.append(rec)
            print(f"{label:34s} 1C 00 -> {rec['reply']}  slot0 {t:08x}  def54/55={ram[0]}/"
                  f"{ram[1]} 4c8={ram[2]:#04x}  link {' '.join(rec['link']) or '-'}", flush=True)

        self.drain_log()
        look("VOX off, no trip")
        knob("vox-trip", True)
        look("VOX off, trip")
        knob("vox-trip", False)
        self.step("16 46 on (VOX)", 0x16, 0x46, 0x01)
        look("VOX on, no trip")
        knob("vox-trip", True)
        look("VOX on, trip")
        self.radio.wait_guest(1.0)
        look("VOX on, trip +1 s")
        knob("vox-trip", False)
        look("VOX on, trip dropped")
        self.radio.wait_guest(2.5)
        look("VOX on, trip dropped +3 s")
        knob("anti-vox-trip", True)
        knob("vox-trip", True)
        look("VOX on, trip with anti-VOX")
        knob("anti-vox-trip", False)
        knob("vox-trip", False)
        self.radio.wait_guest(3.0)
        look("VOX on, both dropped +3 s")
        self.step("16 46 off (restore)", 0x16, 0x46, 0x00)

    def autotune(self) -> None:
        """AUTO TUNE in CW: the CPU sends 0x4e only with 0x01 b0 bit 1 set (READ, 0x200b2220),
        and the DSP fills C3 (its tone offset) only in CW. The fake DSP does not answer C3, so
        the radio will not find a signal; what this shows is which words AUTO TUNE sends."""
        self.step("mode CW", 0x06, MODES["CW"], 0x01)
        for _ in range(2):
            self.drain_log()
            before = self.table
            self.radio.press("AUTO TUNE", hold_s=0.15, settle=0.0)
            seen = []
            for _ in range(8):
                self.radio.wait_guest(0.25)
                t = self.read_table()
                seen += [(i, b, a) for i, (b, a) in enumerate(zip(before, t)) if a != b]
                before = t
            words = self.drain_log()
            self.table = before
            rec = {"label": "key AUTO TUNE", "civ": "", "reply": None,
                   "slots": {str(i): [f"{b:08x}", f"{a:08x}"] for i, b, a in seen},
                   "link": [w.split()[1] for w in words]}
            self.steps.append(rec)
            print(f"{'key AUTO TUNE':34s} {'':24s}    : "
                  f"{' '.join(f'[{i}] {b:08x}->{a:08x}' for i, b, a in seen) or '-'}  link "
                  f"{' '.join(rec['link']) or '-'}", flush=True)
        self.step("mode USB", 0x06, MODES["USB"], 0x02)

    def ovf(self) -> None:
        """The fake DSP's adc-overflow knob (C1 bit 31): the CPU path READ in 1.42 is reply
        word +7 bit 7 -> 0x203df1ce (0x200b4fa4) -> 0x20390314 (0x20052ba4) -> CI-V 15 07."""
        for on in (False, True, False):
            qmp_cmd(self.radio.qmp, "qom-set", path="/machine/dsp", property="adc-overflow",
                    value=on)
            self.radio.wait_guest(1.0)
            r = self.cmd(0x15, 0x07)
            ram = (self.read_bytes(0x203DF1CE, 1)[0], self.read_bytes(0x20390314, 1)[0])
            rec = {"label": f"adc-overflow {'on' if on else 'off'}", "civ": "15 07",
                   "reply": r.hex(" ") if r is not None else None, "slots": {},
                   "ram": {"0x203df1ce": ram[0], "0x20390314": ram[1]}, "link": []}
            self.steps.append(rec)
            if self.shot_dir:
                self.radio.screen().save(self.shot_dir / f"ovf_{'on' if on else 'off'}.png")
            print(f"{rec['label']:34s} 15 07 -> {rec['reply']}  0x203df1ce={ram[0]} "
                  f"0x20390314={ram[1]}", flush=True)

    def tx(self) -> None:
        self.step("PTT on", 0x1c, 0x00, 0x01)
        self.radio.wait_guest(1.0)
        self.levels(TX_LEVELS, tag="TX ")
        self.functions(TX_FUNCTIONS, tag="TX ")
        self.step("PTT off", 0x1c, 0x00, 0x00)


def run(args) -> int:
    work = Path(tempfile.mkdtemp(prefix="dsptable", dir=os.environ.get("TMPDIR")))
    flash, eeprom = work / "flash.bin", work / "eeprom.img"
    out = subprocess.run([sys.executable, str(TOOLS / "build_flash.py"), "--dat", str(args.dat),
                          "--out", str(flash), "--json"], capture_output=True, text=True)
    version = json.loads(out.stdout or "{}").get("version", "?")
    if out.returncode or version != "1.42":
        print(f"FAIL build: {out.stdout or out.stderr} (the table address is 1.42's)")
        return 1
    from build_riic_eeprom_image import build as build_eeprom
    with contextlib.redirect_stdout(io.StringIO()):
        build_eeprom(eeprom, pwrk_hold=True)
    os.environ["RZA1H_DEBUG"] = "dsp"
    log = work / "qemu.log"
    radio = Radio(flash, eeprom, work, args.icount, log)
    try:
        freq, booted = power_up(radio, True, args.boot_seconds)
        if freq is None:
            print(f"FAIL boot: no CI-V reply in {booted:.0f} s guest")
            return 1
        radio.wait_guest(3.0)
        sw = Sweep(radio, log, args.settle)
        sw.shot_dir = Path(args.out).parent if args.out else None
        boot_table = list(sw.table)
        boot_words = re.findall(r"\] cmd ([0-9a-f]{8})", log.read_text(errors="replace"))
        print("boot table: " + " ".join(f"[{i}]{w:08x}" for i, w in enumerate(sw.table)))
        print(f"boot link words ({len(boot_words)}): {' '.join(boot_words)}", flush=True)
        if args.mode != "USB":
            sw.step(f"mode {args.mode}", 0x06, MODES[args.mode], 0x01)
        for g in args.groups.split(","):
            if g.startswith("menu:"):
                a, b = g[5:].split("-")
                sw.menu(int(a), int(b))
            else:
                getattr(sw, g)()
        by_slot: dict[int, list[str]] = {}
        for s in sw.steps:
            for i in s["slots"]:
                by_slot.setdefault(int(i), []).append(s["label"])
        print("\nper slot:")
        for i in range(SLOTS):
            labs = [lab for lab in by_slot.get(i, []) if "(restore)" not in lab]
            print(f"  [{i:2d}] {sw.table[i] >> 24:02x}: {'; '.join(labs) or '(nothing)'}")
        if args.out:
            Path(args.out).write_text(json.dumps({"version": version, "mode": args.mode,
                                                  "boot_table": [f"{w:08x}" for w in boot_table],
                                                  "boot_link": boot_words, "steps": sw.steps},
                                                 indent=1))
    finally:
        radio.close()
        if args.keep:
            print(f"kept {work}")
        else:
            shutil.rmtree(work, ignore_errors=True)
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dat", type=Path, default=REPO / "private/ic7300/versions/7300_142.dat")
    ap.add_argument("--icount", default="shift=1,sleep=off", help="'off' for no -icount")
    ap.add_argument("--mode", choices=sorted(MODES), default="USB")
    ap.add_argument("--groups", default="modes,levels,functions,menu,tx")
    ap.add_argument("--settle", type=float, default=0.8, help="guest seconds after each change")
    ap.add_argument("--boot-seconds", type=float, default=60)
    ap.add_argument("--out", help="write the steps as JSON here")
    ap.add_argument("--keep", action="store_true", help="keep the work directory (qemu.log)")
    return run(ap.parse_args(argv))


if __name__ == "__main__":
    sys.exit(main())
