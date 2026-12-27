#!/usr/bin/env python3
"""Build a flat flash image for the `icom-ic7300` QEMU machine from an Icom update file.

Thin wrapper around the already-existing, already-tested `emu/flash_image.py`
-- no reimplementation of the container-offset-correction logic (the `0x2c`
header shift, see notes/base-loader.md's correction) here. QEMU's machine
code (`machines/ic7300/hw/ic7300.c`) loads the resulting file directly via
`rom_add_file_fixed()` at the real flash base address.

Usage:
    build_flash.py --dat FILE --out FLASH.bin [--eeprom-out EEPROM.img] [--json]
    build_flash.py [7300_1XX.dat] [output.bin]          (older positional form, kept)

FILE is an IC-7300 update file: the .dat itself, or Icom's download zip with one .dat inside.
On success it prints the radio model and firmware version (one line, or a JSON object with
--json) and exits 0. The JSON also says whether this release is known to run: "emulated" is
true, false or "untested", with a one-line "note" (SUPPORT below). A file for another radio, or anything that isn't an Icom container,
exits 2 with a one-line reason. With --dat/--out nothing is read from private/ or written
anywhere else: the paths given are the only files touched. --eeprom-out also writes the
EEPROM image the machine needs (`-M eeprom-image=FILE`) beside it; that image comes from
this repository's factory defaults, not from FILE, and is the same for every version. It
is in 1.41/1.42's EEPROM format and has the power bit clear (the radio waits for POWER):
an older release, switched on, rewrites it in its own format, as a radio does after a
downgrade, so keep the file (eeprom-drive) and it boots straight on after that.

Why a stable interface (22 Nov 2026): the macOS app's per-radio "Firmware..." panel builds
images from whatever update file the user picks, and keeps several versions side by side.
"""

from __future__ import annotations

import argparse
import io
import json
import os
import re
import sys
import zipfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tools"))

from emu import flash_image  # noqa: E402
from icom_fw import container  # noqa: E402

DEFAULT_CONTAINER = Path(os.environ.get("ICOM_FW_DIR", REPO / "private" / "ic7300")) / "7300_142.dat"
DEFAULT_OUTPUT = Path(__file__).resolve().parent.parent / "flash.bin"

# The version literal the VERSION screen shows ("IC-7300 Ver\0" + "1.42"); see
# notes/firmware-update.md. Its presence is also how an IC-7300 body is recognised.
VERSION_RE = re.compile(rb"IC-7300 Ver\x00(\d+\.\d+)")

# Which releases the emulator is known to run: fw_smoke.py's verdict (every check, both boot
# paths), so the macOS app can say so instead of showing a dark screen. Update it from a
# fw_smoke_all.sh run when the machine or a release's support changes. Anything not listed
# is "untested". 1.11 and 1.43 are from Icom Japan, 1.12-1.42 from Icom America; nothing older was
# ever published (notes/firmware-versions.md).
SUPPORT = {
    # version: (emulated, note); fw_smoke_all.sh on the build host, 25 Nov 2026 (1.43: 4 Dec 2026)
    **{v: (True, "boots and passes every fw_smoke.py check")
       for v in ("1.11", "1.12", "1.13", "1.14", "1.20", "1.21", "1.30", "1.40", "1.41", "1.42",
                 "1.43")},
}


class NotIc7300(Exception):
    pass


def read_update(path: Path) -> tuple[bytes, str]:
    """The container bytes, from a .dat or a zip holding exactly one .dat."""
    raw = path.read_bytes()
    if raw[:2] == b"PK":
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            dats = [n for n in z.namelist() if n.lower().endswith(".dat")]
            if len(dats) != 1:
                raise NotIc7300(f"{path.name}: expected one .dat in the zip, found {len(dats)}")
            return z.read(dats[0]), dats[0]
    return raw, path.name


def identify(data: bytes) -> dict:
    """Model and version from the decompressed main body, or NotIc7300."""
    try:
        fw = container.parse(data)
    except Exception as e:  # noqa: BLE001 - any parse failure means "not ours"
        raise NotIc7300("not an IC-7300 update container (firmware for another radio, or not an "
                        f"Icom update file): {e.__class__.__name__}: {e}")
    body = fw.body.decompressed
    if b"IC-7300MK2" in body:
        raise NotIc7300("this is IC-7300MK2 firmware; only the IC-7300 (MK1) is emulated")
    m = VERSION_RE.search(body)
    if not m:
        raise NotIc7300("no IC-7300 version string in the main image: firmware for another radio?")
    version = m.group(1).decode()
    emulated, note = SUPPORT.get(version, (None, "untested: no fw_smoke.py run on this release"))
    return {"model": "IC-7300", "version": version, "container": fw.version_string,
            "warnings": list(fw.warnings),
            "emulated": "untested" if emulated is None else emulated, "note": note}


def build(data: bytes, out: Path) -> None:
    # flash_image works from a file path; hand it the container bytes through a temp file
    # next to the output, so nothing outside the given paths' directory is touched.
    tmp = out.with_name(out.name + ".container.tmp")
    try:
        tmp.write_bytes(data)
        image = flash_image.build_from_container(tmp)
    finally:
        tmp.unlink(missing_ok=True)
    out.write_bytes(bytes(image.data))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dat", type=Path, help="IC-7300 update file (.dat or Icom's .zip)")
    ap.add_argument("--out", type=Path, help="flash image to write")
    ap.add_argument("--eeprom-out", type=Path, help="also write the machine's EEPROM image here")
    ap.add_argument("--json", action="store_true", help="print the result as one JSON object")
    ap.add_argument("positional", nargs="*", help=argparse.SUPPRESS)
    args = ap.parse_args(argv)

    dat = args.dat or (Path(args.positional[0]) if args.positional else DEFAULT_CONTAINER)
    out = args.out or (Path(args.positional[1]) if len(args.positional) > 1 else DEFAULT_OUTPUT)
    try:
        data, name = read_update(dat)
        info = identify(data)
        build(data, out)
    except NotIc7300 as e:
        print(json.dumps({"ok": False, "error": str(e)}) if args.json else f"error: {e}",
              file=sys.stdout if args.json else sys.stderr)
        return 2
    except OSError as e:
        print(json.dumps({"ok": False, "error": str(e)}) if args.json else f"error: {e}",
              file=sys.stdout if args.json else sys.stderr)
        return 1
    info.update({"ok": True, "source": name, "flash": str(out)})
    if args.eeprom_out:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from build_riic_eeprom_image import build as build_eeprom  # noqa: E402
        import contextlib
        with contextlib.redirect_stdout(io.StringIO()):   # its progress lines would break --json
            build_eeprom(args.eeprom_out, pwrk_hold=True)
        info["eeprom"] = str(args.eeprom_out)
    if args.json:
        print(json.dumps(info))
    else:
        print(f"{info['model']} firmware {info['version']} -> {out}"
              + (f" (EEPROM image {args.eeprom_out})" if args.eeprom_out else ""))
        if info["emulated"] is not True:
            print(f"note: {info['note']}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
