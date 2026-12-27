#!/usr/bin/env python3
"""What one guest second costs: boot each Icom machine to its main screen, then idle there.

Built 2026-11-22 for the emulation-speed work (README open issue 6 in machines/ic7300). The
exact timing mode, `-icount shift=1,sleep=off`, is the only one where the firmware's 250/s UI
tick is right, and it ran at 0.1-0.3x real time because each guest second cost 3-5 host
CPU seconds. Making that cheaper needs one number that is the same on a quiet and a loaded
host, for all three radios, before and after each change: host CPU seconds per guest second.
Wall time is not it (on the workstation it swings 2-3x with the other sessions' load); QEMU's own
CPU time (/proc/PID/stat) barely moves.

Each run:
  1. boots the machine headless exactly as its own regress/bench tools do (same board
     arguments, power key, front CPU), but without their debug logging;
  2. polls once a second until the machine's main screen is up, and records QEMU's CPU
     time and the guest time at that point ("boot");
  3. stays on the main screen for --idle guest seconds (capped by --idle-wall host
     seconds) and reports CPU-s per guest-s and guest-s per wall-s ("idle"), optionally
     under `perf record` (--perf FILE; workstation only: the build host has no perf).

Guest time: under -icount, HMP "info jit" gives "Host - Guest clock", so guest = host - gap
(the 705 bench's method; no device register needed). Without -icount the virtual clock is
the host's while the VM runs, so guest time is wall time and CPU-s per guest-s is plain CPU
use: under --icount off a slow model shows as lost ticks, not as a bigger number.

Main screen, per machine (each the machine's own criterion, minus its pixel reference
where that lives only in one host's private/):
  ic7300  regress_boot.sh's main screen, by a hash with the clock blanked;
  ic705   the screen is within 1% of private/ic705/bench/main-screen.png, clock excluded
          (the 705 bench_boot.py's test);
  ic9700  the firmware's version table is filled in and the screen has >= 150 colours
          (regress_check.py's tests without the reference picture).

Usage: speed_bench.py MACHINE [--icount SPEC|off] [--runs N] [--idle S] [--qemu PATH]
                      [--extra ARGS] [--perf FILE] [--label L]
Example: speed_bench.py ic7300 --icount shift=1,sleep=off --runs 3
Prints one line per run and a RESULT json line (medians over the runs that reached the
main screen). Exit 0 if every run did.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shlex
import shutil
import signal
import socket
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import numpy as np
from PIL import Image

REPO = Path(__file__).resolve().parents[1]
QEMU = REPO / "qemu" / "qemu-src" / "build" / "qemu-system-arm"


def private(radio: str) -> Path:
    """private/ is a symlink to the main checkout's in a worktree; fall back to it."""
    p = REPO / "private" / radio
    return p if p.exists() else Path.home() / "icom-emu" / "private" / radio


class Qmp:
    def __init__(self, path: Path, timeout: float = 20):
        t0 = time.time()
        while True:
            try:
                self.s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                self.s.connect(str(path))
                break
            except OSError:
                if time.time() - t0 > timeout:
                    raise
                time.sleep(0.1)
        self.f = self.s.makefile("rwb")
        self._read()
        self.cmd("qmp_capabilities")

    def _read(self):
        while True:
            msg = json.loads(self.f.readline())
            if "event" not in msg:
                return msg

    def cmd(self, execute, **arguments):
        self.f.write((json.dumps({"execute": execute, "arguments": arguments}) + "\n").encode())
        self.f.flush()
        return self._read()

    def hmp(self, line: str) -> str:
        return self.cmd("human-monitor-command", **{"command-line": line}).get("return", "")

    def pc(self) -> int:
        m = re.search(r"R15=([0-9a-f]+)", self.hmp("info registers"))
        return int(m.group(1), 16) if m else 0

    def xp_bytes(self, addr: int, n: int) -> bytes:
        words = re.findall(r"0x([0-9a-f]{8})", self.hmp(f"xp /{(n + 3) // 4}wx 0x{addr:x}")
                           .split(":", 1)[-1])
        return b"".join(int(w, 16).to_bytes(4, "little") for w in words)[:n]

    def screen(self, path: Path) -> np.ndarray:
        self.cmd("screendump", filename=str(path))
        return np.asarray(Image.open(path).convert("RGB")).astype(np.int16)


def cpu_s(pid: int) -> float:
    f = open(f"/proc/{pid}/stat").read().rsplit(")", 1)[1].split()
    return (int(f[11]) + int(f[12])) / os.sysconf("SC_CLK_TCK")


# ---------------------------------------------------------------- machines

class Machine:
    name = ""
    icount = "shift=1,sleep=off"

    def argv(self, tmp: Path) -> tuple[list[str], dict]:
        raise NotImplementedError

    def started(self, q: Qmp, tmp: Path) -> None:
        """Called once QMP is up: press keys, start helpers."""

    def poll(self, q: Qmp, tmp: Path) -> None:
        """Called every second before the screen check (e.g. the 9700's power key)."""

    def main_screen(self, q: Qmp, tmp: Path) -> bool:
        raise NotImplementedError

    def ready(self, q: Qmp, tmp: Path) -> None:
        """Called once on the main screen, before the idle window: set the scene measured."""

    def after(self, q: Qmp, tmp: Path, res: dict, a) -> None:
        """Called at the end of the idle window: record machine-specific checks in res."""


class IC7300(Machine):
    name = "ic7300"
    HERE = REPO / "machines" / "ic7300"
    FB_ADDR, FB_SIZE = 0x20974FE0, 960 * 272     # GR2, as screenshot.py dumps it
    PWRK_WAIT_PC = 0x20029B18      # bench_boot.py: the firmware waits for the power key here

    # The main screen regress_boot.sh pins (its EXPECTED hash) with the clock blanked: the RTC
    # runs on the virtual clock from 00:00, and under sleep=off the guest clock races ahead
    # while the firmware waits for the power key, so the main screen may first show 0:00 or
    # 0:01. bench_boot.py's reference picture is no use: it is 874 pixels off since the RTC and
    # EEPROM changes of 21-22 Nov. Update this with EXPECTED when the main screen changes:
    # sha256 of the 960x272-byte GR2 dump with rows 0-21, bytes 720-839 (x 360-419) zeroed.
    MASKED_SHA = "2eeeba26b8d8ec2f693649fccd20610d6453efd4331ddcb50d90ca6869ab9172"

    def argv(self, tmp):
        img = self.HERE / "riic2_eeprom_pwrk_test.img"
        if not (self.HERE / "flash.bin").exists():
            subprocess.run([sys.executable, str(self.HERE / "tools" / "build_flash.py")],
                           check=True, stdout=subprocess.DEVNULL)
        if not img.exists():
            subprocess.run([sys.executable, str(self.HERE / "tools" / "build_riic_eeprom_image.py")],
                           check=True, stdout=subprocess.DEVNULL)
        return (["-M", "icom-ic7300", "-nographic", "-kernel", str(self.HERE / "flash.bin"),
                 "-serial", "none", "-monitor", "none", "-M", f"eeprom-image={img}",
                 "-rtc", "base=2026-01-01T00:00:00,clock=vm"], {})

    def started(self, q, tmp):
        t0 = time.time()
        while time.time() - t0 < 30 and q.pc() != self.PWRK_WAIT_PC:
            time.sleep(0.05)
        q.cmd("qom-set", path="/machine", property="pwrk-pressed", value=True)

    def main_screen(self, q, tmp):
        raw = tmp / "fb.bin"
        q.cmd("pmemsave", val=self.FB_ADDR, size=self.FB_SIZE, filename=str(raw))
        fb = bytearray(raw.read_bytes())
        for y in range(22):
            fb[y * 960 + 720:y * 960 + 840] = bytes(120)
        return hashlib.sha256(fb).hexdigest() == self.MASKED_SHA


class IC705(Machine):
    name = "ic705"
    icount = "shift=1,sleep=off"

    def __init__(self):
        self.ref = np.asarray(Image.open(private("ic705") / "bench" / "main-screen.png")
                              .convert("RGB")).astype(np.int16)

    def argv(self, tmp):
        args = ["-M", "icom-ic705", "-display", "none",
                "-kernel", str(private("ic705") / "flash.bin"),
                "-serial", "none", "-monitor", "none",
                "-rtc", "base=2026-11-21T12:00:00,clock=vm"]
        fpga = private("ic705") / "out" / "dsp.image.bin"
        if fpga.exists():
            args += ["-drive", f"if=mtd,format=raw,readonly=on,file={fpga}"]
        return args, {}

    def main_screen(self, q, tmp):
        s = q.screen(tmp / "s.ppm")
        if s.shape != self.ref.shape:
            return False
        d = np.abs(s - self.ref).max(axis=2) > 24
        d[0:22, 340:420] = False          # the clock
        return d.mean() <= 0.01


class IC9700(Machine):
    name = "ic9700"
    VERSION_TABLE, VERSION = 0x204799DC, b"2.10-E00"
    POWER_OFF_WFI, POWER_STATE = 0x20068C1C, 0x2041039A

    def argv(self, tmp):
        self.fcpu = tmp / "scif4.sock"
        self.pressed, self.pcs = False, []
        return (["-M", "icom-ic9700", "-nographic",
                 "-kernel", str(private("ic9700") / "flash.bin"),
                 "-serial", "null", "-serial", "null", "-serial", "null", "-serial", "null",
                 "-serial", f"unix:{self.fcpu},server,nowait"], {})

    def started(self, q, tmp):
        sys.path.insert(0, str(REPO / "machines" / "ic9700" / "tools"))
        from front_cpu import FrontCPU
        FrontCPU(str(self.fcpu), log=lambda *a: None).start()

    def poll(self, q, tmp):
        # boot_probe.py --power-on: hold the key once the firmware sits in its power-off WFI,
        # until the power state byte leaves standby (3).
        if self.pressed:
            return
        self.pcs.append(q.pc())
        if self.pcs[-2:] != [self.POWER_OFF_WFI] * 2:
            return
        self.pressed = True
        for _ in range(5):
            q.cmd("qom-set", path="/machine", property="pwrk-pressed", value=True)
            t0 = time.time()
            while time.time() - t0 < 8 and q.xp_bytes(self.POWER_STATE, 1) == b"\x03":
                time.sleep(0.05)
            q.cmd("qom-set", path="/machine", property="pwrk-pressed", value=False)
            time.sleep(2)
            if q.xp_bytes(self.POWER_STATE, 1) != b"\x03":
                break

    def main_screen(self, q, tmp):
        if not self.pressed or q.xp_bytes(self.VERSION_TABLE, 8) != self.VERSION:
            return False
        s = q.screen(tmp / "s.ppm")
        return len(np.unique(s.reshape(-1, 3), axis=0)) >= 150


class IC9700Std(IC9700):
    """The 9700 as panel.py runs it, which is the one whose speed matters to a user: built-in
    front unit on its fpctl socket ("power auto" presses the key), the English settings seed
    (so the main screen has the spectrum scope up and the FPGA's scope units are swept), the
    RTC on emulated time, and the audio peer's streams running (the peer is always built in;
    MAIN plays its default 1 kHz tone). Added 2026-11-23 for the 9700 speed work: the plain
    ic9700 run above boots blank EEPROMs with the external front CPU, so its main screen has
    no settings behind it, and its numbers stay comparable with the earlier matrix."""
    name = "ic9700-std"

    def argv(self, tmp):
        self.fsock = tmp / "fpctl.sock"
        self.pressed = False
        seed = private("ic9700") / "eeprom"
        drives = []
        for i in range(4):
            mine = tmp / f"eeprom{i}.bin"
            mine.write_bytes((seed / f"seed{i}.bin").read_bytes())
            drives += ["-drive", f"if=none,id=eeprom{i},format=raw,file={mine}"]
        return (["-M", "icom-ic9700", "-display", "none",
                 "-kernel", str(private("ic9700") / "flash.bin"),
                 "-rtc", "base=2026-11-23T12:00:00,clock=vm", *drives,
                 "-serial", "null", "-serial", "null", "-serial", "null", "-serial", "null",
                 "-chardev", f"socket,id=fpctl,path={self.fsock},server=on,wait=off"], {})

    def started(self, q, tmp):
        self.pcs = []

    def poll(self, q, tmp):
        # panel.py's start(): the PC parked for two samples (the power-off WFI), then the front
        # unit's "power auto" holds the key until main's power state leaves standby.
        if self.pressed:
            return
        self.pcs.append(q.pc())
        if self.pcs[-2:] != [self.POWER_OFF_WFI] * 2:
            return
        self.fpctl("power auto")
        self.pressed = True

    def fpctl(self, line: str) -> str:
        s = socket.socket(socket.AF_UNIX)
        s.connect(str(self.fsock))
        f = s.makefile("rw")
        f.write(line + "\n")
        f.flush()
        reply = f.readline().strip()
        s.close()
        return reply

    def ready(self, q, tmp):
        # Hold M.SCOPE: the full spectrum scope, both bands' sweeps (front-panel.md, key 5).
        # Its cost is the scope units' sweeps, ch1's block copies and the trace drawing.
        self.scope = self.fpctl("hold M_SCOPE")

    AUDIO_RUN = 0x204107C0       # audio-path.md: the tick pumps the SSIF handlers while != 0

    def after(self, q, tmp, res, a):
        # A speed number for this setup means nothing unless the audio pumps ran in it.
        res["audio_run"] = q.xp_bytes(self.AUDIO_RUN, 1)[0]
        res["scope"] = self.scope
        if a.shot:
            q.cmd("screendump", filename=str(Path(a.shot).resolve()), format="png")


MACHINES = {m.name: m for m in (IC7300, IC705, IC9700, IC9700Std)}


# ---------------------------------------------------------------- one run

def one_run(a, m: Machine, n: int) -> dict:
    tmp = Path(tempfile.mkdtemp(prefix="speed"))
    sock = tmp / "q.sock"
    margs, env = m.argv(tmp)
    icount = a.icount or m.icount
    cmd = [str(a.qemu), *margs, "-qmp", f"unix:{sock},server,nowait"]
    if icount != "off":
        cmd += ["-icount", icount]
    cmd += shlex.split(a.extra)
    res = {"run": n, "ok": False}
    t0 = time.time()
    proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=open(tmp / "stderr", "w"), env=dict(os.environ, **env))

    def guest(q, host_s):
        if icount == "off":
            return host_s
        m_ = re.search(r"Host - Guest clock\s+(-?\d+) ms", q.hmp("info jit"))
        return host_s - int(m_.group(1)) / 1000 if m_ else None

    perf = None
    try:
        q = Qmp(sock)
        m.started(q, tmp)
        while time.time() - t0 < a.timeout and proc.poll() is None:
            time.sleep(1)
            m.poll(q, tmp)
            hit = m.main_screen(q, tmp)
            if a.verbose:
                now = time.time() - t0
                print(f"  wall {now:6.1f} guest {guest(q, now)} cpu {cpu_s(proc.pid):.1f} "
                      f"main screen {hit}", flush=True)
            if hit:
                now = time.time() - t0
                res.update(ok=True, boot_wall=round(now, 1), boot_guest=round(guest(q, now), 2),
                           boot_cpu=round(cpu_s(proc.pid), 1))
                break
        if res["ok"]:
            m.ready(q, tmp)
        if not res["ok"]:
            res["stderr"] = (tmp / "stderr").read_text()[-300:]
            return res
        if a.perf:
            what = ["-e", a.perf_event] if a.perf_event else ["-g", "-F", "999"]
            perf = subprocess.Popen(["sudo", "-n", "perf", "record", *what,
                                     "-p", str(proc.pid), "-o", a.perf],
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        elif a.insns or a.perf_stat:
            events = ",".join(filter(None, ["instructions" if a.insns else "", a.perf_stat or ""]))
            perf = subprocess.Popen(["sudo", "-n", "perf", "stat", "-x", ",", "-e", events,
                                     "-p", str(proc.pid)],
                                    stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
        w0, c0 = time.time() - t0, cpu_s(proc.pid)
        g0 = guest(q, w0)
        while True:
            time.sleep(1)
            w1 = time.time() - t0
            g1 = guest(q, w1)
            if g1 - g0 >= a.idle or w1 - w0 >= a.idle_wall:
                break
        c1 = cpu_s(proc.pid)
        if perf:
            perf.send_signal(signal.SIGINT)
            _, err = perf.communicate(timeout=60)
            if a.insns and not a.perf:
                n = next((ln.split(",")[0] for ln in (err or "").splitlines()
                          if ",instructions" in ln), "")
                if n.isdigit():
                    res["ginsn_per_guest"] = round(int(n) / 1e9 / (g1 - g0), 3)
            if a.perf_stat and not a.perf:
                # Per guest second, so runs of different lengths and speeds compare.
                for ln in (err or "").splitlines():
                    f = ln.split(",")
                    if len(f) > 2 and f[0].isdigit() and f[2] != "instructions":
                        res.setdefault("per_guest_s", {})[f[2]] = round(int(f[0]) / (g1 - g0))
        res.update(idle_guest=round(g1 - g0, 2), idle_wall=round(w1 - w0, 1),
                   cpu_per_guest=round((c1 - c0) / (g1 - g0), 3),
                   realtime=round((g1 - g0) / (w1 - w0), 3))
        m.after(q, tmp, res, a)
        q.cmd("quit")
    finally:
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
        shutil.rmtree(tmp, ignore_errors=True)
    return res


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("machine", choices=sorted(MACHINES))
    ap.add_argument("--icount", help="-icount value, or 'off' (default: shift=1,sleep=off)")
    ap.add_argument("--runs", type=int, default=1)
    ap.add_argument("--idle", type=float, default=20.0, help="guest seconds on the main screen")
    ap.add_argument("--idle-wall", type=float, default=120.0, help="host-second cap on --idle")
    ap.add_argument("--timeout", type=float, default=400.0, help="host seconds to the main screen")
    ap.add_argument("--qemu", type=Path, default=QEMU)
    ap.add_argument("--extra", default="", help="more QEMU arguments")
    ap.add_argument("--perf", help="perf record the idle window into this file (needs sudo)")
    ap.add_argument("--insns", action="store_true",
                    help="also count host instructions in the idle window (perf stat, needs sudo):"
                         " unlike CPU time, the count hardly moves with the host's load")
    ap.add_argument("--shot", help="ic9700-std: save the screen at the end of the idle window (PNG)")
    ap.add_argument("--perf-event", help="with --perf: record this event (e.g. a uprobe) instead "
                    "of sampling the call graph")
    ap.add_argument("--perf-stat", help="also count these perf events (e.g. uprobes made with "
                    "perf probe on qemu-system-arm) in the idle window, per guest second")
    ap.add_argument("--label", default="")
    ap.add_argument("-v", "--verbose", action="store_true")
    a = ap.parse_args()
    m = MACHINES[a.machine]()
    results = []
    for n in range(1, a.runs + 1):
        r = one_run(a, m, n)
        results.append(r)
        print(f"run {n}: " + (
            f"main screen at guest {r['boot_guest']}s, wall {r['boot_wall']}s, CPU {r['boot_cpu']}s; "
            f"idle {r['cpu_per_guest']} CPU-s/guest-s, {r['realtime']}x real time"
            + (f", {r['ginsn_per_guest']} G host insns/guest-s" if "ginsn_per_guest" in r else "")
            if r["ok"] else f"FAILED: no main screen in {a.timeout:.0f}s {r.get('stderr', '')}"),
            flush=True)
    ok = [r for r in results if r["ok"]]
    med = (lambda k: round(statistics.median(r[k] for r in ok), 3) if ok else None)
    summary = {"label": a.label, "machine": a.machine, "icount": a.icount or m.icount,
               "extra": a.extra, "runs": len(results), "ok": len(ok),
               "boot_cpu": med("boot_cpu"), "boot_guest": med("boot_guest"),
               "boot_wall": med("boot_wall"), "cpu_per_guest": med("cpu_per_guest"),
               "realtime": med("realtime"),
               "ginsn_per_guest": med("ginsn_per_guest")
               if ok and all("ginsn_per_guest" in r for r in ok) else None,
               "results": results}
    print("RESULT " + json.dumps(summary), flush=True)
    return 0 if len(ok) == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
