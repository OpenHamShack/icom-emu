#!/bin/bash
# The ICAP app runs of notes/apps.md, one command each, for the build host:
#
#   machines/ic705/tools/app_demo.sh ft8
#   machines/ic705/tools/app_demo.sh sat [--rtc 2026-11-22T16:46:30]
#   machines/ic705/tools/app_demo.sh aprs
#   machines/ic705/tools/app_demo.sh icap   (FT8.APP's load address)
#
# Each builds its card, boots the right firmware with app_run.py and the matching script in
# app_scripts/, and leaves screendumps and run.txt in $RUNNER_OUT (or ./app-demo-out). Extra
# arguments go to app_run.py and override the defaults below.
#
# Inputs, all private and none in the repo (notes/apps.md says how each is made):
#   private/ic705/patched/flash-v14.bin, flash-v8.bin   SQ6EMM's patched firmware
#   private/ic705/apps/705E-20261119v14/                his app bundle (FT8, APRS, ...)
#   private/ic705/apps/sat-run/                         SAT.APP, SAT.CFG, SAT.TLE, AUTORUN.CFG
#   private/ic705/audio/ft8-test.wav, aprs-test.wav     make_ft8_wav.py, make_aprs_wav.py
#
# The card goes in a subdirectory of $TMPDIR on purpose: the runner copies files at the top
# of $TMPDIR home, and a 4 GiB card there made every run spend longer copying than running.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
root="$(cd "$here/../../.." && pwd)"
P="$root/private/ic705"
[ -d "$P" ] || P="$HOME/icom-emu/private/ic705"
PY="${PY:-python3}"
out="${RUNNER_OUT:-$PWD/app-demo-out}"
work="${TMPDIR:-/tmp}/app-demo"
mkdir -p "$out" "$work" "$out/card-apps"

what="${1:?usage: app_demo.sh ft8|sat|aprs [app_run.py args]}"
shift

# 56.0 N 3.2 W, central Scotland (GM4BRI): the fix SAT predicts passes for.
GPS="56.0,-3.2,50"

case "$what" in
    ft8|ft8tap|ft8long|icap)
        apps="$P/apps/705E-20261119v14" flash="$P/patched/flash-v14.bin"
        args=(--rtc 2026-11-22T12:00:00 --set "WAV=$P/audio/ft8-test.wav") ;;
    sat)
        # 16:46:30 is 20 s into an ISS pass over that position with the
        # 22 Nov 2026 elements (AOS 16:46:10, LOS 16:56:40, max 33 degrees).
        apps="$P/apps/sat-run" flash="$P/patched/flash-v8.bin"
        args=(--rtc 2026-11-22T16:46:30 --gps "$GPS") ;;
    aprs)
        apps="$P/apps/705E-20261119v14" flash="$P/patched/flash-v14.bin"
        args=(--rtc 2026-11-22T12:00:00 --gps "$GPS" --set "WAV=$P/audio/aprs-test.wav") ;;
    *) echo "app_demo.sh: unknown demo $what" >&2; exit 2 ;;
esac

"$PY" "$here/build_sdcard.py" -o "$work/card.img" --apps "$apps" > /dev/null
"$PY" "$here/app_run.py" --flash "$flash" --sd "$work/card.img" --out "$out" \
    "${args[@]}" "$@" "$here/app_scripts/$what.txt" 2>&1 | tee "$out/run.txt"
# What the apps wrote to the card (FT8DEC.TXT, APRS.LOG, SAT's cache...): evidence, and
# private like the rest of $RUNNER_OUT.
MTOOLS_SKIP_CHECK=1 mcopy -n -i "$work/card.img@@$((8192 * 512))" "::IC-705/Apps/*" "$out/card-apps/" \
    2>/dev/null || mkdir -p "$out/card-apps"
rm -f "$work/card.img"
