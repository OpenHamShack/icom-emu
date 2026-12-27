# Changing the IC-7300's start-up logo

The first real firmware patch: the red-ring "ICOM" wordmark on the power-on splash replaced by
an image of your own, installed through the radio's own SD-card firmware update. It is built
for v1.42 and refuses any other version.

```
emu/.venv/bin/python3 machines/ic7300/patches/make_logo_patch.py --text GM4BRI --keep-ring
emu/.venv/bin/python3 machines/ic7300/patches/make_logo_patch.py --image mylogo.png
```

Each writes `private/ic7300/patched/7300_142-<name>.dat` from your stock
`private/ic7300/7300_142.dat` (or `$ICOM_FW_DIR`). Nothing Icom-derived goes into the repo:
the tools, the test and `machines/ic7300/patches/logo/gm4bri.png` (rendered from Liberation
Sans Bold) are ours; the firmware, the patched files and every screenshot stay outside it.

## Where the logo lives

Not vector paths, and not the 708-entry icon table. The splash logo is **three 8-bit alpha
masks in the container's chunk3**, the 11,244-byte region `notes/container-format.md` listed
as "purpose unidentified":

| # | Mask | Size | Stride | Flash (slot A) | Drawn at | Paint |
|---|---|---|---|---|---|---|
| 0 | red ring | 34 x 33 | 36 | `0x250004` | (150, 64) | `0xff0000ff`, red |
| 1 | "ICOM" | 154 x 44 | 156 | `0x2504a8` | (163, 99) | `0xffffffff`, white |
| 2 | "IC-7300" | 150 x 21 | 152 | `0x251f78` | (165, 165) | white, fading in |

They fill chunk3 exactly (1,188 + 6,864 + 3,192 = 11,244 bytes), which is why the region had
no other structure to find.

The evidence, from `body.bin` (based at `0x20005000`) and the emulator:

- `opening_screen_build_frame` (`0x20037c10`) only fills a small parameter block at
  `0x20403f64` (mode byte, MY CALL at `+8`, version text at `+0x12`); it draws nothing.
  Following the literal-pool references to that block's fields leads to `0x2009060c`
  (literals at `0x20090a24`/`0x20090a44`/`0x20090a48`), the splash renderer.
- The renderer calls `0x200ac53c(1, 0x313, n, colour, &pos)` three times, `n` = 0, 1, 2, with
  positions loaded by `mov r0, #imm` at `0x20090654`/`0x2009065c` (150, 64),
  `0x20090690`/`0x20090698` (163, 99) and `0x200906c4` (165, 165), and colours red, white,
  white, each with its alpha scaled by a fade byte (`0x2040376c+0x7fc`/`0x7fd`).
- `0x200ac53c` maps `n` through the byte table `0x203346e4` (0, 1, 2) and calls
  `0x200ae644`, which indexes a **three-entry** pointer table at `0x20335228` (just before
  `g_icon_table`, `0x20335234`) to image headers at `0x20328d34`, `0x20328d4c`,
  `0x20328d64`. Each header is six words; the code reads `+4` width, `+8` height and `+0x10`
  a pointer, uploads from pointer `+ 4` (or `+ 0x3f0004` when slot B is active, flag
  `0x20390398`), with stride `(width + 3) & ~3`.
- `0x200ae644` calls `vgCreateImage(0xb, w, h)` (format 11, `VG_A_8`), `vgImageSubData`,
  sets a solid paint to the colour, and sets `VG_IMAGE_MODE` (`0x1105`) to
  `VG_DRAW_IMAGE_MULTIPLY` (`0x1f01`) before drawing: the mask is the opacity, the paint is
  the colour.
- The header pointers are `0x18250000`, `0x182504a4`, `0x18251f74`: the SPIBSC XIP window at
  `0x18000000`, i.e. flash `0x250000`, which is container offset `0x25002c`, chunk3's size
  prefix. Decoding the three masks from chunk3 at those strides gives the ring, ICOM and
  IC-7300.
- Matching each decoded mask against an emulator frame of the held splash finds them at
  exactly (150, 64) and (163, 99), the immediates above, with zero error for the ring.
- `0x20335228` has one reference in the image (the literal at `0x200af1b0`, used by
  `0x200ae644`), and each header one (its table entry), so nothing else draws these masks.

So the colours come from code, not from the image. Whatever image you supply becomes a
one-colour mask, white unless the code is changed as well.

## What the patch changes

For `--text GM4BRI --keep-ring` (235 x 44 px):

| Where | Stock | Patched | Why |
|---|---|---|---|
| body `0x20328d50` (wordmark width) | 154 | 235 | new size |
| body `0x20328d54` (height) | 44 | 44 | unchanged here; set from the image |
| body `0x20328d5c` (pointer) | `0x182504a4` | `0x182464fc` | data now at flash `0x246500` |
| body `0x20090690` `mov r0, #x` | 163 | 123 | centred where ICOM was centred, (240, 121) |
| body `0x20090698` `mov r0, #y` | 99 | 99 | unchanged here; set from the image height |
| body `0x20090654` `mov r0, #x` (ring) | 150 | 110 | ring keeps its offset (-13, -35) from the wordmark |
| flash `0x246500`-`0x248d90` | zeros | the 10,384-byte mask | room the mask could not have in chunk3 |

Six bytes of code and data differ in the 3.7 MB body, and 10,384 bytes are added in flash.
Without `--keep-ring`, the ring's position is left alone and its 1,188 mask bytes in chunk3
are zeroed instead, so it draws nothing. "IC-7300", the version and the MY CALL line are
not touched.

**How room was made.** chunk3 is full, and ICOM's slot (6,864 bytes) is too small for six
characters at the same height. The new mask goes in **font2's slot slack**: the container
gives font2 a fixed 64 KiB slot (`0x24002c`-`0x25002c`), the font is 25,636 bytes, and the
39,896 bytes after it are zero. They are part of the blob the updater writes and the MD5
covers, and nothing reads them: the fonts are opened by their size prefix (`0x20062cec`).
The tool checks the slack is still all zero before using it, aligns the mask to 256 bytes,
and refuses an image that needs more than the room left (about 39 KB, for example 440 x 88).
The stock ICOM bytes stay where they were, unreferenced, so nothing else moves.

The body is recompressed and repacked by `tools/icom_fw` (as for jeskko's `9.99` test), which
recomputes the update MD5; `pack()` gained a `slot_edits` argument for the raw flash bytes,
which refuses edits outside the fonts/chunk3 region.

**Options considered.** Redrawing in place doesn't fit. Making the code draw an RGBA image
would allow colour, but it changes the routine all three masks share, which is far more
code to get wrong on a radio, for a feature nobody asked for. Changing the text is what
MY CALL already does, and it is not a logo.

## Making one with your own image

```
emu/.venv/bin/python3 machines/ic7300/patches/make_logo_patch.py --image IN.png \
    [--keep-ring] [--invert] [--height 44] [--max-width 440] [--pos X,Y] \
    [--preview preview.png] [--out OUT.dat]
```

- **Any image Pillow reads.** Opacity is brightness times alpha, so white on transparent and
  white on black both work as they look. Use `--invert` for a dark logo on a light
  background. Colour is ignored: it shows white.
- It is cropped to its content and scaled to `--height` (default 44, ICOM's height), or
  narrower if wider than `--max-width`, then centred where ICOM was. `--pos` places the
  top-left corner yourself. Keep the bottom above y = 160, or it overlaps "IC-7300".
- `--text CALL [--font F.ttf]` renders text instead (Liberation Sans Bold by default);
  `--save-image` keeps the rendered PNG.
- `--preview` draws the expected held splash, using the ring and IC-7300 from your own
  firmware, so it stays out of the repo too.
- It prints every edit, address by address, and refuses rather than guessing: any firmware
  but stock v1.42, an image that does not fit the screen or the free space, or a ring that
  would land off screen.

Then prove it in the emulator before going near a radio:

```
P=emu/.venv/bin/python3
$P machines/ic7300/tools/build_flash.py private/ic7300/patched/7300_142-mine.dat build/flash-mine.bin
systemd-run --user --scope -q -p MemoryMax=8G $P machines/ic7300/patches/capture_splash.py \
    build/flash-mine.bin shots/mine --seconds 20
```

and the whole real-radio route, below, with
`machines/ic7300/patches/rehearse_logo_update.py` (it takes a held-splash frame from each of
the stock and patched captures as references).

`machines/ic7300/patches/test_make_logo_patch.py` checks the tool by following the firmware's
own pointers through the patched container.

## Installing it on a radio

**Dump first.** Before any firmware write, take the JTAG dump in
[RECOVERY-IC7300.md](RECOVERY-IC7300.md) ("1. Dump first, always"), twice, and keep the
dumps and their `.sha256` files somewhere safe. It is the only way back if the update fails
part-way. Back up the EEPROM too if you can (same document).

Then, as for any Icom update (manual section 15):

1. Copy the patched file to the card as `IC-7300\7300_142.dat` (an 8.3 name; the browser
   lists files by name, and this is the one the rehearsal used). Leave no other `.dat` there,
   so you can't pick the wrong one.
2. MENU > SET > (page 2) SD Card > (page 2) Firmware Update. Agree (YES), decline the
   backup prompt or take it (NO was tested), pick `7300_142`, and hold YES until the "Checking the file" box appears (on the emulator anything from 1.5 to 5 s, depending on load; keep holding until it appears).
3. Leave it alone until the frequency screen is back: the update takes about a minute and the
   radio restarts by itself. The new splash shows on that restart.

To go back to the stock logo, run the same update with Icom's own `7300_142.dat`, or write
your dump back over JTAG (RECOVERY-IC7300.md, step 3).

## Rehearsed on the emulator

`rehearse_logo_update.py` runs that procedure end to end on the emulated radio, with QEMU's
gdbstub standing in for the JTAG probe and `-global rza1h-spibsc.save-file` as the flash chip:

| Step | Result (22 Nov 2026, GM4BRI with `--keep-ring`) |
|---|---|
| a. boot stock v1.42, film the splash | stock ICOM splash |
| b. `jtag_flash.py dump`, reboot | 8 MiB dump byte-identical to the chip that booted |
| c. SET > SD Card > Firmware Update, hold YES | "Checking the file", then "Updating MAIN CPU firmware" |
| d. the update and the watchdog restart | GM4BRI splash on the restart, then the main screen |
| e. the chip afterwards | slot B = the container's blob exactly; marker `SX3765 V1.00-003` set; slot A and the base loader unchanged, and the spibsc log shows **no erase below `0x400000`**: 38 erases, 37 x 64 KiB for slot B plus the marker sector |
| f. power cycle (fresh QEMU from the saved chip) | GM4BRI splash again |
| g. `jtag_flash.py write` the dump, `verify`, reboot | stock ICOM splash; chip equal to the dump (580 sectors rewritten in 15 s) |

Step d also proves the slot-B path: there the firmware reads the mask from
`0x18000000 + 0x646500` (the header pointer plus `0x3f0000`), not from slot A.

Before that, the fast path (`build_flash.py` the patched file, `capture_splash.py`) showed the
same splash, with the held frame identical to stock outside the logo band (x 110-358,
y 64-143), and `regress_boot.sh` run on the patched flash gave the stock main-screen hash,
so nothing after the splash changes.

Two things learnt doing it. Holding YES for jeskko's 1.5 s only greys the button on a
loaded emulator; it took up to 5 s, so the rehearsal holds until the screen moves on. And
the emulator writes flash at about 8 KiB/s here, so the update takes about five minutes
rather than the radio's one.

## Risks, plainly

- **The base loader.** Flash `0x0`-`0xffff` exists once; if it is damaged the radio is dark
  and only JTAG brings it back. The updater compares each chunk with flash and skips one that
  is unchanged (`notes/firmware-update.md`), and this patch never touches the container's
  base-loader bytes, so on a radio already running stock v1.42 the base loader should not
  be erased or written at all. The rehearsal confirms that for the emulator (no erase below
  `0x10000`). Icom's own updates don't rewrite it either: it is byte-identical in every release from
  1.12 to 1.42, and only moving to or from 1.11 changes it
  (`machines/ic7300/notes/firmware-versions-diff.md` §2). On a real radio this has not been watched, so treat the base loader as at risk
  and have the dump.
- **No checksum guards the logo at boot.** The only check is the update file's MD5, which
  covers the base loader, body, fonts and chunk3 (and so the logo and the slack), and which
  the tool recomputes. The base loader decompresses the body without verifying anything,
  and the splash code draws whatever the pointer reaches. A wrong pointer or size would show
  a garbled splash rather than refuse to boot (a pointer outside mapped flash could fault,
  which the tool's checks are there to prevent). With this patch in place the emulator's
  main screen is pixel-identical to stock (the `regress_boot.sh` hash).
- **The slot marker flips before the MD5 is compared** when the base loader changes
  (`notes/firmware-update.md`). With this patch it does not change, so the marker is written
  only after the checksum passes.
- **Untested on hardware.** Everything here ran on the emulator: the stock updater code,
  the emulated flash and SD card. Differences a real radio could show: its flash timing,
  a card or file name the browser handles differently, and the DSP/FPGA phases, which this
  update skips because those components are unchanged.
- **Version-locked.** Every address is v1.42's. On another version the tool refuses to run;
  it would need the same investigation repeated.
