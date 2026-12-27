#!/usr/bin/env python3
"""IC-7300 front panel, raw byte mode (-machine fp-raw=on; frontpanel.c "Raw byte mode").

The CPU never executes. qtest plays a guest that drives SCIF3 itself: it sends the panel
its frames through FTDR, reads what comes back through FSR/FRDR, and times each byte on the
virtual clock. The fpctl socket supplies key, dial and touch input. Run with the repo venv
after qemu/setup.sh; QEMU overrides the binary.
SPDX-License-Identifier: GPL-2.0-or-later
"""

import socket
import unittest

from rza1_qtest import Rza1Qtest


SCIF3 = 0xE8007000 + 3 * 0x800
SMR, BRR, SCR, FTDR, FSR, FRDR = (SCIF3 + n for n in (0, 4, 8, 12, 16, 20))
RE, RIE = 0x10, 0x40
DR, RDF, TDFE = 1, 2, 0x20
BYTE_NS = 260_000           # SMR CKS 0, BRR 0x33: 38 400 baud, 10 bits a byte (scif.c)
POLL_NS = 5_000

# v1.42's SCIF3 driver pointers and version string (fw_profile.c). Planting them makes
# fw_profile recognise "1.42" in an otherwise empty RAM, so the stock shortcut has somewhere
# to write and the raw mode's not writing is a real difference.
VERSION_ADDR = 0x20069674
FRAME_PTR, STATUS_PTR, DESC_PTR = 0x20037584, 0x20037588, 0x2003758C
FRAME_BUF, STATUS_BUF, DESC_BUF = 0x20200000, 0x20200100, 0x20200200


def escape(frame):
    # The rule both directions use, from v1.42 (frontpanel.c "Raw byte mode").
    out = [0xFE]
    for b in frame:
        out += [0xFF, b & 0x0F] if b >= 0xFD else [b]
    return out + [0xFD]


class FrontPanelQtest(Rza1Qtest):
    raw = True

    def qemu_args(self):
        return ["-machine", f"fp-raw={'on' if self.raw else 'off'}",
                "-chardev", f"socket,id=fpctl,path={self.directory}/fp.sock,"
                            "server=on,wait=off"]

    def setUp(self):
        super().setUp()
        self.now = 0
        for i, b in enumerate(b"IC-7300 Ver\0" b"1.42"):
            self.write(VERSION_ADDR + i, b, 1)
        for ptr, buf in ((FRAME_PTR, FRAME_BUF), (STATUS_PTR, STATUS_BUF),
                         (DESC_PTR, DESC_BUF)):
            self.write(ptr, buf)
            self.write(buf, 0xAAAAAAAA)
        self.write(SMR, 0, 2)
        self.write(BRR, 0x33, 1)
        self.write(SCR, RE | RIE, 2)
        self.fpctl = socket.socket(socket.AF_UNIX)
        self.addCleanup(self.fpctl.close)
        self.fpctl.settimeout(10)
        self.fpctl.connect(str(self.directory / "fp.sock"))
        self.fpctl_file = self.fpctl.makefile("rwb")
        self.addCleanup(self.fpctl_file.close)

    def step(self, ns):
        self.now = int(self.qt(f"clock_step {ns}")[0])

    def command(self, line):
        self.fpctl_file.write((line + "\n").encode())
        self.fpctl_file.flush()
        reply = self.fpctl_file.readline().decode().strip()
        self.assertTrue(reply.startswith("ok"), f"{line}: {reply}")

    def send(self, frame):
        # as the guest's own driver would: one byte per TDFE
        for b in escape(frame):
            self.write(FTDR, b, 1)
            while not self.read(FSR, 2) & TDFE:
                self.step(POLL_NS)

    def receive(self, until_ns=20_000_000):
        """Every byte that reaches FRDR, read as soon as it is there, with its time, until
        FD; or None if nothing ends by then."""
        got = []
        deadline = self.now + until_ns
        while self.now < deadline:
            self.step(POLL_NS)
            if self.read(FSR, 2) & DR:
                got.append((self.read(FRDR, 1), self.now))
                if got[-1][0] == 0xFD:
                    return got
        return got or None

    def assert_paced(self, got):
        gaps = [b[1] - a[1] for a, b in zip(got, got[1:])]
        for gap in gaps:
            self.assertGreaterEqual(gap, BYTE_NS)
            self.assertLess(gap, BYTE_NS + POLL_NS + 1)


class RawModeTest(FrontPanelQtest, unittest.TestCase):
    def test_identify_reply_is_three_paced_bytes_and_ram_is_untouched(self):
        self.send([0xF0])
        got = self.receive()
        self.assertEqual([b for b, _ in got], [0xFE, 0xF0, 0xFD])
        self.assert_paced(got)
        # nothing written where stock's driver keeps its frame state
        for buf in (FRAME_BUF, STATUS_BUF, DESC_BUF):
            self.assertEqual(self.read(buf), 0xAAAAAAAA)

    def test_power_on_report_escapes_ff_and_arrives_in_order(self):
        self.send([0xF0])
        self.receive()
        self.send([0x00, 0x00])
        got = self.receive()
        report = [0x00, 0x00] + list(b"100" + b" " * 9) + [0] * 6 + [0xFF] + \
            [0] * 10 + [0x80, 0x60]
        self.assertEqual(len(report), 33)
        self.assertEqual([b for b, _ in got], escape(report))
        # 0x13, "no finger down", is the escaped FF
        self.assertIn([0xFF, 0x0F], [[a, b] for (a, _), (b, _) in zip(got, got[1:])])
        self.assert_paced(got)

    def test_fpctl_key_dial_and_touch(self):
        self.command("key MENU 1")
        self.assertEqual([b for b, _ in self.receive()], escape([0x0D, 0x08]))
        self.command("enc MAIN_DIAL 3")
        self.assertEqual([b for b, _ in self.receive()], escape([0x18, 0x00, 0x03]))
        # 253 and 254 are FD and FE: inside a frame they must travel escaped
        self.command("touch 253 254")
        got = self.receive(200_000_000)
        self.assertEqual([b for b, _ in got],
                         [0xFE, 0x13, 0x00, 0x00, 0xFF, 0x0D, 0x00, 0xFF, 0x0E, 0xFD])
        self.assert_paced(got)
        self.command("w 1e ff")
        self.assertEqual([b for b, _ in self.receive()], [0xFE, 0x1E, 0xFF, 0x0F, 0xFD])

    def test_waits_for_the_guest_and_never_overwrites_frdr(self):
        self.command("enc MAIN_DIAL 1")
        # leave FRDR unread for ten byte times: the panel must hold the rest back
        first = None
        while first is None:
            self.step(POLL_NS)
            if self.read(FSR, 2) & DR:
                first = self.now
        self.step(10 * BYTE_NS)
        got = [(self.read(FRDR, 1), self.now)] + self.receive()
        # every byte intact and in order: none landed on top of the unread one
        self.assertEqual([b for b, _ in got], escape([0x18, 0x00, 0x01]))
        # the held byte goes at the panel's next byte-time retry after the read
        self.assertLessEqual(got[1][1] - got[0][1], BYTE_NS + POLL_NS)
        self.assert_paced(got[1:])

    def test_rie_off_means_no_rxi(self):
        # Wire bytes obey the guest's RIE, unlike the stock shortcut (test_scif_irq.py).
        self.qt("irq_intercept_out /machine/soc/scif[3] sysbus-irq")
        self.write(SCR, RE, 2)
        self.command("key MENU 1")
        while not self.read(FSR, 2) & DR:
            self.step(POLL_NS)
        self.assertNotIn("IRQ raise 1", self.events)
        self.write(SCR, RE | RIE, 2)
        self.read(FSR, 2)
        self.assertIn("IRQ raise 1", self.events)


class StockModeTest(FrontPanelQtest, unittest.TestCase):
    """The control: with fp-raw off the panel still writes stock's frame state and sends only
    the terminator, as the boot is pinned to."""
    raw = False

    def test_identify_reply_is_ram_plus_terminator(self):
        self.send([0xF0])
        got = self.receive()
        self.assertEqual([b for b, _ in got], [0xFD])
        self.assertEqual(self.read(FRAME_BUF, 1), 0xF0)
        self.assertEqual(self.read(DESC_BUF, 1), 2)


if __name__ == "__main__":
    unittest.main()
