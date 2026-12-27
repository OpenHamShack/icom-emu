"""The homebrew-loader recipe: the SDK loader, with its SD Card row and MENU APPS tile as options.

Consumes sdk/loader/build.py rather than repeating it. The loader's patch list belongs to the
SDK (and grows: ABI v5 adds transmit hooks), so this runs build.py unmodified on the user's
stock file and turns the difference between the two bodies into recipe operations:

- every changed word inside the stock image becomes a replace_bytes with the stock bytes as
  its expectation (a few words each: call sites, a table pointer, the registry entry);
- the changed bytes inside the registry gap become one write_into_padding spanning the
  Homebrew Apps catalog record, the 14 record slots the picker fills at run time (zero
  here, but claimed, so no other recipe can put anything there), the row list and its
  label;
- the appended loader (code, data and zeroed bss, sdk/loader/loader.ld) becomes a
  write_into_padding at 0x20600000 in the homebrew-loader region, whose size is the
  loader's RAM budget.

Options are classified by the selected release table's patch sites:
  sd_row     the SD CARD registry entry (count 8 -> 9, list pointer): SET > SD Card >
             Homebrew Apps. Off: the record, list and label are still placed (the picker
             uses the slots), but nothing lists them.
  apps_tile  `bl menu_screen_draw` -> hb_menu_draw and command 0x37's handler: MENU page 2's
             APPS tile and the apps' own tiles.
Everything else (the idle, input, audio and later hooks) is the loader itself, always on. At
least one way in must stay on, or the loader could never be opened.

Supports the releases proved by sdk/loader/profiles; stock identity selects the
release explicitly, independently of HB_FW in the caller environment.
"""

from __future__ import annotations

import contextlib
import fcntl
import importlib.util
import io
import tempfile
from pathlib import Path

from .engine import RecipeError, h, md5
from .radios.ic7300.codec import parse
from .tables import require_feature

REPO = Path(__file__).resolve().parents[2]
BUILD_PY = REPO / "sdk" / "loader" / "build.py"


def _build_module():
    spec = importlib.util.spec_from_file_location("hb_loader_build", BUILD_PY)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def loader_body(stock_path: Path, fw: str | None = None) -> tuple[bytes, object]:
    """Run build.py on the stock file; the loader firmware's body and selected address profile."""
    mod = _build_module()
    if fw is None:
        from .engine import identify
        fw = identify(stock_path.read_bytes()).version
    # build.py compiles into sdk/loader/build/, inside the tree. Two runs at once in one tree
    # (the build host shares a tree between runs of the same commit) overwrote each other's
    # loader.elf there and one build failed (23 Nov 2026), so they take turns.
    lock_dir = BUILD_PY.parent / "build"
    lock_dir.mkdir(exist_ok=True)
    with open(lock_dir / ".fwmod.lock", "w") as lock, tempfile.TemporaryDirectory() as tmp:
        fcntl.flock(lock, fcntl.LOCK_EX)
        out = Path(tmp) / "hb_loader.dat"
        with contextlib.redirect_stdout(io.StringIO()):
            profile = mod.build(Path(stock_path), out, fw)
        return parse(out.read_bytes()).body.decompressed, profile


def _runs(a: bytes, b: bytes) -> list[tuple[int, int]]:
    """Ranges of differing 4-byte words (offsets), adjacent words merged."""
    out = []
    for o in range(0, min(len(a), len(b)) & ~3, 4):
        if a[o:o + 4] != b[o:o + 4]:
            if out and out[-1][1] == o:
                out[-1][1] = o + 4
            else:
                out.append([o, o + 4])
    return [tuple(r) for r in out]


def loader_recipe(stock: bytes, stock_path: Path, identity: dict, regions: dict,
                  sd_row: bool = True, apps_tile: bool = True) -> dict:
    if not (sd_row or apps_tile):
        raise RecipeError("the loader needs a way in: keep the SD Card row or the APPS tile")
    table = require_feature(identity, 'loader')
    if table['strategy'] != 'sdk-loader-v1':
        raise RecipeError('unsupported loader strategy', 'E_NO_TABLE')
    base = int(table['body_base'],16)
    stock_body = parse(stock).body.decompressed
    new_body, profile = loader_body(stock_path, identity["version"])
    gap = regions["registry-gap"]
    block = regions["homebrew-loader"]
    sd_addr=int(table['registry_sd_card'],16)
    sd_sites = {sd_addr, sd_addr + 4}
    tile_sites = {int(table['menu_draw_call'],16), int(table['menu_tile_entry'],16) + 4}

    ops, gap_lo, gap_hi = [], None, None
    for o0, o1 in _runs(stock_body, new_body[:len(stock_body)]):
        a0, a1 = base + o0, base + o1
        if gap.start <= a0 and a1 <= gap.end:
            gap_lo = a0 if gap_lo is None else gap_lo
            gap_hi = a1
            continue
        words = set(range(a0, a1, 4))
        if words & sd_sites:
            if not words <= sd_sites:
                raise RecipeError("build.py's SD Card patch has grown; update gen_loader.py")
            if not sd_row:
                continue
            note = "SD CARD registry entry: Homebrew Apps row (option sd_row)"
        elif words & tile_sites:
            if not words <= tile_sites:
                raise RecipeError("build.py's MENU patch has grown; update gen_loader.py")
            if not apps_tile:
                continue
            note = "MENU page 2 tiles (option apps_tile)"
        else:
            note = "loader hook"
        ops.append({"op": "replace_bytes", "space": "body", "addr": h(a0),
                    "expect": stock_body[o0:o1].hex(), "new": new_body[o0:o1].hex(),
                    "note": note})
    if gap_lo is not None:
        ops.append({"op": "write_into_padding", "region": "registry-gap", "at": h(gap_lo),
                    "bytes": new_body[gap_lo - base:gap_hi - base].hex(),
                    "note": "Homebrew Apps record, 14 picker slots, row list, label"})
    tail = new_body[len(stock_body):]
    start = block.start - base - len(stock_body)
    if any(tail[:start]) or start < 0:
        raise RecipeError("build.py placed the loader somewhere other than the loader block")
    blob = tail[start:]
    if len(blob) > block.end - block.start:
        raise RecipeError(f"the loader is {len(blob)} bytes; its block holds "
                          f"{block.end - block.start}")
    ops.append({"op": "write_into_padding", "region": "homebrew-loader", "at": h(block.start),
                "bytes": blob.hex(), "note": f"loader code, data and bss ({len(blob)} bytes)"})
    return {
        "fwmod": 1,
        "id": "homebrew-loader",
        "title": "Apps (homebrew loader)",
        "summary": "Runs apps from \\homebrew\\ on the SD card: "
                   + ", ".join(x for x, on in (("SET > SD Card > Homebrew Apps", sd_row),
                                               ("MENU page 2 APPS tile", apps_tile)) if on)
                   + f". Loader {len(blob)} bytes at {block.start:#x}.",
        "group": "loader",
        "restricted": False,
        "default": "off",
        "warnings": ["Apps run with full access to the radio. Install only apps you trust."],
        "firmware": [identity],
        "generator": {"name": "loader", "version": 1,
                      "params": {"sd_row": sd_row, "apps_tile": apps_tile,
                                 "loader_md5": md5(blob)}},
        "ops": ops,
    }
