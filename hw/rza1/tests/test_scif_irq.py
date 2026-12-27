#!/usr/bin/env python3
"""Firmware-free SCIF interrupt-level regression on icom-ic7300.

Run with host Python 3 after qemu/setup.sh. The CPU never executes: qtest
drives MMIO, advances the virtual byte timers, and observes the actual SCIF
IRQ outputs. SCIF0's existing single-wire echo supplies received bytes.
No Icom firmware, host sockets or external serial connection is needed.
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
SCIF = 0xE8007000
SCR, FTDR, FSR, FRDR, FCR, FDR = (SCIF + n for n in (8, 12, 16, 20, 24, 28))
SIF_SMR, SIF_BRR = SCIF, SCIF + 4
RE, RIE, TIE = 0x10, 0x40, 0x80
DR, RDF, TDFE, TEND = 1, 2, 0x20, 0x40
TXI, RXI = 0, 1
BYTE_NS = 1_280_000  # reset BRR=255, SMR.CKS=0, 64 MHz P1φ, 8N1


class ScifQtest:
    channel = 0

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        tmp = Path(self.tmp.name)
        rom = tmp / "placeholder.bin"
        rom.write_bytes(bytes(4))
        self.log = (tmp / "stderr").open("w+")
        self.addCleanup(self.log.close)
        self.proc = subprocess.Popen(
            [str(QEMU), "-M", "icom-ic7300", "-kernel", str(rom),
             "-display", "none", "-serial", "none", "-monitor", "none",
             "-accel", "qtest", "-qtest", "stdio", "-qtest-log", "/dev/null"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self.log,
            bufsize=0)
        self.addCleanup(self.stop)
        self.levels = [False, False]
        self.events = []
        self.qt(f"irq_intercept_out /machine/soc/scif[{self.channel}] sysbus-irq")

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
            if reply.startswith("IRQ "):
                _, direction, number = reply.split()
                number = int(number)
                self.levels[number] = direction == "raise"
                self.events.append((number, self.levels[number]))
            elif reply.startswith("OK"):
                return reply.split()[1:]
            else:
                self.log.flush()
                self.log.seek(0)
                self.fail(f"{command}: {reply!r}\n{self.log.read()}")
        self.fail(f"qtest timed out: {command}")

    def write(self, register, value):
        register += self.channel * 0x800
        self.qt(f"writew {register:#x} {value:#x}")

    def read(self, register):
        register += self.channel * 0x800
        return int(self.qt(f"readw {register:#x}")[0], 0)

    def step(self):
        self.qt(f"clock_step {BYTE_NS}")

    def assert_irq(self, irq, level):
        # A round trip also drains notifications emitted after a prior OK.
        self.read(SCR)
        self.assertEqual(self.levels[irq], level,
                         f"{'TXI' if irq == TXI else 'RXI'} level")

    def waiting_byte(self, byte=0x5A):
        self.write(SCR, RE)
        self.write(FTDR, byte)
        self.step()
        self.assertEqual(self.read(FSR) & (DR | RDF), DR | RDF)
        self.assertEqual(self.read(FDR), 1)
        self.assert_irq(RXI, False)


class ScifIRQTest(ScifQtest, unittest.TestCase):
    def test_rie_masks_and_unmasks_waiting_byte(self):
        self.waiting_byte()
        for _ in range(2):
            self.write(SCR, RE | RIE)
            self.assert_irq(RXI, True)
            # An unchanged enable must keep the level, without a false edge.
            self.events.clear()
            self.write(SCR, RE | RIE)
            self.assert_irq(RXI, True)
            self.assertNotIn((RXI, False), self.events)
            self.write(SCR, RE)
            self.assert_irq(RXI, False)
            self.assertEqual(self.read(FSR) & (DR | RDF), DR | RDF)
            self.assertEqual(self.read(FDR), 1)
        self.write(SCR, RE | RIE)
        self.assertEqual(self.read(FRDR), 0x5A)
        self.assert_irq(RXI, False)
        self.assertEqual(self.read(FSR) & (DR | RDF), 0)
        self.assertEqual(self.read(FDR), 0)

    def test_receive_with_rie_already_enabled(self):
        self.write(SCR, RE | RIE)
        self.write(FTDR, 0xA5)
        self.assert_irq(RXI, False)
        self.step()
        self.assert_irq(RXI, True)
        # Status writes remain bookkeeping in this single-byte model;
        # only consuming FRDR removes the waiting byte.
        self.write(FSR, 0)
        self.write(FCR, 0)
        self.assert_irq(RXI, True)
        self.assertEqual(self.read(FRDR), 0xA5)
        self.assert_irq(RXI, False)

    def test_tie_masks_and_unmasks_ready_transmitter(self):
        self.assertEqual(self.read(FSR) & (TDFE | TEND), TDFE | TEND)
        for _ in range(2):
            self.write(SCR, TIE)
            self.assert_irq(TXI, True)
            self.write(SCR, TIE)
            self.assert_irq(TXI, True)
            self.write(SCR, 0)
            self.assert_irq(TXI, False)

    def test_tie_cannot_raise_while_transmitting(self):
        self.write(FTDR, 0x11)
        self.assertEqual(self.read(FSR) & (TDFE | TEND), 0)
        self.write(SCR, TIE)
        self.assert_irq(TXI, False)
        self.write(FSR, 0)
        self.write(FCR, 0)
        self.assert_irq(TXI, False)
        self.step()
        self.assert_irq(TXI, True)
        self.assertEqual(self.read(FSR) & (TDFE | TEND), TDFE | TEND)
        self.write(FTDR, 0x22)
        self.assert_irq(TXI, False)
        self.write(SCR, 0)
        self.step()
        self.assert_irq(TXI, False)

    def test_rx_and_tx_levels_are_independent(self):
        self.waiting_byte()
        self.write(SCR, RE | RIE | TIE)
        self.assert_irq(RXI, True)
        self.assert_irq(TXI, True)
        self.write(SCR, RE | TIE)
        self.assert_irq(RXI, False)
        self.assert_irq(TXI, True)
        self.write(SCR, RE | RIE)
        self.assert_irq(RXI, True)
        self.assert_irq(TXI, False)
        self.write(FTDR, 0x33)
        self.assert_irq(RXI, True)
        self.assert_irq(TXI, False)
        self.assertEqual(self.read(FRDR), 0x5A)
        self.assert_irq(RXI, False)


class PeerIRQTest(ScifQtest, unittest.TestCase):
    channel = 3

    def test_legacy_peer_delivery_ignores_rie(self):
        # The existing front-panel peer answers identify with a terminator
        # in FRDR, without firmware. Preserve its existing RIE bypass;
        # the real chardev/echo path tested above always obeys RIE.
        for byte in (0xFE, 0xF0, 0xFD):
            self.write(FTDR, byte)
        self.step()
        self.assertEqual(self.read(FDR), 1)
        self.assert_irq(RXI, True)
        self.write(FSR, 0)
        self.assert_irq(RXI, True)
        self.write(SCR, 0)
        self.assert_irq(RXI, True)
        self.assertEqual(self.read(FDR), 1)
        self.write(SCR, RIE)
        self.assert_irq(RXI, True)
        self.write(SCR, 0)
        self.assert_irq(RXI, True)
        self.write(SCR, RIE)
        self.assertEqual(self.read(FRDR), 0xFD)
        self.assert_irq(RXI, False)


class ScifByteTimeTest(ScifQtest, unittest.TestCase):
    """The byte time the baud-rate generator gives, against two firmware settings that only
    fit P1φ = 64 MHz (scif.c, scif_byte_time_ns)."""

    def tend_at(self, smr, brr, ns):
        self.write(SIF_SMR, smr)
        self.qt(f"writeb {SIF_BRR + self.channel * 0x800:#x} {brr:#x}")
        self.write(FTDR, 0x55)
        self.assertEqual(self.read(FSR) & TEND, 0)
        self.qt(f"clock_step {ns - 200}")
        self.assertEqual(self.read(FSR) & TEND, 0, "TEND before the byte time")
        self.qt("clock_step 400")
        self.assertEqual(self.read(FSR) & TEND, TEND, "TEND after the byte time")

    def test_async_38400_brr_0x33(self):
        # IC-9700 front panel: 38400 baud (38 461 exactly), CKS 0, BRR 0x33: 26 us a bit, 10 bits
        self.tend_at(0x00, 0x33, 260_000)

    def test_clock_sync_2mbit_brr_7(self):
        # IC-9700 sub-CPU link: clock synchronous, SCSMR 0x80, BRR 7; 8 bits at 2 Mbit/s
        self.tend_at(0x80, 0x07, 4_000)


if __name__ == "__main__":
    unittest.main()
