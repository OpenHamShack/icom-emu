#!/usr/bin/env python3
"""IC-7300 speaker socket (-machine audio-chardev; dsp.c "The speaker"): a listener that
stops reading must cost the emulator nothing, and must get audio again when it reads again.

The CPU never executes. qtest streams SSIF0's receive side by DMA as the firmware does
(dmac.c "Streaming channels": one 0x240-byte block, 36 speaker samples, per 750 us), so the
DSP model makes speaker audio on the virtual clock, and a unix-socket client is the
listener. Run with the repo venv after qemu/setup.sh; QEMU overrides the binary.
SPDX-License-Identifier: GPL-2.0-or-later
"""

import socket
import time
import unittest

from rza1_qtest import Rza1Qtest


DMAC = 0xE8200000
CH = 3                       # the firmware's SSIF0 receive channel
BASE = DMAC + CH * 0x40
SSIFRDR_0 = 0xE820B01C
BUF = (0x20010000, 0x20011000)
REN, RSW, SAD = 1 << 30, 1 << 29, 1 << 20
BLOCK_NS = 750_000
BLOCK_SAMPLES = 36
QUEUE_BYTES = 19200          # dsp.c SPK_QUEUE_BYTES


class SpeakerSocketTest(Rza1Qtest, unittest.TestCase):
    def qemu_args(self):
        return ["-chardev", f"socket,id=audio,path={self.directory}/a.sock,"
                            "server=on,wait=off",
                "-machine", "audio-chardev=audio"]

    def setUp(self):
        super().setUp()
        self.listener = socket.socket(socket.AF_UNIX)
        self.addCleanup(self.listener.close)
        self.listener.connect(str(self.directory / "a.sock"))
        self.listener.setblocking(False)
        self.got = 0
        # the accept and CHR_EVENT_OPENED happen in QEMU's main loop: let it turn over
        for _ in range(20):
            self.read(0xFCFEC010, 1)
        for register_set in (0, 1):
            self.write(BASE + register_set * 12, SSIFRDR_0)
            self.write(BASE + register_set * 12 + 4, BUF[register_set])
            self.write(BASE + register_set * 12 + 8, 0x240)
        self.cfg = REN | RSW | SAD | 0x22000
        self.write(BASE + 0x2C, self.cfg)
        self.write(BASE + 0x28, 1)

    def step(self, ns):
        self.now = int(self.qt(f"clock_step {ns}")[0])

    def prop(self, name):
        return self.qmp("qom-get", path="/machine/dsp", property=name)

    def run_blocks(self, n, reading):
        """n DMA blocks of virtual time, re-arming REN as the firmware's pump does; the
        listener reads whatever has arrived after each one if `reading`."""
        for _ in range(n):
            self.write(BASE + 0x2C, self.cfg)
            self.step(BLOCK_NS)
            if reading:
                self.drain()

    def drain(self):
        while True:
            try:
                data = self.listener.recv(65536)
            except BlockingIOError:
                return
            self.assertTrue(data, "QEMU closed the audio socket")
            self.got += len(data)

    def test_listener_that_keeps_up_gets_every_sample(self):
        self.run_blocks(200, reading=True)
        self.drain()
        made = self.prop("audio-samples")
        self.assertGreaterEqual(made, 199 * BLOCK_SAMPLES)
        self.assertEqual(self.prop("audio-dropped"), 0)
        # whatever is short of a 10 ms write unit is still queued in QEMU
        self.assertLessEqual(2 * made - self.got, 960)
        self.assertEqual(self.got % 2, 0)

    def test_paused_listener_costs_nothing_and_resumes(self):
        self.run_blocks(100, reading=True)
        # Stop reading until QEMU has filled the socket and its own queue and is dropping,
        # with a bound so a never-full socket fails rather than hangs.
        t0 = time.monotonic()
        blocks = 0
        while not self.prop("audio-dropped"):
            self.run_blocks(400, reading=False)
            blocks += 400
            self.assertLess(blocks, 40_000, "socket never filled")
        # ... and keep not reading for another second of virtual time. The emulator must not
        # wait for the listener: the clock goes where qtest sends it, and the DSP keeps making
        # samples on it (the DMA stream is not held up either).
        made = self.prop("audio-samples")
        clock = self.now
        self.run_blocks(1333, reading=False)
        self.assertEqual(self.now - clock, 1333 * BLOCK_NS)
        self.assertGreaterEqual(self.prop("audio-samples") - made, 1333 * BLOCK_SAMPLES)
        self.assertLess(time.monotonic() - t0, 120)
        # Read again: the backlog arrives, and then live audio keeps coming.
        self.run_blocks(200, reading=True)
        dropped = self.prop("audio-dropped")
        before = self.got
        self.run_blocks(400, reading=True)
        self.drain()
        self.assertGreater(self.got - before, 300 * BLOCK_SAMPLES * 2,
                           "no audio after the listener came back")
        self.assertEqual(self.prop("audio-dropped"), dropped, "still dropping while read")
        # nothing lost or doubled beyond what was counted as dropped, and still on a sample
        # boundary
        made = self.prop("audio-samples")
        self.assertLessEqual(2 * (made - dropped) - self.got, 960)
        self.assertGreaterEqual(2 * (made - dropped) - self.got, 0)
        self.assertEqual(self.got % 2, 0)


if __name__ == "__main__":
    unittest.main()
