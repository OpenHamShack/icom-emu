#!/bin/bash
# The gates the speed work runs after each change: every radio's regress_boot.sh, at once.
#   tools/speed_gates.sh
# With --full, also the recovery rehearsal and the 7300 audio checks (stimulus and speaker).
# Prints one PASS/FAIL line per gate and exits non-zero if any failed.
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$HERE/.." && pwd)"
PY="${PY:-$(command -v "$REPO/emu/.venv/bin/python3" || echo "$HOME/icom-emu/emu/.venv/bin/python3")}"
export PY
OUT="${RUNNER_OUT:-$(mktemp -d)}"
cd "$REPO"
gates=(machines/ic7300/tools/regress_boot.sh machines/ic705/tools/regress_boot.sh
       machines/ic9700/tools/regress_boot.sh)
if [ "${1:-}" = --full ]; then
    "$PY" machines/ic7300/tools/gen_samples.py >/dev/null 2>&1   # scratch/samples, as nightly.sh
    # As tools/nightly.sh runs them.
    gates+=("tools/recovery/rehearse.sh --work $OUT/rehearse"
            "\"\$PY\" machines/ic7300/tools/audio_stimulus_check.py scratch/samples/SSTV.test.au"
            "\"\$PY\" machines/ic7300/tools/audio_out_check.py scratch/samples/SSTV.test.au --icount off --wait 120")
fi
i=0
for g in "${gates[@]}"; do
    (bash -c "$g" >"$OUT/gate$i.log" 2>&1; echo "rc=$?" >>"$OUT/gate$i.log") &
    i=$((i + 1))
done
wait
fail=0
i=0
for g in "${gates[@]}"; do
    rc="$(tail -n 1 "$OUT/gate$i.log")"
    if [ "$rc" = rc=0 ]; then echo "PASS  $g"; else echo "FAIL  $g ($rc)"; fail=1; tail -n 5 "$OUT/gate$i.log"; fi
    i=$((i + 1))
done
exit "$fail"
