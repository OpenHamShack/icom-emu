#!/usr/bin/env python3
"""Check standby POWER timers in three clock modes, using only FIFO QMP.

Build flash.bin with build_flash.py first. No RF input, PTT, or network is used.
The default run also measures align=on's guest-clock pacing for 30 wall seconds after
20 guest seconds of boot. Use --pacing-seconds 0 for just the POWER check, or
--qemu PATH to compare a saved base binary. Exits nonzero on any failure.
"""

from __future__ import annotations

import argparse
from contextlib import contextmanager
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time

REPO = Path(__file__).resolve().parents[3]
MACHINE = REPO / "machines" / "ic7300"
sys.path.insert(0, str(REPO / "tools"))
from fwmod.emu_transport import Endpoint, Qmp  # noqa: E402

MODES = {"none": None, "nosleep": "shift=1,sleep=off",
         "align": "shift=1,sleep=off,align=on"}
OSTM0_CMP = 0xFCFEC000
WFI = 0xE320F003  # ARM WFI; the halted PC points just past it.


class Monitor:
    def __init__(self, endpoint):
        self.endpoint = endpoint
        self.deadline = time.monotonic() + 20
        endpoint.settimeout(2)
        self.qmp = Qmp(endpoint)

    def cmd(self, execute, **arguments):
        left = self.deadline - time.monotonic()
        if left <= 0:
            raise RuntimeError("wall deadline expired")
        self.endpoint.settimeout(min(2, left))
        reply = self.qmp.cmd(execute, **arguments)
        if "error" in reply:
            raise RuntimeError(f"{execute}: {reply['error']}")
        return reply["return"]

    def get(self, prop, path="/machine"):
        return self.cmd("qom-get", path=path, property=prop)

    def hmp(self, command):
        return self.cmd("human-monitor-command", **{"command-line": command})

    def read_u32(self, address):
        result = self.hmp(f"xp /1wx 0x{address:x}")
        match = re.search(r":\s*(0x[0-9a-fA-F]+)", result)
        if not match:
            raise RuntimeError(f"cannot read word at 0x{address:x}")
        return int(match[1], 16)

    def standby(self):
        registers = self.hmp("info registers")
        match = re.search(r"\bR15=([0-9a-fA-F]+)", registers)
        if not match:
            raise RuntimeError("cannot read ARM PC")
        pc = int(match[1], 16)
        return pc >= 4 and self.read_u32(pc - 4) == WFI


@contextmanager
def boot(args, mode):
    with tempfile.TemporaryDirectory(prefix="ic7300-power-") as directory:
        endpoint = Endpoint(Path(directory) / "qmp")
        try:
            with tempfile.TemporaryFile(mode="w+") as log:
                command = [str(args.qemu), "-M", "icom-ic7300", "-nographic",
                           "-kernel", str(args.flash), "-serial", "none", "-monitor", "none",
                           "-M", f"eeprom-image={args.eeprom}", "-nic", "none",
                           "-rtc", "base=2026-01-01T00:00:00,clock=vm",
                           "-qmp", f"pipe:{endpoint.path}"]
                if MODES[mode]:
                    command += ["-icount", MODES[mode]]
                process = subprocess.Popen(command, stdin=subprocess.DEVNULL,
                                           stdout=subprocess.DEVNULL, stderr=log)
                try:
                    yield Monitor(endpoint)
                finally:
                    process.terminate()
                    try:
                        process.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait()
                    if process.returncode not in (0, -15):
                        log.seek(0)
                        print(log.read()[-2000:], file=sys.stderr)
        finally:
            endpoint.close()


def power_on(monitor, mode):
    while not monitor.standby():
        time.sleep(0.02)
    if monitor.get("power-led", "/machine/frontpanel"):
        raise RuntimeError("EEPROM did not boot switched off")
    # Freeze the starting point so a fast, unpaced idle clock cannot advance
    # between reading it and arming the release timer.
    monitor.cmd("stop")
    guest_start = monitor.get("vclock-ms")
    monitor.cmd("qom-set", path="/machine", property="pwrk-hold-ms", value=1000)
    wall_start = time.monotonic()
    monitor.deadline = wall_start + 20
    monitor.cmd("cont")
    led_seen = None
    while True:
        led = monitor.get("power-led", "/machine/frontpanel")
        held = monitor.get("pwrk-pressed")
        remaining = monitor.get("pwrk-hold-ms")
        guest = (monitor.get("vclock-ms") - guest_start) / 1000
        wall = time.monotonic() - wall_start
        if led and led_seen is None:
            led_seen = (guest, wall)
        if guest > 10 or wall >= 20:
            raise RuntimeError(f"POWER timeout: guest={guest:.3f}s wall={wall:.3f}s "
                               f"LED={led} pressed={held} hold-ms={remaining}")
        if led_seen and not held and remaining == 0:
            print(f"PASS {mode}: LED by {led_seen[0]:.3f}s guest / "
                  f"{led_seen[1]:.3f}s wall; POWER released", flush=True)
            return guest_start
        # Leave enough time for one last status read before the wall limit.
        if wall > 19.8:
            raise RuntimeError(f"POWER timeout: guest={guest:.3f}s wall={wall:.3f}s "
                               f"LED={led} pressed={held} hold-ms={remaining}")
        time.sleep(0.02)


def pacing(monitor, guest_start, seconds):
    monitor.deadline = time.monotonic() + 90
    while monitor.get("vclock-ms") - guest_start < 20_000:
        time.sleep(0.1)
    if not monitor.get("power-led", "/machine/frontpanel"):
        raise RuntimeError("power LED went out during boot")
    if monitor.read_u32(0xFCFF770C) == 0:  # VDC50 GR2_FLM2, LCD plane
        raise RuntimeError("LCD plane is not configured after boot")
    if monitor.read_u32(OSTM0_CMP) != 32_000:
        raise RuntimeError("OSTM0 is not configured for the running RTOS")

    # Guest time is the machine's virtual clock. This read OSTM0's CNT until December 2026,
    # as if it counted up forever; it is the RTOS tick in interval mode, counting down and
    # reloading every millisecond (hw/rza1/ostm.c), so a difference of two reads is noise.
    def sample():
        before = time.monotonic()
        guest_ms = monitor.get("vclock-ms")
        after = time.monotonic()
        return guest_ms, (before + after) / 2

    start_ms, start_wall = sample()
    end = start_wall + seconds
    while time.monotonic() < end:
        time.sleep(min(0.25, max(0, end - time.monotonic())))
    end_ms, end_wall = sample()
    guest = (end_ms - start_ms) / 1000
    wall = end_wall - start_wall
    ratio = guest / wall
    print(f"PACING align: {guest:.3f}s guest / {wall:.6f}s wall = "
          f"{ratio:.6f} guest s/wall s", flush=True)
    if not 0.95 <= ratio <= 1.05:
        raise RuntimeError("align pacing outside 0.95..1.05")
    if not monitor.get("power-led", "/machine/frontpanel"):
        raise RuntimeError("power LED went out during pacing measurement")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qemu", type=Path,
                        default=REPO / "qemu/qemu-src/build/qemu-system-arm")
    parser.add_argument("--flash", type=Path, default=MACHINE / "flash.bin")
    parser.add_argument("--eeprom", type=Path,
                        default=MACHINE / "riic2_eeprom_pwrk_test.img")
    parser.add_argument("--mode", choices=["all", *MODES], default="all")
    parser.add_argument("--pacing-seconds", type=float, default=30,
                        help="align pacing interval, 0 to skip (default: 30 wall seconds)")
    args = parser.parse_args()
    if not 0 <= args.pacing_seconds <= 60:
        parser.error("--pacing-seconds must be between 0 and 60")
    for path in (args.qemu, args.flash, args.eeprom):
        if not path.is_file():
            parser.error(f"missing {path}")
    if args.eeprom.read_bytes()[0x3E00] & 0x80:
        parser.error("EEPROM power bit must be clear")
    failed = False
    for mode in MODES if args.mode == "all" else [args.mode]:
        try:
            with boot(args, mode) as monitor:
                guest_start = power_on(monitor, mode)
                if mode == "align" and args.pacing_seconds:
                    pacing(monitor, guest_start, args.pacing_seconds)
        except (OSError, RuntimeError, ValueError) as error:
            print(f"FAIL {mode}: {error}", flush=True)
            failed = True
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
