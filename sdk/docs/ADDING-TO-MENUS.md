# Adding entries to the IC-7300's own menus

The IC-7300's touch screen has three kinds of menu, and the homebrew loader extends all
three:

| Menu | What it looks like | Added by the loader | How |
|---|---|---|---|
| A **SET list** | MENU > SET > SD Card and every list under SET: rows of text, four to a page | **Homebrew Apps** row in SD Card | data only |
| The **MENU** screen | two pages of ten picture tiles (SCOPE, AUDIO, VOICE, ... SET) | **APPS** tile, plus a tile per app that asks for one | tap: data; label: one code hook |
| The **FUNCTION** screen | ten switch tiles (P.AMP/ATT, AGC, NOTCH, NB, ...): tap toggles, hold opens settings | up to ten resident-app toggles on page 2 | `HB_FUNC_TILE()`; route B below |

This guide explains how each menu is built from the firmware's tables, what to patch to add an
entry, why that is safe, how to find the same places in another firmware release, and how to
test the result in the emulator. Every step has been done for real on firmware 1.42, in the
emulator; nothing here has run on a radio yet.

The trace behind it is in [`notes/ui-menu.md`](../../notes/ui-menu.md) ("The SET-style
settings-list engine" and "Tile screens: MENU and FUNCTION"). The code is
[`sdk/loader/`](../loader/): `build.py` makes the patches, `loader.c` holds the code they point at.

> **Untested on real hardware.** Before you flash anything built this way, read the warning in
> the top-level [README](../../README.md#scope) and prepare a way to recover a radio that no
> longer boots.

## Ground rules

These apply to all three menus, and the rest of the guide leans on them.

**Data before code.** The firmware runs entirely from RAM, and most of its menus are driven by
tables: a list of rows, a table of touch zones, a table of command handlers. Changing a count,
a pointer or a record in a table changes what the menu does without touching an instruction.
That is the safest kind of patch: the firmware's own code does all the work, exactly as it does
for its own entries. Where a menu is drawn by code instead of from a table, there is no data
to change, and the patch has to be a code hook. Keep those to the one mechanism the loader
already uses: retarget a single `bl` (or a single handler pointer) at a function in the
appended loader, which does the stock work first and then adds to it.

**Check before you write.** `build.py` reads every word it is about to replace and refuses to
build unless it holds the stock value. That is what stops a patch for 1.42 from being applied
to some other release, where the same address holds something else.

**Padding must be proven free.** New records that have to sit next to a stock table (a
settings catalog record, which is found by index) go in padding. "Free" means three things,
and all three must hold:
1. the bytes are zero;
2. no word anywhere in the image points into them (`find_menu_tables.py` checks this);
3. they are past the end of every table, not inside one that happens to hold zeros. 1.42 has a
   trap here: the zero run after the settings registry runs 8 bytes into
   `g_text_entry_field_table` (`0x201998cc`), whose first record starts with zero fields. Rule
   2 is what catches it.

Anything that can live anywhere (a list a pointer leads to, a label, code) goes in the appended
loader instead, at `0x20600000`, which keeps the padding for what must be there.

**Know which thread you are on.** Menu actions and touch handling run on the UI thread
(`main_idle_loop`), the same thread as the loader's idle hook, so they may call the SD-card
file RPCs and the app runtime. The MENU and FUNCTION drawing runs on the **graphics task**:
code you hook in there must only draw, and anything it reads that the UI thread writes must be
published safely (the loader double-buffers its tile list and swaps one pointer).

## 1. A row in a SET list

*Done by the loader: SET > SD Card > Homebrew Apps.*

### How a SET list is built

Three tables, all data (`notes/ui-menu.md`, "The SET-style settings-list engine"):

1. The **operating-mode table** (`0x2019add4`, 24-byte records, index `screen - 0x13`) gives
   each list screen a **category** at `+4`. SD CARD is screen `0x2f`, category `0x18`.
2. **`g_settings_category_registry`** (`0x201993e0`, 12-byte records `{count, list, flags}`)
   gives each category its rows: `list` points at `count` 4-byte entries `{u8 type, u8 pad,
   u16 val}`. Type 1 opens screen `val`, type 2 edits setting `val`, type 3 is **catalog item**
   `val`.
3. **`g_settings_item_catalog`** (`0x2018ed48`, 20-byte records `{action, query, flags, en,
   jp}`) holds each type-3 row's label and the function a tap calls (with no arguments; it
   reads the row from `*(u16 *)0x20390222`).

When the screen opens, `settings_list_builder` copies `count` rows from `list`. There is no
terminator and no hard-coded row count anywhere else: the count is the only limit.

### Steps

1. **Pick a free catalog index** whose record lands in proven-free padding. In 1.42 that is
   `0x881` (`0x2018ed48 + 0x881 × 20 = 0x2019975c`, inside the gap after the registry).
2. **Write the record** there: `{your action, query 0, flags 0x00010700, label, label}`. The
   flags are the stock Format row's (a plain label). A NULL query means always selectable.
3. **Copy the category's list** somewhere (padding, or the loader) and append `3 | index << 16`.
4. **Point the registry entry at the copy and add one to its count.** For SD CARD that is the
   12 bytes at `0x20199500`: `8, 0x201990bc` becomes `9, <copy>`.

That is the whole patch: two words of the registry, a list and a 20-byte record. The firmware
pages, renders, scrolls and taps the new row with its own code.

### Why it is safe, and what to watch

- Nothing the stock firmware reads changes except the one category it was told about.
- **Index truncation:** one consumer (`FUN_2003fd6c`) reads a type-3 `val` as a byte. For
  `0x881` that is `0x81`, which lands on a blank catalog record in 1.42. Check again for any
  index above `0xff` in another release.
- **The saved cursor is in EEPROM.** Each category's last cursor position is kept in region 2 of
  the EEPROM, so it survives a reflash back to stock. Stock clamps it to the category's row
  count, so a cursor on the removed ninth row is harmless, but it is a lasting side effect.
- **The visibility filter** (`settings_item_diode_region_gate`) can hide catalog items 5 and 7, depending on the radio's regional version; don't use those indices.
- **There is no free list screen** for a list of your own: every category belongs to a screen,
  and both screen tables run straight into other data. The loader borrows PLAYER SET (screen
  `0x63`) while its picker is up and restores its rows, title and saved cursor afterwards
  ([`sdk/loader/README.md`](../loader/README.md), "The app picker").

## 2. A tile on the MENU screen

*Done by the loader: APPS, and a tile for each app that declares `HB_MENU_TILE()`.*

### How MENU is built

MENU is two pages of ten tiles. Page 2 has **eight empty tiles** before PRESET and SET, so
there is room without moving anything. MENU is not a screen id (the current-screen byte stays
0 while it is up), and it is built in two halves that work quite differently.

**The touch side is all tables.**

```
finger at (x, y)
  -> zone list (0x2019e2b4, 13 pointers to {u16 id; u16 x0, x1, y0, y1})     zone 0xe8..0xf4
  -> g_touch_zone_command_table[zone] (0x2019d530, {u16 command, u8 slot, u8 hold})
       tiles 0xe8..0xf1 -> command 0x37, slot 0..9 (the same zones on both pages)
       dots 0xf2/0xf3   -> command 0x38, slot 0/1; back 0xf4 -> command 0x1f
  -> g_system_command_table (0x2018d9e0, 279 x {id, handler}): 0x37 -> 0x20034564
  -> the tile handler: beep; switch (page, slot); push_or_hold_arm(action, action, 0x25, 0)
```

The handler reads the page from `*(u8 *)0x203de193` (0 or 1) and the slot from
`*(u8 *)0x203901f2`. On page 2, slots 0–7 return 0: tapping an empty tile does nothing.
`push_or_hold_arm` (`0x2002fd44`) makes the action run when the finger lifts, which is why
every tile acts on release.

**The drawing is code.** A switch around `0x20080600` calls `menu_screen_draw`
(`0x20083568`) from `0x2008068c`. That function draws every part (title, each tile, the page
dots, back) with straight-line code whose part and picture ids are immediates in the
instructions. A tile is a background, then either a 90×90 picture whose label is baked into
Icom's artwork (`notes/bitmaps.md`, icons 221–232) or, on page 2, an empty three-slice button.
It redraws a tile only when the whole screen is redrawn (`*(u8 *)0x20390652` bit 0) or the
cursor moved (`0x20403f64[2] != 0x20408db0[2]`).

### Why the label cannot be data

The obvious data-only routes are all closed:
- there is no table of tiles to add a record to;
- the empty tiles' pictures (`0xd2`, `0xd1`, `0xd3`) are shared by all eight, so remapping them
  would relabel every empty tile at once;
- the icon table has 708 slots in two banks of 354 (one per display type), and every one is
  referenced, so a new picture has no id to live at.

So the label needs one code hook. The tap does not.

### Steps

1. **Choose a slot**: page 2, slots 0–7 (parts `0x14f`–`0x156`, zones `0xe8`–`0xef`).
2. **The tap (data):** replace command `0x37`'s handler pointer in `g_system_command_table`
   (the word at `0x2018db9c`, stock `0x20034564`) with your handler. It must:
   - take the tap only when it is yours: page 2 (`*(u8 *)0x203de193 == 1`), your slot;
   - otherwise call the stock handler and return its result, so every other tile is untouched;
   - for your tile, do what the stock cases do: beep (`0x2002fedc`), remember the slot (the
     push-or-hold record does not carry it), `push_or_hold_arm(action, action, 0x25, 0)`, and
     return 1.
3. **The label (code hook):** retarget the switch's `bl menu_screen_draw` at `0x2008068c` to
   your draw function. It must:
   - note the redraw condition first (redraw-all bit, or cursor moved), using the same bytes
     the stock code tests;
   - call the stock `menu_screen_draw`;
   - if that redrew the tiles and page 2 is showing (`0x20403f64[1] == 2`), write your label with
     the firmware's own text call, `part_text(1, part, s, len, 1, 0x11, 0xc, {45, 50}, 1, 0)`
     (`0x200ac6e0`): font 1, 17 px, white, centred in the tile. That is FUNCTION's tile-name
     style, so the tile looks native.
4. **The action:** to open a screen from a tile, do what SET does: `menu_open_screen(screen)`
   (`0x20030d44`) closes MENU first, then opens the screen. A plain
   `operating_mode_change_dispatch` would leave MENU's state behind. EXIT then returns to the
   main screen, exactly as it does from SET.

In the loader these are `hb_menu_cmd`, `hb_menu_draw` and `tile_action` in `loader.c`, and
patches 5 and 6 in `build.py`.

### Per-app tiles

An app asks for a tile with one line:

```c
#include "hb/app.h"

HB_MENU_TILE("MINES");          /* up to 11 characters; about 7 capitals fit */
```

This places a 16-byte record `{"HBT1", label[12]}` straight after the app's 16-byte header. The
loader reads the first 32 bytes of each app in `\homebrew` (3 s after start-up, retried every 5 s
until the card answers, and again whenever the picker opens) and gives the first seven that
carry the record a tile each, after APPS, in file-name order. Tapping one starts the app as the
picker would; its dialogs or overlay appear over MENU, and MENU is redrawn when they go.

The record needed no ABI version bump. Without it, offset 16 is the first instruction of
`_hb_start` (`ldr r1, =__bss_start`), which can never read `HBT1`, and a loader from before
tiles never reads past the header.

### Why it is safe

- **One handler pointer and one `bl`** change. Every tap that isn't on one of our tiles reaches
  the stock handler with nothing changed, and the stock draw runs in full before we add a label.
- **No padding is used.** The label, the tile list and the code live in the appended loader.
- **Text is drawn only when the tile under it was redrawn.** Text drawn again over itself would
  thicken its anti-aliased edges; mirroring the stock test prevents it.
- **The draw hook runs on the graphics task.** It reads only the published tile list (the
  scanner fills the other copy, then swaps one pointer) and does no file I/O.

## 3. A tile on the FUNCTION screen

*Done for firmware 1.42 (loader ABI v6): route B, a second page, with up to ten resident-app toggles.*

### How FUNCTION is built

The same machinery as MENU, one level down:

- **Zones** `0x2019e2e8` (11): tiles `0xf5`–`0xfe`, back `0xff`.
- **Commands**: each tile has its **own** command, in tile order `0x4d` P.AMP/ATT, `0x4e` AGC,
  `0x34` NOTCH, `0x24` NB, `0x26` NR, `0x53` IP+, `0x08` VOX, `0x50` COMP, `0x51` TBW, `0x0b`
  MONI. These are touch-specific: the physical NB key is `0x23`, not `0x24`.
- **Tap and hold**: each handler beeps and arms `push_or_hold_arm(toggle, open_settings,
  0xc8, 0)`. NB's (`0x24` → `0x200309b4(1)`) toggles with `0x20030944` and opens NB's
  settings with `0x200308f4` after 200 UI ticks (0.8 s). That is the whole "tap toggles, hold
  opens settings" behaviour: two function pointers and a threshold.
- **Drawing**: `function_screen_draw` (`0x20083f44`), called from `0x200806a0` in the same switch
  as MENU. Each tile is an on/off three-slice button (`0x200ada58`, picture chosen by state),
  then its name (`part_text`, 17 px at (45, 26), white when on, grey `0x19` when off) and its
  value (14 px at (45, 69)).

### What is missing: a slot

All ten tiles are used and there is one page: no page dots, no page command, no empty tile.
An app tile therefore needs one of two things.

**A. Share an existing tile.** Possible by data alone for the tap (replace one command's handler
pointer), but it takes a function away from the radio, and it would need care: the handler
pointer you replace may be reached from more than FUNCTION. Not recommended.

**B. A second page — implemented.**

1. **Zones (data):** `0x2019d4d8` is an eight-byte `{list, count}` descriptor, entry 5 of
   the table at `0x2019d4b0`, rather than entry 5 of a pointer-only array. It points at
   `g_func_zones` in the loader, whose first eleven pointers match stock exactly. Its count
   stays eleven until a resident app declares valid toggles, then becomes thirteen. The two
   extra zones copy MENU's dot geometry, with ids `0x16e`/`0x171`. Their previously zero
   command entries at `0x2019dae8`/`0x2019daf4` now select command `0x38`, slots 0/1. Both
   are inside the existing 451-entry table, ending at `0x2019dc3c`; the builder checks them.
2. **Page state and dots (code):** command `0x38`'s pointer at `0x2018dba4` selects
   `hb_func_page_cmd`. On MENU it calls the original `0x20034688`; on FUNCTION it updates
   `g_func_page`, arms the stock non-NULL release no-op (`0x2002ed94`) like MENU's dots, and sets bit 6 of `0x203902d7` to
   request a redraw. Reopening FUNCTION starts on page 1. Dots use pictures `0x15f`/`0x160`
   in parts `0x15a`/`0x15b`, with frame `0x15e` marking the selected page.
3. **Taps and holds (ten handler pointers):** the wrappers select the resident app's slot
   only on FUNCTION page 2. Every page-1 command and every other caller reaches its original
   handler. Page-2 taps arm the loader's toggle/hold dispatch at 200 UI ticks; empty slots
   consume the gesture too. The runtime executes callbacks on the UI thread and app stack,
   inside the fault guard. They may yield or open dialogs without completing main's pending
   `hb_wait_until()`.
4. **Drawing (one code hook):** `0x200806a0` calls `hb_func_draw`, which calls the stock
   `function_screen_draw` first. On page 2 it clears and covers all ten tiles with native
   on/off buttons, labels and ON/OFF values. **FUNCTION differs from MENU:** individual
   radio-state bytes trigger tile redraws, and the cursor is at `+0x23`, not `+2`.
   The hook compares the full `0x24`-byte draw state with the previous frame **before**
   stock draws, as well as the loader page and snapshot generation. Thus a physical NB
   key redraw cannot reveal the stock NB tile on page 2. The drawer takes a short atomic
   copy of loader-owned labels/states; it never follows app pointers or calls app code.
5. **App side:** use `HB_FUNC_TILE` at file scope, optionally alongside `HB_MENU_TILE`:

   ```c
   static volatile uint8_t lamp;
   static void toggle(void) { lamp = !lamp; }
   static void hold(void) { lamp = 0; }
   HB_FUNC_TILE("LAMP", &lamp, toggle, hold);
   ```

   This emits a 28-byte `HBF1` record after the header and optional MENU record. Up to ten
   belong to the single resident app. They become active after main first yields and are
   removed on return or fault. With no declarations the stock eleven touch zones and
   rendering remain in force, with no dots. See [the API](../api/function-tiles.md) for
   record layout, callback lifetime, ordering and ABI compatibility, and
   [function-lamp](../examples/function-lamp/) for a yielding callback and visible indicator.

**Validation.** `sdk/loader/test_function_tiles.py` drives the real touch/key paths and checks
NB and AGC taps/holds on page 1, both dots, every app slot, UI-task/app-stack callbacks,
yielding dialogs, state redraws, physical-NB redraw coverage, teardown, and pixel equality
with stock when there are no declarations (including a resident app without records).
It is included in `sdk/tools/test_sdk_emu.sh` as `function-tiles` and `function-noapp`. Five full SDK runs (16/16 each) and the stock
boot regression passed on the build host on 25 Nov 2026.

The initial test's two failures were harness errors: MENU does not open over the picker's
SET list; EXIT must walk picker → SD CARD → SET → main first. The example uses CLEAR to
stop so EXIT remains available for navigation. Also the armed-action flag is bit 7 of
`0x203901f3`, **not** the redraw flags at `0x203902d7`. Holds wait for that flag, the expected
callback and threshold, then the callback's observable effect, before releasing the finger. The recovered implementation also passed NULL for a dot's
release action. Unlike stock's no-op, NULL leaves the gesture armed and suppresses the next
touch; the handler now uses the stock no-op, and each dot test asserts disarming.

## Finding the addresses in another release

Every address above is for 1.42. [`sdk/tools/find_menu_tables.py`](../tools/find_menu_tables.py)
finds them all again from anchors that don't move between releases, and says which anchor it
used:

```
python3 sdk/tools/find_menu_tables.py private/ic7300/7300_141.dat
python3 sdk/tools/find_menu_tables.py --check        # 1.42: must print "all match 1.42"
```

| Item | Anchor |
|---|---|
| settings catalog | the record whose English label is "Firmware Update" (item 18) |
| screen descriptors | SD CARD's `{"SD CARD", "\x06SD Card"}` pair (screen `0x2f`) |
| settings registry | the `{8, list}` entry whose list's sixth row is `(3, 18)` (category `0x18`) |
| padding gap | the zero run after the registry, cut at the first address any word points at |
| touch zone → command table | MENU's run: ten `{0x37, slot 0..9}` then `{0x38, 0..1}` |
| MENU zone list | the pointer to the record `{0xe8, 7, 96, 33, 122}` |
| command table | four records with ids `0x36`..`0x39` in a row |
| MENU tile handler, beep, page and slot bytes | command `0x37`'s handler; its first `bl`; its first two literals |
| push-or-hold, open-screen | the tile case before the handler: `mov r2, #0x25` then `bl`; its action's `bl` |
| MENU draw function and its call | the instructions `mov r2,#0xde; movw r1,#0x14f; mov r0,#1` (the SCOPE tile); its only caller |
| redraw flag, draw state | the draw function's first three literals |
| `part_text` | the draw function's title call: `ldr r2,[r0,#4]; mov r0,#1; bl` |

Results (23 Nov 2026): **1.42** matches all 24 traced addresses; **1.41** and **1.40** find
every item, 22 of the 24 at new addresses. **1.30 and earlier** stop early, and say where: 1.30 has no
PRESET tile, numbers MENU's tile command `0x44` rather than `0x37`, and has different zone
ids, so the MENU signatures don't apply; in 1.11–1.14 the SD CARD signature already fails. For those
the manual route is the same as for 1.42: open MENU in the emulator, take a GDB watchpoint on
the touch slot byte while tapping a tile (below), and work outwards from the code that writes it.

The ABI v6 loader now has checked profiles for **1.40, 1.41 and 1.42** in
[`sdk/loader/profiles/`](../loader/profiles/). Each address records its anchor.
[`find_loader_hooks.py`](../tools/find_loader_hooks.py) combines the menu finder
with the remaining runtime, graphics, audio, TX and fault-guard discoveries:

```sh
python3 sdk/tools/find_loader_hooks.py private/ic7300/versions/7300_141.dat \
  --reference private/ic7300/7300_142.dat --check sdk/loader/profiles/1.41.json
python3 sdk/loader/build.py --fw 1.41
python3 sdk/tools/build_app.py --fw 1.41 -o scratch/HELLO.BIN sdk/examples/hello-gui/main.c
sdk/tools/test_sdk_emu.sh --fw 1.41
```

For a new profile, use `--output` instead of `--check` and review every anchor.
The supplied stock 1.42 reference provides normalized A32 instruction windows at
traced entry points. Matching ignores branch displacements, PC-relative offsets
and address words; the remaining bits must match exactly and uniquely. Ambiguous
or disagreeing witnesses stop discovery. Literal loads locate runtime structures;
known field offsets locate bytes within them. No instruction slices are stored in
profiles. The new catalog row is the first catalog-aligned slot inside the found
padding gap: 1.40 has fewer preceding entries, so its index also moves.
Stock container/body hashes and per-hook hashes reject changed inputs
before compiling or patching. Dialog selectors are found through the stock
message text and a unique hook-free item of the required type; 1.40 uses
OK item/record `0x65/0x52` and arm item/record `0x62/0x4f`, each one below
1.41/1.42. These selectors also feed app builds and the emulator checks.
The voice-TX check's common rejection return is anchored separately: older
releases return 2, while 1.42 returns 3. The emulator test compares the exact
release value and still verifies that an out-of-band request never keys.

FUNCTION's draw call comes from the menu finder's next screen-switch case. Its ten
handlers come from the discovered command table (commands `0x4d, 0x4e, 0x34, 0x24,
0x26, 0x53, 0x08, 0x50, 0x51, 0x0b`). Its eleven-pointer zone list is found through
the first rectangle `{0xf5, 7, 96, 33, 122}` and the unique `{list, 11}` registry
entry. The count byte is that entry plus four. Dot zones `0x16e` and `0x171` must be
unused and inside the stock zone-command table on every release. The generated C
header supplies the stock rectangle pointers and wrapper targets to `loader.c`,
and the vector targets to `fault.S`.

Both build tools accept `--fw`; subprocess-based tests can use `HB_FW` instead.
The default remains 1.42. Compile apps for the same release as the loader: the
runtime rejects a different `fw_build`, since apps contain stock entry points too.
This does not change ABI v6 or the default 1.42 container.

## Testing in the emulator

The harness handles a fresh EEPROM by waiting for the stock WFI, pressing POWER,
and releasing it when the guest's POWER LED comes on. The TX test does this
before polling CI-V. Consent checks wait for the app's result, armed state and
restored input grab, rather than a fixed settling interval.

Local validation on 25 Nov 2026: all 16 scenarios passed three times on each of
1.40, 1.41 and 1.42, including both FUNCTION cases. The three 1.42 containers were
byte-identical to efde0ff's default build (3,954,089 bytes; MD5
`eeb1ae470561a73caae08d2dbda00112`). The build host refused SSH, so this is local build
container evidence; the requested build host matrix remains to be run.


```
python3 sdk/loader/test_menu_tiles.py [--no-apps]             # MENU tiles, end to end
python3 sdk/loader/test_function_tiles.py [--no-apps]         # FUNCTION, including stock equivalence
sdk/tools/test_sdk_emu.sh --fw 1.41      # all 16 tests for this release
```

`test_menu_tiles.py` builds the loader firmware, a flash image and a card, boots the emulator
and drives MENU through the real touch path (the front-panel control socket's `tap X Y`, the
same route a finger takes). It checks the firmware's own state over QMP (screen byte, MENU page,
dialog state, the app's globals) and counts white pixels in each tile of a screendump to prove
the labels are there and only there. `test_sdk_emu.sh` runs it alongside every other loader and
example-app test.

Coordinates worth knowing (480×272): MENU tiles are 90 px squares at x 7, 101, 195, 289, 383 and
y 33 (row 1), 132 (row 2); page dots at (181, 242) and (275, 242).

**How the tables above were found**, for repeating it on something new:
1. Take a RAM snapshot (QMP `pmemsave`) before and after opening the screen, and diff them; the
   bytes that change point at the screen's state.
2. Break on `system_command_dispatch` (`0x2002ed9c`) with a **one-shot** GDB breakpoint while
   tapping, and read `r0`: that is the command the tap became.
3. Put a GDB write watchpoint on the touch slot byte (`0x203901f2`) while tapping: it stops in
   the code that reads the zone → command table.
4. Search the image for the shape you now expect (ten `{0x37, k, 0}` records, a zone rectangle).

Keep GDB stops few and short: a breakpoint perturbs the interrupt timing the firmware depends on
(`CLAUDE.md`), and anything timing-sensitive should be cross-checked with a GDB-free run.

## Pitfalls found

- **MENU and FUNCTION are not screens.** The current-screen byte stays 0, so code that waits
  for "screen changed" won't see them open.
- **The drawing runs on the graphics task.** No file I/O there, and publish shared data safely.
- **Text drawn twice thickens.** Draw only when the stock code has just redrawn what is
  underneath.
- **A zero run is not free padding.** Check nothing points into it (1.42's gap ends 8 bytes
  before its zero run does).
- **Both MENU pages share one set of zones.** The page decides what a slot means, so a tap
  handler must check the page, not just the slot.
- **A tile acts on release,** via push-or-hold. Acting on press would differ from every stock
  tile and would fire before a slide-off could cancel it.
- **The stock tiles' labels are pictures.** There is no string to change; a label of our own is
  text drawn on an empty tile.
- **Screenshots of these screens contain Icom's artwork.** Keep them out of git; the tests
  write theirs to a scratch directory.

## What the loader's menu patches cost

| Patch | Kind | Bytes changed in the stock image | Padding used |
|---|---|---|---|
| SD Card registry entry: count and list pointer | data | 8 | — |
| Homebrew Apps catalog record, the 14 picker rows, the row list, the label | data | 0 (new) | 350 of the 372-byte gap |
| Command `0x37`'s handler pointer | data | 4 | — |
| `bl menu_screen_draw` → `bl hb_menu_draw` | code hook | 4 | — |

The code those point at, the tile list and the labels are in the appended loader (22,908 bytes in 1.42, of its
64 KB at `0x20600000`).
