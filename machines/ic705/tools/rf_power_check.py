#!/usr/bin/env python3
"""Check MULTI > RF POWER, its CI-V readback, and the PA's Po feedback.

Runs only a local emulator. No firmware memory writes, CI-V setting commands, or
real radio. QMP uses stdio and fpctl/civ use pipe chardevs, so no sockets or network
are needed. --out keeps screenshots and the command/log for inspection.

Usage: rf_power_check.py [--out DIR] [--firmware DIR] [--secs 600]
On the build host: bash -c '"$PY" machines/ic705/tools/rf_power_check.py --out $RUNNER_OUT'
"""

from __future__ import annotations

import argparse
import json
import os
import select
import shlex
import subprocess
import tempfile
import time
from pathlib import Path

from PIL import Image

import probe_boot


class Pipe:
    """QEMU pipe chardev: host writes .in and reads .out, with bounded waits."""

    def __init__(self, path: Path):
        for suffix in (".in", ".out"):
            os.mkfifo(str(path) + suffix)
        self.tx = os.open(str(path) + ".in", os.O_RDWR | os.O_NONBLOCK)
        self.rx = os.open(str(path) + ".out", os.O_RDWR | os.O_NONBLOCK)
        self.buf = b""

    def send(self, data: bytes) -> None:
        if os.write(self.tx, data) != len(data):
            raise RuntimeError("short chardev write")

    def read_until(self, marker: bytes, timeout: float = 30) -> bytes:
        deadline = time.monotonic() + timeout
        while marker not in self.buf:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not select.select([self.rx], [], [], remaining)[0]:
                raise TimeoutError("chardev reply timed out")
            self.buf += os.read(self.rx, 4096)
        result, self.buf = self.buf.split(marker, 1)
        return result

    def close(self) -> None:
        os.close(self.tx)
        os.close(self.rx)


class Qmp:
    def __init__(self, proc: subprocess.Popen):
        self.proc = proc
        self.read()
        self.cmd("qmp_capabilities")

    def read(self) -> dict:
        deadline = time.monotonic() + 30
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not select.select([self.proc.stdout], [], [], remaining)[0]:
                raise TimeoutError("QMP reply timed out")
            line = self.proc.stdout.readline()
            if not line:
                raise RuntimeError("QEMU exited; see qemu.log")
            msg = json.loads(line)
            if "event" not in msg:
                return msg

    def cmd(self, execute: str, **arguments):
        self.proc.stdin.write((json.dumps({"execute": execute, "arguments": arguments}) +
                               "\n").encode())
        self.proc.stdin.flush()
        reply = self.read()
        if "error" in reply:
            raise RuntimeError(reply["error"])
        return reply["return"]


def bcd(data: bytes) -> int:
    if not data or any(x >> 4 > 9 or x & 15 > 9 for x in data):
        raise ValueError(f"invalid BCD: {data.hex(' ')}")
    return int(data.hex())


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", type=Path, help="artifacts directory (default temporary directory)")
    ap.add_argument("--firmware", type=Path, help="build_flash.py --out-dir directory")
    ap.add_argument("--secs", type=int, default=600, help="wall time limit for the whole check")
    a = ap.parse_args()
    out = a.out or Path(tempfile.mkdtemp(prefix="ic705-rf-power-"))
    out.mkdir(parents=True, exist_ok=True)
    flash = a.firmware / "flash.bin" if a.firmware else probe_boot.PRIVATE / "flash.bin"
    fpga = a.firmware / "fpga-flash.bin" if a.firmware else None
    qemu = next(p for p in probe_boot.QEMU_CANDIDATES if p.exists())
    failures = []
    deadline = time.monotonic() + a.secs
    print(f"artifacts: {out}", flush=True)

    def check(name: str, ok: bool, detail="") -> None:
        print(f"{'PASS' if ok else 'FAIL'}: {name}{': ' + detail if detail else ''}", flush=True)
        if not ok:
            failures.append(name)

    with tempfile.TemporaryDirectory(prefix="ic705-rf-pipes-") as tmp:
        work = Path(tmp)
        fp, civ = Pipe(work / "fp"), Pipe(work / "civ")
        argv = [str(qemu), "-M", "icom-ic705", "-display", "none", "-kernel", str(flash),
                "-serial", "none", "-monitor", "none", "-qmp", "stdio",
                "-chardev", f"pipe,id=fpctl,path={work}/fp",
                "-chardev", f"pipe,id=civ,path={work}/civ",
                *probe_boot.board_args(fpga_flash=fpga, flash=flash)]
        (out / "cmd").write_text(shlex.join(argv) + "\n")
        with open(out / "qemu.log", "w") as log, open(out / "civ.log", "w") as civlog:
            proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                    stderr=log, bufsize=0)
            q = None
            try:
                q = Qmp(proc)

                def vms() -> int:
                    return q.cmd("qom-get", path="/machine", property="vclock-ms")

                def until(target: int) -> None:
                    while vms() < target:
                        if proc.poll() is not None or time.monotonic() > deadline:
                            raise TimeoutError("guest clock stalled or check exceeded --secs")
                        time.sleep(0.02)

                def wait(ms: int) -> None:
                    until(vms() + ms)

                def control(line: str) -> None:
                    fp.send((line + "\n").encode())
                    reply = fp.read_until(b"\n").decode().strip()
                    if reply != "ok":
                        raise RuntimeError(f"fpctl {line}: {reply}")

                def read_civ(command: int, sub: int) -> int:
                    request = bytes([0xFE, 0xFE, 0xA4, 0xE0, command, sub, 0xFD])
                    civlog.write(f"tx {request.hex(' ')}\n")
                    civ.send(request)
                    end = time.monotonic() + 10
                    while time.monotonic() < end:
                        frame = civ.read_until(b"\xfd", max(0.01, end - time.monotonic()))
                        civlog.write(f"rx {frame.hex(' ')} fd\n")
                        civlog.flush()
                        if frame[:4] != b"\xfe\xfe\xe0\xa4":
                            continue  # echo or transceive broadcast
                        expected = 7 if command == 0x1C else 8
                        if len(frame) != expected or frame[4:6] != bytes([command, sub]):
                            raise RuntimeError(f"unexpected CI-V reply: {frame.hex(' ')}")
                        value = bcd(frame[6:])
                        if not 0 <= value <= 255:
                            raise ValueError(f"CI-V level outside 0..255: {value}")
                        return value
                    raise TimeoutError("CI-V read timed out")

                def power() -> int:
                    return read_civ(0x14, 0x0A)

                def shot(name: str) -> None:
                    ppm = work / "screen.ppm"
                    q.cmd("screendump", filename=str(ppm))
                    Image.open(ppm).save(out / f"{name}.png")

                def menu() -> None:
                    control("press MULTI_PUSH")
                    wait(700)  # press replies before the key is released
                    control("tap 420 25")  # RF POWER, short touch; no shortcut assignment
                    wait(250)

                def turn(steps: int) -> None:
                    control(f"enc MULTI {steps}")
                    wait(abs(steps) * 20 + 300)  # four 5 ms edges per count, then UI scan

                def slow_turn(steps: int) -> None:
                    # Avoid firmware acceleration so even small turns are reviewable.
                    for _ in range(abs(steps)):
                        turn(1 if steps > 0 else -1)

                def po() -> int:
                    control("press MULTI_PUSH")
                    wait(700)  # close the menu before comparing the Po bar
                    control("ptt 1")
                    wait(1200)
                    check("PTT acknowledged by firmware", read_civ(0x1C, 0x00) == 1)
                    level = read_civ(0x15, 0x11)
                    return level

                until(15000)
                initial = power()
                menu()
                shot("1-rf-power-selected")
                turn(-100)  # fresh EEPROM requests 100%, above the battery's 50% ceiling
                check("MULTI down changes RF POWER to minimum", power() == 0,
                      f"CI-V {initial} -> {power()}")
                slow_turn(10)
                low = power()
                check("MULTI up raises RF POWER", 0 < low < 100, f"CI-V {low}/255")
                shot("2-rf-power-low")
                low_po = po()
                shot("3-po-low")
                control("ptt 0")
                wait(700)

                menu()
                slow_turn(20)
                high = power()
                check("another turn raises RF POWER", low < high <= 128,
                      f"CI-V {low} -> {high}")
                turn(-1)
                lowered = power()
                check("reverse turn lowers RF POWER", lowered < high,
                      f"CI-V {high} -> {lowered}")
                turn(1)
                shot("4-rf-power-high")
                high_po = po()
                shot("5-po-high")
                check("Po follows RF POWER on PTT", 0 < low_po < high_po,
                      f"CI-V Po {low_po} -> {high_po}/255")
                control("ptt 0")
                wait(700)
                check("PTT released", read_civ(0x1C, 0x00) == 0)
                shot("6-receive")
            finally:
                if q and proc.poll() is None:
                    try:
                        # Release even after a failed assertion or a CI-V timeout.
                        fp.send(b"ptt 0\n")
                        q.cmd("quit")
                    except (OSError, RuntimeError, TimeoutError):
                        pass
                if proc.poll() is None:
                    proc.kill()
                proc.wait()
                fp.close()
                civ.close()
    print(f"{'FAIL' if failures else 'PASS'}: RF POWER check ({len(failures)} failures)")
    return bool(failures)


if __name__ == "__main__":
    raise SystemExit(main())
