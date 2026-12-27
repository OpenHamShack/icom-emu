#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Generate synthetic M10K ROM contents; no external data or dependencies."""

import argparse
import json
from pathlib import Path


DEPTHS = {40: 256, 20: 512, 10: 1024, 5: 2048, 2: 4096, 1: 8192}
MASK32 = (1 << 32) - 1


def splitmix32(seed):
    """Yield unsigned 32-bit values with explicit wraparound at every multiply."""
    state = seed & MASK32
    while True:
        # SplitMix32: Weyl increment 0x9e3779b9, mixers 0x21f0aaad/0x735a2d97,
        # with xor shifts 16, 15, 15. Keep this independent of Python's random.
        state = (state + 0x9E3779B9) & MASK32
        value = ((state ^ (state >> 16)) * 0x21F0AAAD) & MASK32
        value = ((value ^ (value >> 15)) * 0x735A2D97) & MASK32
        yield value ^ (value >> 15)


def make_truth(width):
    """Two PRNG draws per word, low draw first, including widths below 32."""
    if type(width) is not int or width not in DEPTHS:
        raise ValueError(f"unsupported width: {width!r}")
    stream = splitmix32(width)
    mask = (1 << width) - 1
    words = [(next(stream) | (next(stream) << 32)) & mask
             for _ in range(DEPTHS[width])]
    return {"width": width, "depth": DEPTHS[width], "words": words}


def write_init(width, out_dir):
    truth = make_truth(width)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    # These are readmemh words, not Intel HEX records. Leading zeroes make the
    # non-nibble widths explicit; high padding bits are always zero.
    digits = (width + 3) // 4
    hex_path = out_dir / f"init_w{width}.hex"
    truth_path = out_dir / f"truth_w{width}.json"
    hex_path.write_text("".join(f"{word:0{digits}x}\n" for word in truth["words"]),
                        encoding="ascii")
    truth_path.write_text(json.dumps(truth, indent=2) + "\n", encoding="ascii")
    return hex_path, truth_path


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--width", type=int, choices=DEPTHS,
                        help="omit to generate all six widths")
    parser.add_argument("--out-dir", type=Path, default=Path("."))
    args = parser.parse_args(argv)
    for width in (DEPTHS if args.width is None else [args.width]):
        hex_path, truth_path = write_init(width, args.out_dir)
        print(f"W={width}: {hex_path}, {truth_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
