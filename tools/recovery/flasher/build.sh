#!/bin/bash
# Build flasher.bin, the RAM image jtag_flash.py loads. Needs arm-none-eabi-gcc.
#
# flasher.bin is committed, so running the recovery needs no cross-compiler; rebuild and
# commit it whenever flasher.c, start.S, flasher.h or flasher.ld change. The flags keep the
# output byte-for-byte reproducible for a given compiler, so a rebuild that changes nothing
# shows no diff.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
OUT="${1:-$HERE}"
CC=arm-none-eabi-gcc
OBJCOPY=arm-none-eabi-objcopy
mkdir -p "$OUT"
ELF="$(mktemp -d)"
trap 'rm -rf "$ELF"' EXIT
# -marm: the entry, the bkpts and the host's breakpoints all assume ARM state.
# -mgeneral-regs-only: no VFP/NEON, which is off after reset.
$CC -mcpu=cortex-a9 -marm -mgeneral-regs-only -Os -ffreestanding -nostdlib -nostartfiles \
    -fno-builtin -fno-common -Wall -Wextra -Werror -ffunction-sections -Wl,--gc-sections \
    -Wl,--build-id=none -T "$HERE/flasher.ld" -o "$ELF/flasher.elf" \
    "$HERE/start.S" "$HERE/flasher.c"
$OBJCOPY -O binary "$ELF/flasher.elf" "$OUT/flasher.bin"
echo "built $OUT/flasher.bin ($(stat -c %s "$OUT/flasher.bin") bytes)"
