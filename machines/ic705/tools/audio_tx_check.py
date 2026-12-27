#!/usr/bin/env python3
"""Check the opt-in SSIF0 WAV tap through real QOM and MMIO callbacks, CPU stopped.

No firmware, sockets, host audio, or network is needed. Tests slot selection,
PCM sign/endianness, capture boundaries, failed open, and QMP-quit finalization.
"""
import os
import select
import struct
import subprocess
import tempfile
import wave
from pathlib import Path

import probe_boot
from standby_check import Qmp

SSIF = 0xe820b000


def main():
    qemu = next(p for p in probe_boot.QEMU_CANDIDATES if p.exists())
    with tempfile.TemporaryDirectory(prefix="ic705-tx-wav-") as tmp:
        root = Path(tmp)
        pipe = root / "qtest"
        for suffix in (".in", ".out"):
            os.mkfifo(str(pipe) + suffix)
        tx = os.open(str(pipe) + ".in", os.O_RDWR)
        rx = os.fdopen(os.open(str(pipe) + ".out", os.O_RDWR), "rb", buffering=0)
        flash = root / "blank.bin"
        with flash.open("wb") as f:
            f.truncate(16 << 20)       # machine requires a flash; CPU never executes it
        with (root / "qemu.log").open("w") as log:
            proc = subprocess.Popen([str(qemu), "-M", "icom-ic705", "-S", "-display", "none",
                                     "-kernel", str(flash),
                                     "-serial", "none", "-monitor", "none", "-net", "none",
                                     "-qmp", "stdio", "-qtest", f"pipe:{pipe}",
                                     "-qtest-log", str(root / "qtest.log")],
                                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log)
            try:
                q = Qmp(proc, 30)

                def set_capture(path):
                    q.cmd("qom-set", path="/machine/audio", property="tx-wav", value=str(path))

                def write(address, value):
                    os.write(tx, f"writel {address:#x} {value:#x}\n".encode())
                    if not select.select([rx], [], [], 10)[0]:
                        raise TimeoutError("no qtest MMIO reply")
                    assert rx.readline().startswith(b"OK")

                def check(path, frames):
                    with wave.open(str(path)) as w:
                        assert (w.getframerate(), w.getnchannels(), w.getsampwidth()) == (48000, 2, 2)
                        assert w.getnframes() == len(frames)
                        assert w.readframes(len(frames)) == b"".join(struct.pack("<hh", *f) for f in frames)

                assert q.cmd("qom-get", path="/machine/audio", property="tx-wav") == ""
                write(SSIF, 2)
                write(SSIF + 0x18, 0x12345600)  # left before capture: right must be skipped
                path = root / "first.wav"
                set_capture(path)
                try:
                    set_capture(root / "replacement.wav")
                    raise AssertionError("replacing an active capture was accepted")
                except RuntimeError as e:
                    assert "stop the current capture" in str(e)
                write(SSIF + 0x18, 0x77777700)
                for channel in (3, 5):
                    write(SSIF + channel * 0x800 + 0x18, 0x7fffff00)
                    write(SSIF + channel * 0x800 + 0x18, 0x80000000)
                for value in (0x12345600, 0xfedcba00, 0x7fffff00, 0x80000000):
                    write(SSIF + 0x18, value)
                set_capture("")
                check(path, [(0x1234, -292), (32767, -32768)])
                write(SSIF + 0x18, 0)
                write(SSIF + 0x18, 0)
                check(path, [(0x1234, -292), (32767, -32768)])
                try:
                    set_capture(root / "missing" / "bad.wav")
                    raise AssertionError("failed open was accepted")
                except RuntimeError as e:
                    assert "cannot open" in str(e)
                # More than 8 KiB, with distinct stereo frames and
                # QMP traffic at 36-frame DMA-size boundaries. Verify every byte,
                # including the boundaries, rather than just the WAV duration.
                path = root / "sequence.wav"
                set_capture(path)
                frames = [(((i * 7919 + 17) & 0xffff) - 32768,
                           ((i * 3571 + 91) & 0xffff) - 32768) for i in range(2105)]
                for i, (left, right) in enumerate(frames):
                    write(SSIF + 0x18, (left & 0xffff) << 16)
                    if i % 36 == 0:
                        q.cmd("query-status")   # between slots as well as blocks
                    write(SSIF + 0x18, (right & 0xffff) << 16)
                set_capture("")
                check(path, frames)
                path = root / "quit.wav"
                set_capture(path)
                write(SSIF + 0x18, 0xffff0000)
                write(SSIF + 0x18, 0x00010000)
                q.cmd("quit")
                proc.wait(timeout=10)
                check(path, [(-1, 1)])
                print("PASS: SSIF0 stereo PCM, 2105-frame continuity, slot boundaries, "
                      "opt-in/open errors, stop and quit")
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()
                os.close(tx)
                rx.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
