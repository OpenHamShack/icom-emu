#!/usr/bin/env python3
"""Firmware-free VDC5 compositing regression on icom-ic9700.

The CPU stays stopped: qtest sets up three graphics planes in guest RAM and the
GRn registers, then a QMP screendump captures the composited 480x272 frame and we
check pixels. Covers: planes are positioned from the panel active origin (35,12 on
the 9700), a DISP_SEL=LOWER plane is pass-through (not drawn -- silicon, per OHS HAL
pass_through 9e9cdac), and a DISP_SEL=BACK plane fills its area with GRn_BASE. No
Icom firmware needed.
SPDX-License-Identifier: GPL-2.0-or-later
"""

import json
import os
import select
import socket
import struct
import subprocess
import tempfile
import time
import unittest
from pathlib import Path


QEMU = Path(os.environ.get("QEMU", Path(__file__).resolve().parents[3]
                           / "qemu/qemu-src/build/qemu-system-arm"))
VDC5 = 0xFCFF7400
GR0, GR1, GR2 = VDC5 + 0x200, VDC5 + 0x900, VDC5 + 0x300
FLM_RD, FLM2, FLM3, FLM5, FLM6, AB1, AB2, AB3, BASE = (
    0x04, 0x0c, 0x10, 0x18, 0x1c, 0x20, 0x24, 0x28, 0x4c)
ORIGIN_X, ORIGIN_Y = 35, 12          # the 9700 panel active-area origin
FB_GREEN, FB_RED = 0x20900000, 0x20901000   # 8x8 RGB565 plane framebuffers in SDRAM


class Vdc5ComposeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.d = Path(self.tmp.name)
        (self.d / "rom.bin").write_bytes(bytes(4))
        self.ppm = self.d / "shot.ppm"
        self.qmp_path = self.d / "qmp.sock"

    def launch(self, machine="icom-ic9700"):
        self.log = (self.d / "stderr").open("w+")
        self.addCleanup(self.log.close)
        cmd = [str(QEMU), "-M", machine, "-kernel", str(self.d / "rom.bin"),
               "-display", "none", "-serial", "none", "-accel", "qtest",
               "-qtest", "stdio", "-qtest-log", "/dev/null",
               "-qmp", f"unix:{self.qmp_path},server,nowait"]
        self.proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=self.log, bufsize=0)
        self.addCleanup(self.stop)
        self.qmp = self._qmp_connect()

    def stop(self):
        self.proc.terminate()
        try:
            self.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait()
        for f in (self.proc.stdin, self.proc.stdout):
            f.close()

    # --- qtest (stdio) ---
    def qt(self, command):
        self.proc.stdin.write((command + "\n").encode())
        deadline = time.monotonic() + 10
        while select.select([self.proc.stdout], [], [], max(0, deadline - time.monotonic()))[0]:
            reply = self.proc.stdout.readline().decode().strip()
            if reply.startswith("OK"):
                return reply.split()[1:]
            self.log.flush(); self.log.seek(0)
            self.fail(f"{command}: {reply!r}\n{self.log.read()}")
        self.fail(f"qtest timed out: {command}")

    def wl(self, addr, value):
        self.qt(f"writel {addr:#x} {value:#x}")

    def mem(self, addr, data):
        self.qt(f"write {addr:#x} {len(data):#x} 0x{data.hex()}")

    # --- QMP (unix socket) for screendump ---
    def _qmp_connect(self):
        for _ in range(100):
            s = socket.socket(socket.AF_UNIX)
            try:
                s.connect(str(self.qmp_path)); break
            except (FileNotFoundError, ConnectionRefusedError):
                s.close(); time.sleep(0.05)
        else:
            self.fail("QMP socket never appeared")
        self.addCleanup(s.close)
        f = s.makefile("rw")
        self.addCleanup(f.close)
        f.readline()                                   # greeting
        return (s, f)

    def qmp_cmd(self, execute, **args):
        _, f = self.qmp
        f.write(json.dumps({"execute": execute, "arguments": args} if args
                           else {"execute": execute}) + "\n")
        f.flush()
        while True:
            line = f.readline()
            if not line:
                self.fail("QMP closed")
            msg = json.loads(line)
            if "return" in msg or "error" in msg:
                self.assertNotIn("error", msg, msg.get("error"))
                return msg["return"]

    def screendump(self):
        self.qmp_cmd("qmp_capabilities")
        self.qmp_cmd("screendump", filename=str(self.ppm))
        data = self.ppm.read_bytes()
        self.assertTrue(data.startswith(b"P6"), "expected a binary PPM")
        # header: P6 <w> <h> <maxval>, whitespace-separated, then one byte, then pixels
        idx, fields = 2, []
        while len(fields) < 3:
            while data[idx] in b" \t\n\r":
                idx += 1
            start = idx
            while data[idx] not in b" \t\n\r":
                idx += 1
            fields.append(int(data[start:idx]))
        w, h, _ = fields
        return w, h, data[idx + 1:]

    def pixel(self, pixels, w, x, y):
        o = (y * w + x) * 3
        return pixels[o], pixels[o + 1], pixels[o + 2]

    def plane(self, gr, sel, hx, vy, fb=None):
        self.wl(gr + AB1, sel)
        self.wl(gr + AB3, (ORIGIN_X + hx) << 16)
        self.wl(gr + AB2, (ORIGIN_Y + vy) << 16)
        if fb is not None:
            self.mem(fb, struct.pack("<H", 0x07E0 if gr == GR1 else 0xF800) * 64)  # 8x8
            self.wl(gr + FLM2, fb)
            self.wl(gr + FLM3, 16 << 16)       # stride 16 bytes
            self.wl(gr + FLM5, 7 << 16)        # 8 lines
            self.wl(gr + FLM6, 7 << 16)        # fmt 0 (RGB565), width 8
            self.wl(gr + FLM_RD, 1)

    def setup_scene(self):
        # GR0 BACK: fill a 40x30 blue rectangle at panel (300,200). GRn_BASE = G B R packed.
        self.wl(GR0 + BASE, 0x0000FF00)                 # B=0xff -> blue
        self.wl(GR0 + AB1, 0)
        self.wl(GR0 + AB3, ((ORIGIN_X + 300) << 16) | 40)
        self.wl(GR0 + AB2, ((ORIGIN_Y + 200) << 16) | 30)
        # GR1 LOWER: green 8x8 at panel (50,50) -- pass-through, must NOT be drawn. GR2 CURRENT:
        # red 8x8 at panel (200,100).
        self.plane(GR1, 1, 50, 50, FB_GREEN)
        self.plane(GR2, 2, 200, 100, FB_RED)

    def test_origin_lower_and_back(self):
        """The 9700 sets its panel origin (35,12): planes land at panel coordinates, LOWER is
        pass-through (not drawn), and BACK fills GRn_BASE."""
        self.launch()
        self.setup_scene()
        w, h, px = self.screendump()
        self.assertEqual((w, h), (480, 272))
        self.assertEqual(self.pixel(px, w, 200, 100), (255, 0, 0), "CURRENT plane at panel origin")
        self.assertEqual(self.pixel(px, w, 50, 50), (0, 0, 0), "LOWER plane is pass-through, not drawn")
        self.assertEqual(self.pixel(px, w, 320, 215), (0, 0, 255), "BACK plane must fill GRn_BASE")
        self.assertEqual(self.pixel(px, w, 0, 0), (0, 0, 0), "nothing at the panel corner")

    def test_7300_sets_same_origin(self):
        """The IC-7300 shares the 480x272 panel and now sets the same origin (35,12), so it
        composites exactly like the 9700. Proves the board-origin property reaches VDC5 on that
        machine too, not just the 9700. (The legacy first-shown-plane fallback in vdc5.c is kept
        for a board that sets no origin, but every machine on main now sets one, so no machine
        exercises it.)"""
        self.launch(machine="icom-ic7300")
        self.setup_scene()
        w, h, px = self.screendump()
        self.assertEqual(self.pixel(px, w, 200, 100), (255, 0, 0), "CURRENT at panel origin")
        self.assertEqual(self.pixel(px, w, 50, 50), (0, 0, 0), "LOWER pass-through, not drawn")
        self.assertEqual(self.pixel(px, w, 320, 215), (0, 0, 255), "BACK fills GRn_BASE")
        self.assertEqual(self.pixel(px, w, 0, 0), (0, 0, 0), "nothing at the panel corner")


if __name__ == "__main__":
    unittest.main()
