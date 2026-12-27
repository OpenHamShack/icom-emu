#!/usr/bin/env python3
"""Who writes a RAM address in stock firmware: gdbstub write watchpoints from reset, with callers.

    watch_writes.py --watch 0x2039024c:2:noise [--watch ADDR:LEN[:NAME] ...]
                    [--dat private/ic7300/versions/7300_142.dat] [--prepare "06 05 01"]
                    [--civ "14 03 00 60"] [--seconds 20] [--changes-only] [--out FILE.json]

Built 27 Dec 2026 to find where stock 1.42's FM squelch noise reading (0x2039024c) gets its
0x428f at boot (notes/dsp-protocol.md "FM noise squelch"), and kept general: any address with
no obvious static writer. QEMU starts stopped (-S), the watchpoints go in when the body's first
instruction runs (--arm-at), and every write that hits one stops the guest; the tool reads pc, lr, the value
now in memory and the stack, then lets it run on. Under -icount the stop comes with the store
not yet done and continuing re-runs it into the same stop, so each hit is single-stepped with
the watchpoints lifted; pc and registers are the stop's, the value is read after the step.

The caller chain is reconstructed from the stack: every word in the 1 KB above sp that points
just after an ARM `bl`/`blx` in the image is a return address, nearest first. That over-reports
(stale frames, saved data that happens to look like code) and can miss frames of functions that
keep lr in a register; it is a lead to confirm in the disassembly, not a proof.

--prepare CMDS runs one boot first, sends the CI-V commands (hex bytes, ';' between commands),
waits for the settings to reach the EEPROM, and stops; the traced boot then starts from that
EEPROM, so a setting such as FM is in force from the first instruction. --civ sends commands in
the traced boot once CI-V answers. Hits are written as they happen; --changes-only keeps only the
writes that change the value (the first write is always kept).
-icount shift=1,sleep=off by default.
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fw_smoke import Radio, civ_reply, power_up  # noqa: E402
import gdbrsp  # noqa: E402
from qemu_launch import gdb_args  # noqa: E402

TOOLS = Path(__file__).resolve().parent
REPO = TOOLS.parents[2]
IMAGE_BASE = 0x20005000   # body.bin's load address (notes/memory-map.md)


def parse_watch(s: str) -> tuple[int, int, str]:
    parts = s.split(":")
    addr = int(parts[0], 0)
    length = int(parts[1], 0) if len(parts) > 1 else 4
    name = parts[2] if len(parts) > 2 else f"{addr:#x}"
    return addr, length, name


def parse_civ(s: str) -> list[list[int]]:
    return [[int(b, 16) for b in c.split()] for c in s.split(";") if c.strip()]


class Tracer:
    def __init__(self, port: int, watches, image: bytes, changes_only: bool, out,
                 arm_at: int | None = None):
        self.g = gdbrsp.GdbRsp(port=port, timeout=10)
        self.watches = watches
        self.image = image
        self.changes_only = changes_only
        self.out = out
        self.last: dict[int, int | None] = {a: None for a, _, _ in watches}
        self.count: dict[int, int] = {a: 0 for a, _, _ in watches}
        self.hits: list[dict] = []
        self.stop = False
        self.arm_at = arm_at
        if arm_at is None:
            self.arm()
        elif not self.g.try_breakpoint(arm_at):
            raise RuntimeError(f"no hardware breakpoint at {arm_at:#x}")

    def arm(self) -> None:
        for addr, length, _ in self.watches:
            self.g.set_watchpoint(addr, length, kind=2)

    def disarm(self) -> None:
        for addr, length, _ in self.watches:
            self.g.remove_watchpoint(addr, length, kind=2)

    def step_over(self) -> None:
        """Get past the store that hit. Under -icount, continuing from a watchpoint stop
        re-executes the store and stops on it again, forever (first tries: 51699 stops at one
        pc with identical registers and the boot never reached CI-V), so do what gdb does:
        lift the watchpoints, single-step, put them back."""
        self.disarm()
        self.g.step()
        self.arm()

    def is_return_address(self, a: int) -> bool:
        """a points just after a `bl`/`blx` in the image (ARM state)."""
        off = a - 4 - IMAGE_BASE
        if a & 3 or off < 0 or off + 4 > len(self.image):
            return False
        insn = int.from_bytes(self.image[off:off + 4], "little")
        return (insn & 0x0F000000) == 0x0B000000 or (insn & 0xFE000000) == 0xFA000000 or \
            (insn & 0x0FFFFFF0) == 0x012FFF30

    def run(self) -> None:
        self.g.cont()
        while not self.stop:
            try:
                reply = self.g.wait_stop(timeout=0.5)
            except (TimeoutError, OSError):
                continue
            if not reply.startswith("T"):
                if reply.startswith("W") or reply.startswith("X"):
                    return
                self.g.cont()
                continue
            fields = dict(kv.split(":", 1) for kv in reply[3:].split(";") if ":" in kv)
            waddr = None
            for k in ("watch", "awatch", "rwatch"):
                if k in fields:
                    waddr = int(fields[k], 16)
            if waddr is not None:
                self.record(waddr)
            elif self.arm_at is not None:
                self.g.clear_breakpoint(self.arm_at)
                self.arm_at = None
                self.arm()
                print(json.dumps({"armed": True}), file=self.out, flush=True)
            self.g.cont()

    def record(self, waddr: int) -> None:
        match = [(a, n, name) for a, n, name in self.watches if a <= waddr < a + n] or \
                [(a, n, name) for a, n, name in self.watches if waddr <= a < waddr + 4]
        regs = self.g.read_registers()
        sp = regs["r13"]
        stack = self.g.read_memory(sp, 0x400)
        self.step_over()   # the store has now happened, whichever side of it the stop was
        if not match:
            return
        addr, length, name = match[0]
        val = int.from_bytes(self.g.read_memory(addr, length), "little")
        self.count[addr] += 1
        if self.changes_only and self.last[addr] is not None and val == self.last[addr]:
            return
        prev, self.last[addr] = self.last[addr], val
        chain = [int.from_bytes(stack[i:i + 4], "little") for i in range(0, len(stack), 4)]
        chain = [a - 4 for a in chain if self.is_return_address(a)][:10]
        hit = {"n": self.count[addr], "name": name, "addr": f"{addr:#x}", "value": f"{val:#x}",
               "prev": None if prev is None else f"{prev:#x}",
               "pc": f"{regs['r15']:#x}", "lr": f"{regs['r14']:#x}",
               "regs": {k: f"{regs[k]:#x}" for k in ("r0", "r1", "r2", "r3", "r4")},
               "calls": [f"{a:#x}" for a in chain]}
        self.hits.append(hit)
        print(json.dumps(hit), file=self.out, flush=True)


def prepare(args, flash: Path, eeprom: Path, work: Path) -> bool:
    log = work / "prepare.log"
    radio = Radio(flash, eeprom, work, args.icount, log)
    try:
        freq, _ = power_up(radio, True, args.boot_seconds)
        if freq is None:
            print("FAIL prepare boot: no CI-V")
            return False
        radio.wait_guest(2.0)
        for c in parse_civ(args.prepare):
            r = civ_reply(radio, *c)
            print(f"prepare {bytes(c).hex(' ')} -> {r.hex(' ') if r else None}")
            radio.wait_guest(0.5)
        # the settings write-back pump (0x2001a1ec) moves 32 bytes per tick; give it time
        radio.wait_guest(args.writeback)
    finally:
        radio.close()
    return True


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dat", type=Path, default=REPO / "private/ic7300/versions/7300_142.dat")
    ap.add_argument("--watch", action="append", type=parse_watch, required=True)
    ap.add_argument("--prepare", help="CI-V commands for a first boot whose EEPROM is kept")
    ap.add_argument("--civ", help="CI-V commands to send once the traced boot answers")
    ap.add_argument("--seconds", type=float, default=20, help="guest s to trace after CI-V is up")
    ap.add_argument("--writeback", type=float, default=8, help="guest s for --prepare's save")
    ap.add_argument("--changes-only", action="store_true")
    # The loader clears RAM below the body thousands of times over before the body runs (first
    # try: 10644 stops on one word, all zero, at pc 0x200042b8, and the boot never reached
    # CI-V); none of that is the firmware's own writing, so by default the watchpoints go in
    # when the body's first instruction runs.
    ap.add_argument("--arm-at", type=lambda s: None if s == "reset" else int(s, 0),
                    default=IMAGE_BASE, help="insert the watchpoints when pc reaches this "
                    "(default the body entry, 0x20005000; 'reset' for the first instruction)")
    ap.add_argument("--icount", default="shift=1,sleep=off")
    ap.add_argument("--boot-seconds", type=float, default=90)
    ap.add_argument("--out", type=Path, help="JSON lines, one per hit (default stdout)")
    ap.add_argument("--keep", action="store_true")
    args = ap.parse_args(argv)

    work = Path(tempfile.mkdtemp(prefix="watchw", dir=os.environ.get("TMPDIR")))
    flash, eeprom = work / "flash.bin", work / "eeprom.img"
    out = subprocess.run([sys.executable, str(TOOLS / "build_flash.py"), "--dat", str(args.dat),
                          "--out", str(flash), "--json"], capture_output=True, text=True)
    if out.returncode:
        print(f"FAIL build: {out.stdout or out.stderr}")
        return 1
    print(f"firmware {json.loads(out.stdout).get('version')}", flush=True)
    from build_riic_eeprom_image import build as build_eeprom
    with contextlib.redirect_stdout(io.StringIO()):
        build_eeprom(eeprom, pwrk_hold=True)
    # the image as it sits in RAM, for telling return addresses from data
    sys.path.insert(0, str(REPO / "tools"))
    from icom_fw import container
    image = container.parse(args.dat.read_bytes()).body.decompressed

    if args.prepare and not prepare(args, flash, eeprom, work):
        return 1
    sink = open(args.out, "w") if args.out else sys.stdout
    gargs = gdb_args()
    radio = Radio(flash, eeprom, work, args.icount, work / "qemu.log", extra=gargs + ["-S"])
    tracer = Tracer(gdbrsp.DEFAULT_PORT, args.watch, image, args.changes_only, sink,
                    args.arm_at)
    th = threading.Thread(target=tracer.run, daemon=True)
    th.start()
    try:
        on = eeprom.read_bytes()[0x3E00] & 0x80
        freq, booted = power_up(radio, not on, args.boot_seconds)
        print(f"CI-V up after {booted:.1f} guest s (freq {freq})", flush=True)
        for c in parse_civ(args.civ or ""):
            r = civ_reply(radio, *c)
            print(f"civ {bytes(c).hex(' ')} -> {r.hex(' ') if r else None}", flush=True)
        radio.wait_guest(args.seconds, wall_cap=args.seconds * 30)
    finally:
        tracer.stop = True
        th.join(timeout=5)
        radio.close()
        if args.out:
            sink.close()
        print("write counts: " + ", ".join(f"{name} {tracer.count[a]}"
                                           for a, _, name in args.watch))
        if args.keep:
            print(f"kept {work}")
        else:
            shutil.rmtree(work, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
