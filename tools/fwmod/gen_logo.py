"""The boot-logo recipe: any image in place of the "ICOM" wordmark on the power-on splash.

The pipeline of machines/ic7300/patches/make_logo_patch.py (GM4BRI, docs/PATCH-LOGO-IC7300.md)
as a recipe generator: the new mask goes into font2's slot slack, the wordmark's image header
gets its size and an XIP pointer to it, and the splash renderer's two `mov r0, #imm` place
it; the red ring either moves with it or has its mask zeroed.

What changed from make_logo_patch.py, and why: its image step (Pillow's convert("L") and
LANCZOS resize) cannot be reproduced byte for byte outside Pillow, and the Rust port has to
match this implementation exactly. So the image becomes a mask by integer arithmetic only
(`mask_from_rgba`, FWMOD-SPEC.md "Logo mask"): ITU-R 601 luma with fixed rounding, opacity
= luma x alpha, a crop to what is visible, and an exact box-filter resize computed in whole
numbers. Decoding the file (PNG etc.) is the front end's job; its RGBA8 pixels are standard.
The output differs a little from make_logo_patch.py's at the anti-aliased edges; the
placement, the addresses and the checks are the same.
"""

from __future__ import annotations

import struct

from .engine import RecipeError, h, md5
from .tables import require_feature

def stride(width: int) -> int:
    return (width + 3) & ~3


def arm_mov_r0(value: int) -> bytes:
    """`mov r0, #value`: an 8-bit constant rotated right by an even amount (ARM A32)."""
    for rot in range(16):
        imm = ((value << (2 * rot)) | (value >> (32 - 2 * rot))) & 0xFFFFFFFF if rot else value
        if imm < 256:
            return struct.pack("<I", 0xE3A00000 | (rot << 8) | imm)
    raise RecipeError(f"{value} cannot be encoded as an ARM immediate")


def opacity(rgba: bytes, invert: bool = False) -> list[int]:
    """Per pixel: luma = (299 R + 587 G + 114 B + 500) // 1000, inverted if asked, then
    (luma x A + 127) // 255. White on transparent and white on black both show as drawn."""
    out = []
    for i in range(0, len(rgba), 4):
        r, g, b, a = rgba[i:i + 4]
        y = (299 * r + 587 * g + 114 * b + 500) // 1000
        if invert:
            y = 255 - y
        out.append((y * a + 127) // 255)
    return out


def box_resize(src: list[int], sw: int, sh: int, dw: int, dh: int) -> bytes:
    """Exact area-average resize in integers, any ratio up or down.

    In x, source pixel s covers [s*dw, (s+1)*dw) and output pixel d covers [d*sw, (d+1)*sw)
    on a common integer axis; the weight is their overlap. Likewise in y with dh/sh. Every
    output pixel's weights sum to sw*sh, so it is
        (sum of src * wx * wy + (sw*sh) // 2) // (sw*sh).
    Done as a horizontal then a vertical pass over unrounded integer sums, which is the same
    sum, so only the final division rounds."""
    def weights(n_src: int, n_dst: int) -> list[list[tuple[int, int]]]:
        out = []
        for d in range(n_dst):
            lo, hi = d * n_src, (d + 1) * n_src
            row = []
            for s in range(lo // n_dst, min(n_src, (hi + n_dst - 1) // n_dst)):
                w = min((s + 1) * n_dst, hi) - max(s * n_dst, lo)
                if w > 0:
                    row.append((s, w))
            out.append(row)
        return out

    wx, wy = weights(sw, dw), weights(sh, dh)
    rows = []
    for y in range(sh):
        line = src[y * sw:(y + 1) * sw]
        rows.append([sum(line[s] * w for s, w in wx[x]) for x in range(dw)])
    total = sw * sh
    out = bytearray()
    for y in range(dh):
        acc = [0] * dw
        for s, w in wy[y]:
            r = rows[s]
            for x in range(dw):
                acc[x] += r[x] * w
        out += bytes((v + total // 2) // total for v in acc)
    return bytes(out)


def mask_from_rgba(width: int, height: int, rgba: bytes, target_h: int = 44,
                   max_w: int = 440, invert: bool = False) -> tuple[int, int, bytes]:
    """RGBA8 pixels -> (w, h, mask rows of w bytes): cropped, scaled to target_h tall unless
    that makes it wider than max_w. Refuses an image with nothing visible."""
    if type(target_h) is not int or type(max_w) is not int or target_h < 1 or max_w < 1:
        raise RecipeError('image target dimensions must be positive integers', 'E_PARAMETER')
    if type(width) is not int or type(height) is not int or len(rgba) != 4 * width * height or width < 1 or height < 1:
        raise RecipeError("image: pixel data does not match its size")
    op = opacity(rgba, invert)
    xs = [x for y in range(height) for x in range(width) if op[y * width + x] > 8]
    if not xs:
        raise RecipeError("the image is empty: nothing bright enough to show "
                          "(a dark logo on a light background needs invert)")
    ys = [y for y in range(height) if any(v > 8 for v in op[y * width:(y + 1) * width])]
    x0, x1, y0, y1 = min(xs), max(xs) + 1, ys[0], ys[-1] + 1
    cw, ch = x1 - x0, y1 - y0
    crop = [op[y * width + x] for y in range(y0, y1) for x in range(x0, x1)]
    dh = target_h
    dw = max(1, (2 * cw * dh + ch) // (2 * ch))
    if dw > max_w:
        dw = max_w
        dh = max(1, (2 * ch * dw + cw) // (2 * cw))
    return dw, dh, box_resize(crop, cw, ch, dw, dh)


def mask_bytes(w: int, h: int, rows: bytes) -> bytes:
    """Rows padded to the firmware's stride, (w + 3) & ~3, with zeros."""
    pad = bytes(stride(w) - w)
    return b"".join(rows[y * w:(y + 1) * w] + pad for y in range(h))


def logo_recipe(container: bytes, body: bytes, identity: dict, regions: dict,
                w: int, h_: int, rows: bytes, keep_ring: bool = True,
                pos: tuple[int, int] | None = None, name: str = "logo") -> dict:
    """The recipe for a mask already made by mask_from_rgba. `regions` is the profile's."""
    table = require_feature(identity, 'logo')
    base = int(table['body_base'],16)
    bias = int(table['container_bias'],16)
    ring_hdr, word_hdr = table['headers']
    ring_header, wordmark_header = int(ring_hdr['addr'],16), int(word_hdr['addr'],16)
    positions = {k:int(v,16) for k,v in table['positions'].items()}
    screen_w, screen_h = table['screen']
    subtitle_top = table['subtitle_top']
    xip_base = int(table['pointer_base'],16)
    pointer_bias = table['pointer_bias']
    align = table['placement_alignment']
    row_align = table['stride_alignment']
    if type(w) is not int or type(h_) is not int or w < 1 or h_ < 1 or len(rows) != w*h_:
        raise RecipeError('mask dimensions do not match rows', 'E_PARAMETER')

    def word(a: int) -> int:
        return struct.unpack_from("<I", body, a - base)[0]

    for header in table['headers']:
        hdr = int(header['addr'],16)
        sw, sh, ptr = header['width'], header['height'], int(header['pointer'],16)
        if (word(hdr + 4), word(hdr + 8), word(hdr + 16)) != (sw, sh, ptr):
            raise RecipeError(f"image header {hdr:#x} is not stock: not this firmware")
    if pos is None:
        pos = (table['centre'][0] - w // 2, table['centre'][1] - h_ // 2)
    if not isinstance(pos, (tuple, list)) or len(pos) != 2 or any(type(v) is not int for v in pos):
        raise RecipeError('logo position must be two integer pixel coordinates', 'E_PARAMETER')
    x, y = pos
    if x < 0 or y < 0 or x + w > screen_w or y + h_ > subtitle_top:
        raise RecipeError(f"a {w}x{h_} logo at ({x},{y}) does not fit above \"IC-7300\" "
                          f"(x 0-{screen_w}, y 0-{subtitle_top}); make it smaller")
    slack = regions[table['region']]
    at = (slack.start + align - 1) & ~(align - 1)
    row_stride = (w+row_align-1) & ~(row_align-1)
    data = b''.join(rows[y*w:(y+1)*w]+bytes(row_stride-w) for y in range(h_))
    if at + len(data) > slack.end:
        raise RecipeError(f"the logo needs {len(data)} bytes; font2's slack has "
                          f"{slack.end - at} from {at:#x}. Make it smaller")

    def rb(addr: int, new: bytes, note: str) -> dict:
        old = body[addr - base: addr - base + len(new)]
        return {"op": "replace_bytes", "space": "body", "addr": h(addr),
                "expect": bytes(old).hex(), "new": new.hex(), "note": note}

    ops = [{"op": "write_into_padding", "region": table["region"], "at": h(at),
            "bytes": data.hex(), "note": f"the {w}x{h_} mask, stride {stride(w)}"},
           rb(wordmark_header + 4, struct.pack("<2I", w, h_), "wordmark header: width, height"),
           {"op": "set_pointer", "addr": h(wordmark_header + 16), "expect": word_hdr["pointer"],
            "value": h(xip_base + at - pointer_bias),
            "note": "wordmark header: XIP pointer (data at pointer + 4)"}]
    ops += [rb(a, arm_mov_r0(v), n) for a, v, n in
            ((positions["word_x"], x, "splash renderer: wordmark x"), (positions["word_y"], y, "wordmark y"))]
    ring = None
    if keep_ring:
        rx, ry = x + table['ring_offset'][0], y + table['ring_offset'][1]
        if rx < 0 or ry < 0:
            raise RecipeError(f"the ring would sit at ({rx},{ry}), off screen; drop keep_ring "
                              "or move the logo")
        ring = (rx, ry)
        ops += [rb(positions["ring_x"], arm_mov_r0(rx), "ring x"), rb(positions["ring_y"], arm_mov_r0(ry), "ring y")]
    else:
        rw, rh, rptr = ring_hdr['width'], ring_hdr['height'], int(ring_hdr['pointer'],16)
        flash = rptr + pointer_bias - xip_base
        n = stride(rw) * rh
        off = flash + bias
        ops.append({"op": "replace_chunk_region", "space": "flash", "addr": h(flash),
                    "len": n, "expect_md5": md5(container[off:off + n]), "fill": 0,
                    "note": "the red ring's mask, zeroed: it draws nothing"})
    # An instruction that already holds the wanted value is no change at all.
    ops = [o for o in ops if o["op"] != "replace_bytes" or o["expect"] != o["new"]]
    return {
        "fwmod": 1,
        "id": f"logo-{name}",
        "title": "Boot logo",
        "summary": f"A {w}x{h_} logo in place of the ICOM wordmark at ({x},{y}); the red ring "
                   f"{'moves with it to ' + str(ring) if ring else 'is removed'}. Shown white: "
                   "the splash paints every mask one colour.",
        "group": "logo",
        "restricted": False,
        "default": "off",
        "warnings": [],
        "firmware": [identity],
        "generator": {"name": "logo", "version": 1,
                      "params": {"width": w, "height": h_, "x": x, "y": y,
                                 "keep_ring": keep_ring, "mask_md5": md5(rows)}},
        "ops": ops,
    }
