#!/usr/bin/env python3
"""Firmware-free E-DMAC EDRRR.RR regression on icom-ic9700.

The CPU never executes: qtest drives the ETHER MMIO and sets up a receive
descriptor in SDRAM, then checks EDRRR.RR. Covers the three ways RR changes:
a write of 1 sets it, a write of 0 does NOT clear it (set-only — this fails
before the set-only guard), descriptor exhaustion clears it (with EESR.RDE),
and an EDMR SWRT|SWRR reset clears it. No Icom firmware or host network needed.
SPDX-License-Identifier: GPL-2.0-or-later
"""

import os
import select
import subprocess
import tempfile
import time
import unittest
from pathlib import Path


QEMU = Path(os.environ.get("QEMU", Path(__file__).resolve().parents[3]
                           / "qemu/qemu-src/build/qemu-system-arm"))
ETHER = 0xE8203000
EDMR, RDLAR, RDFAR, EESR, EDRRR, ECMR = (ETHER + n for n in
                                         (0x400, 0x030, 0x034, 0x428, 0x410, 0x500))
ECMR_RE = 1 << 6
EDMR_SWR = 0x03
EESR_RDE = 1 << 17
D0_ACT = 1 << 31
RR = 1
DESC = 0x20800000           # a receive descriptor in SDRAM (word 0 = status/RACT)


class EtherEdrrrTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        rom = Path(self.tmp.name) / "placeholder.bin"
        rom.write_bytes(bytes(4))
        self.log = (Path(self.tmp.name) / "stderr").open("w+")
        self.addCleanup(self.log.close)
        self.proc = subprocess.Popen(
            [str(QEMU), "-M", "icom-ic9700", "-kernel", str(rom),
             "-display", "none", "-serial", "none", "-monitor", "none",
             "-accel", "qtest", "-qtest", "stdio", "-qtest-log", "/dev/null"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self.log,
            bufsize=0)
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
        deadline = time.monotonic() + 10
        while select.select([self.proc.stdout], [], [],
                            max(0, deadline - time.monotonic()))[0]:
            reply = self.proc.stdout.readline().decode().strip()
            if reply.startswith("OK"):
                return reply.split()[1:]
            self.log.flush()
            self.log.seek(0)
            self.fail(f"{command}: {reply!r}\n{self.log.read()}")
        self.fail(f"qtest timed out: {command}")

    def wl(self, addr, value):
        self.qt(f"writel {addr:#x} {value:#x}")

    def rl(self, addr):
        return int(self.qt(f"readl {addr:#x}")[0], 0)

    def arm_rx(self, act=True):
        """Point the current receive descriptor at DESC and set its RACT bit, enable RE."""
        self.wl(DESC, D0_ACT if act else 0)
        self.wl(RDLAR, DESC)
        self.wl(RDFAR, DESC)
        self.wl(ECMR, ECMR_RE)

    def test_write1_sets_rr(self):
        self.arm_rx()
        self.wl(EDRRR, RR)
        self.assertEqual(self.rl(EDRRR) & RR, RR, "write of 1 must set RR")

    def test_write0_does_not_clear_rr(self):
        # The set-only guard: this fails on 9fe6d12^ (RR was stored as val & 1 -> 0).
        self.arm_rx()
        self.wl(EDRRR, RR)
        self.assertEqual(self.rl(EDRRR) & RR, RR)
        self.wl(EDRRR, 0)
        self.assertEqual(self.rl(EDRRR) & RR, RR,
                         "a write of 0 to EDRRR must not clear RR")

    def test_descriptor_exhaustion_clears_rr(self):
        # Descriptor not owned by the E-DMAC (RACT clear): RR clears, RDE is set.
        self.arm_rx(act=False)
        self.wl(EDRRR, RR)
        self.assertEqual(self.rl(EDRRR) & RR, 0, "exhaustion must clear RR")
        self.assertEqual(self.rl(EESR) & EESR_RDE, EESR_RDE, "exhaustion must set RDE")

    def test_edmr_swr_clears_rr(self):
        self.arm_rx()
        self.wl(EDRRR, RR)
        self.assertEqual(self.rl(EDRRR) & RR, RR)
        self.wl(EDMR, EDMR_SWR)
        self.assertEqual(self.rl(EDRRR) & RR, 0, "EDMR SWRT|SWRR must clear RR")


if __name__ == "__main__":
    unittest.main()
