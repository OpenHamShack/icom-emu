#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Execute the codec extractor on synthetic VISA programs, without Icom data."""

import unittest

from sharc_codec_probe import (Instruction, constant_stores, decode, find_sequence,
                               function, probe, startup_lists)
from sharc_dai_probe import Image, MASK
from test_sharc_dai_probe import immediate, memory, program


def move(dst, src, condition=31):
    return (7 << 44 | (src >> 2) << 38 | (src & 3) << 31
            | dst << 23 | condition << 33 | 63 << 16), 2


def branch(target, condition=31, relative=False):
    return ((7 if relative else 6) << 40 | condition << 33 | target & 0xffffff), 3


def call(target):
    # Compiler CJUMP plus two delay-slot instructions saving the return state.
    return [(0x18 << 40 | target, 3),
            ((9 << 12 | 7 << 9 | 7 << 6 | 1 << 5 | 0x10 | 2) << 32, 1),
            (9 << 44 | 7 << 41 | 7 << 38 | 123, 3)]


def returning():
    return [(2 << 45 | 6 << 41 | 7 << 38 | 0x1c << 23 | 63 << 16, 2),
            (8 << 40 | 31 << 33 | 4 << 30 | 6 << 27 | 1 << 26 | 63 << 16, 2),
            (0x1901 << 32, 1), (1 << 32, 1)]


def synthetic_image(base=0, dual=False):
    """Two independently routed positions, with optional alternative branches."""
    short = {}

    def place(address, words):
        code, end = program(*words)
        short.update({base + address + pc: value for pc, value in code.items()})
        return base + address + end

    place(0x100, [immediate(r, v, True) for r, v in
                  [(0x2e, 1), (0x26, 1), (0x2d, 0), (0x25, 0)]])
    place(0x300, [memory(2, 0x30024), immediate(1, 20, True)] + returning())
    writer = base + 0x800
    place(0x800, [(0x16 << 40 | 7 << 32 | (-4 & MASK), 3),
                  ((9 << 12 | 6 << 9 | 1 << 8 | 2 << 2) << 32 | 8 << 23, 2),
                  ((9 << 12 | 6 << 9 | 1 << 8 | 2 << 2) << 32 | 4 << 23, 2),
                  (1 << 32, 1), memory(4, 0x4480, True), immediate(0x14, 0x50, True),
                  memory(0x14, 0x4424, True)] + returning())
    for bus in (0x1200, 0x1300):
        place(bus, [immediate(1, 0xff, True), memory(2, 0x1c01),
                    (0xcc21 << 32, 1), memory(2, 0x1c01, True)] + returning())
    for start, bus, reg, value in [(0x1400, 0x1200, 0x13, 0x55),
                                   (0x1600, 0x1300, 0x22, 0x33)]:
        words = [(0x14 << 40 | 5 << 32 | 1 << 22, 3)] + call(base + bus)
        if dual:
            choice = len(words)
            words += [branch(0), immediate(0x14, 0x12, True), memory(0x14, 0x441c, True)]
        words += [immediate(4, reg, True), immediate(8, value, True)] + call(writer)
        if dual:
            skip = len(words)
            words += [branch(0)]
            ti = base + start + sum(size for _, size in words)
            words += [immediate(0x14, 0x18, True), memory(0x14, 0x441c, True),
                      move(4, 0x26), move(8, 0x25)] + call(writer)
            end = base + start + sum(size for _, size in words)
            words[choice] = branch(ti, condition=0)
            words[skip] = branch(end)
        place(start, words + returning())
    words = [immediate(0x14, 0x94, True), memory(0x14, 0x4404, True),
             immediate(0x24, 0x6464, True), memory(0x24, 0x4400, True)]
    if not dual:
        words += [immediate(0x14, 0x12, True), memory(0x14, 0x441c, True)]
    words += [immediate(0x14, 0x10, True), memory(0x14, 0x4428, True)]
    place(0x1000, words + call(base + 0x1600) + call(base + 0x1400) + returning())
    return Image(short=short)


class DecoderTests(unittest.TestCase):
    def test_signed_immediate_and_short_compute_at_end_of_block(self):
        code, _ = program(immediate(8, 0xfffa, True), (0xcc28 << 32, 1))
        self.assertEqual(decode(code, 0), Instruction(0, 2, "immediate", (8, 0xfffffffa)))
        self.assertEqual(decode(code, 2), Instruction(2, 1, "short_compute", (0xc28,)))
        with self.assertRaisesRegex(ValueError, "missing instruction word"):
            decode({0: 0xf80}, 0)

    def test_universal_register_move_and_condition(self):
        code, _ = program(move(4, 0x25), move(8, 0x26, condition=24))
        self.assertEqual(decode(code, 0), Instruction(0, 2, "move", (4, 0x25)))
        self.assertEqual(decode(code, 2), Instruction(2, 2, "move", (8, 0x26), 24))

    def test_relative_branch_sign_and_sysctl_bit_test_forms(self):
        compute = 1 << 40 | 1 << 39 | 0x2cc00c << 16
        code, _ = program(branch(-5, condition=0, relative=True), (compute, 2),
                          (0x14 << 40 | 1 << 37 | 5 << 32 | 1 << 24, 3))
        self.assertEqual(decode(code, 0), Instruction(0, 3, "branch", (-5, False), 0))
        self.assertEqual(decode(code, 3).args, (0x2cc00c,))
        self.assertEqual(decode(code, 5).args, (0x75, 1, 1 << 24))
        shift = 2 << 40 | 31 << 33 | 0x30 << 16 | 11 << 8 | 2 << 4 | 3
        code, _ = program((shift, 3))
        self.assertEqual(decode(code, 0).args, (0x30, 2, 3, 11))

    def test_return_delay_slots_and_gaps_are_checked(self):
        code, _ = program(*returning())
        self.assertEqual([i.kind for i in function(code, 0)],
                         ["indexed_move", "indirect", "rframe", "nop"])
        del code[4]
        with self.assertRaisesRegex(ValueError, "missing instruction word"):
            function(code, 0)
        code, _ = program((1 << 32, 1))
        with self.assertRaisesRegex(ValueError, "no return"):
            function(code, 0, limit=1)

    def test_unknown_and_parallel_operations_are_rejected(self):
        for word in (0, 7 << 44, 4 << 42 | 1 << 41):
            code, _ = program((word, 3))
            with self.assertRaisesRegex(ValueError, "unsupported"):
                decode(code, 0)


class ExtractorTests(unittest.TestCase):
    def test_complete_legacy_and_dual_startups_survive_relocation(self):
        for dual in (False, True):
            for base in (0, 0x120000):
                with self.subTest(dual=dual, base=base):
                    facts = probe(synthetic_image(base, dual))
                    self.assertEqual(facts["writer"], base + 0x800)
                    self.assertEqual(facts["abi_constants"], base + 0x100)
                    for position, pair, bus in [("IC251", (0x13, 0x55), 0x1200),
                                                ("IC301", (0x22, 0x33), 0x1300)]:
                        result = facts["positions"][position]
                        self.assertEqual(result["bus"], base + bus)
                        lists = result["lists"]
                        self.assertEqual([g["address"] for g in lists],
                                         [0x12, 0x18] if dual else [0x12])
                        self.assertEqual([(r["register"], r["value"]) for r in lists[0]["writes"]],
                                         [pair])
                        if dual:
                            self.assertEqual([(r["register"], r["value"]) for r in lists[1]["writes"]],
                                             [(1, 0)])
                        self.assertEqual(result["final_routes"][0x1c01],
                                         dict(mask=0xffffff00, value=0))

    def test_call_clobbers_do_not_fabricate_writer_arguments(self):
        code, _ = program(immediate(4, 2, True), immediate(8, 3, True),
                          *call(500), immediate(4, 4, True), *call(500))
        instructions = []
        pc = 0
        while pc < max(code) + 1:
            ins = decode(code, pc)
            instructions.append(ins)
            pc += ins.size
        with self.assertRaisesRegex(ValueError, "unknown codec arguments"):
            startup_lists(instructions, 500, {}, default_address=0x12)

    def test_conditional_move_and_call_invalidate_constant_store(self):
        instructions = [Instruction(0, 2, "immediate", (8, 4)),
                        Instruction(2, 2, "move", (8, 8)),
                        Instruction(4, 3, "store", (8, 0x441c)),
                        Instruction(7, 2, "move", (8, 4), condition=0),
                        Instruction(9, 3, "store", (8, 0x441c)),
                        Instruction(12, 2, "immediate", (8, 5)),
                        Instruction(14, 3, "cjump", (600,)),
                        Instruction(17, 3, "store", (8, 0x441c))]
        self.assertEqual(constant_stores(instructions, {}),
                         [dict(pc=4, address=0x441c, value=4)])

    def test_ambiguous_and_absent_anchor_fail(self):
        image = synthetic_image()
        image.short.update({pc + 0x20000: value for pc, value in list(image.short.items())})
        with self.assertRaisesRegex(ValueError, "ABI constants, found 2"):
            probe(image)
        self.assertEqual(find_sequence({}, [("load", (2, 0x30024))]), [])


if __name__ == "__main__":
    unittest.main()
