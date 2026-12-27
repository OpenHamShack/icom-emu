#!/usr/bin/env python3
"""Make the settings-EEPROM seed that every panel.py radio boots from: English menus.

Drives a running `panel.py serve` (on the main screen, booted from blank or any seed)
through MENU > SET > Display > System Language > English, powers the radio off the way
a user would (holding POWER until main reaches standby, which is when it saves its
settings), and then copies the EEPROM images to private/ic9700/eeprom/ with save-eeprom.

Blank EEPROMs mean factory state, whose system language is Japanese. The setting is the
last-but-one row of SET > Display; with English chosen, the display-language row below
it disappears. Menu rows move one per MULTI frame, so the knob is stepped one detent at
a time. Each step is screenshotted to OUT/ so a wrong turn shows.

Usage: make_seed.py [--socket PATH] [--out DIR]
"""
from __future__ import annotations

import argparse
import time
from pathlib import Path

from keymap_sweep import Panel, CTL, WT

POWER_STATE = 0x2041039a        # 3 = power-off standby (bring-up.md gate 5)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--socket", default=str(CTL))
    ap.add_argument("--out", default=str(WT / "scratch/make_seed"))
    a = ap.parse_args()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    p = Panel(Path(a.socket))
    step = [0]

    def shot(name):
        step[0] += 1
        p.cmd(f"shot {out}/{step[0]:02d}_{name}.png")

    def touch(x, y):
        p.cmd(f"touch {x} {y}")
        time.sleep(0.4)
        p.cmd("release")
        time.sleep(2.5)

    def multi(n):
        for _ in range(n):
            p.cmd("enc MULTI 1")
            time.sleep(0.5)
        time.sleep(1.5)

    def state():
        r = p.cmd(f"hmp xp /1xb {POWER_STATE:#x}")
        return int(r.split()[-1], 16)

    for reg in range(0x0d, 0x12):           # clear main's key-snapshot lockout
        p.cmd(f"reg {reg:02x} 00")
    p.cmd("press MENU")
    time.sleep(2)
    touch(440, 180)                         # SET
    multi(8)                                # down to page 3, Display highlighted
    shot("set_page3")
    touch(200, 55)                          # Display
    multi(20)                               # down to page 6
    shot("display_page6")
    touch(200, 100)                         # System Language
    shot("language")
    touch(150, 55)                          # English
    shot("english")
    for _ in range(3):
        p.cmd("press EXIT")
        time.sleep(1.5)
    shot("main")
    # The firmware writes a changed setting to the EEPROMs lazily, some seconds later, and
    # power-off does not flush it: powering off right away lost the language write.
    time.sleep(30)
    p.cmd("key POWER down")
    t0 = time.time()
    while time.time() - t0 < 60 and state() != 3:
        time.sleep(0.5)
    p.cmd("key POWER up")
    if state() != 3:
        print("FAIL: the radio did not reach power-off standby; seed not saved")
        return 1
    time.sleep(2)
    p.cmd("save-eeprom")
    print(f"seed saved after power-off ({time.time() - t0:.0f} s); screenshots in {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
