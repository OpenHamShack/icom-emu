#!/usr/bin/env python3
"""Build a microSD card image for the IC-705 machine (SDHI0, -drive if=sd).

The card is what a PC-formatted SDHC card looks like: an MBR with one FAT32
partition (type 0x0C) at sector 8192, the 4 MiB alignment SD Association
formatters use. By default the IC-705 folder tree is created too, with the
names 705E140 itself uses (its C:\\IC-705\\... path strings; see
notes/sdcard.md). The radio creates the same tree on first insert or after
MENU > SET > SD Card > Format, so a blank card (--blank) also works; the tree
is there so files can be dropped in before the first boot.

    --apps DIR   copies every file of DIR into IC-705/Apps, where SQ6EMM's
                 ICAP loader looks (MENU > SET > Apps). Needs his patched
                 firmware; stock 705E140 ignores the folder.
    --dat FILE   copies a firmware .dat into IC-705/ (MENU > SET > SD Card >
                 Firmware Update lists .dat files there).
    --put SRC=DEST  any other file, DEST relative to the card root.

The image is sparse and its size a power of two (QEMU's sd-card insists).
4 GiB is the default: above 2 GiB QEMU presents an SDHC card, as every
microSD sold for a 705 is, so the firmware takes its block-addressed path.

Tools: sfdisk-free (the MBR is written here), mkfs.vfat for the filesystem
and mtools to fill it, both standard Debian packages already on the workstation. No
data is fetched; the image goes wherever -o says (private/ or a scratch dir,
since app bundles and firmware are not ours to commit).

Usage:
    build_sdcard.py -o private/ic705/sdcard.img
    build_sdcard.py -o card.img --apps private/ic705/apps/705E-20261119v14
    build_sdcard.py -o card.img --blank --size-mb 1024
"""

from __future__ import annotations

import argparse
import os
import shutil
import struct
import subprocess
import sys
from pathlib import Path

PART_START = 8192               # sectors: 4 MiB, SD Association alignment
SECTOR = 512

# 705E140's own folder names (main image strings "C:\IC-705\..."). Casing as the
# firmware writes it; FAT is case-insensitive, but long names keep the case shown
# on a PC.
TREE = [
    "IC-705",
    "IC-705/AH-705",
    "IC-705/Capture",
    "IC-705/Csv",
    "IC-705/Csv/GpsMemory",
    "IC-705/Csv/MemoryCh",
    "IC-705/Csv/RptList",
    "IC-705/Csv/ScanEdge",
    "IC-705/Csv/YourMemory",
    "IC-705/Decode",
    "IC-705/Decode/Psk",
    "IC-705/Decode/Rtty",
    "IC-705/Gps",
    "IC-705/OpeningPicture",
    "IC-705/Picture",
    "IC-705/QsoLog",
    "IC-705/RptMoni",
    "IC-705/RxLog",
    "IC-705/Setting",
    "IC-705/Voice",
    "IC-705/VoiceTx",
]
APPS = "IC-705/Apps"            # SQ6EMM's ICAP loader (README, 20261119v14)


def tool(name: str) -> str:
    """mkfs.vfat lives in /usr/sbin, which is not on a normal user's PATH."""
    found = shutil.which(name) or shutil.which(name, path="/usr/sbin:/sbin")
    if not found:
        raise SystemExit(f"error: {name} not found (Debian: dosfstools / mtools)")
    return found


def write_mbr(img: Path, total_sectors: int) -> None:
    entry = struct.pack("<B3sB3sII", 0x00, b"\xfe\xff\xff", 0x0C, b"\xfe\xff\xff",
                        PART_START, total_sectors - PART_START)
    mbr = bytearray(SECTOR)
    mbr[446:462] = entry
    mbr[510:512] = b"\x55\xaa"
    with img.open("r+b") as f:
        f.write(mbr)


def mtools(*args: str, img: Path) -> None:
    env = dict(os.environ, MTOOLS_SKIP_CHECK="1", MTOOLS_NO_VFAT="0")
    subprocess.run([tool(args[0]), "-i", f"{img}@@{PART_START * SECTOR}", *args[1:]],
                   check=True, env=env, capture_output=True)


def build(out: Path, size_mb: int, blank: bool, apps: Path | None, dat: Path | None,
          puts: list[tuple[Path, str]]) -> list[str]:
    if size_mb <= 0 or size_mb & (size_mb - 1):
        raise SystemExit(f"error: {size_mb} MiB is not a power of two (QEMU sd-card)")
    total = size_mb * (1 << 20) // SECTOR
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("wb") as f:
        f.truncate(total * SECTOR)
    write_mbr(out, total)
    part_kib = (total - PART_START) * SECTOR // 1024
    subprocess.run([tool("mkfs.vfat"), "-F", "32", "-n", "IC-705", "--offset",
                    str(PART_START), str(out), str(part_kib)], check=True, capture_output=True)

    placed = []
    dirs = [] if blank else list(TREE)
    if (apps or dat) and not dirs:
        dirs = ["IC-705"]
    if apps:
        dirs.append(APPS)
    for d in dirs:
        mtools("mmd", f"::{d}", img=out)
    if apps:
        for f in sorted(p for p in apps.iterdir() if p.is_file()):
            mtools("mcopy", str(f), f"::{APPS}/{f.name}", img=out)
            placed.append(f"{APPS}/{f.name}")
    if dat:
        mtools("mcopy", str(dat), f"::IC-705/{dat.name}", img=out)
        placed.append(f"IC-705/{dat.name}")
    for src, dest in puts:
        parent = dest.rsplit("/", 1)[0] if "/" in dest else ""
        if parent:
            subprocess.run([tool("mmd"), "-D", "s", "-i", f"{out}@@{PART_START * SECTOR}",
                            f"::{parent}"], env=dict(os.environ, MTOOLS_SKIP_CHECK="1"),
                           capture_output=True)
        mtools("mcopy", str(src), f"::{dest}", img=out)
        placed.append(dest)
    return placed


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("-o", "--output", type=Path, required=True)
    ap.add_argument("--size-mb", type=int, default=4096)
    ap.add_argument("--blank", action="store_true", help="filesystem only, no IC-705 tree")
    ap.add_argument("--apps", type=Path, help="folder whose files go to IC-705/Apps")
    ap.add_argument("--dat", type=Path, help="firmware .dat to put in IC-705/")
    ap.add_argument("--put", action="append", default=[], metavar="SRC=DEST")
    a = ap.parse_args(argv)
    puts = []
    for p in a.put:
        src, sep, dest = p.partition("=")
        if not sep or not Path(src).is_file():
            ap.error(f"--put {p}: want an existing SRC=DEST")
        puts.append((Path(src), dest.strip("/")))
    placed = build(a.output, a.size_mb, a.blank, a.apps, a.dat, puts)
    print(f"wrote {a.output} ({a.size_mb} MiB, MBR + FAT32 at sector {PART_START}"
          f"{', blank' if a.blank else ', IC-705 tree'})")
    for p in placed:
        print("  ", p)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
