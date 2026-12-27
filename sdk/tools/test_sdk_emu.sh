#!/bin/bash
# Every emulator test of the homebrew loader and the example apps, one after another:
#
#   sdk/tools/test_sdk_emu.sh [--fw 1.40|1.41|1.42] [--quick]          # here
#   sdk/tools/test_sdk_emu.sh   # on the build host
#
# Builds what sdk/loader/README.md's "Build and test" lists (the loader firmware, the example
# apps, the cards), then runs sdk/loader/test_emu.py in each of its scenarios, the MENU-tile
# test (with and without apps), the hb_clock32 test, and the ttf-hello, probe, tx-tone and
# sstv-rx tests. (The probe's rehearse.py, two firmware updates long, is not here: run it on its
# own.) --quick skips sstv-rx, which decodes a whole image and takes ten minutes or so.
#
# Why a script: a loader change (a new patch, an ABI bump) has to be checked against every
# app, and the list of builds and card layouts is long enough that doing it by hand meant
# doing some of it. Each test boots its own emulator with its own sockets; they run in turn
# because they share scratch/homebrew/.
#
# Prints one PASS/FAIL line per test and a summary; exits non-zero if any failed. Each test's
# full output goes to $RUNNER_OUT (on the build host) or scratch/homebrew/logs/.
# All emulator launches use sdk/loader/test_emu.py's exact timing default. HB_ICOUNT=SPEC
# (or off) overrides it for comparisons. Parallel suites need separate source/build/scratch
# directories, as the individual tests rebuild and write their cards.
set -uo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/../.."
PY="${PY:-emu/.venv/bin/python3}"
PATH="$PATH:/usr/sbin"                  # sfdisk, for build_sdcard.py
QUICK=0
while [ $# -gt 0 ]; do
    case "$1" in
        --fw) export HB_FW="${2:?--fw needs a release}"; shift 2 ;;
        --quick) QUICK=1; shift ;;
        *) echo "unknown argument: $1" >&2; exit 2 ;;
    esac
done
FW_TAG="$("$PY" -c 'import sys; sys.path.insert(0,"sdk/loader"); from fw_release import Profile; print(Profile().version.replace(".",""))')" || exit 2
START=$SECONDS
D=scratch/homebrew
LOGS="${RUNNER_OUT:-$D/logs}"
mkdir -p "$D" "$LOGS"

build_app() {           # build_app SRC_DIR OUT.BIN [main.c]
    "$PY" sdk/tools/build_app.py --keep "$1/build" -o "$2" "${3:-$1/main.c}" >/dev/null
}
card() {                # card IMG FILE... : a fresh card with the files in \homebrew
    "$PY" machines/ic7300/tools/build_sdcard.py -o "$1" --size-mb 128 >/dev/null
    local img="$1"; shift
    [ $# -gt 0 ] || return 0
    mmd -i "$img@@1M" ::homebrew && mcopy -i "$img@@1M" "$@" ::homebrew/
}

set -e
[ -f machines/ic7300/riic2_eeprom.img ] || "$PY" machines/ic7300/tools/build_riic_eeprom_image.py >/dev/null
"$PY" sdk/loader/build.py
"$PY" machines/ic7300/tools/build_flash.py "scratch/hb_loader_${FW_TAG}.dat" $D/flash.bin >/dev/null
for a in hello-gui:HELLO about-box:ABOUT cube:CUBE minesweeper:MINES; do
    build_app "sdk/examples/${a%%:*}" "$D/${a##*:}.BIN"
done
card $D/sdcard.img $D/ABOUT.BIN $D/CUBE.BIN $D/HELLO.BIN $D/MINES.BIN
build_app sdk/loader/test_apps/big $D/BIG.BIN
"$PY" -c "d=open('$D/BIG.BIN','rb').read(); open('$D/TOOBIG.BIN','wb').write(d+bytes(0x100001-len(d)))"
card $D/sd_big.img $D/BIG.BIN $D/TOOBIG.BIN
P=$D/paging; mkdir -p $P
for i in $(seq -w 1 16); do cp $D/HELLO.BIN $P/A$i.BIN; done
cp $D/ABOUT.BIN $P/A06.BIN
card $D/sd_paging.img $P/A09.BIN $P/A1[0-6].BIN && mcopy -i $D/sd_paging.img@@1M $P/A0[1-8].BIN ::homebrew/
card $D/sd_empty.img
card $D/sd_skip.img                     # README.TXT, a directory DIR.BIN, a 0-byte EMPTY.BIN
mmd -i $D/sd_skip.img@@1M ::homebrew ::homebrew/DIR.BIN
: > $D/EMPTY.BIN; echo hi > $D/README.TXT
mcopy -i $D/sd_skip.img@@1M $D/EMPTY.BIN $D/README.TXT ::homebrew/
cp $D/HELLO.BIN $D/SnakeGame.BIN; cp $D/ABOUT.BIN $D/lower.bin
card $D/sd_names.img $D/SnakeGame.BIN $D/lower.bin
F=$D/function; mkdir -p "$F"
build_app sdk/examples/function-lamp "$F/LAMP.BIN"
build_app sdk/loader/test_apps/function-tiles "$F/TEN.BIN"
"$PY" sdk/tools/build_app.py --keep sdk/loader/test_apps/function-tiles/plain-build \
    -o "$F/PLAIN.BIN" sdk/loader/test_apps/function-tiles/plain.c >/dev/null
card "$F/sdcard.img" "$F/LAMP.BIN" "$F/TEN.BIN"
card "$F/plain.img" "$F/PLAIN.BIN"
set +e

FAILED=()
PASSED=0
run() {                 # run NAME CMD...
    local name="$1"; shift
    local t0=$SECONDS
    if "$@" > "$LOGS/$name.log" 2>&1; then
        echo "PASS $name ($((SECONDS - t0)) s)"
        PASSED=$((PASSED + 1))
    else
        echo "FAIL $name ($((SECONDS - t0)) s): $(grep -m1 '^FAIL' "$LOGS/$name.log" || tail -1 "$LOGS/$name.log")"
        FAILED+=("$name")
    fi
}
L=sdk/loader/test_emu.py
S="$LOGS/shots"     # each test's screenshots, $S/<name>/: on the build host they come home with the logs
run loader-apps      "$PY" $L --shots $S/loader-apps
run loader-big       "$PY" $L --shots $S/loader-big --sd $D/sd_big.img --big
run loader-paging    "$PY" $L --shots $S/loader-paging --sd $D/sd_paging.img --paging
run loader-empty     "$PY" $L --shots $S/loader-empty --sd $D/sd_empty.img --expect-no-apps
run loader-skip      "$PY" $L --shots $S/loader-skip --sd $D/sd_skip.img --expect-no-apps
run loader-names     "$PY" $L --shots $S/loader-names --sd $D/sd_names.img --expect-rows LOWER,SNAKEG~1
run loader-nocard    "$PY" $L --shots $S/loader-nocard --sd none --expect-no-apps
run menu-tiles       "$PY" sdk/loader/test_menu_tiles.py --shots $S/menu-tiles
run menu-tiles-noapp "$PY" sdk/loader/test_menu_tiles.py --shots $S/menu-tiles-noapp --no-apps
run function-tiles  "$PY" sdk/loader/test_function_tiles.py --prepared --shots $S/function-tiles
run function-noapp  "$PY" sdk/loader/test_function_tiles.py --prepared --no-apps --shots $S/function-noapp
run ttf-hello        "$PY" sdk/examples/ttf-hello/test_emu.py --shots $S/ttf-hello
run clock            "$PY" sdk/loader/test_clock.py --shots $S/clock
run probe-reader     "$PY" sdk/examples/probe/test_read_probe.py
run probe            "$PY" sdk/examples/probe/test_emu.py --out "$LOGS/probe"
run tx-tone          "$PY" sdk/examples/tx-tone/test_emu.py --shots $S/tx-tone
[ $QUICK = 1 ] || run sstv-rx "$PY" sdk/examples/sstv-rx/test_emu.py --shots $S/sstv-rx

if [ ${#FAILED[@]} -eq 0 ]; then
    echo "DONE IC-7300 ${HB_FW:-1.42}: $PASSED/$PASSED passed ($((SECONDS - START)) s total)"
else
    echo "DONE ${#FAILED[@]} failed: ${FAILED[*]} ($((SECONDS - START)) s total)"
    exit 1
fi
