#!/bin/bash
# Start wfview headless against an RS-BA1 LAN server and check that it logs in and gets a
# CI-V reply. For testing the emulated IC-9700's network server with an unmodified
# third-party client, next to icomlan.py (our own).
#
# Usage: wfview_check.sh HOST CTL_PORT USER PASSWORD [SECS]
#   exit 0  the log shows, within SECS (default 30): the login token accepted, the CI-V
#           and audio streams granted, and a CI-V reply (the rig ID from 19 00)
#   exit 1  it did not; the throwaway directory with the log is kept and named
#   exit 2  usage, or a host that is not loopback
# Environment: CIVADDR (decimal, default 162 = 0xA2), KEEP=1 keeps the directory on success,
#   WFVIEW_ALLOW_HOST=1 permits a non-loopback HOST (only for the emulator's own address),
#   QPA=xcb with xvfb-run to use a virtual X server instead of Qt's offscreen platform.
#
# wfview 2.03 (Debian package) is a Qt GUI with no headless switch, but it needs no display:
# QT_QPA_PLATFORM=offscreen draws into memory, and with [Program] hasRunSetup=true it skips
# the first-run dialog and connects at start. -s takes an absolute settings path (relative
# ones land in ~/.local/share), -l the log, -d debug logging. HOME and the XDG dirs point
# into the throwaway directory so nothing touches the user's own wfview settings.
#
# Audio is shut away on purpose. Left alone, wfview opens ALSA "default", which on the workstation
# resolved to the snd-aloop card named IC7300 - another session's emulator audio. A private
# ALSA config with only a null device and an unreachable PulseAudio leave it no device, so
# it logs "No audio device was found" and carries on with CI-V; the audio stream itself
# is still requested and granted.
#
# Never aim this at the real radio: the workstation IC-9700 is shared.
set -u

if [ $# -lt 4 ]; then
    sed -n '6,12p' "$0" >&2
    exit 2
fi
HOST=$1 PORT=$2 USER_=$3 PASS=$4 SECS=${5:-30}
CIVADDR=${CIVADDR:-162}

IP=$(getent ahostsv4 "$HOST" | awk 'NR==1{print $1}')
case "$IP" in
    127.*) ;;
    *) if [ "${WFVIEW_ALLOW_HOST:-0}" != 1 ]; then
           echo "$HOST ($IP) is not loopback; set WFVIEW_ALLOW_HOST=1 if it is the emulator" >&2
           exit 2
       fi ;;
esac
command -v wfview >/dev/null || { echo "wfview not installed (apt-get install wfview)" >&2; exit 2; }

D=$(mktemp -d "${TMPDIR:-/tmp}/wfview_check.XXXXXX")
mkdir -p "$D/home/.config" "$D/home/.local/share" "$D/run"
chmod 700 "$D/run"

# QSettings ini. A password with ; , " or \ would need QSettings quoting; keep test
# passwords plain.
cat > "$D/wfview.ini" <<EOF
[Program]
version=2.03
hasRunSetup=true

[Radio]
RigCIVuInt=$CIVADDR

[LAN]
EnableLAN=true
IPAddress=$HOST
ControlLANPort=$PORT
Username=$USER_
Password=$PASS
ClientName=wfcheck
EOF

cat > "$D/asound.conf" <<'EOF'
pcm.!default { type null }
ctl.!default { type hw card 0 }
EOF

QPA=${QPA:-offscreen}
RUN=()
[ "$QPA" = xcb ] && RUN=(xvfb-run -a)
env HOME="$D/home" XDG_CONFIG_HOME="$D/home/.config" XDG_DATA_HOME="$D/home/.local/share" \
    XDG_RUNTIME_DIR="$D/run" ALSA_CONFIG_PATH="$D/asound.conf" PULSE_SERVER=unix:/nonexistent \
    QT_QPA_PLATFORM="$QPA" \
    timeout $((SECS + 5)) "${RUN[@]}" wfview -s "$D/wfview.ini" -l "$D/wfview.log" -d \
    > "$D/stdout.txt" 2>&1 &
PID=$!

# The three lines that matter, as wfview 2.03 words them (src udphandler.cpp, rigcommander):
LOGIN='Received matching token response to our request'
STREAMS='Got serial and audio request success'
CIV='Have new rig ID'
ok=0
end=$((SECONDS + SECS))
while [ $SECONDS -lt $end ] && kill -0 $PID 2>/dev/null; do
    if [ -f "$D/wfview.log" ] && grep -q "$LOGIN" "$D/wfview.log" \
       && grep -q "$STREAMS" "$D/wfview.log" && grep -q "$CIV" "$D/wfview.log"; then
        ok=1
        break
    fi
    grep -qE 'Invalid Username/Password|Connection failed' "$D/wfview.log" 2>/dev/null && break
    sleep 0.5
done
kill $PID 2>/dev/null
wait $PID 2>/dev/null

LOG="$D/wfview.log"
[ -f "$LOG" ] || : > "$LOG"
for what in LOGIN STREAMS CIV; do
    pat=${!what}
    if grep -q "$pat" "$LOG"; then echo "ok   $what: $(grep -m1 "$pat" "$LOG" | cut -c1-160)"
    else echo "MISS $what: '$pat'"; fi
done
grep -m3 -E 'Invalid Username/Password|Connection failed|Radio not responding|in use by' "$LOG"

if [ $ok = 1 ]; then
    echo "wfview_check: ok ($HOST:$PORT)"
    [ "${KEEP:-0}" = 1 ] && echo "kept $D" || rm -rf "$D"
    exit 0
fi
echo "wfview_check: FAILED within ${SECS}s; log and settings in $D"
exit 1
