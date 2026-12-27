#!/usr/bin/env python3
"""Firmware-free register-set continuation tests (manual §§9.4.9, 9.6.2).

SPDX-License-Identifier: GPL-2.0-or-later
"""

import unittest

from rza1_qtest import Rza1Qtest


DMAC = 0xE8200000
SRC, DST = 0x20010000, 0x20011000
REN, RSW, RSEL, DEM = 1 << 30, 1 << 29, 1 << 28, 1 << 24
EN, END, TC, SR = 1, 0x20, 0x40, 0x80


class DmacTest(Rza1Qtest):
    def configure(self, channel, cfg, stream=False):
        self.base = DMAC + (0x400 if channel >= 8 else 0) + (channel & 7) * 0x40
        self.delay = 750_000 if stream else (100_000 if channel == 0 else 16_000)
        self.write(SRC, 0x12345678)
        self.write(SRC + 4, 0x89ABCDEF)
        for register_set in (0, 1):
            base = self.base + register_set * 12
            self.write(base, SRC + register_set * 4)
            self.write(base + 4, 0xE820B018 if stream else DST + register_set * 4)
            self.write(base + 8, 4)
        self.write(self.base + 0x2C, cfg)
        self.write(self.base + 0x28, 1)

    def cfg(self):
        return self.read(self.base + 0x2C)

    def status(self):
        return self.read(self.base + 0x24)

    def test_ren_grants_one_continuation_then_channel_stops(self):
        for channel in (0, 1, 8, 15):
            with self.subTest(channel=channel):
                self.write(DST, 0)
                self.write(DST + 4, 0)
                self.configure(channel, REN | RSW)
                self.step(self.delay)
                self.assertEqual(self.cfg() & (REN | RSEL), RSEL)
                self.assertEqual(self.status() & (EN | TC | SR), EN | TC | SR)
                self.assertEqual(self.read(DST), 0x12345678)
                self.assertEqual(self.read(DST + 4), 0)
                self.write(self.base + 0x28, 0x20)
                self.step(self.delay)
                self.assertEqual(self.status() & (EN | END | TC), END | TC)
                self.assertEqual(self.read(DST + 4), 0x89ABCDEF)
                # Re-arming REN alone must not revive the disabled channel.
                self.write(SRC, 0xA5A5A5A5)
                self.write(self.base + 0x2C, self.cfg() | REN)
                self.step(self.delay * 4)
                self.assertEqual(self.read(DST), 0x12345678)
                self.write(self.base + 0x28, 1)
                self.step(self.delay)
                self.assertEqual(self.read(DST), 0xA5A5A5A5)
                self.write(self.base + 0x28, 2)

    def test_rsel_selects_initial_set_and_rsw_zero_repeats_it(self):
        self.configure(1, REN | RSEL)
        self.step(self.delay)
        self.assertEqual(self.read(DST + 4), 0x89ABCDEF)
        self.assertEqual(self.cfg() & (REN | RSEL), RSEL)
        self.write(SRC + 4, 0xA55AA55A)
        self.step(self.delay)
        self.assertEqual(self.read(DST + 4), 0xA55AA55A)
        self.assertFalse(self.status() & EN)

    def test_stream_rearm_each_half_and_stop_when_rearm_is_missed(self):
        self.configure(2, REN | RSW | (1 << 21) | 0x22000, stream=True)
        for _ in range(4):
            self.step(self.delay)
            self.assertEqual(self.cfg() & REN, 0)
            self.assertTrue(self.status() & EN)
            self.write(self.base + 0x2C, self.cfg() | REN)
            self.write(self.base + 0x28, 0x20)
        self.step(self.delay)
        self.assertEqual(self.cfg() & REN, 0)
        self.assertTrue(self.status() & EN)
        self.write(self.base + 0x28, 0x20)
        self.step(self.delay)
        self.assertFalse(self.status() & EN)
        self.write(self.base + 0x28, 0x20)
        self.step(10 * self.delay)
        self.assertEqual(self.status() & (EN | TC | END), 0)

    def test_dem_masks_one_completion_and_self_clears(self):
        self.configure(3, REN | RSW | DEM)
        self.step(self.delay)
        self.assertEqual(self.cfg() & (REN | DEM), 0)
        self.assertEqual(self.status() & (EN | END | TC), EN | TC)
        self.step(self.delay)
        self.assertEqual(self.status() & (EN | END | TC), END | TC)


if __name__ == "__main__":
    unittest.main()
