#!/usr/bin/env python3
"""OSTM stop/start and module-clock regression (R01UH0403EJ0700 §§11.2, 55.2.5).

Run: python3 hw/rza1/tests/test_ostm.py (QEMU overrides the binary).
SPDX-License-Identifier: GPL-2.0-or-later
"""

import unittest

from rza1_qtest import Rza1Qtest


STBCR5 = 0xFCFE0428
BASES = (0xFCFEC000, 0xFCFEC400)


class OstmTest(Rza1Qtest):
    gate_channel = 0

    def start(self, base):
        self.write(STBCR5, 0xFC, 1)
        self.write(base + 0x18, 1, 1)
        self.write(base + 0x20, 2, 1)
        self.write(base + 0x14, 1, 1)

    def test_stop_freezes_counter_until_new_start(self):
        for base in BASES:
            with self.subTest(base=hex(base)):
                self.start(base)
                self.step(100_000)
                count = self.read(base + 4)
                self.assertEqual(count, 3200)
                self.write(base + 0x18, 1, 1)
                self.assertEqual(self.read(base + 0x10, 1), 0)
                self.step(200_000)
                self.assertEqual(self.read(base + 4), count)
                # The radio gates the stopped timer after each delay.
                self.write(STBCR5, 0xFF, 1)
                self.step(300_000)
                self.write(STBCR5, 0xFC, 1)
                self.step(100_000)
                self.assertEqual(self.read(base + 4), count)
                self.write(base + 0x14, 1, 1)
                self.assertEqual(self.read(base + 4), 0)
                self.step(100_000)
                self.assertEqual(self.read(base + 4), 3200)

    def test_trigger_zero_is_noop_and_freerun_start_is_ignored_while_enabled(self):
        base = BASES[1]
        self.start(base)
        self.step(100_000)
        self.write(base + 0x18, 0, 1)
        self.write(base + 0x14, 0, 1)
        self.write(base + 0x14, 1, 1)
        self.step(100_000)
        self.assertEqual(self.read(base + 4), 6400)
        self.assertEqual(self.read(base + 0x10, 1), 1)

    def test_module_gate_pauses_each_timer_and_its_interrupt(self):
        for channel in (self.gate_channel,):
            base = BASES[channel]
            with self.subTest(channel=channel):
                self.qt(f"irq_intercept_out /machine/soc/ostm[{channel}] sysbus-irq")
                self.write(base, 6400)
                self.start(base)
                self.step(100_000)
                self.events.clear()
                gate = 1 << (1 - channel)
                self.write(STBCR5, 0xFC | gate, 1)
                self.assertEqual(self.read(STBCR5, 1), 0xFC | gate)
                count = self.read(base + 4)
                self.step(1_000_000)
                self.assertEqual(self.read(base + 4), count)
                self.assertFalse(self.events)
                self.write(STBCR5, 0xFC, 1)
                self.step(100_000)
                self.assertEqual(self.read(base + 4), count + 3200)
                self.assertIn("IRQ raise 0", self.events)
                self.write(base + 0x18, 1, 1)


class Ostm1Test(OstmTest):
    gate_channel = 1


if __name__ == "__main__":
    unittest.main()
