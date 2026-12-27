#!/usr/bin/env python3
"""Boot ic9700, optionally press the power key, and log writes to RAM addresses.

Prints the PC, the value and LR of every write that hits a watched address,
for answering "who sets this flag?" without a static call-graph hunt. Uses
jeskko's raw-RSP client (machines/ic7300/tools/gdbrsp.py) and QEMU's
gdbstub watchpoints on a free port.

Usage: watch.py ADDR[,b:ADDR,r:ADDR[:LEN]...] [--until S] [--press T[:HOLD]] [--env K=V ...]
"""
from __future__ import annotations

import argparse
import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

WT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(WT / "machines/ic7300/tools"))
from gdbrsp import GdbRsp  # noqa: E402
from screenshot import qmp_cmd  # noqa: E402
from vdc5_framebuffer_peek import qmp_open  # noqa: E402

QEMU = WT / "qemu/qemu-src/build/qemu-system-arm"
FLASH = Path.home() / "icom-emu/private/ic9700/flash.bin"
# IC9700_OUT=dir gives a run its own directory, so several can run at once.
OUT = Path(os.environ.get("IC9700_OUT", WT / "scratch/watch"))


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("addrs")
    ap.add_argument("--until", type=float, default=90)
    ap.add_argument("--press", default="")
    ap.add_argument("--env", action="append", default=[])
    ap.add_argument("--max", type=int, default=40)
    ap.add_argument("--extra", default="", help="extra QEMU args")
    ap.add_argument("--front-cpu", action="store_true",
                    help="answer the front CPU on SCIF4 (front_cpu.py), to reach the main screen")
    ap.add_argument("--front-send", action="append", default=[],
                    help="T:REG:HEX, write front register REG at T seconds (needs --front-cpu)")
    ap.add_argument("--arm-at", type=float, default=0,
                    help="run freely until S seconds, then set the watchpoints")
    a = ap.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    sock = OUT / "qmp.sock"
    sock.unlink(missing_ok=True)
    port = free_port()
    fsock = OUT / "scif4.sock"
    fsock.unlink(missing_ok=True)
    serials = ["-serial", "null"]
    if a.front_cpu:
        serials += ["-serial", "null"] * 3 + ["-serial", f"unix:{fsock},server,nowait"]
    env = dict(os.environ, **dict(e.split("=", 1) for e in a.env))
    p = subprocess.Popen(
        ["systemd-run", "--user", "--scope", "-q", "-p", "MemoryMax=8G",
         # front-cpu=external: SCIF4 is answered (or not) by front_cpu.py as before.
         str(QEMU), "-M", "icom-ic9700,front-cpu=external", "-nographic", "-kernel", str(FLASH),
         "-icount", "shift=1,sleep=off", *serials, "-monitor", "none", *a.extra.split(),
         "-qmp", f"unix:{sock},server,nowait", "-gdb", f"tcp:127.0.0.1:{port}", "-S"],
        env=env, stdout=subprocess.DEVNULL, stderr=open(OUT / "stderr.log", "w"))
    time.sleep(1.0)
    q = qmp_open(str(sock))
    t0 = time.time()
    if a.front_cpu:
        from front_cpu import FrontCPU
        front = FrontCPU(str(fsock), log=lambda *x: None)
        front.start()
        for item in a.front_send:
            at, reg, val = item.split(":")

            def later(at=float(at), reg=int(reg, 16), val=bytes.fromhex(val)):
                time.sleep(max(0, at - (time.time() - t0)))
                front.set_regs(reg, val)
                print(f"[{time.time() - t0:5.1f}] front reg {reg:02x} = {val.hex()}", flush=True)
            threading.Thread(target=later, daemon=True).start()
    g = GdbRsp(port=port)
    g.handshake()
    # "b:ADDR" entries are breakpoints (log r0-r2, lr), "r:ADDR[:LEN]" read
    # watchpoints over LEN bytes (default 1), the rest write watchpoints
    items = a.addrs.split(",")
    brks = [int(x[2:], 16) for x in items if x.startswith("b:")]
    rds = [(int(x.split(":")[1], 16), int(x.split(":")[2], 16) if x.count(":") > 1 else 1)
           for x in items if x.startswith("r:")]
    addrs = [int(x, 16) for x in items if not x[:2] in ("b:", "r:")]

    def arm(on: bool):
        for ad in addrs:
            (g.set_watchpoint if on else g.remove_watchpoint)(ad, 1)
        for ad, n in rds:
            (g.set_watchpoint if on else g.remove_watchpoint)(ad, n, kind=3)
        for ad in brks:
            (g.set_breakpoint if on else g.remove_breakpoint)(ad)
    if a.press:
        at, _, hold = a.press.partition(":")

        def press():
            time.sleep(max(0, float(at) - (time.time() - t0)))
            qmp_cmd(q, "qom-set", path="/machine", property="pwrk-pressed", value=True)
            print(f"[{time.time() - t0:5.1f}] power key down", flush=True)
            time.sleep(float(hold or 2))
            qmp_cmd(q, "qom-set", path="/machine", property="pwrk-pressed", value=False)
            print(f"[{time.time() - t0:5.1f}] power key up", flush=True)
        threading.Thread(target=press, daemon=True).start()
    if a.arm_at:
        g.cont()
        time.sleep(a.arm_at)
        g.interrupt()
        g.wait_stop(timeout=5)
    arm(True)
    hits = 0
    while time.time() - t0 < a.until and hits < a.max:
        g.cont()
        try:
            stop = g.wait_stop(timeout=max(0.1, a.until - (time.time() - t0)))
        except Exception:
            break
        r = g.read_registers()
        vals = " ".join(f"{ad:08x}={g.read_memory(ad, 1)[0]:02x}" for ad in addrs)
        vals += f" r0={r['r0']:x} r1={r['r1']:x} r2={r['r2']:x}"
        print(f"[{time.time() - t0:5.1f}] {stop[:40]:40} pc={r['r15']:08x} lr={r['r14']:08x} {vals}",
              flush=True)
        hits += 1
        # QEMU stops before the store retires; step over it with the
        # watchpoints removed or the same store reports again forever.
        arm(False)
        g.step()
        arm(True)
    try:
        g.close()
    finally:
        # systemd-run --scope execs QEMU in place, so this is QEMU itself;
        # kill hard, a gdb-attached QEMU can ignore SIGTERM while stopped.
        p.kill()
        p.wait(timeout=10)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
