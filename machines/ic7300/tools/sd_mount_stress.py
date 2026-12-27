#!/usr/bin/env python3
"""Boot the IC-7300 again and again with a populated SD card, and count the mounts that stall.

Why this exists (2026-11-22): in September, mounting a card that already holds the
firmware's IC-7300/ folder tree under -icount was reported to stop at a random block (the
README's "heavy mount" known issue), and --icount off became the advice for SD work. A random
stall needs many boots to show or rule out, so this boots N times and counts. On 22 Nov 2026 it
found no stall in 92 boots of the current tree (shift=1, shift=1,sleep=off, wall-clock RTC
with webpanel.py's audio chardev, and a card inserted after boot) nor in 24 boots of the
September/October code (533bacf, the commit that reported it, and bd1f059, run with --qemu
and the other build overrides); see the README's SD entry.

What it does:
  1. builds a blank card (build_sdcard.py) unless --card is given;
  2. unless the card already has IC-7300/, boots it once under --populate-icount so the
     firmware creates its folder tree (a blank card's mount is short and was never affected);
  3. boots N times under --icount (default shift=1), each on a fresh copy of the populated
     card, with RZA1H_DEBUG=sdhi,dmac logging to a file per boot.

How a boot is judged, without any screen or firmware-address knowledge: the SD log is
watched until it has been quiet for --quiet seconds of wall time. If the SD host is then
idle (SD_INFO2.CBSY clear, read over QMP) and no SDHI DMA channel is left armed, the mount
finished: PASS. If the controller is still mid-transfer, the guest is waiting on an SD event
that never came: STALL. A boot that never touches the card at all within --timeout is FAIL.

The per-boot logs stay in --work (on a stall, the tail of the log shows where it stopped).
Exit status is 0 only when every boot passed. A boot takes 30-100 s of wall time on the workstation, so
20 boots with -j 4 take about 8 minutes at its usual load (40-60).

    tools/sd_mount_stress.py -n 20 -j 4
    tools/sd_mount_stress.py -n 5 --icount shift=1,sleep=off --work build/sdstress
"""

from __future__ import annotations

import argparse
import json
import socket
import os
import signal
import shutil
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from qemu_launch import QEMU, FLASH, HERE, RTC_PINNED  # noqa: E402
from vdc5_framebuffer_peek import GPIO_PATH  # noqa: E402

TOOLS = Path(__file__).resolve().parent
SD_INFO2 = 0xE804E01E
INFO2_CBSY = 1 << 14
PWRK_WAIT_PC = 0x20029B18       # where the PWRK-hold boot waits for the key (screenshot.py)
# The firmware's 8.3 directory name as mtools lists it.
TREE = "IC-7300"


def has_tree(card: Path) -> bool:
    r = subprocess.run(["mdir", "-b", "-i", f"{card}@@1M", f"::{TREE}"],
                       capture_output=True, text=True)
    return r.returncode == 0 and "Setting" in r.stdout


class Qmp:
    """One QMP connection with its own reply buffer. screenshot.py's qmp_cmd keeps one
    module-wide buffer, which mixes replies as soon as two boots run side by side (-j)."""

    def __init__(self, path: str):
        self.s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.s.settimeout(10)
        self.s.connect(path)
        self.rx = b""
        self._reply()                       # greeting
        self.cmd("qmp_capabilities")

    def _reply(self) -> dict:
        while True:
            while b"\n" not in self.rx:
                chunk = self.s.recv(1 << 16)
                if not chunk:
                    raise ConnectionError("QMP closed")
                self.rx += chunk
            line, self.rx = self.rx.split(b"\n", 1)
            msg = json.loads(line)
            if "event" not in msg:
                return msg

    def cmd(self, execute: str, **arguments) -> dict:
        self.s.send(json.dumps({"execute": execute, "arguments": arguments}).encode())
        return self._reply()

    def hmp(self, line: str) -> str:
        return self.cmd("human-monitor-command", **{"command-line": line})["return"]

    def pc(self) -> int:
        for tok in self.hmp("info registers").split():
            if tok.startswith("R15="):
                return int(tok[4:], 16)
        return 0

    def read_u16(self, addr: int) -> int:
        return int(self.hmp(f"xp /1hx {addr:#x}").split(":")[1].split()[0], 16)

    def close(self) -> None:
        self.s.close()


# Every QEMU still running, so a SIGTERM to this script can stop them (worker threads'
# cleanup doesn't run when the main thread exits).
LIVE: set[subprocess.Popen] = set()


def _terminate(*_) -> None:
    for proc in list(LIVE):
        proc.kill()
    os._exit(143)


# Overridable so the same harness can run an older build when bisecting (--qemu etc.).
OPTS = {"qemu": str(QEMU), "machine": "icom-ic7300", "pwrk_path": GPIO_PATH,
        "eeprom": "-M eeprom-image={}", "insert_after": 0.0, "rtc": RTC_PINNED,
        "extra": []}


def boot(card: Path, icount: str, log: Path, quiet: float, timeout: float) -> tuple[str, str]:
    """One boot. Returns (verdict, detail)."""
    sockdir = Path(tempfile.mkdtemp(prefix="sdstress-", dir=os.environ.get("XDG_RUNTIME_DIR")))
    sock = str(sockdir / "q.sock")
    cmd = [OPTS["qemu"], "-M", OPTS["machine"], "-nographic", "-kernel", str(FLASH),
           "-serial", "none", "-monitor", "none",
           *OPTS["eeprom"].format(HERE / "riic2_eeprom_pwrk_test.img").split(),
           *OPTS["rtc"], *OPTS["extra"], "-qmp", f"unix:{sock},server,nowait",
           "-drive", f"if=sd,id=sd0,format=raw,file={card}"]
    if icount != "off":
        cmd += ["-icount", icount]
    env = dict(os.environ, RZA1H_DEBUG="sdhi,dmac")
    with open(log, "w") as err:
        proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=err, env=env)
    LIVE.add(proc)
    q = None
    try:
        t0 = time.time()
        while not Path(sock).exists():
            if time.time() - t0 > 10:
                return "FAIL", "QMP socket never appeared"
            time.sleep(0.1)
        time.sleep(0.5)
        q = Qmp(sock)
        if OPTS["insert_after"]:
            # Ejected before the firmware's SD driver starts. Not an empty -drive instead:
            # sd.c only makes a card that had a medium at realize removable.
            r = q.cmd("eject", device="sd0")
            if "error" in r:
                return "FAIL", f"eject: {r['error']}"
        while time.time() - t0 < 30 and q.pc() != PWRK_WAIT_PC:
            time.sleep(0.1)
        q.cmd("qom-set", path=OPTS["pwrk_path"], property="pwrk-pressed", value=True)
        if OPTS["insert_after"]:
            # A card pushed into a running radio: the mount then runs alongside the main
            # screen's own traffic (scope, audio, display) rather than during boot.
            time.sleep(OPTS["insert_after"])
            r = q.cmd("blockdev-change-medium", device="sd0", filename=str(card), format="raw")
            if "error" in r:
                return "FAIL", f"insert: {r['error']}"

        last_size, last_change = 0, time.time()
        while time.time() - t0 < timeout:
            time.sleep(1.0)
            if proc.poll() is not None:
                return "FAIL", f"QEMU exited with {proc.returncode}"
            text = log.read_text(errors="replace")
            sd = [ln for ln in text.splitlines() if "[rza1h:sdhi" in ln or "SDHI" in ln]
            size = len(sd)
            if size != last_size:
                last_size, last_change = size, time.time()
                continue
            if size and time.time() - last_change >= quiet:
                info2 = q.read_u16(SD_INFO2)
                armed = sum(1 for ln in sd if "SDHI transfer armed" in ln)
                done = sum(1 for ln in sd if "SDHI transfer done" in ln)
                blocks = sum(1 for ln in sd if "block done" in ln)
                detail = (f"{size} SD log lines, {blocks} blocks, DMA {done}/{armed}, "
                          f"SD_INFO2={info2:04x}, last: {sd[-1].split('] ', 1)[-1]}")
                if info2 & INFO2_CBSY or done != armed:
                    return "STALL", detail
                return "PASS", detail
        return "FAIL", f"no verdict within {timeout:.0f}s ({last_size} SD log lines)"
    finally:
        if q:
            q.close()
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
        LIVE.discard(proc)
        shutil.rmtree(sockdir, ignore_errors=True)


def main() -> int:
    signal.signal(signal.SIGTERM, _terminate)
    signal.signal(signal.SIGINT, _terminate)
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("-n", type=int, default=20, help="boots under --icount (default 20)")
    ap.add_argument("--icount", default="shift=1", help="'off' or a -icount spec")
    ap.add_argument("-j", "--jobs", type=int, default=1, help="boots run side by side")
    # Not "off": without -icount the guest's tick follows host load, and on a loaded host a
    # boot can stall long before the SD driver starts (seen on 22 Nov, load 55).
    ap.add_argument("--populate-icount", default="shift=1,sleep=off")
    ap.add_argument("--card", type=Path, help="start from this card image instead of a blank one")
    ap.add_argument("--size-mb", type=int, default=128,
                    help="size of the blank card (a power of two; a bigger FAT is a longer mount)")
    ap.add_argument("--work", type=Path, default=Path.home() / "build" / "sd-mount-stress",
                    help="cards and logs (keep it off /tmp: each card is 128 MiB)")
    ap.add_argument("--quiet", type=float, default=8.0,
                    help="wall seconds without SD activity that end a boot")
    ap.add_argument("--timeout", type=float, default=120.0)
    ap.add_argument("--keep", action="store_true", help="keep the per-boot card copies")
    ap.add_argument("--qemu", default=OPTS["qemu"], help="qemu-system-arm to run (bisecting)")
    ap.add_argument("--machine", default=OPTS["machine"])
    ap.add_argument("--pwrk-path", default=OPTS["pwrk_path"],
                    help="QOM path holding the pwrk-pressed property")
    ap.add_argument("--eeprom-opt", default=OPTS["eeprom"],
                    help="how this build takes the EEPROM image, {} = the path")
    ap.add_argument("--insert-after", type=float, default=0.0,
                    help="eject the card at power-on and insert it this many wall seconds "
                         "after PWRK (0: card in from power-on)")
    ap.add_argument("--wall-rtc", action="store_true",
                    help="leave the RTC on the host's wall clock, as webpanel.py/run_gui.py do")
    ap.add_argument("--qemu-arg", action="append", default=[],
                    help="extra QEMU argument (repeat), e.g. to add webpanel.py's chardevs")
    args = ap.parse_args()
    OPTS.update(insert_after=args.insert_after, rtc=[] if args.wall_rtc else RTC_PINNED,
                extra=args.qemu_arg)
    OPTS.update(qemu=args.qemu, machine=args.machine, pwrk_path=args.pwrk_path,
                eeprom=args.eeprom_opt)

    work = args.work
    work.mkdir(parents=True, exist_ok=True)
    env_path = os.environ.get("PATH", "") + ":/usr/sbin:/sbin"   # sfdisk, mkfs.fat
    os.environ["PATH"] = env_path
    card = work / "populated.img"
    if args.card:
        shutil.copyfile(args.card, card)
    elif not card.exists() or not has_tree(card):
        subprocess.run([sys.executable, str(TOOLS / "build_sdcard.py"), "-o", str(card),
                        "--size-mb", str(args.size_mb)],
                       check=True, stdout=subprocess.DEVNULL)
    if not has_tree(card):
        verdict, detail = boot(card, args.populate_icount, work / "populate.log",
                               args.quiet, args.timeout)
        print(f"populate ({args.populate_icount}): {verdict}: {detail}")
        if not has_tree(card):
            print(f"FAIL: the firmware did not create {TREE}/ on the card")
            return 2

    def one(i: int) -> str:
        copy = work / f"boot{i:02d}.img"
        shutil.copyfile(card, copy)
        t = time.time()
        verdict, detail = boot(copy, args.icount, work / f"boot{i:02d}.log",
                               args.quiet, args.timeout)
        print(f"boot {i:2d}/{args.n} ({args.icount}): {verdict} in {time.time() - t:.0f}s: "
              f"{detail}", flush=True)
        if not args.keep:
            copy.unlink()
        return verdict

    with ThreadPoolExecutor(max_workers=max(1, args.jobs)) as pool:
        results = list(pool.map(one, range(1, args.n + 1)))
    passed = results.count("PASS")
    print(f"{passed}/{args.n} mounted, {results.count('STALL')} stalled, "
          f"{results.count('FAIL')} failed")
    return 0 if passed == args.n else 1


if __name__ == "__main__":
    sys.exit(main())
