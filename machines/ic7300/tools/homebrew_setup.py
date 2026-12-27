#!/usr/bin/env python3
r"""Build a homebrew-capable IC-7300 for the emulator: a flash image with jeskko's loader
already installed, and an SD card holding every example app in \homebrew\.

    emu/.venv/bin/python3 machines/ic7300/tools/homebrew_setup.py [--fw 7300_142.dat]

Writes machines/ic7300/flash-homebrew.bin and machines/ic7300/sdcard-homebrew.img (both
gitignored), ready for

    webpanel.py --flash machines/ic7300/flash-homebrew.bin --sd machines/ic7300/sdcard-homebrew.img

(add --icount shift=1,sleep=off for the SSTV app; README.md says why)

Then MENU > SET > SD Card, page to 3/3, Homebrew Apps (see machines/ic7300/README.md).

Why the flash is built rather than installed: the loader is a firmware container
(sdk/loader/build.py), and build_flash.py lays any container out as the flat flash image the
machine boots. Running the radio's own SD-card Firmware Update on it instead (as the loader
README describes for a real radio) ends in the same running image, but costs a two-minute
update-and-restart on the emulator and a -global rza1h-spibsc.save-file round trip, for nothing
the emulator would learn from. That path is proven separately (machines/ic7300/README.md,
"The firmware's own SD-card updater works end to end").

Idempotent: every run rebuilds both images from the stock container and the sources, so a
card the firmware has written to (its IC-7300\ folder tree, saved settings) goes back to
fresh. Each image is written beside its target and renamed over it, so an emulator that has
the old one open keeps reading the old file, never a half-written one.

The apps' ELFs are kept where sdk/loader/test_emu.py and sdk/examples/sstv-rx/test_emu.py
look for them (each example's build/ directory), so those tests' symbol lookups work against
this card too. Intermediate files go to scratch/homebrew-setup/.
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent          # machines/ic7300/tools
MACHINE = HERE.parent                           # machines/ic7300
REPO = MACHINE.parents[1]
SDK = REPO / "sdk"
EXAMPLES = SDK / "examples"
WORK = REPO / "scratch" / "homebrew-setup"
FW_DIR = Path(os.environ.get("ICOM_FW_DIR", REPO / "private" / "ic7300"))

FLASH_OUT = MACHINE / "flash-homebrew.bin"
SD_OUT = MACHINE / "sdcard-homebrew.img"
SD_SIZE_MB = 128        # power of two (the sd-card model insists); apps total well under 1 MB

# (card name, example directory, extra sources, --keep directory relative to the example).
# Card names are the ones sdk/loader/test_emu.py expects; the picker shows them sorted, four
# rows a page: ABOUT, CUBE, HELLO, MINES on page 1, SSTV and TTF on page 2. The sstv-rx ELF lives in
# build/app/ because its test also builds a host decoder into build/.
APPS = [
    ("ABOUT", "about-box", [], "build"),
    ("CUBE", "cube", [], "build"),
    ("HELLO", "hello-gui", [], "build"),
    ("MINES", "minesweeper", [], "build"),
    ("SSTV", "sstv-rx", ["sstv_core.c"], "build/app"),
    ("TTF", "ttf-hello", [], "build/app"),
]


def run(*cmd, **kw) -> None:
    subprocess.run([str(c) for c in cmd], check=True, **kw)


def build_flash(fw: Path) -> None:
    loader_dat = WORK / "hb_loader_142.dat"
    run(sys.executable, SDK / "loader" / "build.py", fw, loader_dat)
    tmp = FLASH_OUT.with_suffix(".bin.tmp")
    run(sys.executable, HERE / "build_flash.py", loader_dat, tmp)
    os.replace(tmp, FLASH_OUT)


def build_apps() -> list[Path]:
    bins = []
    for name, example, extra, keep in APPS:
        src = EXAMPLES / example
        out = WORK / f"{name}.BIN"
        run(sys.executable, SDK / "tools" / "build_app.py", "--keep", src / keep, "-o", out,
            src / "main.c", *(src / e for e in extra))
        bins.append(out)
    return bins


def build_card(bins: list[Path]) -> None:
    tmp = SD_OUT.with_suffix(".img.tmp")
    run(sys.executable, HERE / "build_sdcard.py", "-o", tmp, "--size-mb", SD_SIZE_MB)
    # The partition starts at 1 MiB (build_sdcard.py); mtools addresses it with @@1M.
    run("mmd", "-i", f"{tmp}@@1M", "::homebrew")
    run("mcopy", "-i", f"{tmp}@@1M", *bins, "::homebrew/")
    os.replace(tmp, SD_OUT)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--fw", type=Path, default=FW_DIR / "7300_142.dat",
                    help="stock v1.42 container (the loader patches 1.42 addresses only)")
    args = ap.parse_args()

    if not args.fw.exists():
        sys.exit(f"{args.fw}: not found. Supply your own 7300_142.dat (private/ic7300/ or $ICOM_FW_DIR).")
    # sfdisk and mkfs.vfat (build_sdcard.py) live in /usr/sbin, which a normal user's PATH
    # on Debian leaves out; they work unprivileged on an image file, so just look there too.
    os.environ["PATH"] += os.pathsep + os.pathsep.join(("/usr/sbin", "/sbin"))
    missing = [t for t in ("arm-none-eabi-gcc", "mmd", "mcopy", "sfdisk", "mkfs.vfat")
               if not shutil.which(t)]
    if missing:
        sys.exit(f"missing tools on PATH: {', '.join(missing)} (gcc-arm-none-eabi, mtools, "
                 "fdisk, dosfstools)")

    WORK.mkdir(parents=True, exist_ok=True)
    build_flash(args.fw)
    build_card(build_apps())
    print(f"\nflash: {FLASH_OUT}\ncard:  {SD_OUT} (\\homebrew\\: {', '.join(a[0] for a in APPS)})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
