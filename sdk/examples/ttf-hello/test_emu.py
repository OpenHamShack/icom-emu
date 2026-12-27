#!/usr/bin/env python3
r"""Emulator test for hb/ttf.h: the radio's own TrueType fonts in an app's canvas.

Builds the loader firmware, a flash image, TTF.BIN and an SD card holding \homebrew\TTF.BIN,
boots the emulator, opens MENU > SET > SD Card > Homebrew Apps and starts TTF. Then it checks
the canvas the app put on screen, pixel by pixel, against what the app says it laid out:

- every line has ink in its own colour, and anti-aliased edge pixels between that colour and
  the background (FreeType's smooth rasteriser at work, not a bitmap font);
- each line's ink spans the width hb_ttf_width() reported, and starts where it was drawn;
- the 32 px line's capitals are taller than the 18 px line's by about 32/18;
- the half-width font really is fixed-pitch (MMMM as wide as iiii, half an em per glyph) and
  the proportional one isn't;
- nothing was drawn outside the laid-out lines;
- the glyph cache makes a redraw faster than the first draw;
- after X: the overlay is gone, main() returned, and the heap is exactly as full as before
  the fonts were opened (FreeType's library, faces and the cache all freed).

    python3 sdk/examples/ttf-hello/test_emu.py [--shots DIR]

Exits non-zero on the first failed check. Screenshots go to --shots; they show the radio's
fonts, so they stay out of git.
"""

from __future__ import annotations

import argparse
import os
import struct
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
sys.path.insert(0, str(REPO / "sdk" / "loader"))
import test_emu as lt  # noqa: E402  (the loader test's Emu/nm/check helpers)

SCRATCH = REPO / "scratch" / "homebrew" / "ttf"
W, H = 480, 272
BG = 0x10c5                             # HB_RGB(16, 24, 40), main.c's BG
LINE_SIZE = 28                          # struct line: font, px, x, y, color (padded), text, width
EXIT_BOX = (432, 0, 480, 48)
BUILTIN_BOX = (12, 236, 480, 236 + 14)  # the 5x7 comparison line, scale 2


def sh(*cmd, **kw):
    subprocess.run([str(c) for c in cmd], check=True, **kw)


def build() -> tuple[Path, Path]:
    SCRATCH.mkdir(parents=True, exist_ok=True)
    sh(sys.executable, REPO / "sdk/loader/build.py")
    flash = SCRATCH / "flash.bin"
    sh(sys.executable, REPO / "machines/ic7300/tools/build_flash.py",
       lt.PROFILE.output, flash, stdout=subprocess.DEVNULL)
    app = SCRATCH / "TTF.BIN"
    sh(sys.executable, REPO / "sdk/tools/build_app.py", "--keep", HERE / "build/app", "-o", app,
       HERE / "main.c")
    card = SCRATCH / "sdcard.img"
    sh(sys.executable, REPO / "machines/ic7300/tools/build_sdcard.py", "-o", card, "--size-mb", "128",
       stdout=subprocess.DEVNULL)
    sh("mmd", "-i", f"{card}@@1M", "::homebrew")
    sh("mcopy", "-i", f"{card}@@1M", app, "::homebrew/")
    return flash, card


def rgb(c: int) -> tuple[int, int, int]:
    return c >> 11, (c >> 5) & 63, c & 31


def between(p: int, a: int, b: int) -> bool:
    """p is a blend of a and b: every channel within their range, and p is neither."""
    if p in (a, b):
        return False
    return all(min(x, y) <= z <= max(x, y) for x, y, z in zip(rgb(a), rgb(b), rgb(p)))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--shots", type=Path, default=SCRATCH / "shots")
    ap.add_argument("--boot-wait", type=float, default=30.0, help="guest seconds")
    ap.add_argument("--log", type=Path, help="QEMU stderr to this file")
    args = ap.parse_args()
    args.shots.mkdir(parents=True, exist_ok=True)

    flash, card = build()
    loader = lt.nm(REPO / "sdk/loader/build/loader.elf")
    app = lt.nm(HERE / "build/app/app.elf")
    api = loader["g_api"]

    proc = lt.launch_qemu(flash, card, env=dict(os.environ, RZA1H_AF_TONE="none"),
                          stderr=open(args.log, "w") if args.log else subprocess.DEVNULL)
    check = lt.check
    try:
        emu = lt.Emu.connect(args.shots, proc)
        emu.boot(args.boot_wait)
        i32 = lambda a: struct.unpack("<i", emu.read(a, 4))[0]

        lt.open_picker(emu)
        emu.gsleep(0.5)
        emu.shot("0-picker")
        check(lt.picker_labels(emu) == [b"TTF"], "picker lists TTF")
        t0 = emu.gnow()
        emu.touch(150, lt.ROW_Y[0], 0)
        emu.expect(lambda: emu.word(app["g_frames"]) >= 2, "the app's first frames", 60)
        print(f"     first frames {emu.gnow() - t0:.1f} guest s after the tap")
        emu.shot("1-ttf-hello")

        check(i32(app["g_open_failed"]) == -1, "all five fonts opened (both of the radio's fonts)")
        check(emu.word(lt.GR3 + 0x20) & 3 == 2, "overlay shown (GR3 DISP_SEL = CURRENT)")
        fb_addr = emu.word(lt.GR3 + 0x0c)
        check(fb_addr in lt.FB, "GR3 shows one of the SDK framebuffers")

        # Stop the guest while reading the frame, so it can't flip under us.
        q = lt.qmp_open(lt.QMP)
        lt.qmp_cmd(q, "stop")
        fb_addr = int(lt.qmp_cmd(q, "human-monitor-command",
                                 **{"command-line": f"xp /1wx {lt.GR3 + 0x0c:#x}"})["return"].split()[-1], 16)
        dump = args.shots / "fb.raw"
        lt.qmp_cmd(q, "pmemsave", val=fb_addr, size=W * H * 2, filename=str(dump))
        lt.qmp_cmd(q, "cont")
        q.close()
        raw = dump.read_bytes()
        dump.unlink()
        px = lambda x, y: struct.unpack_from("<H", raw, (y * W + x) * 2)[0]

        n = i32(app["g_n_lines"])
        lines = []
        for i in range(n):
            font, size, x, y, color, _pad, _text, width = struct.unpack_from(
                "<iiiiHHIi", emu.read(app["g_lines"] + i * LINE_SIZE, LINE_SIZE))
            asc, lh = i32(app["g_ascent"] + 4 * i), i32(app["g_line_height"] + 4 * i)
            lines.append(dict(font=font, px=size, x=x, y=y, color=color, width=width, asc=asc, lh=lh))

        boxes = []
        for i, ln in enumerate(lines):
            x0, y0 = ln["x"], ln["y"]
            # Anti-aliased edges may reach a pixel or two past the advance, and descenders below
            # the line height (ascent and descent are each rounded outwards).
            box = (max(0, x0 - 2), y0, min(W, x0 + ln["width"] + 2),
                   min(H, y0 + ln["lh"] + ln["px"] // 4))
            boxes.append(box)
            solid = aa = 0
            cols, rows = [], []
            for yy in range(box[1], box[3]):
                for xx in range(box[0], box[2]):
                    p = px(xx, yy)
                    if p == ln["color"]:
                        solid += 1
                    elif between(p, BG, ln["color"]):
                        aa += 1
                    else:
                        continue
                    cols.append(xx)
                    rows.append(yy)
            ln.update(solid=solid, aa=aa)
            check(solid > 5 * ln["px"] and aa > 5 * ln["px"],
                  f"line {i} ({ln['px']} px, font {ln['font']}): {solid} solid and {aa} anti-aliased "
                  f"pixels in its colour")
            left, right = min(cols), max(cols)
            check(x0 - 1 <= left <= x0 + ln["px"] // 3,
                  f"  ...ink starts at x={left}, where it was drawn ({x0})")
            check(x0 + ln["width"] - ln["px"] // 2 <= right <= x0 + ln["width"] + 1,
                  f"  ...and ends at x={right}, within hb_ttf_width() = {ln['width']}")
            ln["ink_top"], ln["ink_bottom"] = min(rows), max(rows)

        # Size: the ink's height above the baseline scales with the pixel size. Lines 0 and 1 are
        # the same font at 32 and 18 px, both reaching ascender height ('H', 'l' / 'T', 'd').
        h32 = lines[0]["y"] + lines[0]["asc"] - lines[0]["ink_top"]
        h18 = lines[1]["y"] + lines[1]["asc"] - lines[1]["ink_top"]
        check(abs(h32 / h18 - 32 / 18) < 0.15, f"above the baseline, 32 px ink is {h32} px tall and "
              f"18 px ink {h18}: ratio {h32 / h18:.2f} (32/18 = {32 / 18:.2f})")
        check(lines[0]["asc"] > lines[1]["asc"] and lines[0]["lh"] > lines[1]["lh"],
              f"metrics scale too: ascent {lines[0]['asc']}/{lines[1]['asc']}, "
              f"line height {lines[0]['lh']}/{lines[1]['lh']}")

        m_ud, m_half = (i32(app["g_widths_m"] + 4 * f) for f in (0, 1))
        i_ud, i_half = (i32(app["g_widths_i"] + 4 * f) for f in (0, 1))
        check(m_half == i_half == 4 * 9, f"half-width font at 18 px: MMMM = {m_half}, iiii = "
              f"{i_half} (4 x 9 px)")
        check(m_ud > 2 * i_ud, f"proportional font: MMMM = {m_ud} px, iiii = {i_ud} px")
        check(lines[2]["width"] == 10 * 24, f"\"14.074.000\" at 48 px half-width is "
              f"{lines[2]['width']} px (10 x 24)")

        stray = []
        keep = boxes + [EXIT_BOX, BUILTIN_BOX]
        for yy in range(H):
            for xx in range(W):
                if any(b[0] <= xx < b[2] and b[1] <= yy < b[3] for b in keep):
                    continue
                if px(xx, yy) != BG:
                    stray.append((xx, yy))
        check(not stray, f"nothing drawn outside the laid-out lines ({len(stray)} stray pixels"
              + (f", x {min(p[0] for p in stray)}..{max(p[0] for p in stray)}, "
                 f"y {min(p[1] for p in stray)}..{max(p[1] for p in stray)})" if stray else ")"))

        first, cached = emu.word(app["g_ms_first"]), emu.word(app["g_ms_cached"])
        print(f"     drawing all the text: {first} ms rendering glyphs, {cached} ms from the cache "
              f"(guest clock)")
        check(cached < first, "the glyph cache makes a redraw faster")

        f0, t0 = emu.word(app["g_frames"]), emu.gnow()
        emu.gsleep(2.0)
        fps = (emu.word(app["g_frames"]) - f0) / (emu.gnow() - t0)
        print(f"     {fps:.1f} frames/s redrawing all five lines each frame (guest clock)")
        check(fps > 2, "redraw loop running")

        emu.touch(456, 24, 0)                   # the X
        emu.expect(lambda: lt.overlay_gone(emu, api),
                   "exit: GR3 back to read-off / LOWER, grab released, app gone")
        emu.gsleep(0.5)
        emu.shot("2-exit")
        check(emu.read(app["g_app_done"], 1)[0] == 1, "main() returned")
        before, after = emu.word(app["g_heap_before"]), emu.word(app["g_heap_after"])
        check(before == after, f"heap back to {before} free bytes after closing the fonts ({after})")
        check(emu.read(lt.CURRENT_SCREEN, 1)[0] == 0x63, "back on the picker")
        print("ALL PASS")
    finally:
        proc.terminate()
        proc.wait()


if __name__ == "__main__":
    main()
