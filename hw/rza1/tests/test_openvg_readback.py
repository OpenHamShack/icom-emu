#!/usr/bin/env python3
"""Firmware-free qtest for OpenVG pixel readback and its compatibility gate.

Run after qemu/setup.sh with any host Python 3. The CPU stays stopped; the
four-byte placeholder ROM contains no Icom firmware. Uses qtest over stdio.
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
SRC, DST, BACK = 0x20010000, 0x20020000, 0x20030000
PIXELS = (0xF800, 0x07E0, 0x001F, 0xFFFF, 0, 0x8410)


class ReadbackTest(unittest.TestCase):
    def test_formats_and_gate(self):
        for enabled in (False, True):
            with self.subTest(readback_bgra=enabled), tempfile.TemporaryDirectory() as tmp:
                rom = Path(tmp) / "placeholder.bin"
                rom.write_bytes(bytes(4))
                cmd = [str(QEMU), "-M", "icom-ic7300", "-kernel", str(rom),
                       "-display", "none", "-serial", "none", "-monitor", "none", "-S",
                       "-qtest", "stdio", "-qtest-log", str(Path(tmp) / "qtest.log")]
                if enabled:
                    cmd += ["-global", "rza1h-openvg.readback-bgra=on"]
                with (Path(tmp) / "stderr").open("w") as log:
                    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                            stderr=log, bufsize=0)
                    try:
                        def qt(line):
                            proc.stdin.write((line + "\n").encode())
                            if not select.select([proc.stdout], [], [], 5)[0]:
                                self.fail("qtest timed out")
                            reply = proc.stdout.readline().decode().strip()
                            self.assertTrue(reply.startswith("OK"), reply)
                            return reply

                        def write(addr, data):
                            qt(f"write {addr:#x} {len(data)} 0x{data.hex()}")

                        def read(addr, size):
                            return bytes.fromhex(qt(f"read {addr:#x} {size}").split()[1][2:])

                        def packet(reg, words):
                            for word in [0xA0000000 | (len(words) - 1) << 16 | reg, *words]:
                                qt(f"writel {FIFO:#x} {word & 0xffffffff:#x}")

                        def blit(src, src_stride, src_fmt, dst, dst_stride, dst_fmt):
                            packet(0x010, [dst, dst_stride, dst_fmt])
                            packet(0x200, [src, src_stride, src_fmt])
                            packet(0x110, [1])
                            packet(0x814, [2 << 16 | 1, 0, 0])  # 3 x 2, origin (0,0)
                            qt(f"writel {FIFO:#x} 0xda000000")

                        source = b"".join(struct.pack("<3H", *PIXELS[y:y + 3]) + b"\xcc\xcc"
                                          for y in (0, 3))
                        write(SRC, source)
                        rgba = []
                        for pixel in PIXELS:
                            rgba.append(bytes((255, round((pixel >> 11) * 255 / 31),
                                               round(((pixel >> 5) & 63) * 255 / 63),
                                               round((pixel & 31) * 255 / 31))))
                        for stride in (16, -16):
                            with self.subTest(stride=stride):
                                write(DST, b"\xa5" * 48)
                                start = DST + 8 + (16 if stride < 0 else 0)
                                blit(SRC, 8, 3, start, stride, 0x81)
                                expected = bytearray(b"\xa5" * 48)
                                if enabled:
                                    for y in range(2):
                                        off = start - DST + y * stride
                                        expected[off:off + 12] = b"".join(rgba[y * 3:y * 3 + 3])
                                self.assertEqual(read(DST, 48), bytes(expected))
                                if enabled:
                                    write(BACK, b"\xcc" * 16)
                                    blit(start, stride, 0x81, BACK, 8, 3)
                                    self.assertEqual(read(BACK, 16), source)
                        # Existing ARGB8888 conversion works with the property off or on.
                        blit(SRC, 8, 3, DST, 16, 0x41)
                        for y in range(2):
                            want = b"".join(bytes((c[3], c[2], c[1], c[0]))
                                            for c in rgba[y * 3:y * 3 + 3])
                            self.assertEqual(read(DST + y * 16, 12), want)
                        # ReadPixels uses a D8 image draw, a two-word half-pixel
                        # texture origin, and a source whose rows run backwards.
                        write(DST, b"\xa5" * 32)
                        packet(0x010, [DST, 16, 0x81])
                        packet(0x200, [SRC + 8, -8, 3])
                        packet(0x210, [2 << 16 | 1])
                        packet(0x21c, [0x3f800000, 0])
                        packet(0x238, [0, 0x3f800000])
                        packet(0x0f0, [0x3f800000] * 4)
                        packet(0x80c, [0x3f000000] * 2)
                        for word in (0xd8000000, 0, 2 << 16 | 1):
                            qt(f"writel {FIFO:#x} {word:#x}")
                        expected = bytearray(b"\xa5" * 32)
                        if enabled:
                            for y in range(2):
                                row = 1 - y
                                expected[y * 16:y * 16 + 12] = b"".join(rgba[row * 3:row * 3 + 3])
                        self.assertEqual(read(DST, 32), bytes(expected))
                        # Normal paths can also write a two-word origin. They
                        # must not replay the texture into a RGB565 target.
                        # No coverage was submitted, so this path draws nothing.
                        write(DST, b"\x5a" * 16)
                        packet(0x010, [DST, 8, 3])
                        packet(0x80c, [0x3f000000] * 2)
                        for word in (0xd8000000, 0, 2 << 16 | 1):
                            qt(f"writel {FIFO:#x} {word:#x}")
                        self.assertEqual(read(DST, 16), b"\x5a" * 16)
                    finally:
                        proc.terminate()
                        proc.wait(timeout=10)
                        proc.stdin.close()
                        proc.stdout.close()


if __name__ == "__main__":
    unittest.main()
