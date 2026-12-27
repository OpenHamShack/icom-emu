#!/bin/bash
# Rehearse the IC-7300 JTAG flash recovery on the emulator: brick it, recover it, PASS/FAIL
# per step. See rehearse.py for the steps. Needs `qemu/setup.sh` and the stock flash image
# (machines/ic7300/tools/build_flash.py); builds the stub from source first when
# arm-none-eabi-gcc is available, so the rehearsal tests the source and not only the
# committed flasher.bin. Exits 0 when every step passes.
#
# Runs under a memory limit like regress_boot.sh, since QEMU is started (several times) by
# rehearse.py.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$HERE/../.." && pwd)"
PY="${PY:-$(command -v "$REPO/emu/.venv/bin/python3" || echo "$HOME/icom-emu/emu/.venv/bin/python3")}"

[ -f "$REPO/machines/ic7300/flash.bin" ] || "$PY" "$REPO/machines/ic7300/tools/build_flash.py" >/dev/null
if command -v arm-none-eabi-gcc >/dev/null; then
    before="$(sha256sum "$HERE/flasher/flasher.bin" | cut -d' ' -f1)"
    "$HERE/flasher/build.sh" >/dev/null
    if [ "$before" != "$(sha256sum "$HERE/flasher/flasher.bin" | cut -d' ' -f1)" ]; then
        echo "note: flasher.bin was stale and has been rebuilt; commit it with the source"
    fi
fi
exec systemd-run --user --scope -q -p MemoryMax=8G "$PY" "$HERE/rehearse.py" "$@"
