#!/bin/bash
# IC-9700 boot regression check, the 9700's counterpart of machines/ic7300/tools/regress_boot.sh.
#
# Boots 9700E150 (main 2.10-E00) headless for REGRESS_SECONDS (default 110) of wall time with blank settings
# EEPROMs, presses power once the firmware reaches standby, and checks three things:
# the version table the firmware builds in RAM (0x204799dc), that the LCD shows the real
# main screen and matches a reference capture with the status-bar clock masked, and that
# QEMU survived the whole run. The judging is in regress_check.py.
#
# The reference is Icom-rendered pixels, so it is kept in the private firmware directory
# ($ICOM_FW_DIR/regress/main.png, default private/ic9700/regress/main.png),
# never in the repo. A hash like the 7300's would not work: the clock differs every run.
# With no reference yet, the first run saves one and passes ("reference created").
#
# Expect a screen mismatch when a change legitimately alters the main screen. Look at the
# capture it saves next to the reference, and if the change is right, rerun with --update.
#
# Usage: regress_boot.sh [--update]      exit 0 pass, 1 fail, 2 cannot test
# IC9700_OUT=dir keeps the run's files there instead of a temporary directory.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$HERE/../../.." && pwd)"
PY="${PY:-$(command -v "$REPO/emu/.venv/bin/python3" || echo "$HOME/icom-emu/emu/.venv/bin/python3")}"
UPDATE=""
case "${1:-}" in
    --update) UPDATE=--update ;;
    "") ;;
    *) echo "usage: $0 [--update]"; exit 2 ;;
esac
# Refuse to test a stale binary: when a build fails, setup.sh leaves the previous
# qemu-system-arm in place, and this check then passes against code that no longer exists
# (it happened to the 7300 check on 21 Nov 2026). Any model source newer than the binary
# means rebuild first.
QEMU_BIN="$REPO/qemu/qemu-src/build/qemu-system-arm"
newer="$(find "$REPO/hw" "$REPO"/machines/*/hw -name '*.[ch]' -newer "$QEMU_BIN" 2>/dev/null | head -3)"
if [ ! -x "$QEMU_BIN" ] || [ -n "$newer" ]; then
    echo "FAIL: qemu-system-arm is missing or older than: ${newer:-the sources}; run qemu/setup.sh"
    exit 2
fi

# Worktrees share the main checkout's private/, so fall back to it as build_flash.py does.
FW_DIR="${ICOM_FW_DIR:-$REPO/private/ic9700}"
[ -f "$FW_DIR/9700E150.dat" ] || [ -f "$FW_DIR/flash.bin" ] || FW_DIR="$HOME/icom-emu/private/ic9700"
FLASH="$FW_DIR/flash.bin"
REF="$FW_DIR/regress/main.png"
if [ ! -f "$FLASH" ]; then
    if [ ! -f "$FW_DIR/9700E150.dat" ]; then
        echo "FAIL: no flash.bin or 9700E150.dat in $FW_DIR; set ICOM_FW_DIR"
        exit 2
    fi
    "$PY" "$HERE/build_flash.py" "$FW_DIR/9700E150.dat" "$FLASH" >/dev/null || {
        echo "FAIL: build_flash.py could not build $FLASH"; exit 2; }
fi

if [ -n "${IC9700_OUT:-}" ]; then
    OUT="$IC9700_OUT"; mkdir -p "$OUT"; own_out=""
else
    OUT="$(mktemp -d)"; own_out=1
fi
OUT="$(cd "$OUT" && pwd)"
# boot_probe.py takes QEMU down itself, but not if it is killed; QEMU's command line
# names this run's sockets, so this can only match our own instance.
cleanup() {
    pkill -f "qemu-system-arm -M icom-ic9700 .*$OUT/" 2>/dev/null || true
    [ -z "$own_out" ] || rm -rf "$OUT"
}
trap cleanup EXIT

# boot_probe makes its own systemd scope (8 GiB); see the note in tools/nightly.sh on
# why the caller must not add another. The timeout only catches a hung probe: 75 s of
# boot plus capture takes about 85 s.
rc=0
# 110 s: 75 was enough until the audio streams ran (about 28% slower emulation), and a
# loaded host (load 60 during the 22 Nov agents) then missed the main screen.
# --builtin-front: boot with the front unit inside QEMU (hw/ic9700_front.c) and its fpctl
# socket, which is how panel.py and the apps run the radio. With front_cpu.py instead, a
# build whose built-in front unit aborted at start still passed (22 Nov).
IC9700_OUT="$OUT" timeout 400 "$PY" "$HERE/boot_probe.py" "${REGRESS_SECONDS:-110}" --power-on --builtin-front \
    --flash "$FLASH" --xp 204799dc:16 >"$OUT/probe.log" 2>&1 || rc=$?
if [ "$rc" -ne 0 ]; then
    echo "FAIL qemu-alive: boot_probe.py exited $rc: $(tail -1 "$OUT/probe.log")"
    exit 1
fi
if ! grep -q "^fpctl status: ok" "$OUT/report.txt"; then
    echo "FAIL front-panel: the built-in front unit did not answer: $(grep '^fpctl status' "$OUT/report.txt")"
    rc=1
else
    "$PY" "$HERE/regress_check.py" "$OUT" "$REF" $UPDATE || rc=$?
fi
[ "$rc" -ne 0 ] || exit 0
# Keep the evidence, privately: the run directory is usually temporary, and the report
# holds guest RAM.
keep="$FW_DIR/regress/fail-$(date +%Y%m%d-%H%M%S)"
mkdir -p "$keep" && cp "$OUT"/report.txt "$OUT"/lcd_GR2.png "$keep"/ 2>/dev/null || true
echo "capture and report saved to $keep"
exit "$rc"
