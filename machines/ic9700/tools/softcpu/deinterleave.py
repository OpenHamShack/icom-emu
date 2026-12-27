#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Reassemble labelled width-1 memory blocks into packed 32-bit images."""

import argparse
import json
from pathlib import Path
import struct


def integer(value, name, minimum=0):
    # JSON booleans and floating-point values must not silently become indices.
    if type(value) is not int or value < minimum:
        raise ValueError(f"{name} must be an integer >= {minimum}")
    return value


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def validate_blocks(document, mapping=None):
    """Return dimensions and a complete (set, bit) -> logical bit array table."""
    if not isinstance(document, dict):
        raise ValueError("blocks.json must contain a JSON object")
    if integer(document.get("word_bits"), "word_bits", 1) != 32:
        raise ValueError("word_bits must be 32")
    sets = integer(document.get("sets"), "sets", 1)
    lanes = integer(document.get("blocks_per_set"), "blocks_per_set", 1)
    if lanes != 32:
        raise ValueError("blocks_per_set must be 32 (one block per word bit)")
    depth = integer(document.get("depth"), "depth", 1)
    blocks = document.get("blocks")
    if not isinstance(blocks, list) or len(blocks) != sets * lanes:
        actual = len(blocks) if isinstance(blocks, list) else "a non-list"
        raise ValueError(f"expected {sets * lanes} blocks, got {actual}")
    if mapping is not None:
        if not isinstance(mapping, list) or len(mapping) != len(blocks):
            raise ValueError(f"mapping must be a list of {len(blocks)} {{set, bit}} entries")

    table = {}
    for index, block in enumerate(blocks):
        if not isinstance(block, dict):
            raise ValueError(f"block {index} must be an object")
        label = block if mapping is None else mapping[index]
        if not isinstance(label, dict):
            raise ValueError(f"mapping entry {index} must be an object")
        set_index = integer(label.get("set"), f"block {index} set")
        bit = integer(label.get("bit"), f"block {index} bit")
        if set_index >= sets or bit >= lanes:
            raise ValueError(f"block {index}: (set, bit) ({set_index}, {bit}) out of range")
        key = (set_index, bit)
        if key in table:
            raise ValueError(f"duplicate (set, bit) {key} at block {index}")
        bits = block.get("bits")
        if not isinstance(bits, list) or len(bits) != depth:
            actual = len(bits) if isinstance(bits, list) else "a non-list"
            raise ValueError(f"block {index}: expected depth {depth}, got {actual}")
        for address, value in enumerate(bits):
            if type(value) is not int or value not in (0, 1):
                raise ValueError(f"block {index} address {address}: bit must be 0 or 1")
        table[key] = bits
    # Count, range and uniqueness checks together guarantee every lane is present.
    return sets, depth, table


def read_order(path, sets):
    if path is None:
        return list(range(sets))
    tokens = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        tokens.extend(line.split("#", 1)[0].split())
    try:
        order = [int(token, 0) for token in tokens]
    except ValueError as exc:
        raise ValueError("order must contain integer set indices") from exc
    if sorted(order) != list(range(sets)):
        raise ValueError(f"order must list each set 0..{sets - 1} exactly once")
    return order


def assemble(sets, depth, table, endian):
    packer = struct.Struct("<I" if endian == "little" else ">I")
    images = []
    for set_index in range(sets):
        words = [0] * depth
        for bit in range(32):
            for address, value in enumerate(table[set_index, bit]):
                words[address] |= value << bit
        image = bytearray(depth * packer.size)
        for address, word in enumerate(words):
            packer.pack_into(image, address * packer.size, word)
        images.append(image)
    return images


def write_images(outdir, images, order, endian, base, depth):
    size = depth * 4
    offsets = {set_index: position * size for position, set_index in enumerate(order)}
    sidecar = {
        "format_version": 1,
        "word_bits": 32,
        "blocks_per_set": 32,
        "depth": depth,
        "endian": endian,
        "base": base,
        "order": order,
        "combined": {
            "file": "combined.bin",
            "size_bytes": len(images) * size,
            "load_address": base,
            "load_end_exclusive": base + len(images) * size,
        },
        "sets": [
            {
                "set": set_index,
                "file": f"set{set_index}.bin",
                "size_bytes": size,
                "combined_offset": offsets[set_index],
                "combined_end_exclusive": offsets[set_index] + size,
                "load_address": base + offsets[set_index],
                "load_end_exclusive": base + offsets[set_index] + size,
            }
            for set_index in range(len(images))
        ],
    }
    outdir.mkdir(parents=True, exist_ok=True)
    for set_index, image in enumerate(images):
        (outdir / f"set{set_index}.bin").write_bytes(image)
    with (outdir / "combined.bin").open("wb") as output:
        for set_index in order:
            output.write(images[set_index])
    (outdir / "softcpu.map.json").write_text(
        json.dumps(sidecar, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )


def load_address(value):
    try:
        address = int(value, 0)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("base must be an integer (e.g. 0x1000)") from exc
    if address < 0:
        raise argparse.ArgumentTypeError("base must be non-negative")
    return address


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("blocks", type=Path, help="neutral blocks.json input")
    parser.add_argument("-o", "--output", required=True, type=Path, help="output directory")
    parser.add_argument("--mapping", type=Path, help="per-input-block JSON list of {set, bit}")
    parser.add_argument("--order", type=Path, help="set indices in concatenation order (default: ascending)")
    parser.add_argument("--endian", choices=("little", "big"), default="little")
    parser.add_argument("--base", type=load_address, default=0, help="map load address (default: 0)")
    args = parser.parse_args(argv)
    try:
        mapping = read_json(args.mapping) if args.mapping is not None else None
        if args.mapping is not None and mapping is None:
            raise ValueError("mapping must be a JSON list, not null")
        sets, depth, table = validate_blocks(read_json(args.blocks), mapping)
        order = read_order(args.order, sets)
        # Validate all inputs before creating files, so bad labels cannot leave images.
        images = assemble(sets, depth, table, args.endian)
        write_images(args.output, images, order, args.endian, args.base, depth)
    except (OSError, UnicodeError, ValueError) as exc:
        parser.error(str(exc))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
