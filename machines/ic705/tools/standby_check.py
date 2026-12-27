#!/usr/bin/env python3
"""Check 705E140 switch-off and POWER wake on battery, USB and DC, entirely in QEMU.

Uses QMP over stdio, so it also runs in sandboxes that prohibit socket binding.
Screens and logs (firmware-derived) stay under private/ic705/runs unless --out is set.
Run with the same Python environment as probe_boot.py. Exit 0 only if all cases pass.
"""

from __future__ import annotations

import argparse
import json
import os
import select
import subprocess
import tempfile
import time
from pathlib import Path

from PIL import Image, ImageChops

import probe_boot
from civ_check import Civ, CivError, RADIO


def check_charge_state(port, source, phase, values, screen, civ=False):
    """705E140's fixed-pack policy, including its LCD charging glyph while on."""
    dc = source in ("dc", "both")
    usb = source in ("usb", "both") and port != "none"
    external = dc or usb
    off = phase.startswith("off-")
    if not external:
        expected_ma = 64             # programmed minimum, inhibited
    elif dc:
        expected_ma = 960 if off else 192
    elif port == "sdp":
        expected_ma = 192 if off else 64
    else:
        expected_ma = 704 if off else 192
    if usb and not dc and off and civ:
        expected_ma -= 64            # enumerated host reduces the USB-only off current
    assert values["charge-current-ma"] == expected_ma, \
        f"{phase}: ChargeCurrent {values['charge-current-ma']} mA, expected {expected_ma} mA"
    assert values["charge-inhibited"] == (not external), f"{phase}: wrong CHG_INHIBIT"
    assert values["charge-led"] == (external and off), f"{phase}: wrong CHARGE LED"
    if not off:
        # Yellow lightning bolt within the battery outline; absent on battery alone.
        yellow = sum(r > 160 and g > 140 and b < 100
                     for r, g, b in screen.crop((100, 0, 126, 18)).getdata())
        assert (yellow > 10) == external, f"{phase}: wrong LCD charging icon"


class Qmp:
    def __init__(self, proc, timeout):
        self.proc = proc
        self.deadline = time.monotonic() + timeout
        self.buf = b""
        self.resets = 0
        self.read()
        self.cmd("qmp_capabilities")

    def read(self):
        while True:
            while b"\n" not in self.buf:
                left = self.deadline - time.monotonic()
                if left <= 0 or not select.select([self.proc.stdout], [], [], min(left, 30))[0]:
                    raise TimeoutError("QMP/guest clock did not progress; see qemu.log")
                data = os.read(self.proc.stdout.fileno(), 65536)
                if not data:
                    raise RuntimeError("QEMU exited; see qemu.log")
                self.buf += data
            line, self.buf = self.buf.split(b"\n", 1)
            reply = json.loads(line)
            if "event" in reply:
                self.resets += reply["event"] == "RESET"
                continue
            return reply

    def cmd(self, execute, **arguments):
        self.proc.stdin.write((json.dumps({"execute": execute, "arguments": arguments}) + "\n").encode())
        self.proc.stdin.flush()
        reply = self.read()
        if "error" in reply:
            raise RuntimeError(reply["error"])
        return reply["return"]

    def get(self, prop):
        return self.cmd("qom-get", path="/machine", property=prop)

    def hmp(self, line):
        return self.cmd("human-monitor-command", **{"command-line": line})

    def until(self, ms):
        while self.get("vclock-ms") < ms:
            if time.monotonic() >= self.deadline:
                raise TimeoutError(f"guest clock did not reach {ms} ms")
            time.sleep(0.05)


def check_case(a, source, root):
    run = root / source
    run.mkdir()
    machine = "icom-ic705" + {"battery": "", "usb": ",usb-cable=on",
                              "dc": ",dc-power=on", "both": ",usb-cable=on,dc-power=on"}[source]
    machine += f",usb-port={a.port}"
    external = source in ("dc", "both") or (source == "usb" and a.port != "none")
    qemu = next(p for p in probe_boot.QEMU_CANDIDATES if p.exists())
    fpga = a.flash.parent / "fpga-flash.bin"
    cmd = [str(qemu), "-M", machine, "-display", "none", "-kernel", str(a.flash),
           "-serial", "none", "-monitor", "none", "-qmp", "stdio",
           *probe_boot.board_args(fpga_flash=fpga if fpga.exists() else None, flash=a.flash)]
    if a.civ:
        probe_boot.chardev_backend(run / "civ", True)
        cmd += ["-chardev", f"pipe,id=civ,path={run / 'civ'}"]
    env = dict(os.environ, RZA1H_DEBUG="power,ic705i2c")
    with (run / "qemu.log").open("w") as log:
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log,
                                env=env)
        civ = None
        try:
            q = Qmp(proc, a.secs)
            states = {}

            def shot(name):
                path = run / f"{name}.ppm"
                q.cmd("screendump", filename=str(path))
                im = Image.open(path).convert("RGB")
                im.save(path.with_suffix(".png"))
                path.unlink()
                return im

            def state(name):
                values = {p: q.get(p) for p in ("vclock-ms", "power-led", "charge-led")}
                values["resets"] = q.resets
                # Hardware standby controls, then the firmware's power/charger state.
                values["standby"] = q.hmp("xp /1bx 0xfcfe0020").strip()
                values["source"] = q.hmp("xp /3bx 0x20380058").strip()
                values["charger"] = q.hmp("xp /8bx 0x2038715c").strip()
                for prop in ("charge-current-ma", "charge-inhibited"):
                    values[prop] = q.cmd("qom-get", path="/machine/charger", property=prop)
                states[name] = values
                (run / "states.json").write_text(json.dumps(states, indent=2) + "\n")
                print(f"{a.port}/{source} {name}: {json.dumps(values)}", flush=True)
                return values

            q.until(20000)
            before = shot("main-before")
            check_charge_state(a.port, source, "main-before", state("main-before"), before, a.civ)
            if a.civ and a.port != "none":
                civ = Civ(run / "civ", lambda line: None)
                assert civ.cmd(0x19, 0) == bytes([0x19, 0, RADIO]), "CI-V did not enumerate"
            assert q.get("power-led"), "POWER LED did not light at boot"
            q.cmd("qom-set", path="/machine", property="power-press", value=3000)
            q.until(30000)
            early = state("off-early")
            check_charge_state(a.port, source, "off-early", early, shot("off-early"), a.civ)
            q.until(48000)
            late = state("off-late")
            off = shot("off-late")
            check_charge_state(a.port, source, "off-late", late, off, a.civ)
            assert not early["power-led"] and not late["power-led"], "radio did not stay off"
            assert early["resets"] == late["resets"], "watchdog reset loop while switched off"
            assert off.getbbox() is None, "LCD did not blank while switched off"
            deep = "0xc0" in late["standby"]
            assert deep == (not external), "wrong standby mode for the supply"
            q.cmd("qom-set", path="/machine", property="power-press", value=1500)
            # Time the wake from the press, not from power-on: until() overshoots in deep
            # standby (51-55 s seen for 48 s), and on battery the wake is a full reset boot
            # that programs ChargeCurrent 192 mA before settling on 64 mA, so a fixed 70 s
            # sometimes caught it mid-boot. A cold boot is settled by 20 s (main-before).
            q.until(max(70000, late["vclock-ms"] + 25000))
            awake = state("awake")
            after = shot("main-after")
            check_charge_state(a.port, source, "awake", awake, after, a.civ)
            assert awake["power-led"], "POWER did not wake the radio"
            # Exclude the clock and supply icons. Frequency, mode and main controls must
            # return pixel-identical; this catches a splash, error dialog or charge screen.
            box = (0, 28, 400, 230)
            assert ImageChops.difference(before.crop(box), after.crop(box)).getbbox() is None, \
                "POWER did not return to the main screen"
            expected_resets = late["resets"] + (not external)
            assert awake["resets"] == expected_resets, "unexpected reset during POWER wake"
            if civ:
                assert civ.cmd(0x19, 0) == bytes([0x19, 0, RADIO]) and not civ.bad, \
                    "CI-V did not recover after POWER wake"
            q.cmd("quit")
            print(f"PASS: {a.port}/{source} switch-off, stable standby, POWER wake to main screen",
                  flush=True)
        finally:
            if civ:
                civ.close()
            if proc.poll() is None:
                proc.terminate()
            proc.wait(timeout=10)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--flash", type=Path, default=probe_boot.PRIVATE / "flash.bin")
    ap.add_argument("--out", type=Path, default=probe_boot.PRIVATE / "runs")
    ap.add_argument("--secs", type=int, default=900, help="wall-clock cap per supply")
    ap.add_argument("--source", choices=("battery", "usb", "dc", "both"), action="append",
                    help="default: battery, USB and DC; repeat to select cases")
    ap.add_argument("--usb-port", choices=("none", "sdp", "cdp", "dcp"), action="append",
                    help="USB port type (repeatable); default dcp")
    ap.add_argument("--civ", action="store_true",
                    help="attach USB CI-V via FIFOs; check ID before/after wake (default source usb)")
    a = ap.parse_args()
    sources = a.source or (("usb",) if a.civ else ("battery", "usb", "dc"))
    if a.civ and any(source not in ("usb", "both") for source in sources):
        ap.error("--civ needs --source usb or both (the backend implies a USB cable)")
    a.out.mkdir(parents=True, exist_ok=True)
    root = Path(tempfile.mkdtemp(prefix="standby-", dir=a.out)).resolve()
    print(f"run dir: {root}", flush=True)
    failed = False
    for port in a.usb_port or ("dcp",):
        a.port = port
        port_root = root / port
        port_root.mkdir()
        for source in sources:
            try:
                check_case(a, source, port_root)
            except (AssertionError, CivError, RuntimeError, TimeoutError) as e:
                print(f"FAIL: {port}/{source}: {e}", flush=True)
                failed = True
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
