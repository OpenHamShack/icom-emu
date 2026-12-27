#!/usr/bin/env python3
"""Build the 16 MiB IC181 QSPI flash image for the ic9700 QEMU machine.

The layout is the one SQ6EMM documented from real flash dumps
(IC9700_FLASH_LAYOUT.md): 64 KiB bootstrap+loader, slot A, slot B, and a
16-byte slot marker at 0xff0000. Both slots get the same image and the
marker is left erased (0xff), so the stock loader boots slot A exactly as a
radio that has only ever had one update would. Writing slot B too means the
SD updater's "write the inactive slot" path starts from realistic contents.

Decoding is delegated to SQ6EMM's MIT icom_rza1_decode.py rather than
reimplemented; set ICOM_RZA1_DECODE to its directory if it is not in the
default research checkout. This will move to the shared icom-gen2 helper
once that lands in tools/.

Usage: build_flash.py FILE [OUT] [--json]
  FILE  an IC-9700 update: the .dat, or Icom's .zip holding one (stock or patched)
  OUT   where to write the 16 MiB image; without it, only report on FILE
Prints the model, the unit versions the file's header carries (what the radio's updater
compares), the main firmware version from the decoded image, and whether the image has
SQ6EMM's ICAP runtime. Exit 0 ok, 2 if FILE is not an IC-9700 update or cannot be read.
Only the paths given are used (the Mac app's firmware panel relies on that). Run with no
arguments it still builds private/ic9700/flash.bin from 9700E150.dat, for older scripts.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import zipfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
DECODER_DIR = Path(os.environ.get(
    "ICOM_RZA1_DECODE",
    Path.home() / "reverse-engineering-notes"))
sys.path.insert(0, str(DECODER_DIR))
from icom_rza1_decode import derive_key, find_start, autokey_decode, _find_main  # noqa: E402

FLASH_SIZE = 0x1000000
SLOT_SIZE = 0x7f0000
MARKER = 0xff0000


def build(dat: bytes) -> bytes:
    key, _ = derive_key(dat)
    start, iv, _ = find_start(dat, key)
    body, _ = autokey_decode(dat[start:start + 0x800000], start, key, iv)
    assert len(body) == 0x800000, hex(len(body))
    img = bytearray(b"\xff" * FLASH_SIZE)
    img[0:0x10000] = body[0:0x10000]
    img[0x10000:0x10000 + SLOT_SIZE] = body[0x10000:0x800000]
    img[0x800000:0x800000 + SLOT_SIZE] = body[0x10000:0x800000]
    assert img[MARKER:MARKER + 16] == b"\xff" * 16
    return bytes(img)


# The file's own markers: it starts 33 99 11 33 and ends with the model, 0x1339 little-endian
# (the radio's updater checks both, main @0x2005e8c0). The header then carries the unit
# versions: front CPU, region/data, sub CPU, FPGA. Japanese (J) files leave the region
# field as eight zero bytes; the domestic radio has no region unit to update.
DAT_MAGIC, DAT_MODEL = bytes.fromhex("33991133"), bytes.fromhex("3913")
UNIT_RE = re.compile(rb"(\d\.\d\d-\w{3})(\d\.\d\d-\w{3}|\x00{8})(\d\.\d\d)(\d\.\d\d)")
MAIN_VER = b"IC-9700 Ver\x00"     # the version screen's string, then the version itself


def read_update(path: Path) -> bytes:
    """The .dat bytes, from a .dat or from a zip holding exactly one."""
    if zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as z:
            dats = [n for n in z.namelist() if n.lower().endswith(".dat")]
            if len(dats) != 1:
                raise ValueError(f"{path.name}: expected one .dat in the zip, found {len(dats)}")
            return z.read(dats[0])
    return path.read_bytes()


def describe(dat: bytes, img: bytes | None) -> dict:
    info = {"model": "IC-9700", "model_code": "0x1339", "size": len(dat),
            "sha256": hashlib.sha256(dat).hexdigest()}
    m = UNIT_RE.search(dat[:0x40])
    if m:
        info.update(zip(("front_cpu", "region", "sub_cpu", "fpga"),
                        (g.rstrip(b"\0").decode() for g in m.groups())))
    if img is not None:
        # The slots hold main LZSS-compressed (the bootstrap unpacks it at boot), so look
        # in the unpacked image; slot A plus the bootstrap is the decoded body.
        found = _find_main(img[:0x800000])
        main = found[2] if found else b""
        i = main.find(MAIN_VER)
        if i >= 0:
            info["main"] = main[i + len(MAIN_VER):i + len(MAIN_VER) + 8].split(b"\0")[0].decode()
        info["variant"] = "icap" if b"ICAPRT" in main else "stock"
        if found:
            info["main_sha256"] = hashlib.sha256(main).hexdigest()
    return info


def expected_units(info: dict) -> dict:
    """The unit versions main's power-up check wants (bring-up.md gates 14 and 24): the
    header's DV-DSP ("sub_cpu" in the header's order) and FPGA versions, and the region
    string the SCIF3 unit (Icom's sub CPU) reports. J headers leave the region blank, and
    J main expects "2.10-J00"; the 31 official builds all follow that rule."""
    return {"region": info.get("region") or "2.10-J00",
            "sub_cpu": info.get("sub_cpu", "3.62"), "fpga": info.get("fpga", "3.27")}


def main() -> int:
    args = [a for a in sys.argv[1:] if a != "--json"]
    as_json = "--json" in sys.argv[1:]
    if not args:
        src = REPO / "private/ic9700/9700E150.dat"
        if not src.exists():  # worktrees share the main checkout's private/
            src = Path.home() / "icom-emu/private/ic9700" / src.name
        args = [str(src), str(Path.home() / "icom-emu/private/ic9700/flash.bin")]
    src = Path(args[0])
    try:
        dat = read_update(src)
    except (OSError, ValueError, zipfile.BadZipFile) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    if dat[:4] != DAT_MAGIC or dat[-2:] != DAT_MODEL:
        print(f"error: {src.name} is not an IC-9700 update file "
              f"(starts {dat[:4].hex()}, model {dat[-2:][::-1].hex()})", file=sys.stderr)
        return 2
    img = build(dat)
    info = describe(dat, img)
    info["expected"] = expected_units(info)
    if len(args) > 1:
        out = Path(args[1])
        out.write_bytes(img)
        info["wrote"] = args[1]
        # What the emulated units must report for this firmware to boot without a "version
        # is different" dialog; panel.py --firmware-dir reads it from beside flash.bin.
        (out.parent / "expected.json").write_text(json.dumps(info["expected"]) + "\n")
    if as_json:
        print(json.dumps(info))
    else:
        print(" ".join(f"{k}={v}" for k, v in info.items()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
