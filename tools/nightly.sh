#!/bin/bash
# Nightly check of icom-emu main: rebuild it from clean, run the IC-7300 gates, and
# notify only when something fails.
#
# Why: four sessions (7300, 9700, 705, 7610) feed hw/rza1 into main several times an
# hour, each gated by regress_boot.sh at merge time. That gate is one boot. The
# recovery rehearsal and the audio checks take minutes and are not rerun per merge,
# so a change that breaks them would otherwise go unseen until someone needs them.
#
# Runs in its own detached git worktree, so it never builds in a
# session's tree. It skips the run when main has not moved since the last full pass.
# Install (the timer runs the installed copy, not this file, so editing the repo
# can't change what runs unattended tonight):
#     tools/nightly.sh --install            # install the user timer
set -uo pipefail

REPO_MAIN="$HOME/icom-emu"
WT="$HOME/.cache/icom-emu/nightly-wt"
OUT="$HOME/.cache/icom-emu/nightly"
PY="$REPO_MAIN/emu/.venv/bin/python3"
NOTIFY="$HOME/.local/bin/notify"

INSTALL=0
for a in "$@"; do
    case "$a" in
        --install) INSTALL=1 ;;
        *) echo "usage: nightly.sh [--install]" >&2; exit 2 ;;
    esac
done

if [ "$INSTALL" = 1 ]; then
    dest="$HOME/.local/lib/icom-emu-nightly"
    mkdir -p "$dest" "$HOME/.config/systemd/user"
    install -m 755 "$0" "$dest/nightly.sh"
    cat > "$HOME/.config/systemd/user/icom-emu-nightly.service" <<EOF
[Unit]
Description=Nightly icom-emu main check (IC-7300 regress, JTAG recovery rehearsal, audio)

[Service]
Type=oneshot
# The installed copy; see tools/nightly.sh in the repo.
ExecStart=%h/.local/lib/icom-emu-nightly/nightly.sh
Nice=15
IOSchedulingClass=idle
MemoryMax=8G
TimeoutStartSec=2h
EOF
    cat > "$HOME/.config/systemd/user/icom-emu-nightly.timer" <<EOF
[Unit]
Description=Nightly icom-emu main check

[Timer]
OnCalendar=*-*-* 02:30
Persistent=true

[Install]
WantedBy=timers.target
EOF
    systemctl --user daemon-reload
    systemctl --user enable --now icom-emu-nightly.timer
    echo "installed; next run: $(systemctl --user list-timers icom-emu-nightly.timer --no-legend | awk '{print $1, $2, $3}')"
    exit 0
fi

results=()
step() {    # step NAME CMD...
    local name="$1"; shift
    local t0=$SECONDS
    echo "=== $name"
    if "$@"; then
        results+=("PASS $name ($((SECONDS - t0)) s)")
    else
        results+=("FAIL $name ($((SECONDS - t0)) s)")
    fi
}

finish() {
    printf '%s\n' "main $sha" "${results[@]}" > "$summary"
    rm -rf "$HOME/.cache/icom-emu/rehearse-"*
    ls -1t "$OUT"/*.log 2>/dev/null | tail -n +15 | xargs -r rm -f    # keep two weeks

    if printf '%s\n' "${results[@]}" | grep -q '^FAIL'; then
        fails="$(printf '%s\n' "${results[@]}" | grep '^FAIL' | sed 's/^FAIL //; s/ (.*//' | paste -sd, -)"
        [ -x "$NOTIFY" ] && "$NOTIFY" "icom-emu nightly FAILED on main ${sha:0:7}: $fails (see $summary)"
        exit 1
    fi
    echo "$sha" > "$OUT/last-pass"
    exit 0
}

mkdir -p "$OUT"
sha="$(git -C "$REPO_MAIN" rev-parse main)"
if [ "$(cat "$OUT/last-pass" 2>/dev/null)" = "$sha" ]; then
    echo "main $sha already passed; nothing to do" > "$OUT/$(date +%F).txt"
    exit 0
fi

log="$OUT/$(date +%F).log"
summary="$OUT/$(date +%F).txt"
exec > "$log" 2>&1
echo "icom-emu nightly, main $sha, $(date)"

if [ ! -d "$WT" ]; then
    git -C "$REPO_MAIN" worktree add --detach "$WT" main
fi
git -C "$WT" checkout -q --detach "$sha"
[ -e "$WT/private" ] || ln -s "$REPO_MAIN/private" "$WT/private"
if [ ! -d "$WT/qemu/qemu-src" ]; then
    rsync -a --exclude build "$REPO_MAIN/qemu/qemu-src/" "$WT/qemu/qemu-src/"
    git -C "$WT/qemu/qemu-src" checkout -q -- . && git -C "$WT/qemu/qemu-src" clean -fdxq
fi

# A clean build: a stale build directory has hidden a broken build before.
rm -rf "$WT/qemu/qemu-src/build"
step build "$WT/qemu/setup.sh"
cd "$WT" || exit 1
# Always rebuild the generated images: they are gitignored, so a stale one from an
# earlier night would survive a change to their builders.
"$PY" machines/ic7300/tools/build_flash.py >/dev/null
"$PY" machines/ic7300/tools/build_riic_eeprom_image.py >/dev/null
step regress machines/ic7300/tools/regress_boot.sh
# Each radio's own boot check, from its session (exit 0 pass, 1 mismatch, 2 can't run).
for r in machines/*/tools/regress_boot.sh; do
    [ "$r" = machines/ic7300/tools/regress_boot.sh ] && continue
    step "regress-$(basename "$(dirname "$(dirname "$r")")")" "$r"
done
step recovery-rehearsal tools/recovery/rehearse.sh
"$PY" machines/ic7300/tools/gen_samples.py >/dev/null 2>&1
step audio-in "$PY" machines/ic7300/tools/audio_stimulus_check.py scratch/samples/SSTV.test.au
step audio-out "$PY" machines/ic7300/tools/audio_out_check.py scratch/samples/SSTV.test.au --icount off --wait 120
step rf-dsp "$PY" machines/ic7300/tools/rf_dsp_test.py

finish
