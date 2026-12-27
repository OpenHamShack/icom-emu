#!/bin/bash
# IC-705 boot regression check, for the nightly run and for changes to the shared hw/rza1
# models.
#
# Boots stock 705E140 headless (probe_boot.py: -icount, fixed RTC, FPGA flash attached) and
# compares the main screen with the one recorded on 22 Nov 2026, when the radio first reached
# it with no version errors: 14.100.00 USB, scope off. A hash of the screendump is stored
# instead of the image, so no Icom-rendered pixels sit in the repo. Exits 0 on a match, 1 on a
# mismatch, 2 when it cannot run (stale binary, missing firmware).
#
# Expect a mismatch when a change legitimately alters what the main screen shows (an S-meter
# that now follows the signal, a different default state). Then look at the PNG it saves,
# and if the change is right, update EXPECTED in the same commit and say why.
#
# The run lasts until the guest's own clock reaches VMS ms (default 40000; the main screen is
# up by about 30000), capped at SECS of wall-clock time (default 900). It used to be a fixed
# 170 s of wall-clock time. That failed on 22 Nov 2026 with five other emulators building and
# running, because the radio was still on its splash screen. Guest time under -icount does not
# depend on host load. The screen is static by then: the clock reads 12:00 (RTC base,
# clock=vm) and nothing animates with the scope off.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$HERE/../../.." && pwd)"
SECS="${SECS:-900}"
VMS="${VMS:-40000}"
# Refuse to test a stale binary (same guard as machines/ic7300/tools/regress_boot.sh).
QEMU_BIN="$REPO/qemu/qemu-src/build/qemu-system-arm"
newer="$(find "$REPO/hw" "$REPO"/machines/*/hw -name '*.[ch]' -newer "$QEMU_BIN" 2>/dev/null | head -3)"
if [ ! -x "$QEMU_BIN" ] || [ -n "$newer" ]; then
    echo "FAIL: qemu-system-arm is missing or older than: ${newer:-the sources}; run qemu/setup.sh"
    exit 2
fi
PRIV="$REPO/private/ic705"
[ -d "$PRIV" ] || PRIV="$HOME/icom-emu/private/ic705"
if [ ! -f "$PRIV/flash.bin" ] || [ ! -f "$PRIV/out/dsp.image.bin" ]; then
    echo "FAIL: no IC-705 firmware under $PRIV (need flash.bin and out/dsp.image.bin; see build_flash.py)"
    exit 2
fi
# 22 Nov 2026 (feature/705-tx): the battery icon (three green bars) is now drawn at top left.
# ADC H, the battery voltage, used to sit at the ADC's mid-scale default, which the firmware
# graded a flat battery: no icon, and transmit refused (machines/ic705/hw/ic705.c, ch7).
EXPECTED=93441cb9dc7940d545ce79f1ccaf7c9aa2cf094cbd53becb1840a6d86f44dd1d

out="$(python3 "$HERE/probe_boot.py" --secs "$SECS" --until-vms "$VMS" 2>&1)"
run="$(sed -n 's/^run dir: //p' <<<"$out")"
if [ -z "$run" ] || [ ! -f "$run/screen.ppm" ]; then
    echo "FAIL: no screendump (run dir: ${run:-none})"
    exit 1
fi
got="$(sha256sum "$run/screen.ppm" | cut -d' ' -f1)"
if [ "$got" = "$EXPECTED" ]; then
    echo "PASS: IC-705 705E140 main screen identical"
    rm -rf "$run"
else
    echo "FAIL: main screen differs (got $got); screen saved in $run/screen.png"
    exit 1
fi
