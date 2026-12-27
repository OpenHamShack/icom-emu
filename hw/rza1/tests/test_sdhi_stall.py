#!/usr/bin/env python3
"""SDHI stall and delay controls (sdhi.c, "Stalling the card on purpose").

The CPU never executes. qtest plays the SD driver against upstream's sd-card on a small
synthetic image: it brings the card to the transfer state, arms the QOM controls over QMP
and checks that a held command stays held while the virtual clock and another device (OSTM0)
run on, that clearing the stall releases it, that timeout mode reports a response timeout,
and that complete-delay-ms holds a block read's data for that long. Run with the repo venv
after qemu/setup.sh; QEMU overrides the binary.
SPDX-License-Identifier: GPL-2.0-or-later
"""

import unittest

from rza1_qtest import Rza1Qtest


SDHI = 0xE804E000
SD_CMD, SD_ARG0, SD_ARG1 = SDHI + 0x00, SDHI + 0x04, SDHI + 0x06
SD_RSP00, SD_INFO1, SD_INFO2 = SDHI + 0x0C, SDHI + 0x1C, SDHI + 0x1E
SD_BUF0, SOFT_RST = SDHI + 0x30, SDHI + 0xE0
INFO0, INFO2_ACCESS = 1, 4          # SD_INFO1: response end, access end
ERR6, BRE, CBSY = 0x40, 0x100, 0x4000
PATH = "/machine/soc/sdhi"
STBCR5, OSTM0 = 0xFCFE0428, 0xFCFEC000
IMAGE = bytes(range(256)) * 2 + b"\x5a" * (4 * 1024 * 1024 - 512)   # block 0 is 00..ff 00..ff


class SdhiStallTest(Rza1Qtest):
    def qemu_args(self):
        (self.directory / "sd.img").write_bytes(IMAGE)
        return ["-drive", f"if=sd,format=raw,file={self.directory}/sd.img"]

    def setUp(self):
        super().setUp()
        self.write(SOFT_RST, 0x0007, 2)
        self.cmd(0x0000)                            # CMD0
        self.cmd(0x0008, 0x1AA)                     # CMD8
        while True:
            self.cmd(0x0037)                        # CMD55
            if self.cmd(0x0069, 0x40FF8000) >> 31:  # ACMD41 until the card is ready
                break
            self.step(1_000_000)
        self.cmd(0x0002)                            # CMD2
        self.rca = self.cmd(0x0003) >> 16           # CMD3
        self.cmd(0x0007, self.rca << 16)            # CMD7: transfer state
        self.clear()

    def clear(self):
        self.write(SD_INFO1, 0, 2)
        self.write(SD_INFO2, 0, 2)

    def issue(self, sd_cmd, arg=0):
        self.clear()
        self.write(SD_ARG0, arg & 0xFFFF, 2)
        self.write(SD_ARG1, arg >> 16, 2)
        self.write(SD_CMD, sd_cmd, 2)

    def response(self):
        return self.read(SD_RSP00, 2) | self.read(SD_RSP00 + 2, 2) << 16

    def cmd(self, sd_cmd, arg=0):
        self.issue(sd_cmd, arg)
        for _ in range(100):
            self.step(10_000)
            if self.read(SD_INFO1, 2) & INFO0:
                self.assertFalse(self.read(SD_INFO2, 2) & ERR6, f"SD_CMD {sd_cmd:#x} timed out")
                return self.response()
        self.fail(f"SD_CMD {sd_cmd:#x} never answered")

    def prop(self, name, value=None):
        if value is None:
            return self.qmp("qom-get", path=PATH, property=name)
        self.qmp("qom-set", path=PATH, property=name, value=value)

    def clock(self):
        return self.qmp("qom-get", path="/machine", property="vclock-ms")

    def start_ostm(self):
        self.write(STBCR5, 0xFC, 1)
        self.write(OSTM0 + 0x18, 1, 1)
        self.write(OSTM0 + 0x20, 2, 1)          # free-running, counting up
        self.write(OSTM0 + 0x14, 1, 1)

    def send_status(self):
        self.issue(0x000D, self.rca << 16)      # CMD13

    def test_stall_holds_while_the_machine_runs_and_clearing_releases(self):
        self.prop("stall-after-cmds", 3)
        self.cmd(0x000D, self.rca << 16)
        self.cmd(0x000D, self.rca << 16)
        self.send_status()                      # the third: held
        self.start_ostm()
        before, ostm = self.clock(), self.read(OSTM0 + 4)
        self.step(6_000_000_000)                # past OHS's 5 s deadline
        self.assertGreaterEqual(self.clock() - before, 6000)
        self.assertGreater(self.read(OSTM0 + 4), ostm, "OSTM0 stopped during the stall")
        self.assertEqual(self.read(SD_INFO1, 2) & (INFO0 | INFO2_ACCESS), 0)
        self.assertEqual(self.read(SD_INFO2, 2) & (ERR6 | CBSY), CBSY)
        self.assertTrue(self.prop("stalled"))
        # a second command can't be issued over the held one
        self.write(SD_CMD, 0x000D, 2)
        self.assertTrue(self.read(SD_INFO2, 2) & 0x8000, "ILA")
        self.prop("stall-after-cmds", 0)
        self.step(100_000)
        self.assertTrue(self.read(SD_INFO1, 2) & INFO0)
        self.assertFalse(self.prop("stalled"))
        self.assertEqual(self.response() >> 9 & 0xF, 4, "card status: transfer state")
        self.cmd(0x000D, self.rca << 16)        # and the card answers again

    def test_stall_persists_across_commands_until_cleared(self):
        self.prop("stall-after-cmds", 1)
        self.send_status()
        self.step(1_000_000)
        self.assertTrue(self.prop("stalled"))
        self.write(SOFT_RST, 0x0006, 2)         # the driver gives up and resets
        self.write(SOFT_RST, 0x0007, 2)
        self.assertFalse(self.prop("stalled"))
        self.send_status()
        self.step(1_000_000)
        self.assertTrue(self.prop("stalled"), "the card stays silent after a reset")
        self.prop("stall-after-cmds", 0)
        self.step(100_000)
        self.assertTrue(self.read(SD_INFO1, 2) & INFO0)

    def test_timeout_mode_reports_response_timeout(self):
        self.prop("stall-mode", "timeout")
        self.prop("stall-after-cmds", 1)
        self.send_status()
        self.step(100_000)
        self.assertEqual(self.read(SD_INFO1, 2) & (INFO0 | INFO2_ACCESS), INFO0 | INFO2_ACCESS)
        self.assertTrue(self.read(SD_INFO2, 2) & ERR6)
        self.assertFalse(self.prop("stalled"))
        self.send_status()                      # every one after it, too
        self.step(100_000)
        self.assertTrue(self.read(SD_INFO2, 2) & ERR6)
        self.prop("stall-after-cmds", 0)
        self.cmd(0x000D, self.rca << 16)

    def test_complete_delay_holds_the_data(self):
        self.prop("complete-delay-ms", 50)
        self.issue(0x0011, 0)                   # CMD17, block 0
        self.step(100_000)
        self.assertTrue(self.read(SD_INFO1, 2) & INFO0, "the response is on time")
        self.step(49_000_000)
        self.assertFalse(self.read(SD_INFO2, 2) & BRE, "data before 50 ms")
        self.assertFalse(self.read(SD_INFO1, 2) & INFO2_ACCESS)
        self.step(1_000_000)
        self.assertTrue(self.read(SD_INFO2, 2) & BRE, "data after 50 ms")
        data = b"".join(self.read(SD_BUF0, 4).to_bytes(4, "little") for _ in range(128))
        self.assertEqual(data, IMAGE[:512])
        self.assertTrue(self.read(SD_INFO1, 2) & INFO2_ACCESS)
        # off again: the next read is prompt
        self.prop("complete-delay-ms", 0)
        self.issue(0x0011, 0)
        self.step(100_000)
        self.assertTrue(self.read(SD_INFO2, 2) & BRE)


if __name__ == "__main__":
    unittest.main()
