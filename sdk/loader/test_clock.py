#!/usr/bin/env python3
r"""Emulator test for hb_clock32() (sdk/runtime/clock.c, sdk/api/clock.md).

The clock is built from the RTOS tick count and OSTM0's interval down-count, and the hard part
is the reload, when CNT has started a new tick and the count has not caught up yet. This runs
the real runtime code in the firmware it is meant for: the test app (sdk/loader/test_apps/
clock) reads the clock back to back from the UI loop and, at the same time, from the audio hook
in the 250 us tick ISR, which is where a reload can be caught half-counted. Over
--seconds of guest time (tens of thousands of reloads) it checks:

- no reading in either context is earlier than the one before it;
- every reading lies within its tick-count window (count before .. one past count after);
- the clock advanced as far as QEMU's virtual clock did, to within the measurement's slack;
- the reload corrections fired (so the test exercised what it is for).

Then EXIT unloads the app and clears the hook.

    python3 sdk/loader/test_clock.py [--seconds 20] [--icount shift=1|off]

Exits non-zero on the first failed check.
"""

from __future__ import annotations

import argparse
import os
import struct
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
sys.path.insert(0, str(HERE))
import test_emu as lt  # noqa: E402  (the loader test's Emu/nm/check helpers)

SCRATCH = REPO / "scratch" / "homebrew" / "clock"
APP_SRC = HERE / "test_apps" / "clock"
HZ = 32_000_000
READER = struct.Struct("<5I?")          # main.c's struct reader: n, back, off, max_step, last, have


def sh(*cmd, **kw):
    subprocess.run([str(c) for c in cmd], check=True, **kw)


def build() -> tuple[Path, Path]:
    SCRATCH.mkdir(parents=True, exist_ok=True)
    sh(sys.executable, HERE / "build.py")
    flash = SCRATCH / "flash.bin"
    sh(sys.executable, REPO / "machines/ic7300/tools/build_flash.py",
       lt.PROFILE.output, flash, stdout=subprocess.DEVNULL)
    app = SCRATCH / "CLOCK.BIN"
    sh(sys.executable, REPO / "sdk/tools/build_app.py", "--keep", APP_SRC / "build", "-o", app,
       APP_SRC / "main.c")
    card = SCRATCH / "sdcard.img"
    sh(sys.executable, REPO / "machines/ic7300/tools/build_sdcard.py", "-o", card,
       "--size-mb", "128", stdout=subprocess.DEVNULL)
    sh("mmd", "-i", f"{card}@@1M", "::homebrew")
    sh("mcopy", "-i", f"{card}@@1M", app, "::homebrew/")
    return flash, card


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--shots", type=Path, default=SCRATCH / "shots")
    ap.add_argument("--boot-wait", type=float, default=30.0, help="guest seconds")
    ap.add_argument("--seconds", type=float, default=20.0, help="guest seconds of readings")
    ap.add_argument("--icount", default="shift=1",
                    help="-icount SPEC, or 'off'. With it the tick never falls behind the "
                         "virtual clock, so the clock can be held to it. 'off' checks the UI "
                         "loop only, with interrupts moved about by the host's load: without "
                         "-icount no audio blocks reach the hook, and the tick can lose time "
                         "against the virtual clock")
    ap.add_argument("--log", type=Path, help="QEMU stderr to this file")
    args = ap.parse_args()
    args.shots.mkdir(parents=True, exist_ok=True)

    flash, card = build()
    loader = lt.nm(HERE / "build" / "loader.elf")
    app = lt.nm(APP_SRC / "build" / "app.elf")
    api = loader["g_api"]

    proc = lt.launch_qemu(flash, card, env=dict(os.environ),
                          extra=[] if args.icount == "off" else ["-icount", args.icount],
                          stderr=open(args.log, "w") if args.log else subprocess.DEVNULL)
    check = lt.check
    try:
        emu = lt.Emu.connect(args.shots, proc)
        emu.boot(args.boot_wait)
        reader = lambda sym: READER.unpack(emu.read(app[sym], READER.size))

        lt.open_picker(emu)
        check(lt.picker_labels(emu) == [b"CLOCK"], "picker lists CLOCK")
        emu.touch(150, lt.ROW_Y[0], 0)
        emu.expect(lambda: emu.word(api + 8) != 0, "app resident (idle hook set)", 90)
        check(emu.word(api + 16) == app["isr"], "its reader is on the audio hook")
        exact = args.icount != "off"
        emu.expect(lambda: reader("g_ui")[0] > 1000 and (reader("g_isr")[0] > 1000 or not exact),
                   "both readers running" if exact else "the UI reader running", 20)

        def paused():
            """The ISR's latest reading and QEMU's virtual clock at one guest instant."""
            q = lt.qmp_open(lt.QMP)
            rd = lambda a: int(lt.qmp_cmd(q, "human-monitor-command",
                                          **{"command-line": f"xp /1wx {a:#x}"})["return"]
                               .split()[-1], 16)
            lt.qmp_cmd(q, "stop")
            vm_ms = lt.qmp_cmd(q, "qom-get", path="/machine", property="vclock-ms")["return"]
            v = (rd(app["g_isr"] + 16), vm_ms)
            lt.qmp_cmd(q, "cont")
            q.close()
            return v

        owed = lambda: (emu.word(app["hb__clock_owed_gic"]), emu.word(app["hb__clock_owed_seen"]))
        isr0, ui0, owed0 = reader("g_isr"), reader("g_ui"), owed()
        c0, v0 = paused()
        emu.gsleep(args.seconds)
        c1, v1 = paused()
        isr1, ui1, owed1 = reader("g_isr"), reader("g_ui"), owed()

        ticks = v1 - v0                 # RTOS ticks (reloads), to within a few in a thousand
        for name, r0, r1 in (("tick ISR", isr0, isr1), ("UI loop", ui0, ui1)):
            n, back, off = (r1[i] - r0[i] for i in range(3))
            max_step = r1[3]
            print(f"     {name}: {n} readings, largest step {max_step / HZ * 1e3:.2f} ms")
            check(back == 0 and r1[1] == 0, f"  {name}: never backwards ({r1[1]} in all)")
            check(off == 0 and r1[2] == 0,
                  f"  {name}: every reading within its tick-count window ({r1[2]} outside)")
        # The emulated DSP's blocks come at 1333/s when the host keeps up, fewer on a busy one:
        # thousands either way, spread over all the reloads.
        if not exact:
            print(f"     clock advanced {((c1 - c0) & 0xFFFFFFFF) / HZ * 1000:.2f} ms, virtual "
                  f"clock {v1 - v0} ms (not compared without -icount)")
            emu.press("EXIT", 0)
            emu.expect(lambda: emu.word(api + 8) == 0, "EXIT: app gone")
            print("ALL PASS (UI loop only)")
            return
        check(isr1[0] - isr0[0] > ticks // 4, f"  ...the ISR read it through the reloads "
              f"({isr1[0] - isr0[0]} readings, ~{ticks} reloads)")
        gic, seen = owed1[0] - owed0[0], owed1[1] - owed0[1]
        print(f"     a reload owed to the tick count: {gic} seen at the GIC, {seen} from an "
              f"earlier reading")
        check(gic > 0, "  ...the GIC correction fired")
        clock_ms = ((c1 - c0) & 0xFFFFFFFF) / HZ * 1000
        # Slack: vclock-ms is whole ms, and the ISR's reading is up to a block (0.75 ms, plus
        # pump jitter and a lost block) older than the pause, at each end.
        check(abs(clock_ms - (v1 - v0)) <= 3.0,
              f"clock advanced {clock_ms:.2f} ms, QEMU's virtual clock {v1 - v0} ms")

        emu.press("EXIT", 0)
        emu.expect(lambda: emu.word(api + 8) == 0, "EXIT: app gone")
        check(emu.word(api + 16) == 0, "  ...and the audio hook cleared")
        check(proc.poll() is None, "emulator still running")
        print("ALL PASS")
    finally:
        proc.terminate()
        proc.wait()


if __name__ == "__main__":
    main()
