# Display: putting pixels on screen

Two layers exist, at very different levels of sophistication — the research question for a first app is
mainly "how much of the heavy one can be skipped." See `app-requirements.md`'s App 2/3 for the per-app
framing.

All addresses below verified against the live Ghidra project (`body.bin`) 2026-08-30.

## ✅ Available in the SDK now: a full-screen canvas (2026-09-25)

`hb_gfx_open()` / `hb_gfx_present()` / `hb_gfx_close()` (`sdk/include/hb/gfx.h`) give an app a
double-buffered 480×272 RGB565 canvas on VDC5 plane GR3, on top of the firmware's own GR2 UI,
plus software clear/rect/line/triangle and `hb_text()` in a built-in 5×7 font at any integer
scale. Text in the radio's own TrueType fonts is in the next section. It's live-tested in the emulator with
`sdk/examples/cube/` at 30 frames/s and `sdk/examples/minesweeper/`. Mechanism: `sdk/loader/README.md`, "Graphics and input";
register facts: `notes/display-vdc5.md`. An app with the canvas doesn't need the icon-blit or
OpenVG paths below; those questions stay open for anyone wanting to draw *into* the radio's own
UI (which is GR2 at `0x20974fe0`).

## ✅ Available in the SDK now: text in the radio's own fonts (2026-11-23)

`hb_ttf_open(font, px)` / `hb_ttf_text()` / `hb_ttf_width()` / `hb_ttf_close()` (`sdk/include/hb/ttf.h`)
draw UTF-8 text, anti-aliased, at any pixel size (6–200) and colour, into the canvas above, in
either of the radio's fonts: `HB_TTF_UD` (Icom's proportional "ICOMp_UD_Medium_JP", 635 code
points: ASCII, a few symbols, the kana and kanji of the Japanese menus) or `HB_TTF_UD_HALF`
(Iwata's half-width "IWA-UD Gothic display M", 163: ASCII and half-width katakana). Live-tested in
the emulator by `sdk/examples/ttf-hello/test_emu.py`. The SDK holds no font data: everything is
read and rendered at run time by the firmware's own code.

**What the firmware does.** Its text stack is font file → FreeType 2.4.4 outline → OpenVG path →
GPU. The glue layer names itself in its error strings, `TxtRender_FT2_*` (FreeType calls,
`0x2007ab98`–`0x2007b24c`), `TxtRender_cv_getTrueTypePath` (outline → path) and
`TxtRender_VG_*` (`vgCreateFont`/`vgCreatePath`/`vgCreateImage`); each error string names the
FreeType call it follows, which is how the entry points in `hb/firmware.h` were identified.
FreeType's version comes from `FT_New_Library` (2/4/4 at library+0x0c). Its default module table
(`0x203444cc`) has truetype, sfnt, smooth, autofitter and the rest. The fonts' base and size are
left at `0x2039039c` (two `{base, size}` pairs; in 1.42 they point at XIP flash, `0x18210004` and
`0x18240004`), and the loader at `0x200ae284` passes them to `FT_New_Memory_Face`.

**The route the SDK takes, and why it's safe.** The four candidates, as found:

1. *Glyph outlines into the canvas* — taken, and better than planned: FreeType's own smooth
   rasteriser is linked in, so no SDK rasteriser was needed. The runtime builds a private
   `FT_Library` (`FT_New_Library` with an `FT_Memory` over `hb_malloc`, then
   `FT_Add_Default_Modules`), opens the fonts in place as memory faces, loads glyphs with
   `FT_LOAD_RENDER | NO_HINTING | NO_BITMAP` (the firmware's own flags are `NO_HINTING |
   NO_BITMAP`), and blends the 8-bit coverage into the canvas. Safe because nothing mutable is
   shared with the firmware's renderer: FreeType keeps all state in the library and its faces
   (the 16 KB raster pool, the TrueType driver's context, glyph slots), ours never touches the
   firmware's heap (`FT_Init_FreeType` is deliberately not used: its `FT_New_Memory` calls the
   firmware's malloc), and a scan of FreeType's ARM code (`0x200f2f00`–`0x200fd778`,
   `0x20100f00`–`0x20146000`) for literal pointers into RAM finds one, a constant table at
   `0x203909e4` that is only read. The calls run on the UI thread inside the app's coroutine,
   like every SDK call; the font bytes are read-only flash.
2. *Firmware draws for us* — not taken. Its string drawing ends in OpenVG on
   `ui_graphics_lifecycle_task`'s EGL context, so it would have to be queued into that task's
   frame loop, which we don't own.
3. *A rendered glyph cache* — the firmware has none to borrow: glyphs become OpenVG paths/images
   inside the GPU driver. The SDK keeps its own small cache instead (ASCII, per `hb_ttf`).
4. *OpenVG from the app task* — not taken; see the next section.

**Limits.** Size 6–200 px, any RGB565 colour, blended over the canvas (no background box). No
kerning, no hinting (as the firmware), no bold/italic. A missing character draws the font's
empty `.notdef`. Cost, measured in the emulator: the first open about 29 KB of heap, each further
`hb_ttf` 6–9 KB, each cached character about px²/2 bytes; all freed on close (the test checks the
heap returns exactly). Speed in the emulator (`--icount off`, guest clock, not a hardware
figure): the example's five lines take 25 ms with every glyph rendered, 5 ms from the cache; the
app redraws them at about 27 frames/s. Stack: about 1.3 KB of the app's 16 KB. Firmware 1.42
only, like the rest of `hb/firmware.h`.

**Not yet known.** Speed on real hardware. Whether the TrueType hinting path (unused) or the
other font drivers have static state (the scan says no; only the paths the SDK uses were run).

## ✅ Available in the SDK now: firmware popup dialogs (2026-09-25)

`ui_message_box(text)` (`sdk/include/hb/app.h`) shows the radio's own popup dialog with up to 6
lines of text and an OK button, and blocks until it's dismissed. It's live-tested in
`sdk/examples/hello-gui/`. It borrows stock dialog item `0x66`; the mechanism is in
`notes/ui-menu.md`, "Popup message dialogs". YES/NO and two-button dialogs use the same
machinery (item type 2, both callbacks) and aren't wrapped yet.

## ✅ The simple path: icon blitting

**`icon_blit_by_id_v1`** (`0x200ae4d4`, verified) / **`icon_blit_by_id_v2`** (`0x200b0294`, verified, adds
x/y scale params) blit a pre-formatted bitmap to screen. Both bounds-check the icon ID against `708`
before dispatching into an internal 2D command-queue blitter (`notes/bitmaps.md`).

**`g_icon_table`** (`0x20335234`, verified) — 708-entry pointer array, each entry pointing at a 32-byte
header immediately followed by that icon's pixel data:

```
+0x00  ?
+0x04  u32 data_offset   (always 0x20 — header size; data starts right after)
+0x08  ?
+0x0c  u16 width
+0x0e  u16 height
+0x10..0x1f  ?
+data_offset  pixel data, BGRA8888, row stride = ((width+3)>>2)<<4
```

319 unique icons back the 708 table slots; 150 of 319 are individually identified in
`notes/icon_table.csv`. An app doesn't need to use an existing icon — a hand-built bitmap in this exact
format (32-byte header + BGRA8888 pixel data, padded-stride) works too, per `notes/bitmaps.md`'s
consumer analysis. This is the fastest realistic path to pixels on screen — a Tetris-style board can
plausibly be built entirely from small solid-color synthesized icons (`app-requirements.md`'s App 3),
sidestepping the heavier stack below entirely.

## 🔎 Open: which buffer does the blit actually write into?

**Not yet confirmed** — is it the live on-screen EGL window surface (blit shows up immediately), the
960×552 off-screen pixmap (which has *no* confirmed path to the display at all — see the next section),
or some other intermediate buffer? This is flagged in `app-requirements.md` as the single most valuable
next fact for the whole display/graphics SDK area — nothing else here is more load-bearing.

## ✅ The real stack: EGL + OpenVG

**`graphics_stack_startup_egl_openvg`** (`0x20079240`, verified) brings up a genuine EGL+OpenVG context at
boot, called from **`ui_graphics_lifecycle_task`** (`0x2007ef5c`, verified) as that task's first action.
Creates a real 480×272 on-screen window surface (the actual touchscreen resolution) plus a 960×552
off-screen pixmap surface (exactly 2× the window — purpose, supersampled render target vs. tiled canvas,
not confirmed). Confirms pixels-on-screen is achievable via a real, standard graphics API in principle —
but see the two open questions below before planning to use it directly.

## 🔎 Open: is the EGL/OpenVG context safely shareable with a second task?

Whether a new task can call real Khronos-shaped API calls (`eglCreateWindowSurface`, `vgDrawPath`, etc.)
into the already-running context, or whether it's effectively owned/private to `ui_graphics_lifecycle_task`
and not safely shareable, has not been settled: the 2026-11-23 text work avoided the question rather
than answering it (EGL's current context is per-thread state in the Khronos model, and no lock
around the firmware's OpenVG use was looked for). Text no longer needs it (section above). The library's own exported function table/addresses
haven't been catalogued either — this whole path needs real investigation before it's usable by an app,
unlike the icon-blit path above.

## ✅ The VDC5 display controller (2026-09-25)

Plane layout, the UI framebuffer's base/format/stride and the register recipe are in
`notes/display-vdc5.md`. (This section previously read "unresearched".)

## Also confirmed, not yet connected to a display API

`native_show_window_multi_display` genuinely supports attaching a window to multiple simultaneous displays
via a runtime bitmask — real evidence of planned multi-display support (`notes/kernel-rtos.md`), though
whether more than one display is ever actually active needs live hardware to settle, not more static
reading.
