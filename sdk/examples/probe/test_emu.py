#!/usr/bin/env python3
r"""Emulator test for the probe: it measures, reports on CI-V and to the SD card, and changes
nothing.

    bash -c '"$PY" sdk/examples/probe/test_emu.py'
    test_emu.py [--seconds 45] [--out DIR]

Builds the loader firmware into a flash image (build_flash.py, the quick way in: rehearse.py
installs it through the radio's own SD update instead), PROBE.BIN onto a card, boots, opens
MENU > SET > SD Card > Homebrew Apps. It first starts CTRL, a control app that does nothing
but wait for EXIT, to see what a launch writes by itself: the firmware records the tapped row
in EEPROM (4 bytes at 0x1f58), before the app runs. Then it starts PROBE. From just before
the tap to just after EXIT (probe_emu.run_probe):

  - the flash file is byte-identical, and the spibsc log has no flash command;
  - the EEPROM file is byte-identical but for that row record, and the riic log has no other
    I2C write transaction (both files are written back by QEMU the moment the firmware
    changes them);
  - the DSP model never reports transmit.

Then, with the emulator stopped, \homebrew\probe.log comes off the card and must hold exactly
the lines that came out of CI-V, in order, with every measurement tag, the exit line, and no
SD failure. The CI-V capture, the log, the status-page screenshots (the probe's own canvas, no
Icom pixels) and a pretty-printed copy go to --out.
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import probe_emu as pe  # noqa: E402
import read_probe  # noqa: E402

TAGS = ["start", "id", "clk", "cpu", "tasks", "mem", "heap", "stack", "audio", "link", "exit"]


def check(cond: bool, what: str) -> None:
    print(("PASS " if cond else "FAIL ") + what, flush=True)
    if not cond:
        sys.exit(1)


def say(s: str) -> None:
    print(s, flush=True)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=float, default=45.0, help="guest seconds to let it run")
    ap.add_argument("--boot-wait", type=float, default=35.0)
    ap.add_argument("--out", default=os.environ.get("RUNNER_OUT", str(Path.cwd() / "probe-test-out")))
    ap.add_argument("--keep", action="store_true", help="keep the work directory")
    a = ap.parse_args()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="probe-", dir=os.environ.get("TMPDIR")))
    r = None
    try:
        say("-- build: loader, flash, PROBE.BIN, card")
        loader_dat, loader = pe.build_loader(work)
        chip, eeprom, card = work / "chip.bin", work / "eeprom.img", work / "sd.img"
        pe.build_chip(loader_dat, chip, eeprom)
        app_bin, app = pe.build_probe(work)
        ctrl_bin, _ = pe.build_control(work)
        pe.build_card(card, {"homebrew/PROBE.BIN": app_bin, "homebrew/CTRL.BIN": ctrl_bin})

        say("-- boot")
        r = pe.Radio(work, chip, eeprom, card, "t", out)
        check(r.power_on(), "radio waits for POWER, pressed")
        r.boot(a.boot_wait)             # of the firmware's time
        check(r.open_picker(), "MENU > SET > SD Card > Homebrew Apps opens the picker")
        r.shot("1-picker")
        check(r.eeprom_quiet(), "the menus' own EEPROM saves have landed")
        say("-- control: CTRL (row 0), an app that only waits for EXIT")
        pe.run_control(r, loader, 0, say, check)
        say("-- PROBE (row 1)")
        found = pe.run_probe(r, loader, app, 1, a.seconds, say, check)
        sd_failures = r.word(app["g_sd_failures"])
        sd_rc = r.word(app["g_sd_last_rc"])
        sd_step = r.word(app["g_sd_fail_step"])
        r.stop()
        r = None

        (out / "civ.bin").write_bytes(found["civ"])
        log = work / "probe.log"
        check(sd_failures == 0, f"no SD append failed (first failure: step {sd_step}, rc {sd_rc:#x})")
        check(pe.card_get(card, "homebrew/probe.log", log), r"\homebrew\probe.log is on the card")
        shutil.copy(log, out / "probe.log")
        sd_lines = log.read_bytes().decode("ascii").split("\r\n")
        check(sd_lines[-1] == "", "the log ends with CR LF")
        sd_lines = sd_lines[:-1]
        civ_lines, fr = found["lines"], found["reader"]
        say(f"     {len(sd_lines)} lines in the log, {len(civ_lines)} from CI-V; "
            f"{fr.lost_frames} frames lost, {fr.other_frames} other frames")
        check(civ_lines == sd_lines, "CI-V carried exactly the log's lines, in order")
        parsed = [read_probe.parse_line(s) for s in sd_lines]
        check(all(parsed), "every line parses")
        check([p.n for p in parsed] == list(range(1, len(parsed) + 1)), "line numbers run 1..n")
        tags = {p.tag for p in parsed}
        check(all(t in tags for t in TAGS), f"every tag present: {sorted(tags)}")
        whys = {p.tag for p in parsed if p.why}
        check(all(t in whys for t in TAGS), "every tag has its .why line")
        ex = [p for p in parsed if p.tag == "exit" and not p.why][-1]
        check(ex.fields.get("sd_failures") == "0" and ex.fields.get("civ_skipped") == "0",
              f"exit line: {ex.raw}")
        check(found["flushes"] >= 3, f"at least three windows ({found['flushes']})")
        slots = {p.fields.get("slot") for p in parsed if p.tag == "id" and "slot" in p.fields}
        check(slots == {"A"}, f"id says slot A booted (build_flash leaves the marker erased): {slots}")

        with open(out / "pretty.txt", "w") as f:
            subprocess.run([sys.executable, str(HERE / "read_probe.py"), "--log", str(log)],
                           stdout=f, stderr=subprocess.STDOUT)
        say(f"-- outputs in {out}")
        print("ALL PASS")
        return 0
    finally:
        if r:
            r.stop()
        for p in work.glob("*-qemu.log"):
            shutil.copy(p, out / p.name)
        if not a.keep:
            shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
