#!/usr/bin/env python3
"""Build a 16 MiB QSPI flash image (IS25LP128) for the IC-705 QEMU machine.

The IC-705 updater writes the *decoded* .dat main body to flash verbatim.
Layout, each region with the evidence for it:

  0x000000-0x600000  body[0:0x600000]: bootstrap and slot A (SQ6EMM,
                     IC705_FLASH_LAYOUT.md: byte-identical on a real dump).
  0x600000-0xBF0000  body[0x10000:0x600000]: slot B, the same image 0x5F0000
                     higher. BI1BIF's J140 trace reads graphics at
                     0x18852000 = body 0x262000 + 0x5F0000, and the stock
                     updater writes the inactive slot. A radio that has been
                     updated has both slots filled, so both get this image.
  0xBF0000           16-byte boot-slot marker, left erased (BI1BIF: an erased
                     marker selects the first slot).
  0xC00000-0xFC0000  body[0x600000:0x9C0000], the .dat's trailing "constant
                     region": fonts and resources. The firmware reads the font
                     records at 0x18C00000 and 0x18FA2588 (BI1BIF), which are
                     body 0x600000 and 0x9A2588 at this offset.
  everything else    erased (0xFF). The DSP and WLAN images are loaded into
                     their own chips, not read from here.

Unknown regions stay erased rather than guessed, so a wrong guess cannot quietly
feed the firmware plausible-looking garbage.

Decoding is SQ6EMM's ic705_decode.py (MIT), vendored in byof/ at a pinned commit so the
tool works anywhere (the build host, the native apps). ICOM_BYOF_DIR overrides it.

Usage (the stable interface for the apps' Firmware panel, the same shape as the IC-7300's):
    build_flash.py --dat FILE --out flash.bin [--fpga-out fpga-flash.bin] [--json]
    build_flash.py --dat FILE --out-dir DIR      (flash.bin, fpga-flash.bin, info.json)
    build_flash.py [705E140.dat] [flash.bin]     (old positional form)
Defaults: private/ic705/705E140.dat -> private/ic705/flash.bin

FILE is an Icom .dat, the .zip Icom ships it in, or a patched .dat (SQ6EMM). The flash goes
to -kernel. The FPGA/IF-DSP configuration flash comes from the same file and goes to
`-drive if=mtd,format=raw,readonly=on,file=...`. The tool prints
"IC-705 firmware 1.40 E (705E140) -> OUT", or with --json one object: ok, model, version,
region, chip_versions (the header's version strings in order), chips (the same by name:
subcpu, dvdsp, dsp0-2), wlan_version, qemu_args, main_md5, build, source, flash, fpga.
qemu_args are the -global options that make the chip models report what this release
expects (empty for 705E140); probe_boot.board_args(flash=...) adds them from info.json. It exits 2 when FILE is not
IC-705 firmware ({"ok": false, "error": ...}). With explicit paths it reads only FILE and
writes only the outputs.
A patched .dat (SQ6EMM's icom_patch.py output) builds the same way; the whole
decoded body, including his patched bootstrap, goes in unchanged.
"""

from __future__ import annotations

import hashlib
import os
import struct
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
# SQ6EMM's decoder (MIT), vendored in byof/ (see byof/README.md). ICOM_BYOF_DIR points at
# another checkout, e.g. to try a newer upstream version.
BYOF = Path(os.environ.get("ICOM_BYOF_DIR", Path(__file__).resolve().parent / "byof"))
FLASH_SIZE = 16 << 20          # IS25LP128
DIRECT_SPAN = 0x600000         # verified 1:1 with the decoded body
BODY_SPAN = 0x9C0000           # main autokey domain, header field 0x38
SLOT_B = 0x5F0000              # second image slot, see the layout above
TAIL = 0xC00000                # where body[0x600000:] lives

# The patch set SQ6EMM ships for v14 is keyed to the stock decoded main image, so a
# mismatch there means a different .dat, not a decoder bug worth debugging here.
# The patched entry is the main_md5 his patch JSON promises for its output, so a
# flash built from his .dat names itself and a wrong patch run shows as UNKNOWN.
KNOWN_MAIN_MD5 = {
    "62fbe39f29bcf0b3cc341b861912047d": "705E140",
    "290c76af32ecc54c23aa0b9a0aa797a3": "705E140 + SQ6EMM 20261119v14",
    # Every other release Icom publishes, E and J (downloaded 22 Nov 2026,
    # notes/firmware-matrix.md). Identification only: the tool builds any IC-705 .dat.
    "0de2508b2b932f739efa56e7bdf4c962": "705E110",
    "2a8522df75326f92e1e77f38de9b9d58": "705E111",
    "b29e5d7f118fcba5332210e10f9bc51c": "705E112",
    "54ab51dc3c13f2a90689e112d17dd4e0": "705E120",
    "bd47a93452ddc97ff1ced0c6e03a034d": "705E124",
    "3489328c031f56ffca2d481427815b48": "705E126",
    "5d1c916454d32e2687b0cea5ff54de80": "705E127",
    "e87b1b45015fd36bb396406207e874c5": "705E130",
    "77db12bb966fc1bc654f5a96ad5de9d7": "705E131",
    "5b26365240f9bbd59c1db1a8ebc8ad11": "705E132",
    "228e5b865191c71110d0d8db3a4629cf": "705J108",
    "baa34babf1ec00ccc2247d652d54473f": "705J109",
    "f7b290ad8edb5afde024cdfbea19b79d": "705J110",
    "9454536c30cbae3854f7f700a2007740": "705J111",
    "d874ae4055e5e66d52cccdefc740fd77": "705J112",
    "70d2daa8cc96fe12eb3f94c4cc490f64": "705J120",
    "3f2ecb9ef77ab4fb39d17bb7c61403e0": "705J124",
    "cb3a0ce41616be28a664f2bae9ae93cb": "705J126",
    "121d734c0346201d1334d99ccc5c63a2": "705J127",
    "37998cad68e9392502c987b441526002": "705J130",
    "a0a7ef9022ed6bae6c1e9bc9c6fb2390": "705J131",
    "4806a86f36cb1fb71ee918a7e1467090": "705J132",
    "c8202dfae07bca21b2d28f6015346863": "705J140",
}


def decode_body(raw: bytes) -> bytes:
    sys.path.insert(0, str(BYOF))
    from ic705_decode import feedback_decode, feedback_reverse  # noqa: E402
    if struct.unpack_from("<I", raw, 0x38)[0] != BODY_SPAN:
        raise SystemExit("not an IC-705 .dat (field 0x38 != 0x9c0000)")
    bootstrap, iv = feedback_reverse(raw[0x64:0x10064], 0x64)
    body, _ = feedback_decode(raw[0x64:0x64 + BODY_SPAN], 0x64, iv)
    if body[:0x10000] != bootstrap or body[:4] != bytes.fromhex("18f09fe5"):
        raise SystemExit("bootstrap did not decode to ARM reset vectors")
    return body


def main_image_md5(body: bytes) -> str:
    from ic705_decode import lzss_decode  # noqa: E402
    csize, osize = struct.unpack_from("<II", body, 0x10000)
    image, _ = lzss_decode(body[0x10008:0x10008 + csize], osize)
    return hashlib.md5(image).hexdigest()


def read_update(path: Path) -> bytes:
    """The .dat bytes, from a .dat or from the .zip Icom ships it in."""
    import zipfile

    if zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as z:
            dats = [n for n in z.namelist() if n.lower().endswith(".dat")]
            if len(dats) != 1:
                raise SystemExit(f"{path.name}: expected one .dat in the zip, found {len(dats)}")
            return z.read(dats[0])
    return path.read_bytes()


# The .dat header's version block, raw[4:0x2c]: fixed-width ASCII fields, NUL-filled when
# absent. Which field is which chip comes from 705E140, where the boot check (0x200799f0)
# compares the radio's answers with literals in the image ("1.20-E00" at 0x20079c88, then
# "3.06", "1.41", "3.00") that are exactly fields 2-6. Every release downloaded on
# 22 Nov 2026 (E 1.10-1.40, J 1.08-1.40) carries the same literals as its own header. The J
# releases leave the sub CPU field empty (they do not update it); their images expect
# "1.20-J00". Fields 0 and 1 are not compared at boot and their meaning is not known (field 0
# rises with every release: 2.30-J00 in 1.08, 4.52-E00 in 1.40).
#
# The IF DSP/FPGA records are not in record order. 705E140 cannot tell (records 1 and 2 are
# both "3.00"), but J108's check (0x20074ad8-0x20074b30) compares record 0 (S2+0x10) with
# "1.11", record 1 (S2+0x1d) with "1.01" and record 2 (S2+0x2a) with "0.10", while its header
# reads 1.11, 0.10, 1.01: the header holds records 0, 2, 1. J109 is the same.
HEADER_FIELDS = (("hdr0", 4, 8), ("hdr1", 12, 8), ("subcpu", 20, 8), ("dvdsp", 28, 4),
                 ("dsp0", 32, 4), ("dsp2", 36, 4), ("dsp1", 40, 4))


def header_chips(raw: bytes) -> dict:
    return {name: raw[off:off + n].rstrip(b"\0").decode("ascii", "replace")
            for name, off, n in HEADER_FIELDS}


def wlan_version(image: bytes) -> str | None:
    """The CC3120 versions this release's WLAN manager insists on, "FW/PHY/NWP".

    They are not in the header. The manager compares sl_DeviceGet's FwVersion, PhyVersion and
    NwpVersion with a 12-byte table (705E140 0x20116b58: 2.0.0.0, 2.2.0.7, 3.17.0.4); 1.12
    and earlier have 2.0.0.0, 2.2.0.6, 3.11.1.0, matching Icom's release notes. Found by its
    FW 2.0.0.0 / PHY 2.2.0.x prefix, which occurs once in every release; None if it does not
    (the model then answers 705E140's)."""
    import re

    hits = [m.start() for m in re.finditer(rb"\x02\x00\x00\x00\x02\x02\x00.\x03", image,
                                           re.S)]
    if len(hits) != 1:
        return None
    t = image[hits[0]:hits[0] + 12]
    return "/".join(".".join(str(b) for b in t[i:i + 4]) for i in (0, 4, 8))


def device_globals(info: dict) -> list[str]:
    """QEMU -global options that make the chip models answer what this release expects.

    705E140 gets none, so a stock launch is byte-for-byte what it was before the properties
    existed. ',' separates QEMU options, so multi-part values use '/'."""
    chips, region = info.get("chips") or {}, info.get("region", "E")
    subcpu = chips.get("subcpu") or (f"1.20-{region}00" if region in "EJ" else "")
    want = {
        "ic705-subcpu.version": (subcpu, "1.20-E00"),
        "ic705-dvdsp.version": (chips.get("dvdsp", ""), "1.41"),
        "ic705-dspfpga.version": ("/".join(chips.get(k, "") for k in ("dsp0", "dsp1", "dsp2")),
                                  "3.06/3.00/3.00"),
        "ic705-cc3120.version": (info.get("wlan_version") or "", "2.0.0.0/2.2.0.7/3.17.0.4"),
    }
    out = []
    for prop, (value, default) in want.items():
        if value and value.strip("/") and value != default:
            out += ["-global", f"{prop}={value}"]
    return out


def describe(raw: bytes, body: bytes) -> dict:
    """Model, version and region, and the chip versions the release expects (chips, from the
    header, and wlan_version, from the image). The main version is the most common "X.YY"
    string in the main image: every release from J108 to E140 has its own five times and
    any other once (705E140: "1.40" x5)."""
    import re
    from collections import Counter
    from ic705_decode import lzss_decode  # noqa: E402

    hdr = raw[4:0x2c].decode("ascii", "replace")
    chip_list = re.findall(r"\d\.\d\d(?:-[A-Z0-9]{3})?", hdr)
    chips = header_chips(raw)
    csize, osize = struct.unpack_from("<II", body, 0x10000)
    image, _ = lzss_decode(body[0x10008:0x10008 + csize], osize)
    # The chip versions used to be excluded here, which dropped 705E120's own "1.20" (the
    # sub CPU field is "1.20-E00") and named it "unknown". The count alone is unambiguous.
    found = Counter(m.group(1).decode() for m in re.finditer(rb"\x00(\d\.\d\d)\x00", image))
    version = found.most_common(1)[0][0] if found and found.most_common(1)[0][1] > 1 else "unknown"
    region = chips["hdr0"][5:6] if len(chips["hdr0"]) == 8 else "?"
    md5 = hashlib.md5(image).hexdigest()
    info = dict(model="IC-705", version=version, region=region, chip_versions=chip_list,
                chips=chips, wlan_version=wlan_version(image),
                main_md5=md5, build=KNOWN_MAIN_MD5.get(md5, "unknown build"))
    info["qemu_args"] = device_globals(info)
    return info


class NotIc705(Exception):
    pass


def build(src: Path, out: Path, fpga_out: Path | None) -> dict:
    """Decode src, write the flash image (and the FPGA flash), return what it is."""
    import tempfile

    raw = read_update(src)
    if len(raw) < 0x9c0064 or struct.unpack_from("<I", raw, 0x38)[0] != BODY_SPAN:
        raise NotIc705(f"{src.name} is not IC-705 firmware")
    body = decode_body(raw)
    info = describe(raw, body)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(flash_image(body))
    info.update(ok=True, source=src.name, flash=str(out))
    if fpga_out:
        with tempfile.TemporaryDirectory() as tmp:
            from ic705_decode import decode_file  # noqa: E402

            dat = Path(tmp) / "update.dat"
            dat.write_bytes(raw)
            decode_file(dat, Path(tmp) / "out")
            fpga_out.parent.mkdir(parents=True, exist_ok=True)
            fpga_out.write_bytes((Path(tmp) / "out" / "dsp.image.bin").read_bytes())
        info["fpga"] = str(fpga_out)
    return info


def flash_image(body: bytes) -> bytes:
    flash = bytearray(b"\xff" * FLASH_SIZE)
    flash[:DIRECT_SPAN] = body[:DIRECT_SPAN]
    flash[SLOT_B + 0x10000:SLOT_B + DIRECT_SPAN] = body[0x10000:DIRECT_SPAN]
    flash[TAIL:TAIL + BODY_SPAN - DIRECT_SPAN] = body[DIRECT_SPAN:BODY_SPAN]
    return bytes(flash)


def main(argv: list[str] | None = None) -> int:
    import argparse
    import json

    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dat", type=Path, help="IC-705 update file (.dat, Icom's .zip, or patched)")
    ap.add_argument("--out", type=Path, help="flash image to write")
    ap.add_argument("--fpga-out", type=Path,
                    help="also write the FPGA/IF-DSP configuration flash from the same file")
    ap.add_argument("--out-dir", type=Path,
                    help="shorthand: DIR/flash.bin, DIR/fpga-flash.bin and DIR/info.json")
    ap.add_argument("--json", action="store_true", help="print the result as one JSON object")
    ap.add_argument("positional", nargs="*", help=argparse.SUPPRESS)
    a = ap.parse_args(argv)

    private = REPO / "private" / "ic705"
    if not private.exists():  # worktrees share the main checkout's private/
        private = Path.home() / "icom-emu" / "private" / "ic705"
    dat = a.dat or (Path(a.positional[0]) if a.positional else private / "705E140.dat")
    out, fpga = a.out, a.fpga_out
    if a.out_dir:
        out, fpga = a.out_dir / "flash.bin", a.out_dir / "fpga-flash.bin"
    out = out or (Path(a.positional[1]) if len(a.positional) > 1 else private / "flash.bin")
    sys.path.insert(0, str(BYOF))
    stream = sys.stdout if a.json else sys.stderr
    try:
        info = build(dat, out, fpga)
    except NotIc705 as e:
        print(json.dumps({"ok": False, "error": str(e)}) if a.json else f"error: {e}", file=stream)
        return 2
    except (OSError, SystemExit, ValueError) as e:
        print(json.dumps({"ok": False, "error": str(e)}) if a.json else f"error: {e}", file=stream)
        return 2 if isinstance(e, (SystemExit, ValueError)) else 1
    if a.out_dir:
        (a.out_dir / "info.json").write_text(json.dumps(info, indent=2) + "\n")
    if a.json:
        print(json.dumps(info))
    else:
        print(f"{info['model']} firmware {info['version']} {info['region']} ({info['build']})"
              f" -> {out}" + (f" (FPGA flash {fpga})" if fpga else ""))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
