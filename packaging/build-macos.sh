#!/usr/bin/env bash
# Build the ready-made macOS download. MUST run on a Mac (native clang build);
# do not cross-build from Linux. Produces dist/icom-emu-<version>-macos.dmg.
#
# Prerequisites (Homebrew):
#   brew install meson ninja pkg-config gtk+3 glib pixman gnutls dylibbundler create-dmg
set -euo pipefail
VERSION="${1:-0.1.0}"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$HERE/.." && pwd)"
NAME="icom-emu-${VERSION}-macos"
OUT="$REPO/dist"; STAGE="$(mktemp -d)"; trap 'rm -rf "$STAGE"' EXIT; mkdir -p "$OUT"

pkg-config --exists gtk+-3.0 || { echo "error: 'brew install gtk+3' first (gtk display)" >&2; exit 1; }

bash "$REPO/qemu/setup.sh"
QBIN="$REPO/qemu/qemu-src/build/qemu-system-arm"
"$QBIN" -display help 2>&1 | grep -qx gtk || { echo "error: qemu built without gtk" >&2; exit 1; }
"$QBIN" -M help 2>&1 | grep -q icom-ic7300 || { echo "error: icom machines missing" >&2; exit 1; }

B="$STAGE/$NAME"; mkdir -p "$B/qemu/qemu-src/build"
git -C "$REPO" archive --format=tar HEAD | tar -x -C "$B"
cp "$QBIN" "$B/qemu/qemu-src/build/qemu-system-arm"
cp -R "$REPO/qemu/qemu-src/build/pc-bios" "$B/qemu/qemu-src/build/pc-bios"
# Bundle the Homebrew dylibs the binary links, so the .dmg is self-contained.
dylibbundler -od -b -x "$B/qemu/qemu-src/build/qemu-system-arm" \
    -d "$B/qemu/qemu-src/build/libs" -p '@executable_path/libs' || \
    echo "warn: dylibbundler not run; document 'brew install gtk+3 glib pixman' instead"
cp "$HERE/dist-README.md" "$B/README-BINARY.md"
cp "$HERE/bootstrap.sh" "$B/bootstrap.sh"; chmod +x "$B/bootstrap.sh"
cp "$REPO/qemu/qemu-src/COPYING" "$B/qemu/qemu-src/build/QEMU-COPYING" 2>/dev/null || true

create-dmg "$OUT/$NAME.dmg" "$B" 2>/dev/null || { hdiutil create -volname "$NAME" \
    -srcfolder "$B" -ov -format UDZO "$OUT/$NAME.dmg"; }
echo "built: $OUT/$NAME.dmg"
