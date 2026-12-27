#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Extract codec startup facts from private, decoded IC-705 shared flash.

This is a narrow static operand decoder, not an emulator or general disassembler.
Anchors use TWI MMR operands, not firmware versions or relocated PM addresses.
Output contains register/value facts, never instruction bytes or listings.
See sharc-dai-codec.md for the interpretation and supported release comparison.
"""

import argparse
from dataclasses import dataclass
import json
from pathlib import Path

from sharc_dai_probe import (MASK, fold_writes, instruction_words, load_flash,
                             routing_writes, signed)


@dataclass(frozen=True)
class Instruction:
    pc: int
    size: int
    kind: str
    args: tuple = ()
    condition: int = 31


def decode(short, pc):
    """Decode the VISA forms in codec setup, including one/two-word forms.

    References: ADI SHARC Programming Reference rev. 2.4, chapters 9/10.
    Universal register numbers, conditions and compute fields stay numeric.
    Decoding a compute field does not imply that its operation is executed.
    """
    h, = instruction_words(short, pc, 1)
    top = h >> 8
    if h in (1, 0x1901):
        return Instruction(pc, 1, "nop" if h == 1 else "rframe")
    if h >> 12 == 0xc:
        return Instruction(pc, 1, "short_compute", (h & 0xfff,))
    if h >> 12 == 9 and h & 0x10:
        return Instruction(pc, 1, "stack_move", (h >> 9 & 7, h >> 6 & 7,
                                               h >> 5 & 1, h & 15))
    size = 3
    if top == 0xf and h & 0x80:
        size = 2
    elif top == 1 and h & 0x80:
        size = 2
    elif h >> 12 == 9 and (h >> 2 & 7) in (1, 2):
        size = 2
    elif top in (8, 9) or h >> 13 in (2, 3):
        _, middle = instruction_words(short, pc, 2)
        if middle & 127 == 63:
            size = 2
    parts = instruction_words(short, pc, size) + [0] * (3 - size)
    word = parts[0] << 32 | parts[1] << 16 | parts[2]
    condition = word >> 33 & 31
    kind, args = None, ()
    if top == 0xf:
        kind = "immediate"
        args = (h & 127, (signed(parts[1], 16) if size == 2 else word) & MASK)
        condition = 31
    elif word >> 42 == 4:
        if word >> 41 & 1 or word >> 39 & 1:
            raise ValueError(f"unsupported PM/long-word move at {pc:#x}")
        kind = "store" if word >> 40 & 1 else "load"
        args, condition = (h & 127, word & MASK), 31
    elif top == 0x14:
        kind, args, condition = "system_bit", (0x70 | (h & 15), word >> 37 & 7,
                                               word & MASK), 31
    elif top in (6, 7):
        target = word & 0xffffff
        if top == 7:
            target = pc + signed(target, 24)
        kind = "call" if word >> 39 & 1 else "branch"
        args = (target, bool(word >> 26 & 1))
    elif top == 0x18:
        kind, args, condition = "cjump", (word & 0xffffff,), 31
    elif top == 0x16:
        kind, args, condition = "modify", (word >> 32 & 7, word & MASK), 31
    elif top == 1:
        kind = "compute"
        args = ((word >> 16 if size == 2 else word) & 0x7fffff,)
        if size == 2:
            condition = 31
    elif top == 2:
        kind, args = "shift_immediate", (word >> 16 & 63, word >> 4 & 15,
                                          word & 15, word >> 8 & 255)
    elif word >> 44 == 7:
        if size != 2:
            raise ValueError(f"unsupported parallel register move at {pc:#x}")
        source = (word >> 38 & 31) * 4 + (word >> 31 & 3)
        kind, args = "move", (word >> 23 & 127, source)
    elif top in (8, 9):
        if size != 2 or top != 8 or word >> 39 & 1:
            raise ValueError(f"unsupported indirect branch at {pc:#x}")
        kind, args = "indirect", (word >> 30 & 7, word >> 27 & 7,
                                   bool(word >> 26 & 1))
    elif word >> 45 == 2:
        if size != 2:
            raise ValueError(f"unsupported parallel memory move at {pc:#x}")
        kind, args = "indexed_move", (word >> 23 & 127, word >> 31 & 1)
    elif h >> 12 == 9:
        form = h >> 2 & 7
        condition = 31
        if form in (0, 1):
            kind, args = "stack_immediate", ((parts[1] if size == 2 else word & MASK),)
        elif form == 2:
            kind, args = "frame_move", (word >> 23 & 127, h >> 8 & 1,
                                        signed(parts[1] & 127, 7))
    if kind is None:
        raise ValueError(f"unsupported instruction at {pc:#x}")
    return Instruction(pc, size, kind, args, condition)


def function(short, start, limit=2048):
    """Linear decode through a conventional delayed return, not execution.

    Both arms of forward branches remain visible. Unknown encodings, gaps and
    unexpected return forms fail. CJUMP's compiler-generated stack delay slots
    are decoded too, but are not mistaken for additional control transfers.
    """
    result, pc = [], start
    while pc - start < limit:
        ins = decode(short, pc)
        result.append(ins)
        pc += ins.size
        if ins.kind == "indirect":
            if ins.condition != 31 or ins.args != (4, 6, True):
                raise ValueError(f"unexpected return at {ins.pc:#x}")
            for kind in ("rframe", "nop"):
                delay = decode(short, pc)
                if delay.kind != kind:
                    raise ValueError(f"unexpected return delay slot at {pc:#x}")
                result.append(delay)
                pc += delay.size
            return result
    raise ValueError(f"no return within function bound at {start:#x}")


def unique(items, what):
    items = list(items)
    if len(items) != 1:
        raise ValueError(f"expected one {what}, found {len(items)}")
    return items[0]


def find_sequence(short, pattern):
    """Find an adjacent sequence of decoded operands; ignore candidate misses."""
    hits = []
    for start in short:
        pc = start
        try:
            for kind, args in pattern:
                ins = decode(short, pc)
                if (ins.kind, ins.args, ins.condition) != (kind, args, 31):
                    break
                pc += ins.size
            else:
                hits.append(start)
        except ValueError:
            continue
    return hits


def constant_stores(instructions, constants):
    """Track immediate/register moves and report direct stores with known data."""
    registers = dict(constants)
    stores = []
    for ins in instructions:
        if ins.kind == "immediate" and ins.condition == 31:
            registers[ins.args[0]] = ins.args[1]
        elif ins.kind == "move":
            dst, src = ins.args
            value = registers.get(src)
            registers.pop(dst, None)
            if ins.condition == 31 and value is not None:
                registers[dst] = value
        elif ins.kind == "store":
            register, address = ins.args
            if register in registers:
                stores.append(dict(pc=ins.pc, address=address, value=registers[register]))
        elif ins.kind in ("cjump", "call", "compute", "short_compute", "shift_immediate"):
            registers = dict(constants)
        elif ins.kind == "load":
            registers.pop(ins.args[0], None)
    return stores


def startup_lists(instructions, writer, constants, default_address=None):
    """Recover both linear branch arms; require fresh constant writer arguments."""
    registers = dict(constants)
    groups, current = [], None
    address = default_address
    for ins in instructions:
        if ins.kind == "immediate":
            registers[ins.args[0]] = ins.args[1]
        elif ins.kind == "move":
            dst, src = ins.args
            value = registers.get(src)
            registers.pop(dst, None)
            if ins.condition == 31 and value is not None:
                registers[dst] = value
        elif ins.kind == "store" and ins.args[1] == 0x441c:
            address = registers.get(ins.args[0])
            if address is None:
                raise ValueError(f"unknown TWI address at {ins.pc:#x}")
            current = None
        elif ins.kind == "cjump":
            if ins.args[0] == writer:
                if address is None or 4 not in registers or 8 not in registers:
                    raise ValueError(f"unknown codec arguments at {ins.pc:#x}")
                if not (0 <= address < 128 and 0 <= registers[4] < 256
                        and 0 <= registers[8] < 256):
                    raise ValueError(f"invalid codec byte/address at {ins.pc:#x}")
                if current is None:
                    current = dict(address=address, writes=[])
                    groups.append(current)
                current["writes"].append(dict(pc=ins.pc, register=registers[4],
                                              value=registers[8]))
            registers = dict(constants)
        elif ins.kind in ("load", "compute", "short_compute", "shift_immediate", "branch"):
            registers = dict(constants)
    return groups


def probe(image):
    short = image.short
    # The compiler's startup establishes the constant modify registers used by
    # the call sites. Locate those assignments rather than assume reset values.
    abi = unique(find_sequence(short, [("immediate", (0x2e, 1)),
                                      ("immediate", (0x26, 1)),
                                      ("immediate", (0x2d, 0)),
                                      ("immediate", (0x25, 0))]), "ABI constants")
    constants = {0x2e: 1, 0x26: 1, 0x2d: 0, 0x25: 0}
    timing = unique(find_sequence(short, [("immediate", (0x14, 0x94)),
                                         ("store", (0x14, 0x4404)),
                                         ("immediate", (0x24, 0x6464)),
                                         ("store", (0x24, 0x4400))]), "TWI setup")
    init = function(short, timing)
    writer_store = unique(find_sequence(short, [("store", (4, 0x4480)),
                                                ("immediate", (0x14, 0x50)),
                                                ("store", (0x14, 0x4424))]), "TWI writer")
    writer = writer_store - 8
    writer_code = function(short, writer)
    if writer_code[0].kind != "modify":
        raise ValueError("unrecognized TWI writer prologue")
    flag_start = min(find_sequence(short, [("load", (2, 0x30024))]))
    flag_code = function(short, flag_start)
    flag_events = [dict(pc=i.pc, kind=i.kind, args=i.args, condition=i.condition)
                   for i in flag_code if i.kind in ("load", "store", "system_bit", "move",
                                                   "compute", "immediate")]
    calls = [i for i in init if i.kind == "cjump"]
    if len(calls) != 2:
        raise ValueError("expected two codec startup calls")
    initial = constant_stores(init, constants)
    default = next((s["value"] for s in initial if s["address"] == 0x441c), None)
    positions = {}
    for name, call in zip(("IC301", "IC251"), calls):
        code = function(short, call.args[0])
        bus = unique((i for i in code if i.kind == "cjump" and i.args[0] != writer),
                     f"{name} bus selection")
        bus_code = function(short, bus.args[0])
        # The final indexed load restores the return address, after the last MMR store.
        bus_end = bus_code[-4].pc
        routes = routing_writes(short, bus.args[0], bus_end, mmr_range=(0x1c00, 0x1c22))
        positions[name] = dict(start=code[0].pc, end=code[-1].pc + code[-1].size,
                               bus=bus.args[0], routes=routes, final_routes=fold_writes(routes),
                               branches=[dict(pc=i.pc, target=i.args[0], condition=i.condition)
                                         for i in code if i.kind == "branch"],
                               selections=[dict(pc=i.pc, address=i.args[1]) for i in code
                                           if i.kind == "load"],
                               reset_bits=[dict(pc=i.pc, register=i.args[0], operation=i.args[1],
                                                mask=i.args[2]) for i in code
                                           if i.kind == "system_bit"],
                               addresses=[s for s in constant_stores(code, constants)
                                          if s["address"] == 0x441c],
                               lists=startup_lists(code, writer, constants, default))
    return dict(abi_constants=abi, flag_setup=flag_start, flag_events=flag_events,
                twi_setup=timing, twi_setup_writes=initial, writer=writer,
                writer_stores=[dict(pc=i.pc, register=i.args[0], address=i.args[1])
                               for i in writer_code if i.kind == "store"],
                writer_constants=constant_stores(writer_code, constants), positions=positions)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("flash", type=Path, help="private decoded 2 MiB shared flash")
    args = parser.parse_args()
    print(json.dumps(probe(load_flash(args.flash.read_bytes())), indent=2))


if __name__ == "__main__":
    main()
