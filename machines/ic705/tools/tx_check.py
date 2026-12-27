#!/usr/bin/env python3
"""Check stock 705E140 microphone PTT on battery, with and without USB CI-V.

Only QEMU's local sockets or FIFOs are used. The firmware must reach TX state 3 (the solid
red icon), report forward power, then return to RX. A pending request/state 1 is
not transmission. Also check a USB cable without a CI-V backend, and that a low
battery still inhibits TX. Screens and a small RAM-state log go under --out.
"""

from __future__ import annotations

import argparse
import json
import shlex
import subprocess
import tempfile
import time
from pathlib import Path

from PIL import Image

import probe_boot
from civ_check import Civ, CivError, MAIN_SCREEN_VMS, RADIO


def run_case(case: str, out: Path, secs: int, usb_port: str = "dcp", pipe: bool = False) -> bool:
    out.mkdir(parents=True)
    qemu = next(p for p in probe_boot.QEMU_CANDIDATES if p.exists())
    flash = probe_boot.PRIVATE / "flash.bin"
    # Keep socket paths short even when --out names a deep worktree directory.
    with tempfile.TemporaryDirectory(prefix="705tx-") as tmp:
        work = Path(tmp)
        machine = f"icom-ic705,usb-port={usb_port}"
        if case == "usb":
            machine += ",usb-cable=on"
        cmd = [str(qemu), "-M", machine, "-display", "none",
               "-kernel", str(flash), "-serial", "none", "-monitor", "none",
               "-qmp", probe_boot.chardev_backend(work / "qmp", pipe),
               *probe_boot.board_args(flash=flash)]
        if case == "civ":
            if pipe:
                probe_boot.chardev_backend(work / "civ", True)
            backend = (f"pipe,id=civ,path={work / 'civ'}" if pipe else
                       f"socket,id=civ,path={work / 'civ'},server=on,wait=off")
            cmd += ["-chardev", backend]
        (out / "cmd").write_text(shlex.join(cmd) + "\n")
        checks = []
        states = {}
        icons = {}

        def check(name: str, ok: bool, detail: str = "") -> None:
            checks.append(ok)
            print(f"{'PASS' if ok else 'FAIL'}: {usb_port}/{case}: {name} {detail}", flush=True)

        with (out / "qemu.log").open("w") as log:
            proc = subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT)
            q = None
            civ = None
            try:
                q = probe_boot.Qmp(work / "qmp")
                deadline = time.monotonic() + secs

                def qcmd(name: str, **args):
                    reply = q.cmd(name, **args)
                    if "error" in reply:
                        raise RuntimeError(f"{name}: {reply['error']}")
                    return reply.get("return")

                def now() -> int:
                    return qcmd("qom-get", path="/machine", property="vclock-ms")

                def until(ms: int) -> None:
                    while now() < ms:
                        if proc.poll() is not None:
                            raise RuntimeError(f"QEMU exited: {proc.returncode}")
                        if time.monotonic() >= deadline:
                            raise TimeoutError(f"guest clock did not reach {ms} ms")
                        time.sleep(0.1)

                def snapshot(name: str) -> dict:
                    qcmd("stop")
                    try:
                        def mem(addr: int, size: int) -> bytes:
                            path = work / "ram"
                            qcmd("pmemsave", val=addr, size=size, filename=str(path))
                            return path.read_bytes()

                        main = mem(0x20380000, 0xC00)
                        power = mem(0x2038715C, 0x46)
                        sensors = mem(0x203E1E30, 0x80)
                        state = dict(state=main[0x9A0], status=main[0x9A1],
                                     request=int.from_bytes(main[0x9B0:0x9B4], "little"),
                                     published=main[0x6F4], source=main[0x59],
                                     cable_detected=not bool(main[0xB4C]),
                                     charger_type=main[0xC1],
                                     grade=power[0x34], battery_test=power[0x32],
                                     inhibit=power[0x1A],
                                     battery=int.from_bytes(sensors[0x54:0x56], "little"),
                                     forward=int.from_bytes(sensors[0x46:0x48], "little"),
                                     adc_forward=qcmd("qom-get", path="/machine/soc/adc",
                                                      property="ch2"))
                        states[name] = state
                        ppm = work / "screen.ppm"
                        qcmd("screendump", filename=str(ppm))
                        with Image.open(ppm) as im:
                            im.save(out / f"{name}.png")
                            icon = im.convert("RGB").crop((0, 0, 43, 22))
                            icons[name] = icon.tobytes()
                            state["icon_red"] = sum(r > 180 and g < 80 and b < 80
                                                    for r, g, b in icon.getdata())
                        print(f"  {name}: {json.dumps(state, sort_keys=True)}", flush=True)
                        return state
                    finally:
                        qcmd("cont")

                def rx(s: dict) -> bool:
                    return (s["state"] == 0 and s["status"] == 0x40 and
                            s["request"] == 0 and not s["published"] & 0x80 and
                            s["adc_forward"] == 0)

                until(MAIN_SCREEN_VMS)
                if case == "civ" and usb_port != "none":
                    civ = Civ(work / "civ", lambda line: None)
                    check("USB CI-V enumerated", civ.cmd(0x19, 0) == bytes([0x19, 0, RADIO]))
                before = snapshot("rx-before")
                cable = case != "battery" and usb_port != "none"
                check("USB and charger see the same cable",
                      before["cable_detected"] == cable and
                      qcmd("qom-get", path="/machine/soc/usb[0]", property="vbus") == cable and
                      qcmd("qom-get", path="/machine/charger", property="usb-power") == cable and
                      qcmd("qom-get", path="/machine/usb-detect", property="usb-power") == cable and
                      before["charger_type"] ==
                      ({"sdp": 1, "cdp": 3, "dcp": 3}[usb_port] if cable else 0))
                check("battery in RX, no inhibit", rx(before) and before["source"] == 2 and
                      before["grade"] == 2 and before["inhibit"] == 0)
                qcmd("qom-set", path="/machine", property="ptt", value=True)
                until(now() + 2000)
                tx = snapshot("ptt-held")
                check("PTT reaches TX with Po > 0", tx["request"] & 0x400 != 0 and
                      tx["state"] == 3 and tx["status"] == 0xBE and
                      tx["published"] & 0x80 != 0 and tx["forward"] > 0 and
                      tx["adc_forward"] > 0)
                check("TX icon is solid red", tx["icon_red"] >= 400 and
                      tx["icon_red"] > before["icon_red"] + 150)
                # Check it remains keyed, not just a brief transition through state 3.
                until(now() + 1000)
                held = snapshot("ptt-still-held")
                check("TX stays on while PTT is held", held["state"] == 3 and
                      held["forward"] > 0 and held["adc_forward"] > 0)
                qcmd("qom-set", path="/machine", property="ptt", value=False)
                until(now() + 2000)
                after = snapshot("rx-after")
                check("PTT release returns to RX", rx(after) and
                      icons["rx-after"] == icons["rx-before"])
                if civ:
                    check("USB CI-V still answers in RX",
                          civ.cmd(0x19, 0) == bytes([0x19, 0, RADIO]) and not civ.bad)
                # Exercise the real battery gate as well: do not let a USB fix
                # silently turn TX permission into an unconditional success.
                # With a supply connected the sub CPU also reports the pack voltage
                # (bytes 45/46, about ADC H * 26/25; ic705.c), and 0x2000bf5c faults
                # when the two disagree, so a real low pack moves both together.
                # Moving ADC H alone would test that mismatch fault instead.
                def pack(adc: int) -> None:
                    qcmd("qom-set", path="/machine/soc/adc", property="ch7", value=adc)
                    if cable:
                        raw = adc * 26 // 25
                        qcmd("qom-set", path="/machine/subcpu", property="status",
                             value=f"2d:{raw >> 7:02x},2e:{raw & 0x7f:02x}")

                pack(600)
                until(now() + 2000)
                qcmd("qom-set", path="/machine", property="ptt", value=True)
                until(now() + 2000)
                low = snapshot("low-battery-ptt")
                # On battery the gate is the grade (0x2000d548). With a charger
                # connected the firmware sets its charge/power inhibit byte instead
                # and the grade stays 2; either way TX must stay in state 1.
                gated = low["grade"] == 1 or (cable and low["inhibit"] != 0)
                check("low battery still inhibits TX", gated and
                      low["request"] & 0x400 != 0 and low["state"] == 1 and
                      low["status"] == 0x80 and low["forward"] == 0 and
                      low["adc_forward"] == 0)
                qcmd("qom-set", path="/machine", property="ptt", value=False)
                pack(800 if cable else 0x380)   # the machine's start-up pack (ic705.c)
                until(now() + 2000)
                restored = snapshot("battery-restored")
                # 0x2000ca3c latches a shutdown request until power-state
                # reinitialisation; voltage recovery alone does not cancel it.
                # lowpack_check.py checks automatic switch-off, POWER and TX.
                check("battery and RX restored", rx(restored) and restored["grade"] == 2 and
                      abs(restored["battery"] - (800 if cable else 0x380)) <= 4 and
                      restored["inhibit"] == int(cable))
            except (CivError, OSError, RuntimeError, TimeoutError) as e:
                check("run completed", False, str(e))
            finally:
                if civ:
                    civ.close()
                if q and proc.poll() is None:
                    q.cmd("quit")
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
                (out / "states.json").write_text(json.dumps(states, indent=2) + "\n")
        return bool(checks) and all(checks)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", type=Path,
                    default=probe_boot.PRIVATE / "runs" / time.strftime("tx-%Y%m%d-%H%M%S"))
    ap.add_argument("--case", choices=("battery", "usb", "civ"), action="append",
                    help="run just this case (repeatable); default all three")
    ap.add_argument("--secs", type=int, default=600, help="wall-clock cap per case")
    ap.add_argument("--usb-port", choices=("none", "sdp", "cdp", "dcp"), action="append",
                    help="USB port type (repeatable); default dcp")
    ap.add_argument("--pipe", action="store_true", help="use local FIFOs for CI-V and QMP")
    a = ap.parse_args()
    results = [run_case(case, a.out.resolve() / port / case, a.secs, port, a.pipe)
               for port in (a.usb_port or ["dcp"])
               for case in (a.case or ["battery", "usb", "civ"])]
    print(f"{sum(results)}/{len(results)} TX cases passed; screens and RAM states in {a.out}")
    return 0 if all(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
