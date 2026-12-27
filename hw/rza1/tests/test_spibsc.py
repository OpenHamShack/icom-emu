#!/usr/bin/env python3
"""Firmware-free SPIBSC SSL and flash-register tests (manual §17.4).

SPDX-License-Identifier: GPL-2.0-or-later
"""

import unittest

from rza1_qtest import Rza1Qtest


SPI = 0x3FEFA000
XIP = 0x18000000
CMNCR, DRCR, SMCR, SMCMR, SMENR, SMRDR0, SMWDR0, CMNSR = (
    SPI + off for off in (0, 0x0C, 0x20, 0x24, 0x30, 0x38, 0x40, 0x48))
ICOM_MANUAL = 0x81FFF320  # IO3FV=Hi-Z; the board pull-up holds IO3 high


class SpibscTest(Rza1Qtest):
    def command(self, opcode, *, count=1, keep=False, data=None):
        self.write(SMCMR, opcode << 16)
        self.write(SMENR, 0x4000 | {0: 0, 1: 8, 2: 12, 4: 15}[count])
        if data is not None:
            self.write(SMWDR0, data)
        self.write(SMCR, 1 | (2 if data is not None else 4) | (0x100 if keep else 0))
        return self.read(SMRDR0)

    def test_xip_retains_ssl_until_ssln_and_requires_release_before_manual(self):
        self.assertEqual(self.read(CMNSR), 1)
        self.write(DRCR, 0x301)
        self.assertEqual(self.read(CMNSR), 1)  # no XIP access yet
        self.assertEqual(self.read(XIP), 0x78563412)
        self.assertEqual(self.read(CMNSR), 2)
        self.step(1_000_000)
        self.assertEqual(self.read(CMNSR), 2)
        self.write(CMNCR, ICOM_MANUAL)
        self.assertFalse(self.read(CMNCR) & 0x80000000)
        self.write(DRCR, 0x01000301)
        self.assertEqual(self.read(DRCR), 0x101)  # SSLN and RCF read as zero
        self.assertEqual(self.read(CMNSR), 1)
        # SSLN must leave the next actual read able to open another burst.
        self.assertEqual(self.read(XIP), 0x78563412)
        self.assertEqual(self.read(CMNSR), 2)
        self.write(DRCR, 0x01000101)
        self.write(CMNCR, ICOM_MANUAL)
        self.assertEqual(self.read(CMNSR), 1)
        self.assertNotIn(self.command(0x9F), (0, 0xFF))

    def test_normal_reads_do_not_retain_ssl(self):
        for control in (0, 1, 0x100):
            self.write(DRCR, control)
            self.assertEqual(self.read(XIP), 0x78563412)
            self.assertEqual(self.read(CMNSR), 1)

    def test_manual_requires_md_and_released_io3(self):
        self.command(0x06, count=0)  # WREN in external mode must do nothing
        self.write(CMNCR, ICOM_MANUAL)
        self.assertEqual(self.command(0x05) & 2, 0)
        manufacturer = self.command(0x9F)
        self.assertNotIn(manufacturer, (0, 0xFF))
        self.write(CMNCR, ICOM_MANUAL & ~(3 << 14))
        self.assertEqual(self.command(0x9F), 0xFF)
        self.command(0x06, count=0)
        self.write(CMNCR, ICOM_MANUAL)
        self.assertEqual(self.command(0x05) & 2, 0)
        self.assertEqual(self.command(0x9F), manufacturer)
        # Explicitly driving IO3 high is electrically equivalent to the pull-up.
        self.write(CMNCR, (ICOM_MANUAL & ~(3 << 14)) | (1 << 14))
        self.assertEqual(self.command(0x9F), manufacturer)

    def test_manual_ssl_keep_reports_pin_asserted_but_transfer_complete(self):
        self.write(CMNCR, ICOM_MANUAL)
        self.command(0x9F, keep=True)
        self.assertEqual(self.read(CMNSR), 3)
        self.write(SMENR, 8)  # continuation, no new opcode
        self.write(SMCR, 5)
        self.assertEqual(self.read(CMNSR), 1)
        self.assertEqual(self.read(SMCR) & 1, 0)


class S25FLTest(SpibscTest):
    machine = "icom-ic9700"

    def test_second_controller_tracks_the_boards_separate_xip_rom(self):
        spi1 = SPI + 0x1000
        self.write(spi1 + 0x0C, 0x301)
        self.assertEqual(self.read(spi1 + 0x48), 1)
        self.read(0x1C000000)
        self.assertEqual(self.read(spi1 + 0x48), 2)
        self.write(spi1 + 0x0C, 0x01000301)
        self.assertEqual(self.read(spi1 + 0x48), 1)
        self.read(0x1C000000)
        self.assertEqual(self.read(spi1 + 0x48), 2)

    def test_rdcr_is_cr1_and_wrr_keeps_status_and_configuration_separate(self):
        self.write(CMNCR, ICOM_MANUAL)
        self.assertEqual(self.command(0x35), 2)
        self.command(0x01, count=2, data=0x4200)  # no WEL: ignored
        self.assertEqual(self.command(0x35), 2)
        self.command(0x06, count=0)
        self.command(0x01, count=2, data=0x4220)
        self.assertEqual(self.command(0x35), 0x42)
        self.assertEqual(self.command(0x05), 0x20)


if __name__ == "__main__":
    unittest.main()
