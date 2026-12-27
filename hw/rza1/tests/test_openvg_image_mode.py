#!/usr/bin/env python3
"""Firmware-free qtest: image-mode selection must not consume stale paint.

The shader prefixes exercise normal and multiply draws into RGB565 and ARGB
surfaces. No firmware, glyphs or captured command lists are needed.
SPDX-License-Identifier: GPL-2.0-or-later
"""

import select
import struct
import subprocess
import tempfile
import unittest
from pathlib import Path


QEMU = Path(__file__).resolve().parents[3] / "qemu/qemu-src/build/qemu-system-arm"
FIFO = 0xE8104000
SRC, DST = 0x20010000, 0x20020000


class ImageModeTest(unittest.TestCase):
    def test_normal_and_multiply_with_stale_paint(self):
        with tempfile.TemporaryDirectory() as tmp:
            rom = Path(tmp) / "placeholder.bin"
            rom.write_bytes(bytes(4))
            with (Path(tmp) / "stderr").open("w") as log:
                proc = subprocess.Popen(
                    [str(QEMU), "-M", "icom-ic7300", "-kernel", str(rom),
                     "-display", "none", "-serial", "none", "-monitor", "none", "-S",
                     "-qtest", "stdio", "-qtest-log", str(Path(tmp) / "qtest.log")],
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log, bufsize=0)
                try:
                    def qt(line):
                        proc.stdin.write((line + "\n").encode())
                        if not select.select([proc.stdout], [], [], 5)[0]:
                            self.fail("qtest timed out")
                        reply = proc.stdout.readline().decode().strip()
                        self.assertTrue(reply.startswith("OK"), reply)
                        return reply

                    def packet(reg, words):
                        for word in [0xA0000000 | (len(words) - 1) << 16 | reg, *words]:
                            qt(f"writel {FIFO:#x} {word:#x}")

                    # One opaque white texel: either an A8 glyph or an ARGB image.
                    # The 2x1 destination includes a sentinel outside the cover box.
                    for src_fmt, texel in ((0x0B, b"\xff"), (0x41, b"\xff" * 4)):
                        qt(f"write {SRC:#x} {len(texel)} 0x{texel.hex()}")
                        packet(0x200, [SRC, len(texel), src_fmt])
                        packet(0x210, [0])
                        packet(0x21C, [0x3F800000, 0])
                        packet(0x238, [0, 0x3F800000])
                        # Alpha 1, RGB 1/4, 1/2, 3/4. Normal must ignore the
                        # stale paint; multiply must retain the tint.
                        packet(0x0F0, [0x3F800000, 0x3E800000, 0x3F000000, 0x3F400000])
                        for dst_fmt, bpp in ((0x03, 2), (0x41, 4)):
                            packet(0x010, [DST, 2 * bpp, dst_fmt])
                            for over in (False, True):
                                packet(0x110, [int(over)])
                                # Alternate normal/multiply, including their shared
                                # ARGB prologue: checking only word 0 is insufficient.
                                for program, normal in (
                                    ([0x61000092], True),
                                    ([0xD00201D2], False),
                                    ([0x61000112, 0x61000093], True),
                                    ([0x61000112, 0xD00201D3], False),
                                    ([0x61000112, 0x61000093], True),
                                ):
                                    with self.subTest(src=src_fmt, dst=dst_fmt,
                                                      over=over, program=program):
                                        qt(f"write {DST:#x} {2 * bpp} 0x" + "a5" * (2 * bpp))
                                        packet(0x8000, program)
                                        packet(0x80C, [0, 0, 0x3F800000])
                                        for word in (0xD8000000, 0, 0):
                                            qt(f"writel {FIFO:#x} {word:#x}")
                                        got = bytes.fromhex(qt(f"read {DST:#x} {2 * bpp}").split()[1][2:])
                                        if dst_fmt == 0x03:
                                            pixel = struct.pack("<H", 0xFFFF if normal else
                                                                (8 << 11 | 32 << 5 | 23))
                                        else:
                                            pixel = b"\xff" * 4 if normal else bytes((191, 128, 64, 255))
                                        self.assertEqual(got, pixel + b"\xa5" * bpp)
                finally:
                    proc.terminate()
                    proc.wait(timeout=10)
                    proc.stdin.close()
                    proc.stdout.close()


if __name__ == "__main__":
    unittest.main()
