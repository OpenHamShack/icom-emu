"""Small firmware-free RZ/A1 qtest fixture; the guest CPU never executes.

SPDX-License-Identifier: GPL-2.0-or-later
"""

import json
import os
import select
import socket
import subprocess
import tempfile
import time
import unittest
from pathlib import Path


QEMU = Path(os.environ.get("QEMU", Path(__file__).resolve().parents[3]
                           / "qemu/qemu-src/build/qemu-system-arm"))


class Rza1Qtest(unittest.TestCase):
    machine = os.environ.get("RZA1_MACHINE", "icom-ic7300")

    def qemu_args(self):
        # More command line for a test that needs a card, a socket or a machine option;
        # called once self.directory exists, so paths can live in it.
        return []

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.directory = Path(self.tmp.name)
        rom = self.directory / "synthetic.bin"
        rom.write_bytes(bytes.fromhex("12345678"))
        self.log = (self.directory / "stderr").open("w+")
        self.addCleanup(self.log.close)
        self.proc = subprocess.Popen(
            [str(QEMU), "-M", self.machine, "-kernel", str(rom),
             "-display", "none", "-serial", "none", "-monitor", "none",
             "-accel", "qtest", "-qtest", "stdio", "-qtest-log", "/dev/null",
             "-qmp", f"unix:{self.directory}/qmp,server=on,wait=off",
             *self.qemu_args()],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self.log,
            bufsize=0)
        self.addCleanup(self.stop)
        self.events = []
        self.read(0xFCFEC010, 1)  # startup round trip, including machine realization
        self.qmp_socket = socket.socket(socket.AF_UNIX)
        self.addCleanup(self.qmp_socket.close)
        self.qmp_socket.settimeout(10)
        self.qmp_socket.connect(str(self.directory / "qmp"))
        self.qmp_file = self.qmp_socket.makefile("rwb")
        self.addCleanup(self.qmp_file.close)
        self.qmp_receive()
        self.qmp("qmp_capabilities")

    def stop(self):
        if self.proc.poll() is None:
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
                self.events.append(reply)
            elif reply.startswith("OK"):
                return reply.split()[1:]
            else:
                self.log.seek(0)
                self.fail(f"{command}: {reply!r}\n{self.log.read()}")
        self.fail(f"qtest timed out: {command}")

    def read(self, address, size=4):
        return int(self.qt(f"read{ {1: 'b', 2: 'w', 4: 'l'}[size]} {address:#x}")[0], 0)

    def write(self, address, value, size=4):
        self.qt(f"write{ {1: 'b', 2: 'w', 4: 'l'}[size]} {address:#x} {value:#x}")

    def step(self, ns):
        self.qt(f"clock_step {ns}")

    def qmp_receive(self):
        while True:
            reply = json.loads(self.qmp_file.readline())
            if "event" not in reply:
                return reply

    def qmp(self, command, **arguments):
        self.qmp_file.write((json.dumps({"execute": command, "arguments": arguments})
                             + "\n").encode())
        self.qmp_file.flush()
        reply = self.qmp_receive()
        self.assertNotIn("error", reply)
        return reply.get("return")

    def screen(self):
        # PPM needs no image-library dependency. Synthetic colours only.
        shot = self.directory / "screen.ppm"
        self.qmp("screendump", filename=str(shot))
        magic, dimensions, maximum, pixels = shot.read_bytes().split(b"\n", 3)
        self.assertEqual((magic, dimensions, maximum), (b"P6", b"480 272", b"255"))
        return pixels
