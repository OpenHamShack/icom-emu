# FUNCTION toggles (ABI v6, IC-7300 1.42)

An app can declare up to ten toggles on a second FUNCTION page:

```c
#include "hb/app.h"

static volatile uint8_t lamp;
static void toggle(void) { lamp = !lamp; }
static void hold(void) { lamp = 0; }
HB_FUNC_TILE("LAMP", &lamp, toggle, hold);
```

Use the macro at file scope. The label holds at most 11 characters plus NUL; about seven
capitals fit. `state` points to a static `volatile uint8_t`: zero displays OFF, anything else
ON. The loader notices changes even when made by `main()`, and requests a redraw. `toggle`
is required. `hold` can be NULL, in which case a hold does nothing. A release before 200 UI
ticks (normally 0.8 seconds) calls `toggle`; reaching the threshold calls `hold` instead,
once, and releasing afterwards does not toggle.

Start the app from the picker or its optional `HB_MENU_TILE`. Its FUNCTION tiles appear
after `main()` first yields, and stay while it is resident. Keep `main()` alive with
`hb_yield()` or `hb_wait_until()`. The SDK has one resident app slot, so all ten toggles
belong to that app. Files on the card are never executed just because they declare a tile.
With no resident declarations, FUNCTION has its stock eleven zones and no page dots.

Callbacks run on the UI thread and the app's coroutine stack, inside the ordinary fault
guard. They can yield, wait, and call `ui_message_box()`. A callback interrupts a suspended
`hb_wait_until()` without completing that wait; its predicate remains in force afterwards.
Callbacks are serialized: while one is running, one further callback can be pending; taps
while that slot is full are ignored. Keep callbacks short for a responsive UI. Tiles require
the firmware's input path, so don't grab input while using them.

The graphics task reads only loader-owned copies of the labels and state. On exit or crash,
the loader removes the tiles, cancels any pending callback, restores page 1 and eleven touch
zones, and requests a redraw. Reopening FUNCTION always starts on page 1. Page 1's ten
handlers are passed through unchanged, including hold-to-settings. Other uses of those
commands, including physical keys, also keep their stock behavior.

`HB_FUNC_TILE` emits a 28-byte `HBF1` record: magic, `label[12]`, state pointer, toggle
pointer, hold pointer. Records follow the 16-byte app header and optional 16-byte `HBT1`
MENU record, before entry code. Keep declarations in one source file; they appear in macro
counter order (0–9). The linker rejects more than ten. The loader checks record bounds,
NUL termination, state addresses and callback addresses before publishing any tiles.

ABI v6 adds one callback mailbox at the end of `hb_loader_api`; rebuild ABI v5 apps for this
loader. MENU's record format is unchanged. Older loaders reject v6 app headers.

Build the example with:

```
python3 sdk/tools/build_app.py -o LAMP.BIN sdk/examples/function-lamp/main.c
```

Put it in `\homebrew`, start LAMP, open FUNCTION and tap the right dot. LAMP's button and
ON/OFF indicator follow the state byte; holding it resets the lamp and opens a popup. CLEAR
ends the app. The implementation and emulator coverage are described in
[ADDING-TO-MENUS.md](../docs/ADDING-TO-MENUS.md#3-a-tile-on-the-function-screen).
