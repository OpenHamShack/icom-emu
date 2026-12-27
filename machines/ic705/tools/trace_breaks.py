#!/usr/bin/env python3
"""Boot the IC-705 image under the gdbstub and log every hit on a set of breakpoints, in order.

Most bring-up questions are "which of these runs first, and with what arguments": does the
version check run before or after the identity queries, what does the firmware pass to a
function, how often does a path run. This answers them in one run instead of a hand-driven gdb
session. Each hit prints the virtual time, the address, LR and r0-r3; an optional memory read
per breakpoint ("ADDR:MEMADDR:LEN") shows a buffer as the function sees it.

Usage: trace_breaks.py --secs 60 0x200799d8 0x201195b0 --mem 0x200799d8:0x203e1b30:0x40
Each breakpoint stops logging (and is removed) after --max hits so a hot path cannot flood it.
"""

from __future__ import annotations

import argparse
import re
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve()
sys.path.insert(0, str(HERE.parents[2] / "ic7300" / "tools"))
from gdbrsp import GdbRsp  # noqa: E402

import probe_boot  # noqa: E402  (same directory: QEMU path and private dir)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("breaks", nargs="*", help="breakpoint addresses")
    ap.add_argument("--watch", action="append", default=[],
                    help="ADDR[:LEN] write watchpoint; each hit logs PC and the new bytes")
    ap.add_argument("--secs", type=float, default=60, help="host seconds to run")
    ap.add_argument("--max", type=int, default=20, help="hits logged per breakpoint")
    ap.add_argument("--mem", action="append", default=[], help="BREAK:ADDR:LEN memory to dump on a hit")
    ap.add_argument("--flash", type=Path, default=probe_boot.PRIVATE / "flash.bin",
                    help="flash image; a build_flash.py --out-dir flash.bin also brings its "
                         "fpga-flash.bin and chip versions (info.json), as in probe_boot.py")
    ap.add_argument("--extra", default="")
    ap.add_argument("--log", type=Path, help="QEMU's stderr (RZA1H_DEBUG output) goes here")
    ap.add_argument("--until-vms", type=int, default=0,
                    help="stop once the guest clock reaches this many ms (--secs still caps "
                         "the wall-clock time)")
    ap.add_argument("--from-vms", type=int, default=0,
                    help="arm the breakpoints and watchpoints only once the guest clock reaches "
                         "this many ms, so a trace of something done at the main screen is not "
                         "used up by the boot")
    ap.add_argument("--at-vms", action="append", default=[],
                    help="MS:HMP-COMMAND run over QMP once the guest clock reaches MS, e.g. "
                         "'34500:qom-set /machine ptt true', to trace what an input does; "
                         "'MS:poke ADDR HEXBYTES' writes guest memory instead (over gdb), to "
                         "see what a setting does without finding its menu")
    a = ap.parse_args()

    brks = [int(b, 0) for b in a.breaks]
    mems: dict[int, list[tuple[int, int]]] = {}
    for m in a.mem:
        b, addr, n = (int(x, 0) for x in m.split(":"))
        mems.setdefault(b, []).append((addr, n))

    qemu = next(p for p in probe_boot.QEMU_CANDIDATES if p.exists())
    fpga = a.flash.parent / "fpga-flash.bin"
    port = free_port()
    qmp_sock = Path(tempfile.mkdtemp(prefix="tb")) / "qmp"
    at_vms = sorted((int(t), line) for t, _, line in (x.partition(":") for x in a.at_vms))
    cmd = [str(qemu), "-M", "icom-ic705", "-display", "none",
           "-kernel", str(a.flash),
           "-serial", "none", "-monitor", "none", "-gdb", f"tcp:127.0.0.1:{port}", "-S",
           "-qmp", f"unix:{qmp_sock},server,nowait",
           *probe_boot.board_args(fpga_flash=fpga if fpga.exists() else None, flash=a.flash),
           *a.extra.split()]
    proc = subprocess.Popen(["systemd-run", "--user", "--scope", "-q", "-p", "MemoryMax=8G", *cmd],
                            stdout=subprocess.DEVNULL,
                            stderr=open(a.log, "w") if a.log else subprocess.DEVNULL)
    try:
        for _ in range(100):
            try:
                g = GdbRsp(port=port, timeout=a.secs + 5)
                break
            except OSError:
                time.sleep(0.1)
        g.handshake()
        q = probe_boot.Qmp(qmp_sock)
        hits = {b: 0 for b in brks}
        watches = {}
        for w in a.watch:
            addr, _, n = w.partition(":")
            watches[int(addr, 0)] = int(n or "1", 0)
            hits[int(addr, 0)] = 0

        def arm():
            for b in brks:
                g.set_breakpoint(b)
            for w, n in watches.items():
                g.set_watchpoint(w, n)

        def vms():
            return q.cmd("qom-get", path="/machine", property="vclock-ms").get("return", 0)

        def run_due():
            now = vms()
            while at_vms and now >= at_vms[0][0]:
                t, line = at_vms.pop(0)
                if line.startswith("poke "):
                    _, addr, data = line.split()
                    g.interrupt()
                    g.wait_stop()
                    g.write_memory(int(addr, 0), bytes.fromhex(data))
                    g.cont()
                    print(f"at {now} ms poke {addr} {data}", flush=True)
                    continue
                print(f"at {now} ms hmp> {line}\n{q.hmp(line)}", end="", flush=True)
            return now

        end = time.time() + a.secs
        armed = not a.from_vms
        if armed:
            arm()
        else:
            # Run unarmed until the guest clock passes --from-vms, then stop it and arm.
            g.cont()
            while time.time() < end and run_due() < a.from_vms:
                time.sleep(0.2)
            g.interrupt()
            g.wait_stop()
            print(f"armed at {vms()} ms", flush=True)
            arm()
        last = None
        while time.time() < end and any(n < a.max for n in hits.values()):
            # QEMU stops again at once on a breakpoint it is resumed from, so step past it with
            # the breakpoint lifted first.
            if last is not None and hits[last] < a.max:
                g.remove_breakpoint(last)
                g.step()
                g.set_breakpoint(last)
            g.cont()
            # Wait in short slices so --at-vms commands go in on time while the guest runs.
            g.last_stop = None
            while time.time() < end:
                try:
                    g.last_stop = g.wait_stop(timeout=0.25)
                    break
                except (socket.timeout, TimeoutError):
                    if run_due() >= (a.until_vms or 1 << 62):
                        end = 0
                        break
            if g.last_stop is None:
                g.interrupt()
                g.wait_stop()
                break
            r = g.read_registers()
            pc = r["r15"]
            wm = re.search(r"watch:([0-9a-f]+);", g.last_stop or "")
            if wm:
                waddr = int(wm.group(1), 16)
                waddr = next((w for w in watches if w <= waddr < w + watches[w]), waddr)
                if waddr in watches:
                    hits[waddr] += 1
                    print(f"W{hits[waddr]:<3d} {waddr:08x} written by pc={pc:08x} lr={r['r14']:08x} "
                          f"now {g.read_memory(waddr, watches[waddr]).hex(' ')}", flush=True)
                    # Step the store's instruction with the watchpoint lifted, or it fires again.
                    g.remove_watchpoint(waddr, watches[waddr])
                    g.step()
                    if hits[waddr] < a.max:
                        g.set_watchpoint(waddr, watches[waddr])
                    last = None
                    continue
            if pc not in hits:
                print(f"stop at {pc:08x} (not a breakpoint)")
                continue
            hits[pc] += 1
            last = pc
            print(f"#{hits[pc]:<3d} {pc:08x} vt={vms()} lr={r['r14']:08x} "
                  f"r0={r['r0']:08x} r1={r['r1']:08x} r2={r['r2']:08x} r3={r['r3']:08x} "
                  f"r4={r['r4']:08x} r5={r['r5']:08x} r6={r['r6']:08x} r7={r['r7']:08x}", flush=True)
            for addr, n in mems.get(pc, []):
                print(f"     [{addr:08x}] {g.read_memory(addr, n).hex(' ')}")
            if hits[pc] >= a.max:
                g.remove_breakpoint(pc)
        print("hits:", {f"{b:08x}": n for b, n in hits.items()})
    finally:
        proc.kill()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
