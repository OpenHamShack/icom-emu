#!/usr/bin/env python3
"""Unit tests for fwmod: every operation, every way a build must refuse, and the golden vectors.

    emu/.venv/bin/python3 tools/fwmod/test_fwmod.py [-k NAME]
    bash -c '"$PY" tools/fwmod/test_fwmod.py'

Tests that need firmware use your own private/ic7300/7300_142.dat (and versions/ for the
other releases) and are skipped without it; the repository holds no Icom bytes to test
against. Each test reads the result back the way the radio would (the packed container is
parsed again, pointers are followed) rather than trusting what the engine says it did. The
emulator tests are test_emu.py. About four minutes, most of it LZSS packing.
"""

from __future__ import annotations

import copy
import json
import os
import struct
import sys
from pathlib import Path
from unittest import SkipTest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from fwmod import engine, gen_labels, gen_logo, gen_region, vectors  # noqa: E402
from fwmod.engine import (Build, RecipeError, load_recipe, md5,  # noqa: E402
                          recipe_bytes, validate_recipe)
from fwmod.radios.ic7300.codec import BODY_BASE, BODY_SLOT
from icom_fw.container import CHECKSUM_REGION_START, parse  # noqa: E402
from icom_fw.lzss import compress, decompress  # noqa: E402

REPO = HERE.parents[1]
FW = Path(os.environ.get("ICOM_FW_DIR", REPO / "private" / "ic7300"))
STOCK = FW / "7300_142.dat"
MD5_142 = "ea3684aab258ad2fe72318f71e0a1977"

def refused(fn, *words: str) -> bool:
    """True if fn raises RecipeError whose message contains every word."""
    try:
        fn()
    except RecipeError as e:
        return all(w in str(e) for w in words) or print(f"     (message was: {e})")
    return False


def recipe(ops: list[dict], **kw) -> dict:
    j = {"fwmod": 1, "id": "t", "title": "t", "summary": "t", "restricted": False,
         "default": "off", "warnings": [],
         "firmware": [{"model": "IC-7300", "version": "1.42", "container_md5": MD5_142}],
         "ops": ops}
    j.update(kw)
    return j


def R(j: dict) -> engine.Recipe:
    return load_recipe(recipe_bytes(j), source=j["id"])


# --- no firmware needed ----------------------------------------------------------------------

def test_lzss_round_trip_and_golden() -> None:
    data = vectors.lzss_input()
    c = compress(data)
    assert decompress(c, len(data)).data == data, "decompress(compress(x)) != x"
    for edge in (b"", b"a", b"aaa", bytes(4097), bytes(range(256)) * 20, b"ab" * 5000):
        assert decompress(compress(edge), len(edge)).data == edge, f"round trip {edge[:8]!r}"


def test_box_resize() -> None:
    src = [v * 3 % 256 for v in range(12)]
    assert gen_logo.box_resize(src, 4, 3, 4, 3) == bytes(src), "same size must be identity"
    assert gen_logo.box_resize([200] * 30, 6, 5, 4, 3) == bytes([200] * 12), "flat stays flat"
    # 2:1 down is the mean of each 2x2 block, rounded half up
    assert gen_logo.box_resize([0, 255, 10, 20, 0, 255, 30, 40], 4, 2, 2, 1) == \
        bytes(((0 + 255 + 0 + 255 + 2) // 4, (10 + 20 + 30 + 40 + 2) // 4))
    # 1:2 up repeats each pixel
    assert gen_logo.box_resize([7, 9], 2, 1, 4, 2) == bytes([7, 7, 9, 9] * 2)


def test_mask_pipeline() -> None:
    w, h, rows = gen_logo.mask_from_rgba(*vectors.synthetic_rgba(), target_h=20, max_w=440)
    assert h == 20 and len(rows) == w * h, (w, h)
    assert w == (2 * 56 * 20 + 24) // (2 * 24), "crop to content (56x24), then scale"
    w2, h2, _ = gen_logo.mask_from_rgba(*vectors.synthetic_rgba(), target_h=100, max_w=120)
    assert (w2, h2) == (120, (2 * 24 * 120 + 56) // (2 * 56)), "width cap scales height"
    assert gen_logo.opacity(bytes([255, 255, 255, 255, 255, 255, 255, 0])) == [255, 0]
    assert gen_logo.opacity(bytes([0, 0, 0, 255]), invert=True) == [255]
    assert refused(lambda: gen_logo.mask_from_rgba(2, 2, bytes(16)), "empty")
    assert gen_logo.mask_bytes(3, 2, b"abcdef") == b"abc\0def\0", "stride pads rows to 4"


def test_recipe_validation() -> None:
    good = recipe([{"op": "replace_bytes", "space": "body", "addr": "0x20005000",
                    "expect": "00", "new": "01"}])
    validate_recipe(good)

    def bad(mut, *words):
        j = copy.deepcopy(good)
        mut(j)
        return refused(lambda: validate_recipe(j), *words)

    assert bad(lambda j: j.update(fwmod=2), "fwmod")
    assert bad(lambda j: j.pop("firmware"), "firmware")
    assert bad(lambda j: j.update(colour="red"), "unknown key")
    assert bad(lambda j: j.update(restricted=True, default="on"), "default off")
    assert bad(lambda j: j.update(restricted=True, warnings=[]), "warning")
    assert bad(lambda j: j["ops"][0].update(op="poke"), "unknown op")
    assert bad(lambda j: j["ops"][0].update(addr=0x20005000), "hex string")
    assert bad(lambda j: j["ops"][0].update(addr="0X20005000"), "hex string")
    assert bad(lambda j: j["ops"][0].update(new="0102"), "same length")
    assert bad(lambda j: j["ops"][0].update(new="AB"), "lowercase hex")
    assert bad(lambda j: j["ops"][0].update(expect="00" * 257, new="00" * 257), "limit is 256")
    assert bad(lambda j: j["ops"][0].update(shift=4), "unknown key")
    assert bad(lambda j: j["ops"].append({"op": "set_pointer", "addr": "0x20005002",
                                          "expect": "0x0", "value": "0x1"}), "aligned")
    assert bad(lambda j: j["ops"].append({"op": "replace_chunk_region", "space": "flash",
                                          "addr": "0x246428", "len": 4, "fill": 0}),
               "expect_md5 or expect_fill")


def test_region_codes_match_the_notes() -> None:
    """Each version's diodes give its region code through the 1.42 lookup table."""
    table = [0, 1, 2, 0, 3, 4, 5, 6, 0, 7, 0, 0, 0, 0, 0, 0]       # 0x20198a40
    for name, (_, _, code, _) in gen_region.REGIONS.items():
        d = gen_region.region_diodes(name)
        idx = 8 * (d >> 1 & 1) + 4 * (d >> 2 & 1) + 2 * (d >> 3 & 1) + (d >> 4 & 1)
        assert table[idx] == code, f"{name}: region code {table[idx]}, notes say {code}"
        assert d & 0xC1 == 0xC1, f"{name}: D401, D419 and D422 are fitted on every version"
    assert gen_region.region_diodes("eur") == 0x13EE9
    lo, hi = struct.unpack("<2I", gen_region.movw_movt_r0(0x13EE9))
    assert (lo & 0xFFF | (lo >> 16 & 0xF) << 12, hi & 0xFFF | (hi >> 16 & 0xF) << 12) == \
        (0x3EE9, 0x1), "movw/movt encode the low and high halves"


# --- with firmware ---------------------------------------------------------------------------

def test_identity_and_revert(stock: bytes) -> None:
    ident = engine.identify(stock)
    assert (ident.version, ident.container_md5) == ("1.42", MD5_142)
    assert engine.stock_copy(stock) == stock, "revert must return the stock file untouched"
    damaged = bytearray(stock)
    damaged[0x100000] ^= 1                       # inside the body slot, under the MD5
    assert refused(lambda: Build(bytes(damaged)), "no fwmod profile")
    # Same identity bytes but a broken seal (the profile is found, the seal check refuses).
    prof = engine.find_profile(MD5_142)
    assert refused(lambda: Build(bytes(damaged), prof), "different file")


def test_lzss_stock_body_round_trip(stock: bytes) -> None:
    body = parse(stock).body.decompressed
    c = compress(body)
    assert decompress(c, len(body)).data == body, "1.42 body does not round-trip"
    assert len(c) <= BODY_SLOT


def test_every_op_reads_back(stock: bytes) -> None:
    b = Build(stock)
    site = gen_region.find_remap(bytes(b.body))
    ring = 0x250004
    ring_md5 = md5(stock[ring + CHECKSUM_REGION_START:ring + CHECKSUM_REGION_START + 1188])
    j = recipe([
        {"op": "replace_bytes", "space": "body", "addr": engine.h(site),
         "expect": "0000a0e3", "new": "0300a0e3"},
        {"op": "write_into_padding", "region": "fwmod-ram", "at": "0x205f0010",
         "bytes": b"hello\0".hex()},
        {"op": "set_pointer", "addr": "0x2018ef0c", "expect": "0x20359a60",
         "value": "0x205f0010"},
        {"op": "replace_chunk_region", "space": "flash", "addr": engine.h(ring), "len": 1188,
         "expect_md5": ring_md5, "fill": 0},
        {"op": "write_into_padding", "region": "font2-slack", "at": "0x246500",
         "bytes": "ab" * 32},
    ])
    b.apply(R(j))
    out, man = b.seal()
    fw = parse(out)
    body = fw.body.decompressed
    rd = lambda a, n: body[a - BODY_BASE:a - BODY_BASE + n]  # noqa: E731
    assert rd(site, 4) == bytes.fromhex("0300a0e3")
    assert rd(0x205F0010, 6) == b"hello\0" and len(body) == 0x205F0016 - BODY_BASE
    assert struct.unpack("<I", rd(0x2018EF0C, 4))[0] == 0x205F0010
    assert not any(out[ring + 0x2C:ring + 0x2C + 1188]), "ring mask zeroed"
    assert out[0x246500 + 0x2C:0x246520 + 0x2C] == b"\xab" * 32
    assert man["output"]["container_md5"] == md5(out)
    assert len(man["changes"]) == 5 and man["recipes"][0]["id"] == "t"
    stock_body = parse(stock).body.decompressed
    same = [o for o in range(0, len(stock_body), 4096)
            if stock_body[o:o + 4096] != body[o:min(o + 4096, len(stock_body))]]
    assert len(same) == 2, f"only the two edited body pages change, got {len(same)}"


def test_fail_closed(stock: bytes) -> None:
    b = Build(stock)
    snap = bytes(b.body)
    site = engine.h(gen_region.find_remap(snap))
    good = {"op": "replace_bytes", "space": "body", "addr": site,
            "expect": "0000a0e3", "new": "0300a0e3"}
    wrong = dict(good, expect="0100a0e3")
    assert refused(lambda: b.apply(R(recipe([{"op": "write_into_padding",
                                              "region": "fwmod-ram", "at": "0x205f0000",
                                              "bytes": "11"}, wrong]))), "expected")
    assert bytes(b.body) == snap and not b.changes, "a refused recipe must leave nothing behind"
    other = recipe([good], firmware=[{"model": "IC-7300", "version": "1.41",
                                      "container_md5": "4baa582470d6e188a43319855cc82560"}])
    assert refused(lambda: b.apply(R(other)), "is for 1.41")
    rest = recipe([good], restricted=True, warnings=["illegal"])
    assert refused(lambda: b.apply(R(rest)), "restricted")
    b.apply(R(recipe([good])))
    assert refused(lambda: b.apply(R(recipe([dict(good, expect="0300a0e3", new="0400a0e3")],
                                            id="t2"))), "overlaps")
    g1 = recipe([{"op": "write_into_padding", "region": "fwmod-ram", "at": "0x205f0100",
                  "bytes": "01"}], id="g1", group="region")
    g2 = recipe([{"op": "write_into_padding", "region": "fwmod-ram", "at": "0x205f0200",
                  "bytes": "01"}], id="g2", group="region")
    b.apply(R(g1))
    assert refused(lambda: b.apply(R(g2)), "pick one")
    pad = lambda at, n, region="fwmod-ram": recipe(  # noqa: E731
        [{"op": "write_into_padding", "region": region, "at": at, "bytes": "01" * n}], id="p")
    assert refused(lambda: b.apply(R(pad("0x205ffff0", 32))), "do not fit")
    assert refused(lambda: b.apply(R(pad("0x205f0100", 1))), "already used")
    assert refused(lambda: b.apply(R(pad("0x205f0000", 1, "nowhere"))), "no region")
    assert refused(lambda: b.apply(R(recipe([{"op": "replace_chunk_region", "space": "flash",
                                              "addr": "0x250004", "len": 16,
                                              "expect_md5": "0" * 32, "fill": 0}]))), "MD5")
    assert refused(lambda: b.apply(R(recipe([{"op": "replace_bytes", "space": "flash",
                                              "addr": "0x10000", "expect": "00",
                                              "new": "01"}]))), "outside")
    assert refused(lambda: b.apply(R(recipe([{"op": "set_pointer", "addr": "0x2018ef0c",
                                              "expect": "0x20359a61", "value": "0x0"}]))),
                   "expected 0x20359a61")


def test_region_recipe_decodes(stock: bytes) -> None:
    body = parse(stock).body.decompressed
    fn, literal = gen_region.find_scan(body)
    assert (fn, literal) == (0x2003BB88, 0x2003C7F8)
    assert struct.unpack_from("<I", body, literal - BODY_BASE)[0] == 0x20390214
    for name in gen_region.REGIONS:
        j = gen_region.region_recipe(body, engine.identify(stock).as_json(), name)
        new = bytes.fromhex(j["ops"][0]["new"])
        ldr, movw, movt, st, bx = struct.unpack("<5I", new)
        assert fn + 8 + (ldr & 0xFFF) == literal, "the new head loads the same literal"
        v = (movw & 0xFFF | (movw >> 16 & 0xF) << 12) | (movt & 0xFFF | (movt >> 16 & 0xF) << 12) << 16
        assert v == gen_region.region_diodes(name), name
        assert (st, bx) == (0xE5810000, 0xE12FFF1E)
    assert gen_region.find_remap(body) == 0x2003BD60


def test_frequency_recipes_on_every_release(stock: bytes) -> None:
    """region and gc-tx are found and apply on all ten releases (not packed: that is the
    1.42 tests' job, and ten packs take minutes)."""
    for prof in __import__("fwmod.tables", fromlist=["profiles"]).profiles():
        if prof.identity.model != "IC-7300":
            continue
        name = f"7300_{prof.identity.version.replace('.', '')}.dat"
        paths = (FW / name, FW / 'versions' / name)
        dat = next((p for p in paths if p.exists()), None)
        if dat is None:
            print(f"SKIP release {prof.identity.version} (missing stock)")
            continue
        s = dat.read_bytes()
        b = Build(s, allow_restricted=True)
        ident = b.identity.as_json()
        b.apply(R(gen_region.region_recipe(bytes(b.body), ident, "usa")))
        b.apply(R(gen_region.gc_tx_recipe(bytes(b.body), ident)))


def test_labels(stock: bytes) -> None:
    b = Build(stock)
    body, ident = bytes(b.body), b.identity.as_json()
    t = {"catalog": 0x2018ED48, "screens": 0x2018FE24,
         "settings": gen_labels.settings_table(body)}
    mk = lambda ren, allow=False: gen_labels.labels_recipe(  # noqa: E731
        body, ident, b.profile.regions, t, ren, allow)
    j = mk([("Format", "Format Card"), ("Unmount", "Eject"), ("SD Card", "Card")])
    kinds = [(o["op"], o.get("note", "")[:12]) for o in j["ops"]]
    assert kinds[0][0] == "write_into_padding" and kinds[1][0] == "set_pointer", kinds
    b.apply(R(j))
    rd = lambda a: body_str(b.body, a)  # noqa: E731
    assert rd(struct.unpack_from("<I", b.body, 0x2018ED48 + 22 * 20 + 12 - BODY_BASE)[0]) \
        == b"Format Card"
    assert rd(0x20359A84) == b"Eject", "shorter text goes in place"
    sd = struct.unpack_from("<I", b.body, 0x2018FE24 + (0x2F - 0x13) * 24 + 12 - BODY_BASE)[0]
    assert rd(sd) == b"\x06Card", "the screen label keeps its icon byte"
    assert refused(lambda: mk([("Tuner", "Tuna")]), "transmit")
    mk([("Tuner", "ATU")], allow=True)
    assert refused(lambda: mk([("Format", "x" * 25)]), "longest")
    assert refused(lambda: mk([("Formatt", "x")]), "no menu item")
    assert refused(lambda: mk([("Format", "Fórmat")]), "ASCII")


def body_str(body, a: int) -> bytes:
    o = a - BODY_BASE
    return bytes(body[o:body.index(0, o)])


def test_ui_tables_on_every_release(stock: bytes) -> None:
    """Independent discovery, all four label fields and both ring modes, without
    repeating the conformance suite's expensive packing of every release."""
    from fwmod.radios.ic7300.discover_ui import discover
    from fwmod.tables import profiles
    renames = [('Format', 'Format Card'), ('Unmount', 'Eject'),
               ('SD Card', 'Storage Card'), ('SD CARD', 'STORAGE'),
               ('Beep Level', 'Beep Volume')]
    missing = []
    for profile in profiles():
        if profile.identity.model != "IC-7300":
            continue
        name = f"7300_{profile.identity.version.replace('.', '')}.dat"
        path = next((p for p in (FW/name, FW/'versions'/name) if p.exists()), None)
        if path is None:
            missing.append(profile.identity.version)
            continue
        data = path.read_bytes()
        found = discover(data)
        assert found['container_md5'] == profile.identity.container_md5
        assert found['tables'] == profile.features['labels']['tables']
        assert found['headers'] == profile.features['logo']['headers']
        assert found['positions'] == profile.features['logo']['positions']
        original = Build(data)
        body = bytes(original.body)
        b = copy.deepcopy(original)
        fields = gen_labels.fields(body, profile.features['labels'])
        b.apply(R(gen_labels.labels_recipe(body, profile.identity.as_json(),
                                           profile.regions, {}, renames)))
        seen = set()
        for table, index, field, pointer, icon, text in fields:
            for old, new in renames:
                if text == old.encode():
                    seen.add(table)
                    dest = struct.unpack('<I', b.read('body',field,4))[0]
                    assert b.read('body',dest,len(icon)+len(new)+1) == icon+new.encode()+b'\0'
                    if old == 'SD Card':
                        assert icon == b'\x06'
        assert seen == {'catalog','screen-title','screen-label','setting'}
        w, h, mask = gen_logo.mask_from_rgba(*vectors.synthetic_rgba(), target_h=20)
        for keep in (True, False):
            logo = copy.deepcopy(original)
            logo.apply(R(gen_logo.logo_recipe(data, body, profile.identity.as_json(),
                                              profile.regions, w, h, mask, keep)))
            header = int(profile.features['logo']['headers'][1]['addr'],16)
            assert logo.read('body',header+4,8) == struct.pack('<II',w,h)
            ptr = struct.unpack('<I',logo.read('body',header+16,4))[0]
            assert logo.read('flash',ptr+4-0x18000000,len(gen_logo.mask_bytes(w,h,mask))) == gen_logo.mask_bytes(w,h,mask)
            assert any(logo.read('flash',0x250004,1188)) == keep
    if missing:
        raise SkipTest(f"present releases checked; missing stock: {', '.join(missing)}")


def test_logo_follows_the_firmware_pointers(stock: bytes) -> None:
    b = Build(stock)
    body, ident = bytes(b.body), b.identity.as_json()
    w, h, rows = gen_logo.mask_from_rgba(*vectors.synthetic_rgba(), target_h=40)
    for keep in (True, False):
        bb = Build(stock)
        bb.apply(R(gen_logo.logo_recipe(stock, body, ident, bb.profile.regions, w, h, rows,
                                        keep)))
        out, _ = bb.seal()
        nb = parse(out).body.decompressed
        word = lambda a: struct.unpack_from("<I", nb, a - BODY_BASE)[0]  # noqa: E731
        hdr = word(0x20335228 + 4)            # the splash table's wordmark entry
        assert (word(hdr + 4), word(hdr + 8)) == (w, h)
        off = word(hdr + 16) + 4 - 0x18000000 + CHECKSUM_REGION_START
        s = gen_logo.stride(w)
        drawn = b"".join(out[off + y * s: off + y * s + w] for y in range(h))
        assert drawn == rows, "the pixels the firmware uploads are the mask"
        ring = out[0x250004 + 0x2C:0x250004 + 0x2C + 1188]
        assert any(ring) == keep, "ring kept or zeroed"
    assert refused(lambda: gen_logo.logo_recipe(stock, body, ident, b.profile.regions, 200, 100,
                                                bytes(200 * 100), False), "does not fit")


def test_loader_recipe_matches_build_py(stock: bytes) -> None:
    import shutil
    if not shutil.which("arm-none-eabi-gcc"):
        print("     (no arm-none-eabi-gcc: skipped)")
        return
    from fwmod import gen_loader
    from unittest.mock import patch
    for fw in ("1.40", "1.41", "1.42"):
        path = FW / f"7300_{fw.replace('.', '')}.dat"
        if not path.exists():
            path = FW / "versions" / path.name
        if not path.exists():
            raise SkipTest(f"loader release {fw}: missing stock")
        source = path.read_bytes()
        # An ambient release must never redirect a recipe for another stock identity.
        with patch.dict(os.environ, {"HB_FW": "1.40" if fw == "1.42" else "1.42"}):
            b = Build(source)
            ident = b.identity.as_json()
            want, profile = gen_loader.loader_body(path)
            b.apply(R(gen_loader.loader_recipe(source, path, ident, b.profile.regions)))
            assert bytes(b.body) == want, f"{fw}: recipe must exactly reproduce build.py"
            nb = Build(source)
            nb.apply(R(gen_loader.loader_recipe(source, path, ident, nb.profile.regions,
                                                sd_row=False)))
            assert struct.unpack_from("<I", nb.body, profile.addr("REGISTRY_SD_CARD") - BODY_BASE)[0] == 8
            nt = Build(source)
            nt.apply(R(gen_loader.loader_recipe(source, path, ident, nt.profile.regions,
                                                apps_tile=False)))
            stock_body = parse(source).body.decompressed
            o = profile.addr("MENU_DRAW_CALL_SITE") - BODY_BASE
            assert nt.body[o:o + 4] == stock_body[o:o + 4], f"{fw}: no APPS tile hook"
            # FUNCTION remains resident-app integration, independent of MENU's option.
            o = profile.addr("FUNCTION_DRAW_CALL_SITE") - BODY_BASE
            assert nt.body[o:o + 4] != stock_body[o:o + 4], f"{fw}: FUNCTION hook remains"
            assert refused(lambda: gen_loader.loader_recipe(source, path, ident, b.profile.regions,
                                                            False, False), "a way in")


def test_committed_recipes_match_the_generators(stock: bytes) -> None:
    body = parse(stock).body.decompressed
    ident = engine.identify(stock).as_json()
    want = {f"region-{n}.json": gen_region.region_recipe(body, ident, n)
            for n in gen_region.REGIONS}
    want["gc-tx.json"] = gen_region.gc_tx_recipe(body, ident)
    have = {p.name for p in (HERE / "recipes" / "1.42").glob("*.json")}
    assert have == set(want), f"recipes/1.42 holds {sorted(have)}"
    for name, j in want.items():
        assert (HERE / "recipes" / "1.42" / name).read_bytes() == recipe_bytes(j), name
        load_recipe(HERE / "recipes" / "1.42" / name)


def test_golden_vectors(stock: bytes) -> None:
    got = vectors.vectors(stock)
    golden = json.loads((HERE / "golden.json").read_text())
    for k, v in golden.items():
        assert got.get(k) == v, f"{k}: got {got.get(k)}, golden {v}"
    assert set(got) == set(golden), sorted(set(got) ^ set(golden))


def main() -> int:
    only = sys.argv[sys.argv.index("-k") + 1] if "-k" in sys.argv else ""
    stock = STOCK.read_bytes() if STOCK.exists() else None
    failed = 0
    for name, fn in [(n, f) for n, f in globals().items() if n.startswith("test_")]:
        if only not in name:
            continue
        if fn.__code__.co_argcount == 1 and stock is None:
            print(f"SKIP {name} (no {STOCK})")
            continue
        try:
            fn(stock) if fn.__code__.co_argcount == 1 else fn()
            print(f"PASS {name}", flush=True)
        except SkipTest as e:
            print(f"SKIP {name}: {e}", flush=True)
        except (AssertionError, RecipeError) as e:
            failed += 1
            print(f"FAIL {name}: {type(e).__name__}: {e}", flush=True)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
