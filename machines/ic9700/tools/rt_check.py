#!/usr/bin/env python3
"""Does the emulated IC-9700 keep working in real time? CI-V, speed and CPU state, measured.

    rt_check.py [--icount off] [--seconds 120] [--hog N] [--ports usb,remote] [-- panel args]

Boots the radio with panel.py serve (CI-V on both ports: [REMOTE] on SCIF2, USB (A) on
SCIF0), sends `FE FE A2 E0 03 FD` (read frequency) on each port once per --interval and
counts the answers, and every --sample seconds reads three things through the panel:

  - the firmware's 4 kHz tick (u32 at 0x20410008, bumped by the MTU2 ch3 compare ISR
    0x20005c74, which rearms TGRA += 8000 at 32 MHz): ticks per wall second. 4000 is a
    firmware keeping up; under `-icount off` a late ISR rearms behind TCNT and waits for the
    16-bit wrap, so a slow guest shows up as fewer ticks, not as slower ones.
  - the vCPU thread's share of a host CPU (from /proc): near 1.0 means the guest never
    idles, i.e. it is not keeping up with real time.
  - the CPU mode and PC (`info registers`): und32 or abt32 means the firmware crashed
    (its handlers for both end in a branch-to-self), which leaves CI-V unanswered for good.

--hog N pins the emulator to --cpus (default: one CPU) and runs N busy loops on the same
CPUs, so the guest gets about 1/(N+1) of them: a loaded host on demand, which is how the
real-time failures were found (bring-up.md gate 29). On the build host use --cpus to spread runs.

The last line is `RESULT ok|crash|stalled ...`; exit status 0 only for ok (every port
answered at least --min-ok of its commands and the CPU never left its normal modes).
"""
from __future__ import annotations

import argparse
import os
import re
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
TICK = 0x20410008
CMD = bytes.fromhex("FEFEA2E003FD")


def ctl(run: Path, line: str, timeout: float = 15) -> str:
    c = socket.socket(socket.AF_UNIX)
    c.settimeout(timeout)
    c.connect(str(run / "ctl.sock"))
    c.sendall(line.encode() + b"\n")
    reply = c.makefile().readline().strip()
    c.close()
    return reply


def qemu_pids(run: Path) -> list[int]:
    """This run's QEMU, by its run directory. By name too: another pgrep looking for the same
    pattern matches it, and a SIGSTOP sent there would be lost (and the real QEMU's SIGCONT
    with it)."""
    pids = subprocess.run(["pgrep", "-f", f"qemu-system-arm .*{run}/qmp.sock"],
                          capture_output=True, text=True).stdout.split()
    out = []
    for p in pids:
        try:
            if Path(f"/proc/{p}/comm").read_text().strip() == "qemu-system-arm":
                out.append(int(p))
        except OSError:
            pass
    return out


def vcpu_seconds(run: Path) -> float | None:
    """CPU time of QEMU's vCPU thread ("CPU 0/TCG"), found by the run directory."""
    for pid in qemu_pids(run):
        for t in Path(f"/proc/{pid}/task").glob("*"):
            try:
                if (t / "comm").read_text().startswith("CPU"):
                    f = (t / "stat").read_text().rsplit(")", 1)[1].split()
                    return (int(f[11]) + int(f[12])) / os.sysconf("SC_CLK_TCK")
            except OSError:
                pass
    return None


class Sampler(threading.Thread):
    def __init__(self, run: Path, every: float, log):
        super().__init__(daemon=True)
        self.rundir, self.every, self.log = run, every, log
        self.rates, self.cpus, self.modes = [], [], []
        self.crash = None

    def run_once(self, last):
        r = ctl(self.rundir, "hmp info registers")
        m = re.search(r"R15=([0-9a-f]+).*PSR=([0-9a-f]+) \S+ \S+ \S+ (\w+)", r)
        x = ctl(self.rundir, f"hmp xp /1wx {TICK:#x}")
        t = re.search(r":\s*0x([0-9a-f]+)", x)
        now = (time.time(), int(t.group(1), 16) if t else None, vcpu_seconds(self.rundir))
        mode = m.group(3) if m else "?"
        self.modes.append(mode)
        if mode.startswith(("und", "abt")) and not self.crash:
            self.crash = f"{mode} pc={m.group(1)} psr={m.group(2)}"
            # The handlers' frames (srsdb: return address and SPSR, then r0-r4, ip) are on
            # this mode's stack: enough to find the faulting instruction afterwards.
            sp = re.search(r"R13=([0-9a-f]+)", r).group(1)
            self.log(f"crash: {r}")
            self.log("crash stack: " + ctl(self.rundir, f"hmp xp /24wx 0x{sp}"))
            # The RTOS's ISR-to-task post queue (write, read, count, capacity; 16 entries of
            # object, flags): full is its fatal error 2 (bring-up.md gate 29).
            self.log("crash queue: " + ctl(self.rundir, "hmp xp /4bx 0x204f4848"))
        if last and None not in (now[1], last[1]):
            dt = now[0] - last[0]
            rate = ((now[1] - last[1]) & 0xffffffff) / dt
            cpu = (now[2] - last[2]) / dt if None not in (now[2], last[2]) else float("nan")
            self.rates.append(rate)
            self.cpus.append(cpu)
            self.log(f"sample: tick/s {rate:6.0f} (4000 nominal)  vcpu {cpu:4.2f}  {mode}"
                     f" pc={m.group(1) if m else '?'}")
        return now

    def run(self):
        last = None
        while True:
            try:
                last = self.run_once(last)
            except (OSError, ValueError) as e:
                self.log(f"sample: {e}")
            time.sleep(self.every)


def stopper(run: Path, stop_s: float, every: float) -> None:
    pids = qemu_pids(run)
    while pids:
        time.sleep(every)
        for p in pids:
            os.kill(p, signal.SIGSTOP)
        time.sleep(stop_s)
        for p in pids:
            os.kill(p, signal.SIGCONT)


def connect(path: Path, deadline: float) -> socket.socket:
    while True:
        try:
            s = socket.socket(socket.AF_UNIX)
            s.connect(str(path))
            s.settimeout(0.02)
            return s
        except OSError:
            if time.time() > deadline:
                raise
            time.sleep(0.2)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--icount", default="off")
    ap.add_argument("--seconds", type=float, default=120, help="CI-V traffic time after boot")
    ap.add_argument("--interval", type=float, default=0.25, help="seconds between commands")
    ap.add_argument("--sample", type=float, default=5)
    ap.add_argument("--ports", default="usb,remote")
    ap.add_argument("--hog", type=int, default=0, help="busy loops sharing the emulator's CPUs")
    ap.add_argument("--cpus", help="taskset CPU list for the emulator (and hogs)")
    ap.add_argument("--stop-ms", type=float, default=0,
                    help="SIGSTOP the emulator this long every --stop-every s: a descheduled "
                    "process, on demand (its clock keeps running, as under -icount off)")
    ap.add_argument("--stop-every", type=float, default=0.5)
    ap.add_argument("--min-ok", type=float, default=0.95)
    ap.add_argument("--run", help="run directory (default: a short temporary one)")
    ap.add_argument("--display", type=int, default=0, help="VNC display (default: none)")
    ap.add_argument("panel_args", nargs="*", help="after --: more panel.py serve options")
    a = ap.parse_args()

    run = Path(a.run) if a.run else Path(tempfile.mkdtemp(
        prefix="rt", dir=os.environ.get("XDG_RUNTIME_DIR") or os.environ.get("TMPDIR")))
    run.mkdir(parents=True, exist_ok=True)
    t0 = time.time()

    def log(msg):
        print(f"{time.time() - t0:7.1f} {msg}", flush=True)

    # The tree's private/ (a link to private on the workstation, a copy on the build host, where
    # panel.py's home-relative default does not exist).
    fw = HERE.parents[2] / "private/ic9700"
    if (fw / "flash.bin").exists() and "--flash" not in a.panel_args:
        a.panel_args += ["--flash", str(fw / "flash.bin"), "--eeprom-seed", str(fw / "eeprom")]
    ports = {p: run / f"{p}.sock" for p in a.ports.split(",") if p}
    cpus = a.cpus or str(max(os.sched_getaffinity(0)))
    pin = ["taskset", "-c", cpus] if (a.hog or a.cpus) else []
    argv = [*pin, sys.executable, os.environ.get("RT_PANEL", str(HERE / "panel.py")), "--socket", str(run / "ctl.sock"),
            "serve", "--run", str(run), "--icount", a.icount, "--bind", "127.0.0.1",
            "--display", str(a.display or 90 + os.getpid() % 9000),
            *(["--civ", str(ports["remote"])] if "remote" in ports else []),
            *(["--civ-usb", str(ports["usb"])] if "usb" in ports else []), *a.panel_args]
    hogs = [subprocess.Popen(["taskset", "-c", cpus, "sh", "-c", "while :; do :; done"])
            for _ in range(a.hog)]
    panel = subprocess.Popen(argv, stdout=open(run / "panel.log", "w"), stderr=subprocess.STDOUT)
    stats = {p: [0, 0] for p in ports}
    sampler = None
    verdict = "stalled"
    try:
        deadline = time.time() + 600
        while not (run / "ctl.sock").exists():
            if panel.poll() is not None or time.time() > deadline:
                sys.stdout.write((run / "panel.log").read_text()[-2000:])
                raise SystemExit(f"RESULT stalled: panel did not come up (see {run}/panel.log)")
            time.sleep(0.5)
        log(f"panel up: {argv[len(pin):]!r}" if os.environ.get("RT_VERBOSE") else "panel up")
        socks = {p: connect(path, time.time() + 30) for p, path in ports.items()}
        sampler = Sampler(run, a.sample, log)
        sampler.start()
        if a.stop_ms:
            threading.Thread(target=stopper, args=(run, a.stop_ms / 1000, a.stop_every),
                             daemon=True).start()
        bufs = {p: b"" for p in ports}
        first_ok, last_ok = {}, {}
        end = time.time() + a.seconds
        while time.time() < end:
            got = set()
            for p, s in socks.items():
                stats[p][0] += 1
                try:
                    s.send(CMD)     # a radio that stopped reading fills the socket
                except (socket.timeout, BlockingIOError):
                    pass
            limit = time.time() + max(a.interval, 0.1)
            while time.time() < limit:
                for p, s in socks.items():
                    try:
                        bufs[p] += s.recv(4096)
                    except socket.timeout:
                        continue
                    while b"\xfd" in bufs[p]:
                        fr, bufs[p] = bufs[p].split(b"\xfd", 1)
                        i = fr.rfind(b"\xfe\xfe")
                        if fr[i:i + 5] == b"\xfe\xfe\xe0\xa2\x03" and p not in got:
                            got.add(p)
                            stats[p][1] += 1
                            first_ok.setdefault(p, time.time() - t0)
                            last_ok[p] = time.time() - t0
            if not ports:
                time.sleep(a.interval)
            elif int(time.time() - t0) % 10 == 0 and stats[next(iter(ports))][0] % 40 == 0:
                log("civ: " + "  ".join(f"{p} {v[1]}/{v[0]}" for p, v in stats.items()))
            if sampler.crash:
                break
        log("civ: " + "  ".join(f"{p} {v[1]}/{v[0]} (first {first_ok.get(p, -1):.1f}, last "
                                f"{last_ok.get(p, -1):.1f})" for p, v in stats.items()))
        ok = all(v[0] and v[1] >= a.min_ok * v[0] for v in stats.values())
        verdict = "crash" if sampler.crash else ("ok" if ok else "stalled")
        if verdict == "stalled":
            # A live CPU that stopped answering: what the CI-V UARTs look like (SCR, FSR; FSR
            # RDF with RIE set and nothing reading it is the stuck-byte case of gate 29).
            for name, base in (("usb/SCIF0", 0xE8007000), ("remote/SCIF2", 0xE8008000)):
                log(f"{name}: SCR " + ctl(run, f"hmp xp /1hx {base + 8:#x}") +
                    " FSR " + ctl(run, f"hmp xp /1hx {base + 0x10:#x}"))
    finally:
        rates = sampler.rates if sampler else []
        cpus_used = sampler.cpus if sampler else []
        mean = lambda xs: sum(xs) / len(xs) if xs else float("nan")  # noqa: E731
        print(f"RESULT {verdict} icount={a.icount} hog={a.hog} stop={a.stop_ms:g}ms "
              + " ".join(f"{p}={v[1]}/{v[0]}" for p, v in stats.items())
              + f" tick/s={mean(rates):.0f} vcpu={mean(cpus_used):.2f}"
              + (f" crash={sampler.crash}" if sampler and sampler.crash else ""), flush=True)
        for h in hogs:
            h.kill()
        panel.send_signal(signal.SIGTERM)
        try:
            panel.wait(20)
        except subprocess.TimeoutExpired:
            panel.kill()
        subprocess.run(["pkill", "-f", f"qemu-system-arm .*{run}/qmp.sock"])
    return 0 if verdict == "ok" else 1


if __name__ == "__main__":
    raise SystemExit(main())
