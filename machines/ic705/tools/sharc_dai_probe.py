#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Recover DAI routing facts from an already-decoded IC-705 shared flash.

This is a deliberately narrow static probe, not a SHARC CPU emulator. It
understands the ADI loader blocks and the constant/AND/OR/BSET instructions
in the 3.02/3.03/3.06 DAI setup, locating it by operands rather than a fixed
PM address. Unknown instructions fail instead of guessing. It never opens
a DAT or emits instruction listings; build_flash.py decodes the containers.

References: ADI Loader and Utilities Manual rev 1.3, table 54; SHARC
Programming Reference rev 2.4, chapters 9/10. Addresses are word addresses.
"""

import argparse
from dataclasses import dataclass, field
import json
from pathlib import Path
import struct


MASK = 0xffffffff
REVERSE = bytes(int(f"{x:08b}"[::-1], 2) for x in range(256))


@dataclass
class Image:
    short: dict = field(default_factory=dict)
    normal: dict = field(default_factory=dict)
    wide: dict = field(default_factory=dict)
    blocks: list = field(default_factory=list)
    final_offset: int = 0


def load_stream(stream):
    """Read normalized SPI bytes, including the 256-instruction kernel.

    INIT_L16 and INIT_L48 pad odd counts to even; padding is not loaded.
    FINAL_INIT has a different format and terminates this block reader.
    The normal and short dictionaries preserve logical address units.
    """
    result = Image()
    offset = 0x600
    while True:
        if offset + 4 > len(stream):
            raise ValueError("missing FINAL_INIT")
        tag = struct.unpack_from("<I", stream, offset)[0]
        if tag == 0:
            result.final_offset = offset
            return result
        if tag not in (1, 2, 3, 4, 5, 6) or offset + 12 > len(stream):
            raise ValueError(f"unsupported/truncated loader header at {offset:#x}")
        tag, count, address = struct.unpack_from("<III", stream, offset)
        if count > 0x100000 or address + count > 0x100000000:
            raise ValueError("unreasonable loader extent")
        header = offset
        offset += 12
        destination = {1: result.normal, 2: result.wide, 3: result.short,
                       4: result.normal, 5: result.wide, 6: result.normal}[tag]
        if tag in (1, 2):
            destination.update((address + i, 0) for i in range(count))
        else:
            width = {3: 2, 4: 4, 5: 6, 6: 8}[tag]
            stored = count + (count & 1 if tag in (3, 5) else 0)
            if offset + stored * width > len(stream):
                raise ValueError("truncated loader payload/padding")
            for i in range(count):
                start = offset + i * width
                destination[address + i] = int.from_bytes(
                    stream[start:start + width], "little")
            offset += stored * width
        result.blocks.append((header, tag, count, address))


def load_flash(data):
    """Use the decoded flash's SHARC slot; undo SPI bit order only."""
    if len(data) != 0x200000:
        raise ValueError("expected a decoded 2 MiB shared FPGA/DSP flash")
    return load_stream(data[0x40008:0x80008].translate(REVERSE))


def signed(value, bits):
    return (value ^ (1 << (bits - 1))) - (1 << (bits - 1))


@dataclass(frozen=True)
class Bits:
    """An expression (MMR[origin] & keep) | value; origin None is constant."""
    origin: int | None
    keep: int
    value: int

    @classmethod
    def constant(cls, value):
        return cls(None, 0, value & MASK)

    def and_constant(self, value):
        return Bits(self.origin, self.keep & value, self.value & value)

    def or_constant(self, value):
        return Bits(self.origin, self.keep & ~value & MASK,
                    (self.value | value) & MASK)


def instruction_words(short, pc, size):
    """Fetch only the words an instruction actually occupies (including gaps)."""
    try:
        return [short[pc + i] for i in range(size)]
    except KeyError as exc:
        raise ValueError(f"missing instruction word at {pc:#x}") from exc


def routing_start(short):
    """Find the first PBEN mask/load, independently of firmware relocation."""
    hits = []
    for pc, first in short.items():
        if first >> 8 != 0xf or first & 0xff:  # full immediate into R0
            continue
        try:
            _, high, low = instruction_words(short, pc, 3)
            parts = instruction_words(short, pc + 3, 3)
        except ValueError:
            continue
        move = parts[0] << 32 | parts[1] << 16 | parts[2]
        if (high << 16 | low == MASK ^ (0x3f << 18)  # P04 PBEN field mask
                and move >> 42 == 4 and not (move >> 39 & 7)
                and move >> 32 & 127 == 2 and move & MASK == 0x2478):
            hits.append(pc)
    if len(hits) != 1:
        raise ValueError(f"expected one DAI setup anchor, found {len(hits)}")
    return hits[0]


def routing_writes(short, start=None, end=None, *, mmr_range=(0x2430, 0x247b)):
    """Symbolically reduce the straight-line DAI setup to masked writes.

    No reset value is assumed. A row means new=(old & ~mask) | value.
    VISA short immediates sign-extend; treating FFC0 as 0000FFC0 would
    incorrectly erase unrelated routes in the same register.
    """
    if start is None:
        start = routing_start(short)
    registers = {}
    writes = []
    pc = start
    while end is None or pc < end:
        first, = instruction_words(short, pc, 1)
        # The compiler restores saved registers immediately after the setup.
        # Only auto-ranging may stop here; an explicit range must decode fully.
        if end is None and first >> 13 == 2:
            _, middle = instruction_words(short, pc, 2)
            prefix = first << 32 | middle << 16
            if (middle & 127 == 63 and prefix >> 31 & 1 == 0
                    and prefix >> 32 & 1 == 0 and prefix >> 41 & 7 == 6
                    and prefix >> 38 & 7 == 7):
                if not writes:
                    raise ValueError("empty routing routine")
                break
        if first >> 12 == 0xc:
            size = 1
        elif first >> 8 == 0xf:
            size = 2 if first & 0x80 else 3
        elif first >> 10 == 4 or first >> 8 == 2:
            size = 3
        else:
            raise ValueError(f"unsupported instruction at {pc:#x}")
        parts = instruction_words(short, pc, size) + [0] * (3 - size)
        first, second, third = parts
        word = first << 32 | second << 16 | third
        top = first >> 8
        size = 3
        if top == 0x0f:                 # type 17a/b
            size = 2 if first & 0x80 else 3
            value = signed(second, 16) if size == 2 else word & MASK
            registers[first & 0x7f] = Bits.constant(value)
        elif word >> 42 == 4:           # type 14a, direct MMR move
            if word >> 41 & 1 or word >> 39 & 1:
                raise ValueError("unexpected PM/long-word move")
            address, register = word & MASK, first & 0x7f
            if not mmr_range[0] <= address <= mmr_range[1]:
                raise ValueError(f"unexpected MMR at {pc:#x}")
            if word >> 40 & 1:
                expression = registers[register]
                if expression.origin not in (None, address):
                    raise ValueError("write depends on another MMR")
                mask = ~expression.keep & MASK
                writes.append(dict(pc=pc, address=address, mask=mask,
                                   value=expression.value & mask))
            else:
                registers[register] = Bits(address, MASK, 0)
        elif first >> 12 == 0xc:        # short compute, AND/OR two registers
            size = 1
            operation, target, source = first >> 8 & 15, first >> 4 & 15, first & 15
            right = registers[source]
            if operation not in (0xc, 0xd) or right.keep:
                raise ValueError(f"unsupported short compute at {pc:#x}")
            left = registers[target]
            registers[target] = (left.and_constant(right.value) if operation == 0xc
                                 else left.or_constant(right.value))
        elif top == 2:                  # immediate BSET, type 6a
            if word >> 16 & 63 != 0x30 or word >> 33 & 31 != 31:
                raise ValueError(f"unsupported shift at {pc:#x}")
            target, source, bit = word >> 4 & 15, word & 15, word >> 8 & 255
            if bit > 31:
                raise ValueError("invalid bit number")
            registers[target] = registers[source].or_constant(1 << bit)
        else:
            raise ValueError(f"unsupported instruction at {pc:#x}")
        pc += size
    if end is not None and pc != end:
        raise ValueError("setup did not end on an instruction boundary")
    return writes


def fold_writes(writes):
    """Return known bits of each final MMR, without inventing reset bits."""
    result = {}
    for row in writes:
        old = result.get(row["address"], dict(mask=0, value=0))
        mask, value = row["mask"], row["value"]
        result[row["address"]] = dict(mask=old["mask"] | mask,
                                      value=(old["value"] & ~mask) | value)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("flash", type=Path, help="already-decoded private shared flash")
    args = parser.parse_args()
    image = load_flash(args.flash.read_bytes())
    writes = routing_writes(image.short)
    print(json.dumps(dict(blocks=len(image.blocks), final_offset=image.final_offset,
                          writes=writes, final=fold_writes(writes)), indent=2))


if __name__ == "__main__":
    main()
