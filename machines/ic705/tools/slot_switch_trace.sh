#!/bin/bash
# Does SQ6EMM's A/B loader get to poll POWER after the radio is switched off, and does that
# depend on the power source? (The forum's "slot choice works only on battery", 22 Nov 2026;
# notes/forum-claims.md, claim 1.)
#
#   machines/ic705/tools/slot_switch_trace.sh FLASHDIR [battery|dc|usb|dc+usb] [PRESS_MS]
#
# FLASHDIR is a build_flash.py --out-dir (e.g. private/ic705/patched/705E_20261119v14). The
# radio boots (the power-on press is released after 1 s, too short for the slot switch), is
# switched off with a 3 s press at 40 s of guest time, and pressed again for PRESS_MS (default
# 8000) at 60 s. trace_breaks.py logs, in guest time, every pass through:
#   loader (SQ6EMM's added code, v14 addresses; the stock loader has none of these)
#     0x20004b1c  slot-switch check entered; WRCSR (WOVF = bit 7) and DSFR dumped
#     0x20004b3c  past the "watchdog reset me" test, so not returning at once
#     0x20004bb8  the POWER poll starts (PPR8 bit 7 read)
#     0x20004bf0  POWER held through all 300 polls: the LED starts blinking
#     0x20004c48  the switch is decided (POWER released, or 100 blinks over)
#     0x20004c64  the check returns; r0 = 1 means "boot the other slot"
#   main image (stock addresses, unchanged in his builds)
#     0x20078864  power-off: the restart branch (watchdog reset)
#     0x20078278  power-off: deep standby
#     0x2007bb10  boot: decode WRCSR and the wake reasons
# WATCH=ADDR:LEN adds a write watchpoint (e.g. 0x20380420:4, the power-off code's "already
# serviced" masks for DCIN, VBUS and BTDET, which decide deep standby against a restart).
# RZA1H_DEBUG=power,wdt,spibsc goes to qemu.log: the LED, resets, and any flash write (the
# slot marker at 0xBF0000 is rewritten when the slot changes).
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PY="${PY:-python3}"
fw="${1:?usage: slot_switch_trace.sh FLASHDIR [battery|dc|usb|dc+usb] [PRESS_MS]}"
src="${2:-battery}"
press="${3:-8000}"
out="${RUNNER_OUT:-$PWD/slot-switch-out}/$(basename "$fw")-$src-$press"
mkdir -p "$out"
case "$src" in
    battery) props="" ;;
    dc) props="-machine dc-power=on" ;;
    usb) props="-machine usb-cable=on" ;;
    dc+usb) props="-machine dc-power=on,usb-cable=on" ;;
    *) echo "unknown source $src"; exit 2 ;;
esac
# The flash is copied: -kernel never writes back, but keep private/ out of reach regardless.
work="${TMPDIR:-/tmp}/slot-$$"
mkdir -p "$work"
cp "$fw/flash.bin" "$work/flash.bin"
[ -f "$fw/info.json" ] && cp "$fw/info.json" "$work/"
[ -f "$fw/fpga-flash.bin" ] && cp "$fw/fpga-flash.bin" "$work/"
RZA1H_DEBUG=power,wdt,spibsc "$PY" "$here/trace_breaks.py" --flash "$work/flash.bin" \
    --secs "${SECS:-900}" --max 30 --log "$out/qemu.log" --extra "$props" \
    --mem 0x20004b1c:0xfcfe0004:2 --mem 0x20004b1c:0xfcff1808:2 \
    --mem 0x2007bb10:0xfcfe0004:2 --mem 0x2007bb10:0x20004ff0:8 \
    --at-vms "40000:qom-set /machine power-press 3000" \
    --at-vms "60000:qom-set /machine power-press $press" \
    --until-vms "${END_VMS:-110000}" ${WATCH:+--watch "$WATCH"} \
    0x20004b1c 0x20004b3c 0x20004bb8 0x20004bf0 0x20004c48 0x20004c64 \
    0x20078864 0x20078278 0x2007bb10 | tee "$out/trace.txt"
grep -a "POWER LED\|reset:\|wdt\|erase\|SE \|BE \|0xbf" "$out/qemu.log" | head -200 > "$out/events.txt" || true
rm -rf "$work"
