#!/usr/bin/env python3
r"""Emulator test for the loader's MENU tiles: APPS, and the tiles apps ask for with
HB_MENU_TILE() (sdk/docs/ADDING-TO-MENUS.md).

Builds the loader firmware, a flash image and a card holding \homebrew\{ABOUT,CUBE,HELLO,
MINES}.BIN, of which HELLO and MINES carry a tile record. Boots it and drives MENU through the
real touch path (fpctl taps), checking the screen's pixels and the firmware's state:

- the boot scan found the two tiles, in file-name order;
- MENU page 2 shows text on its first three tiles (APPS, HELLO, MINES) and nothing on the
  other five, which stay as stock draws them;
- APPS opens the picker (HOMEBREW APPS, four rows); EXIT goes back to the main screen, as it
  does from SET, and the borrowed screen is restored;
- HELLO's tile runs hello-gui: its dialog, OK, the app gone, MENU redrawn with the labels;
- MINES's tile runs minesweeper over MENU with input grabbed; the EXIT key quits it without
  reaching MENU;
- an empty tile does nothing; PRESET and SET on page 2, and SCOPE on page 1, still work
  (taps our handler passes to the stock one).

With --no-apps the card has no \homebrew at all: APPS is the only tile, and opens the
picker's placeholder row.

    python3 sdk/loader/test_menu_tiles.py [--no-apps] [--shots DIR]

Exits non-zero on the first failed check. Screenshots go to --shots; they show Icom's icons,
so they stay out of git.
"""

from __future__ import annotations

import argparse
import os
import struct
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
sys.path.insert(0, str(HERE))
import test_emu as lt  # noqa: E402  (Emu, nm, check, the picker helpers)

SCRATCH = REPO / "scratch" / "homebrew" / "tiles"
EXAMPLES = REPO / "sdk" / "examples"
APPS = {"ABOUT": "about-box", "CUBE": "cube", "HELLO": "hello-gui", "MINES": "minesweeper"}

# MENU's touch zones (notes/ui-menu.md, "Tile screens"): the same ten on both pages.
TILE_X = ((7, 96), (101, 190), (195, 284), (289, 378), (383, 472))
TILE_Y = ((33, 122), (132, 221))
PAGE_DOT = ((181, 242), (275, 242))
MENU_PAGE = lt.PROFILE.addr("fw_menu_page")                  # 0 = page 1, 1 = page 2
DRAWN = lt.PROFILE.addr("fw_menu_draw_prev")                      # menu_screen_draw's last-drawn state; [1] = page 1/2
TILE_SET_SIZE = 4 + 7 * 13 + 7 * 12     # struct tile_set in loader.c


def sh(*cmd, **kw):
    subprocess.run([str(c) for c in cmd], check=True, **kw)


def build(no_apps: bool) -> tuple[Path, Path]:
    SCRATCH.mkdir(parents=True, exist_ok=True)
    sh(sys.executable, HERE / "build.py")
    flash = SCRATCH / "flash.bin"
    sh(sys.executable, REPO / "machines/ic7300/tools/build_flash.py",
       lt.PROFILE.output, flash, stdout=subprocess.DEVNULL)
    card = SCRATCH / ("noapps.img" if no_apps else "sdcard.img")
    sh(sys.executable, REPO / "machines/ic7300/tools/build_sdcard.py", "-o", card, "--size-mb", "128",
       stdout=subprocess.DEVNULL)
    if not no_apps:
        sh("mmd", "-i", f"{card}@@1M", "::homebrew")
        for name, src in APPS.items():
            app = SCRATCH / f"{name}.BIN"
            sh(sys.executable, REPO / "sdk/tools/build_app.py", "--keep", EXAMPLES / src / "build",
               "-o", app, EXAMPLES / src / "main.c", stdout=subprocess.DEVNULL)
            sh("mcopy", "-i", f"{card}@@1M", app, "::homebrew/")
    return flash, card


def screen(emu: lt.Emu, name: str, png: bool = True) -> bytes:
    """Screendump as 480x272 RGB bytes; also saved as a PNG under --shots unless png=False."""
    ppm = emu.shots / f"{name}.ppm"
    q = lt.qmp_open(lt.QMP)
    lt.qmp_cmd(q, "screendump", filename=str(ppm))
    q.close()
    data = ppm.read_bytes()
    if png:
        lt.ppm_to_png(ppm)
    else:
        ppm.unlink()
    assert data.startswith(b"P6\n480 272\n255\n")
    return data[len(b"P6\n480 272\n255\n"):]


def tile_ink(rgb: bytes, tile: int) -> int:
    """White pixels inside a tile, clear of its border and the cursor frame: the label."""
    (x0, x1), (y0, y1) = TILE_X[tile % 5], TILE_Y[tile // 5]
    n = 0
    for y in range(y0 + 12, y1 - 12):
        row = rgb[(y * 480 + x0 + 8) * 3:(y * 480 + x1 - 8) * 3]
        n += sum(1 for i in range(0, len(row), 3) if min(row[i:i + 3]) > 200)
    return n


def tile_center(tile: int) -> tuple[int, int]:
    (x0, x1), (y0, y1) = TILE_X[tile % 5], TILE_Y[tile // 5]
    return (x0 + x1) // 2, (y0 + y1) // 2


def labels_ok(rgb: bytes, want: int) -> bool:
    ink = [tile_ink(rgb, t) for t in range(8)]
    return all(n > 40 for n in ink[:want]) and all(n == 0 for n in ink[want:])


def check_labels(emu: lt.Emu, name: str, want: int, what: str) -> None:
    """Screendump until the first `want` tiles carry text and the rest are blank, or 5 s of
    guest time pass; check the last dump. Waits for lt.panel_idle() first; the poll is only a
    margin for the scan-out."""
    emu.expect(lambda: lt.panel_idle(emu), "  ...the panel drawn", 20)
    last = [b""]

    def drawn() -> bool:
        last[0] = screen(emu, name, png=False)
        return labels_ok(last[0], want)

    emu.wait_for(drawn, 5.0, poll=0.1)
    rgb = screen(emu, name)
    ink = [tile_ink(rgb, t) for t in range(8)]
    print(f"     label pixels per tile: {ink}")
    lt.check(labels_ok(rgb, want), f"{what}: text on the first {want} tiles, the other {8 - want} blank")


def open_menu(emu: lt.Emu) -> None:
    """MENU, and the panel showing it: a tap on MENU before its first frame is drawn can
    be lost to the panel for good (lt.panel_idle)."""
    emu.press("MENU", 0)
    emu.expect(lambda: emu.u8(lt.MENU_MODE) == 5, "MENU is up")
    emu.expect(lambda: lt.panel_idle(emu), "  ...and drawn", 20)


def open_page2(emu: lt.Emu, name: str, want: int) -> None:
    """MENU, on page 2, with labels on the first `want` tiles."""
    open_menu(emu)
    if emu.u8(MENU_PAGE) != 1:
        emu.touch(*PAGE_DOT[1], 0)
        emu.expect(lambda: emu.u8(MENU_PAGE) == 1, "  ...page 2")
    lt.check(emu.screen_id() == 0, "MENU page 2 is up")
    emu.expect(lambda: emu.u8(DRAWN + 1) == 2, "  ...and drawn")
    check_labels(emu, name, want, "page 2")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--shots", type=Path, default=SCRATCH / "shots")
    ap.add_argument("--boot-wait", type=float, default=35.0, help="guest seconds")
    ap.add_argument("--no-apps", action="store_true", help=r"a card with no \homebrew")
    args = ap.parse_args()
    args.shots.mkdir(parents=True, exist_ok=True)
    check = lt.check

    flash, card = build(args.no_apps)
    loader = lt.nm(HERE / "build" / "loader.elf")
    api = loader["g_api"]

    for p in (lt.QMP, lt.FPS):
        Path(p).unlink(missing_ok=True)
    proc = lt.launch_qemu(flash, card, env=dict(os.environ, RZA1H_AF_TONE="none"))
    try:
        emu = lt.Emu.connect(args.shots, proc)
        emu.boot(args.boot_wait)
        # The loader scans the card for tiles from its idle hook, retrying for about a minute of
        # guest time while the card isn't readable.
        emu.expect(lambda: emu.u8(loader["g_tiles_scanned"]) == 1, "boot tile scan done", 70)

        set_ptr = emu.word(loader["g_tiles"])
        count = struct.unpack("<i", emu.read(set_ptr, 4))[0]
        labels = [emu.cstr(set_ptr + 4 + 7 * 13 + 12 * i) for i in range(max(count, 0))]
        print(f"     boot scan: {labels}")
        want = [] if args.no_apps else [b"HELLO", b"MINES"]
        check(labels == want, f"tiles found: {want}")

        open_page2(emu, "1-menu-page2", 1 + len(want))

        emu.touch(*tile_center(0), 0)                           # APPS
        emu.expect(lambda: emu.screen_id() == lt.SCREEN_PICKER, "APPS opens the picker screen")
        emu.gsleep(0.5)
        emu.shot("2-apps-picker")
        check(emu.cstr(emu.word(lt.PICKER_TITLE)) == b"HOMEBREW APPS", "  ...titled HOMEBREW APPS")
        rows = lt.picker_labels(emu)
        check(rows == ([b"No apps in \\homebrew"] if args.no_apps else
                       [b"ABOUT", b"CUBE", b"HELLO", b"MINES"]), f"  ...listing {rows}")
        emu.press("EXIT", 0)
        emu.expect(lambda: emu.screen_id() == 0, "EXIT: back to the main screen, as from SET")
        emu.expect(lambda: emu.word(lt.PICKER_TITLE) == lt.PICKER_TITLE_STOCK and
                   struct.unpack("<2I", emu.read(lt.PICKER_REGISTRY, 8)) == lt.PICKER_REGISTRY_STOCK,
                   "  ...and the borrowed screen is restored")

        if not args.no_apps:
            hello = lt.nm(EXAMPLES / "hello-gui" / "build" / "app.elf")
            open_page2(emu, "3-menu-again", 3)
            emu.touch(*tile_center(1), 0)                       # HELLO
            emu.expect(lambda: emu.u8(lt.DIALOG_STATE) == lt.OK_ITEM and
                       emu.cstr(emu.word(lt.OK_RECORD + 4)) == b"Hello, world!",
                       "HELLO's tile runs hello-gui: its dialog is up", 30)
            emu.gsleep(0.5)
            emu.shot("4-hello-dialog")
            emu.touch(*lt.OK_BUTTON, 0)
            emu.expect(lambda: emu.u8(hello["g_app_done"]) == 1 and emu.word(api + 8) == 0,
                       "  ...OK: main() returned, app gone")
            check(emu.screen_id() == 0 and emu.u8(lt.MENU_MODE) == 5 and emu.u8(MENU_PAGE) == 1,
                  "  ...still on MENU page 2")
            check_labels(emu, "5-after-hello", 3, "  ...redrawn after the dialog")

            mines = lt.nm(EXAMPLES / "minesweeper" / "build" / "app.elf")
            emu.touch(*tile_center(2), 0)                       # MINES
            emu.expect(lambda: lt.overlay_up(emu, api),
                       "MINES's tile runs minesweeper: overlay up, input grabbed", 30)
            emu.gsleep(0.5)
            emu.shot("6-mines")
            emu.press("EXIT", 0)
            emu.expect(lambda: lt.overlay_gone(emu, api) and emu.u8(mines["g_app_done"]) == 1,
                       "  ...EXIT quits it, overlay gone")
            emu.gsleep(1.0)
            check(emu.screen_id() == 0 and emu.u8(lt.MENU_MODE) == 5 and emu.u8(MENU_PAGE) == 1,
                  "  ...and MENU page 2 is still there (EXIT didn't reach it)")
            check_labels(emu, "7-after-mines", 3, "  ...redrawn after the app")
        else:
            open_page2(emu, "3-menu-again", 1)  # the apps half leaves MENU up; this one didn't

        empty = 2 if args.no_apps else 4
        emu.touch(*tile_center(empty), 2.0)
        check(emu.screen_id() == 0 and emu.u8(lt.DIALOG_STATE) == 0 and
              emu.word(api + 8) == 0 and emu.u8(lt.MENU_MODE) == 5 and emu.u8(MENU_PAGE) == 1,
              f"empty tile {empty} does nothing")

        emu.touch(*tile_center(8), 0)                           # PRESET
        emu.expect(lambda: emu.screen_id() == 0x66, "PRESET still opens PRESET (stock handler)")
        emu.press("EXIT", 0)
        emu.expect(lambda: emu.screen_id() == 0 and emu.u8(lt.MENU_MODE) == 0,
                   "  ...and EXIT goes back to the main screen")
        open_page2(emu, "8-menu-before-set", 3 - 2 * args.no_apps)
        emu.touch(*tile_center(9), 0)                           # SET
        emu.expect(lambda: emu.screen_id() == lt.SCREEN_SET, "SET on page 2 still opens SET")
        emu.press("EXIT", 0)
        emu.expect(lambda: emu.screen_id() == 0, "  ...and EXIT goes back to the main screen")

        open_menu(emu)
        emu.touch(*PAGE_DOT[0], 0)
        emu.expect(lambda: emu.u8(MENU_PAGE) == 0, "page 1")
        emu.expect(lambda: lt.panel_idle(emu), "  ...drawn", 20)
        screen(emu, "9-menu-page1")
        emu.touch(*tile_center(0), 0)                           # SCOPE
        emu.expect(lambda: emu.screen_id() == 8, "SCOPE on page 1 still opens the scope")
        emu.press("EXIT", 0)
        emu.expect(lambda: emu.screen_id() == 0, "  ...and EXIT closes it")
        check(proc.poll() is None, "emulator still running")
        print(f"all checks passed; screenshots in {args.shots}")
    finally:
        proc.terminate()
        proc.wait()


if __name__ == "__main__":
    main()
