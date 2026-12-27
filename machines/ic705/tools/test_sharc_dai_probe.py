#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Synthetic loader and symbolic-routing cases; no firmware fixtures."""

import struct
import unittest

from sharc_dai_probe import (MASK, REVERSE, fold_writes, load_flash,
                             load_stream, routing_start, routing_writes)


def block(tag, count, address, payload=b""):
    return struct.pack("<III", tag, count, address) + payload


def program(*words):
    result = {}
    pc = 0
    for word, size in words:
        for shift in range(48 - 16, 48 - size * 16 - 1, -16):
            result[pc] = word >> shift & 0xffff
            pc += 1
    return result, pc


def immediate(register, value, short=False):
    if short:
        return (0x0f80 | register) << 32 | (value & 0xffff) << 16, 2
    return (0x0f00 | register) << 32 | (value & MASK), 3


def memory(register, address, store=False):
    return (0x1000 | int(store) << 8 | register) << 32 | address, 3


class LoaderTests(unittest.TestCase):
    def test_odd_short_block_padding_does_not_shift_next_header(self):
        stream = bytes(0x600)
        stream += block(3, 3, 0x120000, struct.pack("<4H", 11, 22, 33, 0))
        stream += block(4, 1, 0xb2000, struct.pack("<I", 0x12345678))
        stream += bytes(4)
        image = load_stream(stream)
        self.assertEqual(image.short, {0x120000: 11, 0x120001: 22, 0x120002: 33})
        self.assertEqual(image.normal[0xb2000], 0x12345678)
        self.assertEqual(image.final_offset, len(stream) - 4)

    def test_odd_wide_padding_is_not_loaded(self):
        stream = bytes(0x600)
        stream += block(5, 1, 0x8c100, (0x123456789abc).to_bytes(6, "little") + bytes(6))
        stream += block(1, 2, 0xb2000)
        stream += block(2, 1, 0x8c101) + bytes(4)
        image = load_stream(stream)
        self.assertEqual(image.wide, {0x8c100: 0x123456789abc, 0x8c101: 0})
        self.assertEqual(image.normal, {0xb2000: 0, 0xb2001: 0})

    def test_shared_flash_slot_and_spi_bit_order(self):
        stream = bytes(0x600) + block(3, 2, 0x120000, struct.pack("<HH", 0x1234, 0xabcd)) + bytes(4)
        flash = bytearray(0x200000)
        flash[0x40008:0x40008 + len(stream)] = stream.translate(REVERSE)
        self.assertEqual(load_flash(flash).short[0x120001], 0xabcd)

    def test_truncated_payload_and_unknown_tag_fail(self):
        with self.assertRaisesRegex(ValueError, "truncated"):
            load_stream(bytes(0x600) + block(3, 3, 0x120000, bytes(6)))
        with self.assertRaisesRegex(ValueError, "unsupported"):
            load_stream(bytes(0x600) + block(7, 1, 0x120000))

    def test_wrong_input_extent_fails(self):
        with self.assertRaisesRegex(ValueError, "decoded"):
            load_flash(bytes(16))

    def test_relocated_program_blocks_keep_gaps_and_overlays(self):
        stream = bytes(0x600)
        stream += block(3, 2, 0x123400, struct.pack("<HH", 1, 2))
        stream += block(3, 1, 0x123410, struct.pack("<HH", 3, 0))
        stream += block(3, 1, 0x123401, struct.pack("<HH", 4, 0))
        stream += bytes(4)
        image = load_stream(stream)
        self.assertEqual(image.short, {0x123400: 1, 0x123401: 4, 0x123410: 3})
        self.assertNotIn(0x123402, image.short)


class RoutingTests(unittest.TestCase):
    def test_auto_location_and_epilogue_follow_relocated_operands(self):
        restore = 2 << 45 | 6 << 41 | 7 << 38 | 3 << 23 | 63 << 16
        words, end = program(
            immediate(0, 0xff03ffff), memory(2, 0x2478),
            (0xcc20 << 32, 1), memory(2, 0x2478, True), (restore, 2))
        for base in (0x123400, 0x12c000):
            relocated = {pc + base: value for pc, value in words.items()}
            self.assertEqual(routing_start(relocated), base)
            row, = routing_writes(relocated)
            self.assertEqual(row, dict(pc=base + end - 5, address=0x2478,
                                       mask=0xfc0000, value=0))
            with self.assertRaisesRegex(ValueError, "unsupported"):
                routing_writes(relocated, base, base + end)

    def test_auto_location_rejects_ambiguous_or_missing_anchor(self):
        with self.assertRaisesRegex(ValueError, "found 0"):
            routing_start({})
        words, _ = program(immediate(0, 0xff03ffff), memory(2, 0x2478))
        words.update({pc + 100: value for pc, value in list(words.items())})
        with self.assertRaisesRegex(ValueError, "found 2"):
            routing_start(words)

    def test_last_one_and_two_word_instructions_need_no_lookahead(self):
        words, end = program(immediate(0, 63, True), immediate(1, 2, True),
                             memory(2, 0x2440), (0xcc20 << 32, 1),
                             memory(2, 0x2440, True), (0xcd21 << 32, 1))
        row, = routing_writes(words, 0, end)
        self.assertEqual(row["mask"], MASK ^ 63)
        words, end = program(immediate(0, 0x8000, True))
        self.assertEqual(routing_writes(words, 0, end), [])

    def test_signed_short_mask_preserves_other_routes(self):
        words, end = program(
            immediate(0, 0xffc0, short=True),
            immediate(1, 10, short=True),
            memory(2, 0x2440),
            (0xcc20 << 32, 1),          # R2 &= R0
            (0xcd21 << 32, 1),          # R2 |= R1
            memory(2, 0x2440, store=True),
        )
        row, = routing_writes(words, 0, end)
        self.assertEqual((row["mask"], row["value"]), (63, 10))
        old = 0xa5a5ffff
        self.assertEqual((old & ~row["mask"]) | row["value"], (old & ~63) | 10)

    def test_bset_and_repeated_writes_fold_without_reset_assumption(self):
        bset = 0x02 << 40 | 31 << 33 | 0x30 << 16 | 12 << 8 | 2 << 4 | 2
        words, end = program(memory(2, 0x2478), (bset, 3), memory(2, 0x2478, True))
        rows = routing_writes(words, 0, end)
        final = fold_writes(rows + [dict(address=0x2478, mask=3, value=1)])
        self.assertEqual(final[0x2478], dict(mask=0x1003, value=0x1001))

    def test_unknown_operation_fails_instead_of_emitting_a_guess(self):
        words, end = program((0xc022 << 32, 1), (0, 3))
        with self.assertRaises((ValueError, KeyError)):
            routing_writes(words, 0, end)

    def test_cross_register_dependency_fails(self):
        words, end = program(memory(2, 0x2440), memory(2, 0x2450, True))
        with self.assertRaisesRegex(ValueError, "another MMR"):
            routing_writes(words, 0, end)


if __name__ == "__main__":
    unittest.main()
