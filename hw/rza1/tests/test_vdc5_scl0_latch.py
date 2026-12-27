#!/usr/bin/env python3
"""Firmware-free check that VDC5's scaler vsync-latch bits self-clear at the frame tick.

The firmware writes SCn_SCL0_UPDATE = 0x2010 (VEN bit 4 + scaler-update bit 13) and busy-waits
for both bits to read back 0 before presenting each frame. The frame tick must clear them, the
same way it clears GRn_UPDATE; without it the LCD freezes on the first frame (OHS wfring job 624).
Drives the frame tick with qtest clock_step, CPU stopped, no Icom firmware.
SPDX-License-Identifier: GPL-2.0-or-later
"""

import os
import select
import subprocess
import tempfile
import unittest
from pathlib import Path

QEMU = Path(os.environ.get("QEMU", Path(__file__).resolve().parents[3]
                           / "qemu/qemu-src/build/qemu-system-arm"))
SC0_SCL0_UPDATE = 0xFCFF7500
SC1_SCL0_UPDATE = 0xFCFF7C00
LATCH = 0x2010                 # VEN (bit 4) | scaler update (bit 13)
FRAME_NS = 1_000_000_000 // 60


class Scl0LatchTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        rom = Path(self.tmp.name) / "rom.bin"
        rom.write_bytes(bytes(4))
        self.log = (Path(self.tmp.name) / "stderr").open("w+")
        self.addCleanup(self.log.close)
        self.proc = subprocess.Popen(
            [str(QEMU), "-M", "icom-ic9700", "-kernel", str(rom), "-display", "none",
             "-serial", "none", "-accel", "qtest", "-qtest", "stdio", "-qtest-log", "/dev/null"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self.log, bufsize=0)
        self.addCleanup(self.stop)

    def stop(self):
        self.proc.terminate()
        try:
            self.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait()
        self.proc.stdin.close()
        self.proc.stdout.close()

    def qt(self, command):
        self.proc.stdin.write((command + "\n").encode())
        if not select.select([self.proc.stdout], [], [], 10)[0]:
            self.fail(f"qtest timed out: {command}")
        reply = self.proc.stdout.readline().decode().strip()
        self.assertTrue(reply.startswith("OK"), f"{command}: {reply!r}")
        return reply.split()[1:]

    def wl(self, addr, value):
        self.qt(f"writel {addr:#x} {value:#x}")

    def rl(self, addr):
        return int(self.qt(f"readl {addr:#x}")[0], 16)

    def test_scl0_update_self_clears(self):
        for reg in (SC0_SCL0_UPDATE, SC1_SCL0_UPDATE):
            self.wl(reg, LATCH)
            self.assertEqual(self.rl(reg) & LATCH, LATCH, "latch bits set before any frame")
        self.qt(f"clock_step {2 * FRAME_NS}")           # let the 60 Hz frame tick fire
        for reg in (SC0_SCL0_UPDATE, SC1_SCL0_UPDATE):
            self.assertEqual(self.rl(reg) & LATCH, 0, f"latch bits must self-clear ({reg:#x})")


if __name__ == "__main__":
    unittest.main()
