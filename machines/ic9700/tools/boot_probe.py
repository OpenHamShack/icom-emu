#!/usr/bin/env python3
"""Boot the ic9700 flash image headless for N seconds and report where it is.

Exploration aid for bring-up: samples the PC through QMP every second, then
summarises the -d unimp log by device and offset so the next missing
peripheral is obvious without reading millions of log lines. Runs QEMU
under a systemd scope with an 8 GiB cap, per the machine's house rules.

Usage: boot_probe.py [seconds] [--power-on] [--pulse PROP@T[:HOLD]] [--xp ADDR:N]
                    [--env K=V ...] [--qemu PATH] [--flash PATH]
Typical: boot_probe.py 100 --power-on --front-cpu
"""
from __future__ import annotations

import argparse
import builtins
import collections
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

WT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(WT / "machines/ic7300/tools"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
# Reuse jeskko's QMP and VDC5 plane decoding rather than a second copy.
from screenshot import qmp_cmd, hmp, read_u32, grab, VDC_FMT, LCD_H  # noqa: E402
from vdc5_framebuffer_peek import PLANES, VDC50_BASE, qmp_open  # noqa: E402
QEMU = WT / "qemu/qemu-src/build/qemu-system-arm"
FLASH = Path.home() / "icom-emu/private/ic9700/flash.bin"
# IC9700_OUT=dir gives a run its own directory, so several can run at once.
OUT = Path(os.environ.get("IC9700_OUT", WT / "scratch/probe"))


class Tee:
    """Print and also keep the report in OUT/report.txt for later reading."""
    def __init__(self, path):
        self.f = open(path, "w")

    def __call__(self, *a):
        line = " ".join(str(x) for x in a)
        builtins.print(line)
        self.f.write(line + "\n")
        self.f.flush()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("seconds", type=int, nargs="?", default=30)
    ap.add_argument("--env", action="append", default=[])
    ap.add_argument("--qemu", default=str(QEMU))
    ap.add_argument("--flash", default=str(FLASH))
    ap.add_argument("--extra", default="", help="extra QEMU args")
    ap.add_argument("--xp", action="append", default=[],
                    help="ADDR:WORDS physical memory to dump after stopping")
    ap.add_argument("--front-cpu", action="store_true",
                    help="put SCIF4 on a socket and answer it with tools/front_cpu.py")
    ap.add_argument("--builtin-front", action="store_true",
                    help="use the built-in front unit (hw/ic9700_front.c) with an fpctl socket, "
                         "as panel.py and the apps do, and check it answers `status` at the end")
    ap.add_argument("--power-on", action="store_true",
                    help="hold the power key for 4 s once the firmware sits in its "
                         "power-off WFI (PC 0x20068c1c, see notes/bring-up.md gate 4)")
    ap.add_argument("--pulse", action="append", default=[],
                    help="PROP@T[:HOLD]: set /machine bool PROP true at T s, false HOLD s (0.3) later "
                         "(pwrk-pressed = 7300 power key on IRQ7; civ-bus-busy drives IRQ3)")
    a = ap.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    for old in OUT.glob("*.png"):     # never mistake a stale capture for this run's
        old.unlink()
    global print
    print = Tee(OUT / "report.txt")
    log, sock = OUT / "unimp.log", OUT / "qmp.sock"
    sock.unlink(missing_ok=True)
    env = dict(os.environ, RZA1H_DEBUG="cs2")
    env.update(e.split("=", 1) for e in a.env)
    argv = ["systemd-run", "--user", "--scope", "-q", "-p", "MemoryMax=8G",
            # front-cpu=external: SCIF4 stays on the -serial below and --front-cpu answers it
            # with front_cpu.py, as this tool always has, so boot regressions keep their
            # baseline. Without it nothing answers, as before; the built-in front unit
            # (hw/ic9700_front.c) is what panel.py and the apps use.
            a.qemu, "-M", "icom-ic9700" + ("" if a.builtin_front else ",front-cpu=external"),
            "-nographic", "-kernel", a.flash,
            "-icount", "shift=1,sleep=off", "-serial", "null",
            "-d", "unimp,guest_errors", "-D", str(log),
            "-qmp", f"unix:{sock},server,nowait"]
    fcpu_sock = OUT / "scif4.sock"
    fpctl_sock = OUT / "fpctl.sock"
    if a.builtin_front:
        fpctl_sock.unlink(missing_ok=True)
        argv += ["-chardev", f"socket,id=fpctl,path={fpctl_sock},server=on,wait=off"]
        a.fpctl_sock = fpctl_sock
    if a.front_cpu:
        fcpu_sock.unlink(missing_ok=True)
        argv += ["-serial", "null", "-serial", "null", "-serial", "null",
                 "-serial", f"unix:{fcpu_sock},server,nowait"]
    argv += a.extra.split()
    p = subprocess.Popen(argv, env=env, stdout=open(OUT / "stdout.log", "w"),
                         stderr=subprocess.STDOUT)
    try:
        return probe(a, p, sock, log)
    finally:
        # A crashed probe used to leave QEMU running and writing into the next
        # run's log; always take it down.
        if p.poll() is None:
            p.terminate()
            try:
                p.wait(timeout=10)
            except subprocess.TimeoutExpired:
                p.kill()


def power_state(s) -> int:
    """main's power state byte (bring-up.md gate 5): 3 in power-off standby."""
    m = re.search(r":\s*0x([0-9a-f]+)", hmp(s, "xp /1xb 0x2041039a"))
    return int(m.group(1), 16) if m else -1


def probe(a, p, sock, log) -> int:
    time.sleep(1.0)
    if p.poll() is not None:
        raise SystemExit("QEMU exited at startup: " + (OUT / "stdout.log").read_text()[-500:])
    if a.front_cpu:
        from front_cpu import FrontCPU
        FrontCPU(str(OUT / "scif4.sock"), log=print).start()
    s = qmp_open(str(sock))
    pcs = []
    for t in range(1, a.seconds + 1):
        time.sleep(1)
        for spec in a.pulse:  # non-blocking, so PC sampling continues while held
            prop, when = spec.split("@")
            at, _, hold = when.partition(":")
            at, hold = float(at), float(hold or 1)
            if t - 1 < at <= t:
                qmp_cmd(s, "qom-set", path="/machine", property=prop, value=True)
                print(f"{prop} on at ~{t}s")
            if t - 1 < at + hold <= t:
                qmp_cmd(s, "qom-set", path="/machine", property=prop, value=False)
                print(f"{prop} off at ~{t}s")
        m = re.search(r"R15=([0-9a-f]+)", hmp(s, "info registers"))
        pcs.append(m.group(1) if m else "?")
        if a.power_on and pcs[-2:] == ["20068c1c"] * 2:
            a.power_on = False
            # Hold until main's power state (0x2041039a, 3 = standby) changes: its IRQ5
            # handler wants the key still low 90 ms after it runs, and how long after
            # the press it runs depends on host load (a 4 s timed hold once missed in
            # the regression check). Retried, as panel.py does.
            for attempt in range(5):
                qmp_cmd(s, "qom-set", path="/machine", property="pwrk-pressed", value=True)
                t0 = time.time()
                while time.time() - t0 < 8 and power_state(s) == 3:
                    time.sleep(0.05)
                qmp_cmd(s, "qom-set", path="/machine", property="pwrk-pressed", value=False)
                time.sleep(2)
                if power_state(s) != 3:
                    break
            print(f"power key pressed at ~{t}s (standby reached)")
    if a.builtin_front:
        # The built-in front unit answers its control socket: a regression boot must
        # exercise the path panel.py and the apps use, not only front_cpu.py's.
        import socket as _socket
        try:
            c = _socket.socket(_socket.AF_UNIX)
            c.settimeout(20)
            c.connect(str(a.fpctl_sock))
            c.sendall(b"status\n")
            reply = c.makefile("r").readline().strip()
            c.close()
        except OSError as e:
            reply = f"err no answer ({e})"
        print(f"fpctl status: {reply}")
    qmp_cmd(s, "stop")
    regs = hmp(s, "info registers")
    print(regs.split("PSR")[0].strip())
    for spec in a.xp:
        addr, n = spec.split(":")
        print(hmp(s, f"xp /{int(n)}wx 0x{int(addr, 16):x}").rstrip())
    for name, block in PLANES:
        flm2 = read_u32(s, VDC50_BASE + block + 0x0C)
        if not flm2:
            continue
        flm3 = read_u32(s, VDC50_BASE + block + 0x10)
        flm6 = read_u32(s, VDC50_BASE + block + 0x1C)
        fmt = VDC_FMT.get((flm6 >> 28) & 0xF)
        width = ((flm6 >> 16) & 0x7FF) + 1
        stride = (flm3 >> 16) & 0x7FFF
        print(f"{name}: FLM2=0x{flm2:08x} width={width} stride={stride} fmt={fmt}")
        if fmt and stride:
            grab(s, OUT, flm2, stride, width, LCD_H, fmt, OUT / f"lcd_{name}.png")
    qmp_cmd(s, "quit")
    p.wait(timeout=10)
    print("PC samples:", " ".join(pcs))
    devs = collections.Counter()
    first = {}
    rx = re.compile(r"^(\S+): unimplemented device (read|write)\s*\(size (\d), offset (0x[0-9a-f]+)")
    with open(log, errors="replace") as fh:
        for n, line in enumerate(fh):
            m = rx.match(line)
            key = (m.group(1), m.group(2), m.group(4)) if m else (line.split(":")[0], "", "")
            devs[key] += 1
            first.setdefault(key, n)
    print(f"{len(devs)} distinct unimp sites (device, dir, offset), first-seen order, count:")
    for k in sorted(devs, key=first.get)[-60:]:
        print(f"  {k[0]:26} {k[1]:5} {k[2]:12} x{devs[k]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
