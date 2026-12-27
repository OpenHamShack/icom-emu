#!/usr/bin/env python3
"""Check the IC-7300's transmit power path and its internal antenna tuner, end to end.

Built 23 Nov 2026 with sr595.c's DAC (IC121) and tuner.c. Boots stock firmware headless and
drives it as an operator would, over CI-V and the front panel's control socket, then reads
the result back from the radio itself (CI-V and the LCD) and from the board models' own
state: the DAC codes the firmware loaded (/machine/sr595 "dac"), the tuner's relays and
detectors (/machine/tuner "status") and the PA (/machine/dsp "tx-meters").

  RF POWER   5, 50 and 100 % over CI-V 14 0A, in RTTY (a carrier): POCV, the DAC code the
             firmware sends, is what its calibration (adjustment block +0x24) says; keyed,
             the PA gives that power and the radio's own Po meter (CI-V 15 11) reads it.
  TUNER      a push switches the tuner on (CI-V 1C 01 reads 1, TUNE shows top left); a 1.5 s
             hold tunes it: the firmware walks the relays through the tuner's serial bus
             until the network matches, and the tuner stays on (1C 01 back to 1, not 0).
             Four antennas: 25-30j ohms at 14.1 MHz, 120+50j at 7.1 MHz, 30+35j at 28.5 MHz,
             35-30j at 50.1 MHz, each SWR 2-3 (the tuner's range is 3:1). 50 MHz needs the
             board's diode matrix (ic7300.c): without it the radio stopped at 30 MHz. After the tune the PA sees SWR < 1.5,
             keyed at 50 W, on the PA model's and the radio's SWR meter (CI-V 15 12).
  out of range  an 8:1 antenna (400 ohms): the firmware gives up at once and switches the
             tuner off, as the manual says it does above 3:1.
  off        a push switches it off; TUNE goes.

Screens go to --out (default $RUNNER_OUT, or a scratch directory). Exits 0 when every check
passes. About three minutes on the build host:
    bash -c '"$PY" machines/ic7300/tools/tuner_check.py'

Transmit: the emulated radio only. Nothing radiates; it is unkeyed at the end whatever
happened.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from PIL import Image, ImageChops

sys.path.insert(0, str(Path(__file__).resolve().parent))
from build_riic_eeprom_image import tx_adjust  # noqa: E402
from fpctl_check import Civ, Fpctl, Qmp  # noqa: E402
from qemu_launch import FLASH, HERE, QEMU, RTC_PINNED, free_tcp_port  # noqa: E402

PY = sys.executable
TOOLS = Path(__file__).resolve().parent
TUNE_ICON = (0, 0, 56, 22)          # the TUNE box, left of the mode, on the main screen
RF_POINTS = (0, 3, 26, 128, 255)    # the firmware's RF POWER points for POCV (0x2018c59a)


def bcd(b: bytes) -> int:
    return int(b.hex())


def interp(x: float, xs, ys) -> float:
    for i in range(1, len(xs)):
        if x <= xs[i]:
            return ys[i - 1] + (ys[i] - ys[i - 1]) * (x - xs[i - 1]) / (xs[i] - xs[i - 1])
    return ys[-1]


def kv(text: str) -> dict:
    return dict(w.split("=", 1) for w in text.split() if "=" in w)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, default=Path(os.environ.get("RUNNER_OUT") or
                                                     tempfile.mkdtemp(prefix="tuner-")))
    ap.add_argument("--icount", default="shift=1,sleep=off")
    a = ap.parse_args()
    a.out.mkdir(parents=True, exist_ok=True)
    if not FLASH.exists():
        subprocess.run([PY, str(TOOLS / "build_flash.py")], check=True, stdout=subprocess.DEVNULL)
    eeprom = HERE / "riic2_eeprom.img"     # the auto-boot image, built as it is everywhere
    if not eeprom.exists():
        subprocess.run([PY, str(TOOLS / "build_riic_eeprom_image.py")], check=True,
                       stdout=subprocess.DEVNULL)
    work = Path(tempfile.mkdtemp(prefix="tun-"))
    civ_port = free_tcp_port()
    cmd = [str(QEMU), "-M", "icom-ic7300", "-display", "none", "-kernel", str(FLASH),
           "-monitor", "none", "-M", f"eeprom-image={eeprom}", "-icount", a.icount,
           *RTC_PINNED, "-serial", f"tcp:127.0.0.1:{civ_port},server=on,wait=off",
           "-qmp", f"unix:{work / 'q.sock'},server,nowait",
           "-chardev", f"socket,id=fpctl,path={work / 'fp.sock'},server=on,wait=off"]
    proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=open(a.out / "qemu.log", "w"))
    fails = []
    civ = None

    def check(what: str, ok: bool, detail) -> bool:
        print(f"{'PASS' if ok else 'FAIL'}  {what}: {detail}", flush=True)
        if not ok:
            fails.append(what)
        return ok

    try:
        q = Qmp(work / "q.sock")
        fp = Fpctl(work / "fp.sock")

        def get(path: str, prop: str) -> str:
            return q.cmd("qom-get", path=path, property=prop)["return"]

        def vms() -> int:
            return int(get("/machine", "vclock-ms"))

        def wait_vms(ms: int) -> None:
            end, deadline = vms() + ms, time.time() + 600
            while vms() < end and time.time() < deadline:
                time.sleep(0.1)

        def shot(name: str) -> Image.Image:
            q.cmd("screendump", filename=str(work / "s.ppm"))
            im = Image.open(work / "s.ppm").convert("RGB")
            im.save(a.out / f"{name}.png")
            return im

        def tuner() -> dict:
            return kv(get("/machine/tuner", "status"))

        def tuner_state() -> int:
            return civ.ask(b"\x1c\x01")[2]

        def keyed(seconds_ms: int = 1500) -> tuple[dict, int, int]:
            """Key, let the meters settle, read the PA and the radio's Po and SWR meters."""
            civ.ask(b"\x1c\x00\x01")
            try:
                wait_vms(seconds_ms)
                return (kv(get("/machine/dsp", "tx-meters")), bcd(civ.ask(b"\x15\x11")[2:4]),
                        bcd(civ.ask(b"\x15\x12")[2:4]))
            finally:
                civ.ask(b"\x1c\x00\x00")
                wait_vms(800)

        wait_vms(28000)
        civ = Civ(civ_port)
        check("radio up (CI-V 03 answers)", len(civ.ask(b"\x03")) >= 6, "ok")
        check("RTTY mode", civ.ask(b"\x06\x04") == b"\xfb", "06 04 -> FB")

        # --- RF POWER through IC121's POCV ---------------------------------------------------
        cal = tx_adjust()[0x24:0x29]      # band group 0 (HF), what the image carries
        meters = {}
        for rf, watts in ((13, 5.1), (128, 50.2), (255, 100.0)):
            civ.ask(bytes([0x14, 0x0a]) + bytes.fromhex(f"{rf:04d}"))
            wait_vms(600)
            pocv = int(kv(get("/machine/sr595", "dac"))["POCV"])
            want = round(interp(rf, RF_POINTS, cal))
            check(f"RF POWER {rf}/255 -> POCV", abs(pocv - want) <= 1,
                  f"{pocv} (calibration says {want})")
            pa, po, swr = keyed()
            got = float(pa["po"].rstrip("W"))
            # 5 %: the firmware interpolates the square law linearly between its 10 W and
            # 1.2 W points, so it lands low, as a real radio calibrated at those points would
            tol = 0.3 if watts < 10 else 0.1
            check(f"RF POWER {rf}/255 keyed: PA output", abs(got - watts) <= tol * watts,
                  f"{got:.1f} W for {watts} W (POCV {pocv})")
            meters[rf] = po
            shot(f"1-tx-rf{rf}")
        check("Po meter (CI-V 15 11) at 50 W", 133 <= meters[128] <= 153, meters[128])
        check("Po meter at 100 W", 203 <= meters[255] <= 223, meters[255])
        check("Po meter rises with RF POWER", 0 < meters[13] < meters[128] < meters[255], meters)
        civ.ask(b"\x14\x0a\x01\x28")      # 50 %

        # --- the tuner ------------------------------------------------------------------------
        check("tuner off after boot (1C 01)", tuner_state() == 0, tuner_state())
        before = shot("2-tuner-off")
        check("push TUNER", fp.cmd("hold 0d 1 150") == "ok", "ok")
        wait_vms(1000)
        check("tuner on (1C 01)", tuner_state() == 1, tuner_state())
        on = shot("3-tuner-on")
        check("TUNE shows", ImageChops.difference(before.crop(TUNE_ICON),
                                                 on.crop(TUNE_ICON)).getbbox() is not None,
              "the TUNE box changed")

        for i, (freq, load) in enumerate(((14_100_000, "25-30j"), (7_100_000, "120+50j"),
                                          (28_500_000, "30+35j"), (50_100_000, "35-30j"))):
            r = civ.ask(b"\x05" + bytes.fromhex(f"{freq:010d}")[::-1])
            wait_vms(800)
            check(f"tuned to {freq / 1e6} MHz (CI-V 05, 03)", civ.freq() == freq,
                  f"05 -> {r.hex()}, 03 -> {civ.freq()}")
            # RF POWER is kept per band group (HF, 50 MHz, 70 MHz): 6 m arrives at its own
            # setting, 100 % from the factory, not HF's 50 %. Set it so every tune keys at 50 W.
            if freq > 30_000_000:
                check(f"{freq / 1e6} MHz has its own RF POWER (100 %, not HF's 50 %)",
                      civ.level(0x0a) == 255, civ.level(0x0a))
            civ.ask(b"\x14\x0a\x01\x28")
            wait_vms(300)
            q.cmd("qom-set", path="/machine/tuner", property="antenna-load", value=load)
            pa, _, swr0 = keyed(800)
            mhz = freq / 1e6
            check(f"{mhz} MHz, {load} ohms: mismatched before the tune",
                  float(pa["swr"]) > 1.9, f"PA sees SWR {pa['swr']} (meter {swr0})")
            t0 = vms()
            fp.cmd("hold 0d 1 1500")
            states = []
            while vms() - t0 < 20000:
                states.append(tuner_state())
                if states[-1] != 2 and vms() - t0 > 2500:
                    break
                wait_vms(200)
            took = (vms() - t0) / 1000
            st = tuner()
            check(f"{mhz} MHz: tuned and still on", 2 in states and states[-1] == 1,
                  f"1C 01 went {states[0]}..{states[-1]} in {took:.1f} s, "
                  f"relays {st['relays']} (l={st['l']} c={st['c']}), "
                  f"{st['pulses']} relay pulses")
            pa, po, swr = keyed()
            check(f"{mhz} MHz: matched, keyed at 50 W",
                  float(pa["swr"]) < 1.5 and abs(float(pa["po"].rstrip("W")) - 50) < 5,
                  f"PA sees SWR {pa['swr']}, Zin {tuner()['zin']}; SWR meter {swr} "
                  f"(was {swr0}); Po {pa['po']}")
            check(f"{mhz} MHz: radio's SWR meter (CI-V 15 12) low", swr < 48, swr)
            shot(f"4-tuned-{i}-{freq // 1000}kHz")

        civ.ask(b"\x05" + bytes.fromhex(f"{14_100_000:010d}")[::-1])
        wait_vms(800)
        q.cmd("qom-set", path="/machine/tuner", property="antenna-load", value="400")
        fp.cmd("hold 0d 1 1500")
        wait_vms(3000)
        check("8:1 antenna: the firmware gives up and switches the tuner off",
              tuner_state() == 0, f"1C 01 = {tuner_state()}")
        shot("5-out-of-range")

        q.cmd("qom-set", path="/machine/tuner", property="antenna-load", value="25-30j")
        fp.cmd("hold 0d 1 150")
        wait_vms(1000)
        check("push TUNER: on again", tuner_state() == 1, tuner_state())
        fp.cmd("hold 0d 1 150")
        wait_vms(1000)
        check("push TUNER: off", tuner_state() == 0, tuner_state())
        off = shot("6-tuner-off-again")
        check("TUNE gone", ImageChops.difference(before.crop(TUNE_ICON),
                                                off.crop(TUNE_ICON)).getbbox() is None,
              "the TUNE box is as before")
    finally:
        if civ:
            try:
                civ.ask(b"\x1c\x00\x00")
            except (OSError, RuntimeError):
                pass
        proc.kill()
    print(f"{'PASS' if not fails else 'FAIL'}: tuner check, {len(fails)} failure(s); "
          f"screens in {a.out}")
    return 1 if fails else 0


if __name__ == "__main__":
    raise SystemExit(main())
