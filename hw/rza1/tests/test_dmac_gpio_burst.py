#!/usr/bin/env python3
"""A long DMA burst into a GPIO port reaches the board part edge for edge.

The IC-7300 streams its port-2 serial bus (band filters and the 12-channel DAC, sr595.c) as
one PSR2 word per half clock by DMA, and a full DAC load is 12 x (24 + 2) = 312 words in one
transfer. a separate clean-room project's own rza1 model (Dec 2026) lost the leading edges of any burst over 64
words: its pin changes went through a fixed 64-entry ring that the board drained only after
the whole transfer. Here gpio.c signals each changed pin synchronously from the write and the
DMAC calls the register once per unit, so there is no ring to overflow; this test holds that
true by loading all twelve DAC channels with distinct codes in a single burst and reading
every one back from the shift-register model.

SPDX-License-Identifier: GPL-2.0-or-later
"""

import unittest

from rza1_qtest import Rza1Qtest


DMAC = 0xE8200000
PSR2, PM2 = 0xFCFE3108, 0xFCFE3308
SRC = 0x20010000
MDAT, MCK, DSTB = 1 << 0, 1 << 1, 1 << 4
ENABLE = 0x00BF << 16          # PSR write enables: P2_0..P2_5 and P2_7 (sr595.c's inputs)
DAD, DDS_32, SDS_32 = 1 << 21, 2 << 16, 2 << 12
NAMES = ["HFID1V", "HFID2V", "DIDV", "IREFV", "POCV", "ICCV", "FANV", "BANV", "REFV",
         "DRIV", "CP122", "CP121"]


def dac_frame(channel, code):
    # R2A20169SA frame, D11 first; D11 is the channel code's least significant bit (sr595.c).
    bits = ((channel & 1) << 11 | (channel & 2) << 9 | (channel & 4) << 7
            | (channel & 8) << 5 | code)
    words = []
    for i in range(11, -1, -1):
        d = MDAT if bits >> i & 1 else 0
        words += [ENABLE | d, ENABLE | d | MCK]
    return words + [ENABLE | DSTB, ENABLE]


class DmacGpioBurstTest(Rza1Qtest):
    def test_312_word_burst_loads_every_dac_channel(self):
        codes = {ch: 0x10 + ch * 0x11 for ch in range(1, 13)}
        words = [ENABLE] + [w for ch in range(1, 13) for w in dac_frame(ch, codes[ch])]
        self.assertGreater(len(words), 64)
        for i, w in enumerate(words):
            self.write(SRC + 4 * i, w)
        self.write(PM2, 0xFF40, 2)      # P2_0..P2_5 and P2_7 outputs
        base = DMAC                     # channel 0, auto-request
        self.write(base, SRC)
        self.write(base + 4, PSR2)
        self.write(base + 8, 4 * len(words))
        self.write(base + 0x2C, DAD | DDS_32 | SDS_32)
        self.write(base + 0x28, 1)
        self.step(1_000_000)
        self.assertTrue(self.read(base + 0x24) & 0x40, "transfer did not complete")
        dac = self.qmp("qom-get", path="/machine/sr595", property="dac")
        want = " ".join(f"{NAMES[ch - 1]}={codes[ch]}" for ch in range(1, 13))
        self.assertEqual(dac, want)


if __name__ == "__main__":
    unittest.main()
