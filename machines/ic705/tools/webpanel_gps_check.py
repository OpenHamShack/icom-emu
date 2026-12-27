#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Exercise webpanel's real CLI and HTTP GPS controls against stock 705E140.

Uses only loopback HTTP, the emulator's USB CI-V socket, and panel key/touch
controls. Screens contain Icom pixels: keep --out private or outside the repo.
No browser, real radio, guest memory access or CI-V setting commands are used.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

from PIL import Image

import civ_check
import probe_boot


INITIAL = {"lat": 56.0, "lon": -3.2, "alt": 50.0, "fix": True}
MOVED = {"lat": -33.9, "lon": 151.2, "alt": -5.5, "fix": True}
INITIAL_CIV = bytes.fromhex("23 00 56 00 00 00 01 00 03 12 00 00 00 00 05 00 00")
MOVED_CIV = bytes.fromhex("23 00 33 54 00 00 00 01 51 12 00 00 01 00 00 55 01")
# Visually reviewed GPS POSITION coordinate/locator/altitude area, 25 Nov 2026.
# Exclude the ticking clock. Hashes keep Icom-rendered pixels out of the repo.
SCREEN_HASHES = {
    "initial-io86ja": "1f33875fc626dd635d703ba6bcab5c39b9587300c8dca148b38a329840ce7c48",
    "moved-qf56oc": "e4a5e7c91de5980045c4fbe36c6666903fd8d511001013c3248028af08292f4f",
}


def utc(position):
    return dt.datetime.strptime(position[-7:].hex(), "%Y%m%d%H%M%S")


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", type=Path, default=probe_boot.PRIVATE / "runs" / "webpanel-gps")
    ap.add_argument("--secs", type=int, default=600, help="wall cap per wait")
    a = ap.parse_args()
    out = a.out.resolve() / time.strftime("%Y%m%d-%H%M%S")
    out.mkdir(parents=True)
    print(f"artifacts: {out}", flush=True)
    with tempfile.TemporaryDirectory(prefix="ic705-gps-check-") as tmp, \
            open(out / "webpanel.log", "w") as log, open(out / "civ.log", "w") as civlog:
        sock = Path(tmp) / "civ.sock"
        cmd = [sys.executable, str(Path(__file__).with_name("webpanel.py")),
               "--bind", "127.0.0.1", "--port", "0", "--gps", "56,-3.2,50",
               "--civ", str(sock), "--extra",
               f"-icount {probe_boot.ICOUNT_HEADLESS} -rtc base=2026-11-25T12:00:00,clock=vm"]
        proc = subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT)
        civ = None
        try:
            deadline = time.monotonic() + a.secs
            while True:
                match = re.search(r"http://127\.0\.0\.1:(\d+)/", (out / "webpanel.log").read_text())
                if match:
                    break
                if proc.poll() is not None or time.monotonic() > deadline:
                    raise RuntimeError("panel did not start; see webpanel.log")
                time.sleep(0.1)
            base = f"http://127.0.0.1:{match[1]}"

            def request(path, body=None):
                data = None if body is None else json.dumps(body).encode()
                req = urllib.request.Request(base + path, data=data,
                                             headers={"Content-Type": "application/json"})
                with urllib.request.urlopen(req, timeout=a.secs) as response:
                    data = response.read()
                return data if path == "/screen.png" else json.loads(data)

            assert request("/controls")["gps"] == INITIAL, "--gps did not set the initial fix"
            civ = civ_check.Civ(sock, lambda s: civlog.write(s + "\n"))

            def wait_position(predicate):
                deadline = time.monotonic() + a.secs
                while time.monotonic() < deadline and proc.poll() is None:
                    try:
                        position = civ.cmd(0x23, 0, timeout=3)
                    except civ_check.CivError:
                        continue
                    if len(position) == 29 and position[:2] == b"\x23\x00" and predicate(position):
                        return position
                    time.sleep(0.1)
                raise TimeoutError("firmware GPS readback did not reach the requested state")

            def settle():
                start = utc(wait_position(lambda p: True))
                wait_position(lambda p: (utc(p) - start).total_seconds() >= 1)

            def screen(name):
                path = out / f"{name}.png"
                path.write_bytes(request("/screen.png"))
                with Image.open(path) as image:
                    pixels = image.convert("RGB").crop((94, 50, 235, 160)).tobytes()
                assert hashlib.sha256(pixels).hexdigest() == SCREEN_HASHES[name], \
                    f"GPS POSITION screen differs; inspect {path}"

            wait_position(lambda p: p[:17] == INITIAL_CIV and
                          utc(p) >= dt.datetime(2026, 11, 25, 12, 0, 30))
            request("/press", {"key": "MENU"})
            settle()
            for x, y in ((275, 243), (145, 185), (120, 240)):
                request("/touch", {"x": x, "y": y, "hold_ms": 400})
                settle()
            screen("initial-io86ja")

            # A rejected update must leave the complete fix unchanged.
            for bad in ({**MOVED, "lat": 91}, {**MOVED, "fix": "yes"}, {"lat": 0, "fix": True}):
                try:
                    request("/gps", bad)
                except urllib.error.HTTPError as e:
                    assert e.code == 400, e.code
                else:
                    raise AssertionError("invalid GPS update accepted")
                assert request("/controls")["gps"] == INITIAL
            assert request("/gps", MOVED) == {"ok": True}
            assert request("/controls")["gps"] == MOVED
            moved = wait_position(lambda p: p[:17] == MOVED_CIV)
            settle()
            screen("moved-qf56oc")
            print(f"moved CI-V 23 00: {moved.hex(' ')}", flush=True)

            request("/gps", {"fix": False})
            wait_position(lambda p: p[13:17] == b"\xff" * 4)
            assert request("/controls")["gps"] == {**MOVED, "fix": False}
            request("/gps", {"fix": True})
            wait_position(lambda p: p[:17] == MOVED_CIV)
            assert not civ.bad, civ.bad
            print("PASS: webpanel --gps, HTTP position/fix controls and firmware GPS readback", flush=True)
        finally:
            if civ:
                civ.close()
            if proc.poll() is None:
                proc.terminate()
            try:
                proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
