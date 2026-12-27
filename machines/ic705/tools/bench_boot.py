#!/usr/bin/env python3
"""Boot the IC-705 N times and report how long each took to reach the main screen.

Built 2026-11-22 for the boot-speed work (notes/bring-up.md, "Boot speed"). Each run starts
QEMU headless exactly as probe_boot.py does (same board_args, so the same -icount and FPGA
flash), then every --poll seconds takes a screendump and compares it with a reference picture
of the main screen. The first match is "time to main screen", in host seconds and in virtual
(guest) seconds. A run that has not matched by --timeout counts as a failure, and its last
screen is kept so the failure can be looked at (an error dialog, a stuck splash).

Why a screenshot and not a RAM marker: what counts as "booted" is "the main screen with no
error dialog on it", and the error dialogs ("sub CPU not operating normally" and friends) are
drawn over an otherwise finished main screen. Only the picture tells those apart without
knowing every dialog's flag. The comparison skips the clock (top right) and allows a small
fraction of differing pixels, so a minute ticking over or a meter flicker is not a miss.

Virtual time comes from HMP "info jit": under -icount it prints "Host - Guest clock", the
gap between the host clock since start and the instruction-counted clock, so guest time is
host time minus that gap. It is the only guest clock QEMU exposes without a device model.

The reference is firmware output, so it lives in private/ic705/bench/, not in the repo.
Make it once from a boot known to be good:
    bench_boot.py --make-ref --timeout 150
Then:
    bench_boot.py --runs 5                              # current defaults
    bench_boot.py --runs 5 --icount shift=1             # try another -icount
    bench_boot.py --runs 5 --qemu /path/qemu-system-arm # A/B against another build
    bench_boot.py --runs 5 --extra '-d nochain'         # anything else for QEMU

Output: one line per poll with -v, a line per run, then a summary and a RESULT json line.
Each run reports wall time, virtual time and QEMU's own CPU time to the match; on a shared,
busy host compare CPU times, since wall time also measures everyone else's load.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import socket
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent))
import probe_boot  # noqa: E402  (QEMU path, private dir, board args)

REF = probe_boot.PRIVATE / "bench" / "main-screen.png"
# Rows/columns left out of the comparison: the clock in the top-right corner.
CLOCK_BOX = (slice(0, 22), slice(340, 420))


class Qmp(probe_boot.Qmp):
    def virtual_s(self, host_s: float) -> float | None:
        m = re.search(r"Host - Guest clock\s+(-?\d+) ms", self.hmp("info jit"))
        return None if m is None else host_s - int(m.group(1)) / 1000


def cpu_s(pid: int) -> float | None:
    """QEMU's own CPU time (user + system). systemd-run --scope execs QEMU in place, so the
    Popen pid is QEMU's. On a host this busy, CPU time is the steadier number: wall time
    swings 2-3x with the load from other sessions, CPU time much less."""
    try:
        f = open(f"/proc/{pid}/stat").read().rsplit(")", 1)[1].split()
        return (int(f[11]) + int(f[12])) / os.sysconf("SC_CLK_TCK")
    except (OSError, IndexError, ValueError):
        return None


def load(path: Path) -> np.ndarray:
    return np.asarray(Image.open(path).convert("RGB")).astype(np.int16)


def diff_fraction(a: np.ndarray, b: np.ndarray) -> float:
    if a.shape != b.shape:
        return 1.0
    d = np.abs(a - b).max(axis=2) > 24
    d[CLOCK_BOX] = False
    return float(d.mean())


def board_args(icount: str | None) -> list[str]:
    args = probe_boot.board_args()
    if icount is not None:
        i = args.index("-icount")
        if icount == "none":
            del args[i:i + 2]
        else:
            args[i + 1] = icount
    return args


def one_run(a, ref: np.ndarray | None, tmp: Path, n: int) -> dict:
    qemu = a.qemu or next(p for p in probe_boot.QEMU_CANDIDATES if p.exists())
    sock = tmp / f"qmp{n}.sock"
    shot = tmp / f"screen{n}.ppm"
    cmd = [str(qemu), "-M", "icom-ic705", "-display", "none", "-kernel", str(a.flash),
           "-serial", "none", "-monitor", "none", "-qmp", f"unix:{sock},server,nowait",
           *board_args(a.icount), *shlex.split(a.extra)]
    t0 = time.time()
    proc = subprocess.Popen(["systemd-run", "--user", "--scope", "-q", "-p", "MemoryMax=8G", *cmd],
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=open(tmp / f"stderr{n}", "w"))
    res = {"run": n, "ok": False, "host_s": None, "virt_s": None, "cpu_s": None}
    try:
        q = Qmp(sock)
        frac = 1.0
        while time.time() - t0 < a.timeout and proc.poll() is None:
            time.sleep(a.poll)
            now = time.time() - t0
            virt = q.virtual_s(now)
            if ref is None:
                continue
            q.cmd("screendump", filename=str(shot))
            frac = diff_fraction(load(shot), ref)
            if a.verbose:
                print(f"  run {n} host {now:6.1f}s virt {virt if virt is None else round(virt, 2)}s "
                      f"diff {frac:.4f}", flush=True)
            if frac <= a.threshold:
                cpu = cpu_s(proc.pid)
                res.update(ok=True, host_s=round(now, 1),
                           virt_s=None if virt is None else round(virt, 2),
                           cpu_s=None if cpu is None else round(cpu, 1))
                break
        if ref is None:
            REF.parent.mkdir(parents=True, exist_ok=True)
            q.cmd("screendump", filename=str(shot))
            Image.open(shot).save(REF)
            res.update(ok=True, host_s=round(time.time() - t0, 1),
                       virt_s=q.virtual_s(time.time() - t0))
            print(f"reference written: {REF}")
        elif not res["ok"] and shot.exists():
            keep = probe_boot.PRIVATE / "bench" / f"fail-{time.strftime('%Y%m%d-%H%M%S')}-{n}.png"
            keep.parent.mkdir(parents=True, exist_ok=True)
            Image.open(shot).save(keep)
            res["last_diff"], res["last_screen"] = round(frac, 4), str(keep)
        q.cmd("quit")
    finally:
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
    return res


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", type=int, default=1)
    ap.add_argument("--timeout", type=float, default=180.0, help="host seconds per run")
    ap.add_argument("--poll", type=float, default=1.0)
    ap.add_argument("--threshold", type=float, default=0.01,
                    help="largest fraction of differing pixels that still counts as a match")
    ap.add_argument("--icount", help="replace probe_boot's -icount value ('none' drops it)")
    ap.add_argument("--extra", default="", help="more QEMU arguments")
    ap.add_argument("--qemu", type=Path, help="QEMU binary (default: this worktree's build)")
    ap.add_argument("--flash", type=Path, default=probe_boot.PRIVATE / "flash.bin")
    ap.add_argument("--make-ref", action="store_true",
                    help="boot once for --timeout seconds and save the screen as the reference")
    ap.add_argument("--label", default="")
    ap.add_argument("-v", "--verbose", action="store_true")
    a = ap.parse_args()

    tmp = Path(tempfile.mkdtemp(prefix="ic705bench"))
    if a.make_ref:
        one_run(a, None, tmp, 0)
        return 0
    if not REF.exists():
        print(f"no reference at {REF}; run with --make-ref first", file=sys.stderr)
        return 2
    ref = load(REF)
    results = []
    for n in range(1, a.runs + 1):
        r = one_run(a, ref, tmp, n)
        results.append(r)
        print(f"run {n}: " + (f"main screen at host {r['host_s']}s, virtual {r['virt_s']}s, "
                              f"QEMU CPU {r['cpu_s']}s"
                              if r["ok"] else
                              f"FAILED (no match in {a.timeout:.0f}s, last diff {r.get('last_diff')}, "
                              f"screen {r.get('last_screen')})"), flush=True)
    ok = [r for r in results if r["ok"]]
    summary = {"label": a.label, "icount": a.icount, "extra": a.extra,
               "runs": len(results), "ok": len(ok),
               "host_median": statistics.median(r["host_s"] for r in ok) if ok else None,
               "host_max": max(r["host_s"] for r in ok) if ok else None,
               "cpu_median": statistics.median(r["cpu_s"] for r in ok)
               if ok and all(r["cpu_s"] is not None for r in ok) else None,
               "virt_median": statistics.median(r["virt_s"] for r in ok if r["virt_s"] is not None)
               if ok and all(r["virt_s"] is not None for r in ok) else None,
               "results": results}
    print(f"{len(ok)}/{len(results)} reached the main screen; host median "
          f"{summary['host_median']}s, max {summary['host_max']}s; QEMU CPU median "
          f"{summary['cpu_median']}s; virtual median "
          f"{summary['virt_median']}s")
    print("RESULT " + json.dumps(summary))
    return 0 if len(ok) == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
