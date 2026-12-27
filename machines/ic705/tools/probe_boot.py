#!/usr/bin/env python3
"""Boot the IC-705 flash image headless for N seconds and report where it went.

Samples the CPU's PC once a second over QMP, keeps QEMU's unimplemented-device
and guest-error log, and takes a screendump at the end. This is the loop for
bringing the board up: run, read the summary, model whatever it was waiting
on, run again. Output lands in private/ic705/runs/<stamp>/ because traces and
screendumps contain firmware-derived bytes.

Usage: probe_boot.py [--secs 30] [--machine rz-a1h] [--extra '-d ...']
"""

from __future__ import annotations

import argparse
import collections
import json
import os
import re
import shlex
import socket
import subprocess
import time
from pathlib import Path

HERE = Path(__file__).resolve()
REPO = HERE.parents[3]
PRIVATE = REPO / "private" / "ic705"
if not PRIVATE.exists():
    PRIVATE = Path.home() / "icom-emu" / "private" / "ic705"
QEMU_CANDIDATES = [REPO / "qemu" / "qemu-src" / "build" / "qemu-system-arm",
                   REPO / "qemu-machine" / "qemu-src" / "build" / "qemu-system-arm"]


# -icount: without it guest time follows host load, and the sub CPU's microsecond SCACK
# handshake passed or failed at random under a busy host (and without it the DSP/FPGA version
# check fails too, 22 Nov 2026).
#
# ICOUNT_HEADLESS is for runs nobody watches in real time: probe_boot, bench_boot,
# trace_breaks. shift=3 (8 ns, a 125 MIPS guest) rather than shift=1 because the boot is
# mostly firmware polling a timer register for a fixed stretch of guest time, and under
# -icount every poll is an I/O exit: at shift=1 the guest needed four times as many polls to
# see the same microseconds pass. sleep=off skips the guest's idle time instead of sitting it
# out in real time, which also makes a run fully deterministic. Measured with bench_boot.py
# (notes/bring-up.md, "Boot speed"), QEMU CPU time to the main screen with the 22 Nov model
# fixes: the old "shift=1" 53 s; with sleep=off shift=2 36 s, shift=3 33 s, shift=4 34 s, all
# on the same main screen. shift=auto,sleep=on never reached it in 150 s.
#
# ICOUNT_REALTIME keeps guest time in step with the wall clock while the guest idles, for
# anything a person drives by hand (webpanel.py: a key held for 500 ms must be 500 ms to the
# firmware). With sleep=off guest time races ahead whenever the radio idles.
ICOUNT_HEADLESS = "shift=3,sleep=off"
ICOUNT_REALTIME = "shift=1"


def scoped_command(cmd: list[str]) -> list[str]:
    """Keep the desktop's memory cap; containers without a user bus run locally."""
    runtime = Path(os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}"))
    if (runtime / "bus").exists():
        return ["systemd-run", "--user", "--scope", "-q", "-p", "MemoryMax=8G", *cmd]
    return cmd


def firmware_args(flash: Path | None) -> list[str]:
    """The chip-version options for the release a flash image was built from.

    build_flash.py --out-dir writes info.json beside flash.bin; its qemu_args make the sub CPU,
    DV DSP, IF DSP/FPGA and WLAN models answer the versions that release checks at boot
    (otherwise anything but 1.40 stops on "... firmware is wrong version"). No info.json, as
    for the stock private/ic705/flash.bin, means no options: the models' defaults are 705E140's.
    """
    info = flash.parent / "info.json" if flash else None
    if not info or not info.exists():
        return []
    data = json.loads(info.read_text())
    if "qemu_args" in data:
        return list(data["qemu_args"])
    if "chips" in data:   # an info.json from before qemu_args existed
        import build_flash
        return build_flash.device_globals(data)
    return []


def board_args(icount: str = ICOUNT_HEADLESS, fpga_flash: Path | None = None,
               flash: Path | None = None) -> list[str]:
    """Arguments every IC-705 run needs besides the machine and the flash image.

    fpga_flash is the FPGA configuration flash for the firmware being run (build_flash.py
    --out-dir writes it as fpga-flash.bin next to flash.bin). The default is the stock
    package's, private/ic705/out/dsp.image.bin. flash, when given, adds firmware_args(flash).
    """
    args = ["-icount", icount, "-rtc", "base=2026-11-21T12:00:00,clock=vm",
            *firmware_args(flash)]
    fpga_flash = fpga_flash or PRIVATE / "out" / "dsp.image.bin"
    if fpga_flash.exists():
        # The FPGA configuration flash on RSPI4 (the package's "dsp" part). Read-only, so the
        # decoded image is never modified by a run.
        args += ["-drive", f"if=mtd,format=raw,readonly=on,file={fpga_flash}"]
    return args


def chardev_backend(path: Path, pipe: bool = False) -> str:
    """Local socket, or named pipes for containers that disallow socket binding."""
    if pipe:
        for suffix in (".in", ".out"):
            os.mkfifo(str(path) + suffix)
        return f"pipe:{path}"
    return f"unix:{path},server,nowait"


def qmp_backend(path: Path) -> str:
    return chardev_backend(path, os.environ.get("ICOM_QMP_PIPE") == "1")


class Qmp:
    def __init__(self, path: Path):
        if Path(str(path) + ".in").exists():
            self.reader = open(str(path) + ".out", "rb", buffering=0)
            self.writer = open(str(path) + ".in", "wb", buffering=0)
            # Buffered reading is needed for readline; writes are flushed by cmd().
            import io
            self.f = io.BufferedRWPair(self.reader, self.writer)
            self._read()
            self.cmd("qmp_capabilities")
            return
        for _ in range(100):
            try:
                self.s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                self.s.connect(str(path))
                break
            except OSError:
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

    def hmp(self, line):
        return self.cmd("human-monitor-command", **{"command-line": line}).get("return", "")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--secs", type=int, default=30)
    ap.add_argument("--machine", default="icom-ic705")
    ap.add_argument("--flash", type=Path, default=PRIVATE / "flash.bin")
    ap.add_argument("--firmware", type=Path,
                    help="a build_flash.py --out-dir directory: its flash.bin, fpga-flash.bin "
                         "and the chip versions from its info.json")
    ap.add_argument("--extra", default="")
    ap.add_argument("--hmp", action="append", default=[],
                    help="monitor command to run at the end, e.g. 'xp /2hx 0xe8005860'")
    ap.add_argument("--until-vms", type=int, default=0,
                    help="run until the guest's own clock reaches this many ms (machine property "
                         "vclock-ms) instead of --secs; --secs then caps the wall-clock time. "
                         "Use this for checks: wall-clock progress depends on host load")
    ap.add_argument("--at", action="append", default=[],
                    help="SEC:HMP-COMMAND run at that second, e.g. "
                         "'120:qom-set /machine/subcpu status 34:01' (press M.SCOPE)")
    ap.add_argument("--at-vms", action="append", default=[],
                    help="MS:HMP-COMMAND run once the guest clock (vclock-ms) reaches MS; unlike "
                         "--at, independent of host load. MS:shot takes a screendump "
                         "(screen-vms<MS>.png) instead, MS:shot NAME one named screen-NAME.png")
    ap.add_argument("--shot-every", type=int, default=0,
                    help="also screendump every N seconds (screen-<sec>.png), to see what changes")
    ap.add_argument("--out", type=Path,
                    help="run directory parent instead of private/ic705/runs (on the build host: "
                         "$RUNNER_OUT, so the run comes back to the workstation)")
    a = ap.parse_args()
    fpga = None
    if a.firmware:
        a.flash, fpga = a.firmware / "flash.bin", a.firmware / "fpga-flash.bin"
    qemu = next(p for p in QEMU_CANDIDATES if p.exists())
    run = (a.out or PRIVATE / "runs") / time.strftime("%Y%m%d-%H%M%S")
    run.mkdir(parents=True)
    sock = run / "qmp.sock"
    cmd = [str(qemu), "-M", a.machine, "-display", "none", "-kernel", str(a.flash),
           "-serial", "none", "-monitor", "none", "-qmp", qmp_backend(sock),
           "-d", "unimp,guest_errors", "-D", str(run / "qemu.log"),
           *board_args(fpga_flash=fpga, flash=a.flash), *shlex.split(a.extra)]
    (run / "cmd").write_text(shlex.join(cmd) + "\n")
    proc = subprocess.Popen(scoped_command(cmd),
                            stdout=open(run / "stdout", "w"), stderr=subprocess.STDOUT)
    pcs = []
    at_vms = sorted((int(t), line) for t, _, line in (x.partition(":") for x in a.at_vms))
    try:
        q = Qmp(sock)
        vms = 0
        for sec in range(1, a.secs + 1):
            # Ten guest-clock checks a second while --at-vms steps are pending: a tap is a press
            # and a release a few hundred guest ms apart, and with one check a second both
            # could land in the same check (the guest runs at about 0.3x real time here).
            for _ in range(10 if at_vms else 1):
                time.sleep(0.1 if at_vms else 1)
                if not (a.until_vms or at_vms) or proc.poll() is not None:
                    continue
                vms = q.cmd("qom-get", path="/machine", property="vclock-ms").get("return", 0)
                while at_vms and vms >= at_vms[0][0]:
                    t, line = at_vms.pop(0)
                    if line == "shot" or line.startswith("shot "):
                        # "shot NAME" names the picture (screen-NAME.png), for runs that take
                        # several and compare them by what they show.
                        name = line[5:].strip() or f"vms{t:06d}"
                        q.cmd("screendump", filename=str(run / f"screen-{name}.ppm"))
                    else:
                        print(f"at {vms} ms (wanted {t}) hmp> {line}\n{q.hmp(line)}", end="",
                              flush=True)
            if proc.poll() is not None:
                break
            if a.until_vms or at_vms:
                if a.until_vms and vms >= a.until_vms:
                    print(f"guest clock {vms} ms after {sec} s", flush=True)
                    break
            for at in a.at:
                t, _, line = at.partition(":")
                if int(t) == sec:
                    print(f"at {sec}s hmp> {line}\n{q.hmp(line)}", end="", flush=True)
            if a.shot_every and sec % a.shot_every == 0:
                q.cmd("screendump", filename=str(run / f"screen-{sec:04d}.ppm"))
            regs = q.hmp("info registers")
            pc = re.search(r"R15=([0-9a-f]{8})", regs)
            lr = re.search(r"R14=([0-9a-f]{8})", regs)
            # LR as well: a hot PC inside a shared register helper says nothing
            # until you know who keeps calling it.
            pcs.append(f"{pc.group(1)}/{lr.group(1)}" if pc and lr else "?")
        for line in a.hmp:
            print(f"hmp> {line}\n{q.hmp(line)}", end="")
        if proc.poll() is None:
            q.cmd("screendump", filename=str(run / "screen.ppm"))
            q.cmd("quit")
    finally:
        time.sleep(0.5)
        if proc.poll() is None:
            proc.kill()
    log = (run / "qemu.log").read_text(errors="replace").splitlines() if (run / "qemu.log").exists() else []
    norm = collections.Counter(re.sub(r"0x[0-9a-f]+(?= *$)|value 0x[0-9a-f]+", "", l)[:110] for l in log)
    print(f"run dir: {run}")
    print(f"exit: {proc.poll()}  samples: {len(pcs)}")
    print("PC trail:", " ".join(pcs))
    print("PC top:", collections.Counter(pcs).most_common(5))
    print(f"log lines: {len(log)}; top distinct:")
    for line, n in norm.most_common(25):
        print(f"  {n:7d}  {line}")
    for ppm in sorted(run.glob("screen-*.ppm")):
        subprocess.run(["convert", str(ppm), str(ppm.with_suffix(".png"))], check=False)
        ppm.unlink()
    shot = run / "screen.ppm"
    if shot.exists():
        subprocess.run(["convert", str(shot), str(run / "screen.png")], check=False)
        print("screen:", run / "screen.png")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
