#!/usr/bin/env python3
"""Positive control for scif_bus_plugin.c using an original ARM program, no firmware.

SCIF_BUS_PLUGIN must name the compiled plugin. QEMU_BIN optionally overrides the
pinned build. Run with the host Python; no third-party Python packages are needed.
"""
import os
from pathlib import Path
import struct
import subprocess
import tempfile
import time
import unittest

REPO = Path(__file__).resolve().parents[3]


class TraceTest(unittest.TestCase):
    def test_cpu_mmio_is_observed(self):
        qemu = Path(os.environ.get("QEMU_BIN", REPO / "qemu/qemu-src/build/qemu-system-arm"))
        plugin = os.environ.get("SCIF_BUS_PLUGIN")
        if not qemu.is_file() or not plugin:
            self.skipTest("build QEMU and set SCIF_BUS_PLUGIN to the compiled plugin")
        addresses = [0xe8007000, 0xe8007800, 0xe8009800, 0xfcfe3510,
                     0x3fffc008, 0x04000004, 0x08000008]
        words = []
        pool = 16 * len(addresses) + 4
        for i, address in enumerate(addresses):
            # LDR r0, literal; MOV r1, #0x12; STRH r1, [r0]; LDRH r2, [r0].
            words += [0xe59f0000 | (pool + i * 4 - i * 16 - 8),
                      0xe3a01012, 0xe1c010b0, 0xe1d020b0]
        words += [0xeafffffe, *addresses]  # Branch to self, then literal pool.
        with tempfile.TemporaryDirectory(prefix="ic705-bus-test-") as tmp:
            tmp = Path(tmp)
            flash = tmp / "original-arm.bin"
            flash.write_bytes(struct.pack(f"<{len(words)}I", *words))
            trace = tmp / "trace.log"
            with trace.open("w") as log:
                process = subprocess.Popen(
                    [str(qemu), "-M", "icom-ic705", "-display", "none",
                     "-serial", "none", "-monitor", "none", "-kernel", str(flash),
                     "-plugin", str(Path(plugin).resolve()), "-d", "unimp",
                     "-D", str(tmp / "unimp.log")], stdout=log, stderr=log)
                try:
                    deadline = time.monotonic() + 15
                    while time.monotonic() < deadline and process.poll() is None:
                        if "addr=08000008" in trace.read_text():
                            break
                        time.sleep(0.05)
                finally:
                    process.terminate()
                    process.wait(timeout=10)
            lines = trace.read_text().splitlines()
            for address in addresses:
                matching = [line for line in lines if f"addr={address:08x} " in line]
                self.assertTrue(any(" W " in line and "value=00000012" in line
                                    for line in matching), (hex(address), lines))
                if address != 0xfcfe3510:  # PORT intentionally logs writes only.
                    self.assertTrue(any(" R " in line for line in matching),
                                    (hex(address), lines))
            unimp = (tmp / "unimp.log").read_text()
            self.assertIn("external-cs0-cs5", unimp)
            self.assertIn("boot-gpio-pokes", unimp)


if __name__ == "__main__":
    unittest.main()
