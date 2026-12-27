#!/usr/bin/env python3
"""IC-7300 DSP link, raw answer mode (-machine dsp-raw=on; dsp.c "Raw answer mode").

The CPU never executes. qtest plays a guest that drives SCIF5 itself, the way v1.42's driver
does: a command is a DCSR (P8_13) frame-sync pulse and four bytes into FTDR; an answer is a
DCSX (P8_12) pulse and then RE alone, reading whatever reaches FRDR and timing each byte on
the virtual clock. Run with the repo venv after qemu/setup.sh; QEMU overrides the binary.
SPDX-License-Identifier: GPL-2.0-or-later
"""

import re
import unittest

from rza1_qtest import Rza1Qtest


SCIF5 = 0xE8007000 + 5 * 0x800
SMR, BRR, SCR, FTDR, FSR, FRDR = (SCIF5 + n for n in (0, 4, 8, 12, 16, 20))
TE, RE = 0x20, 0x10
DR, TDFE = 1, 0x20
PSR8, PM8 = 0xFCFE3100 + 8 * 4, 0xFCFE3300 + 8 * 4
DCSX, DCSR = 1 << 12, 1 << 13
BYTE_NS = 4_000             # SMR 0x80 (synchronous), BRR 7: 500 ns a bit, 8 bits (scif.c)
POLL_NS = 500

# v1.42's version string and SCIF5 job-struct literal (fw_profile.c). Planting them makes
# fw_profile recognise "1.42" in an otherwise empty RAM, so the stock shortcut has a struct
# to write into and raw mode's not writing it is a real difference.
VERSION_ADDR = 0x20069674
STRUCT_PTR, STRUCT = 0x200B1C84, 0x20200000


def rbit32(v):
    return int(f"{v:032b}"[::-1], 2)


def wire(word):
    # what the CPU's rbit undoes: rbit32(word), low byte first (dsp.c "Raw answer mode")
    raw = rbit32(word)
    return [(raw >> (8 * i)) & 0xFF for i in range(4)]


def word(got):
    return rbit32(sum(b << (8 * i) for i, (b, _) in enumerate(got)))


class DspQtest(Rza1Qtest):
    raw = True

    def qemu_args(self):
        return ["-machine", f"dsp-raw={'on' if self.raw else 'off'}"]

    def setUp(self):
        super().setUp()
        self.now = 0
        for i, b in enumerate(b"IC-7300 Ver\0" b"1.42"):
            self.write(VERSION_ADDR + i, b, 1)
        self.write(STRUCT_PTR, STRUCT)
        for off in range(0, 0x20, 4):
            self.write(STRUCT + off, 0xAAAAAAAA)
        self.write(SMR, 0x80, 2)
        self.write(BRR, 7, 1)
        self.write(SCR, 0, 2)
        # P8_12 and P8_13 as outputs, low, as the driver's init leaves them
        self.write(PSR8, (DCSX | DCSR) << 16)
        self.write(PM8, 0xFFFF & ~(DCSX | DCSR))

    def step(self, ns):
        self.now = int(self.qt(f"clock_step {ns}")[0])

    def pulse(self, pin):
        self.write(PSR8, pin << 16 | pin)
        self.write(PSR8, pin << 16)

    def command(self, w):
        # scif5_bitrev_transmit_word: TE on, RE off, DCSR, four bytes
        self.write(SCR, TE, 2)
        self.pulse(DCSR)
        for b in wire(w):
            self.write(FTDR, b, 1)
            while not self.read(FSR, 2) & TDFE:
                self.step(POLL_NS)
        self.write(SCR, 0, 2)

    def receive(self, n=4, until_ns=200_000):
        """Up to n bytes from FRDR, each read as soon as it is there, with its time."""
        got = []
        deadline = self.now + until_ns
        while self.now < deadline and len(got) < n:
            self.step(POLL_NS)
            if self.read(FSR, 2) & DR:
                got.append((self.read(FRDR, 1), self.now))
        return got

    def answer(self):
        # scif5_arm_retry_timer: TE off, DCSX, then RE alone until four bytes are in
        self.pulse(DCSX)
        start = self.now
        self.write(SCR, RE, 2)
        got = self.receive()
        self.write(SCR, 0, 2)
        return start, got

    def assert_paced(self, start, got):
        times = [start] + [t for _, t in got]
        for a, b in zip(times, times[1:]):
            self.assertGreaterEqual(b - a, BYTE_NS)
            self.assertLess(b - a, BYTE_NS + POLL_NS + 1)

    def assert_struct_untouched(self):
        for off in range(0, 0x20, 4):
            self.assertEqual(self.read(STRUCT + off), 0xAAAAAAAA, f"struct +{off:#x}")

    def mode(self):
        # by pattern, not json.loads: dsp-state prints tbw=00 as a bare 00, which isn't JSON
        state = self.qmp("qom-get", path="/machine/dsp", property="dsp-state")
        return re.search(r'"mode": "([^"]*)"', state).group(1)


class RawModeTest(DspQtest, unittest.TestCase):
    def test_identity_answer_is_four_paced_bytes_after_two_frames(self):
        self.command(0xE0000000)
        answers = []
        for _ in range(4):
            start, got = self.answer()
            self.assertEqual(len(got), 4)
            self.assert_paced(start, got)
            answers.append(word(got))
        # applied two answering frames after it arrived (fake_dsp.c), then "311" in C6, once
        self.assertNotEqual(answers[0] >> 28, 0xF)
        self.assertNotEqual(answers[1] >> 28, 0xF)
        self.assertEqual(answers[2], 0xF0333131)
        self.assertNotEqual(answers[3] >> 28, 0xF)
        self.assert_struct_untouched()
        self.assertEqual(self.qmp("qom-get", path="/machine/dsp", property="raw-answers"), 4)

    def test_commands_still_reach_the_model(self):
        self.assertEqual(self.mode(), "USB")
        self.command(0x22040000)        # 0x22: mode, byte 2 = 4, RTTY
        self.answer()
        self.answer()
        self.assertEqual(self.mode(), "RTTY")
        self.assert_struct_untouched()

    def test_dcsr_puts_a_broken_command_back_in_step(self):
        # two stray bytes, then a proper frame: without the resync the word would be skewed
        self.write(SCR, TE, 2)
        for b in (0x12, 0x34):
            self.write(FTDR, b, 1)
            self.step(2 * BYTE_NS)
        self.command(0x22050000)        # RTTY-R
        for _ in range(3):
            self.answer()
        self.assertEqual(self.mode(), "RTTY-R")

    def test_an_answer_needs_its_frame_sync(self):
        # RE alone clocks nothing out of the DSP; the DCSX pulse is what opens a frame
        self.write(SCR, RE, 2)
        self.assertEqual(self.receive(until_ns=100 * BYTE_NS), [])
        self.pulse(DCSX)
        self.assertEqual(len(self.receive()), 4)
        self.assert_struct_untouched()

    def test_bytes_wait_for_re_and_for_frdr_to_be_read(self):
        self.pulse(DCSX)
        # RE off: no clock, nothing shifts in
        self.step(20 * BYTE_NS)
        self.assertFalse(self.read(FSR, 2) & DR)
        self.write(SCR, RE, 2)
        first = None
        while first is None:
            self.step(POLL_NS)
            if self.read(FSR, 2) & DR:
                first = self.now
        # leave FRDR unread for ten byte times: the rest must be held back, not overwrite it
        self.step(10 * BYTE_NS)
        got = [(self.read(FRDR, 1), self.now)] + self.receive(3)
        self.assertEqual(len(got), 4)
        self.assertLessEqual(got[1][1] - got[0][1], BYTE_NS + POLL_NS)
        # the idle answer is class 1 (C1, notes/dsp-protocol.md): intact, so nothing overwrote
        self.assertEqual(word(got) >> 28, 1)

    def test_new_frame_cuts_an_unsent_answer(self):
        self.pulse(DCSX)
        self.pulse(DCSX)
        self.write(SCR, RE, 2)
        self.assertEqual(len(self.receive()), 4)
        self.assertEqual(self.receive(until_ns=20 * BYTE_NS), [])
        self.assertEqual(self.qmp("qom-get", path="/machine/dsp", property="raw-answers-cut"),
                         1)

    def idle_class(self):
        # several answers: after a qom-set the first may still be a C0 change
        return [word(self.answer()[1]) >> 28 for _ in range(3)][-1]

    def test_adc_overflow_turns_the_idle_answer_into_class_9(self):
        # C1 bit 31 (fake_dsp_set_overflow): what 1.42 files as class 1 and shows as OVF
        self.assertEqual(self.idle_class(), 1)
        self.qmp("qom-set", path="/machine/dsp", property="adc-overflow", value=True)
        self.assertEqual(self.idle_class(), 9)
        self.assertTrue(self.qmp("qom-get", path="/machine/dsp", property="adc-overflow"))
        self.qmp("qom-set", path="/machine/dsp", property="adc-overflow", value=False)
        self.assertEqual(self.idle_class(), 1)

    def test_vox_flags_go_out_as_a_class_0_change(self):
        # C0 byte 0 bits 5/4 (fake_dsp_set_vox): a change to C0 wins the next free frame
        for _ in range(3):
            self.answer()
        self.qmp("qom-set", path="/machine/dsp", property="vox-trip", value=True)
        words = [word(self.answer()[1]) for _ in range(3)]
        c0 = [w for w in words if w >> 28 == 0]
        self.assertTrue(c0, [f"{w:08x}" for w in words])
        self.assertEqual(c0[-1] & 0x30, 0x20)
        self.qmp("qom-set", path="/machine/dsp", property="anti-vox-trip", value=True)
        self.qmp("qom-set", path="/machine/dsp", property="vox-trip", value=False)
        c0 = [w for w in (word(self.answer()[1]) for _ in range(3)) if w >> 28 == 0]
        self.assertEqual(c0[-1] & 0x30, 0x10)


class StockModeTest(DspQtest, unittest.TestCase):
    """The control: with dsp-raw off the same sequence gets stock's shortcut, three bytes
    written into the job struct and one in FRDR, as the boot is pinned to."""
    raw = False

    def test_answer_is_ram_plus_one_byte(self):
        self.command(0xE0000000)
        start, got = self.answer()
        self.assertEqual(len(got), 1)
        self.assertEqual(self.read(STRUCT + 0xC, 1), 3)
        self.assertNotEqual(self.read(STRUCT + 0x10), 0xAAAAAAAA)


if __name__ == "__main__":
    unittest.main()
