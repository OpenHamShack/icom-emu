# `sdk/` — writing homebrew apps for the IC-7300

An app is a plain C program. You build it into a `NAME.BIN`, put it in `\homebrew\` on the SD
card, and start it from the **APPS** tile on page 2 of MENU (or **MENU > SET > SD Card >
Homebrew Apps**). An app can also have a tile of its own there. Behind them is a
one-time **loader firmware** (`loader/`): stock v1.40, v1.41 or v1.42 with a small loader appended, installed
once like any firmware update. After that, installing an app is just copying a file.

> **Emulator only so far.** None of this has run on a real radio. Read the warning in the
> top-level [README](../README.md#scope) before flashing anything: you need a verified way to
> re-flash a radio that no longer boots.

## Quick start (in the emulator)

After the one-time emulator setup in the top-level README (`qemu/setup.sh`, your own
`7300_142.dat` in `firmware/`), from the repo root:

```
D=scratch/homebrew; mkdir -p $D
python3 sdk/loader/build.py                                   # -> scratch/hb_loader_142.dat
python3 machines/ic7300/tools/build_flash.py scratch/hb_loader_142.dat $D/flash.bin
python3 sdk/tools/build_app.py -o $D/HELLO.BIN sdk/examples/hello-gui/main.c
python3 machines/ic7300/tools/build_sdcard.py -o $D/sdcard.img --size-mb 128
mmd   -i $D/sdcard.img@@1M ::homebrew
mcopy -i $D/sdcard.img@@1M $D/HELLO.BIN ::homebrew/
python3 machines/ic7300/tools/run_gui.py --no-pwrk --icount off --flash $D/flash.bin --sd $D/sdcard.img
```

In the window: MENU > SET > SD Card, page to **Homebrew Apps**, tap **HELLO**. Use
`--icount off` was once needed for anything touching the SD card (heavy mounts stalled under
`-icount`); the stall no longer reproduces (92 boots, machines/ic7300/tools/sd_mount_stress.py), so
shift=1 works too.

A minimal app:

```c
#include "hb/app.h"

int main(void)
{
    ui_message_box("Hello, world!");    /* the radio's own dialog; returns after OK */
    return 0;
}
```

## How an app runs

- `main()` runs on the radio's UI thread, but on its own 16 KB stack, as a coroutine. A blocking
  call (`ui_message_box()`, `hb_wait_until()`, `hb_yield()`) switches back to the firmware, which
  carries on normally, and resumes your code on a later UI loop pass. The radio keeps working while
  your app is up. Don't busy-wait: a loop that never yields freezes the UI.
- The image (code, data, bss, stack) may be up to 1 MB, plus a 448 KB heap. It lives in RAM the
  firmware never uses.
- When `main()` returns, the runtime puts everything back: the screen, input, the audio tap.
- The loader and an app must agree on the ABI version (`hb/abi.h`, currently v6). Rebuild apps
  when the loader changes.

## API

| Header | What it gives you |
|---|---|
| `hb/app.h` | `main()` conventions, `hb_yield()`, `hb_wait_until()`, `ui_message_box()` (firmware popup, up to 6 lines + OK), `HB_MENU_TILE("NAME")` (a tile of the app's own on MENU) |
| `hb/gfx.h` | A full-screen 480×272 RGB565 double-buffered canvas over the radio's UI: `hb_gfx_open/present/close`, `hb_clear`, `hb_fill_rect`, `hb_line`, `hb_fill_triangle`, `hb_text` (built-in 5×7 font, any integer scale) |
| `hb/ttf.h` | Text in the radio's own TrueType fonts, anti-aliased, any size and colour, UTF-8 (`hb_ttf_open/text/width/close`) |
| `hb/input.h` | Touch in screen pixels (`hb_touch_read`), front-panel keys (`hb_key_down`), a ms clock (`hb_millis`) and a monotonic 32 MHz one (`hb_clock32`, [`api/clock.md`](api/clock.md)) |
| `hb/heap.h` | `hb_malloc` / `hb_calloc` / `hb_realloc` / `hb_free` |
| `hb/audio.h` | Receive audio, 12 kHz mono int16, gap-filled (`hb_audio_open/read/close`) |
| `hb/tx.h` | Transmit: 8 kHz audio out through the radio's own voice-memory keyer, after the operator allows it on the radio's own popup, with the loader's interlocks (duration, watchdog, power ceiling, abort on any key or touch, exit and crash) ([`api/tx.md`](api/tx.md)) |
| `hb/math.h` | `hb_sinf`, `hb_cosf` (there is no libm) |
| `hb/abi.h`, `hb/firmware.h` | The loader ABI and the stock-firmware addresses the runtime uses (selected 1.40, 1.41 or 1.42 release) |

No libc beyond what `runtime/libc.c` provides. Build with `sdk/tools/build_app.py`, which needs
`arm-none-eabi-gcc` on `PATH`.

## Examples

| Example | Shows |
|---|---|
| [`hello-gui`](examples/hello-gui/) | The smallest app: one firmware dialog, and a MENU tile of its own |
| [`about-box`](examples/about-box/) | Two blocking dialogs in a row |
| [`cube`](examples/cube/) | The graphics canvas and touch: a spinning, shaded 3D cube |
| [`function-lamp`](examples/function-lamp/) | A resident FUNCTION toggle with a visible ON/OFF indicator and a yielding hold callback |
| [`minesweeper`](examples/minesweeper/) | A full touch game drawn as raw raster, with text and keys |
| [`sstv-rx`](examples/sstv-rx/) | The audio tap: a Scottie/Martin SSTV receiver |
| [`ttf-hello`](examples/ttf-hello/) | Text in the radio's own fonts, two fonts and three sizes |
| [`probe`](examples/probe/) | A read-only measurement app for a real radio: clocks, CPU load, RAM, audio, links, identity, over CI-V and to the SD card ([`docs/PROBE-IC7300.md`](../docs/PROBE-IC7300.md)) |
| [`tx-tone`](examples/tx-tone/) | Transmit: arm, then a one- or two-tone burst at 10 % power; the test proves every interlock |

`civ-hello-world`, `sd-card-app` and `homebrew-apps-menu` are the earlier proofs of concept the
loader replaced. They're kept for the record; don't start new work from them.

## Limits (today)

- Firmware **v1.40, v1.41 and v1.42**: build both loader and apps with `--fw RELEASE`
  (default 1.42 or `HB_FW`). The runtime rejects a different release.
- At most 14 apps in the picker; names are 8.3 (`SnakeGame.BIN` shows as `SNAKEG~1`).
- The dials aren't grabbed: while an app is up, turning them still tunes the radio.
- Real-hardware unknowns: cache maintenance before jumping into a freshly loaded app, frame rate,
  resistive-touch slop, audio block loss. See [`loader/README.md`](loader/README.md), "Open items".

## Docs

- [`loader/README.md`](loader/README.md) — the loader's patches, the app picker, the ABI, the
  coroutine runtime, graphics and input internals, the end-to-end emulator test, open items.
- [`docs/ADDING-TO-MENUS.md`](docs/ADDING-TO-MENUS.md) — how to add an entry to the radio's own
  menus (a SET list row, a MENU tile, a FUNCTION tile): how each is built from firmware tables,
  what to patch and why it is safe, finding the addresses in another release, testing, pitfalls.
- [`api/`](api/) — per-subsystem reference (task model, CI-V, display, input, clock, filesystem,
  audio, transmit, settings), each backed by the RE notes in `../notes/`.
- [`app-requirements.md`](app-requirements.md), [`roadmap.md`](roadmap.md),
  [`app-loader-design.md`](app-loader-design.md), [`sstv-app-design.md`](sstv-app-design.md) —
  design and planning.
- [`README-history.md`](README-history.md) — how the SDK came together.

`sdk/` is the forward-looking half of the project: design decisions and plans live here, while
confirmed facts about the stock firmware belong in `../notes/` (and get cited from here). When RE
work in `notes/` answers one of the open questions in `app-requirements.md` or `roadmap.md`,
update the `sdk/` doc at the same time.
