#!/usr/bin/env python3
"""Find which front key bit is EXIT: open MENU (bit 3), press a candidate, see if the
main screen comes back. Needs a running `panel.py serve` showing the main screen.
Usage: find_exit.py BIT [BIT...]"""
import sys
import time
from keymap_sweep import Panel, CTL, diff, WT

p = Panel(CTL)
out = WT / "scratch/keymap"
out.mkdir(parents=True, exist_ok=True)


def press(bit, hold=0.8, settle=1.5):
    p.cmd(f"bit {bit} down")
    time.sleep(hold)
    p.cmd(f"bit {bit} up")
    time.sleep(settle)


base = p.shot(out / "exit_base.png")
for b in map(int, sys.argv[1:]):
    press(3)                        # MENU
    menu = p.shot(out / "exit_menu.png")
    if diff(base, menu) < 1000:
        print(f"MENU did not open before bit {b}; stopping")
        break
    press(b)
    n = diff(base, p.shot(out / "exit_try.png"))
    print(f"bit {b:2d}: {'EXIT' if n == 0 else f'{n} px from main'}", flush=True)
    if n == 0:
        break
    press(3)                        # MENU again closes it, for the next candidate
