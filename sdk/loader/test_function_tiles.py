#!/usr/bin/env python3
"""FUNCTION route B through the real firmware input and drawing paths (selected IC-7300 release).

All deadlines use the guest RTOS clock. Holds wait for the armed action and its observable
effect, not a wall-clock sleep. Screenshots contain Icom artwork: keep --shots out of git.

Standalone: python3 sdk/loader/test_function_tiles.py [--no-apps] [--shots DIR]
The suite supplies --prepared to reuse its loader flash and FUNCTION cards.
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
import test_emu as lt
import test_menu_tiles as mt

SCRATCH = REPO / "scratch/homebrew/function"
FIXTURES = HERE / "test_apps/function-tiles"
LAMP = REPO / "sdk/examples/function-lamp"
ZONE_COUNT = lt.PROFILE.addr("fw_function_zone_count")
NB_STATE = lt.PROFILE.addr("test_nb_state")
MULTI_SETTING = lt.PROFILE.addr("test_multi_setting")
PUSH = lt.PROFILE.addr("test_push")
ARM_FLAGS = lt.PROFILE.addr("test_arm_flags")                  # bit 7: a push-or-hold is armed, NOT redraw flags
DRAWN = lt.PROFILE.addr("fw_menu_draw_prev")
DOT = ((181, 242), (275, 242))


def sh(*args, **kw):
    subprocess.run([str(a) for a in args], check=True, **kw)


def build(no_apps: bool, prepared: bool) -> tuple[Path, Path]:
    SCRATCH.mkdir(parents=True, exist_ok=True)
    if not (REPO / "machines/ic7300/riic2_eeprom.img").exists():
        sh(sys.executable, REPO / "machines/ic7300/tools/build_riic_eeprom_image.py",
           stdout=subprocess.DEVNULL)
    flash = REPO / "scratch/homebrew/flash.bin"
    card = SCRATCH / ("plain.img" if no_apps else "sdcard.img")
    if not prepared:
        sh(sys.executable, HERE / "build.py")
        sh(sys.executable, REPO / "machines/ic7300/tools/build_flash.py",
           lt.PROFILE.output, flash, stdout=subprocess.DEVNULL)
        sh(sys.executable, REPO / "machines/ic7300/tools/build_sdcard.py", "-o", card,
           "--size-mb", "128", stdout=subprocess.DEVNULL)
        sh("mmd", "-i", f"{card}@@1M", "::homebrew")
        sources = [("PLAIN", FIXTURES / "plain.c", FIXTURES / "plain-build")] if no_apps else [
            ("LAMP", LAMP / "main.c", LAMP / "build"),
            ("TEN", FIXTURES / "main.c", FIXTURES / "build")]
        for name, source, keep in sources:
            app = SCRATCH / f"{name}.BIN"
            sh(sys.executable, REPO / "sdk/tools/build_app.py", "--keep", keep,
               "-o", app, source, stdout=subprocess.DEVNULL)
            sh("mcopy", "-i", f"{card}@@1M", app, "::homebrew/")
    return flash, card


def panel(emu: lt.Emu):
    emu.expect(lambda: lt.panel_idle(emu), "panel finished drawing", 20)


def image(emu: lt.Emu, name: str) -> bytes:
    panel(emu)
    # Wait for scan-out as well as the render task, using the guest clock. At least one
    # panel period after completion; a host sleep can end before any guest progress.
    emu.gsleep(0.05)
    return mt.screen(emu, name)


def inner(rgb: bytes, slot: int) -> bytes:
    (x0, x1), (y0, y1) = mt.TILE_X[slot % 5], mt.TILE_Y[slot // 5]
    return b"".join(rgb[(y * 480 + x0 + 12) * 3:(y * 480 + x1 - 12) * 3]
                    for y in range(y0 + 12, y1 - 12))


def wait_image(emu: lt.Emu, cond, name: str) -> bytes:
    panel(emu)
    emu.expect(lambda: cond(mt.screen(emu, name, png=False)), name, 5)
    return image(emu, name)


def open_function(emu: lt.Emu):
    emu.press("FUNCTION", 0)
    emu.expect(lambda: emu.u8(lt.MENU_MODE) == 6, "FUNCTION is up")
    panel(emu)


def close_function(emu: lt.Emu):
    emu.press("FUNCTION", 0)
    emu.expect(lambda: emu.u8(lt.MENU_MODE) == 0, "FUNCTION closed")
    panel(emu)


def page(emu: lt.Emu, loader: dict, n: int):
    emu.touch(*DOT[n], 0)
    emu.expect(lambda: emu.u8(loader["g_func_page"]) == n, f"FUNCTION page {n + 1}")
    emu.expect(lambda: emu.u8(ARM_FLAGS) & 0x80 == 0, "dot release disarmed the gesture")
    panel(emu)


def hold_until(emu: lt.Emu, slot: int, long_fn: int, done, what: str):
    panel(emu)
    emu.fp.raw("touch %d %d" % mt.tile_center(slot))
    try:
        emu.expect(lambda: emu.u8(lt.TOUCH_STATE) != 0, "firmware registered the hold")
        emu.expect(lambda: emu.word(PUSH + 8) == long_fn and emu.u8(PUSH + 1) == 200 and
                   emu.u8(ARM_FLAGS) & 0x80,
                   "correct long callback armed for 200 UI ticks")
        emu.expect(done, what, 10)
    finally:
        emu.fp.raw("release")
    emu.expect(lambda: emu.u8(lt.TOUCH_STATE) == 0, "firmware registered release")
    panel(emu)


def stock_taps(emu: lt.Emu):
    before = emu.u8(NB_STATE)
    emu.touch(*mt.tile_center(3), 0)
    emu.expect(lambda: emu.u8(NB_STATE) != before, "page 1 NB toggles")
    emu.touch(*mt.tile_center(3), 0)
    emu.expect(lambda: emu.u8(NB_STATE) == before, "page 1 NB toggles back")
    panel(emu)
    before = emu.read(DRAWN + 0xa, 2)
    emu.touch(*mt.tile_center(1), 0)
    emu.expect(lambda: emu.read(DRAWN + 0xa, 2) != before, "page 1 AGC cycles", 20)


def stock_holds(emu: lt.Emu):
    hold_until(emu, 3, lt.PROFILE.addr("test_nb_hold"),
               lambda: emu.u8(MULTI_SETTING) == 7 and emu.u8(lt.MENU_MODE) == 0,
               "page 1 NB hold opens NB settings")
    emu.press("EXIT", 0)
    emu.expect(lambda: emu.u8(MULTI_SETTING) == 0, "EXIT closes NB settings")
    open_function(emu)
    hold_until(emu, 1, lt.PROFILE.addr("test_agc_hold"), lambda: emu.screen_id() == 7,
               "page 1 AGC hold opens AGC settings")
    emu.press("EXIT", 0)
    emu.expect(lambda: emu.screen_id() == 0, "EXIT closes AGC settings")


def launch(emu: lt.Emu, loader: dict, name: bytes, count: int):
    lt.open_picker(emu)
    labels = lt.picker_labels(emu)
    row = labels.index(name)
    emu.touch(150, lt.ROW_Y[row], 0)
    emu.expect(lambda: emu.word(loader["g_api"] + 8) != 0, f"{name.decode()} is resident")
    emu.expect(lambda: emu.word(loader["g_func_count"]) == count and
               emu.u8(ZONE_COUNT) == (13 if count else 11), f"{count} active FUNCTION records")
    # The borrowed picker is a SET list (screen 0x63), where MENU does not open the
    # tile grid. Leave through its real EXIT path; CLEAR is the app's separate stop key.
    for screen in (lt.SCREEN_SD_CARD, lt.SCREEN_SET, 0):
        emu.press("EXIT", 0)
        emu.expect(lambda: emu.screen_id() == screen and emu.word(loader["g_api"] + 8) != 0,
                   f"EXIT to screen {screen:#x}, resident app kept")
    emu.press("MENU", 0)
    emu.expect(lambda: emu.u8(lt.MENU_MODE) == 5, "MENU opened over resident app")
    emu.press("MENU", 0)
    emu.expect(lambda: emu.u8(lt.MENU_MODE) == 0, "MENU closed, resident app kept")


def stop(emu: lt.Emu, loader: dict):
    emu.press("CLEAR", 0)
    emu.expect(lambda: emu.word(loader["g_api"] + 8) == 0 and
               emu.word(loader["g_func_count"]) == 0 and emu.u8(ZONE_COUNT) == 11 and
               emu.u8(loader["g_func_page"]) == 0,
               "app exited: callbacks removed, eleven zones, page 1")


def stock_reference(emu_shots: Path, card: Path) -> bytes:
    flash = SCRATCH / "stock-flash.bin"
    fw = lt.PROFILE.stock
    sh(sys.executable, REPO / "machines/ic7300/tools/build_flash.py", fw, flash,
       stdout=subprocess.DEVNULL)
    proc = lt.launch_qemu(flash, card)
    try:
        emu = lt.Emu.connect(emu_shots, proc)
        emu.boot(35)
        open_function(emu)
        return image(emu, "stock-function")
    finally:
        proc.terminate()
        proc.wait()


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--no-apps", action="store_true", help="a resident app with no tile records")
    ap.add_argument("--prepared", action="store_true", help="reuse suite builds and cards")
    ap.add_argument("--shots", type=Path, default=SCRATCH / "shots")
    args = ap.parse_args()
    args.shots.mkdir(parents=True, exist_ok=True)
    flash, card = build(args.no_apps, args.prepared)
    loader = lt.nm(HERE / "build/loader.elf")
    reference = stock_reference(args.shots, card) if args.no_apps else None
    proc = lt.launch_qemu(flash, card, env=dict(os.environ, RZA1H_AF_TONE="none"))
    try:
        emu = lt.Emu.connect(args.shots, proc)
        emu.boot(35)
        emu.expect(lambda: emu.u8(loader["g_tiles_scanned"]) == 1, "card scan finished", 70)
        open_function(emu)
        if args.no_apps:
            wait_image(emu, lambda rgb: rgb == reference, "no-tiles-pixel-identical-to-stock")
            lt.check(emu.u8(ZONE_COUNT) == 11, "no declarations: eleven stock zones")
            for dot in DOT:
                emu.touch(*dot, 0)
                lt.check(emu.u8(loader["g_func_page"]) == 0 and emu.u8(lt.MENU_MODE) == 6,
                         "no declarations: a dot location does nothing")
            stock_taps(emu)
            stock_holds(emu)
            launch(emu, loader, b"PLAIN", 0)
            open_function(emu)
            lt.check(emu.u8(ZONE_COUNT) == 11, "a resident app without declarations adds no dots")
            for dot in DOT:
                emu.touch(*dot, 0)
                lt.check(emu.u8(loader["g_func_page"]) == 0, "plain resident: no page change")
            stop(emu, loader)
        else:
            close_function(emu)
            launch(emu, loader, b"LAMP", 1)
            lamp = lt.nm(LAMP / "build/app.elf")
            open_function(emu)
            stock_taps(emu)                # all ten wrappers must pass page 1 through
            page(emu, loader, 1)
            off = image(emu, "lamp-off")
            page(emu, loader, 0)
            page(emu, loader, 1)
            emu.touch(*mt.tile_center(0), 0)
            emu.expect(lambda: emu.u8(lamp["g_lamp"]) == 1 and
                       emu.word(lamp["g_toggle_calls"]) == 1, "app tap calls toggle once")
            on = wait_image(emu, lambda rgb: inner(rgb, 0) != inner(off, 0), "lamp-on-redrawn")
            # An empty slot has a stock command too: neither tap nor hold may reach it.
            nb = emu.u8(NB_STATE)
            emu.touch(*mt.tile_center(3), 0)
            hold_until(emu, 3, loader["func_hold"],
                       lambda: emu.u8(ARM_FLAGS) & 0x80 == 0,
                       "empty app tile hold consumed")
            lt.check(emu.u8(NB_STATE) == nb and emu.u8(MULTI_SETTING) == 0,
                     "empty page-2 NB slot never reaches stock actions")
            emu.press("NB", 0)
            emu.expect(lambda: emu.u8(NB_STATE) != nb, "physical NB key still toggles on page 2")
            wait_image(emu, lambda rgb: all(inner(rgb, i) == inner(on, i) for i in range(10)),
                       "stock-redraw-fully-covered")
            hold_until(emu, 0, loader["func_hold"],
                       lambda: emu.word(lamp["g_hold_calls"]) == 1 and
                       emu.u8(lt.DIALOG_STATE) == lt.OK_ITEM, "app hold calls hold and yields in a dialog")
            emu.touch(*lt.OK_BUTTON, 0)
            emu.expect(lambda: emu.u8(lt.DIALOG_STATE) == 0, "callback dialog closed")
            emu.expect(lambda: emu.u8(lamp["g_lamp"]) == 0 and
                       emu.word(lamp["g_toggle_calls"]) == 1 and
                       emu.word(loader["g_api"] + 8) != 0,
                       "hold resets state, release does not toggle, main wait remains suspended")
            wait_image(emu, lambda rgb: inner(rgb, 0) == inner(off, 0), "hold-state-redrawn")
            close_function(emu)
            open_function(emu)
            lt.check(emu.u8(loader["g_func_page"]) == 0, "reopening FUNCTION starts on page 1")
            stop(emu, loader)

            launch(emu, loader, b"TEN", 10)
            ten = lt.nm(FIXTURES / "build/app.elf")
            open_function(emu)
            page(emu, loader, 1)
            for i in range(10):
                emu.touch(*mt.tile_center(i), 0)
                emu.expect(lambda: emu.word(ten["g_toggles"] + 4 * i) == 1 and
                           emu.u8(ten["g_state"] + i) == 1, f"slot {i}: correct toggle")
                hold_until(emu, i, loader["func_hold"],
                           lambda: emu.word(ten["g_holds"] + 4 * i) == 1,
                           f"slot {i}: correct hold")
                emu.expect(lambda: emu.u8(ten["g_state"] + i) == 0 and
                           emu.word(ten["g_toggles"] + 4 * i) == 1,
                           f"slot {i}: held release does not toggle")
            lt.check(emu.word(ten["g_callback_context"]) >> 8 == 2 and
                     0x20610000 <= emu.word(ten["g_callback_sp"]) < 0x20710000,
                     "callbacks ran on UI task 2 and the app stack")
            page(emu, loader, 0)
            # With declarations active, hold must still reach the stock NB settings.
            hold_until(emu, 3, lt.PROFILE.addr("test_nb_hold"),
                       lambda: emu.u8(MULTI_SETTING) == 7 and emu.u8(lt.MENU_MODE) == 0,
                       "resident page 1 NB hold reaches stock settings")
            stop(emu, loader)
            emu.press("EXIT", 0)
            emu.expect(lambda: emu.u8(MULTI_SETTING) == 0, "NB settings closed")
            launch(emu, loader, b"TEN", 10)
            open_function(emu)
            hold_until(emu, 1, lt.PROFILE.addr("test_agc_hold"), lambda: emu.screen_id() == 7,
                       "resident page 1 AGC hold reaches stock settings")
            stop(emu, loader)
        lt.check(proc.poll() is None and emu.word(loader["g_fault"] + 0) == 0,
                 "emulator alive, no app faults")
        print("all FUNCTION checks passed")
    finally:
        proc.terminate()
        proc.wait()


if __name__ == "__main__":
    main()
