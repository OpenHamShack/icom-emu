#!/bin/sh
# Build EEBACKUP.APP with the Arm GNU toolchain (arm-none-eabi-gcc) and python3, from this
# directory or any other. The flags are the SDK's (sdk/ is SQ6EMM's ICAP SDK, MIT, vendored so the
# build needs nothing outside this folder); -Os because size matters more than speed here: the
# app spends its time waiting for the EEPROM and the SD card. Output: EEBACKUP.APP next to this file.
set -e
D=$(cd "$(dirname "$0")" && pwd)
O=${OUT:-$D/build}
mkdir -p "$O"
CF="-mcpu=cortex-a9 -marm -mfpu=neon-vfpv3 -mfloat-abi=hard -Os -ffreestanding -nostdlib -fno-builtin \
    -fno-pic -mword-relocations -fno-common -fno-tree-loop-distribute-patterns -fno-section-anchors \
    -Wall -Wextra -Wno-unused-parameter -I$D/sdk -I$D"
LF="-nostdlib -T $D/sdk/app.ld -Wl,--emit-relocs -Wl,--no-dynamic-linker"
arm-none-eabi-gcc $CF -c "$D/sdk/icap_start.S" -o "$O/icap_start.o"
arm-none-eabi-gcc $CF -c "$D/eebackup.c" -o "$O/eebackup.o"
arm-none-eabi-gcc $CF -c "$D/sha256.c" -o "$O/sha256.o"
arm-none-eabi-gcc $CF $LF "$O/icap_start.o" "$O/eebackup.o" "$O/sha256.o" -lgcc -o "$O/eebackup.elf"
python3 "$D/sdk/mkapp.py" "$O/eebackup.elf" "$O/EEBACKUP.APP" --name EEBACKUP --models 2 --stack 8192 --abi 3
ls -l "$O/EEBACKUP.APP"
