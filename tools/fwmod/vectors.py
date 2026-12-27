"""The golden test vectors: fixed inputs whose outputs the Rust port must reproduce exactly.

    python3 tools/fwmod/vectors.py            # print every vector (about two minutes)

test_fwmod.py checks the same values; docs/FWMOD-SPEC.md lists them. Vectors G1-G3 need no
firmware. The rest start from your own stock 7300_142.dat (MD5
ea3684aab258ad2fe72318f71e0a1977), which is the same file for everyone, so its hashes are
the same everywhere; G7 also depends on sdk/loader (its loader_md5 is part of the vector).
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from fwmod import gen_labels, gen_logo, gen_region  # noqa: E402
from fwmod.engine import Build, load_recipe, md5, recipe_bytes  # noqa: E402
from icom_fw.lzss import compress, decompress  # noqa: E402

REPO = HERE.parents[1]
STOCK = Path(os.environ.get("ICOM_FW_DIR", REPO / "private" / "ic7300")) / "7300_142.dat"
LABELS = [("Format", "Format Card"), ("Unmount", "Eject"),
          ("Screen Capture View", "Screenshot Viewer")]


def lzss_input() -> bytes:
    """G1's input: a counter with a slow drift, a repeated phrase, a zero run, a byte ramp."""
    return (bytes((i * 7 + (i >> 5)) & 0xFF for i in range(20000)) + b"ABCDEFGH" * 300 +
            bytes(5000) + bytes(range(256)) * 4)


def synthetic_rgba() -> tuple[int, int, bytes]:
    """G2's image: 64x32, a transparent 4-pixel frame around a grey ramp in x, with every
    fifth diagonal at half alpha."""
    w, h, px = 64, 32, bytearray()
    for y in range(h):
        for x in range(w):
            if x < 4 or y < 4 or x >= w - 4 or y >= h - 4:
                px += bytes(4)
            else:
                v = (x * 8) & 0xFF
                px += bytes((v, v, v, 128 if (x + y) % 5 == 0 else 255))
    return w, h, bytes(px)


def vectors(stock: bytes | None) -> dict[str, str]:
    v = {}
    data = lzss_input()
    c = compress(data)
    assert decompress(c, len(data)).data == data
    v["G1 lzss(synthetic) len/md5"] = f"{len(data)} -> {len(c)} {md5(c)}"
    w, h, rows = gen_logo.mask_from_rgba(*synthetic_rgba(), target_h=20, max_w=440)
    v["G2 mask(synthetic, 20 high)"] = f"{w}x{h} {md5(rows)}"
    w, h, rows = gen_logo.mask_from_rgba(*synthetic_rgba(), target_h=100, max_w=120)
    v["G3 mask(synthetic, 100 high, max 120 wide)"] = f"{w}x{h} {md5(rows)}"
    if stock is None:
        return v
    b0 = Build(stock, allow_restricted=True)
    body = bytes(b0.body)
    c = compress(body)
    v["G4 lzss(1.42 body)"] = f"{len(body)} -> {len(c)} {md5(c)}"
    ident, regions = b0.identity.as_json(), b0.profile.regions
    from fwmod.cli import _tables, image_rgba
    lw, lh, rgba = image_rgba(REPO / "machines/ic7300/patches/logo/gm4bri.png")
    mw, mh, mrows = gen_logo.mask_from_rgba(lw, lh, rgba)
    v["G5 mask(gm4bri.png)"] = f"{mw}x{mh} {md5(mrows)}"
    recs = {
        "region-eur": gen_region.region_recipe(body, ident, "eur"),
        "region-usa": gen_region.region_recipe(body, ident, "usa"),
        "gc-tx": gen_region.gc_tx_recipe(body, ident),
        "labels": gen_labels.labels_recipe(body, ident, regions, _tables(body, b0.profile),
                                           LABELS),
        "logo": gen_logo.logo_recipe(stock, body, ident, regions, mw, mh, mrows, True,
                                     name="gm4bri"),
        "logo-noring": gen_logo.logo_recipe(stock, body, ident, regions, mw, mh, mrows, False,
                                            name="gm4bri"),
    }
    for k, r in recs.items():
        v[f"G6 recipe {k}"] = md5(recipe_bytes(r))
    for name, ids in (("region-eur", ["region-eur"]), ("gc-tx", ["gc-tx"]),
                      ("labels", ["labels"]), ("logo", ["logo"]),
                      ("logo-noring", ["logo-noring"]),
                      ("usa+gc-tx+labels+logo", ["region-usa", "gc-tx", "labels", "logo"])):
        b = Build(stock, allow_restricted=True)
        for i in ids:
            b.apply(load_recipe(recipe_bytes(recs[i])))
        out, man = b.seal()
        v[f"G7 build {name}"] = f"{man['output']['container_md5']} body {man['output']['body_md5']}"
    return v


if __name__ == "__main__":
    for k, val in vectors(STOCK.read_bytes() if STOCK.exists() else None).items():
        print(f"{k:48s} {val}")
