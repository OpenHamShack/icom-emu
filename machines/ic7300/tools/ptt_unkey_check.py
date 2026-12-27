#!/usr/bin/env python3
"""Key and unkey the IC-7300 over CI-V and check that it keeps running: PASS/FAIL.

    ptt_unkey_check.py [--dat private/ic7300/versions/7300_142.dat] [--icount shift=1,sleep=off]
                       [--cycles 3] [--key-seconds 1] [--eeprom IMG] [--qemu-arg ARG]...
                       [--hold --gdb PORT]

Built 27 Dec 2026 for a report that stock 1.42 froze (UI tick stopped, CI-V unanswered) right
after a CI-V unkey under -icount shift=1,sleep=off, and not without -icount. It boots stock
firmware headless (fw_smoke.py's Radio, dsp-raw on as OHS runs it), waits for the main screen,
then for each cycle sends CI-V 1C 00 01 (transmit), holds it, sends 1C 00 00 (receive), and
checks that
  - the firmware went into transmit and came out again (the control socket's ptt=, the
    firmware's own word to the DSP), and
  - over the next three guest seconds the guest clock (vclock-ms) advances, the UI's 250 Hz
    tick byte (fw_profile.c ui_tick) keeps changing, and CI-V 03 (read frequency) answers.

The report did not reproduce: stock 1.42 passes here under -icount and without it, with dsp-raw,
an audio chardev, the reporter's EEPROM and keys held 10 s to 70 s. What stopped in the
reporter's run was an OHS hooked flash (stock 1.42 plus OHS's boot hook) handing over to
OHS7300.BIN from the SD card once the radio left transmit. That is the hook's design, and it
happens the same way without -icount: stock's tick and CI-V stop because stock is no longer
running, and OHS's console on the USB port answers. So this stays as a regression check of the
stock TX->RX path under -icount, the path the report suspected.

--icount off runs it without -icount, as a control on the workstation. On the build host stock never answered
CI-V within 120 guest s without -icount (27 Dec 2026, runs 1227-005243-34b0bc and
1227-010233-f026eb, while the -icount run passed), the host-time tick loss README.md's
open issue 6 describes, so gate on the default. --hold leaves QEMU running after a failure (with
--gdb PORT open), for a look at where the CPU is.
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fw_smoke import Radio, civ_reply, power_up  # noqa: E402
from screenshot import hmp  # noqa: E402

TOOLS = Path(__file__).resolve().parent
REPO = TOOLS.parents[2]
UI_TICK = {"1.43": 0x203FC60F, "1.42": 0x203FC60F}   # fw_profile.c


def ui_tick(radio: Radio, addr: int) -> int:
    out = hmp(radio.qmp, f"xp /1bx {addr:#x}")
    return int(out.split(":")[1].split()[0], 16)


def ptt(radio: Radio) -> bool | None:
    """The firmware's transmit state as it last told the DSP (ic7300_fpctl.c's status)."""
    for field in radio.fp.raw("status").split():
        if field.startswith("ptt="):
            return field == "ptt=1"
    return None


def alive(radio: Radio, addr: int, guest_s: float = 3.0, wall_cap: float = 60.0) -> tuple[bool, str]:
    """Run guest_s guest seconds (wall-capped) and see whether clock, tick and CI-V move."""
    v0, w0 = radio.vclock(), time.time()
    ticks = {ui_tick(radio, addr)}
    while radio.vclock() - v0 < guest_s and time.time() - w0 < wall_cap:
        time.sleep(0.2)
        ticks.add(ui_tick(radio, addr))
    dv = radio.vclock() - v0
    r = civ_reply(radio, 0x03)
    ok = dv >= guest_s * 0.9 and len(ticks) > 2 and r is not None and r[0] == 0x03
    return ok, (f"guest {dv:.2f} s in {time.time() - w0:.1f} s wall, "
                f"{len(ticks)} tick values, 03 -> {r.hex() if r else None}")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dat", type=Path, default=REPO / "private/ic7300/versions/7300_142.dat")
    ap.add_argument("--icount", default="shift=1,sleep=off", help="'off' for no -icount")
    ap.add_argument("--cycles", type=int, default=3)
    ap.add_argument("--key-seconds", type=float, default=1.0, help="guest seconds held in transmit")
    ap.add_argument("--boot-seconds", type=float, default=60)
    ap.add_argument("--eeprom", type=Path, help="start from this EEPROM image (a copy is used)")
    ap.add_argument("--qemu-arg", action="append", default=[], help="one more QEMU argument")
    ap.add_argument("--hold", action="store_true", help="leave QEMU running after a failure")
    ap.add_argument("--gdb", type=int, help="open a gdbstub on this TCP port")
    args = ap.parse_args(argv)

    work = Path(tempfile.mkdtemp(prefix="pttunkey", dir=os.environ.get("TMPDIR")))
    flash, eeprom = work / "flash.bin", work / "eeprom.img"
    out = subprocess.run([sys.executable, str(TOOLS / "build_flash.py"), "--dat", str(args.dat),
                          "--out", str(flash), "--json"], capture_output=True, text=True)
    version = json.loads(out.stdout or "{}").get("version", "?")
    if out.returncode or version not in UI_TICK:
        print(f"FAIL build: {out.stdout or out.stderr} (needs one of {sorted(UI_TICK)})")
        shutil.rmtree(work, ignore_errors=True)
        return 1
    if args.eeprom:
        shutil.copyfile(args.eeprom, eeprom)
    else:
        from build_riic_eeprom_image import build as build_eeprom
        with contextlib.redirect_stdout(io.StringIO()):
            build_eeprom(eeprom, pwrk_hold=True)

    extra = ["-M", "dsp-raw=on", *args.qemu_arg]
    extra += ["-gdb", f"tcp::{args.gdb}"] if args.gdb else []
    radio = Radio(flash, eeprom, work, args.icount, work / "qemu.log", extra=extra)
    held = False
    ok = True
    try:
        # An EEPROM with the power bit set (0x3e00 bit 7) comes up on by itself, and POWER
        # pressed then would switch it off again.
        on = eeprom.read_bytes()[0x3E00] & 0x80
        freq, booted = power_up(radio, not on, args.boot_seconds)
        if freq is None:
            print(f"FAIL boot: no CI-V reply in {booted:.0f} s guest")
            return 1
        radio.wait_guest(3.0)
        ok, detail = alive(radio, UI_TICK[version])
        print(f"{'PASS' if ok else 'FAIL'} before PTT ({version}, icount {args.icount}): {detail}",
              flush=True)
        for n in range(1, args.cycles + 1):
            if not ok:
                break
            key = civ_reply(radio, 0x1C, 0x00, 0x01)
            radio.wait_guest(args.key_seconds)
            keyed = ptt(radio)
            unkey = civ_reply(radio, 0x1C, 0x00, 0x00)
            ok, detail = alive(radio, UI_TICK[version])
            back = ptt(radio)
            ok = ok and key == b"\xfb" and unkey == b"\xfb" and keyed is True and back is False
            print(f"{'PASS' if ok else 'FAIL'} cycle {n}: key -> {key.hex() if key else None} "
                  f"(ptt {keyed}), unkey -> {unkey.hex() if unkey else None} (ptt {back}); "
                  f"{detail}", flush=True)
        if not ok and args.hold:
            held = True
            print(f"holding: QMP {work / 'q.sock'}, gdb {args.gdb}, log {work / 'qemu.log'}; "
                  "Ctrl-C ends", flush=True)
            with contextlib.suppress(KeyboardInterrupt):
                while radio.proc.poll() is None:
                    time.sleep(1)
    finally:
        radio.close()
        if not held:
            shutil.rmtree(work, ignore_errors=True)
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
