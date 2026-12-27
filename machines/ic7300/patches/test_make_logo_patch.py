#!/usr/bin/env python3
"""Checks make_logo_patch.py by building patches and reading back what the radio would read.

    emu/.venv/bin/python3 machines/ic7300/patches/test_make_logo_patch.py

Needs your own stock 7300_142.dat ($ICOM_FW_DIR, default private/ic7300/); without it every
check is skipped, since the repo holds no Icom bytes to test against. Each check follows the
firmware's own pointers through the patched container -- table, header, XIP address, slot
offset -- rather than trusting the plan the tool printed, so a wrong pointer or stride fails
here and not on a radio. The emulator boot (docs/PATCH-LOGO-IC7300.md) is the end-to-end check.
"""

from __future__ import annotations

import hashlib
import struct
import sys
from pathlib import Path

from PIL import Image

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import make_logo_patch as mlp  # noqa: E402
from icom_fw.container import CHECKSUM_REGION_START, CHUNK1_OFFSET, parse  # noqa: E402

SPLASH_TABLE = 0x20335228


def body_u32(body: bytes, addr: int) -> int:
    return struct.unpack_from("<I", body, addr - mlp.BODY_BASE)[0]


def drawn_mask(container: bytes, entry: int) -> Image.Image:
    """The mask draw_splash_mask would upload for table entry `entry`, slot A."""
    body = parse(container).body.decompressed
    hdr = body_u32(body, SPLASH_TABLE + 4 * entry)
    w, h, ptr = (body_u32(body, hdr + 4), body_u32(body, hdr + 8), body_u32(body, hdr + 16))
    off = ptr + 4 - mlp.XIP_BASE + mlp.CHECKSUM_REGION_START
    raw = container[off: off + mlp.stride(w) * h]
    return Image.frombytes("L", (mlp.stride(w), h), raw).crop((0, 0, w, h))


def diff_ranges(a: bytes, b: bytes) -> list[tuple[int, int]]:
    out, i = [], 0
    while i < len(a):
        if a[i] != b[i]:
            j = i
            while j < len(a) and a[j] != b[j]:
                j += 1
            out.append((i, j))
            i = j
        i += 1
    return out


def test_wordmark_reaches_the_draw_call(stock: bytes) -> None:
    mask = mlp.to_mask(mlp.render_text("GM4BRI", mlp.DEFAULT_FONT), 44, 440, False)
    plan, out = mlp.build(stock, mask, keep_ring=True)
    assert drawn_mask(out, 1).tobytes() == mask.tobytes(), "wordmark pixels differ"
    assert drawn_mask(out, 0).tobytes() == drawn_mask(stock, 0).tobytes(), "ring changed"
    assert drawn_mask(out, 2).tobytes() == drawn_mask(stock, 2).tobytes(), "IC-7300 changed"
    body = parse(out).body.decompressed
    x = mlp.decode_mov_r0(body[mlp.WORD_X - mlp.BODY_BASE:][:4])
    y = mlp.decode_mov_r0(body[mlp.WORD_Y - mlp.BODY_BASE:][:4])
    w, h = mask.size
    assert abs(x + w / 2 - 240) <= 1 and abs(y + h / 2 - 121) <= 1, f"not centred: {x},{y}"
    rx = mlp.decode_mov_r0(body[mlp.RING_X - mlp.BODY_BASE:][:4])
    ry = mlp.decode_mov_r0(body[mlp.RING_Y - mlp.BODY_BASE:][:4])
    assert (rx - x, ry - y) == (-13, -35), "ring not kept at its offset from the wordmark"


def test_only_the_planned_bytes_change(stock: bytes) -> None:
    mask = mlp.to_mask(Image.open(HERE / "logo" / "gm4bri.png"), 44, 440, False)
    plan, out = mlp.build(stock, mask, keep_ring=False)
    body0, body1 = parse(stock).body.decompressed, parse(out).body.decompressed
    allowed = [(a - mlp.BODY_BASE, a - mlp.BODY_BASE + len(n)) for a, (_, n) in plan.body_edits.items()]
    for lo, hi in diff_ranges(body0, body1):
        assert any(a <= lo and hi <= b for a, b in allowed), f"unplanned body change at {lo:#x}"
    # Outside the body slot, only the slot edits and the MD5 may differ.
    size1 = struct.unpack_from("<I", stock, 0x10)[0]
    md5_at = CHECKSUM_REGION_START + size1
    allowed = [(o, o + len(d)) for o, d in plan.slot_edits.items()] + [(md5_at, md5_at + 16)]
    for lo, hi in diff_ranges(stock[CHUNK1_OFFSET:], out[CHUNK1_OFFSET:]):
        lo, hi = lo + CHUNK1_OFFSET, hi + CHUNK1_OFFSET
        assert any(a <= lo and hi <= b for a, b in allowed), f"unplanned change at {lo:#x}"
    assert out[:0x1002C] == stock[:0x1002C], "base loader region or header changed"
    assert out[md5_at:md5_at + 16] == hashlib.md5(out[CHECKSUM_REGION_START:md5_at]).digest()
    assert not any(drawn_mask(out, 0).tobytes()), "ring should draw nothing without --keep-ring"


def test_refuses_what_it_cannot_do_safely(stock: bytes) -> None:
    def refused(fn) -> bool:
        try:
            fn()
        except ValueError:
            return True
        return False

    huge = Image.new("L", (440, 120), 255)       # 52800 bytes: more than font2's slack
    assert refused(lambda: mlp.build(stock, huge, False)), "oversized mask accepted"
    small = Image.new("L", (40, 20), 255)
    assert refused(lambda: mlp.build(stock, small, False, pos=(460, 10))), "off-screen accepted"
    # Any other firmware (here: one header word altered) must be refused, not patched.
    other_body = bytearray(parse(stock).body.decompressed)
    struct.pack_into("<I", other_body, mlp.WORDMARK_HEADER + 4 - mlp.BODY_BASE, 155)
    from icom_fw.container import pack
    other = pack(stock, bytes(other_body))
    assert refused(lambda: mlp.build(other, small, False)), "non-stock firmware accepted"
    # pack() itself keeps raw edits out of the body slot and past the MD5'd blob.
    body = parse(stock).body.decompressed
    for off in (0x10030, CHECKSUM_REGION_START + struct.unpack_from("<I", stock, 0x10)[0]):
        assert refused(lambda: pack(stock, body, slot_edits={off: b"x"})), f"edit at {off:#x}"


def test_arm_immediates_round_trip() -> None:
    for v in (0, 99, 163, 255, 256, 260, 0x3FC, 0xFF000000):
        assert mlp.decode_mov_r0(mlp.arm_mov_r0(v)) == v, v
    try:
        mlp.arm_mov_r0(257)
    except ValueError:
        pass
    else:
        raise AssertionError("257 is not an ARM immediate but was encoded")


def main() -> int:
    tests = [(n, f) for n, f in globals().items() if n.startswith("test_")]
    fw = mlp.DEFAULT_FW
    stock = fw.read_bytes() if fw.exists() else None
    failed = 0
    for name, fn in tests:
        needs_fw = fn.__code__.co_argcount == 1
        if needs_fw and stock is None:
            print(f"SKIP {name} (no {fw})")
            continue
        try:
            fn(stock) if needs_fw else fn()
            print(f"PASS {name}")
        except AssertionError as e:
            failed += 1
            print(f"FAIL {name}: {e}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
