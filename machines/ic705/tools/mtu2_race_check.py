#!/usr/bin/env python3
"""Exercise MTU4 status-clear races with QEMU's virtual clock, without firmware.

The qtest accelerator supplies time; generated blank flash never executes.
"""
import json
import os
import select
import subprocess
import tempfile
from pathlib import Path

import probe_boot
from standby_check import Qmp

MTU = 0xfcff0000
TCR, TIER, TSR, TCNT, TGRA, TSTR = (MTU + n for n in (0x201, 0x209, 0x22d, 0x212, 0x21c, 0x280))


def main():
    qemu = next(p for p in probe_boot.QEMU_CANDIDATES if p.exists())
    with tempfile.TemporaryDirectory(prefix="ic705-mtu-race-") as tmp:
        root = Path(tmp)
        pipe = root / "qtest"
        for suffix in (".in", ".out"):
            os.mkfifo(str(pipe) + suffix)
        tx = os.open(str(pipe) + ".in", os.O_RDWR)
        rx = os.fdopen(os.open(str(pipe) + ".out", os.O_RDWR), "rb", buffering=0)
        flash = root / "blank.bin"
        with flash.open("wb") as f:
            f.truncate(16 << 20)
        with (root / "qemu.log").open("w") as log:
            proc = subprocess.Popen([str(qemu), "-M", "icom-ic705", "-accel", "qtest",
                                     "-display", "none", "-kernel", str(flash),
                                     "-serial", "none", "-monitor", "none", "-net", "none",
                                     "-qmp", "stdio", "-qtest", f"pipe:{pipe}",
                                     "-qtest-log", str(root / "qtest.log")],
                                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log)
            try:
                q = Qmp(proc, 30)

                def command(line):
                    os.write(tx, (line + "\n").encode())
                    if not select.select([rx], [], [], 10)[0]:
                        raise TimeoutError("no qtest reply")
                    reply = rx.readline().decode().strip()
                    assert reply.startswith("OK"), reply
                    return reply.split()[1:]

                def write(addr, value, width="b"):
                    command(f"write{width} {addr:#x} {value:#x}")

                def read(addr):
                    return int(command(f"readb {addr:#x}")[0], 0)

                def snapshot():
                    return json.loads(q.cmd("qom-get", path="/machine/soc/mtu2", property="debug-ch4"))

                write(TCR, 0)             # free running, 32 MHz
                write(TGRA, 8000, "w")
                write(TCNT, 7998, "w")
                write(TIER, 1)
                write(TSTR, 0x80)
                stale = read(TSR)
                assert not stale & 1
                command("clock_step 100") # match occurs between the read and write
                write(TSR, stale & ~4)    # clear another flag using the stale byte
                state = snapshot()
                assert read(TSR) & 1, f"fresh TGFA lost to stale TSR write: {state}"
                assert state["irq_level"] & 2, "TGI4A must remain asserted"
                write(TSR, 0xc0)          # TGFA has now been read as 1
                assert not read(TSR) & 1
                assert not snapshot()["irq_level"] & 2
                write(TGRA, 16000, "w")  # next target is programmed in advance
                due = snapshot()["deadline_ns"]
                command(f"clock_set {due}")
                assert read(TSR) & 1, "next compare did not assert TGFA"
                # Manual 10.3.5 note 2: another match after reading an already
                # set flag also requires a new read before it may be cleared.
                write(TCNT, 15998, "w")
                command("clock_step 100")
                write(TSR, 0xc0)
                assert read(TSR) & 1, "reasserted TGFA lost after an older read-1"
                write(TSR, 0xc0)
                assert not read(TSR) & 1
                q.cmd("quit")
                proc.wait(timeout=10)
                print("PASS: fresh/reasserted MTU4 compares survive stale TSR clears; acknowledged flag clears and re-arms")
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()
                os.close(tx)
                rx.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
