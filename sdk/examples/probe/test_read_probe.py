#!/usr/bin/env python3
"""Host test for read_probe.py's frame and line parsing: no emulator needed.

    python3 sdk/examples/probe/test_read_probe.py

Feeds the reader the byte stream a radio would produce (probe frames mixed with ordinary
CI-V traffic, split at awkward places, with a frame lost) and checks the lines that come out.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import read_probe as rp  # noqa: E402


def frames(text: str, seq0: int, chunk: int = 88) -> list[bytes]:
    """Frame one line the way civ_out.c does."""
    out, seq, off = [], seq0, 0
    while True:
        part = text[off:off + chunk]
        off += len(part)
        kind = b"C" if off < len(text) else b"L"
        out.append(b"\xfe\xfe\xf0\x94\x7f" + kind + bytes([0x30 + seq % 64]) + part.encode() + b"\xfd")
        seq += 1
        if off >= len(text):
            return out


def check(cond: bool, what: str) -> None:
    print(("PASS " if cond else "FAIL ") + what)
    if not cond:
        sys.exit(1)


def main() -> int:
    short = "P 1 5000 start version=1.0 abi=4"
    long_ = "P 2 5001 mem " + " ".join(f"k{i}=v{i}" for i in range(40))
    third = "P 3 5002 heap free_bytes=1234"
    f1, f2, f3 = frames(short, 0), frames(long_, 1), frames(third, 1 + len(frames(long_, 1)))
    check(len(f2) > 2, f"a long line spans {len(f2)} frames")
    other = b"\xfe\xfe\xe0\x94\x03\x00\x00\x07\x14\x00\xfd"     # the radio answering a program
    stream = f1[0] + other + b"".join(f2) + other + f3[0]

    r = rp.FrameReader()
    got = []
    for i in range(0, len(stream), 7):                          # arrives in odd-sized pieces
        got += r.feed(stream[i:i + 7])
    check(got == [short, long_, third], "lines come back whole, in order")
    check(r.other_frames == 2 and r.lost_frames == 0, "ordinary CI-V frames are skipped")

    r = rp.FrameReader()
    got = r.feed(f1[0] + b"".join(f2[:1] + f2[2:]) + f3[0])     # the long line loses a frame
    check(got == [short, third], f"a line missing a frame is dropped, the next survives: {got}")
    check(r.lost_frames == 1, "and the lost frame is counted")

    ln = rp.parse_line(long_)
    check(ln and ln.tag == "mem" and ln.fields["k39"] == "v39" and ln.n == 2, "fields parse")
    why = rp.parse_line("P 4 5003 audio.why the RX-audio tap: rate and level")
    check(why and why.tag == "audio" and why.why.startswith("the RX-audio"), "why lines parse")
    check(rp.parse_line("garbage") is None, "non-probe text is not a line")
    print("ALL PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
