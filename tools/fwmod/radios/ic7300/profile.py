"""Make a firmware profile: the identity of one stock release and the free space recipes may use.

    python3 tools/fwmod/fwmod profile private/ic7300/7300_142.dat -o tools/fwmod/profiles/

A profile names regions, never contents: start and end addresses and the evidence that the
bytes are free. The engine re-checks what it can on every build (zero in the stock file, or
beyond the stock image), so a wrong profile fails closed rather than overwriting live data.

Each region is found from anchors that do not move between releases, so a profile for 1.40
or 1.41 comes from the same code as 1.42's:

  registry-gap     sdk/tools/find_menu_tables.py: the zero run after the settings registry,
                   cut at the first address anything in the image points at
  font2-slack      the container: font2's size prefix to chunk3's slot
  fwmod-ram        above the firmware's stacks (the reset handler's stack-top literal) and
                   below the homebrew loader's block
  homebrew-loader  sdk/include/hb/abi.h's 64 KiB loader block at 0x20600000

Rejected while choosing these (23 Nov 2026): zero runs inside the image that nothing points
at are not enough. In 1.42 the biggest one, 0x20360b84-0x20361040, is part of the C
runtime's RW-data load image (the scatter-load table at 0x20360aac copies
0x20360b54-0x2036166c to 0x20390000 at start-up), so bytes written there become the
initial values of live variables; others are unused slots of fixed-width string tables
(FRONT CHECK MODE's 32-byte lines at 0x20197640) or transparent pixels in icons. Hence the
one in-image padding region is the one traced and live-tested, and new text goes to RAM.
"""

from __future__ import annotations

import struct
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[3]
sys.path.insert(0, str(REPO / "sdk" / "tools"))
sys.path.insert(0, str(REPO / "tools"))
import find_menu_tables  # noqa: E402
from icom_fw.container import CHECKSUM_REGION_START, CHUNK2_OFFSET, CHUNK3_OFFSET, parse  # noqa: E402

from ...engine import FORMAT_VERSION, RecipeError, h, identify
from .codec import BODY_BASE  # noqa: E402

STACK_TOP_LITERAL = 0x200050C0      # reset handler (0x20005050): ldr r0, =stack top
FWMOD_RAM = (0x205F0000, 0x20600000)
LOADER_BLOCK = (0x20600000, 0x20610000)

# Dynamic evidence for fwmod-ram, from ram_marker_sweep.py over 0x205dc000-0x20600000 on the
# a build host (see FWMOD-SPEC.md, "Regions"); kept here so every profile carries it.
FWMOD_RAM_SWEEP = "ram_marker_sweep.py over 0x205dc000-0x20600000, stock 1.42"


def profile(container: bytes, sweep_note: str = FWMOD_RAM_SWEEP) -> dict:
    ident = identify(container)
    body = parse(container).body.decompressed
    word = lambda a: struct.unpack_from("<I", body, a - BODY_BASE)[0]  # noqa: E731
    # 1.30 and earlier lay MENU out differently and find_menu_tables stops early there
    # (sdk/docs/ADDING-TO-MENUS.md); those profiles simply have no registry-gap, and only
    # recipes that need none (region, gc-tx) support them.
    try:
        found = find_menu_tables.find(find_menu_tables.Image(body))
    except LookupError:
        found = {}
    font2 = struct.unpack_from("<I", container, CHUNK2_OFFSET)[0]
    slack0 = CHUNK2_OFFSET + 4 + font2 - CHECKSUM_REGION_START
    slack1 = CHUNK3_OFFSET - CHECKSUM_REGION_START
    stack_top = word(STACK_TOP_LITERAL)
    if not 0x20500000 <= stack_top < FWMOD_RAM[0]:
        raise RecipeError(f"stack-top literal reads {stack_top:#x}: not the layout fwmod-ram "
                          "was checked against")
    return {
        "fwmod_profile": FORMAT_VERSION,
        "firmware": ident.as_json(),
        "facts": {
            "body_length": len(body),
            "stock_body_end": h(BODY_BASE + len(body)),
            "stack_top": h(stack_top),
            **({"catalog": h(found["g_settings_item_catalog"][0]),
                "screen_descriptors": h(found["g_screen_descriptor_table"][0])}
               if found else {}),
        },
        "regions": ([
            {"id": "registry-gap", "space": "body", "kind": "padding",
             "start": h(found["padding gap start"][0]),
             "end": h(found["padding gap end"][0]),
             "evidence": "zero run after g_settings_category_registry's 0x4a entries, cut at "
                         "the first address any word in the image points at "
                         "(sdk/tools/find_menu_tables.py); categories >= 0x4a are never used "
                         "(notes/ui-menu.md); the homebrew loader's Homebrew Apps row has "
                         "lived here since 2026-09-25 (sdk/loader)"}] if found else []) + [
            {"id": "font2-slack", "space": "flash", "kind": "padding",
             "start": h(slack0), "end": h(slack1),
             "evidence": f"zero bytes after font2's {font2} bytes, up to chunk3's slot; "
                         "flashed and covered by the update MD5, never read (fonts are "
                         "opened by their size prefix, 0x20062cec in 1.42); used by the logo "
                         "patch and its rehearsed SD update (docs/PATCH-LOGO-IC7300.md)"},
            {"id": "fwmod-ram", "space": "body", "kind": "free-ram",
             "start": h(FWMOD_RAM[0]), "end": h(FWMOD_RAM[1]),
             "evidence": f"above the firmware's RAM: the reset handler sets every mode stack "
                         f"downward from {stack_top:#x} (literal {STACK_TOP_LITERAL:#x}) and "
                         "start-up zero-fills up to it; no literal in the superset "
                         "disassembly loads an address in 0x205dd000-0x2080afff "
                         "(notes/memory-map.md); below the homebrew loader's block; "
                         f"dynamic: {sweep_note}"},
            {"id": "homebrew-loader", "space": "body", "kind": "free-ram",
             "start": h(LOADER_BLOCK[0]), "end": h(LOADER_BLOCK[1]),
             "evidence": "sdk/include/hb/abi.h's 64 KiB loader block; never written by the "
                         "firmware (ram_marker_sweep.py, notes/memory-map.md); the loader's "
                         "bss is emitted into the image (sdk/loader/loader.ld)"},
        ],
    }
