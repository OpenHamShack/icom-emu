# Icom emulator — ready-made Linux build

This is a prebuilt, ready-to-run package of the Icom RZ/A1 emulator for
**64-bit (x86_64) Linux with glibc**. It saves you compiling QEMU: the custom
`qemu-system-arm` (with the IC-7300 / IC-9700 / IC-705 machines built in) is
already here, at `qemu/qemu-src/build/qemu-system-arm`.

**No Icom firmware is included.** You supply your own legally-obtained firmware,
exactly as with a source build. Nothing here has run on real hardware — it is a
reverse-engineering and homebrew tool. See the main `README.md`.

## What you need on your machine

- A 64-bit glibc Linux desktop (the binary is dynamically linked).
- **GTK 3** and the usual desktop libraries — the live window is QEMU's GTK
  display. On Debian/Ubuntu:

      sudo apt install libgtk-3-0 libpixman-1-0 libgnutls30 libslirp0 \
                       libusb-1.0-0 libasound2 libpng16-16 libcurl4

  (Most desktop installs already have these.)
- **Python 3.10+** and the standard build tools, plus for building homebrew apps
  or SD-card images: `arm-none-eabi-gcc`, `binutils-arm-none-eabi`, `mtools`.

## First run

```sh
./bootstrap.sh                                   # one-time: Python venv + packages

export ICOM_FW_DIR=/path/to/your/firmware        # directory holding e.g. 7300_142.dat
emu/.venv/bin/python machines/ic7300/tools/build_flash.py
emu/.venv/bin/python machines/ic7300/tools/build_riic_eeprom_image.py

python3 machines/ic7300/tools/run_gui.py         # live front-panel window
```

The GTK window is the front panel: mouse = touchscreen, scroll = main dial,
keyboard maps to the physical keys. See `machines/ic7300/README.md` for every
flag and the headless/QMP/GDB launch, and `machines/<radio>/README.md` for the
IC-9700 and IC-705.

## Licence

The emulator is MIT (see `LICENSE` / `NOTICE`). The bundled `qemu-system-arm` is
**GPL-2.0-or-later** (QEMU plus the patches in `qemu/patches/`); its
corresponding-source pointer and QEMU's licence are in
`qemu/qemu-src/build/GPL-SOURCE.txt` and `QEMU-COPYING`. To rebuild the binary
yourself, run `qemu/setup.sh`.

Not affiliated with or endorsed by Icom. "IC-7300", "IC-9700", "IC-705" and
"Icom" are trademarks of Icom Inc.
