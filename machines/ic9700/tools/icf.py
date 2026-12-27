#!/usr/bin/env python3
"""Codec for IC-9700 MapRev 6 and 7 SD-card Save Setting files (stdlib only).

    python3 machines/ic9700/tools/icf.py decode saved.icf scratch/image.bin
    python3 machines/ic9700/tools/icf.py encode scratch/image.bin scratch/saved.icf

The image is exactly logical EEPROM 0x00000-0x391ff, including the appended
clone marker as stored in the file. Calibration, destination, signature and
MAC are outside this range. No EEPROM mapping, migration or marker insertion
is performed. Older Save Form revisions are not supported.

decode() returns only the image; text metadata is not part of that image.
encode() defaults to an empty comment and EtcData=00000000, as in the local
emulator sample. Override these explicitly for files with other metadata.
Output uses uppercase hex and CRLF, including the final line ending.
See notes/eeprom-backup.md and notes/firmware/11-storage-update.md, section 9.
"""
from __future__ import annotations

import argparse
import hashlib
import re
from pathlib import Path

IMAGE_SIZE = 0x39200
RECORD_SIZE = 32
MD5_SEED = bytes.fromhex("339911333913")
HEADER = b"39130001"


def _unhex(text: bytes, size: int, field: str) -> bytes:
    if re.fullmatch(rb"[0-9A-Fa-f]{%d}" % (size * 2), text) is None:
        raise ValueError(f"{field}: expected {size * 2} hex characters")
    return bytes.fromhex(text.decode("ascii"))


def decode(data: bytes) -> bytes:
    """Validate a current-layout .icf and return its 233,984-byte image.

    Raises ValueError for malformed headers, noncontiguous/invalid records,
    incomplete coverage or a bad #CD. The MD5 covers the six-byte seed and
    full binary records (BE32 address, length byte, 32 payload bytes).
    Comment and EtcData are checked syntactically, not interpreted.
    """
    lines = data.split(b"\r\n")
    if len(lines) != IMAGE_SIZE // RECORD_SIZE + 6 or lines[-1] != b"":
        raise ValueError("expected CRLF lines, 7312 records and a final #CD line")
    if lines[0] != HEADER:
        raise ValueError("expected IC-9700 model/format header 39130001")
    if not lines[1].startswith(b"#Comment=") or any(
        c < 32 or c > 126 for c in lines[1][9:]
    ):
        raise ValueError("expected a printable ASCII #Comment field")
    if lines[2] not in (b"#MapRev=6", b"#MapRev=7"):
        raise ValueError("only #MapRev 6 or 7 is supported")
    if not lines[3].startswith(b"#EtcData="):
        raise ValueError("missing #EtcData field")
    _unhex(lines[3][9:], 4, "#EtcData")
    if not lines[-2].startswith(b"#CD="):
        raise ValueError("missing #CD field")
    expected = _unhex(lines[-2][4:], 16, "#CD")

    digest = hashlib.md5(MD5_SEED)
    image = bytearray()
    for index, line in enumerate(lines[4:-2]):
        record = _unhex(line, 37, f"record {index}")
        address = int.from_bytes(record[:4], "big")
        if address != index * RECORD_SIZE:
            raise ValueError(f"record {index}: expected offset 0x{index * RECORD_SIZE:05x}")
        if record[4] != RECORD_SIZE:
            raise ValueError(f"record {index}: expected length byte 0x20")
        digest.update(record)
        image.extend(record[5:])
    if digest.digest() != expected:
        raise ValueError("#CD MD5 mismatch")
    return bytes(image)


def encode(image: bytes, *, comment: str = "", etc_data: int = 0, map_rev: int = 7) -> bytes:
    """Encode an exact-size image, recomputing #CD over all full records.

    etc_data is the complete 32-bit header value, including any parity bits;
    this codec does not derive option bits or validate their radio semantics.
    """
    if len(image) != IMAGE_SIZE:
        raise ValueError(f"expected {IMAGE_SIZE} image bytes, got {len(image)}")
    if any(ord(c) < 32 or ord(c) > 126 for c in comment):
        raise ValueError("comment must be printable ASCII on one line")
    if not 0 <= etc_data <= 0xFFFFFFFF:
        raise ValueError("EtcData must be an unsigned 32-bit value")
    if map_rev not in (6, 7):
        raise ValueError("map_rev must be 6 or 7")
    lines = [HEADER, b"#Comment=" + comment.encode("ascii"),
             f"#MapRev={map_rev}".encode("ascii"),
             f"#EtcData={etc_data:08X}".encode("ascii")]
    digest = hashlib.md5(MD5_SEED)
    for address in range(0, IMAGE_SIZE, RECORD_SIZE):
        record = (address.to_bytes(4, "big") + bytes([RECORD_SIZE])
                  + image[address:address + RECORD_SIZE])
        digest.update(record)
        lines.append(record.hex().upper().encode("ascii"))
    lines.append(b"#CD=" + digest.hexdigest().upper().encode("ascii"))
    return b"\r\n".join(lines) + b"\r\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    decoder = commands.add_parser("decode", help="validate .icf and extract the image")
    decoder.add_argument("input", type=Path)
    decoder.add_argument("output", type=Path)
    encoder = commands.add_parser("encode", help="encode a 0x39200-byte image")
    encoder.add_argument("input", type=Path)
    encoder.add_argument("output", type=Path)
    encoder.add_argument("--comment", default="", help="header comment (default: empty)")
    encoder.add_argument("--etc-data", type=lambda s: int(s, 16), default=0,
                         help="complete EtcData hex value (default: 00000000)")
    args = parser.parse_args()
    try:
        data = args.input.read_bytes()
        result = (decode(data) if args.command == "decode" else
                  encode(data, comment=args.comment, etc_data=args.etc_data))
        args.output.write_bytes(result)
    except (OSError, ValueError) as exc:
        parser.exit(2, f"{parser.prog}: {exc}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
