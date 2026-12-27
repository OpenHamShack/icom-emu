#!/usr/bin/env python3
"""Emulator test of unrestricted fwmod recipes on 1.42: one build per feature, every region, and all of
them combined, each booted and checked by emu_check.run_checks() against stock references.

    bash -c '"$PY" tools/fwmod/test_emu.py [--sd-update]'

Builds (into $TMPDIR, never the repo), all from your own private/ic7300/7300_142.dat:
  logo          machines/ic7300/patches/logo/gm4bri.png, ring kept
  labels        Format -> Format Card (relocated), Unmount -> Eject and Screen Capture View
                -> Screenshot Viewer (in place)
  loader        both ways in; loader-notile without the APPS tile; loader-nosd without the
                SD Card row
  region-<x>    each of the eight market versions, booted on a board of another version
  all           region-usa + labels + logo + loader, on the EUR board
Restricted general-coverage builds belong only in the byte-level tests.
Use --release 1.41 --only logo,labels,region-eur to verify the earlier release.
Set ICOM_QMP_PIPE=1 for FIFO control on hosts that disallow sockets.
--sd-update also installs "all" with the radio's own SD-card updater (sd_update.py, about
ten minutes, alongside the rest). Exits 0 when every check passes. Screens and logs go to
$RUNNER_OUT (or --out); they show Icom's screens and stay out of git.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import time
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from fwmod import emu_check, gen_labels, gen_loader, gen_logo, gen_region  # noqa: E402
from fwmod.cli import _tables, image_rgba  # noqa: E402
from fwmod.engine import Build, load_recipe, recipe_bytes  # noqa: E402

REPO = HERE.parents[1]
STOCK = Path(os.environ.get("ICOM_FW_DIR", REPO / "private" / "ic7300")) / "7300_142.dat"
LOGO = REPO / "machines" / "ic7300" / "patches" / "logo" / "gm4bri.png"
RENAMES = [("Format", "Format Card"), ("Unmount", "Eject"),
           ("Screen Capture View", "Screenshot Viewer"),
           ("SD Card", "Storage Card"), ("SD CARD", "STORAGE"),
           ("Beep Level", "Beep Volume")]


def recipes(stock: bytes) -> dict:
    b = Build(stock)
    ident, body, regions = b.identity.as_json(), bytes(b.body), b.profile.regions
    w, h, rgba = image_rgba(LOGO)
    mw, mh, rows = gen_logo.mask_from_rgba(w, h, rgba)
    r = {
        "logo": gen_logo.logo_recipe(stock, body, ident, regions, mw, mh, rows, True,
                                     name="gm4bri"),
        "labels": gen_labels.labels_recipe(body, ident, regions, _tables(body, b.profile),
                                           RENAMES),
        # build.py compiles into sdk/loader/build/, so the three loader recipes are made one
        # after another, before anything runs in parallel
        **({'loader':gen_loader.loader_recipe(stock, STOCK, ident, regions),
            'loader-notile':gen_loader.loader_recipe(stock, STOCK, ident, regions, apps_tile=False),
            'loader-nosd':gen_loader.loader_recipe(stock, STOCK, ident, regions, sd_row=False)}
           if 'loader' in b.profile.features else {}),
    }
    for name in gen_region.REGIONS:
        r[f"region-{name}"] = gen_region.region_recipe(body, ident, name)
    return r


VARIANTS = {
    "logo": ["logo"], "labels": ["labels"], "loader": ["loader"],
    "loader-notile": ["loader-notile"], "loader-nosd": ["loader-nosd"],
    **{f"region-{n}": [f"region-{n}"] for n in gen_region.REGIONS},
    "all": ["region-usa", "labels", "logo", "loader"],
}


def build(stock: bytes, recs: dict, names: list[str], dest: Path) -> dict:
    b = Build(stock)
    for n in names:
        b.apply(load_recipe(recipe_bytes(recs[n]), source=n))
    out, manifest = b.seal()
    dest.write_bytes(out)
    dest.with_suffix(".json").write_text(json.dumps(manifest, indent=1))
    return manifest


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path,
                    default=Path(os.environ.get("RUNNER_OUT") or tempfile.mkdtemp(prefix="fwe-")))
    ap.add_argument("--only", help="comma-separated variant names")
    ap.add_argument("--parallel", type=int, default=6, help="variants booted at once")
    ap.add_argument("--sd-update", action="store_true")
    ap.add_argument('--release', default='1.42', help='IC-7300 release, e.g. 1.41')
    a = ap.parse_args()
    global STOCK
    directory = Path(os.environ.get('ICOM_FW_DIR', REPO / 'private/ic7300'))
    filename = f"7300_{a.release.replace('.', '')}.dat"
    STOCK = next((p for p in (directory/filename, directory/'versions'/filename) if p.exists()), directory/filename)
    a.out.mkdir(parents=True, exist_ok=True)
    if not STOCK.exists():
        print(f"SKIP: no {STOCK}")
        return 0
    t0 = time.time()
    stock = STOCK.read_bytes()
    work = Path(tempfile.mkdtemp(prefix="fwe-", dir=os.environ.get("TMPDIR")))
    recs = recipes(stock)
    stock_body = bytes(Build(stock).body)
    names = a.only.split(",") if a.only else [n for n,ids in VARIANTS.items() if all(i in recs for i in ids)]
    # Processes, not threads: packing is pure-Python LZSS, and the GIL would serialise it.
    with ProcessPoolExecutor(4) as pool:
        manifests = dict(zip(names, pool.map(
            build, [stock] * len(names), [recs] * len(names), [VARIANTS[n] for n in names],
            [work / f"{n}.dat" for n in names])))
    print(f"built {len(names)} variants in {time.time() - t0:.0f} s", flush=True)
    for n, manifest in manifests.items():
        print(f"BUILD {a.release} {n} MD5 {manifest['output']['container_md5']} "
              f"length {manifest['output']['size']}", flush=True)
    emu_check.ensure_eeprom()
    stock_flash = emu_check.build_flash(STOCK, work / "stock.bin")
    card = emu_check.blank_card(work / "sd.img")

    def check(n: str):
        dat = work / f"{n}.dat"
        flash = emu_check.build_flash(dat, work / f"{n}.bin")
        return emu_check.run_checks(n, flash, stock_flash, manifests[n], a.out, "eur",
                                    emu_check.mask_from_manifest_logo(dat.read_bytes(),
                                                                      manifests[n]), card,
                                    stock_body)

    sd = None
    with ThreadPoolExecutor(1) as sdpool, ThreadPoolExecutor(a.parallel) as pool:
        if a.sd_update and "all" in names:
            sd = sdpool.submit(emu_check.sd_update, work / "all.dat", a.out)
        reports = list(pool.map(check, names))
        fails = 0
        for rep in reports:
            print("\n".join(rep.lines), flush=True)
            fails += rep.fails
        if sd:
            ok, detail = sd.result()
            print(f"{'PASS' if ok else 'FAIL'}  [all] installs with the radio's own SD-card "
                  f"update: {detail}")
            fails += not ok
    print(f"{'PASS' if not fails else 'FAIL'}: fwmod emulator test, {len(names)} builds, "
          f"{fails} failure(s), {time.time() - t0:.0f} s; screens in {a.out}")
    return 1 if fails else 0


if __name__ == "__main__":
    raise SystemExit(main())
