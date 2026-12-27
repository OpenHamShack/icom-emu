#!/usr/bin/env python3
"""Replace the IC-7300's start-up logo with your own image, as a firmware update file.

    emu/.venv/bin/python3 machines/ic7300/patches/make_logo_patch.py --image logo.png [--keep-ring]
    emu/.venv/bin/python3 machines/ic7300/patches/make_logo_patch.py --text GM4BRI --keep-ring

Reads the stock v1.42 container ($ICOM_FW_DIR/7300_142.dat, default private/ic7300/) and
writes a checksum-correct copy, private/ic7300/patched/7300_142-<name>.dat by default, that the
radio's own SET > SD Card > Firmware Update installs. docs/PATCH-LOGO-IC7300.md is the user's
guide; this docstring is the why.

Where the logo is (found 2026-11-22, the evidence is in the doc): not vector paths and not the
icon table, but three 8-bit alpha masks in the container's chunk3 -- the red ring, the "ICOM"
wordmark and "IC-7300" -- drawn by the splash renderer (0x2009060c) through draw_splash_mask
(0x200ae644) as OpenVG VG_A_8 images multiplied by a solid paint. The colour is the paint's, set
in code: red for the ring, white for the wordmark. So whatever you supply becomes a one-colour
mask (white unless the code is changed too), and its brightness is its opacity.

What the patch changes, and why this way:
  - The new mask goes in font2's slot slack: zero bytes between the end of font2 and chunk3,
    inside the flashed and MD5-covered blob, never read (fonts are opened with their size
    prefix, 0x20062cec). chunk3 itself is packed full (11244 of 11244 bytes), so a wordmark
    bigger than ICOM's 156x44 bytes cannot go in place; the slack holds 39 KB.
  - The wordmark's image header in the body (0x20328d4c) gets the new width, height and
    pointer. The stock ICOM pixels stay where they are, unreferenced, so nothing else moves.
  - The splash renderer places the wordmark with two `mov r0, #imm` instructions (x 163,
    y 99). They are rewritten so the new image is centred where ICOM was centred, whatever
    its size.
  - The ring: by default its 1188 mask bytes in chunk3 are zeroed, which draws nothing. With
    --keep-ring it is kept and moved with the wordmark, keeping its stock offset from the
    wordmark's top-left corner (13 px left, 35 px up), where it sits over ICOM's "I".
  - "IC-7300" below, the version, and the MY CALL line are untouched.
Every byte is checked against its stock value before it is changed, so this refuses any other
firmware version rather than patching the wrong place.

Rejected: redrawing in place (chunk3 is full); rewriting the code to draw an RGBA image (it
would change the shared draw routine for all three masks, much more code to get wrong on a
radio for a colour option nobody asked for); changing the MY CALL text (that already exists
as a menu setting and is not a logo).
"""

from __future__ import annotations

import argparse
import os
import struct
import sys
from dataclasses import dataclass, field
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
sys.path.insert(0, str(REPO / "tools"))
from icom_fw.container import (  # noqa: E402
    CHECKSUM_REGION_START, CHUNK2_OFFSET, CHUNK3_OFFSET, pack, parse)

FW_DIR = Path(os.environ.get("ICOM_FW_DIR", REPO / "private" / "ic7300"))
DEFAULT_FW = FW_DIR / "7300_142.dat"
DEFAULT_OUT_DIR = FW_DIR / "patched"
DEFAULT_FONT = Path("/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf")

BODY_BASE = 0x20005000
# The flashed blob starts at container offset 0x2c (the base loader's slot A layout), and the
# firmware reads slot A through the SPIBSC XIP window at 0x18000000. When slot B is active it
# adds 0x3f0000 to every pointer itself (0x200ae740), so one pointer serves both slots.
CONTAINER_TO_FLASH = -CHECKSUM_REGION_START
XIP_BASE = 0x18000000

SCREEN_W, SCREEN_H = 480, 272

# Image headers (6 words: ?, width, height, ?, data pointer - 4, ?), reached only through the
# 3-entry table at 0x20335228 that draw_splash_mask indexes.
RING_HEADER = 0x20328D34
WORDMARK_HEADER = 0x20328D4C
SUBTITLE_HEADER = 0x20328D64
STOCK = {
    RING_HEADER: (34, 33, 0x18250000),
    WORDMARK_HEADER: (154, 44, 0x182504A4),
    SUBTITLE_HEADER: (150, 21, 0x18251F74),
}

# `mov r0, #imm` in the splash renderer: each loads one coordinate of a draw position.
RING_X, RING_Y = 0x20090654, 0x2009065C
WORD_X, WORD_Y = 0x20090690, 0x20090698
STOCK_POS = {RING_X: 150, RING_Y: 64, WORD_X: 163, WORD_Y: 99}
SUBTITLE_POS = (165, 165)          # drawn from 0x200906c4, not changed
RING_OFFSET = (150 - 163, 64 - 99)  # ring relative to the wordmark's top-left

# Where ICOM sat: its centre is where a new wordmark is centred by default.
STOCK_CENTRE = (163 + 154 // 2, 99 + 44 // 2)
DEFAULT_HEIGHT = 44


def stride(width: int) -> int:
    """Bytes per row of a VG_A_8 mask as the firmware passes it to vgImageSubData."""
    return (width + 3) & ~3


def mask_bytes(mask: Image.Image) -> bytes:
    w, h = mask.size
    pad = bytes(stride(w) - w)
    raw = mask.tobytes()
    return b"".join(raw[y * w:(y + 1) * w] + pad for y in range(h))


def arm_mov_r0(value: int) -> bytes:
    """`mov r0, #value` (ARM, always): an 8-bit constant rotated right by an even amount."""
    for rot in range(16):
        imm = ((value << (2 * rot)) | (value >> (32 - 2 * rot))) & 0xFFFFFFFF if rot else value
        if imm < 256:
            return struct.pack("<I", 0xE3A00000 | (rot << 8) | imm)
    raise ValueError(f"{value} cannot be encoded as an ARM immediate")


def decode_mov_r0(word: bytes) -> int | None:
    v = struct.unpack("<I", word)[0]
    if v & 0xFFFFF000 != 0xE3A00000:
        return None
    rot, imm = (v >> 8) & 15, v & 255
    return ((imm >> (2 * rot)) | (imm << (32 - 2 * rot))) & 0xFFFFFFFF if rot else imm


def render_text(text: str, font: Path) -> Image.Image:
    """White text on transparent, large enough that scaling down to 44 px antialiases well."""
    f = ImageFont.truetype(str(font), 240)
    l, t, r, b = f.getbbox(text)
    img = Image.new("RGBA", (r - l + 20, b - t + 20), (0, 0, 0, 0))
    ImageDraw.Draw(img).text((10 - l, 10 - t), text, font=f, fill=(255, 255, 255, 255))
    return img


def to_mask(img: Image.Image, height: int, max_width: int, invert: bool) -> Image.Image:
    """Any image -> a cropped 8-bit mask, `height` pixels tall unless that is too wide.

    Opacity is brightness times alpha: white-on-transparent and white-on-black both work as
    they look. A dark logo on a light background needs --invert.
    """
    rgba = img.convert("RGBA")
    lum = rgba.convert("L")
    if invert:
        lum = lum.point(lambda v: 255 - v)
    alpha = rgba.getchannel("A")
    mask = Image.frombytes("L", lum.size, bytes(
        (m * a) // 255 for m, a in zip(lum.tobytes(), alpha.tobytes())))
    box = mask.point(lambda v: 255 if v > 8 else 0).getbbox()
    if not box:
        raise ValueError("the image is empty: nothing bright enough to show (try --invert?)")
    mask = mask.crop(box)
    w, h = mask.size
    new_h = height
    new_w = max(1, round(w * new_h / h))
    if new_w > max_width:
        new_w = max_width
        new_h = max(1, round(h * new_w / w))
    return mask.resize((new_w, new_h), Image.LANCZOS)


@dataclass
class Plan:
    mask: Image.Image
    pos: tuple[int, int]
    ring_pos: tuple[int, int] | None
    data_flash: int
    body_edits: dict[int, tuple[bytes, bytes]] = field(default_factory=dict)  # addr: (old, new)
    slot_edits: dict[int, bytes] = field(default_factory=dict)  # container offset: new bytes

    def body_bytes_changed(self) -> int:
        return sum(a != b for old, new in self.body_edits.values() for a, b in zip(old, new))

    def summary(self) -> str:
        w, h = self.mask.size
        lines = [f"wordmark {w}x{h} at ({self.pos[0]},{self.pos[1]}), "
                 f"ring {'at ' + str(self.ring_pos) if self.ring_pos else 'removed'}",
                 f"body edits ({self.body_bytes_changed()} bytes differ):"]
        for a, (old, new) in sorted(self.body_edits.items()):
            lines.append(f"  0x{a:08x}: {old.hex()} -> {new.hex()}")
        lines.append(f"flash edits ({sum(len(d) for d in self.slot_edits.values())} bytes):")
        for off, d in sorted(self.slot_edits.items()):
            f = off + CONTAINER_TO_FLASH
            what = "wordmark mask" if f == self.data_flash else "ring mask zeroed"
            lines.append(f"  flash 0x{f:06x}-0x{f + len(d):06x} (container 0x{off:06x}): {what}")
        return "\n".join(lines)


def plan_patch(container: bytes, mask: Image.Image, keep_ring: bool,
               pos: tuple[int, int] | None = None) -> tuple[Plan, bytes]:
    """Check the container is stock v1.42 where it matters, then work out every edit.

    Returns the plan and the new body. Raises ValueError, naming the first mismatch, on any
    container this was not written for.
    """
    fw = parse(container)
    body = bytearray(fw.body.decompressed)

    def at(addr: int, n: int) -> bytes:
        return bytes(body[addr - BODY_BASE: addr - BODY_BASE + n])

    def put(addr: int, new: bytes, plan: Plan) -> None:
        plan.body_edits[addr] = (at(addr, len(new)), new)
        body[addr - BODY_BASE: addr - BODY_BASE + len(new)] = new

    for hdr, (w, h, ptr) in STOCK.items():
        got = struct.unpack("<3I", at(hdr + 4, 8) + at(hdr + 16, 4))
        if got != (w, h, ptr):
            raise ValueError(f"image header 0x{hdr:08x} is {got}, expected {(w, h, ptr)}: "
                             "not stock IC-7300 v1.42")
    for addr, v in STOCK_POS.items():
        if decode_mov_r0(at(addr, 4)) != v:
            raise ValueError(f"0x{addr:08x} is not `mov r0, #{v}`: not stock IC-7300 v1.42")

    w, h = mask.size
    if pos is None:
        pos = (STOCK_CENTRE[0] - w // 2, STOCK_CENTRE[1] - h // 2)
    x, y = pos
    if x < 0 or y < 0 or x + w > SCREEN_W or y + h > SCREEN_H:
        raise ValueError(f"a {w}x{h} wordmark at ({x},{y}) does not fit the {SCREEN_W}x"
                         f"{SCREEN_H} screen; use a smaller --height or --max-width")

    # Room in font2's slot: from the end of the font (rounded up) to chunk3's size prefix.
    font2_len = struct.unpack_from("<I", container, CHUNK2_OFFSET)[0]
    slack_start = CHUNK2_OFFSET + 4 + font2_len
    if any(container[slack_start:CHUNK3_OFFSET]):
        raise ValueError("font2's slot slack is not all zero: not the layout this was written for")
    data_flash = (slack_start + CONTAINER_TO_FLASH + 0xFF) & ~0xFF
    data = mask_bytes(mask)
    room = CHUNK3_OFFSET + CONTAINER_TO_FLASH - data_flash
    if len(data) > room:
        raise ValueError(f"the wordmark needs {len(data)} bytes; there are {room} free. "
                         "Use a smaller --height or --max-width")

    plan = Plan(mask=mask, pos=pos, ring_pos=None, data_flash=data_flash)
    plan.slot_edits[data_flash - CONTAINER_TO_FLASH] = data
    put(WORDMARK_HEADER + 4, struct.pack("<2I", w, h), plan)
    put(WORDMARK_HEADER + 16, struct.pack("<I", XIP_BASE + data_flash - 4), plan)
    put(WORD_X, arm_mov_r0(x), plan)
    put(WORD_Y, arm_mov_r0(y), plan)

    if keep_ring:
        rx, ry = x + RING_OFFSET[0], y + RING_OFFSET[1]
        if rx < 0 or ry < 0:
            raise ValueError(f"the ring would sit at ({rx},{ry}), off screen; "
                             "move the wordmark or drop --keep-ring")
        plan.ring_pos = (rx, ry)
        put(RING_X, arm_mov_r0(rx), plan)
        put(RING_Y, arm_mov_r0(ry), plan)
    else:
        rw, rh, rptr = STOCK[RING_HEADER]
        ring_off = rptr + 4 - XIP_BASE - CONTAINER_TO_FLASH
        plan.slot_edits[ring_off] = bytes(stride(rw) * rh)
    # Unchanged words are no edit at all (e.g. a wordmark that lands where ICOM was).
    plan.body_edits = {a: (o, n) for a, (o, n) in plan.body_edits.items() if o != n}
    return plan, bytes(body)


def stock_masks(container: bytes) -> dict[int, Image.Image]:
    """The three stock masks, decoded from chunk3, keyed by header address."""
    out = {}
    for hdr, (w, h, ptr) in STOCK.items():
        off = ptr + 4 - XIP_BASE - CONTAINER_TO_FLASH
        raw = container[off: off + stride(w) * h]
        out[hdr] = Image.frombytes("L", (stride(w), h), raw).crop((0, 0, w, h))
    return out


def preview(container: bytes, plan: Plan) -> Image.Image:
    """What the fully faded-in splash should look like: a check before booting anything.

    Uses the ring and "IC-7300" masks from your own firmware, so keep the output out of git.
    """
    masks = stock_masks(container)
    img = Image.new("RGB", (SCREEN_W, SCREEN_H))
    if plan.ring_pos:
        img.paste((255, 0, 0), plan.ring_pos, masks[RING_HEADER])
    img.paste((255, 255, 255), plan.pos, plan.mask)
    img.paste((255, 255, 255), SUBTITLE_POS, masks[SUBTITLE_HEADER])
    return img


def build(container: bytes, mask: Image.Image, keep_ring: bool,
          pos: tuple[int, int] | None = None) -> tuple[Plan, bytes]:
    plan, body = plan_patch(container, mask, keep_ring, pos)
    out = pack(container, body, slot_edits=plan.slot_edits)
    # Re-read what was written: the body must decompress to exactly what was planned.
    if parse(out).body.decompressed != body:
        raise RuntimeError("repacked body does not round-trip")
    return plan, out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--image", type=Path, help="the logo: any image Pillow reads")
    src.add_argument("--text", help="render this text as the logo instead (e.g. a callsign)")
    ap.add_argument("--font", type=Path, default=DEFAULT_FONT, help="TrueType font for --text")
    ap.add_argument("--save-image", type=Path, help="with --text, also save the rendered PNG")
    ap.add_argument("--keep-ring", action="store_true",
                    help="keep the red ring, at its stock place relative to the wordmark")
    ap.add_argument("--invert", action="store_true", help="dark logo on a light background")
    ap.add_argument("--height", type=int, default=DEFAULT_HEIGHT,
                    help=f"wordmark height in pixels (default {DEFAULT_HEIGHT}, as ICOM)")
    ap.add_argument("--max-width", type=int, default=440, help="shrink to fit this width")
    ap.add_argument("--pos", help="X,Y of the wordmark's top-left (default: centred on ICOM)")
    ap.add_argument("--fw", type=Path, default=DEFAULT_FW, help="stock 7300_142.dat")
    ap.add_argument("--out", type=Path, help="output .dat (default private/ic7300/patched/)")
    ap.add_argument("--preview", type=Path, help="also write a PNG of the expected splash")
    args = ap.parse_args(argv)

    if args.text:
        img = render_text(args.text, args.font)
        if args.save_image:
            img.save(args.save_image)
        name = args.text.lower()
    else:
        img = Image.open(args.image)
        name = args.image.stem.lower()
    mask = to_mask(img, args.height, args.max_width, args.invert)
    pos = tuple(int(v) for v in args.pos.split(",")) if args.pos else None
    container = args.fw.read_bytes()
    try:
        plan, out = build(container, mask, args.keep_ring, pos)
    except ValueError as e:
        print(f"refused: {e}", file=sys.stderr)
        return 1
    dest = args.out or DEFAULT_OUT_DIR / f"{args.fw.stem}-{name}.dat"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(out)
    print(plan.summary())
    print(f"wrote {dest}")
    if args.preview:
        preview(container, plan).save(args.preview)
        print(f"preview {args.preview}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
