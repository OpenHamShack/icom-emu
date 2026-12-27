#!/bin/bash
# IC-7300 boot regression check for changes to the shared hw/rza1 models.
#
# Boots stock v1.42 headless for 30 s of guest time (vclock-ms; 40 s of wall time until
# 22 Nov, which failed spuriously under load with the radio still on its splash) and compares the main screen's
# framebuffer with the one recorded on 21 Nov 2026, when the layout move was verified
# pixel-identical to jeskko's own tree. A hash of the raw framebuffer is stored instead
# of the image, so no Icom-rendered pixels sit in the repo. Run it from any worktree
# after `qemu/setup.sh`. Exits 0 on a match.
#
# Expect a mismatch when a change legitimately alters what the main screen shows (a
# rendering fix, a different default state). Then look at the PNG it saves, and if the
# change is right, update EXPECTED in the same commit and say why.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$HERE/../../.." && pwd)"
PY="${PY:-$(command -v "$REPO/emu/.venv/bin/python3" || echo "$HOME/icom-emu/emu/.venv/bin/python3")}"
# Refuse to test a stale binary: when a build fails, setup.sh leaves the previous
# qemu-system-arm in place, and this check then passes against code that no longer exists
# (it happened on 21 Nov 2026). Any model source newer than the binary means rebuild first.
QEMU_BIN="$REPO/qemu/qemu-src/build/qemu-system-arm"
newer="$(find "$REPO/hw" "$REPO"/machines/*/hw -name '*.[ch]' -newer "$QEMU_BIN" 2>/dev/null | head -3)"
if [ ! -x "$QEMU_BIN" ] || [ -n "$newer" ]; then
    echo "FAIL: qemu-system-arm is missing or older than: ${newer:-the sources}; run qemu/setup.sh"
    exit 2
fi
EXPECTED=da17e34a042e75f855036dce9b80eb84e995df30b10ce29e047e670b57af8bfa
OUT="$(mktemp -d)"
trap 'rm -rf "$OUT"' EXIT

[ -f "$HERE/../flash.bin" ] || "$PY" "$HERE/build_flash.py" >/dev/null
[ -f "$HERE/../riic2_eeprom.img" ] || "$PY" "$HERE/build_riic_eeprom_image.py" >/dev/null
if [ "${ICOM_QMP_PIPE:-0}" = 1 ]; then
    # Restricted build hosts may deny sockets and the systemd user bus. Keep the
    # same 8 GiB ceiling while using screenshot.py's local FIFO transport.
    (ulimit -v 8388608; "$PY" "$HERE/screenshot.py" 40 --guest-seconds 30 --out "$OUT") >/dev/null
else
    systemd-run --user --scope -q -p MemoryMax=8G "$PY" "$HERE/screenshot.py" 40 --guest-seconds 30 --out "$OUT" >/dev/null
fi
got="$(sha256sum "$OUT"/surf_20974fe0.bin | cut -d' ' -f1)"
if [ "$got" = "$EXPECTED" ]; then
    echo "PASS: IC-7300 v1.42 main screen identical"
else
    keep="${TMPDIR:-/tmp}/ic7300-regress-$$.png"
    cp "$OUT/lcd_GR2.png" "$keep" 2>/dev/null || true
    echo "FAIL: main screen differs (got $got); screen saved to $keep"
    exit 1
fi
