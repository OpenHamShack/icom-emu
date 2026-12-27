#!/usr/bin/env python3
"""Run the IC-9700 emulator with its LCD on VNC, for poking at by hand.

Boots icom-ic9700 headless, serves the VDC5 screen on VNC bound to the workstation's private network address only (never 0.0.0.0: nothing here should be reachable from
the LAN or the internet), presses the power key once the firmware sits in
its power-off standby, and then stays up until killed (Ctrl-C, or SIGTERM to
this script). The front unit on SCIF4 is built into the machine
(hw/ic9700_front.c); for keys and touch use panel.py, which adds its
control socket.

Usage: run_vnc.py [--display N] [--bind ADDR] [--env K=V ...]
Then connect a VNC viewer to ADDR:590N (default 127.0.0.1:5909).
"""
from __future__ import annotations

import argparse
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
WT = HERE.parents[2]
sys.path.insert(0, str(WT / "machines/ic7300/tools"))
sys.path.insert(0, str(HERE))
from screenshot import qmp_cmd, hmp  # noqa: E402
from vdc5_framebuffer_peek import qmp_open  # noqa: E402

QEMU = WT / "qemu/qemu-src/build/qemu-system-arm"
FLASH = Path.home() / "icom-emu/private/ic9700/flash.bin"
RUN = WT / "scratch/run"
STANDBY_WFI = "20068c1c"    # notes/bring-up.md gate 4

DEFAULT_ENV = {"RZA1H_DEBUG": "none"}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--display", type=int, default=9)
    ap.add_argument("--bind", default="127.0.0.1")
    ap.add_argument("--env", action="append", default=[])
    a = ap.parse_args()
    RUN.mkdir(parents=True, exist_ok=True)
    qsock = RUN / "qmp.sock"
    qsock.unlink(missing_ok=True)
    env = dict(os.environ, **DEFAULT_ENV)
    env.update(e.split("=", 1) for e in a.env)
    argv = ["systemd-run", "--user", "--scope", "-q", "-p", "MemoryMax=8G",
            str(QEMU), "-M", "icom-ic9700", "-kernel", str(FLASH),
            "-display", "none", "-vnc", f"{a.bind}:{a.display}",
            "-icount", "shift=1",
            "-serial", "null", "-serial", "null", "-serial", "null", "-serial", "null",
            "-qmp", f"unix:{qsock},server,nowait"]
    log = open(RUN / "qemu.log", "w")
    p = subprocess.Popen(argv, env=env, stdout=log, stderr=subprocess.STDOUT)
    stop = []

    def on_term(*_):
        # Raise out of whatever sleep or QMP read is in progress, so the
        # finally below always takes QEMU down with us.
        stop.append(1)
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, on_term)
    try:
        time.sleep(1.0)
        s = qmp_open(str(qsock))
        print(flush=True, *[f"VNC on {a.bind}:{5900 + a.display}; waiting for standby to press power"])
        seen = 0
        while not stop and p.poll() is None:
            time.sleep(1)
            m = re.search(r"R15=([0-9a-f]+)", hmp(s, "info registers"))
            seen = seen + 1 if m and m.group(1) == STANDBY_WFI else 0
            if seen == 2:
                qmp_cmd(s, "qom-set", path="/machine", property="pwrk-pressed", value=True)
                time.sleep(4)
                qmp_cmd(s, "qom-set", path="/machine", property="pwrk-pressed", value=False)
                print("power key pressed; the radio is on", flush=True)
                break
        while not stop and p.poll() is None:
            time.sleep(1)
    except KeyboardInterrupt:
        pass
    finally:
        if p.poll() is None:
            p.terminate()
            try:
                p.wait(timeout=10)
            except subprocess.TimeoutExpired:
                p.kill()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
