#!/bin/bash
# Run tools/speed_bench.py for every radio in both timing modes, all at once, and print the
# table the speed work reports (before/after a change, or one host against another).
#
#   tools/speed_matrix.sh [RUNS] [IDLE_GUEST_S]            # here (workstation)
#   tools/speed_matrix.sh   # the build host
#
# Six emulators run in parallel (three radios x two modes), each doing RUNS runs in a row.
# On the build host that is six of its eighty threads, so they don't slow each other; on the workstation,
# compare CPU-s per guest-s rather than the real-time factor, which is also measuring the
# other sessions' load. Results land in $RUNNER_OUT (or build/speed-matrix) as one
# RESULT json per cell, and the table is printed at the end.
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$HERE/.." && pwd)"
PY="${PY:-$(command -v "$REPO/emu/.venv/bin/python3" || echo "$HOME/icom-emu/emu/.venv/bin/python3")}"
RUNS="${1:-3}"
IDLE="${2:-20}"
OUT="${RUNNER_OUT:-$HOME/build/speed-matrix}"
mkdir -p "$OUT"

for m in ic7300 ic705 ic9700; do
    for mode in shift=1,sleep=off off; do
        tag="$m-${mode//[=,]/_}"
        "$PY" "$HERE/speed_bench.py" "$m" --icount "$mode" --runs "$RUNS" --idle "$IDLE" \
            --label "$tag" >"$OUT/$tag.log" 2>&1 &
    done
done
wait

"$PY" - "$OUT" <<'EOF'
import json, sys
from pathlib import Path
rows = []
for f in sorted(Path(sys.argv[1]).glob("ic*.log")):    # its own logs only
    line = next((l for l in f.read_text().splitlines() if l.startswith("RESULT ")), None)
    if line is None:
        print(f"{f.stem}: no RESULT (see {f})")
        continue
    r = json.loads(line[7:])
    rows.append(r)
print(f"{'machine':8} {'icount':18} {'ok':>4} {'boot CPU-s':>10} {'boot guest-s':>12} "
      f"{'idle CPU-s/guest-s':>18} {'real-time x':>11}")
for r in rows:
    print(f"{r['machine']:8} {r['icount']:18} {r['ok']}/{r['runs']:<2} {r['boot_cpu']!s:>10} "
          f"{r['boot_guest']!s:>12} {r['cpu_per_guest']!s:>18} {r['realtime']!s:>11}")
EOF
