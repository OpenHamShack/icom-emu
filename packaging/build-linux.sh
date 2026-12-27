#!/usr/bin/env bash
# Build the ready-made Linux x86_64 download for the Icom emulator.
#
# Produces  dist/icom-emu-<version>-linux-x86_64.tar.gz  containing a prebuilt
# qemu-system-arm (with the custom RZ/A1 radio machines compiled in) plus the
# emulator's own source, so a user can run the emulator without compiling QEMU.
#
# The GUI is QEMU's own GTK display, so the build host needs libgtk-3-dev or the
# binary ships without a window. The Python tools orchestrate QEMU over sockets
# and need no GUI toolkit (just numpy / Pillow / scipy; see bootstrap.sh).
#
# Run from a clean checkout of this repository:  packaging/build-linux.sh [version]
set -euo pipefail

VERSION="${1:-0.1.0}"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$HERE/.." && pwd)"
NAME="icom-emu-${VERSION}-linux-x86_64"
OUT="$REPO/dist"
STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT
mkdir -p "$OUT"

# 1. The custom qemu-system-arm must have the gtk display (the live front panel).
if ! pkg-config --exists gtk+-3.0; then
    echo "error: libgtk-3-dev is required so qemu-system-arm has the gtk display" >&2
    exit 1
fi

# 2. Build it. setup.sh clones QEMU at the pinned tag, applies qemu/patches/,
#    and builds the arm-softmmu target. It is idempotent.
bash "$REPO/qemu/setup.sh"
QBIN="$REPO/qemu/qemu-src/build/qemu-system-arm"
"$QBIN" -display help 2>&1 | grep -qx gtk   || { echo "error: built qemu has no gtk display (install libgtk-3-dev and rebuild)" >&2; exit 1; }
"$QBIN" -M help      2>&1 | grep -q icom-ic7300 || { echo "error: icom machines missing from the build" >&2; exit 1; }

# 3. Stage: tracked source only (clean, no build artefacts), with the prebuilt
#    binary dropped where the tools look for it, and QEMU's runtime data beside it.
B="$STAGE/$NAME"
mkdir -p "$B"
git -C "$REPO" archive --format=tar HEAD | tar -x -C "$B"
mkdir -p "$B/qemu/qemu-src/build"
cp "$QBIN" "$B/qemu/qemu-src/build/qemu-system-arm"
cp -r "$REPO/qemu/qemu-src/build/pc-bios" "$B/qemu/qemu-src/build/pc-bios"

# 4. In-bundle docs: the binary README, the Python bootstrap, and the GPL note.
cp "$HERE/dist-README.md" "$B/README-BINARY.md"
cp "$HERE/bootstrap.sh"   "$B/bootstrap.sh"
chmod +x "$B/bootstrap.sh"
# The qemu-system-arm binary is GPL-2.0-or-later (QEMU plus qemu/patches/). Ship
# the corresponding-source pointer and QEMU's licence text next to the binary.
cat > "$B/qemu/qemu-src/build/GPL-SOURCE.txt" <<'EOF'
The qemu-system-arm binary in this directory is licensed GPL-2.0-or-later:
it is QEMU with the device models in hw/ and machines/*/hw/ and the patches in
qemu/patches/ compiled in.

Corresponding source:
  - QEMU, tag v11.1.1, from https://gitlab.com/qemu-project/qemu
  - the patches in  qemu/patches/  in this bundle (applied by qemu/setup.sh)
  - the device models in  hw/  and  machines/*/hw/  in this bundle

QEMU's own licence text is in QEMU-COPYING beside this file. To rebuild the
binary from source, run  qemu/setup.sh  from the bundle root.
EOF
cp "$REPO/qemu/qemu-src/COPYING" "$B/qemu/qemu-src/build/QEMU-COPYING" 2>/dev/null || true

# 5. Tar it.
tar -C "$STAGE" -czf "$OUT/$NAME.tar.gz" "$NAME"
echo "built: $OUT/$NAME.tar.gz  ($(du -h "$OUT/$NAME.tar.gz" | cut -f1))"
