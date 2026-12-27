#!/bin/bash
# The 9700 speed work's benchmark: tools/speed_bench.py's ic9700-std (panel.py's setup: built-in
# front unit, English settings seed with the scope up, RTC on emulated time, the audio peer's
# streams running) under the exact timing mode, N emulators side by side.
#
#   tools/speed_9700.sh [RUNS] [IDLE_GUEST_S] [PARALLEL]
#
# Each of PARALLEL emulators does RUNS runs; the RESULT lines land in $RUNNER_OUT and the
# median of all runs is printed. Added 2026-11-23 so every change in the 9700 speed work is
# measured the same way, on the build host, where an emulator has a thread to itself.
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$HERE/.." && pwd)"
PY="${PY:-$(command -v "$REPO/emu/.venv/bin/python3" || echo "$HOME/icom-emu/emu/.venv/bin/python3")}"
RUNS="${1:-2}"
IDLE="${2:-20}"
PAR="${3:-3}"
OUT="${RUNNER_OUT:-$HOME/build/speed-9700}"
mkdir -p "$OUT"
for i in $(seq 1 "$PAR"); do
    "$PY" "$HERE/speed_bench.py" ic9700-std --runs "$RUNS" --idle "$IDLE" --idle-wall 200 \
        --label "std-$i" ${SPEED_EXTRA:+--extra "$SPEED_EXTRA"} >"$OUT/std-$i.log" 2>&1 &
done
wait
"$PY" - "$OUT" <<'PYEOF'
import json, statistics, sys
from pathlib import Path
rt, cpu, boot = [], [], []
for f in sorted(Path(sys.argv[1]).glob("std-*.log")):
    for l in f.read_text().splitlines():
        if l.startswith("run "):
            print(f.stem, l)
        if l.startswith("RESULT "):
            for r in json.loads(l[7:])["results"]:
                if r["ok"]:
                    rt.append(r["realtime"]); cpu.append(r["cpu_per_guest"]); boot.append(r["boot_wall"])
if rt:
    print(f"SUMMARY n={len(rt)} realtime median {statistics.median(rt):.3f} "
          f"(min {min(rt):.3f} max {max(rt):.3f}), CPU-s/guest-s {statistics.median(cpu):.3f}, "
          f"boot wall {statistics.median(boot):.1f}s")
else:
    print("SUMMARY no run reached the main screen")
PYEOF
