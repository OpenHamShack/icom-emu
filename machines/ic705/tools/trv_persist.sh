#!/bin/bash
# Are SQ6EMM's transverter settings kept over a power cycle? (mikrofale.cafe, forum claim 8:
# "TRV settings lost over a power cycle on the 705, first build only?")
#
#   machines/ic705/tools/trv_persist.sh FLASHDIR [OFF_MS] [SETTLE_MS]
#
# Every SQ6EMM 705 build keeps TRV1-8 as one 0x70-byte record at EEPROM 0x3E000 (magic and
# version, a checksum, 12 bytes per slot), outside Icom's five settings blocks. His saver runs
# in front of the stock incremental settings writer (0x2004e730, both its callers hooked) and
# writes the record only after its checksum has stayed the same for 20 calls. Run 1 starts
# from a blank EEPROM file, changes TRV1 in RAM at 40 s, waits SETTLE_MS (default 5000) and
# switches off with an OFF_MS press (default 3000; 1 is too short to switch off, so the run
# ends with the radio on, like pulling the battery). Run 2 is a cold start on the file run 1 left. Out: both runs' logs,
# screendumps, eeprom-diff.txt (which EEPROM ranges each run changed, and where the record
# is) and both EEPROM images (radio state written by the firmware; private like all of
# $RUNNER_OUT, never for the repo).
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PY="${PY:-python3}"
fw="${1:?usage: trv_persist.sh FLASHDIR [OFF_MS] [SETTLE_MS]}"
off="${2:-3000}" settle="${3:-5000}"
out="${RUNNER_OUT:-$PWD/trv-persist-out}/$(basename "$fw")-off$off-settle$settle"
work="${TMPDIR:-/tmp}/trvp-$$"
mkdir -p "$out" "$work"
cp "$fw/flash.bin" "$work/"
# TRV1's RF and IF: 2400.000 and 432.000 if the table counts kHz (SQ6EMM's display code
# multiplies RF - IF by 10 twice, see notes/forum-claims.md); any distinctive value does.
TRV1="${TRV1:-009f240080970600}"
TRVTAB="${TRVTAB:-0x2037abe0}"
"$PY" -c 'open(__import__("sys").argv[1], "wb").write(bytes(256 * 1024))' "$work/ee.bin"
cp "$work/ee.bin" "$work/ee0.bin"
"$PY" "$here/app_run.py" --flash "$work/flash.bin" --out "$out/run1" \
    --extra "-machine eeprom=$work/ee.bin" --set "TRVTAB=$TRVTAB" --set "TRV1=$TRV1" \
    --set "SETTLE=$settle" --set "OFF=$off" "$here/app_scripts/trv_persist_set.txt" \
    > "$out/run1.txt" 2>&1 || true
cp "$work/ee.bin" "$work/ee1.bin"
"$PY" "$here/app_run.py" --flash "$work/flash.bin" --out "$out/run2" \
    --extra "-machine eeprom=$work/ee.bin" --set "TRVTAB=$TRVTAB" \
    "$here/app_scripts/trv_persist_check.txt" > "$out/run2.txt" 2>&1 || true
"$PY" - "$work/ee0.bin" "$work/ee1.bin" "$work/ee.bin" > "$out/eeprom-diff.txt" <<'PY'
import sys
blocks = {0x355c0: 0x2190, 0x37780: 0x90b, 0x392c0: 0x1099, 0x3a780: 0x14c, 0x3ab80: 0x1c7f}
def where(a, b):
    for s, n in blocks.items():
        if a < s + n and b > s:
            return f"Icom block {s:#x}"
    if a < 0x3e070 and b > 0x3e000:
        return "SQ6EMM TRV record 0x3e000-0x3e06f"
    return "outside the five blocks"
def ranges(x, y, gap=64):
    out = []
    for i in range(len(x)):
        if x[i] != y[i]:
            if out and i - out[-1][1] <= gap:
                out[-1][1] = i + 1
            else:
                out.append([i, i + 1])
    return out
f = [open(p, "rb").read() for p in sys.argv[1:]]
for name, (x, y) in (("run 1 (first boot, TRV1 changed, then off or not)", (f[0], f[1])),
                     ("run 2 (cold start on run 1's EEPROM)", (f[1], f[2]))):
    r = ranges(x, y)
    print(f"{name}: {len(r)} changed ranges (gaps of 64 bytes or less merged)")
    for a, b in r:
        print(f"  {a:#07x}-{b - 1:#07x} ({b - a} bytes) {where(a, b)}")
for name, img in (("after run 1", f[1]), ("after run 2", f[2])):
    at = [i for i in range(0, len(img) - 3) if img[i:i + 4] == b"TRV7"]
    print(f"'TRV7' record magic {name} at EEPROM {[hex(a) for a in at]}")
    for a in at:
        print(f"  version {img[a + 4:a + 8][::-1].hex()}, slot 1 RF/IF kHz "
              f"{int.from_bytes(img[a + 16:a + 20], 'little')}/"
              f"{int.from_bytes(img[a + 20:a + 24], 'little')}")
PY
cp "$work/ee1.bin" "$out/eeprom-after-run1.bin"
cp "$work/ee.bin" "$out/eeprom-after-run2.bin"
cat "$out/eeprom-diff.txt"
grep -a "^\(20\|\[\)" "$out/run1.txt" "$out/run2.txt" | head -60
rm -rf "$work"
