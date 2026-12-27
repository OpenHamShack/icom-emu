#!/bin/bash
# An emulated SD-card firmware update on the stock IC-705, with every flash command logged.
#
#   machines/ic705/tools/sd_update.sh FROM TO [app_run.py args]
#   e.g. sd_update.sh 705E132 705E140      (E1.32 radio, E1.40 on the card)
#        sd_update.sh 705E140 705E140      (the same release again)
#        BOOT_FLIP=1 sd_update.sh 705E140 705E140
#                                          (one bootstrap byte differs from the .dat's)
#        PASSES=3 sd_update.sh 705E132 705E140
#                                          (then E1.40 again, twice, on the result)
#        sd_update.sh 705E140 patched/705E_20261119v14
#                                          (FROM or TO may name a .dat under private/ic705
#                                          without its extension: SQ6EMM's builds, made
#                                          with his icom_patch.py into patched/)
#
# FROM's flash is built fresh into $TMPDIR (a copy: private/ is never written), TO's .dat
# goes on the card in IC-705\, and app_run.py drives MENU > SET > SD Card > Firmware Update
# with app_scripts/sd_update.txt, RZA1H_DEBUG=spibsc logging every erase, page program and
# status-register write. At the end the guest's flash is saved (pmemsave of the XIP window)
# and flash_update_summary.py reduces the log and the before/after images to text, so the
# only things that come home in $RUNNER_OUT are screendumps, logs and the summary -- no Icom
# bytes.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
root="$(cd "$here/../../.." && pwd)"
P="$root/private/ic705"
[ -d "$P" ] || P="$HOME/icom-emu/private/ic705"
PY="${PY:-python3}"
out="${RUNNER_OUT:-$PWD/sd-update-out}"
from="${1:?usage: sd_update.sh FROM TO [app_run.py args]}"
to="${2:?usage: sd_update.sh FROM TO [app_run.py args]}"
shift 2
work="${TMPDIR:-/tmp}/sd-update-${from//\//_}-${to//\//_}"
# Releases up to 1.12 have a shorter SET page 3 and SD CARD menu (no Import/Export); their
# page 3 starts with Format, so the 1.40 coordinates must not be used on them.
case "$from" in
    705[EJ]10[89]|705[EJ]11[012]) SDROW=179 DOWN2="240 10" FWROW=241 ;;
    *) SDROW=241 DOWN2="450 160" FWROW=55 ;;
esac
mkdir -p "$out" "$work"

dat() {      # the release's .dat, unpacked from its zip if need be
    if [ -f "$P/$1.dat" ]; then echo "$P/$1.dat"
    elif [ -f "$P/firmware/dat/$1.dat" ]; then echo "$P/firmware/dat/$1.dat"
    else echo "$P/firmware/$1.zip"; fi
}

"$PY" "$here/build_flash.py" --dat "$(dat "$from")" --out-dir "$work/from" > /dev/null
if [ -n "${BOOT_FLIP:-}" ]; then
    # Clear one bit of an erased padding byte in the bootstrap sector (0x8000 lies in the
    # 0xFF run from 0x4FF4 to 0x10000 in every release): the radio still boots, but the
    # updater's compare of sector 0 with the .dat now differs, which is the case where
    # BI1BIF's trace says it rewrites the bootstrap.
    "$PY" -c 'import sys; f=open(sys.argv[1],"r+b"); f.seek(0x8000); b=f.read(1)[0]; assert b==0xff, b; f.seek(0x8000); f.write(bytes([0xfe]))' "$work/from/flash.bin"
fi
cp "$work/from/flash.bin" "$work/before.bin"
"$PY" "$here/build_flash.py" --dat "$(dat "$to")" --out-dir "$work/to" > /dev/null
"$PY" "$here/build_sdcard.py" -o "$work/card.img" --dat "$(dat "$to")" > /dev/null
extra="$("$PY" -c 'import json,shlex,sys; print(shlex.join(json.load(open(sys.argv[1])).get("qemu_args", [])))' "$work/from/info.json")"
# EXTRA adds QEMU arguments to FROM's (an --extra among the app_run.py arguments would replace
# them, and with them the chip versions), e.g. EXTRA="-d exec,nochain -dfilter ... -D FILE".
extra="$extra ${EXTRA:-}"

# PASSES=N updates the radio N times running: pass k+1 boots from the flash pass k left, so
# the second pass is the same release applied to a radio that already took it once (the slot
# marker set, the other slot active). Each pass has its own subdirectory of $out.
flash="$work/from/flash.bin"
for pass in $(seq 1 "${PASSES:-1}"); do
    po="$out"; [ "${PASSES:-1}" -gt 1 ] && po="$out/pass$pass"
    mkdir -p "$po"
    rm -f "$work/after.bin" "$work/ram.bin"
    RZA1H_DEBUG=${RZA1H_DEBUG:-spibsc,wdt,power} "$PY" "$here/app_run.py" --flash "$flash" \
        --sd "$work/card.img" --out "$po" --extra "$extra" --set "SAVE=$work/after.bin" \
        --set "RAM=$work/ram.bin" --set "SDROW=$SDROW" --set "DOWN2=$DOWN2" --set "FWROW=$FWROW" "$@" "${SCRIPT:-$here/app_scripts/sd_update.txt}" 2>&1 \
        | tee "$po/run.txt"
    if [ -f "$work/after.bin" ]; then
        "$PY" "$here/flash_update_summary.py" --log "$po/qemu.log" --before "$work/before.bin" \
            --after "$work/after.bin" --expect "$work/to/flash.bin" | tee "$po/summary.txt"
    else
        "$PY" "$here/flash_update_summary.py" --log "$po/qemu.log" | tee "$po/summary.txt"
    fi
    # Which release runs after the restart: the unpacked main image against both releases'
    # decoded images (firmware/main/, as fw_matrix.py keeps them), over the first MiB, which
    # is code.
    # Decoded images: an official release's in firmware/main/, a patched build's in
    # sq6emm/decoded/ (icom_patch.extract).
    mainbin() {
        if [ -f "$P/firmware/main/$1.main.bin" ]; then echo "$P/firmware/main/$1.main.bin"
        else echo "$P/sq6emm/decoded/$(basename "$1").main.bin"; fi
    }
    if [ -f "$work/ram.bin" ] && [ -f "$(mainbin "$from")" ] && [ -f "$(mainbin "$to")" ]; then
        "$PY" -c '
import sys
ram = open(sys.argv[1], "rb").read()
for path, name in zip(sys.argv[2:4], sys.argv[4:6]):
    ref = open(path, "rb").read()[:len(ram)]
    same = sum(a == b for a, b in zip(ram, ref))
    print(f"running image vs {name}: {same / len(ref):.4f} of the first MiB identical")
'  "$work/ram.bin" "$(mainbin "$from")" \
            "$(mainbin "$to")" "$from" "$to" | tee -a "$po/summary.txt"
    fi
    [ -f "$work/after.bin" ] || break
    cp "$work/after.bin" "$work/pass.bin"
    cp "$work/after.bin" "$work/before.bin"
    flash="$work/pass.bin"
done
rm -rf "$work"
