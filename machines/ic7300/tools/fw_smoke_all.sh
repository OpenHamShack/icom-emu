#!/bin/bash
# fw_smoke.py against every IC-7300 release in a folder, each booted both ways (POWER pressed,
# and straight on), all at once. Prints one PASS/FAIL line per release and boot path, and
# exits non-zero if any failed. Each run's checks, screens and QEMU log land in
# OUT/<version>/<path>/.
#
#   fw_smoke_all.sh [DIR] [OUT]        DIR: update files (default private/ic7300/versions)
#   machines/ic7300/tools/fw_smoke_all.sh
#
# Twenty emulators at a time: run it on the build host, not workstation. There it
# takes about as long as one run, two to three minutes.
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$HERE/../../.." && pwd)"
PY="${PY:-$(command -v "$REPO/emu/.venv/bin/python3" || echo "$HOME/icom-emu/emu/.venv/bin/python3")}"
DIR="${1:-$REPO/private/ic7300/versions}"
OUT="${2:-${RUNNER_OUT:-${TMPDIR:-/tmp}/fw_smoke}}"

shopt -s nullglob
files=("$DIR"/7300_*.dat)
[ ${#files[@]} -gt 0 ] || { echo "no 7300_*.dat in $DIR"; exit 2; }
for dat in "${files[@]}"; do
    v="$(basename "$dat" .dat)"; v="${v#7300_}"; v="${v:0:1}.${v:1}"
    for path in pwrk nopwrk; do
        o="$OUT/$v/$path"; mkdir -p "$o"
        flag=(); [ "$path" = nopwrk ] && flag=(--no-pwrk)
        ( "$PY" "$HERE/fw_smoke.py" --dat "$dat" "${flag[@]}" --shots "$o" --json > "$o/result.txt" 2>&1
          echo "$(tail -2 "$o/result.txt" | head -1)" ) &
    done
done
wait
grep -h '^{' "$OUT"/*/*/result.txt > "$OUT/results.jsonl"
! grep -q '"ok": false' "$OUT/results.jsonl"
