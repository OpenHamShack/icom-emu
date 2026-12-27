#!/usr/bin/env python3
"""Check stock 705E140's low-pack shutdown and recovery on USB, entirely in QEMU.

Start the recovery scenario with a low pack at the main screen, raise it, and
verify that the shutdown latch survives voltage recovery until the firmware
switches off. POWER then restarts the recovered pack and PTT must transmit.
--cold-start starts with a pack that is already low at initial power-on instead.
Only hardware inputs are changed; RAM is read for assertions, never patched.
QMP uses stdio. Firmware-derived logs/screens stay under --out or private/.

SPDX-License-Identifier: GPL-2.0-or-later
"""

from __future__ import annotations

import argparse
import json
import subprocess
import tempfile
from pathlib import Path

from PIL import Image

import probe_boot
from standby_check import Qmp


def run(a, out: Path) -> None:
    qemu = next(p for p in probe_boot.QEMU_CANDIDATES if p.exists())
    flash = probe_boot.PRIVATE / "flash.bin"
    cmd = [str(qemu), "-M", "icom-ic705,usb-cable=on", "-display", "none",
           "-kernel", str(flash), "-serial", "none", "-monitor", "none",
           "-qmp", "stdio", "-S", *probe_boot.board_args(flash=flash)]
    (out / "cmd.json").write_text(json.dumps(cmd, indent=2) + "\n")
    states = {}
    with (out / "qemu.log").open("w") as log:
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log)
        try:
            q = Qmp(proc, a.secs)

            def setprop(path, prop, value):
                q.cmd("qom-set", path=path, property=prop, value=value)

            def pack(adc):
                # Pause so the CPU cannot sample half of a changed pack. The sub
                # CPU cross-check is approximately ADC H * 26/25 (0x2000bf5c).
                # Bytes 49/50 remain the board's normal thermistor value, 512.
                q.cmd("stop")
                setprop("/machine/soc/adc", "ch7", adc)
                raw = adc * 26 // 25
                setprop("/machine/subcpu", "status",
                        f"2d:{raw >> 7:02x},2e:{raw & 0x7f:02x}")
                q.cmd("cont")

            def wait(ms):
                q.until(q.get("vclock-ms") + ms)

            def state(name):
                q.cmd("stop")
                try:
                    def mem(addr, size):
                        path = out / "ram.tmp"
                        q.cmd("pmemsave", val=addr, size=size, filename=str(path))
                        data = path.read_bytes()
                        path.unlink()
                        return data

                    power = mem(0x2038715C, 0x46)
                    tx = mem(0x203809A0, 0x14)
                    sensors = mem(0x203E1DD0, 8)

                    def u16(data):
                        return int.from_bytes(data, "little")

                    s = dict(vms=q.get("vclock-ms"), resets=q.resets,
                             power_led=q.get("power-led"), charge_led=q.get("charge-led"),
                             inhibit=power[0x1A], grade=power[0x34],
                             mismatch=power[0x14], battery_test=power[0x32],
                             charge_state=power[0x39],
                             battery=u16(mem(0x203E1E84, 2)),
                             thermistor=u16(sensors[4:6]), crosscheck=u16(sensors[6:8]),
                             state=tx[0], status=tx[1], request=u16(tx[0x10:0x14]),
                             forward=q.cmd("qom-get", path="/machine/soc/adc", property="ch2"))
                    ppm = out / "screen.tmp.ppm"
                    q.cmd("screendump", filename=str(ppm))
                    with Image.open(ppm) as im:
                        im.save(out / f"{name}.png")
                        s["black"] = im.convert("RGB").getbbox() is None
                    ppm.unlink()
                    states[name] = s
                    print(f"{name}: {json.dumps(s, sort_keys=True)}", flush=True)
                    return s
                finally:
                    q.cmd("cont")

            def healthy(s):
                assert abs(s["battery"] - 800) <= 4, "ADC H has not recovered"
                assert s["crosscheck"] == 832 and s["thermistor"] == 512, "wrong pack inputs"
                assert s["mismatch"] == 0 and s["battery_test"] == 0, "pack sensor fault"

            if a.cold_start:
                pack(600)
                q.until(20000)
                low = state("cold-low")
                assert not low["power_led"] and low["black"], "low pack unexpectedly booted"
                # Startup refuses the low pack and stays off.
                # A recovered pack still needs a POWER press to turn the radio on.
                pack(800)
                wait(2000)
            else:
                q.cmd("cont")
                q.until(20000)
                boot = state("boot")
                assert boot["power_led"] and boot["status"] == 0x40 and not boot["inhibit"]
                pack(600)
                wait(2000)
                setprop("/machine", "ptt", True)
                wait(2000)
                low = state("low-ptt")
                assert low["inhibit"] == 1 and low["grade"] == 2, "low pack did not latch"
                assert abs(low["battery"] - 600) <= 4 and low["crosscheck"] == 624
                assert low["mismatch"] == 0 and low["thermistor"] == 512, "sensor fault"
                assert low["request"] & 0x400 and (low["state"], low["status"]) == (1, 0x80)
                assert low["forward"] == 0, "low pack transmitted"
                setprop("/machine", "ptt", False)
                pack(800)
                wait(2000)
                recovered = state("recovered-latched")
                healthy(recovered)
                assert recovered["power_led"] and recovered["inhibit"] == 1, \
                    "voltage recovery unexpectedly cancelled the shutdown latch"
                assert (recovered["state"], recovered["status"]) == (0, 0x40)
                assert recovered["forward"] == 0
                # 0x2000ca3c returns the shutdown request after 100 100-ms ticks.
                # Reinitialising the off-state power monitor clears the latch.
                wait(18000)
                off = state("automatic-off")
                assert not off["power_led"] and off["black"], "low-pack shutdown did not finish"
                assert off["inhibit"] == 0, "off-state reinitialisation did not clear inhibit"
                assert off["resets"] == boot["resets"], "unexpected reset during shutdown"

            resets = q.resets
            setprop("/machine", "power-press", 1500)
            wait(20000)
            awake = state("power-recovered")
            healthy(awake)
            assert awake["power_led"] and awake["inhibit"] == 0 and awake["grade"] == 2
            assert (awake["state"], awake["status"]) == (0, 0x40) and not awake["black"]
            # The initially rejected cold start wakes through the loader reset;
            # the running-radio shutdown stays in the live USB charge monitor.
            assert awake["resets"] == resets + int(a.cold_start), "wrong POWER wake reset count"
            setprop("/machine", "ptt", True)
            wait(2000)
            tx = state("recovered-ptt")
            assert tx["request"] & 0x400 and (tx["state"], tx["status"]) == (3, 0xBE)
            assert tx["inhibit"] == 0 and tx["forward"] > 0, "recovered pack cannot transmit"
            setprop("/machine", "ptt", False)
            wait(2000)
            rx = state("recovered-rx")
            assert (rx["state"], rx["status"]) == (0, 0x40) and rx["forward"] == 0
            q.cmd("quit")
        finally:
            if proc.poll() is None:
                proc.terminate()
            proc.wait(timeout=10)
            (out / "states.json").write_text(json.dumps(states, indent=2) + "\n")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", type=Path, default=probe_boot.PRIVATE / "runs")
    ap.add_argument("--secs", type=int, default=900, help="wall-clock cap")
    ap.add_argument("--cold-start", action="store_true", help="start low before initial boot")
    a = ap.parse_args()
    a.out.mkdir(parents=True, exist_ok=True)
    out = Path(tempfile.mkdtemp(prefix="lowpack-", dir=a.out)).resolve()
    print(f"run dir: {out}", flush=True)
    try:
        run(a, out)
    except (AssertionError, OSError, RuntimeError, TimeoutError) as e:
        print(f"FAIL: low-pack recovery: {e}", flush=True)
        return 1
    print("PASS: USB low pack, recovery, POWER restart and TX/RX", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
