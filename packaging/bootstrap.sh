#!/usr/bin/env bash
# One-time Python setup for the ready-made Icom emulator download.
# Creates emu/.venv and installs the Python packages the tools use. Run once
# from the bundle root:  ./bootstrap.sh
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$HERE"

PY="${PYTHON:-python3}"
"$PY" -c 'import sys; sys.exit(0 if sys.version_info[:2] >= (3,10) else 1)' \
    || { echo "error: Python 3.10+ is required (found $("$PY" --version 2>&1))" >&2; exit 1; }

echo "Creating emu/.venv ..."
"$PY" -m venv emu/.venv
emu/.venv/bin/python -m pip install --upgrade pip >/dev/null

# numpy drives the signal tooling; Pillow and scipy are used by some tools; unicorn
# is only for the lightweight emu/ engine, not the QEMU machine. Pinning is left to
# the user's platform wheels.
echo "Installing Python packages (numpy, Pillow, scipy, unicorn) ..."
emu/.venv/bin/python -m pip install numpy Pillow scipy unicorn

cat <<'EOF'

Done. The virtualenv is at emu/.venv.

Next (IC-7300 example — supply your own firmware, it is not included):
  export ICOM_FW_DIR=/path/to/your/firmware        # holds e.g. 7300_142.dat
  emu/.venv/bin/python machines/ic7300/tools/build_flash.py
  emu/.venv/bin/python machines/ic7300/tools/build_riic_eeprom_image.py
  python3 machines/ic7300/tools/run_gui.py          # live front-panel window

See README-BINARY.md for prerequisites and the other radios.
EOF
