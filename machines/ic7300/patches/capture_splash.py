#!/usr/bin/env python3
"""Boot a flash image in the emulator and save the LCD once a second through the start-up.

    emu/.venv/bin/python3 machines/ic7300/patches/capture_splash.py FLASH.bin OUT_DIR [--seconds 15]

The quick look at a patched logo: build_flash.py a patched .dat, then run this on it. Frames
go to OUT_DIR/f00.png, f01.png, ... and the last one is the main screen. It runs webpanel.py
(headless QEMU, QMP screendump) on a free localhost port with --icount off, which is how the
stock splash was captured for comparison, and stops it by PID at the end. Run it under
`systemd-run --user --scope -p MemoryMax=8G` like every QEMU here.

Frames, not a video: the fade-in takes about three seconds and holds, so one a second shows
every stage, and PNGs can be compared pixel by pixel. With --icount off the wall-clock timing
varies a little between runs, so compare stages, not frame numbers.
"""

from __future__ import annotations

import argparse
import os
import signal
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
TOOLS = HERE.parent / "tools"
sys.path.insert(0, str(TOOLS))
from qemu_launch import free_tcp_port  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("flash", type=Path)
    ap.add_argument("out", type=Path)
    ap.add_argument("--seconds", type=int, default=15)
    ap.add_argument("--sd", type=Path, help="SD card image to insert as well")
    args = ap.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)

    port = free_tcp_port()
    cmd = [sys.executable, str(TOOLS / "webpanel.py"), "--bind", "127.0.0.1", "--port", str(port),
           "--flash", str(args.flash), "--icount", "off"]
    if args.sd:
        cmd += ["--sd", str(args.sd)]
    log = open(args.out / "webpanel.log", "w")
    proc = subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
    base = f"http://127.0.0.1:{port}"
    try:
        # webpanel.py answers once QEMU is up and the power key has been pressed.
        for _ in range(200):
            try:
                urllib.request.urlopen(base + "/screen.png", timeout=2).read()
                break
            except OSError:
                if proc.poll() is not None:
                    print(f"webpanel exited; see {args.out / 'webpanel.log'}", file=sys.stderr)
                    return 1
                time.sleep(0.1)
        t0 = time.time()
        for i in range(args.seconds + 1):
            time.sleep(max(0.0, t0 + i - time.time()))
            png = urllib.request.urlopen(base + "/screen.png", timeout=5).read()
            (args.out / f"f{i:02d}.png").write_bytes(png)
        print(f"saved {args.seconds + 1} frames to {args.out}")
        return 0
    finally:
        os.kill(proc.pid, signal.SIGTERM)   # webpanel stops its QEMU on SIGTERM
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()


if __name__ == "__main__":
    raise SystemExit(main())
