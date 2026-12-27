# IC-9700 main CPU: UI, screens, menus and strings (E1.50 and SQ6EMM v14)

Study 03 of the firmware set. Image: E1.50 main (`out/main.bin`, load 0x20005000, ARM) unless a line
says v14. Tags: **[C]** confirmed by reading the code or the tables it walks, **[I]** inferred,
**[U]** unknown. Nothing here was checked on the emulator; every claim is static.

Private, machine-readable output: `private/ic9700/re/03-ui-screens-strings.json`
(905 functions, 56 data items, E1.50 and v14). The scripts that produced the tables below are in
`scratch/fwstudy/03-ui-screens-strings/` (`setitems.py`, `nodes.py`, `tree.py`, `acts.py`,
`msgs.py`, `popups.py`, `civ1a05.py`, `gfx.py`, `census*.py`, `gen.py`, `mkjson.py`). They take
the image name and table base, so they can be pointed at any of the 31 builds.

## 1. Overview

The UI is a table-driven system on top of Renesas' graphics stack:

```
 front keys / touch / MULTI ─► key_code_to_function 0x2006cccc ─► handler table 0x202f009c (434)
                │                                                   │
 touch_poll 0x200eff50 ─► touch_hit_test 0x200efd9c ─► zone tables  ▼
                                                    screen manager (0x2047f031+0x11 = current screen)
                                                      ├─ base screens 0..0x14 (desc 0x2030beb8)
                                                      └─ node screens 0x15..0x12c (desc 0x2030c104,
                                                            node table 0x202f6aac, lists 0x203098b4)
                                                            rows: node / SET item / action
                                                  dialogs (0x202eaaa8 → messages 0x203148a4)
                                                  popups/QUICK (0x202f2f9c)
                │
 drawing: gui_* part/layout layer 0x2011f000-0x20129000 (layout DB 0x20321000-0x20335000)
        ─► TxtRender (Renesas) over FreeType 2 ─► R-GPVG 2.6.2 OpenVG 1.1 + EGL ─► VDC5 driver
        images: graphics pack in SDRAM 0x0c000000 (541 images), PNG via libpng 1.6.12
```

What is solid [C]:
- **SET item table** at 0x202f967c: 473 records of 60 bytes, one per setting, each with its RAM
  variable, size, default, minimum, maximum, change callback, editor style, English and Japanese
  labels and option strings. The RAM variable gives the EEPROM address through the settings block
  table at 0x202ebea4 (study fwdiff-a).
- **CI-V `1A 05` map** at 0x202e8872: item numbers 0001..0351 → SET item index (or a per-band
  function table for 0321-0337). Every one of the 351 items is resolved below.
- **Menu nodes** at 0x202f6aac (280 × 24 B), **screen descriptors** at 0x2030beb8 (21 base) and
  0x2030c104 (280 node screens), **child lists** at 0x203098b4 (168 × 12 B) with packed 3-byte
  rows. Together they give the complete MENU > SET tree and every other list menu (section 5).
- **Action rows** (0x202f242c, 124), **popups/QUICK menus** (0x202f2f9c, 210), **dialogs**
  (0x202eaaa8, 279) and their **messages** (0x203148a4, 306 rows × 9 English + 9 Japanese lines).
- Libraries: Renesas **R-GPVG 2.6.2** (OpenVG 1.1 + EGL, "graphics_drv_wrapper.c" under
  `source/lcd/renesas/display/`), Renesas **TxtRender** over **FreeType 2** (TrueType, CFF,
  Type 1/CID, BDF/PCF modules all linked), **libpng 1.6.12** with zlib, the Renesas VDC5 driver
  and "RENESAS RZ/A1 SD Driver Ver4.01".
- Languages: English and Japanese only (Shift-JIS). Every UI string slot has an English and a
  Japanese pointer; there is no third language in any table [C]. "Full Keyboard Layout"
  (English/German/French) is the only other-language setting, and it is a keyboard layout.

## 2. Libraries and the drawing stack

| Range | What | Tag |
|---|---|---|
| 0x2010b5b0-0x2011ac68 | Renesas VDC5 driver (about 50 interrupt callback stubs at 0x2010b5b0..0x2010c858, then API); register-address tables 0x20313ac0-0x203148a0 (803 VDC5 register literals, 0xFCFF7xxx channel 0 and 0xFCFF9xxx channel 1) | I |
| 0x2011afc0 | graphics init; calls `gdw_startup` 0x2017b9e4 | I |
| 0x2011f000-0x20129000 | Icom GUI part layer: `gui_layout_rect`, `gui_layout_attr`, `gui_palette_color`, the part drawers | C (lookups), I (drawers) |
| 0x20111000-0x20118000 | screen-region renderers (message box 0x20112b80, many 0x2031a3xx-0x2031c7xx layout templates) | I |
| 0x2017ad44-0x2017cbd8 | graphics_drv_wrapper.c: EGL surface create/destroy, eglSwapBuffers, NCGSYS frame memory | C (error strings) |
| 0x2017cbd8-0x2017ef24 | Renesas TxtRender (FT2_*, VG_*, rd_*, cv_*) | C (error strings name each function) |
| 0x20180000-0x201a0000 | libpng 1.6.12 (read and write; screen capture PNG/BMP and Share Pictures) | C (version string) |
| 0x20245000-0x202a0000 | FreeType 2 modules and R-GPVG (`R-GPVG 2.6.2/`, `Renesas Electronics`, `OpenVG`) | C (strings) |
| 0x203bd000-0x203d9000 | character conversion tables (Shift-JIS/Unicode pairs) | I |
| 0x203d9000-0x203dd000 | FreeType PostScript glyph-name table (pstables) | I |

**Fonts.** The main image has no glyph bitmaps of its own. The slot's fixed blobs hold a TrueType
font at slot +0x3f0000 (0x3a2584 bytes) and a small TTF at +0x7e0000 (fwdiff-a). TxtRender opens
them with `FT_New_Memory_Face` (`TxtRender_FT2_Create` 0x2017d404), sizes them with
`FT_Set_Pixel_Sizes`, and renders either as OpenVG paths (`TxtRender_VG_Glyph` 0x2017e930) or
as VGImage bitmaps (`TxtRender_VG_GlyphImg` 0x2017ecb0) [C]. "Display Font: Basic/Round"
(SET item 173, `0x2048159a`) most likely picks between the two faces or two layout sets [I].

**Layout database.** Screens are drawn as numbered *parts* on numbered *planes* (r0 < 15 in every
drawer) [C]:
- `gui_layout_rect` 0x2011f824 (set, part, out): part rectangles, 14-byte records. Part ids
  below 0x5a4 come from 0x203226d4 (set 0) or 0x203275cc (sets 1 and 2); ids 0x5a4..0x6e6 from
  0x2032c4c4 / 0x2032d66e; further ranges follow in the same function [C]. The set number is the
  byte at 0x20410b2a [C]; that it follows Display Font/Type is [I].
- `gui_layout_attr` 0x2011f564: per-part attribute halfwords (ids < 0x247), tables 0x20321926 and
  0x2032209a [C].
- `gui_palette_color` 0x2011f7e0: colour index < 0x4e (78 colours) → ARGB word, palette
  0x20321e28 (set 0) or 0x2032259c (set 1), chosen by byte 0x20410b28 [C]. Two palettes fit
  Display Type A/B [I].
- Drawers (call counts): `gui_draw_text_part` 0x20120350 (997), `gui_draw_image_part`
  0x20120d8c (871), `gui_fill_part` 0x201221d0 (368), `gui_draw_part_offset` 0x2011fdbc (350),
  `gui_draw_part_by_type` 0x20121f44 (278) [I for the roles, C for the lookups they make].
- Fixed labels: 12-byte records {char* text, u32 length, u32 flag} around 0x20320f80 (mode
  names, RT1-RT8, "AGC(SSB)"...) [I].

**Graphics pack.** `gfx_pack_load` 0x20068364 reads the slot marker at 0x18ff0000, picks slot A
(0x18010000) or B (0x18800000), skips the main LZSS stream (its length is the first word), and
decompresses the graphics pack with 0x20068294 into **SDRAM at 0x0c000000** [C]. The next buffer
starts at 0x0c2675c0, exactly after the 0x2675bc-byte pack [C]. The pack is a run of images, each
with a 0x20-byte header {u32 format, u32 header size 0x20, u32 0, u16 width, u16 height, u32 10,
pad} followed by rows padded to 16 bytes [C for the header shape]. E1.50 holds **541 images**:
458 of format 3 (32-bit ARGB) and 83 of format 1 [I for format meanings]. *Verifier correction:*
format 1 images are **not** one byte per pixel: 540 of the 541 header-to-header spans fit
exactly 4 bytes per pixel with rows padded to 16 bytes for both formats (the one exception is
16 bytes long, trailing padding), so format 1 is a different 32-bit pixel interpretation
(pixel order or premultiplied alpha), not an 8-bit mask [C for the size, U for the meaning]. Most common sizes: 26×26 (37, list icons), 90×90 (21), 26×16 (16),
55×55 (15), 26×10 (14), 10×43 (12), 11×18 (11). How an image id maps to a pack offset is not
found yet (no literal points into 0x0c000000..0x0c2675bc) [U].

**Screen size.** 480×272 (touch zones never exceed x 479 / y 271 apart from four sentinel
records; bring-up touch maps) [C].

## 3. Screen manager

State block `ui_state` = 0x2047f031 (settings block 1, saved to EEPROM 0x33a80) [C]:
- +0x01 bit 3: operating band (MAIN/SUB), read before almost every per-band lookup [C]
- +0x11 u16: **current screen id** [C]; +0x13, +0x15: parent/saved ids; +0x1c saved id restored
  by `ui_screen_return_saved` 0x200d85c8 [C]; +0x46, +0x51 per-screen state bytes [I]

Screen ids: 0..0x14 are base screens, 0x15 + n is menu node n [C, `ui_screen_desc` 0x200d7d80].
Both use a 28-byte descriptor:

| Off | Size | Meaning | Tag |
|---|---|---|---|
| +0x00 | u16 | screen class (list 16, band-edge list 17, text entry 18, file list 19, version 20, SD load 21, memory list 22, voice record 23, voice player 24, RTTY memory 25, call-sign select 26, DR select 27, reflector 28, repeater list 29, GPS memory 30, link-to-reflector 31, your-call list 32, RX history 33, TX history 34, RX history detail 35, allowed call 36, picture 38, preset 39) | I (names from the screens each class holds) |
| +0x02 | u16 | 1 for node screens; 0/0xfffe/0xffff for base screens | U |
| +0x04 | u16 | return/parent base screen; 0xffff = use the saved id (`ui_screen_return_saved`) | C |
| +0x06 | u16 | **child list index** into 0x203098b4; 0xff/0xffff = none | C |
| +0x08 | fn | entry hook (0x200d5320 for 79 node screens, 76 of them class 16 lists; verifier recount) | C |
| +0x0c | fn | can-enter check, called by `ui_screen_can_enter` 0x200d8650 | C |
| +0x10 | fn | auxiliary hook (always 0 in E1.50) | C |
| +0x14 | 4 B | attribute bits; byte +0x15 bits 2-3 == 3 tested by 0x200d7dac | C/U |
| +0x18 | 4 B | attribute bits; byte +0x19 & 0x1f returned by 0x200d7dd4 | C/U |

Base screens are opened by `ui_open_base_screen` 0x200d9ab4(id), which writes the request to
0x20410724+6 (and +7 for the overlays 0xb/0xc on screens 1, 2, 4 and 5) and sets bit 6 of
0x204105fd [C]. MENU (function 0x36) opens screen 4 and FUNCTION (function 0x22) opens screen 5
[C]. The other base screens are only partly placed:

| ID | Record | Class | +2 | +4 | +6 | Enter hook (+8) | +0xc | +0x10 | Attr +0x14 | Attr +0x18 | Note |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 0x0 | 0x2030beb8 | 0x0 | 0x0 | 0x0 | 0xffff | 0x200d5190 | 0x0 | 0x0 | 01ed55ff | 00070000 | main/operating screen (default) [I] |
| 0x1 | 0x2030bed4 | 0xe | 0xffff | 0xffff | 0xffff | 0x200d518c | 0x0 | 0x0 | 00e155ff | 00070000 | opened by keyfn 0x200702c8 [U] |
| 0x2 | 0x2030bef0 | 0x0 | 0xfffe | 0xfffe | 0xffff | 0x200d518c | 0x0 | 0x0 | 18e955ff | 00070000 | opened by 0x20075a90 [U] |
| 0x3 | 0x2030bf0c | 0x0 | 0xfffe | 0xfffe | 0xffff | 0x200d518c | 0x0 | 0x0 | 18e955ff | 00070000 | opened by key function 0x4e [U] |
| 0x4 | 0x2030bf28 | 0xf | 0xfffe | 0xfffe | 0xffff | 0x200d518c | 0x0 | 0x0 | 18e955ff | 00070000 | MENU screen (MENU key) [C] |
| 0x5 | 0x2030bf44 | 0xa | 0x0 | 0x5 | 0xffff | 0x200d5214 | 0x0 | 0x0 | 01ed55ff | 00070000 | FUNCTION screen (FUNCTION key) [C] |
| 0x6 | 0x2030bf60 | 0xc | 0xffff | 0xffff | 0xffff | 0x200d521c | 0x0 | 0x0 | 10dd55ff | 00070000 | opened by 0x2004be80 [U] |
| 0x7 | 0x2030bf7c | 0xd | 0xffff | 0xffff | 0xffff | 0x200d518c | 0x0 | 0x0 | 10dd55ff | 00070000 | opened by 0x2004c678 [U] |
| 0x8 | 0x2030bf98 | 0xb | 0xffff | 0xffff | 0xffff | 0x200d5218 | 0x0 | 0x0 | 00ed55ff | 00070000 | opened by 0x2004c678 [U] |
| 0x9 | 0x2030bfb4 | 0x1 | 0x0 | 0x9 | 0xffff | 0x200d51a0 | 0x0 | 0x0 | 01e95500 | 00070000 | opened by 0x2004c6ec [U] |
| 0xa | 0x2030bfd0 | 0x1 | 0x0 | 0xa | 0xffff | 0x200d51a4 | 0x0 | 0x0 | 01ed5503 | 00070000 | opened from start-up/version check 0x2006c03c [I] |
| 0xb | 0x2030bfec | 0x2 | 0x0 | 0xb | 0xffff | 0x200d518c | 0x0 | 0x0 | 01ed51ff | 00070000 |  |
| 0xc | 0x2030c008 | 0x2 | 0xb | 0xb | 0xffff | 0x200d51ac | 0x0 | 0x0 | 09ed51ff | 00070000 |  |
| 0xd | 0x2030c024 | 0x3 | 0x0 | 0xd | 0xffff | 0x200d51a8 | 0x0 | 0x0 | 01ed54ff | 00070000 | opened by 0x200b6f20 [U] |
| 0xe | 0x2030c040 | 0x4 | 0x0 | 0xe | 0xffff | 0x200d51b0 | 0x0 | 0x0 | 01ed1501 | 00070000 |  |
| 0xf | 0x2030c05c | 0x4 | 0xe | 0xe | 0xffff | 0x200d5218 | 0x0 | 0x0 | 19ed1501 | 00070000 |  |
| 0x10 | 0x2030c078 | 0x4 | 0xe | 0x10 | 0xffff | 0x200d5210 | 0x0 | 0x0 | 19ed1501 | 00070000 |  |
| 0x11 | 0x2030c094 | 0x6 | 0x0 | 0x11 | 0xffff | 0x200d518c | 0x0 | 0x0 | 01ed45ff | 00070000 |  |
| 0x12 | 0x2030c0b0 | 0x7 | 0x0 | 0x12 | 0xffff | 0x200d518c | 0x0 | 0x0 | 01ed5502 | 00070000 |  |
| 0x13 | 0x2030c0cc | 0x8 | 0x0 | 0x13 | 0xffff | 0x200d518c | 0x0 | 0x0 | 11ed55ff | 00070000 |  |
| 0x14 | 0x2030c0e8 | 0x26 | 0x0 | 0x14 | 0xffff | 0x200d518c | 0x0 | 0x0 | 102d55ff | 00070000 |  |

Base-screen classes (0x0e, 0x0f, 0x0a ...) are separate from the node classes above [C]; base screen 0x14 is class 0x26 [C].

## 4. Menu framework: nodes, lists, rows

**Node record** (24 bytes, table 0x202f6aac, 280 nodes, screen id = node + 0x15) [C]:

| Off | Meaning |
|---|---|
| +0x00 | node handler: 0x20092a7c `menu_node_list_build` for 134 ordinary list menus, 0x20048588 `menu_node_text_entry` for 64 keyboard/number entry screens, 0x200958c4 for SD file lists, others for special screens |
| +0x04 | flags `01 01 xx yy`: yy = node type (0x08 list, 0x1c text entry, 0x1d DTMF entry, 0x17 SD info, 0x18-0x1a firmware update steps, 0x1b version, 0x20-0x32 viewer/editor screens); xx = keyboard/layout variant (0x1e, 0x21, 0x2d-0x34 for the various entry screens), 0x02 on the SET top-level categories [C for the values, I for the meanings] |
| +0x08 | English title (screen header, upper case) |
| +0x0c | English row label as shown in the parent list. The SET top-level labels start with a control byte 0x01..0x0f, which is the category icon number (Tone Control 1, Function 2, DV/DD Set 3, Connectors 4, Display 5, Time Set 6, SD Card 7, Others 8, Network 0x0c, My Station 0x0d, QSO/RX Log 0x0e, DV Repeater Monitor Set 0x0f) [I] |
| +0x10 | Japanese title (Shift-JIS) |
| +0x14 | Japanese row label |

**List index** 0x203098b4: 168 entries of {u32 count, u8* rows, u32 attr}; attr low byte = rows
per page ÷ 4? (used as `ldrb +8; lsl #2` in 0x20087d20) [I]; attr byte +9 bit 0 selects one of
two value formatters in 0x2008a0f0 [C], values 1/2/3 seen [C]. Entries 168.. are zero [C].

**Rows** (packed 3 bytes, area 0x2030919c..0x2030a5d4): {u8 kind, u16 id} [C]:
- kind 1: sub-menu, id = screen id of the child node → `menu_row_draw_node` 0x20091c68
- kind 2: SET item index (table 0x202f967c) → `menu_row_draw_setitem` 0x200926c0; greyed by
  `menu_setitem_is_disabled` 0x2008fae8
- kind 3: action row index (table 0x202f242c) → `menu_row_draw_action` 0x200909f8

`menu_node_list_build` copies the rows of the current screen's list into 0x20471634 (current
list, 3 B per row) and walks them by page (row count at 0x20410414+8, top row at +0xc) [C].

**Disabled rows** (`menu_setitem_is_disabled` 0x2008fae8, `menu_node_is_disabled` 0x2008fbdc) [C]:
- SET items 130/131 (CI-V USB Baud Rate, CI-V USB Echo Back) are grey while CI-V USB Port is
  "Link to [REMOTE]" (`0x2048124a` == 0).
- SET item 135 (DATA Function) is grey while Gateway Select (`0x2048145c`) is External **and**
  0x2021b68c (called after 0x2021dc48, network/gateway code) returns non-zero; the second
  condition's meaning is [U] (verifier addition).
- SET item 144 (Subnet Mask) and nodes 0xee-0xf1 (IP Address, Default Gateway, DNS 1/2) are grey
  while DHCP (`0x20481254`) is ON.
- SET items 0x1ba-0x1be, 0x1ca (preset-memory items 442-446: Filter, Filter BW ×3, Filter Type;
  and 458 SSB TX Bandwidth; 0x1bf/447 USB Output Select is *not* in the list, verifier
  correction) are grey depending on the
  preset in use (0x200ad8fc/0x200ad540).

## 5. SET item record (60 bytes, table 0x202f967c, 473 items)

| Off | Meaning | Tag |
|---|---|---|
| +0x00 | RAM variable address (0 for date/time/symbol items that have their own editor) | C |
| +0x04 | format: byte0 = size in bytes (1, 2, 4) or string length (0x08..0x40); byte1 = group (0x01 function/sound, 0x02 connectors, 0x03 network, 0x04 display, 0x05 time, 0x06 SD, 0x07 voice recorder, 0x08 player, 0x09 scope, 0x0a audio scope, 0x0b scan, 0x0c voice TX, 0x0d keyer number, 0x0e keyer, 0x0f RTTY, 0x12 DTMF, 0x13 filter shape, 0x16 DV, 0x17 repeater monitor, 0x18 QSO log, 0x19 repeater edit, 0x1a GPS, 0x1b GPS memory, 0x1c gateway, 0x1d pictures, 0x1e preset); byte2 = value step/scale class (0x0a plain, 0xc8 0-100 % from 0-255, 0x32 beep pitch, 0x19 address, 0x7d frequency/port, 0x14 offset) | C (bytes), I (meanings) |
| +0x08 | default | C |
| +0x0c | minimum (signed where the item is signed, e.g. UTC offset −14:00 = 0xff98) | C |
| +0x10 | maximum | C |
| +0x14 | change callback (0x200e4138 = `bx lr`) | C |
| +0x18 | editor: byte3 widget (0x03 option list, 0x04 level bar, 0x06 tone ±5, 0x08 colour R/G/B, 0x14 REF adjust, 0x28-0x2d GPS widgets, 0x36 phones level, 0x37 beep pitch, 0x3b CI-V address, 0x3c UTC offset, 0x3e-0x44 numeric, 0x47 HPF/LPF pair, 0x48 TBW pair, 0x4a time, 0x4c alarm area, 0xff none/hidden); byte2 layout; byte1 = part number; byte0 = number of parts (2 for HPF/LPF and TBW, 3 for colours and dates, 4 for IP addresses, 6 for GPS sentences) | C (bytes), I (meanings) |
| +0x1c | `01 01 01 06` (shown) or `01 01 01 07` (internal / not in a list) | I |
| +0x20 | 0 | C |
| +0x24 / +0x28 | English label / short label (used inside a sub-list) | C |
| +0x2c | 0 | C |
| +0x30 / +0x34 | Japanese label / short label | C |
| +0x38 | option string table: n English pointers then n Japanese pointers, n = max−min+1 | C |

A multi-part item (HPF/LPF, TBW, colours, IP octets, dates) is several consecutive records with
the same label on the first and empty labels on the rest [C].

The SET item index is the number `kind 2` rows use, and the CI-V `1A 05` table points to it. The
RAM variables live in settings block 2 (`0x204811ab`, 0xe57 bytes, EEPROM 0x33f80) for almost
all of them; the EEPROM column below is computed from fwdiff-a's block table (0x202ebea4) [C for
the table, I for every individual address until an EEPROM dump confirms one]. Preset-memory items
(441-469) point into block 4's preset working area (0x204793xx); 325 (Digital Carrier Sense) and
336-343 (repeater-edit fields, 0x204106xx) and 423-429 (GPS memory, 0x20465bxx) point to RAM
outside the five saved blocks, so they are working copies, not settings [C for the address,
I for the role].

## 6. CI-V `1A 05` map (0x202e8872)

`civ_1a05_item_lookup` 0x20015174 converts the two BCD bytes (0x201083e8), accepts 1..0x15f,
and indexes 4-byte entries {u8 editor type, u8 table, u16 index} at 0x202e8872 + 4·(n−1) [C].
Table 0 = SET item; table 1 = per-band function table (items 0321-0337: NB level/depth/width
and VOX settings per band, 0330-0331 VOX delays, 0332-0337 TX power limit and its switch per band,
matching Icom's CI-V reference) [C for the split, I for 0332-0337 against the function table]. For
index 56 (Auto Repeater, item 0046), when bit 1 of 0x204103f1 is set, the lookup substitutes SET
item 57 (the second Auto Repeater record, options OFF/ON/ON) **only for the availability check**
0x20087f38 [C]. *Verifier correction:* the lookup returns the 1A 05 entry index (n−1), not a SET
index, and both the set path (0x20016a4c → 0x200152d0) and the read path (0x2001b57c →
0x2001ae2c) re-read the u16 index from the map, i.e. SET item 56; neither repeats the 0x38→0x39
switch. Items 56 and 57 share the same variable 0x204811fd and range 0..2, so the value read or
written is the same either way; what changes is which record's availability decides FA. That bit
1 of 0x204103f1 is the region/destination flag is [I]. Every table-0 index (including the
substituted one) is checked by 0x20087f38, which returns non-zero for "unavailable" and makes
the lookup return 0xffff (FA) [C for the control flow, I for the meaning of 0x20087f38];
table-1 entries skip the check [C]. The editor type selects the conversion in the
24-way switch of `civ_1a05_set_setitem` 0x200152d0: 0 = one BCD byte, 2 = 0000-0255 level,
3 = 4-digit, 8 = frequency, 15 = string, 19 = HPF/LPF pair, 20 = alarm area, 22 = D-PRS symbol
[I from which items use each type].

All 351 numbers resolve; the full SET table in section 8 carries the 1A 05 number of every item.
Items with no 1A 05 number in E1.50 include CI-V Baud Rate/Address/USB Baud Rate/DATA Baud Rate
(125, 126, 130, 132: a CI-V command cannot change its own link), the Network User Administrator
flags, Voice Error, Digital Carrier Sense, the second Auto Repeater record (57, consulted only
for the 0046 availability check), Save Form, and the preset-memory items [C].

0338 and 0339 map to SET items 470 and 471, which have no label and an editor of 0xff: the
"Received Call Sign Display (Name)" and "Compass Direction" settings that are only reached from
popups (popups 48/49 "COMPASS DIRECTION", "DISPLAY SELECT") [C for the mapping, I for the tie].


## 7. The menu trees

Generated from the node, descriptor, list and row tables by `tree.py`; `[node n scr s]` is a sub-menu, `[item i]` a SET item (with RAM variable, default, range/options and CI-V `1A 05` number), `[action i]` an action row. The first block is MENU > SET; the `== ROOT` blocks are the other list menus (opened from the MENU screen icons, the QUICK menus, DR and other screens) [C].

```
[node 1 scr 0x16] 'Tone Control/TBW' (TONE CONTROL/TBW)
  [node 2 scr 0x17] 'RX' (RX)
    [node 3 scr 0x18] 'SSB' (SSB)
      [item 0] 'SSB RX HPF/LPF' var=0x204811c1 def=0 0..20 CI-V 1A 05 0001
      [item 2] 'SSB RX Bass' var=0x204811b3 def=5 0..10 CI-V 1A 05 0002
      [item 3] 'SSB RX Treble' var=0x204811ba def=5 0..10 CI-V 1A 05 0003
    [node 4 scr 0x19] 'AM' (AM)
      [item 4] 'AM RX HPF/LPF' var=0x204811c2 def=0 0..20 CI-V 1A 05 0004
      [item 6] 'AM RX Bass' var=0x204811b4 def=5 0..10 CI-V 1A 05 0005
      [item 7] 'AM RX Treble' var=0x204811bb def=5 0..10 CI-V 1A 05 0006
    [node 5 scr 0x1a] 'FM' (FM)
      [item 8] 'FM RX HPF/LPF' var=0x204811c3 def=0 0..20 CI-V 1A 05 0007
      [item 10] 'FM RX Bass' var=0x204811b5 def=5 0..10 CI-V 1A 05 0008
      [item 11] 'FM RX Treble' var=0x204811bc def=5 0..10 CI-V 1A 05 0009
    [node 6 scr 0x1b] 'DV' (DV)
      [item 12] 'DV RX HPF/LPF' var=0x204811c4 def=0 0..20 CI-V 1A 05 0010
      [item 14] 'DV RX Bass' var=0x204811b6 def=5 0..10 CI-V 1A 05 0011
      [item 15] 'DV RX Treble' var=0x204811bd def=5 0..10 CI-V 1A 05 0012
    [node 7 scr 0x1c] 'CW' (CW)
      [item 16] 'CW RX HPF/LPF' var=0x204811c5 def=0 0..20 CI-V 1A 05 0013
    [node 8 scr 0x1d] 'RTTY' (RTTY)
      [item 18] 'RTTY RX HPF/LPF' var=0x204811c6 def=0 0..20 CI-V 1A 05 0014
  [node 9 scr 0x1e] 'TX' (TX)
    [node 10 scr 0x1f] 'SSB' (SSB)
      [item 20] 'SSB TX Bass' var=0x204811ab def=5 0..10 CI-V 1A 05 0015
      [item 21] 'SSB TX Treble' var=0x204811af def=5 0..10 CI-V 1A 05 0016
      [item 22] 'SSB TBW (WIDE)' var=0x204811cf def=0 0..3 CI-V 1A 05 0017
      [item 24] 'SSB TBW (MID)' var=0x204811d1 def=2 0..3 CI-V 1A 05 0018
      [item 26] 'SSB TBW (NAR)' var=0x204811d3 def=3 0..3 CI-V 1A 05 0019
    [node 11 scr 0x20] 'SSB-D' (SSB-D)
      [item 28] 'SSB-D TBW' var=0x204811d5 def=2 0..3 CI-V 1A 05 0020
    [node 12 scr 0x21] 'AM' (AM)
      [item 30] 'AM TX Bass' var=0x204811ac def=5 0..10 CI-V 1A 05 0021
      [item 31] 'AM TX Treble' var=0x204811b0 def=5 0..10 CI-V 1A 05 0022
    [node 13 scr 0x22] 'FM' (FM)
      [item 32] 'FM TX Bass' var=0x204811ad def=5 0..10 CI-V 1A 05 0023
      [item 33] 'FM TX Treble' var=0x204811b1 def=5 0..10 CI-V 1A 05 0024
    [node 14 scr 0x23] 'DV' (DV)
      [item 34] 'DV TX Bass' var=0x204811ae def=5 0..10 CI-V 1A 05 0025
      [item 35] 'DV TX Treble' var=0x204811b2 def=5 0..10 CI-V 1A 05 0026
[node 15 scr 0x24] 'Function' (FUNCTION)
  [item 36] 'Beep Level' var=0x204811d7 def=128 0..255 CI-V 1A 05 0027
  [item 37] 'Beep Level Limit' var=0x204811d8 def=1  opts=OFF/ON CI-V 1A 05 0028
  [item 38] 'Beep (Confirmation)' var=0x204811d9 def=1  opts=OFF/ON CI-V 1A 05 0029
  [item 39] 'Home CH Beep' var=0x204811da def=1  opts=OFF/ON CI-V 1A 05 0340
  [item 40] 'Band Edge Beep' var=0x204811ef def=1  opts=OFF/ON (Default)/ON (User)/ON (User) & TX Limit CI-V 1A 05 0030
  [node 16 scr 0x25] 'User Band Edge' (User Band Edge)
    [action 0] (dynamic row)
    [action 0] (dynamic row)
    [action 0] (dynamic row)
    [action 0] (dynamic row)
  [item 41] 'Beep Sound (MAIN)' var=0x204811f0 def=100 50..200 CI-V 1A 05 0031
  [item 42] 'Beep Sound (SUB)' var=0x204811f1 def=100 50..200 CI-V 1A 05 0032
  [node 17 scr 0x26] 'Sub Band Mute (TX)' (SUB BAND MUTE (TX))
    [item 43] 'Speaker/Phones' var=0x20481227 def=0  opts=OFF/ON CI-V 1A 05 0033
    [item 44] 'USB' var=0x20481228 def=0  opts=OFF/ON CI-V 1A 05 0034
    [item 45] 'LAN' var=0x20481229 def=0  opts=OFF/ON CI-V 1A 05 0035
  [item 46] 'RF/SQL Control' var=0x204811f2 def=2  opts=Auto/SQL/RF+SQL CI-V 1A 05 0036
  [item 47] 'FM/DV Center Error' var=0x204811f3 def=1  opts=OFF/ON CI-V 1A 05 0037
  [node 18 scr 0x27] 'TX Delay' (TX DELAY)
    [item 48] 'TX Delay (144M)' var=0x204811f4 def=0  opts=OFF/10ms/15ms/20ms/25ms/30ms CI-V 1A 05 0038
    [item 49] 'TX Delay (430M)' var=0x204811f5 def=0  opts=OFF/10ms/15ms/20ms/25ms/30ms CI-V 1A 05 0039
    [item 50] 'TX Delay (1200M)' var=0x204811f6 def=0  opts=OFF/10ms/15ms/20ms/25ms/30ms CI-V 1A 05 0040
  [item 51] 'Time-Out Timer' var=0x204811f7 def=0  opts=OFF/3min/5min/10min/20min/30min CI-V 1A 05 0041
  [item 52] 'PTT Lock' var=0x204811f8 def=0  opts=OFF/ON CI-V 1A 05 0042
  [node 19 scr 0x28] 'SPLIT' (SPLIT)
    [item 53] 'Quick SPLIT' var=0x204811f9 def=1  opts=OFF/ON CI-V 1A 05 0043
    [node 214 scr 0xeb] 'SPLIT Offset' (SPLIT Offset)
    [item 55] 'SPLIT LOCK' var=0x204811fc def=0  opts=OFF/ON CI-V 1A 05 0045
  [item 56] 'Auto Repeater' var=0x204811fd def=1  opts=OFF/ON (DUP)/ON (DUP,TONE) CI-V 1A 05 0046
  [item 57] 'Auto Repeater' var=0x204811fd def=2  opts=OFF/ON/ON
  [item 58] 'RTTY Mark Frequency' var=0x204811fe def=2  opts=1275/1615/2125 CI-V 1A 05 0047
  [item 59] 'RTTY Shift Width' var=0x204811ff def=0  opts=170/200/425 CI-V 1A 05 0048
  [item 60] 'RTTY Keying Polarity' var=0x20481200 def=0  opts=Normal/Reverse CI-V 1A 05 0049
  [node 20 scr 0x29] 'SPEECH' (SPEECH)
    [item 61] 'SPEECH Language' var=0x20481201 def=0  opts=English/Japanese CI-V 1A 05 0050
    [item 62] 'Alphabet' var=0x20481202 def=0  opts=Normal/Phonetic Code CI-V 1A 05 0051
    [item 63] 'SPEECH Speed' var=0x20481203 def=1  opts=Slow/Fast CI-V 1A 05 0052
    [item 64] 'RX Call Sign SPEECH' var=0x20481204 def=1  opts=OFF/ON (Kerchunk)/ON (All) CI-V 1A 05 0053
    [item 65] 'RX>CS SPEECH' var=0x20481205 def=1  opts=OFF/ON CI-V 1A 05 0054
    [item 66] 'S-Level SPEECH' var=0x20481206 def=1  opts=OFF/ON CI-V 1A 05 0055
    [item 67] 'MODE SPEECH' var=0x20481207 def=0  opts=OFF/ON CI-V 1A 05 0056
    [item 68] 'SPEECH Level' var=0x20481208 def=128 0..255 CI-V 1A 05 0057
  [item 69] '[SPEECH/LOCK] Switch' var=0x20481209 def=0  opts=SPEECH/LOCK/LOCK/SPEECH CI-V 1A 05 0058
  [item 70] 'Lock Function' var=0x2048120a def=0  opts=MAIN DIAL/PANEL CI-V 1A 05 0059
  [item 71] 'Memo Pad Quantity' var=0x2048120b def=0  opts=5/10 CI-V 1A 05 0060
  [item 72] 'MAIN DIAL Auto TS' var=0x2048120c def=2  opts=OFF/Low/High CI-V 1A 05 0061
  [item 73] 'MIC Up/Down Speed' var=0x2048120d def=1  opts=Slow/Fast CI-V 1A 05 0062
  [item 79] 'AFC Limit' var=0x2048120e def=1  opts=OFF/ON CI-V 1A 05 0063
  [item 80] '[NOTCH] Switch (SSB)' var=0x2048120f def=2  opts=Auto/Manual/Auto/Manual CI-V 1A 05 0064
  [item 81] '[NOTCH] Switch (AM)' var=0x20481210 def=2  opts=Auto/Manual/Auto/Manual CI-V 1A 05 0065
  [item 82] 'SSB/CW Synchronous Tuning' var=0x20481211 def=0  opts=OFF/ON CI-V 1A 05 0066
  [item 83] 'CW Normal Side' var=0x20481212 def=1  opts=LSB/USB CI-V 1A 05 0067
  [node 21 scr 0x2a] 'Front Key Customize' (FRONT KEY CUSTOMIZE)
    [item 74] '[VOX/BK-IN] Key' var=0x2048121d def=0  opts=VOX/BK-IN/CD/PRESET/Home CH/Temporary Skip/Voice/Keyer/RTTY Memory 1/Voice/Keyer/RTTY Memory 2/Voice/Keyer/RTTY Memory 3/Voice/Keyer/RTTY Memory 4 CI-V 1A 05 0343
    [item 75] '[AUTOTUNE/AFC] Key' var=0x2048121e def=0  opts=AUTOTUNE/AFC/AUTOTUNE/AFC/RX>CS/TONE/RX>CS/CD/CD/RX>CS/PRESET/PRESET/RX>CS/Home CH/Home CH/RX>CS/Temporary Skip/Temporary Skip/RX>CS/Voice/Keyer/RTTY Memory 1/Voice/Keyer/RTTY Memory 2/Voice/Keyer/RTTY Memory 3/Voice/Keyer/RTTY Memory 4 CI-V 1A 05 0344
    [item 76] '[TONE/RX>CS] Key' var=0x2048121f def=1  opts=AUTOTUNE/AFC/TONE/RX>CS/CD/RX>CS/PRESET/RX>CS/Home CH/RX>CS/Temporary Skip/RX>CS CI-V 1A 05 0345
  [node 22 scr 0x2b] 'MIC Key Customize' (MIC KEY CUSTOMIZE)
    [item 77] '[UP] Key' var=0x20481220 def=3  opts=---/UP/DOWN/UP (VFO: kHz)/DOWN (VFO: kHz)/XFC/CALL/VFO/MEMO/DR/FROM/TO (DR)/Home CH/BAND UP/BAND DOWN/SCAN/Temporary Skip/SPEECH/MAIN/DUAL/MODE/Voice/Keyer/RTTY Memory 1/Voice/Keyer/RTTY Memory 2/Voice/Keyer/RTTY Memory 3/Voice/Keyer/RTTY Memory 4/T-CALL/RX>CS/TS/MPAD/SPLIT/A/B CI-V 1A 05 0346
    [item 78] '[DN] Key' var=0x20481221 def=4  opts=---/UP/DOWN/UP (VFO: kHz)/DOWN (VFO: kHz)/XFC/CALL/VFO/MEMO/DR/FROM/TO (DR)/Home CH/BAND UP/BAND DOWN/SCAN/Temporary Skip/SPEECH/MAIN/DUAL/MODE/Voice/Keyer/RTTY Memory 1/Voice/Keyer/RTTY Memory 2/Voice/Keyer/RTTY Memory 3/Voice/Keyer/RTTY Memory 4/T-CALL/RX>CS/TS/MPAD/SPLIT/A/B CI-V 1A 05 0347
  [item 84] 'Keyboard Type' var=0x20481218 def=1  opts=Ten-key/Full Keyboard CI-V 1A 05 0068
  [item 85] 'Full Keyboard Layout' var=0x20481219 def=0  opts=English/German/French CI-V 1A 05 0069
  [item 86] 'Screen Capture [POWER] Switch' var=0x20481216 def=0  opts=OFF/ON CI-V 1A 05 0070
  [item 87] 'Screen Capture File Type' var=0x20481217 def=0  opts=PNG/BMP CI-V 1A 05 0071
  [item 88] 'REF Adjust' var=0x2048121a def=128 0..255 CI-V 1A 05 0072
[node 23 scr 0x2c] 'My Station' (MY STATION)
  [node 24 scr 0x2d] 'My Call Sign (DV)' (MY CALL SIGN (DV))
    [action 51] (dynamic row)
    [action 51] (dynamic row)
    [action 51] (dynamic row)
    [action 51] (dynamic row)
  [node 25 scr 0x2e] 'TX Message (DV)' (TX MESSAGE (DV))
    [action 57] OFF
    [action 58] (dynamic row)
    [action 58] (dynamic row)
    [action 58] (dynamic row)
    [action 58] (dynamic row)
    [action 58] (dynamic row)
  [node 26 scr 0x2f] 'My Call Sign (DD)' (MY CALL SIGN (DD))
    [action 52] Same as the DV Mode Setting
    [action 51] (dynamic row)
    [action 51] (dynamic row)
    [action 51] (dynamic row)
    [action 51] (dynamic row)
    [action 51] (dynamic row)
    [action 51] (dynamic row)
[node 27 scr 0x30] 'DV/DD Set' (DV/DD SET)
  [item 323] 'Standby Beep' var=0x204816ec def=3  opts=OFF/ON/ON (to me:High Tone)/ON (to me:Alarm/High Tone) CI-V 1A 05 0074
  [item 311] 'Auto Reply' var=0x204816e4 def=0  opts=OFF/ON/Voice CI-V 1A 05 0075
  [item 312] 'DV Data TX' var=0x204816e5 def=1  opts=PTT/Auto CI-V 1A 05 0076
  [node 28 scr 0x31] 'DV Fast Data' (DV FAST DATA)
    [item 313] 'Fast Data' var=0x204816ee def=0  opts=OFF/ON CI-V 1A 05 0077
    [item 314] 'GPS Data Speed' var=0x204816ef def=0  opts=Slow/Fast CI-V 1A 05 0078
    [item 315] 'TX Delay (PTT)' var=0x204816f0 def=2  opts=OFF/1sec/2sec/3sec/4sec/5sec/6sec/7sec/8sec/9sec/10sec CI-V 1A 05 0079
  [item 316] 'Digital Monitor' var=0x204816e6 def=0  opts=Auto/Digital/Analog CI-V 1A 05 0080
  [item 317] 'Digital Repeater Set' var=0x204816ed def=1  opts=OFF/ON/ON (GW) CI-V 1A 05 0081
  [item 318] 'DV Auto Detect' var=0x204816e7 def=0  opts=OFF/ON CI-V 1A 05 0082
  [item 319] 'RX Record (RPT)' var=0x204816e8 def=0  opts=ALL/Latest Only CI-V 1A 05 0083
  [item 320] 'BK' var=0x204816e9 def=0  opts=OFF/ON CI-V 1A 05 0084
  [item 321] 'EMR' var=0x204816ea def=0  opts=OFF/ON CI-V 1A 05 0085
  [item 322] 'EMR AF Level' var=0x204816eb def=128 0..255 CI-V 1A 05 0086
  [item 328] 'DD TX Inhibit (Power ON)' var=0x204816f2 def=1  opts=OFF/ON CI-V 1A 05 0087
  [item 329] 'DD Packet Output' var=0x204816f3 def=0  opts=Normal/All CI-V 1A 05 0088
[node 30 scr 0x33] 'DV Repeater Monitor Set' (DV REPEATER MONITOR SET)
  [item 326] 'Repeater Monitor Timer (Japan)' var=0x204816f4 def=0  opts=10min/20min/30min/60min CI-V 1A 05 0351
  [action 120] Connection IP Address List
[node 32 scr 0x35] 'QSO/RX Log' (QSO/RX LOG)
  [item 330] 'QSO Log' var=0x20481711 def=0  opts=OFF/ON CI-V 1A 05 0089
  [item 331] 'RX History Log' var=0x20481712 def=0  opts=OFF/ON CI-V 1A 05 0090
  [node 33 scr 0x36] 'CSV Format' (CSV FORMAT)
    [item 332] 'Separator/Decimal' var=0x20481713 def=0  opts=Sep [,]  Dec [.]/Sep [;]  Dec [.]/Sep [;]  Dec [,] CI-V 1A 05 0091
    [item 333] 'Date' var=0x20481714 def=0  opts=yyyy/mm/dd/mm/dd/yyyy/dd/mm/yyyy CI-V 1A 05 0092
[node 34 scr 0x37] 'Connectors' (CONNECTORS)
  [node 35 scr 0x38] 'External P.AMP' (EXTERNAL P.AMP)
    [item 90] 'External P.AMP (144M)' var=0x20481213 def=0  opts=OFF/ON CI-V 1A 05 0093
    [item 91] 'External P.AMP (430M)' var=0x20481214 def=0  opts=OFF/ON CI-V 1A 05 0094
    [item 92] 'External P.AMP (1200M)' var=0x20481215 def=0  opts=OFF/ON CI-V 1A 05 0095
  [item 93] 'External Speaker Separate' var=0x20481224 def=0  opts=Separate/Mix CI-V 1A 05 0096
  [node 36 scr 0x39] 'Phones' (PHONES)
    [item 94] 'Phones Level' var=0x20481225 def=15 0..30 CI-V 1A 05 0097
    [item 95] 'Phones L/R Mix' var=0x20481226 def=2  opts=Separate/Mix/Auto CI-V 1A 05 0098
  [node 37 scr 0x3a] 'ACC AF/IF Output' (ACC AF/IF OUTPUT)
    [item 96] 'ACC AF/SQL Output Select' var=0x2048122a def=0  opts=MAIN/SUB CI-V 1A 05 0099
    [item 97] 'ACC Output Select' var=0x2048122b def=0  opts=AF/IF CI-V 1A 05 0100
    [item 98] 'ACC AF Output Level' var=0x2048122c def=128 0..255 CI-V 1A 05 0101
    [item 99] 'ACC AF SQL' var=0x2048122d def=0  opts=OFF (Open)/ON CI-V 1A 05 0102
    [item 100] 'ACC AF Beep/Speech... Output' var=0x2048122e def=0  opts=OFF/ON CI-V 1A 05 0103
    [item 101] 'ACC IF Output Level' var=0x2048122f def=128 0..255 CI-V 1A 05 0104
  [node 38 scr 0x3b] 'USB AF/IF Output' (USB AF/IF OUTPUT)
    [item 102] 'USB Output Select' var=0x20481230 def=0  opts=AF/IF CI-V 1A 05 0105
    [item 103] 'USB AF Output Level' var=0x20481231 def=128 0..255 CI-V 1A 05 0106
    [item 104] 'USB AF SQL' var=0x20481232 def=0  opts=OFF (Open)/ON CI-V 1A 05 0107
    [item 105] 'USB AF Beep/Speech... Output' var=0x20481233 def=0  opts=OFF/ON CI-V 1A 05 0108
    [item 106] 'USB IF Output Level' var=0x20481234 def=128 0..255 CI-V 1A 05 0109
  [node 39 scr 0x3c] 'LAN AF/IF Output' (LAN AF/IF OUTPUT)
    [item 107] 'LAN Output Select' var=0x20481235 def=0  opts=AF/IF CI-V 1A 05 0110
    [item 108] 'LAN AF SQL' var=0x20481236 def=1  opts=OFF (Open)/ON CI-V 1A 05 0111
  [node 40 scr 0x3d] 'MOD Input' (MOD INPUT)
    [item 109] 'ACC MOD Level' var=0x20481237 def=128 0..255 CI-V 1A 05 0112
    [item 110] 'USB MOD Level' var=0x20481238 def=128 0..255 CI-V 1A 05 0113
    [item 111] 'LAN MOD Level' var=0x20481239 def=128 0..255 CI-V 1A 05 0114
    [item 112] 'DATA OFF MOD' var=0x2048123a def=2  opts=MIC/ACC/MIC, ACC/USB/MIC, USB/LAN CI-V 1A 05 0115
    [item 113] 'DATA MOD' var=0x2048123b def=1  opts=MIC/ACC/MIC, ACC/USB/MIC, USB/LAN CI-V 1A 05 0116
  [node 41 scr 0x3e] 'ACC SEND Output' (ACC SEND OUTPUT)
    [item 114] 'ACC SEND Output (144M)' var=0x2048123c def=1  opts=OFF/ON CI-V 1A 05 0117
    [item 115] 'ACC SEND Output (430M)' var=0x2048123d def=1  opts=OFF/ON CI-V 1A 05 0118
    [item 116] 'ACC SEND Output (1200M)' var=0x2048123e def=1  opts=OFF/ON CI-V 1A 05 0119
  [node 42 scr 0x3f] 'USB SEND/Keying' (USB SEND/KEYING)
    [item 117] 'USB SEND' var=0x2048123f def=0  opts=OFF/USB (A) DTR/USB (A) RTS/USB (B) DTR/USB (B) RTS CI-V 1A 05 0120
    [item 118] 'USB Keying (CW)' var=0x20481240 def=0  opts=OFF/USB (A) DTR/USB (A) RTS/USB (B) DTR/USB (B) RTS CI-V 1A 05 0121
    [item 119] 'USB Keying (RTTY)' var=0x20481241 def=0  opts=OFF/USB (A) DTR/USB (A) RTS/USB (B) DTR/USB (B) RTS CI-V 1A 05 0122
    [item 120] 'Inhibit Timer at USB Connection' var=0x20481242 def=1  opts=OFF/ON CI-V 1A 05 0123
  [node 43 scr 0x40] 'External Keypad' (EXTERNAL KEYPAD)
    [item 122] 'External Keypad (VOICE)' var=0x20481243 def=0  opts=OFF/ON CI-V 1A 05 0124
    [item 123] 'External Keypad (KEYER)' var=0x20481244 def=0  opts=OFF/ON CI-V 1A 05 0125
    [item 124] 'External Keypad (RTTY)' var=0x20481245 def=0  opts=OFF/ON CI-V 1A 05 0126
  [node 44 scr 0x41] 'CI-V' (CI-V)
    [item 125] 'CI-V Baud Rate' var=0x20481246 def=3  opts=4800/9600/19200/Auto
    [item 126] 'CI-V Address' var=0x20481247 def=162 2..223
    [item 127] 'CI-V Transceive' var=0x20481248 def=1  opts=OFF/ON CI-V 1A 05 0127
    [item 128] 'USB/LAN...→REMOTE Transceive Address' var=0x20481249 def=0 0..223 CI-V 1A 05 0128
    [item 129] 'CI-V USB Port' var=0x2048124a def=1  opts=Link to [REMOTE]/Unlink from [REMOTE] CI-V 1A 05 0129
    [item 130] 'CI-V USB Baud Rate' var=0x2048124b def=6  opts=4800/9600/19200/38400/57600/115200/Auto
    [item 131] 'CI-V USB Echo Back' var=0x2048124c def=0  opts=OFF/ON CI-V 1A 05 0130
    [item 132] 'CI-V DATA Baud Rate' var=0x2048124d def=1  opts=4800/9600/19200
    [item 133] 'CI-V DATA Echo Back' var=0x2048124e def=0  opts=OFF/ON CI-V 1A 05 0131
  [node 45 scr 0x42] 'USB (B)/DATA Function' (USB (B)/DATA FUNCTION)
    [item 134] 'USB (B) Function' var=0x2048124f def=0  opts=OFF/RTTY Decode/DV Data CI-V 1A 05 0132
    [item 135] 'DATA Function' var=0x20481250 def=3  opts=OFF/RTTY Decode/DV Data/GPS/Weather/CI-V CI-V 1A 05 0133
    [item 136] 'GPS Out' var=0x20481251 def=0  opts=OFF/DATA→USB (B) CI-V 1A 05 0134
    [item 137] 'DV Data/GPS Out Baud Rate' var=0x20481252 def=1  opts=4800/9600 CI-V 1A 05 0135
    [item 138] 'RTTY Decode Baud Rate' var=0x20481253 def=1  opts=4800/9600/19200/38400 CI-V 1A 05 0136
  [item 121] 'PTT Port Function' var=0x20481730 def=1  opts=PTT Input/PTT Input + SEND Output CI-V 1A 05 0341
[node 46 scr 0x43] 'Network' (NETWORK)
  [item 139] 'DHCP (Valid after Restart)' var=0x20481254 def=1  opts=OFF/ON CI-V 1A 05 0137
  [node 217 scr 0xee] 'IP Address (Valid after Restart)' (IP Address (Valid after Restart))
  [item 144] 'Subnet Mask (Valid after Restart)' var=0x20481259 def=24 1..30 CI-V 1A 05 0140
  [node 218 scr 0xef] 'Default Gateway (Valid after Restart)' (Default Gateway (Valid after Restart))
  [node 219 scr 0xf0] 'Primary DNS Server (Valid after Restart)' (Primary DNS Server (Valid after Restart))
  [node 220 scr 0xf1] '2nd DNS Server (Valid after Restart)' (2nd DNS Server (Valid after Restart))
  [node 246 scr 0x10b] 'Network Name' (NETWORK NAME)
  [item 158] 'Network Control (Valid after Restart)' var=0x20481275 def=0  opts=OFF/ON CI-V 1A 05 0145
  [item 159] 'Power OFF Setting (for Remote Control)' var=0x20481276 def=0  opts=Shutdown only/Standby/Shutdown CI-V 1A 05 0146
  [item 160] 'Control Port (UDP) (Valid after Restart)' var=0x20481277 def=50001 1..65535 CI-V 1A 05 0147
  [item 161] 'Serial Port (UDP) (Valid after Restart)' var=0x20481279 def=50002 1..65535 CI-V 1A 05 0148
  [item 162] 'Audio Port (UDP) (Valid after Restart)' var=0x2048127b def=50003 1..65535 CI-V 1A 05 0149
  [item 163] 'Internet Access Line (Valid after Restart)' var=0x2048127d def=0  opts=FTTH/ADSL/CATV CI-V 1A 05 0150
  [node 47 scr 0x44] 'Network User1' (NETWORK USER1)
    [node 247 scr 0x10c] 'Network User1 ID' (NETWORK USER1 ID)
    [node 248 scr 0x10d] 'Network User1 Password' (NETWORK USER1 PASSWORD)
    [item 166] 'Network User1 Administrator' var=0x2048129e def=0  opts=NO/YES
  [node 48 scr 0x45] 'Network User2' (NETWORK USER2)
    [node 249 scr 0x10e] 'Network User2 ID' (NETWORK USER2 ID)
    [node 250 scr 0x10f] 'Network User2 Password' (NETWORK USER2 PASSWORD)
    [item 169] 'Network User2 Administrator' var=0x204812bf def=0  opts=NO/YES
  [node 251 scr 0x110] 'Network Radio Name' (NETWORK RADIO NAME)
[node 49 scr 0x46] 'Display' (DISPLAY)
  [item 171] 'LCD Backlight' var=0x20481598 def=128 0..255 CI-V 1A 05 0152
  [item 172] 'Display Type' var=0x20481599 def=0  opts=A/B CI-V 1A 05 0153
  [item 173] 'Display Font' var=0x2048159a def=0  opts=Basic/Round CI-V 1A 05 0154
  [item 174] 'Meter Peak Hold' var=0x2048159b def=1  opts=OFF/ON CI-V 1A 05 0155
  [item 175] 'Memory Name' var=0x2048159c def=1  opts=OFF/ON CI-V 1A 05 0156
  [item 176] 'MN-Q Popup (MN OFF→ON)' var=0x2048159d def=1  opts=OFF/ON CI-V 1A 05 0157
  [item 177] 'BW Popup (PBT)' var=0x2048159e def=1  opts=OFF/ON CI-V 1A 05 0158
  [item 178] 'BW Popup (FIL)' var=0x2048159f def=1  opts=OFF/ON CI-V 1A 05 0159
  [item 179] 'RX Call Sign Display' var=0x204815a0 def=1  opts=OFF/Normal/RX Hold/Hold CI-V 1A 05 0160
  [item 180] 'RX Position Indicator' var=0x204815a1 def=1  opts=OFF/ON CI-V 1A 05 0161
  [item 181] 'RX Position Display' var=0x204815a2 def=1  opts=OFF/ON (Main/Sub)/ON (Main Only) CI-V 1A 05 0162
  [item 182] 'RX Position Display Timer' var=0x204815a3 def=1  opts=5sec/10sec/15sec/30sec/Hold CI-V 1A 05 0163
  [item 183] 'Reply Position Display' var=0x204815a4 def=1  opts=OFF/ON CI-V 1A 05 0164
  [item 184] 'RX Picture Indicator' var=0x2048172f def=1  opts=OFF/ON CI-V 1A 05 0342
  [item 185] 'TX Call Sign Display' var=0x204815a5 def=1  opts=OFF/Your Call Sign/My Call Sign CI-V 1A 05 0165
  [item 186] 'Scroll Speed' var=0x204815a6 def=1  opts=Slow/Fast CI-V 1A 05 0166
  [item 187] 'Screen Saver' var=0x204815a7 def=3  opts=OFF/15min/30min/60min CI-V 1A 05 0167
  [item 188] 'Opening Message' var=0x204815a8 def=1  opts=OFF/ON CI-V 1A 05 0168
  [item 189] 'Power ON Check' var=0x204815a9 def=1  opts=OFF/ON CI-V 1A 05 0169
  [node 50 scr 0x47] 'Display Unit' (DISPLAY UNIT)
    [item 190] 'Latitude/Longitude' var=0x204815aa def=0  opts=dddﾟmm.mm'/dddﾟmm'ss"/ddd.ddddﾟ CI-V 1A 05 0170
    [item 191] 'Altitude/Distance' var=0x204815ab def=0  opts=m/ft/mi CI-V 1A 05 0171
    [item 192] 'Speed' var=0x204815ac def=0  opts=km/h/mph/knots CI-V 1A 05 0172
    [item 193] 'Temperature' var=0x204815ad def=0  opts=ﾟC/ﾟF CI-V 1A 05 0173
    [item 194] 'Barometric' var=0x204815ae def=0  opts=hPa/mb/mmHg/inHg CI-V 1A 05 0174
    [item 195] 'Rainfall' var=0x204815af def=0  opts=mm/inch CI-V 1A 05 0175
    [item 196] 'Wind Speed' var=0x204815b0 def=1  opts=m/s/km/h/mph/knots CI-V 1A 05 0176
  [item 197] 'Display Language' var=0x204815b1 def=0  opts=English/Japanese CI-V 1A 05 0177
  [item 198] 'System Language' var=0x204815b2 def=0  opts=English/Japanese CI-V 1A 05 0178
[node 51 scr 0x48] 'Time Set' (TIME SET)
  [node 52 scr 0x49] 'Date/Time' (DATE/TIME)
    [item 199] 'Date' var=0x0 def=0 0..0 CI-V 1A 05 0179
    [item 202] 'Time' var=0x0 def=0 0..0 CI-V 1A 05 0180
    [action 46] <<NTP TIME SYNC>>
    [item 204] 'NTP Function' var=0x204815b3 def=1  opts=OFF/ON CI-V 1A 05 0181
    [node 252 scr 0x111] 'NTP Server Address' (NTP SERVER ADDRESS)
    [item 206] 'GPS Time Correct' var=0x204815f4 def=1  opts=OFF/Auto CI-V 1A 05 0183
  [item 207] 'UTC Offset' var=0x204815f5 def=0 65368..168 CI-V 1A 05 0184
[node 53 scr 0x4a] 'SD Card' (SD CARD)
  [action 6] Load Setting
  [action 5] Save Setting
  [item 434] 'Save Form' var=0x204815f9 def=0  opts=Now Ver/Old Ver (1.40 - 1.44)/Old Ver (1.31 - 1.32)/Old Ver (1.30)/Old Ver (1.20 - 1.24)/Old Ver (1.10 - 1.13)/Old Ver (1.00 - 1.06)
  [node 58 scr 0x4f] 'Import/Export' (IMPORT/EXPORT)
    [action 20] Import
    [action 30] Export
    [node 68 scr 0x59] 'CSV Format' (CSV FORMAT)
      [item 334] 'Separator/Decimal' var=0x20481715 def=0  opts=Sep [,]  Dec [.]/Sep [;]  Dec [.]/Sep [;]  Dec [,] CI-V 1A 05 0185
      [item 335] 'Date' var=0x20481716 def=0  opts=yyyy/mm/dd/mm/dd/yyyy/dd/mm/yyyy CI-V 1A 05 0186
  [node 69 scr 0x5a] 'SD Card Info' (SD CARD INFO)
  [action 40] Screen Capture View
  [action 42] TX/RX Picture View
  [action 38] Firmware Update
  [action 44] Format
  [action 45] Unmount
[node 78 scr 0x63] 'Others' (OTHERS)
  [node 79 scr 0x64] 'Information' (INFORMATION)
    [node 80 scr 0x65] 'Version' (VERSION)
    [action 49] MAC Address
  [node 81 scr 0x66] 'Clone' (CLONE)
    [action 2] Clone Mode
  [action 1] Touch Screen Calibration
  [node 82 scr 0x67] 'Reset' (RESET)
    [action 3] Partial Reset
    [action 4] All Reset
== ROOT node 29 'SET' fn=0x20092a7c fl=0x1010008 (2 children, w3=1)
  [item 324] 'Voice Error' var=0x204816f1 def=0  opts=OFF/ON
  [item 325] 'Digital Carrier Sense' var=0x204106a7 def=0  opts=OFF/ON
== ROOT node 31 'Connection IP Address List' fn=0x20092a7c fl=0x1010008 (5 children, w3=1)
  [action 121] Not Use
  [action 122] (dynamic row)
  [action 122] (dynamic row)
  [action 122] (dynamic row)
  [action 122] (dynamic row)
== ROOT node 54 'SAVE SETTING' fn=0x200958c4 fl=0x1010008 (5 children, w3=1)
  [action 8] <<New File>>
  [action 7] (dynamic row)
  [action 7] (dynamic row)
  [action 7] (dynamic row)
  [action 7] (dynamic row)
== ROOT node 55 'LOAD SETTING' fn=0x200958c4 fl=0x1010008 (5 children, w3=1)
  [action 115] -- No File --
  [action 9] (dynamic row)
  [action 9] (dynamic row)
  [action 9] (dynamic row)
  [action 9] (dynamic row)
== ROOT node 56 'LOAD FILE' fn=0x20092a7c fl=0x1010008 (3 children, w3=1)
  [action 10] ALL
  [node 57 scr 0x4e] 'Select' (LOAD OPTION)
    [action 13] REF Adjust
    [action 14] Network Settings
    [action 12] CI-V Address
    [action 15] My Station
    [action 16] DV Gateway Settings
    [action 18] Other Settings & Memories
    [action 19] <<Load>>
  [action 11] Repeater List Only
== ROOT node 59 'IMPORT' fn=0x20092a7c fl=0x1010008 (3 children, w3=1)
  [action 22] Your Call Sign
  [action 21] Repeater List
  [action 23] GPS Memory
== ROOT node 60 'REPEATER LIST' fn=0x20092a7c fl=0x1010008 (5 children, w3=1)
  [action 115] -- No File --
  [action 24] (dynamic row)
  [action 24] (dynamic row)
  [action 24] (dynamic row)
  [action 24] (dynamic row)
== ROOT node 61 'YOUR CALL SIGN' fn=0x20092a7c fl=0x1010008 (5 children, w3=1)
  [action 115] -- No File --
  [action 25] (dynamic row)
  [action 25] (dynamic row)
  [action 25] (dynamic row)
  [action 25] (dynamic row)
== ROOT node 62 'GPS MEMORY' fn=0x20092a7c fl=0x1010008 (5 children, w3=1)
  [action 115] -- No File --
  [action 26] (dynamic row)
  [action 26] (dynamic row)
  [action 26] (dynamic row)
  [action 26] (dynamic row)
== ROOT node 63 'REPEATER LIST' fn=0x20092a7c fl=0x1010008 (3 children, w3=1)
  [action 27] Keep RPT order/SKIP settings
  [action 28] Keep SKIP settings
  [action 29] Rewrite all
== ROOT node 64 'EXPORT' fn=0x20092a7c fl=0x1010008 (3 children, w3=1)
  [action 32] Your Call Sign
  [action 31] Repeater List
  [action 33] GPS Memory
== ROOT node 65 'REPEATER LIST' fn=0x20092a7c fl=0x1010008 (5 children, w3=1)
  [action 34] <<New File>>
  [action 35] (dynamic row)
  [action 35] (dynamic row)
  [action 35] (dynamic row)
  [action 35] (dynamic row)
== ROOT node 66 'YOUR CALL SIGN' fn=0x20092a7c fl=0x1010008 (5 children, w3=1)
  [action 34] <<New File>>
  [action 36] (dynamic row)
  [action 36] (dynamic row)
  [action 36] (dynamic row)
  [action 36] (dynamic row)
== ROOT node 67 'GPS MEMORY' fn=0x20092a7c fl=0x1010008 (5 children, w3=1)
  [action 34] <<New File>>
  [action 37] (dynamic row)
  [action 37] (dynamic row)
  [action 37] (dynamic row)
  [action 37] (dynamic row)
== ROOT node 70 'SCREEN CAPTURE VIEW' fn=0x200958c4 fl=0x1010008 (5 children, w3=1)
  [action 115] -- No File --
  [action 41] (dynamic row)
  [action 41] (dynamic row)
  [action 41] (dynamic row)
  [action 41] (dynamic row)
== ROOT node 71 '' fn=0x20095900 fl=0x1010005 (5 children, w3=1)
  [action 115] -- No File --
  [action 41] (dynamic row)
  [action 41] (dynamic row)
  [action 41] (dynamic row)
  [action 41] (dynamic row)
== ROOT node 72 'TX/RX PICTURE VIEW' fn=0x200958c4 fl=0x1010008 (5 children, w3=1)
  [action 115] -- No File --
  [action 43] (dynamic row)
  [action 43] (dynamic row)
  [action 43] (dynamic row)
  [action 43] (dynamic row)
== ROOT node 73 'TX/RX PICTURE VIEW' fn=0x200993c8 fl=0x1010031 (5 children, w3=1)
  [action 115] -- No File --
  [action 43] (dynamic row)
  [action 43] (dynamic row)
  [action 43] (dynamic row)
  [action 43] (dynamic row)
== ROOT node 74 'FIRMWARE UPDATE' fn=0x200958c4 fl=0x1010008 (5 children, w3=1)
  [action 115] -- No File --
  [action 39] (dynamic row)
  [action 39] (dynamic row)
  [action 39] (dynamic row)
  [action 39] (dynamic row)
== ROOT node 75 'FIRMWARE UPDATE' fn=0x20095904 fl=0x1010018 (0 children, w3=0)
== ROOT node 76 'FIRMWARE UPDATE' fn=0x20095950 fl=0x1010019 (0 children, w3=0)
== ROOT node 77 'FIRMWARE UPDATE' fn=0x2009599c fl=0x101001a (0 children, w3=0)
== ROOT node 83 'SCOPE SET' fn=0x20092a7c fl=0x1010008 (16 children, w3=1)
  [item 208] 'Scope during Tx (CENTER Type)' var=0x204815fa def=1  opts=OFF/ON CI-V 1A 05 0187
  [item 209] 'Max Hold' var=0x204815fb def=1  opts=OFF/10s Hold/ON CI-V 1A 05 0188
  [item 210] 'CENTER Type Display' var=0x20481600 def=0  opts=Filter Center/Carrier Point Center/Carrier Point Center (Abs. Freq.) CI-V 1A 05 0189
  [item 211] 'Marker Position (FIX Type/SCROLL Type)' var=0x20481601 def=1  opts=Filter Center/Carrier Point CI-V 1A 05 0190
  [item 212] 'VBW' var=0x2048160b def=0  opts=Narrow/Wide CI-V 1A 05 0191
  [item 213] 'Averaging' var=0x2048160c def=0  opts=OFF/2/3/4 CI-V 1A 05 0192
  [item 214] 'Waveform Type' var=0x204815fc def=0  opts=Fill/Fill+Line CI-V 1A 05 0193
  [item 215] 'Waveform Color (Current)' var=0x20481602 def=172 0..255 CI-V 1A 05 0194
  [item 218] 'Waveform Color (Line)' var=0x20481605 def=56 0..255 CI-V 1A 05 0195
  [item 221] 'Waveform Color (Max Hold)' var=0x20481608 def=45 0..255 CI-V 1A 05 0196
  [item 224] 'Waterfall Display' var=0x204815fd def=1  opts=OFF/ON CI-V 1A 05 0197
  [item 225] 'Waterfall Speed' var=0x204815ff def=1  opts=Slow/Mid/Fast CI-V 1A 05 0198
  [item 226] 'Waterfall Size (Expand Screen)' var=0x2048160d def=1  opts=Small/Mid/Large CI-V 1A 05 0199
  [item 227] 'Waterfall Peak Color Level' var=0x204815fe def=7  opts=Grid 1/Grid 2/Grid 3/Grid 4/Grid 5/Grid 6/Grid 7/Grid 8 CI-V 1A 05 0200
  [item 228] 'Waterfall Marker Auto-hide' var=0x2048160e def=1  opts=OFF/ON CI-V 1A 05 0201
  [node 84 scr 0x69] 'Fixed Edges' (Fixed Edges)
    [node 85 scr 0x6a] '144M' (Fixed Edges (144M))
      [action 117] (dynamic row)
      [action 117] (dynamic row)
      [action 117] (dynamic row)
      [action 117] (dynamic row)
    [node 86 scr 0x6b] '430M' (Fixed Edges (430M))
      [action 117] (dynamic row)
      [action 117] (dynamic row)
      [action 117] (dynamic row)
      [action 117] (dynamic row)
    [node 87 scr 0x6c] '1200M' (Fixed Edges (1200M))
      [action 117] (dynamic row)
      [action 117] (dynamic row)
      [action 117] (dynamic row)
      [action 117] (dynamic row)
== ROOT node 88 'AUDIO SCOPE SET' fn=0x20092a7c fl=0x1010008 (4 children, w3=1)
  [item 253] 'FFT Scope Waveform Type' var=0x2048166f def=1  opts=Line/Fill CI-V 1A 05 0211
  [item 254] 'FFT Scope Waveform Color' var=0x20481670 def=51 0..255 CI-V 1A 05 0212
  [item 257] 'FFT Scope Waterfall Display' var=0x20481673 def=1  opts=OFF/ON CI-V 1A 05 0213
  [item 258] 'Oscilloscope Waveform Color' var=0x20481674 def=0 0..255 CI-V 1A 05 0214
== ROOT node 89 'VOICE TX SET' fn=0x20092a7c fl=0x1010008 (2 children, w3=1)
  [item 262] 'Auto Monitor' var=0x20481677 def=1  opts=OFF/ON CI-V 1A 05 0216
  [item 263] 'Repeat Time' var=0x20481678 def=5 1..15 CI-V 1A 05 0217
== ROOT node 90 'VOICE TX RECORD' fn=0x20092a7c fl=0x1010008 (8 children, w3=1)
  [action 107] (dynamic row)
  [action 107] (dynamic row)
  [action 107] (dynamic row)
  [action 107] (dynamic row)
  [action 107] (dynamic row)
  [action 107] (dynamic row)
  [action 107] (dynamic row)
  [action 107] (dynamic row)
== ROOT node 91 'VOICE TX RECORD  ' fn=0x200954d8 fl=0x1010e29 (0 children, w3=0)
== ROOT node 92 'KEYER MEMORY' fn=0x20092a7c fl=0x1010008 (8 children, w3=1)
  [node 93 scr 0x72] 'KEYER MEMORY' (KEYER MEMORY)
  [node 93 scr 0x72] 'KEYER MEMORY' (KEYER MEMORY)
    (see above)
  [node 93 scr 0x72] 'KEYER MEMORY' (KEYER MEMORY)
    (see above)
  [node 93 scr 0x72] 'KEYER MEMORY' (KEYER MEMORY)
    (see above)
  [node 93 scr 0x72] 'KEYER MEMORY' (KEYER MEMORY)
    (see above)
  [node 93 scr 0x72] 'KEYER MEMORY' (KEYER MEMORY)
    (see above)
  [node 93 scr 0x72] 'KEYER MEMORY' (KEYER MEMORY)
    (see above)
  [node 93 scr 0x72] 'KEYER MEMORY' (KEYER MEMORY)
    (see above)
== ROOT node 94 'KEYER 001' fn=0x20092a7c fl=0x1010008 (3 children, w3=1)
  [item 264] 'Number Style' var=0x20481684 def=0  opts=Normal/190→ANO/190→ANT/90→NO/90→NT CI-V 1A 05 0218
  [item 265] 'Count Up Trigger' var=0x20481685 def=2  opts=  /M1/M2/M3/M4/M5/M6/M7 CI-V 1A 05 0219
  [item 266] 'Present Number' var=0x20481686 def=1 1..9999 CI-V 1A 05 0220
== ROOT node 95 'CW-KEY SET' fn=0x20092a7c fl=0x1010008 (8 children, w3=1)
  [item 267] 'Side Tone Level' var=0x204815f7 def=128 0..255 CI-V 1A 05 0221
  [item 268] 'Side Tone Level Limit' var=0x204815f8 def=1  opts=OFF/ON CI-V 1A 05 0222
  [item 269] 'Keyer Repeat Time' var=0x20481688 def=2 1..60 CI-V 1A 05 0223
  [item 270] 'Dot/Dash Ratio' var=0x20481689 def=30 28..45 CI-V 1A 05 0224
  [item 271] 'Rise Time' var=0x2048168a def=1  opts=2ms/4ms/6ms/8ms CI-V 1A 05 0225
  [item 272] 'Paddle Polarity' var=0x2048168b def=0  opts=Normal/Reverse CI-V 1A 05 0226
  [item 273] 'Key Type' var=0x2048168c def=2  opts=Straight/Bug/Paddle CI-V 1A 05 0227
  [item 274] 'MIC Up/Down Keyer' var=0x2048168d def=0  opts=OFF/ON CI-V 1A 05 0228
== ROOT node 96 'RTTY MEMORY' fn=0x20092a7c fl=0x1010008 (8 children, w3=1)
  [node 97 scr 0x76] 'RTTY MEMORY' (RTTY MEMORY)
  [node 97 scr 0x76] 'RTTY MEMORY' (RTTY MEMORY)
    (see above)
  [node 97 scr 0x76] 'RTTY MEMORY' (RTTY MEMORY)
    (see above)
  [node 97 scr 0x76] 'RTTY MEMORY' (RTTY MEMORY)
    (see above)
  [node 97 scr 0x76] 'RTTY MEMORY' (RTTY MEMORY)
    (see above)
  [node 97 scr 0x76] 'RTTY MEMORY' (RTTY MEMORY)
    (see above)
  [node 97 scr 0x76] 'RTTY MEMORY' (RTTY MEMORY)
    (see above)
  [node 97 scr 0x76] 'RTTY MEMORY' (RTTY MEMORY)
    (see above)
== ROOT node 98 'RTTY DECODE SET' fn=0x20092a7c fl=0x1010008 (8 children, w3=1)
  [item 275] 'RTTY FFT Scope Averaging' var=0x2048168e def=0  opts=OFF/2/3/4 CI-V 1A 05 0229
  [item 276] 'RTTY FFT Scope Waveform Color' var=0x2048168f def=51 0..255 CI-V 1A 05 0230
  [item 279] 'RTTY Decode USOS' var=0x20481692 def=1  opts=OFF/ON CI-V 1A 05 0231
  [item 280] 'RTTY Decode New Line Code' var=0x20481693 def=0  opts=CR,LF,CR+LF/CR+LF CI-V 1A 05 0232
  [item 281] 'RTTY TX USOS' var=0x20481694 def=1  opts=OFF/ON CI-V 1A 05 0233
  [item 282] 'RTTY Displayed Characters during Tx (Satellite)' var=0x20481695 def=1  opts=RX/TX CI-V 1A 05 0234
  [item 283] 'RTTY Font Color (Receive)' var=0x20481699 def=128 0..255 CI-V 1A 05 0235
  [item 286] 'RTTY Font Color (Transmit)' var=0x2048169c def=255 0..255 CI-V 1A 05 0236
== ROOT node 99 'RTTY DECODE LOG' fn=0x20092a7c fl=0x1010008 (2 children, w3=1)
  [item 289] 'Decode Log' var=0x2048169f def=0  opts=OFF/ON CI-V 1A 05 0237
  [node 100 scr 0x79] 'Log Set' (RTTY DECODE LOG SET)
    [item 290] 'File Type' var=0x204816a0 def=0  opts=Text/HTML CI-V 1A 05 0238
    [item 291] 'Time Stamp' var=0x20481696 def=1  opts=OFF/ON CI-V 1A 05 0239
    [item 292] 'Time Stamp (Time)' var=0x20481697 def=0  opts=Local/UTC CI-V 1A 05 0240
    [item 293] 'Time Stamp (Frequency)' var=0x20481698 def=1  opts=OFF/ON CI-V 1A 05 0241
== ROOT node 101 'RTTY DECODE LOG VIEW' fn=0x200958c4 fl=0x1010008 (7 children, w3=1)
  [action 115] -- No File --
  [action 105] (dynamic row)
  [action 105] (dynamic row)
  [action 105] (dynamic row)
  [action 105] (dynamic row)
  [action 105] (dynamic row)
  [action 105] (dynamic row)
== ROOT node 102 'RTTY DECODE LOG VIEWER' fn=0x20093c38 fl=0x1010020 (0 children, w3=0)
== ROOT node 103 'QSO RECORDER' fn=0x20092a7c fl=0x1010008 (4 children, w3=1)
  [action 108] (dynamic row)
  [action 111] Play Files
  [node 107 scr 0x80] 'Recorder Set' (RECORDER SET)
    [item 294] 'TX REC Audio' var=0x2048167b def=0  opts=Direct/Monitor CI-V 1A 05 0242
    [item 295] 'RX REC Condition' var=0x2048167c def=1  opts=Always/Squelch Auto CI-V 1A 05 0243
    [item 296] 'File Split' var=0x2048167d def=1  opts=OFF/ON CI-V 1A 05 0244
    [item 297] 'REC Operation' var=0x2048167e def=1  opts=MAIN/SUB Separate/MAIN/SUB Link CI-V 1A 05 0245
    [item 298] 'PTT Auto REC' var=0x2048167f def=0  opts=OFF/ON CI-V 1A 05 0246
    [item 299] 'PRE-REC for PTT Auto REC' var=0x20481680 def=2  opts=OFF/5sec/10sec/15sec CI-V 1A 05 0247
  [node 108 scr 0x81] 'Player Set' (PLAYER SET)
    [item 300] 'Skip Time' var=0x20481683 def=2  opts=3sec/5sec/10sec/30sec CI-V 1A 05 0248
== ROOT node 104 'PLAY FILES' fn=0x20093da0 fl=0x1010008 (7 children, w3=513)
  [action 114] -- No Folder --
  [action 112] (dynamic row)
  [action 112] (dynamic row)
  [action 112] (dynamic row)
  [action 112] (dynamic row)
  [action 112] (dynamic row)
  [action 112] (dynamic row)
== ROOT node 105 '' fn=0x20093dc4 fl=0x1010008 (7 children, w3=513)
  [action 115] -- No File --
  [action 113] (dynamic row)
  [action 113] (dynamic row)
  [action 113] (dynamic row)
  [action 113] (dynamic row)
  [action 113] (dynamic row)
  [action 113] (dynamic row)
== ROOT node 106 'VOICE PLAYER' fn=0x20095080 fl=0x1011a21 (0 children, w3=0)
== ROOT node 109 'CALL SIGN' fn=0x200959d0 fl=0x1010008 (5 children, w3=1)
  [node 110 scr 0x83] 'YOUR SELECT' (YOUR SELECT)
    [action 53] CQCQCQ
    [node 114 scr 0x87] 'Gateway CQ' (REPEATER GROUP)
      [node 121 scr 0x8e] 'REPEATER LIST GROUP ' (REPEATER LIST GROUP )
        [action 116] -- Blank --
        [action 71] (dynamic row)
        [action 71] (dynamic row)
        [action 71] (dynamic row)
        [action 71] (dynamic row)
      [node 121 scr 0x8e] 'REPEATER LIST GROUP ' (REPEATER LIST GROUP )
        (see above)
      [node 121 scr 0x8e] 'REPEATER LIST GROUP ' (REPEATER LIST GROUP )
        (see above)
      [node 121 scr 0x8e] 'REPEATER LIST GROUP ' (REPEATER LIST GROUP )
        (see above)
    [node 115 scr 0x88] 'Your Call Sign' (YOUR CALL SIGN)
      [action 116] -- Blank --
      [action 54] (dynamic row)
      [action 54] (dynamic row)
      [action 54] (dynamic row)
      [action 54] (dynamic row)
    [node 116 scr 0x89] 'RX History' (RX HISTORY)
      [action 55] (dynamic row)
      [action 55] (dynamic row)
      [action 55] (dynamic row)
      [action 55] (dynamic row)
    [node 117 scr 0x8a] 'TX History' (TX HISTORY)
      [action 56] (dynamic row)
      [action 56] (dynamic row)
      [action 56] (dynamic row)
      [action 56] (dynamic row)
  [action 50] (dynamic row)
  [node 111 scr 0x84] 'RPT2 SELECT' (RPT2 SELECT)
    [action 64] NOT USED*
    [action 65] GW
    [action 66] (dynamic row)
    [action 66] (dynamic row)
    [action 66] (dynamic row)
    [action 66] (dynamic row)
  [node 112 scr 0x85] 'MY CALL SIGN (DV)' (MY CALL SIGN (DV))
    [action 51] (dynamic row)
    [action 51] (dynamic row)
    [action 51] (dynamic row)
    [action 51] (dynamic row)
  [node 113 scr 0x86] 'MY CALL SIGN (DD)' (MY CALL SIGN (DD))
    [action 52] Same as the DV Mode Setting
    [action 51] (dynamic row)
    [action 51] (dynamic row)
    [action 51] (dynamic row)
    [action 51] (dynamic row)
    [action 51] (dynamic row)
    [action 51] (dynamic row)
== ROOT node 118 'RX HISTORY' fn=0x20096408 fl=0x1010028 (0 children, w3=0)
== ROOT node 119 'RX HISTORY' fn=0x20096d64 fl=0x1010028 (0 children, w3=0)
== ROOT node 120 'RX>CS' fn=0x20096e2c fl=0x1010008 (4 children, w3=1)
  [action 80] (dynamic row)
  [action 80] (dynamic row)
  [action 80] (dynamic row)
  [action 80] (dynamic row)
== ROOT node 122 'REPEATER DETAIL' fn=0x200971dc fl=0x1010022 (17 children, w3=1)
  [item 343] 'TYPE' var=0x204106bc def=0  opts=DV Repeater/DV Simplex/FM Repeater/FM Simplex/DD Repeater/DD Simplex
  [node 256 scr 0x115] 'NAME:' (NAME)
  [node 257 scr 0x116] 'SUB NAME:' (SUB NAME)
  [node 258 scr 0x117] 'CALL SIGN:' (CALL SIGN)
  [node 259 scr 0x118] 'GW CALL SIGN:' (GW CALL SIGN)
  [node 226 scr 0xf7] 'GW IP ADDRESS:' (GW IP ADDRESS)
  [item 337] 'GROUP' var=0x204106b5 def=0 0..49
  [item 338] 'USE (FROM)' var=0x204106b6 def=0  opts=NO/YES
  [node 222 scr 0xf3] 'FREQUENCY:' (FREQUENCY)
  [item 339] 'DUP' var=0x204106b7 def=0  opts=OFF/DUP－/DUP＋
  [node 223 scr 0xf4] 'OFFSET FREQ:' (OFFSET FREQ)
  [item 341] 'TONE' var=0x204106ba def=0  opts=OFF/TONE/TSQL
  [item 342] 'REPEATER TONE' var=0x204106bb def=8 0..49
  [item 340] 'POSITION' var=0x204106b8 def=0  opts=None/Approximate/Exact
  [node 224 scr 0xf5] 'LATITUDE:' (LATITUDE)
  [node 225 scr 0xf6] 'LONGITUDE:' (LONGITUDE)
  [item 336] 'UTC OFFSET' var=0x204106be def=0 65368..168
== ROOT node 123 'REPEATER DETAIL' fn=0x200971dc fl=0x1010022 (17 children, w3=1)
  [item 343] 'TYPE' var=0x204106bc def=0  opts=DV Repeater/DV Simplex/FM Repeater/FM Simplex/DD Repeater/DD Simplex
  [node 256 scr 0x115] 'NAME:' (NAME)
    (see above)
  [node 257 scr 0x116] 'SUB NAME:' (SUB NAME)
    (see above)
  [node 258 scr 0x117] 'CALL SIGN:' (CALL SIGN)
    (see above)
  [node 259 scr 0x118] 'GW CALL SIGN:' (GW CALL SIGN)
    (see above)
  [node 226 scr 0xf7] 'GW IP ADDRESS:' (GW IP ADDRESS)
    (see above)
  [item 337] 'GROUP' var=0x204106b5 def=0 0..49
  [item 338] 'USE (FROM)' var=0x204106b6 def=0  opts=NO/YES
  [node 222 scr 0xf3] 'FREQUENCY:' (FREQUENCY)
    (see above)
  [item 339] 'DUP' var=0x204106b7 def=0  opts=OFF/DUP－/DUP＋
  [node 223 scr 0xf4] 'OFFSET FREQ:' (OFFSET FREQ)
    (see above)
  [item 341] 'TONE' var=0x204106ba def=0  opts=OFF/TONE/TSQL
  [item 342] 'REPEATER TONE' var=0x204106bb def=8 0..49
  [item 340] 'POSITION' var=0x204106b8 def=0  opts=None/Approximate/Exact
  [node 224 scr 0xf5] 'LATITUDE:' (LATITUDE)
    (see above)
  [node 225 scr 0xf6] 'LONGITUDE:' (LONGITUDE)
    (see above)
  [item 336] 'UTC OFFSET' var=0x204106be def=0 65368..168
== ROOT node 124 'REPEATER DETAIL' fn=0x200971dc fl=0x1010022 (17 children, w3=1)
  [item 343] 'TYPE' var=0x204106bc def=0  opts=DV Repeater/DV Simplex/FM Repeater/FM Simplex/DD Repeater/DD Simplex
  [node 256 scr 0x115] 'NAME:' (NAME)
    (see above)
  [node 257 scr 0x116] 'SUB NAME:' (SUB NAME)
    (see above)
  [node 258 scr 0x117] 'CALL SIGN:' (CALL SIGN)
    (see above)
  [node 259 scr 0x118] 'GW CALL SIGN:' (GW CALL SIGN)
    (see above)
  [node 226 scr 0xf7] 'GW IP ADDRESS:' (GW IP ADDRESS)
    (see above)
  [item 337] 'GROUP' var=0x204106b5 def=0 0..49
  [item 338] 'USE (FROM)' var=0x204106b6 def=0  opts=NO/YES
  [node 222 scr 0xf3] 'FREQUENCY:' (FREQUENCY)
    (see above)
  [item 339] 'DUP' var=0x204106b7 def=0  opts=OFF/DUP－/DUP＋
  [node 223 scr 0xf4] 'OFFSET FREQ:' (OFFSET FREQ)
    (see above)
  [item 341] 'TONE' var=0x204106ba def=0  opts=OFF/TONE/TSQL
  [item 342] 'REPEATER TONE' var=0x204106bb def=8 0..49
  [item 340] 'POSITION' var=0x204106b8 def=0  opts=None/Approximate/Exact
  [node 224 scr 0xf5] 'LATITUDE:' (LATITUDE)
    (see above)
  [node 225 scr 0xf6] 'LONGITUDE:' (LONGITUDE)
    (see above)
  [item 336] 'UTC OFFSET' var=0x204106be def=0 65368..168
== ROOT node 125 'REPEATER DETAIL' fn=0x200971dc fl=0x1010022 (17 children, w3=1)
  [item 343] 'TYPE' var=0x204106bc def=0  opts=DV Repeater/DV Simplex/FM Repeater/FM Simplex/DD Repeater/DD Simplex
  [node 256 scr 0x115] 'NAME:' (NAME)
    (see above)
  [node 257 scr 0x116] 'SUB NAME:' (SUB NAME)
    (see above)
  [node 258 scr 0x117] 'CALL SIGN:' (CALL SIGN)
    (see above)
  [node 259 scr 0x118] 'GW CALL SIGN:' (GW CALL SIGN)
    (see above)
  [node 226 scr 0xf7] 'GW IP ADDRESS:' (GW IP ADDRESS)
    (see above)
  [item 337] 'GROUP' var=0x204106b5 def=0 0..49
  [item 338] 'USE (FROM)' var=0x204106b6 def=0  opts=NO/YES
  [node 222 scr 0xf3] 'FREQUENCY:' (FREQUENCY)
    (see above)
  [item 339] 'DUP' var=0x204106b7 def=0  opts=OFF/DUP－/DUP＋
  [node 223 scr 0xf4] 'OFFSET FREQ:' (OFFSET FREQ)
    (see above)
  [item 341] 'TONE' var=0x204106ba def=0  opts=OFF/TONE/TSQL
  [item 342] 'REPEATER TONE' var=0x204106bb def=8 0..49
  [item 340] 'POSITION' var=0x204106b8 def=0  opts=None/Approximate/Exact
  [node 224 scr 0xf5] 'LATITUDE:' (LATITUDE)
    (see above)
  [node 225 scr 0xf6] 'LONGITUDE:' (LONGITUDE)
    (see above)
  [item 336] 'UTC OFFSET' var=0x204106be def=0 65368..168
== ROOT node 126 'REPEATER DETAIL' fn=0x200971dc fl=0x1010022 (17 children, w3=1)
  [item 343] 'TYPE' var=0x204106bc def=0  opts=DV Repeater/DV Simplex/FM Repeater/FM Simplex/DD Repeater/DD Simplex
  [node 256 scr 0x115] 'NAME:' (NAME)
    (see above)
  [node 257 scr 0x116] 'SUB NAME:' (SUB NAME)
    (see above)
  [node 258 scr 0x117] 'CALL SIGN:' (CALL SIGN)
    (see above)
  [node 259 scr 0x118] 'GW CALL SIGN:' (GW CALL SIGN)
    (see above)
  [node 226 scr 0xf7] 'GW IP ADDRESS:' (GW IP ADDRESS)
    (see above)
  [item 337] 'GROUP' var=0x204106b5 def=0 0..49
  [item 338] 'USE (FROM)' var=0x204106b6 def=0  opts=NO/YES
  [node 222 scr 0xf3] 'FREQUENCY:' (FREQUENCY)
    (see above)
  [item 339] 'DUP' var=0x204106b7 def=0  opts=OFF/DUP－/DUP＋
  [node 223 scr 0xf4] 'OFFSET FREQ:' (OFFSET FREQ)
    (see above)
  [item 341] 'TONE' var=0x204106ba def=0  opts=OFF/TONE/TSQL
  [item 342] 'REPEATER TONE' var=0x204106bb def=8 0..49
  [item 340] 'POSITION' var=0x204106b8 def=0  opts=None/Approximate/Exact
  [node 224 scr 0xf5] 'LATITUDE:' (LATITUDE)
    (see above)
  [node 225 scr 0xf6] 'LONGITUDE:' (LONGITUDE)
    (see above)
  [item 336] 'UTC OFFSET' var=0x204106be def=0 65368..168
== ROOT node 127 'REPEATER DETAIL' fn=0x200971dc fl=0x1010022 (17 children, w3=1)
  [item 343] 'TYPE' var=0x204106bc def=0  opts=DV Repeater/DV Simplex/FM Repeater/FM Simplex/DD Repeater/DD Simplex
  [node 256 scr 0x115] 'NAME:' (NAME)
    (see above)
  [node 257 scr 0x116] 'SUB NAME:' (SUB NAME)
    (see above)
  [node 258 scr 0x117] 'CALL SIGN:' (CALL SIGN)
    (see above)
  [node 259 scr 0x118] 'GW CALL SIGN:' (GW CALL SIGN)
    (see above)
  [node 226 scr 0xf7] 'GW IP ADDRESS:' (GW IP ADDRESS)
    (see above)
  [item 337] 'GROUP' var=0x204106b5 def=0 0..49
  [item 338] 'USE (FROM)' var=0x204106b6 def=0  opts=NO/YES
  [node 222 scr 0xf3] 'FREQUENCY:' (FREQUENCY)
    (see above)
  [item 339] 'DUP' var=0x204106b7 def=0  opts=OFF/DUP－/DUP＋
  [node 223 scr 0xf4] 'OFFSET FREQ:' (OFFSET FREQ)
    (see above)
  [item 341] 'TONE' var=0x204106ba def=0  opts=OFF/TONE/TSQL
  [item 342] 'REPEATER TONE' var=0x204106bb def=8 0..49
  [item 340] 'POSITION' var=0x204106b8 def=0  opts=None/Approximate/Exact
  [node 224 scr 0xf5] 'LATITUDE:' (LATITUDE)
    (see above)
  [node 225 scr 0xf6] 'LONGITUDE:' (LONGITUDE)
    (see above)
  [item 336] 'UTC OFFSET' var=0x204106be def=0 65368..168
== ROOT node 128 'REPEATER LIST' fn=0x200971c0 fl=0x1010008 (17 children, w3=1)
  [item 343] 'TYPE' var=0x204106bc def=0  opts=DV Repeater/DV Simplex/FM Repeater/FM Simplex/DD Repeater/DD Simplex
  [node 256 scr 0x115] 'NAME:' (NAME)
    (see above)
  [node 257 scr 0x116] 'SUB NAME:' (SUB NAME)
    (see above)
  [node 258 scr 0x117] 'CALL SIGN:' (CALL SIGN)
    (see above)
  [node 259 scr 0x118] 'GW CALL SIGN:' (GW CALL SIGN)
    (see above)
  [node 226 scr 0xf7] 'GW IP ADDRESS:' (GW IP ADDRESS)
    (see above)
  [item 337] 'GROUP' var=0x204106b5 def=0 0..49
  [item 338] 'USE (FROM)' var=0x204106b6 def=0  opts=NO/YES
  [node 222 scr 0xf3] 'FREQUENCY:' (FREQUENCY)
    (see above)
  [item 339] 'DUP' var=0x204106b7 def=0  opts=OFF/DUP－/DUP＋
  [node 223 scr 0xf4] 'OFFSET FREQ:' (OFFSET FREQ)
    (see above)
  [item 341] 'TONE' var=0x204106ba def=0  opts=OFF/TONE/TSQL
  [item 342] 'REPEATER TONE' var=0x204106bb def=8 0..49
  [item 340] 'POSITION' var=0x204106b8 def=0  opts=None/Approximate/Exact
  [node 224 scr 0xf5] 'LATITUDE:' (LATITUDE)
    (see above)
  [node 225 scr 0xf6] 'LONGITUDE:' (LONGITUDE)
    (see above)
  [item 336] 'UTC OFFSET' var=0x204106be def=0 65368..168
== ROOT node 129 'YOUR CALL SIGN' fn=0x20095d34 fl=0x1010008 (2 children, w3=1)
  [node 253 scr 0x112] 'NAME:' (NAME)
  [node 254 scr 0x113] 'CALL SIGN:' (CALL SIGN)
== ROOT node 130 'TO SELECT' fn=0x20092a7c fl=0x1010008 (9 children, w3=1)
  [action 72] Local CQ
  [node 131 scr 0x98] 'Gateway CQ' (REPEATER GROUP)
    [node 121 scr 0x8e] 'REPEATER LIST GROUP ' (REPEATER LIST GROUP )
      (see above)
    [node 121 scr 0x8e] 'REPEATER LIST GROUP ' (REPEATER LIST GROUP )
      (see above)
    [node 121 scr 0x8e] 'REPEATER LIST GROUP ' (REPEATER LIST GROUP )
      (see above)
    [node 121 scr 0x8e] 'REPEATER LIST GROUP ' (REPEATER LIST GROUP )
      (see above)
  [node 132 scr 0x99] 'Your Call Sign' (YOUR CALL SIGN)
    [action 116] -- Blank --
    [action 54] (dynamic row)
    [action 54] (dynamic row)
    [action 54] (dynamic row)
    [action 54] (dynamic row)
  [node 133 scr 0x9a] 'Reflector' (REFLECTOR)
    [action 73] Use Reflector
    [action 74] Link to Reflector
    [action 75] Unlink Reflector
    [action 76] Echo Test
    [action 77] Repeater Information
  [action 78] Internet
  [node 134 scr 0x9b] 'RX History' (RX HISTORY)
    [action 55] (dynamic row)
    [action 55] (dynamic row)
    [action 55] (dynamic row)
    [action 55] (dynamic row)
  [node 135 scr 0x9c] 'TX History' (TX HISTORY)
    [action 56] (dynamic row)
    [action 56] (dynamic row)
    [action 56] (dynamic row)
    [action 56] (dynamic row)
  [node 261 scr 0x11a] 'Direct Input (UR)' (DIRECT INPUT (UR))
  [node 262 scr 0x11b] 'Direct Input (RPT)' (DIRECT INPUT (RPT))
== ROOT node 136 'FROM SELECT' fn=0x20092a7c fl=0x1010008 (3 children, w3=1)
  [node 137 scr 0x9e] 'Repeater List' (REPEATER GROUP)
    [node 121 scr 0x8e] 'REPEATER LIST GROUP ' (REPEATER LIST GROUP )
      (see above)
    [node 121 scr 0x8e] 'REPEATER LIST GROUP ' (REPEATER LIST GROUP )
      (see above)
    [node 121 scr 0x8e] 'REPEATER LIST GROUP ' (REPEATER LIST GROUP )
      (see above)
    [node 121 scr 0x8e] 'REPEATER LIST GROUP ' (REPEATER LIST GROUP )
      (see above)
  [node 138 scr 0x9f] 'Near Repeater' (NEAR REPEATER)
    [node 139 scr 0xa0] 'Near Repeater (ALL)' (NEAR REPEATER (ALL))
      [action 81] No Repeater Found
      [action 82] (dynamic row)
      [action 82] (dynamic row)
      [action 82] (dynamic row)
      [action 82] (dynamic row)
    [node 140 scr 0xa1] 'Near Repeater (DV)' (NEAR REPEATER (DV))
      [action 81] No Repeater Found
      [action 82] (dynamic row)
      [action 82] (dynamic row)
      [action 82] (dynamic row)
      [action 82] (dynamic row)
    [node 141 scr 0xa2] 'Near Repeater (FM)' (NEAR REPEATER (FM))
      [action 81] No Repeater Found
      [action 82] (dynamic row)
      [action 82] (dynamic row)
      [action 82] (dynamic row)
      [action 82] (dynamic row)
    [node 142 scr 0xa3] 'Near Repeater (DD)' (NEAR REPEATER (DD))
      [action 81] No Repeater Found
      [action 82] (dynamic row)
      [action 82] (dynamic row)
      [action 82] (dynamic row)
      [action 82] (dynamic row)
  [node 143 scr 0xa4] 'TX History' (TX HISTORY)
    [node 144 scr 0xa5] 'TX History (DV)' (TX HISTORY (DV))
      [action 56] (dynamic row)
      [action 56] (dynamic row)
      [action 56] (dynamic row)
      [action 56] (dynamic row)
    [node 145 scr 0xa6] 'TX History (FM)' (TX HISTORY (FM))
      [action 56] (dynamic row)
      [action 56] (dynamic row)
      [action 56] (dynamic row)
      [action 56] (dynamic row)
    [node 146 scr 0xa7] 'TX History (DD)' (TX HISTORY (DD))
      [action 56] (dynamic row)
      [action 56] (dynamic row)
      [action 56] (dynamic row)
      [action 56] (dynamic row)
== ROOT node 147 'DESTINATION' fn=0x20092a7c fl=0x1010008 (4 children, w3=769)
  [action 59] (dynamic row)
  [action 59] (dynamic row)
  [action 59] (dynamic row)
  [action 59] (dynamic row)
== ROOT node 148 'DESTINATION' fn=0x20095d64 fl=0x1010008 (5 children, w3=769)
  [action 60] (dynamic row)
  [action 60] (dynamic row)
  [action 60] (dynamic row)
  [action 60] (dynamic row)
  [action 61] <<Move End>>
== ROOT node 149 'DESTINATION' fn=0x20096ea8 fl=0x1010008 (5 children, w3=769)
  [action 62] (dynamic row)
  [action 62] (dynamic row)
  [action 62] (dynamic row)
  [action 62] (dynamic row)
  [action 63] <<Move End>>
== ROOT node 150 'DV/DD MEMORY' fn=0x20092a7c fl=0x1010008 (2 children, w3=1)
  [node 151 scr 0xac] 'Your Call Sign' (YOUR CALL SIGN)
    [action 116] -- Blank --
    [action 54] (dynamic row)
    [action 54] (dynamic row)
    [action 54] (dynamic row)
    [action 54] (dynamic row)
  [node 152 scr 0xad] 'Repeater List' (REPEATER GROUP)
    [node 121 scr 0x8e] 'REPEATER LIST GROUP ' (REPEATER LIST GROUP )
      (see above)
    [node 121 scr 0x8e] 'REPEATER LIST GROUP ' (REPEATER LIST GROUP )
      (see above)
    [node 121 scr 0x8e] 'REPEATER LIST GROUP ' (REPEATER LIST GROUP )
      (see above)
    [node 121 scr 0x8e] 'REPEATER LIST GROUP ' (REPEATER LIST GROUP )
      (see above)
== ROOT node 153 'ALLOWED CALL SIGN LIST' fn=0x20092a7c fl=0x1010008 (5 children, w3=769)
  [action 116] -- Blank --
  [node 255 scr 0x114] 'Allowed Call Sign List' (ALLOWED CALL SIGN)
  [node 255 scr 0x114] 'Allowed Call Sign List' (ALLOWED CALL SIGN)
    (see above)
  [node 255 scr 0x114] 'Allowed Call Sign List' (ALLOWED CALL SIGN)
    (see above)
  [node 255 scr 0x114] 'Allowed Call Sign List' (ALLOWED CALL SIGN)
    (see above)
== ROOT node 154 'YOUR CALL SIGN EDIT' fn=0x20095d44 fl=0x1010008 (4 children, w3=1)
  [node 253 scr 0x112] 'NAME:' (NAME)
    (see above)
  [node 254 scr 0x113] 'CALL SIGN:' (CALL SIGN)
    (see above)
  [action 67] <<Add Write>>
  [action 68] <<Overwrite>>
== ROOT node 155 'REPEATER LIST EDIT' fn=0x200971a4 fl=0x1010008 (19 children, w3=1)
  [item 343] 'TYPE' var=0x204106bc def=0  opts=DV Repeater/DV Simplex/FM Repeater/FM Simplex/DD Repeater/DD Simplex
  [node 256 scr 0x115] 'NAME:' (NAME)
    (see above)
  [node 257 scr 0x116] 'SUB NAME:' (SUB NAME)
    (see above)
  [node 258 scr 0x117] 'CALL SIGN:' (CALL SIGN)
    (see above)
  [node 259 scr 0x118] 'GW CALL SIGN:' (GW CALL SIGN)
    (see above)
  [node 226 scr 0xf7] 'GW IP ADDRESS:' (GW IP ADDRESS)
    (see above)
  [item 337] 'GROUP' var=0x204106b5 def=0 0..49
  [item 338] 'USE (FROM)' var=0x204106b6 def=0  opts=NO/YES
  [node 222 scr 0xf3] 'FREQUENCY:' (FREQUENCY)
    (see above)
  [item 339] 'DUP' var=0x204106b7 def=0  opts=OFF/DUP－/DUP＋
  [node 223 scr 0xf4] 'OFFSET FREQ:' (OFFSET FREQ)
    (see above)
  [item 341] 'TONE' var=0x204106ba def=0  opts=OFF/TONE/TSQL
  [item 342] 'REPEATER TONE' var=0x204106bb def=8 0..49
  [item 340] 'POSITION' var=0x204106b8 def=0  opts=None/Approximate/Exact
  [node 224 scr 0xf5] 'LATITUDE:' (LATITUDE)
    (see above)
  [node 225 scr 0xf6] 'LONGITUDE:' (LONGITUDE)
    (see above)
  [item 336] 'UTC OFFSET' var=0x204106be def=0 65368..168
  [action 69] <<Add Write>>
  [action 70] <<Overwrite>>
== ROOT node 156 'DTMF MEMORY' fn=0x20092a7c fl=0x1010008 (4 children, w3=1)
  [node 277 scr 0x12a] 'DTMF MEMORY' (DTMF MEMORY)
  [node 277 scr 0x12a] 'DTMF MEMORY' (DTMF MEMORY)
    (see above)
  [node 277 scr 0x12a] 'DTMF MEMORY' (DTMF MEMORY)
    (see above)
  [node 277 scr 0x12a] 'DTMF MEMORY' (DTMF MEMORY)
    (see above)
== ROOT node 157 'DTMF SET' fn=0x20092a7c fl=0x1010008 (1 children, w3=1)
  [item 433] 'DTMF Speed' var=0x20481722 def=0  opts=100ms/200ms/300ms/500ms CI-V 1A 05 0320
== ROOT node 158 'DV Auto Reply' fn=0x200954d8 fl=0x1010029 (0 children, w3=0)
== ROOT node 159 'DV GATEWAY' fn=0x20092a7c fl=0x1010008 (5 children, w3=1)
  [action 83] <<Terminal Mode>>
  [action 84] <<Access Point Mode>>
  [action 85] <<Normal Mode>>
  [item 344] 'Gateway Select' var=0x2048145c def=0  opts=Internal Gateway (LAN)/External Gateway (DATA)
  [node 160 scr 0xb5] 'Internal Gateway Settings' (INTERNAL GATEWAY SETTINGS)
    [node 264 scr 0x11d] 'Gateway Repeater (Server IP/Domain)' (GATEWAY REPEATER (SERVER IP/DOMAIN))
    [node 265 scr 0x11e] 'Terminal/AP Call sign' (TERMINAL/AP CALL SIGN)
    [item 347] 'Gateway Type' var=0x204814a5 def=1  opts=Japan/Global
    [item 348] 'UDP Hole Punch' var=0x204814a6 def=0  opts=OFF/ON
    [item 349] 'Allowed Call Sign (Access Point Mode)' var=0x204814a7 def=0  opts=Disable/Enable
    [node 153 scr 0xae] 'Allowed Call Sign List' (ALLOWED CALL SIGN LIST)
      (see above)
== ROOT node 161 'GPS' fn=0x20092a7c fl=0x1010008 (7 children, w3=1)
  [node 162 scr 0xb7] 'GPS Set' (GPS SET)
    [item 352] 'GPS Select' var=0x20481717 def=1  opts=OFF/External GPS/Manual CI-V 1A 05 0255
    [item 353] 'GPS Receiver Baud Rate' var=0x20481718 def=1  opts=4800/9600 CI-V 1A 05 0256
    [node 163 scr 0xb8] 'Manual Position' (MANUAL POSITION)
      [node 230 scr 0xfb] 'LATITUDE:' (LATITUDE)
      [node 231 scr 0xfc] 'LONGITUDE:' (LONGITUDE)
      [node 232 scr 0xfd] 'ALTITUDE:' (ALTITUDE)
  [item 350] 'GPS TX Mode' var=0x2048171a def=0  opts=OFF/D-PRS/NMEA CI-V 1A 05 0258
  [node 182 scr 0xcb] 'GPS Information' (GPS INFORMATION)
  [node 183 scr 0xcc] 'GPS Position' (GPS POSITION)
  [node 185 scr 0xce] 'GPS Memory' (GPS MEMORY)
    [action 90] (No Group)
    [action 91] (dynamic row)
    [action 91] (dynamic row)
    [action 91] (dynamic row)
    [action 91] (dynamic row)
  [node 195 scr 0xd8] 'GPS Alarm' (GPS ALARM)
    [node 196 scr 0xd9] 'Alarm Select' (Alarm Select)
      [action 94] OFF
      [action 95] RX
      [node 190 scr 0xd3] 'Group' (GROUP)
        [action 89] All Memories
        [action 90] (No Group)
        [action 91] (dynamic row)
        [action 91] (dynamic row)
        [action 91] (dynamic row)
        [action 91] (dynamic row)
      [node 191 scr 0xd4] 'Memory' (MEMORY)
        [action 90] (No Group)
        [action 91] (dynamic row)
        [action 91] (dynamic row)
        [action 91] (dynamic row)
        [action 91] (dynamic row)
    [item 430] 'Alarm Area (Group)' var=0x20480fd2 def=250 80..86 CI-V 1A 05 0317
    [item 432] 'Alarm Area (RX/Memory)' var=0x20481719 def=2  opts=Limited/Extended/Both CI-V 1A 05 0318
  [item 351] 'GPS Auto TX' var=0x20481721 def=0  opts=OFF/5sec/10sec/30sec/1min/3min/5min/10min/30min CI-V 1A 05 0319
== ROOT node 164 'MANUAL POSITION EDIT' fn=0x20092a7c fl=0x101ff08 (4 children, w3=1)
  [node 230 scr 0xfb] 'LATITUDE:' (LATITUDE)
    (see above)
  [node 231 scr 0xfc] 'LONGITUDE:' (LONGITUDE)
    (see above)
  [node 232 scr 0xfd] 'ALTITUDE:' (ALTITUDE)
    (see above)
  [action 98] <<Write>>
== ROOT node 165 'D-PRS SET' fn=0x20092a7c fl=0x101ff08 (2 children, w3=1)
  [node 166 scr 0xbb] 'Unproto Address' (Unproto Address)
  [item 356] 'TX FORMAT' var=0x20480fe8 def=0  opts=Position/Object/Item/Weather CI-V 1A 05 0260
== ROOT node 167 'POSITION' fn=0x20092a7c fl=0x1010008 (10 children, w3=1)
  [node 171 scr 0xc0] 'Symbol' (Symbol)
    [action 88] (dynamic row)
    [action 88] (dynamic row)
    [action 88] (dynamic row)
    [action 88] (dynamic row)
  [item 366] 'SSID' var=0x20481021 def=0  opts=---/(-0)/-1/-2/-3/-4/-5/-6/-7/-8/-9/-10/-11/-12/-13/-14/-15/-A/-B/-C/-D/-E/-F/-G/-H/-I/-J/-K/-L/-M/-N/-O/-P/-Q/-R/-S/-T/-U/-V/-W/-X/-Y/-Z CI-V 1A 05 0266
  [node 172 scr 0xc1] 'Comment' (Comment)
    [action 99] (dynamic row)
    [action 99] (dynamic row)
    [action 99] (dynamic row)
    [action 99] (dynamic row)
  [item 372] 'Time Stamp' var=0x204810dd def=0  opts=OFF/DHM/HMS CI-V 1A 05 0272
  [item 373] 'Altitude' var=0x204810de def=0  opts=OFF/ON CI-V 1A 05 0273
  [item 374] 'Data Extension' var=0x204810d8 def=0  opts=OFF/Course/Speed/Power/Height/Gain/Directivity CI-V 1A 05 0274
  [item 375] 'Power' var=0x204810d9 def=0  opts=0W/1W/4W/9W/16W/25W/36W/49W/64W/81W CI-V 1A 05 0275
  [item 376] 'Height' var=0x204810da def=0  opts=3m/6m/12m/24m/49m/98m/195m/390m/780m/1561m CI-V 1A 05 0276
  [item 378] 'Gain' var=0x204810db def=0  opts=0dB/1dB/2dB/3dB/4dB/5dB/6dB/7dB/8dB/9dB CI-V 1A 05 0277
  [item 379] 'Directivity' var=0x204810dc def=0  opts=Omni/45ﾟNE/90ﾟE/135ﾟSE/180ﾟS/225ﾟSW/270ﾟW/315ﾟNW/360ﾟN CI-V 1A 05 0278
== ROOT node 168 'OBJECT' fn=0x20092a7c fl=0x1010008 (14 children, w3=1)
  [node 270 scr 0x123] 'Object Name' (Object Name)
  [item 381] 'Data Type' var=0x204810e8 def=0  opts=Live Object/Killed Object CI-V 1A 05 0280
  [item 382] 'Symbol' var=0x204810e9 def=57 0..74
  [node 175 scr 0xc4] 'Comment' (Comment)
  [node 173 scr 0xc2] 'Position' (POSITION)
    [node 230 scr 0xfb] 'LATITUDE:' (LATITUDE)
      (see above)
    [node 231 scr 0xfc] 'LONGITUDE:' (LONGITUDE)
      (see above)
    [node 232 scr 0xfd] 'ALTITUDE:' (ALTITUDE)
      (see above)
  [item 386] 'Data Extension' var=0x20481126 def=0  opts=OFF/Course/Speed/Power/Height/Gain/Directivity CI-V 1A 05 0284
  [node 233 scr 0xfe] 'Course' (Course)
  [node 234 scr 0xff] 'Speed' (Speed)
  [item 389] 'Power' var=0x20481127 def=0  opts=0W/1W/4W/9W/16W/25W/36W/49W/64W/81W CI-V 1A 05 0287
  [item 390] 'Height' var=0x20481128 def=0  opts=3m/6m/12m/24m/49m/98m/195m/390m/780m/1561m CI-V 1A 05 0288
  [item 392] 'Gain' var=0x20481129 def=0  opts=0dB/1dB/2dB/3dB/4dB/5dB/6dB/7dB/8dB/9dB CI-V 1A 05 0289
  [item 393] 'Directivity' var=0x2048112a def=0  opts=Omni/45ﾟNE/90ﾟE/135ﾟSE/180ﾟS/225ﾟSW/270ﾟW/315ﾟNW/360ﾟN CI-V 1A 05 0290
  [item 394] 'SSID' var=0x2048112b def=0  opts=---/(-0)/-1/-2/-3/-4/-5/-6/-7/-8/-9/-10/-11/-12/-13/-14/-15/-A/-B/-C/-D/-E/-F/-G/-H/-I/-J/-K/-L/-M/-N/-O/-P/-Q/-R/-S/-T/-U/-V/-W/-X/-Y/-Z CI-V 1A 05 0291
  [item 395] 'Time Stamp' var=0x2048112c def=1  opts=OFF/DHM CI-V 1A 05 0292
== ROOT node 169 'ITEM' fn=0x20092a7c fl=0x1010008 (13 children, w3=1)
  [node 272 scr 0x125] 'Item Name' (Item Name)
  [item 397] 'Data Type' var=0x20481136 def=0  opts=Live Item/Killed Item CI-V 1A 05 0294
  [item 398] 'Symbol' var=0x20481137 def=57 0..74
  [node 178 scr 0xc7] 'Comment' (Comment)
  [node 176 scr 0xc5] 'Position' (POSITION)
    [node 230 scr 0xfb] 'LATITUDE:' (LATITUDE)
      (see above)
    [node 231 scr 0xfc] 'LONGITUDE:' (LONGITUDE)
      (see above)
    [node 232 scr 0xfd] 'ALTITUDE:' (ALTITUDE)
      (see above)
  [item 402] 'Data Extension' var=0x20481174 def=0  opts=OFF/Course/Speed/Power/Height/Gain/Directivity CI-V 1A 05 0298
  [node 235 scr 0x100] 'Course' (Course)
  [node 236 scr 0x101] 'Speed' (Speed)
  [item 405] 'Power' var=0x20481175 def=0  opts=0W/1W/4W/9W/16W/25W/36W/49W/64W/81W CI-V 1A 05 0301
  [item 406] 'Height' var=0x20481176 def=0  opts=3m/6m/12m/24m/49m/98m/195m/390m/780m/1561m CI-V 1A 05 0302
  [item 408] 'Gain' var=0x20481177 def=0  opts=0dB/1dB/2dB/3dB/4dB/5dB/6dB/7dB/8dB/9dB CI-V 1A 05 0303
  [item 409] 'Directivity' var=0x20481178 def=0  opts=Omni/45ﾟNE/90ﾟE/135ﾟSE/180ﾟS/225ﾟSW/270ﾟW/315ﾟNW/360ﾟN CI-V 1A 05 0304
  [item 410] 'SSID' var=0x20481179 def=0  opts=---/(-0)/-1/-2/-3/-4/-5/-6/-7/-8/-9/-10/-11/-12/-13/-14/-15/-A/-B/-C/-D/-E/-F/-G/-H/-I/-J/-K/-L/-M/-N/-O/-P/-Q/-R/-S/-T/-U/-V/-W/-X/-Y/-Z CI-V 1A 05 0305
== ROOT node 170 'WEATHER' fn=0x20092a7c fl=0x1010008 (4 children, w3=1)
  [item 411] 'Symbol' var=0x2048117c def=30 0..74
  [item 413] 'SSID' var=0x2048117b def=0  opts=---/(-0)/-1/-2/-3/-4/-5/-6/-7/-8/-9/-10/-11/-12/-13/-14/-15/-A/-B/-C/-D/-E/-F/-G/-H/-I/-J/-K/-L/-M/-N/-O/-P/-Q/-R/-S/-T/-U/-V/-W/-X/-Y/-Z CI-V 1A 05 0307
  [node 179 scr 0xc8] 'Comment' (Comment)
  [item 415] 'Time Stamp' var=0x204811a9 def=1  opts=OFF/DHM/HMS CI-V 1A 05 0309
== ROOT node 174 'POSITION EDIT' fn=0x20092a7c fl=0x101ff08 (4 children, w3=1)
  [node 230 scr 0xfb] 'LATITUDE:' (LATITUDE)
    (see above)
  [node 231 scr 0xfc] 'LONGITUDE:' (LONGITUDE)
    (see above)
  [node 232 scr 0xfd] 'ALTITUDE:' (ALTITUDE)
    (see above)
  [action 98] <<Write>>
== ROOT node 177 'POSITION EDIT' fn=0x20092a7c fl=0x101ff08 (4 children, w3=1)
  [node 230 scr 0xfb] 'LATITUDE:' (LATITUDE)
    (see above)
  [node 231 scr 0xfc] 'LONGITUDE:' (LONGITUDE)
    (see above)
  [node 232 scr 0xfd] 'ALTITUDE:' (ALTITUDE)
    (see above)
  [action 98] <<Write>>
== ROOT node 180 'NMEA SET' fn=0x20092a7c fl=0x101ff08 (2 children, w3=1)
  [item 416] 'GPS Sentence' var=0x2048171b def=0 0..1 CI-V 1A 05 0310
  [node 181 scr 0xca] 'GPS Message' (GPS Message)
== ROOT node 184 'GPS MEMORY DETAIL' fn=0x20098a2c fl=0x101ff23 (0 children, w3=0)
== ROOT node 186 '' fn=0x20097620 fl=0x1010008 (5 children, w3=769)
  [action 116] -- Blank --
  [action 92] (dynamic row)
  [action 92] (dynamic row)
  [action 92] (dynamic row)
  [action 92] (dynamic row)
== ROOT node 187 'GPS MEMORY' fn=0x200977fc fl=0x1010008 (7 children, w3=1)
  [node 276 scr 0x129] 'NAME:' (NAME)
  [item 423] 'DATE' var=0x20465be8 def=0 0..0
  [item 426] 'TIME' var=0x20465beb def=0 0..0
  [node 227 scr 0xf8] 'LATITUDE:' (LATITUDE)
  [node 228 scr 0xf9] 'LONGITUDE:' (LONGITUDE)
  [node 229 scr 0xfa] 'ALTITUDE:' (ALTITUDE)
  [item 429] 'GROUP' var=0x20465c02 def=0 0..26
== ROOT node 188 'GPS MEMORY EDIT' fn=0x2009780c fl=0x1010008 (9 children, w3=1)
  [node 276 scr 0x129] 'NAME:' (NAME)
    (see above)
  [item 423] 'DATE' var=0x20465be8 def=0 0..0
  [item 426] 'TIME' var=0x20465beb def=0 0..0
  [node 227 scr 0xf8] 'LATITUDE:' (LATITUDE)
    (see above)
  [node 228 scr 0xf9] 'LONGITUDE:' (LONGITUDE)
    (see above)
  [node 229 scr 0xfa] 'ALTITUDE:' (ALTITUDE)
    (see above)
  [item 429] 'GROUP' var=0x20465c02 def=0 0..26
  [action 96] <<Add Write>>
  [action 97] <<Overwrite>>
== ROOT node 189 'DESTINATION' fn=0x2009781c fl=0x1010008 (5 children, w3=769)
  [action 92] (dynamic row)
  [action 92] (dynamic row)
  [action 92] (dynamic row)
  [action 92] (dynamic row)
  [action 93] <<Move End>>
== ROOT node 192 'GPS MEMORY' fn=0x20092a7c fl=0x1010008 (5 children, w3=1)
  [action 90] (No Group)
  [action 91] (dynamic row)
  [action 91] (dynamic row)
  [action 91] (dynamic row)
  [action 91] (dynamic row)
== ROOT node 193 'GPS MEMORY' fn=0x20092a7c fl=0x1010008 (5 children, w3=1)
  [action 90] (No Group)
  [action 91] (dynamic row)
  [action 91] (dynamic row)
  [action 91] (dynamic row)
  [action 91] (dynamic row)
== ROOT node 194 'GPS MEMORY' fn=0x20092a7c fl=0x1010008 (5 children, w3=1)
  [action 90] (No Group)
  [action 91] (dynamic row)
  [action 91] (dynamic row)
  [action 91] (dynamic row)
  [action 91] (dynamic row)
== ROOT node 197 'SCAN SET' fn=0x20092a7c fl=0x1010008 (6 children, w3=1)
  [item 301] 'SCAN Speed' var=0x204816a1 def=1  opts=Slow/Fast CI-V 1A 05 0249
  [item 302] 'SCAN Resume' var=0x204816a2 def=1  opts=OFF/ON CI-V 1A 05 0250
  [item 303] 'Pause Timer' var=0x204816a3 def=4  opts=2sec/4sec/6sec/8sec/10sec/12sec/14sec/16sec/18sec/20sec/HOLD CI-V 1A 05 0251
  [item 304] 'Resume Timer' var=0x204816a4 def=2  opts=0sec/1sec/2sec/3sec/4sec/5sec/HOLD CI-V 1A 05 0252
  [item 305] 'Temporary Skip Timer' var=0x204816a5 def=0  opts=5min/10min/15min/While Scanning/While Powered ON CI-V 1A 05 0253
  [item 306] 'MAIN DIAL Operation (SCAN)' var=0x204816a6 def=1  opts=OFF/Up/Down CI-V 1A 05 0254
== ROOT node 198 'MEMORY' fn=0x20092a7c fl=0x1010008 (4 children, w3=769)
  [action 100] (dynamic row)
  [action 100] (dynamic row)
  [action 100] (dynamic row)
  [action 100] (dynamic row)
== ROOT node 199 'MEMORY' fn=0x20092a7c fl=0x1010008 (4 children, w3=769)
  [action 101] (dynamic row)
  [action 101] (dynamic row)
  [action 101] (dynamic row)
  [action 101] (dynamic row)
== ROOT node 200 'Link to Reflector' fn=0x20092a7c fl=0x1010008 (5 children, w3=1)
  [item 435] 'Link to Reflector' var=0x0 def=0 0..0
  [action 79] (dynamic row)
  [action 79] (dynamic row)
  [action 79] (dynamic row)
  [action 79] (dynamic row)
== ROOT node 201 'RX PICTURE' fn=0x20098dc8 fl=0x101002d (0 children, w3=0)
== ROOT node 202 'RX PICTURE HISTORY' fn=0x20098ee0 fl=0x101002e (0 children, w3=0)
== ROOT node 203 'TX PICTURE' fn=0x20099054 fl=0x101002f (0 children, w3=0)
== ROOT node 204 'TX PICTURE BLOCK SELECT' fn=0x20099098 fl=0x1010030 (0 children, w3=0)
== ROOT node 205 'TX PICTURE SET' fn=0x20092a7c fl=0x1010008 (4 children, w3=1)
  [node 206 scr 0xe3] 'TX Picture' (TX Picture Select)
    [action 123] (dynamic row)
    [action 123] (dynamic row)
    [action 123] (dynamic row)
    [action 123] (dynamic row)
  [item 438] 'Picture Size' var=0x20481725 def=1  opts=160×120/320×240/640×480
  [item 439] 'Picture Quality' var=0x20481726 def=1  opts=Low (25%)/Standard (50%)/High (75%)
  [node 207 scr 0xe4] 'Receiver' (RECEIVER)
    [action 86] ------
    [action 87] CQCQCQ
    [node 266 scr 0x11f] 'Direct Input' (DIRECT INPUT)
    [node 209 scr 0xe6] 'Your Call Sign' (YOUR CALL SIGN)
      [action 116] -- Blank --
      [action 54] (dynamic row)
      [action 54] (dynamic row)
      [action 54] (dynamic row)
      [action 54] (dynamic row)
    [node 210 scr 0xe7] 'RX History' (RX HISTORY)
      [action 55] (dynamic row)
      [action 55] (dynamic row)
      [action 55] (dynamic row)
      [action 55] (dynamic row)
== ROOT node 208 'TX PICTURE HISTORY' fn=0x200992d0 fl=0x1010032 (0 children, w3=0)
== ROOT node 211 'PRESET' fn=0x20092a7c fl=0x1010008 (5 children, w3=1)
  [action 118] (dynamic row)
  [action 118] (dynamic row)
  [action 118] (dynamic row)
  [action 118] (dynamic row)
  [action 118] (dynamic row)
== ROOT node 212 'PRESET' fn=0x200993cc fl=0x1010008 (29 children, w3=1)
  [node 279 scr 0x12c] 'Preset Name' (Preset Name)
  [item 441] 'Mode' var=0x204793ec def=0  opts=LSB/LSB-D/USB/USB-D/CW/CW-R/RTTY/RTTY-R/AM/AM-D/FM/FM-D/DV/DD
  [item 442] 'Filter' var=0x204793ed def=0  opts=FIL1/FIL2/FIL3
  [item 443] 'Filter BW (144M)' var=0x204793ee def=0 0..0
  [item 444] 'Filter BW (430M)' var=0x204793ef def=0 0..0
  [item 445] 'Filter BW (1200M)' var=0x204793f0 def=0 0..0
  [item 446] 'Filter Type' var=0x204793f1 def=0  opts=SHARP/SOFT
  [item 447] 'USB Output Select' var=0x204793fa def=0  opts=AF/IF
  [item 448] 'USB AF Output Level' var=0x204793fc def=0 0..255
  [item 449] 'USB AF SQL' var=0x204793fd def=0  opts=OFF (Open)/ON
  [item 450] 'USB IF Output Level' var=0x204793fe def=0 0..255
  [item 451] 'USB MOD Level' var=0x204793fb def=0 0..255
  [item 452] 'DATA MOD' var=0x204793f4 def=0  opts=MIC/ACC/MIC, ACC/USB/MIC, USB/LAN
  [item 453] 'SSB-D TX Bandwidth' var=0x204793f8 def=0 0..3
  [item 455] 'DATA OFF MOD' var=0x204793f3 def=0  opts=MIC/ACC/MIC, ACC/USB/MIC, USB/LAN
  [item 456] 'COMP' var=0x204793f2 def=0  opts=OFF/ON
  [item 457] 'SSB TBW' var=0x204793f5 def=0  opts=WIDE/MID/NAR
  [item 458] 'SSB TX Bandwidth' var=0x204793f6 def=0 0..3
  [item 460] 'USB SEND' var=0x204793ff def=0  opts=OFF/USB (A) DTR/USB (A) RTS/USB (B) DTR/USB (B) RTS
  [item 461] 'USB Keying (CW)' var=0x20479400 def=0  opts=OFF/USB (A) DTR/USB (A) RTS/USB (B) DTR/USB (B) RTS
  [item 462] 'USB Keying (RTTY)' var=0x20479401 def=0  opts=OFF/USB (A) DTR/USB (A) RTS/USB (B) DTR/USB (B) RTS
  [item 463] 'Inhibit Timer at USB Connection' var=0x20479402 def=0  opts=OFF/ON
  [item 464] 'CI-V Baud Rate' var=0x20479403 def=0  opts=4800/9600/19200/Auto
  [item 465] 'CI-V Address' var=0x20479404 def=0 2..223
  [item 466] 'CI-V Transceive' var=0x20479405 def=0  opts=OFF/ON
  [item 467] 'CI-V USB Port' var=0x20479406 def=0  opts=Link to [REMOTE]/Unlink from [REMOTE]
  [item 468] 'CI-V USB Baud Rate' var=0x20479407 def=0  opts=4800/9600/19200/38400/57600/115200/Auto
  [item 469] 'CI-V USB Echo Back' var=0x20479408 def=0  opts=OFF/ON
  [action 119] <<Write>>
== ROOT node 213 '' fn=0x200938e4 fl=0x1010009 (0 children, w3=0)
== ROOT node 215 'User Band Edge' fn=0x20048588 fl=0x101001c (0 children, w3=0)
== ROOT node 216 'Fixed Edges' fn=0x20048588 fl=0x101001c (0 children, w3=0)
== ROOT node 221 'Offset Frequency' fn=0x20048588 fl=0x101001c (0 children, w3=0)
== ROOT node 237 'MY CALL SIGN' fn=0x20048588 fl=0x1012d1c (0 children, w3=0)
== ROOT node 238 'YOUR CALL SIGN' fn=0x20048588 fl=0x1012d1c (0 children, w3=0)
== ROOT node 239 'RPT1 CALL SIGN' fn=0x20048588 fl=0x1012d1c (0 children, w3=0)
== ROOT node 240 'RPT2 CALL SIGN' fn=0x20048588 fl=0x1012d1c (0 children, w3=0)
== ROOT node 241 'MEMORY NAME' fn=0x20048588 fl=0x101001c (0 children, w3=0)
== ROOT node 242 'FILE NAME' fn=0x20048588 fl=0x101001c (0 children, w3=0)
== ROOT node 243 'VOICE TX RECORD' fn=0x20048588 fl=0x1010e1c (0 children, w3=0)
== ROOT node 244 'KEYER MEMORY' fn=0x20048588 fl=0x101001c (0 children, w3=0)
== ROOT node 245 'RTTY MEMORY' fn=0x20048588 fl=0x101001c (0 children, w3=0)
== ROOT node 260 'GROUP NAME' fn=0x20048588 fl=0x101001c (0 children, w3=0)
== ROOT node 263 'TX MESSAGE' fn=0x20048588 fl=0x101ff1c (0 children, w3=0)
== ROOT node 267 'GPS Message' fn=0x20048588 fl=0x101ff1c (0 children, w3=0)
== ROOT node 268 'Unproto Address' fn=0x20048588 fl=0x101ff1c (0 children, w3=0)
== ROOT node 269 'Comment' fn=0x20048588 fl=0x1012e1c (0 children, w3=0)
== ROOT node 271 'Comment' fn=0x20048588 fl=0x1012e1c (0 children, w3=0)
== ROOT node 273 'Comment' fn=0x20048588 fl=0x1012e1c (0 children, w3=0)
== ROOT node 274 'Comment' fn=0x20048588 fl=0x1012e1c (0 children, w3=0)
== ROOT node 275 'GROUP NAME' fn=0x20048588 fl=0x101001c (0 children, w3=0)
== ROOT node 278 'DTMF DIRECT INPUT' fn=0x200483d0 fl=0x101001d (0 children, w3=0)
```

## 8. SET item table (all 473 records)

Editor column: widget/layout/part:parts from +0x18. EEPROM: computed from the block table [I per address]. 1A 05: CI-V item number [C].

| # | Record | Label (EN) | RAM var | EEPROM | Size | Default | Range / options | Editor | 1A 05 |
|---|---|---|---|---|---|---|---|---|---|
| 0 | 0x202f967c | SSB RX HPF/LPF [RX HPF/LPF] | 0x204811c1 | 0x33f96 | 1 | 0 | 0..20 | 0x47/0x0d/0:2 | 0001 |
| 1 | 0x202f96b8 | SSB RX HPF/LPF [RX HPF/LPF] | 0x204811c8 | 0x33f9d | 1 | 25 | 5..25 | 0x47/0x0d/1:2 |  |
| 2 | 0x202f96f4 | SSB RX Bass [RX Bass] | 0x204811b3 | 0x33f88 | 1 | 5 | 0..10 | 0x06/0x0a/0:1 | 0002 |
| 3 | 0x202f9730 | SSB RX Treble [RX Treble] | 0x204811ba | 0x33f8f | 1 | 5 | 0..10 | 0x06/0x0a/0:1 | 0003 |
| 4 | 0x202f976c | AM RX HPF/LPF [RX HPF/LPF] | 0x204811c2 | 0x33f97 | 1 | 0 | 0..20 | 0x47/0x0d/0:2 | 0004 |
| 5 | 0x202f97a8 | AM RX HPF/LPF [RX HPF/LPF] | 0x204811c9 | 0x33f9e | 1 | 25 | 5..25 | 0x47/0x0d/1:2 |  |
| 6 | 0x202f97e4 | AM RX Bass [RX Bass] | 0x204811b4 | 0x33f89 | 1 | 5 | 0..10 | 0x06/0x0a/0:1 | 0005 |
| 7 | 0x202f9820 | AM RX Treble [RX Treble] | 0x204811bb | 0x33f90 | 1 | 5 | 0..10 | 0x06/0x0a/0:1 | 0006 |
| 8 | 0x202f985c | FM RX HPF/LPF [RX HPF/LPF] | 0x204811c3 | 0x33f98 | 1 | 0 | 0..20 | 0x47/0x0d/0:2 | 0007 |
| 9 | 0x202f9898 | FM RX HPF/LPF [RX HPF/LPF] | 0x204811ca | 0x33f9f | 1 | 25 | 5..25 | 0x47/0x0d/1:2 |  |
| 10 | 0x202f98d4 | FM RX Bass [RX Bass] | 0x204811b5 | 0x33f8a | 1 | 5 | 0..10 | 0x06/0x0a/0:1 | 0008 |
| 11 | 0x202f9910 | FM RX Treble [RX Treble] | 0x204811bc | 0x33f91 | 1 | 5 | 0..10 | 0x06/0x0a/0:1 | 0009 |
| 12 | 0x202f994c | DV RX HPF/LPF [RX HPF/LPF] | 0x204811c4 | 0x33f99 | 1 | 0 | 0..20 | 0x47/0x0d/0:2 | 0010 |
| 13 | 0x202f9988 | DV RX HPF/LPF [RX HPF/LPF] | 0x204811cb | 0x33fa0 | 1 | 25 | 5..25 | 0x47/0x0d/1:2 |  |
| 14 | 0x202f99c4 | DV RX Bass [RX Bass] | 0x204811b6 | 0x33f8b | 1 | 5 | 0..10 | 0x06/0x0a/0:1 | 0011 |
| 15 | 0x202f9a00 | DV RX Treble [RX Treble] | 0x204811bd | 0x33f92 | 1 | 5 | 0..10 | 0x06/0x0a/0:1 | 0012 |
| 16 | 0x202f9a3c | CW RX HPF/LPF [RX HPF/LPF] | 0x204811c5 | 0x33f9a | 1 | 0 | 0..20 | 0x47/0x0d/0:2 | 0013 |
| 17 | 0x202f9a78 | CW RX HPF/LPF [RX HPF/LPF] | 0x204811cc | 0x33fa1 | 1 | 25 | 5..25 | 0x47/0x0d/1:2 |  |
| 18 | 0x202f9ab4 | RTTY RX HPF/LPF [RX HPF/LPF] | 0x204811c6 | 0x33f9b | 1 | 0 | 0..20 | 0x47/0x0d/0:2 | 0014 |
| 19 | 0x202f9af0 | RTTY RX HPF/LPF [RX HPF/LPF] | 0x204811cd | 0x33fa2 | 1 | 25 | 5..25 | 0x47/0x0d/1:2 |  |
| 20 | 0x202f9b2c | SSB TX Bass [TX Bass] | 0x204811ab | 0x33f80 | 1 | 5 | 0..10 | 0x06/0x0a/0:1 | 0015 |
| 21 | 0x202f9b68 | SSB TX Treble [TX Treble] | 0x204811af | 0x33f84 | 1 | 5 | 0..10 | 0x06/0x0a/0:1 | 0016 |
| 22 | 0x202f9ba4 | SSB TBW (WIDE) [TBW (WIDE)] | 0x204811cf | 0x33fa4 | 1 | 0 | 0..3 | 0x48/0x0d/0:2 | 0017 |
| 23 | 0x202f9be0 | SSB TBW (WIDE) [TBW (WIDE)] | 0x204811d0 | 0x33fa5 | 1 | 3 | 0..3 | 0x48/0x0d/1:2 |  |
| 24 | 0x202f9c1c | SSB TBW (MID) [TBW (MID)] | 0x204811d1 | 0x33fa6 | 1 | 2 | 0..3 | 0x48/0x0d/0:2 | 0018 |
| 25 | 0x202f9c58 | SSB TBW (MID) [TBW (MID)] | 0x204811d2 | 0x33fa7 | 1 | 1 | 0..3 | 0x48/0x0d/1:2 |  |
| 26 | 0x202f9c94 | SSB TBW (NAR) [TBW (NAR)] | 0x204811d3 | 0x33fa8 | 1 | 3 | 0..3 | 0x48/0x0d/0:2 | 0019 |
| 27 | 0x202f9cd0 | SSB TBW (NAR) [TBW (NAR)] | 0x204811d4 | 0x33fa9 | 1 | 0 | 0..3 | 0x48/0x0d/1:2 |  |
| 28 | 0x202f9d0c | SSB-D TBW [TBW] | 0x204811d5 | 0x33faa | 1 | 2 | 0..3 | 0x48/0x0d/0:2 | 0020 |
| 29 | 0x202f9d48 | SSB-D TBW [TBW] | 0x204811d6 | 0x33fab | 1 | 1 | 0..3 | 0x48/0x0d/1:2 |  |
| 30 | 0x202f9d84 | AM TX Bass [TX Bass] | 0x204811ac | 0x33f81 | 1 | 5 | 0..10 | 0x06/0x0a/0:1 | 0021 |
| 31 | 0x202f9dc0 | AM TX Treble [TX Treble] | 0x204811b0 | 0x33f85 | 1 | 5 | 0..10 | 0x06/0x0a/0:1 | 0022 |
| 32 | 0x202f9dfc | FM TX Bass [TX Bass] | 0x204811ad | 0x33f82 | 1 | 5 | 0..10 | 0x06/0x0a/0:1 | 0023 |
| 33 | 0x202f9e38 | FM TX Treble [TX Treble] | 0x204811b1 | 0x33f86 | 1 | 5 | 0..10 | 0x06/0x0a/0:1 | 0024 |
| 34 | 0x202f9e74 | DV TX Bass [TX Bass] | 0x204811ae | 0x33f83 | 1 | 5 | 0..10 | 0x06/0x0a/0:1 | 0025 |
| 35 | 0x202f9eb0 | DV TX Treble [TX Treble] | 0x204811b2 | 0x33f87 | 1 | 5 | 0..10 | 0x06/0x0a/0:1 | 0026 |
| 36 | 0x202f9eec | Beep Level | 0x204811d7 | 0x33fac | 1 | 128 | 0..255 | 0x04/0x0a/0:1 | 0027 |
| 37 | 0x202f9f28 | Beep Level Limit | 0x204811d8 | 0x33fad | 1 | 1 | OFF/ON | 0x03/0x09/0:1 | 0028 |
| 38 | 0x202f9f64 | Beep (Confirmation) | 0x204811d9 | 0x33fae | 1 | 1 | OFF/ON | 0x03/0x09/0:1 | 0029 |
| 39 | 0x202f9fa0 | Home CH Beep | 0x204811da | 0x33faf | 1 | 1 | OFF/ON | 0x03/0x09/0:1 | 0340 |
| 40 | 0x202f9fdc | Band Edge Beep | 0x204811ef | 0x33fc4 | 1 | 1 | OFF/ON (Default)/ON (User)/ON (User) & TX Limit | 0x03/0x09/0:1 | 0030 |
| 41 | 0x202fa018 | Beep Sound (MAIN) | 0x204811f0 | 0x33fc5 | 1 | 100 | 50..200 | 0x37/0x0b/0:1 | 0031 |
| 42 | 0x202fa054 | Beep Sound (SUB) | 0x204811f1 | 0x33fc6 | 1 | 100 | 50..200 | 0x37/0x0b/0:1 | 0032 |
| 43 | 0x202fa090 | Speaker/Phones | 0x20481227 | 0x33ffc | 1 | 0 | OFF/ON | 0x03/0x09/0:1 | 0033 |
| 44 | 0x202fa0cc | USB | 0x20481228 | 0x33ffd | 1 | 0 | OFF/ON | 0x03/0x09/0:1 | 0034 |
| 45 | 0x202fa108 | LAN | 0x20481229 | 0x33ffe | 1 | 0 | OFF/ON | 0x03/0x09/0:1 | 0035 |
| 46 | 0x202fa144 | RF/SQL Control | 0x204811f2 | 0x33fc7 | 1 | 2 | Auto/SQL/RF+SQL | 0x03/0x09/0:1 | 0036 |
| 47 | 0x202fa180 | FM/DV Center Error | 0x204811f3 | 0x33fc8 | 1 | 1 | OFF/ON | 0x03/0x09/0:1 | 0037 |
| 48 | 0x202fa1bc | TX Delay (144M) [144M] | 0x204811f4 | 0x33fc9 | 1 | 0 | OFF/10ms/15ms/20ms/25ms/30ms | 0x03/0x09/0:1 | 0038 |
| 49 | 0x202fa1f8 | TX Delay (430M) [430M] | 0x204811f5 | 0x33fca | 1 | 0 | OFF/10ms/15ms/20ms/25ms/30ms | 0x03/0x09/0:1 | 0039 |
| 50 | 0x202fa234 | TX Delay (1200M) [1200M] | 0x204811f6 | 0x33fcb | 1 | 0 | OFF/10ms/15ms/20ms/25ms/30ms | 0x03/0x09/0:1 | 0040 |
| 51 | 0x202fa270 | Time-Out Timer | 0x204811f7 | 0x33fcc | 1 | 0 | OFF/3min/5min/10min/20min/30min | 0x03/0x09/0:1 | 0041 |
| 52 | 0x202fa2ac | PTT Lock | 0x204811f8 | 0x33fcd | 1 | 0 | OFF/ON | 0x03/0x09/0:1 | 0042 |
| 53 | 0x202fa2e8 | Quick SPLIT | 0x204811f9 | 0x33fce | 1 | 1 | OFF/ON | 0x03/0x09/0:1 | 0043 |
| 54 | 0x202fa324 | (cont.) | 0x204811fa | 0x33fcf | 2 | 0 | -9999..9999 | 0xff/0x1c/0:1 | 0044 |
| 55 | 0x202fa360 | SPLIT LOCK | 0x204811fc | 0x33fd1 | 1 | 0 | OFF/ON | 0x03/0x09/0:1 | 0045 |
| 56 | 0x202fa39c | Auto Repeater | 0x204811fd | 0x33fd2 | 1 | 1 | OFF/ON (DUP)/ON (DUP,TONE) | 0x03/0x09/0:1 | 0046 |
| 57 | 0x202fa3d8 | Auto Repeater | 0x204811fd | 0x33fd2 | 1 | 2 | OFF/ON/ON | 0x03/0x09/0:1 |  |
| 58 | 0x202fa414 | RTTY Mark Frequency | 0x204811fe | 0x33fd3 | 1 | 2 | 1275/1615/2125 | 0x03/0x09/0:1 | 0047 |
| 59 | 0x202fa450 | RTTY Shift Width | 0x204811ff | 0x33fd4 | 1 | 0 | 170/200/425 | 0x03/0x09/0:1 | 0048 |
| 60 | 0x202fa48c | RTTY Keying Polarity | 0x20481200 | 0x33fd5 | 1 | 0 | Normal/Reverse | 0x03/0x09/0:1 | 0049 |
| 61 | 0x202fa4c8 | SPEECH Language | 0x20481201 | 0x33fd6 | 1 | 0 | English/Japanese | 0x03/0x09/0:1 | 0050 |
| 62 | 0x202fa504 | Alphabet | 0x20481202 | 0x33fd7 | 1 | 0 | Normal/Phonetic Code | 0x03/0x09/0:1 | 0051 |
| 63 | 0x202fa540 | SPEECH Speed | 0x20481203 | 0x33fd8 | 1 | 1 | Slow/Fast | 0x03/0x09/0:1 | 0052 |
| 64 | 0x202fa57c | RX Call Sign SPEECH | 0x20481204 | 0x33fd9 | 1 | 1 | OFF/ON (Kerchunk)/ON (All) | 0x03/0x09/0:1 | 0053 |
| 65 | 0x202fa5b8 | RX>CS SPEECH | 0x20481205 | 0x33fda | 1 | 1 | OFF/ON | 0x03/0x09/0:1 | 0054 |
| 66 | 0x202fa5f4 | S-Level SPEECH | 0x20481206 | 0x33fdb | 1 | 1 | OFF/ON | 0x03/0x09/0:1 | 0055 |
| 67 | 0x202fa630 | MODE SPEECH | 0x20481207 | 0x33fdc | 1 | 0 | OFF/ON | 0x03/0x09/0:1 | 0056 |
| 68 | 0x202fa66c | SPEECH Level | 0x20481208 | 0x33fdd | 1 | 128 | 0..255 | 0x04/0x0a/0:1 | 0057 |
| 69 | 0x202fa6a8 | [SPEECH/LOCK] Switch | 0x20481209 | 0x33fde | 1 | 0 | SPEECH/LOCK/LOCK/SPEECH | 0x03/0x09/0:1 | 0058 |
| 70 | 0x202fa6e4 | Lock Function | 0x2048120a | 0x33fdf | 1 | 0 | MAIN DIAL/PANEL | 0x03/0x09/0:1 | 0059 |
| 71 | 0x202fa720 | Memo Pad Quantity | 0x2048120b | 0x33fe0 | 1 | 0 | 5/10 | 0x03/0x09/0:1 | 0060 |
| 72 | 0x202fa75c | MAIN DIAL Auto TS | 0x2048120c | 0x33fe1 | 1 | 2 | OFF/Low/High | 0x03/0x09/0:1 | 0061 |
| 73 | 0x202fa798 | MIC Up/Down Speed | 0x2048120d | 0x33fe2 | 1 | 1 | Slow/Fast | 0x03/0x09/0:1 | 0062 |
| 74 | 0x202fa7d4 | [VOX/BK-IN] Key [[VOX/BK-IN]] | 0x2048121d | 0x33ff2 | 1 | 0 | VOX/BK-IN/CD/PRESET/Home CH/Temporary Skip/Voice/Keyer/RTTY Memory 1/Voice/Keyer/RTTY Memory 2/Voice/Keyer/RTTY Memory 3 | 0x03/0x09/0:1 | 0343 |
| 75 | 0x202fa810 | [AUTOTUNE/AFC] Key [[AUTOTUNE/AFC]] | 0x2048121e | 0x33ff3 | 1 | 0 | AUTOTUNE/AFC/AUTOTUNE/AFC/RX>CS/TONE/RX>CS/CD/CD/RX>CS/PRESET/PRESET/RX>CS/Home CH/Home CH/RX>CS/Temporary Skip/Temporar | 0x03/0x09/0:1 | 0344 |
| 76 | 0x202fa84c | [TONE/RX>CS] Key [[TONE/RX>CS]] | 0x2048121f | 0x33ff4 | 1 | 1 | AUTOTUNE/AFC/TONE/RX>CS/CD/RX>CS/PRESET/RX>CS/Home CH/RX>CS/Temporary Skip/RX>CS | 0x03/0x09/0:1 | 0345 |
| 77 | 0x202fa888 | [UP] Key [[UP]] | 0x20481220 | 0x33ff5 | 1 | 3 | ---/UP/DOWN/UP (VFO: kHz)/DOWN (VFO: kHz)/XFC/CALL/VFO/MEMO/DR/FROM/TO (DR)/Home CH/BAND UP/BAND DOWN/SCAN/Temporary Ski | 0x03/0x09/0:1 | 0346 |
| 78 | 0x202fa8c4 | [DN] Key [[DN]] | 0x20481221 | 0x33ff6 | 1 | 4 | ---/UP/DOWN/UP (VFO: kHz)/DOWN (VFO: kHz)/XFC/CALL/VFO/MEMO/DR/FROM/TO (DR)/Home CH/BAND UP/BAND DOWN/SCAN/Temporary Ski | 0x03/0x09/0:1 | 0347 |
| 79 | 0x202fa900 | AFC Limit | 0x2048120e | 0x33fe3 | 1 | 1 | OFF/ON | 0x03/0x09/0:1 | 0063 |
| 80 | 0x202fa93c | [NOTCH] Switch (SSB) | 0x2048120f | 0x33fe4 | 1 | 2 | Auto/Manual/Auto/Manual | 0x03/0x09/0:1 | 0064 |
| 81 | 0x202fa978 | [NOTCH] Switch (AM) | 0x20481210 | 0x33fe5 | 1 | 2 | Auto/Manual/Auto/Manual | 0x03/0x09/0:1 | 0065 |
| 82 | 0x202fa9b4 | SSB/CW Synchronous Tuning | 0x20481211 | 0x33fe6 | 1 | 0 | OFF/ON | 0x03/0x09/0:1 | 0066 |
| 83 | 0x202fa9f0 | CW Normal Side | 0x20481212 | 0x33fe7 | 1 | 1 | LSB/USB | 0x03/0x09/0:1 | 0067 |
| 84 | 0x202faa2c | Keyboard Type | 0x20481218 | 0x33fed | 1 | 1 | Ten-key/Full Keyboard | 0x03/0x09/0:1 | 0068 |
| 85 | 0x202faa68 | Full Keyboard Layout | 0x20481219 | 0x33fee | 1 | 0 | English/German/French | 0x03/0x09/0:1 | 0069 |
| 86 | 0x202faaa4 | Screen Capture [POWER] Switch | 0x20481216 | 0x33feb | 1 | 0 | OFF/ON | 0x03/0x09/0:1 | 0070 |
| 87 | 0x202faae0 | Screen Capture File Type | 0x20481217 | 0x33fec | 1 | 0 | PNG/BMP | 0x03/0x09/0:1 | 0071 |
| 88 | 0x202fab1c | REF Adjust | 0x2048121a | 0x33fef | 1 | 128 | 0..255 | 0x14/0x16/0:2 | 0072 |
| 89 | 0x202fab58 | REF Adjust | 0x2048121b | 0x33ff0 | 1 | 128 | 0..255 | 0x14/0x16/1:2 | 0073 |
| 90 | 0x202fab94 | External P.AMP (144M) [144M] | 0x20481213 | 0x33fe8 | 1 | 0 | OFF/ON | 0x03/0x09/0:1 | 0093 |
| 91 | 0x202fabd0 | External P.AMP (430M) [430M] | 0x20481214 | 0x33fe9 | 1 | 0 | OFF/ON | 0x03/0x09/0:1 | 0094 |
| 92 | 0x202fac0c | External P.AMP (1200M) [1200M] | 0x20481215 | 0x33fea | 1 | 0 | OFF/ON | 0x03/0x09/0:1 | 0095 |
| 93 | 0x202fac48 | External Speaker Separate | 0x20481224 | 0x33ff9 | 1 | 0 | Separate/Mix | 0x03/0x09/0:1 | 0096 |
| 94 | 0x202fac84 | Phones Level [Level] | 0x20481225 | 0x33ffa | 1 | 15 | 0..30 | 0x36/0x0a/0:1 | 0097 |
| 95 | 0x202facc0 | Phones L/R Mix [L/R Mix] | 0x20481226 | 0x33ffb | 1 | 2 | Separate/Mix/Auto | 0x03/0x09/0:1 | 0098 |
| 96 | 0x202facfc | ACC AF/SQL Output Select [AF/SQL Output Select] | 0x2048122a | 0x33fff | 1 | 0 | MAIN/SUB | 0x03/0x09/0:1 | 0099 |
| 97 | 0x202fad38 | ACC Output Select [Output Select] | 0x2048122b | 0x34000 | 1 | 0 | AF/IF | 0x03/0x09/0:1 | 0100 |
| 98 | 0x202fad74 | ACC AF Output Level [AF Output Level] | 0x2048122c | 0x34001 | 1 | 128 | 0..255 | 0x04/0x0a/0:1 | 0101 |
| 99 | 0x202fadb0 | ACC AF SQL [AF SQL] | 0x2048122d | 0x34002 | 1 | 0 | OFF (Open)/ON | 0x03/0x09/0:1 | 0102 |
| 100 | 0x202fadec | ACC AF Beep/Speech... Output [AF Beep/Speech... Output] | 0x2048122e | 0x34003 | 1 | 0 | OFF/ON | 0x03/0x09/0:1 | 0103 |
| 101 | 0x202fae28 | ACC IF Output Level [IF Output Level] | 0x2048122f | 0x34004 | 1 | 128 | 0..255 | 0x04/0x0a/0:1 | 0104 |
| 102 | 0x202fae64 | USB Output Select [Output Select] | 0x20481230 | 0x34005 | 1 | 0 | AF/IF | 0x03/0x09/0:1 | 0105 |
| 103 | 0x202faea0 | USB AF Output Level [AF Output Level] | 0x20481231 | 0x34006 | 1 | 128 | 0..255 | 0x04/0x0a/0:1 | 0106 |
| 104 | 0x202faedc | USB AF SQL [AF SQL] | 0x20481232 | 0x34007 | 1 | 0 | OFF (Open)/ON | 0x03/0x09/0:1 | 0107 |
| 105 | 0x202faf18 | USB AF Beep/Speech... Output [AF Beep/Speech... Output] | 0x20481233 | 0x34008 | 1 | 0 | OFF/ON | 0x03/0x09/0:1 | 0108 |
| 106 | 0x202faf54 | USB IF Output Level [IF Output Level] | 0x20481234 | 0x34009 | 1 | 128 | 0..255 | 0x04/0x0a/0:1 | 0109 |
| 107 | 0x202faf90 | LAN Output Select [Output Select] | 0x20481235 | 0x3400a | 1 | 0 | AF/IF | 0x03/0x09/0:1 | 0110 |
| 108 | 0x202fafcc | LAN AF SQL [AF SQL] | 0x20481236 | 0x3400b | 1 | 1 | OFF (Open)/ON | 0x03/0x09/0:1 | 0111 |
| 109 | 0x202fb008 | ACC MOD Level | 0x20481237 | 0x3400c | 1 | 128 | 0..255 | 0x04/0x0a/0:1 | 0112 |
| 110 | 0x202fb044 | USB MOD Level | 0x20481238 | 0x3400d | 1 | 128 | 0..255 | 0x04/0x0a/0:1 | 0113 |
| 111 | 0x202fb080 | LAN MOD Level | 0x20481239 | 0x3400e | 1 | 128 | 0..255 | 0x04/0x0a/0:1 | 0114 |
| 112 | 0x202fb0bc | DATA OFF MOD | 0x2048123a | 0x3400f | 1 | 2 | MIC/ACC/MIC, ACC/USB/MIC, USB/LAN | 0x03/0x09/0:1 | 0115 |
| 113 | 0x202fb0f8 | DATA MOD | 0x2048123b | 0x34010 | 1 | 1 | MIC/ACC/MIC, ACC/USB/MIC, USB/LAN | 0x03/0x09/0:1 | 0116 |
| 114 | 0x202fb134 | ACC SEND Output (144M) [144M] | 0x2048123c | 0x34011 | 1 | 1 | OFF/ON | 0x03/0x09/0:1 | 0117 |
| 115 | 0x202fb170 | ACC SEND Output (430M) [430M] | 0x2048123d | 0x34012 | 1 | 1 | OFF/ON | 0x03/0x09/0:1 | 0118 |
| 116 | 0x202fb1ac | ACC SEND Output (1200M) [1200M] | 0x2048123e | 0x34013 | 1 | 1 | OFF/ON | 0x03/0x09/0:1 | 0119 |
| 117 | 0x202fb1e8 | USB SEND | 0x2048123f | 0x34014 | 1 | 0 | OFF/USB (A) DTR/USB (A) RTS/USB (B) DTR/USB (B) RTS | 0x03/0x09/0:1 | 0120 |
| 118 | 0x202fb224 | USB Keying (CW) | 0x20481240 | 0x34015 | 1 | 0 | OFF/USB (A) DTR/USB (A) RTS/USB (B) DTR/USB (B) RTS | 0x03/0x09/0:1 | 0121 |
| 119 | 0x202fb260 | USB Keying (RTTY) | 0x20481241 | 0x34016 | 1 | 0 | OFF/USB (A) DTR/USB (A) RTS/USB (B) DTR/USB (B) RTS | 0x03/0x09/0:1 | 0122 |
| 120 | 0x202fb29c | Inhibit Timer at USB Connection | 0x20481242 | 0x34017 | 1 | 1 | OFF/ON | 0x03/0x09/0:1 | 0123 |
| 121 | 0x202fb2d8 | PTT Port Function | 0x20481730 | 0x34505 | 1 | 1 | PTT Input/PTT Input + SEND Output | 0x03/0x09/0:1 | 0341 |
| 122 | 0x202fb314 | External Keypad (VOICE) [VOICE] | 0x20481243 | 0x34018 | 1 | 0 | OFF/ON | 0x03/0x09/0:1 | 0124 |
| 123 | 0x202fb350 | External Keypad (KEYER) [KEYER] | 0x20481244 | 0x34019 | 1 | 0 | OFF/ON | 0x03/0x09/0:1 | 0125 |
| 124 | 0x202fb38c | External Keypad (RTTY) [RTTY] | 0x20481245 | 0x3401a | 1 | 0 | OFF/ON | 0x03/0x09/0:1 | 0126 |
| 125 | 0x202fb3c8 | CI-V Baud Rate | 0x20481246 | 0x3401b | 1 | 3 | 4800/9600/19200/Auto | 0x03/0x09/0:1 |  |
| 126 | 0x202fb404 | CI-V Address | 0x20481247 | 0x3401c | 1 | 162 | 2..223 | 0x3b/0x0b/0:1 |  |
| 127 | 0x202fb440 | CI-V Transceive | 0x20481248 | 0x3401d | 1 | 1 | OFF/ON | 0x03/0x09/0:1 | 0127 |
| 128 | 0x202fb47c | USB/LAN...→REMOTE Transceive Address | 0x20481249 | 0x3401e | 1 | 0 | 0..223 | 0x3b/0x0b/0:1 | 0128 |
| 129 | 0x202fb4b8 | CI-V USB Port | 0x2048124a | 0x3401f | 1 | 1 | Link to [REMOTE]/Unlink from [REMOTE] | 0x03/0x09/0:1 | 0129 |
| 130 | 0x202fb4f4 | CI-V USB Baud Rate | 0x2048124b | 0x34020 | 1 | 6 | 4800/9600/19200/38400/57600/115200/Auto | 0x03/0x09/0:1 |  |
| 131 | 0x202fb530 | CI-V USB Echo Back | 0x2048124c | 0x34021 | 1 | 0 | OFF/ON | 0x03/0x09/0:1 | 0130 |
| 132 | 0x202fb56c | CI-V DATA Baud Rate | 0x2048124d | 0x34022 | 1 | 1 | 4800/9600/19200 | 0x03/0x09/0:1 |  |
| 133 | 0x202fb5a8 | CI-V DATA Echo Back | 0x2048124e | 0x34023 | 1 | 0 | OFF/ON | 0x03/0x09/0:1 | 0131 |
| 134 | 0x202fb5e4 | USB (B) Function | 0x2048124f | 0x34024 | 1 | 0 | OFF/RTTY Decode/DV Data | 0x03/0x09/0:1 | 0132 |
| 135 | 0x202fb620 | DATA Function | 0x20481250 | 0x34025 | 1 | 3 | OFF/RTTY Decode/DV Data/GPS/Weather/CI-V | 0x03/0x09/0:1 | 0133 |
| 136 | 0x202fb65c | GPS Out | 0x20481251 | 0x34026 | 1 | 0 | OFF/DATA→USB (B) | 0x03/0x09/0:1 | 0134 |
| 137 | 0x202fb698 | DV Data/GPS Out Baud Rate | 0x20481252 | 0x34027 | 1 | 1 | 4800/9600 | 0x03/0x09/0:1 | 0135 |
| 138 | 0x202fb6d4 | RTTY Decode Baud Rate | 0x20481253 | 0x34028 | 1 | 1 | 4800/9600/19200/38400 | 0x03/0x09/0:1 | 0136 |
| 139 | 0x202fb710 | DHCP (Valid after Restart) | 0x20481254 | 0x34029 | 1 | 1 | OFF/ON | 0x09/0x09/0:1 | 0137 |
| 140 | 0x202fb74c | (cont.) | 0x20481255 | 0x3402a | 1 | 192 | 0..255 | 0xff/0x1c/0:4 | 0138,0139 |
| 141 | 0x202fb788 | (cont.) | 0x20481256 | 0x3402b | 1 | 168 | 0..255 | 0xff/0x1c/1:4 |  |
| 142 | 0x202fb7c4 | (cont.) | 0x20481257 | 0x3402c | 1 | 0 | 0..255 | 0xff/0x1c/2:4 |  |
| 143 | 0x202fb800 | (cont.) | 0x20481258 | 0x3402d | 1 | 10 | 0..255 | 0xff/0x1c/3:4 |  |
| 144 | 0x202fb83c | Subnet Mask (Valid after Restart) | 0x20481259 | 0x3402e | 1 | 24 | 1..30 | 0x41/0x0b/0:1 | 0140 |
| 145 | 0x202fb878 | (cont.) | 0x2048125a | 0x3402f | 1 | 0 | 0..255 | 0xff/0x1c/0:4 | 0141 |
| 146 | 0x202fb8b4 | (cont.) | 0x2048125b | 0x34030 | 1 | 0 | 0..255 | 0xff/0x1c/1:4 |  |
| 147 | 0x202fb8f0 | (cont.) | 0x2048125c | 0x34031 | 1 | 0 | 0..255 | 0xff/0x1c/2:4 |  |
| 148 | 0x202fb92c | (cont.) | 0x2048125d | 0x34032 | 1 | 0 | 0..255 | 0xff/0x1c/3:4 |  |
| 149 | 0x202fb968 | (cont.) | 0x2048125e | 0x34033 | 1 | 0 | 0..255 | 0xff/0x1c/0:4 | 0142 |
| 150 | 0x202fb9a4 | (cont.) | 0x2048125f | 0x34034 | 1 | 0 | 0..255 | 0xff/0x1c/1:4 |  |
| 151 | 0x202fb9e0 | (cont.) | 0x20481260 | 0x34035 | 1 | 0 | 0..255 | 0xff/0x1c/2:4 |  |
| 152 | 0x202fba1c | (cont.) | 0x20481261 | 0x34036 | 1 | 0 | 0..255 | 0xff/0x1c/3:4 |  |
| 153 | 0x202fba58 | (cont.) | 0x20481262 | 0x34037 | 1 | 0 | 0..255 | 0xff/0x1c/0:4 | 0143 |
| 154 | 0x202fba94 | (cont.) | 0x20481263 | 0x34038 | 1 | 0 | 0..255 | 0xff/0x1c/1:4 |  |
| 155 | 0x202fbad0 | (cont.) | 0x20481264 | 0x34039 | 1 | 0 | 0..255 | 0xff/0x1c/2:4 |  |
| 156 | 0x202fbb0c | (cont.) | 0x20481265 | 0x3403a | 1 | 0 | 0..255 | 0xff/0x1c/3:4 |  |
| 157 | 0x202fbb48 | (cont.) | 0x20481266 | 0x3403b | 15 | - | string/blob 15 B | 0xff/0x1c/0:1 | 0144 |
| 158 | 0x202fbb84 | Network Control (Valid after Restart) | 0x20481275 | 0x3404a | 1 | 0 | OFF/ON | 0x03/0x09/0:1 | 0145 |
| 159 | 0x202fbbc0 | Power OFF Setting (for Remote Control) | 0x20481276 | 0x3404b | 1 | 0 | Shutdown only/Standby/Shutdown | 0x03/0x09/0:1 | 0146 |
| 160 | 0x202fbbfc | Control Port (UDP) (Valid after Restart) | 0x20481277 | 0x3404c | 2 | 50001 | 1..65535 | 0x42/0x0b/0:1 | 0147 |
| 161 | 0x202fbc38 | Serial Port (UDP) (Valid after Restart) | 0x20481279 | 0x3404e | 2 | 50002 | 1..65535 | 0x42/0x0b/0:1 | 0148 |
| 162 | 0x202fbc74 | Audio Port (UDP) (Valid after Restart) | 0x2048127b | 0x34050 | 2 | 50003 | 1..65535 | 0x42/0x0b/0:1 | 0149 |
| 163 | 0x202fbcb0 | Internet Access Line (Valid after Restart) | 0x2048127d | 0x34052 | 1 | 0 | FTTH/ADSL/CATV | 0x03/0x09/0:1 | 0150 |
| 164 | 0x202fbcec | (cont.) | 0x2048127e | 0x34053 | 16 | - | string/blob 16 B | 0xff/0x1c/0:1 |  |
| 165 | 0x202fbd28 | (cont.) | 0x2048128e | 0x34063 | 16 | - | string/blob 16 B | 0xff/0x1c/0:1 |  |
| 166 | 0x202fbd64 | Network User1 Administrator | 0x2048129e | 0x34073 | 1 | 0 | NO/YES | 0x03/0x09/0:1 |  |
| 167 | 0x202fbda0 | (cont.) | 0x2048129f | 0x34074 | 16 | - | string/blob 16 B | 0xff/0x1c/0:1 |  |
| 168 | 0x202fbddc | (cont.) | 0x204812af | 0x34084 | 16 | - | string/blob 16 B | 0xff/0x1c/0:1 |  |
| 169 | 0x202fbe18 | Network User2 Administrator | 0x204812bf | 0x34094 | 1 | 0 | NO/YES | 0x03/0x09/0:1 |  |
| 170 | 0x202fbe54 | (cont.) | 0x2048144c | 0x34221 | 16 | - | string/blob 16 B | 0xff/0x1c/0:1 | 0151 |
| 171 | 0x202fbe90 | LCD Backlight | 0x20481598 | 0x3436d | 1 | 128 | 0..255 | 0x04/0x0a/0:1 | 0152 |
| 172 | 0x202fbecc | Display Type | 0x20481599 | 0x3436e | 1 | 0 | A/B | 0x03/0x09/0:1 | 0153 |
| 173 | 0x202fbf08 | Display Font | 0x2048159a | 0x3436f | 1 | 0 | Basic/Round | 0x03/0x09/0:1 | 0154 |
| 174 | 0x202fbf44 | Meter Peak Hold | 0x2048159b | 0x34370 | 1 | 1 | OFF/ON | 0x03/0x09/0:1 | 0155 |
| 175 | 0x202fbf80 | Memory Name | 0x2048159c | 0x34371 | 1 | 1 | OFF/ON | 0x03/0x09/0:1 | 0156 |
| 176 | 0x202fbfbc | MN-Q Popup (MN OFF→ON) | 0x2048159d | 0x34372 | 1 | 1 | OFF/ON | 0x03/0x09/0:1 | 0157 |
| 177 | 0x202fbff8 | BW Popup (PBT) | 0x2048159e | 0x34373 | 1 | 1 | OFF/ON | 0x03/0x09/0:1 | 0158 |
| 178 | 0x202fc034 | BW Popup (FIL) | 0x2048159f | 0x34374 | 1 | 1 | OFF/ON | 0x03/0x09/0:1 | 0159 |
| 179 | 0x202fc070 | RX Call Sign Display | 0x204815a0 | 0x34375 | 1 | 1 | OFF/Normal/RX Hold/Hold | 0x03/0x09/0:1 | 0160 |
| 180 | 0x202fc0ac | RX Position Indicator | 0x204815a1 | 0x34376 | 1 | 1 | OFF/ON | 0x03/0x09/0:1 | 0161 |
| 181 | 0x202fc0e8 | RX Position Display | 0x204815a2 | 0x34377 | 1 | 1 | OFF/ON (Main/Sub)/ON (Main Only) | 0x03/0x09/0:1 | 0162 |
| 182 | 0x202fc124 | RX Position Display Timer | 0x204815a3 | 0x34378 | 1 | 1 | 5sec/10sec/15sec/30sec/Hold | 0x03/0x09/0:1 | 0163 |
| 183 | 0x202fc160 | Reply Position Display | 0x204815a4 | 0x34379 | 1 | 1 | OFF/ON | 0x03/0x09/0:1 | 0164 |
| 184 | 0x202fc19c | RX Picture Indicator | 0x2048172f | 0x34504 | 1 | 1 | OFF/ON | 0x03/0x09/0:1 | 0342 |
| 185 | 0x202fc1d8 | TX Call Sign Display | 0x204815a5 | 0x3437a | 1 | 1 | OFF/Your Call Sign/My Call Sign | 0x03/0x09/0:1 | 0165 |
| 186 | 0x202fc214 | Scroll Speed | 0x204815a6 | 0x3437b | 1 | 1 | Slow/Fast | 0x03/0x09/0:1 | 0166 |
| 187 | 0x202fc250 | Screen Saver | 0x204815a7 | 0x3437c | 1 | 3 | OFF/15min/30min/60min | 0x03/0x09/0:1 | 0167 |
| 188 | 0x202fc28c | Opening Message | 0x204815a8 | 0x3437d | 1 | 1 | OFF/ON | 0x03/0x09/0:1 | 0168 |
| 189 | 0x202fc2c8 | Power ON Check | 0x204815a9 | 0x3437e | 1 | 1 | OFF/ON | 0x03/0x09/0:1 | 0169 |
| 190 | 0x202fc304 | Latitude/Longitude | 0x204815aa | 0x3437f | 1 | 0 | dddﾟmm.mm'/dddﾟmm'ss"/ddd.ddddﾟ | 0x03/0x09/0:1 | 0170 |
| 191 | 0x202fc340 | Altitude/Distance | 0x204815ab | 0x34380 | 1 | 0 | m/ft/mi | 0x03/0x09/0:1 | 0171 |
| 192 | 0x202fc37c | Speed | 0x204815ac | 0x34381 | 1 | 0 | km/h/mph/knots | 0x03/0x09/0:1 | 0172 |
| 193 | 0x202fc3b8 | Temperature | 0x204815ad | 0x34382 | 1 | 0 | ﾟC/ﾟF | 0x03/0x09/0:1 | 0173 |
| 194 | 0x202fc3f4 | Barometric | 0x204815ae | 0x34383 | 1 | 0 | hPa/mb/mmHg/inHg | 0x03/0x09/0:1 | 0174 |
| 195 | 0x202fc430 | Rainfall | 0x204815af | 0x34384 | 1 | 0 | mm/inch | 0x03/0x09/0:1 | 0175 |
| 196 | 0x202fc46c | Wind Speed | 0x204815b0 | 0x34385 | 1 | 1 | m/s/km/h/mph/knots | 0x03/0x09/0:1 | 0176 |
| 197 | 0x202fc4a8 | Display Language | 0x204815b1 | 0x34386 | 1 | 0 | English/Japanese | 0x03/0x09/0:1 | 0177 |
| 198 | 0x202fc4e4 | System Language | 0x204815b2 | 0x34387 | 1 | 0 | English/Japanese | 0x03/0x09/0:1 | 0178 |
| 199 | 0x202fc520 | Date | - |  | 0 | - | string/blob 0 B | 0x07/0x0e/0:3 | 0179 |
| 200 | 0x202fc55c | Date | - |  | 0 | - | string/blob 0 B | 0x07/0x0e/1:3 |  |
| 201 | 0x202fc598 | Date | - |  | 0 | - | string/blob 0 B | 0x07/0x0e/2:3 |  |
| 202 | 0x202fc5d4 | Time | - |  | 0 | - | string/blob 0 B | 0x4a/0x0d/0:2 | 0180 |
| 203 | 0x202fc610 | Time | - |  | 0 | - | string/blob 0 B | 0x4a/0x0d/1:2 |  |
| 204 | 0x202fc64c | NTP Function | 0x204815b3 | 0x34388 | 1 | 1 | OFF/ON | 0x03/0x09/0:1 | 0181 |
| 205 | 0x202fc688 | (cont.) | 0x204815b4 | 0x34389 | 64 | - | string/blob 64 B | 0xff/0x1c/0:1 | 0182 |
| 206 | 0x202fc6c4 | GPS Time Correct | 0x204815f4 | 0x343c9 | 1 | 1 | OFF/Auto | 0x03/0x09/0:1 | 0183 |
| 207 | 0x202fc700 | UTC Offset | 0x204815f5 | 0x343ca | 2 | 0 | -168..168 | 0x3c/0x0b/0:1 | 0184 |
| 208 | 0x202fc73c | Scope during Tx (CENTER Type) | 0x204815fa | 0x343cf | 1 | 1 | OFF/ON | 0x03/0x09/0:1 | 0187 |
| 209 | 0x202fc778 | Max Hold | 0x204815fb | 0x343d0 | 1 | 1 | OFF/10s Hold/ON | 0x03/0x09/0:1 | 0188 |
| 210 | 0x202fc7b4 | CENTER Type Display | 0x20481600 | 0x343d5 | 1 | 0 | Filter Center/Carrier Point Center/Carrier Point Center (Abs. Freq.) | 0x03/0x09/0:1 | 0189 |
| 211 | 0x202fc7f0 | Marker Position (FIX Type/SCROLL Type) | 0x20481601 | 0x343d6 | 1 | 1 | Filter Center/Carrier Point | 0x03/0x09/0:1 | 0190 |
| 212 | 0x202fc82c | VBW | 0x2048160b | 0x343e0 | 1 | 0 | Narrow/Wide | 0x03/0x09/0:1 | 0191 |
| 213 | 0x202fc868 | Averaging | 0x2048160c | 0x343e1 | 1 | 0 | OFF/2/3/4 | 0x03/0x09/0:1 | 0192 |
| 214 | 0x202fc8a4 | Waveform Type | 0x204815fc | 0x343d1 | 1 | 0 | Fill/Fill+Line | 0x03/0x09/0:1 | 0193 |
| 215 | 0x202fc8e0 | Waveform Color (Current) | 0x20481602 | 0x343d7 | 1 | 172 | 0..255 | 0x08/0x0f/0:3 | 0194 |
| 216 | 0x202fc91c | (cont.) | 0x20481603 | 0x343d8 | 1 | 191 | 0..255 | 0x08/0x0f/1:3 |  |
| 217 | 0x202fc958 | (cont.) | 0x20481604 | 0x343d9 | 1 | 191 | 0..255 | 0x08/0x0f/2:3 |  |
| 218 | 0x202fc994 | Waveform Color (Line) | 0x20481605 | 0x343da | 1 | 56 | 0..255 | 0x08/0x0f/0:3 | 0195 |
| 219 | 0x202fc9d0 | (cont.) | 0x20481606 | 0x343db | 1 | 24 | 0..255 | 0x08/0x0f/1:3 |  |
| 220 | 0x202fca0c | (cont.) | 0x20481607 | 0x343dc | 1 | 0 | 0..255 | 0x08/0x0f/2:3 |  |
| 221 | 0x202fca48 | Waveform Color (Max Hold) | 0x20481608 | 0x343dd | 1 | 45 | 0..255 | 0x08/0x0f/0:3 | 0196 |
| 222 | 0x202fca84 | (cont.) | 0x20481609 | 0x343de | 1 | 86 | 0..255 | 0x08/0x0f/1:3 |  |
| 223 | 0x202fcac0 | (cont.) | 0x2048160a | 0x343df | 1 | 115 | 0..255 | 0x08/0x0f/2:3 |  |
| 224 | 0x202fcafc | Waterfall Display | 0x204815fd | 0x343d2 | 1 | 1 | OFF/ON | 0x03/0x09/0:1 | 0197 |
| 225 | 0x202fcb38 | Waterfall Speed | 0x204815ff | 0x343d4 | 1 | 1 | Slow/Mid/Fast | 0x03/0x09/0:1 | 0198 |
| 226 | 0x202fcb74 | Waterfall Size (Expand Screen) | 0x2048160d | 0x343e2 | 1 | 1 | Small/Mid/Large | 0x03/0x09/0:1 | 0199 |
| 227 | 0x202fcbb0 | Waterfall Peak Color Level | 0x204815fe | 0x343d3 | 1 | 7 | Grid 1/Grid 2/Grid 3/Grid 4/Grid 5/Grid 6/Grid 7/Grid 8 | 0x03/0x09/0:1 | 0200 |
| 228 | 0x202fcbec | Waterfall Marker Auto-hide | 0x2048160e | 0x343e3 | 1 | 1 | OFF/ON | 0x03/0x09/0:1 | 0201 |
| 229 | 0x202fcc28 |  (144M) No.1 [No.1] | 0x2048160f | 0x343e4 | 4 | 0 | 144000000..147995000 | 0xff/0x1c/0:2 | 0202 |
| 230 | 0x202fcc64 | (cont.) | 0x20481613 | 0x343e8 | 4 | 0 | 144005000..148000000 | 0xff/0x1c/1:2 |  |
| 231 | 0x202fcca0 |  (144M) No.2 [No.2] | 0x20481617 | 0x343ec | 4 | 0 | 144000000..147995000 | 0xff/0x1c/0:2 | 0203 |
| 232 | 0x202fccdc | (cont.) | 0x2048161b | 0x343f0 | 4 | 0 | 144005000..148000000 | 0xff/0x1c/1:2 |  |
| 233 | 0x202fcd18 |  (144M) No.3 [No.3] | 0x2048161f | 0x343f4 | 4 | 0 | 144000000..147995000 | 0xff/0x1c/0:2 | 0204 |
| 234 | 0x202fcd54 | (cont.) | 0x20481623 | 0x343f8 | 4 | 0 | 144005000..148000000 | 0xff/0x1c/1:2 |  |
| 235 | 0x202fcd90 |  (144M) No.4 [No.4] | 0x20481627 | 0x343fc | 4 | 0 | 144000000..147995000 | 0xff/0x1c/0:2 | 0348 |
| 236 | 0x202fcdcc | (cont.) | 0x2048162b | 0x34400 | 4 | 0 | 144005000..148000000 | 0xff/0x1c/1:2 |  |
| 237 | 0x202fce08 |  (430M) No.1 [No.1] | 0x2048162f | 0x34404 | 4 | 0 | 430000000..449995000 | 0xff/0x1c/0:2 | 0205 |
| 238 | 0x202fce44 | (cont.) | 0x20481633 | 0x34408 | 4 | 0 | 430005000..450000000 | 0xff/0x1c/1:2 |  |
| 239 | 0x202fce80 |  (430M) No.2 [No.2] | 0x20481637 | 0x3440c | 4 | 0 | 430000000..449995000 | 0xff/0x1c/0:2 | 0206 |
| 240 | 0x202fcebc | (cont.) | 0x2048163b | 0x34410 | 4 | 0 | 430005000..450000000 | 0xff/0x1c/1:2 |  |
| 241 | 0x202fcef8 |  (430M) No.3 [No.3] | 0x2048163f | 0x34414 | 4 | 0 | 430000000..449995000 | 0xff/0x1c/0:2 | 0207 |
| 242 | 0x202fcf34 | (cont.) | 0x20481643 | 0x34418 | 4 | 0 | 430005000..450000000 | 0xff/0x1c/1:2 |  |
| 243 | 0x202fcf70 |  (430M) No.4 [No.4] | 0x20481647 | 0x3441c | 4 | 0 | 430000000..449995000 | 0xff/0x1c/0:2 | 0349 |
| 244 | 0x202fcfac | (cont.) | 0x2048164b | 0x34420 | 4 | 0 | 430005000..450000000 | 0xff/0x1c/1:2 |  |
| 245 | 0x202fcfe8 |  (1200M) No.1 [No.1] | 0x2048164f | 0x34424 | 4 | 0 | 1240000000..1299995000 | 0xff/0x1c/0:2 | 0208 |
| 246 | 0x202fd024 | (cont.) | 0x20481653 | 0x34428 | 4 | 0 | 1240005000..1300000000 | 0xff/0x1c/1:2 |  |
| 247 | 0x202fd060 |  (1200M) No.2 [No.2] | 0x20481657 | 0x3442c | 4 | 0 | 1240000000..1299995000 | 0xff/0x1c/0:2 | 0209 |
| 248 | 0x202fd09c | (cont.) | 0x2048165b | 0x34430 | 4 | 0 | 1240005000..1300000000 | 0xff/0x1c/1:2 |  |
| 249 | 0x202fd0d8 |  (1200M) No.3 [No.3] | 0x2048165f | 0x34434 | 4 | 0 | 1240000000..1299995000 | 0xff/0x1c/0:2 | 0210 |
| 250 | 0x202fd114 | (cont.) | 0x20481663 | 0x34438 | 4 | 0 | 1240005000..1300000000 | 0xff/0x1c/1:2 |  |
| 251 | 0x202fd150 |  (1200M) No.4 [No.4] | 0x20481667 | 0x3443c | 4 | 0 | 1240000000..1299995000 | 0xff/0x1c/0:2 | 0350 |
| 252 | 0x202fd18c | (cont.) | 0x2048166b | 0x34440 | 4 | 0 | 1240005000..1300000000 | 0xff/0x1c/1:2 |  |
| 253 | 0x202fd1c8 | FFT Scope Waveform Type | 0x2048166f | 0x34444 | 1 | 1 | Line/Fill | 0x03/0x09/0:1 | 0211 |
| 254 | 0x202fd204 | FFT Scope Waveform Color | 0x20481670 | 0x34445 | 1 | 51 | 0..255 | 0x08/0x0f/0:3 | 0212 |
| 255 | 0x202fd240 | (cont.) | 0x20481671 | 0x34446 | 1 | 153 | 0..255 | 0x08/0x0f/1:3 |  |
| 256 | 0x202fd27c | (cont.) | 0x20481672 | 0x34447 | 1 | 255 | 0..255 | 0x08/0x0f/2:3 |  |
| 257 | 0x202fd2b8 | FFT Scope Waterfall Display | 0x20481673 | 0x34448 | 1 | 1 | OFF/ON | 0x03/0x09/0:1 | 0213 |
| 258 | 0x202fd2f4 | Oscilloscope Waveform Color | 0x20481674 | 0x34449 | 1 | 0 | 0..255 | 0x08/0x0f/0:3 | 0214 |
| 259 | 0x202fd330 | (cont.) | 0x20481675 | 0x3444a | 1 | 255 | 0..255 | 0x08/0x0f/1:3 |  |
| 260 | 0x202fd36c | (cont.) | 0x20481676 | 0x3444b | 1 | 0 | 0..255 | 0x08/0x0f/2:3 |  |
| 261 | 0x202fd3a8 | (cont.) | 0x20481679 | 0x3444e | 1 | 128 | 0..255 | 0xff/0x00/0:1 | 0215 |
| 262 | 0x202fd3e4 | Auto Monitor | 0x20481677 | 0x3444c | 1 | 1 | OFF/ON | 0x03/0x09/0:1 | 0216 |
| 263 | 0x202fd420 | Repeat Time | 0x20481678 | 0x3444d | 1 | 5 | 1..15 | 0x3f/0x0b/0:1 | 0217 |
| 264 | 0x202fd45c | Number Style | 0x20481684 | 0x34459 | 1 | 0 | Normal/190→ANO/190→ANT/90→NO/90→NT | 0x03/0x09/0:1 | 0218 |
| 265 | 0x202fd498 | Count Up Trigger | 0x20481685 | 0x3445a | 1 | 2 |   /M1/M2/M3/M4/M5/M6/M7 | 0x03/0x09/0:1 | 0219 |
| 266 | 0x202fd4d4 | Present Number | 0x20481686 | 0x3445b | 2 | 1 | 1..9999 | 0x3e/0x0b/0:1 | 0220 |
| 267 | 0x202fd510 | Side Tone Level | 0x204815f7 | 0x343cc | 1 | 128 | 0..255 | 0x04/0x0a/0:1 | 0221 |
| 268 | 0x202fd54c | Side Tone Level Limit | 0x204815f8 | 0x343cd | 1 | 1 | OFF/ON | 0x03/0x09/0:1 | 0222 |
| 269 | 0x202fd588 | Keyer Repeat Time | 0x20481688 | 0x3445d | 1 | 2 | 1..60 | 0x3f/0x0b/0:1 | 0223 |
| 270 | 0x202fd5c4 | Dot/Dash Ratio | 0x20481689 | 0x3445e | 1 | 30 | 28..45 | 0x40/0x0b/0:1 | 0224 |
| 271 | 0x202fd600 | Rise Time | 0x2048168a | 0x3445f | 1 | 1 | 2ms/4ms/6ms/8ms | 0x03/0x09/0:1 | 0225 |
| 272 | 0x202fd63c | Paddle Polarity | 0x2048168b | 0x34460 | 1 | 0 | Normal/Reverse | 0x03/0x09/0:1 | 0226 |
| 273 | 0x202fd678 | Key Type | 0x2048168c | 0x34461 | 1 | 2 | Straight/Bug/Paddle | 0x03/0x09/0:1 | 0227 |
| 274 | 0x202fd6b4 | MIC Up/Down Keyer | 0x2048168d | 0x34462 | 1 | 0 | OFF/ON | 0x03/0x09/0:1 | 0228 |
| 275 | 0x202fd6f0 | RTTY FFT Scope Averaging [FFT Scope Averaging] | 0x2048168e | 0x34463 | 1 | 0 | OFF/2/3/4 | 0x03/0x09/0:1 | 0229 |
| 276 | 0x202fd72c | RTTY FFT Scope Waveform Color [FFT Scope Waveform Color] | 0x2048168f | 0x34464 | 1 | 51 | 0..255 | 0x08/0x0f/0:3 | 0230 |
| 277 | 0x202fd768 | (cont.) | 0x20481690 | 0x34465 | 1 | 153 | 0..255 | 0x08/0x0f/1:3 |  |
| 278 | 0x202fd7a4 | (cont.) | 0x20481691 | 0x34466 | 1 | 255 | 0..255 | 0x08/0x0f/2:3 |  |
| 279 | 0x202fd7e0 | RTTY Decode USOS [Decode USOS] | 0x20481692 | 0x34467 | 1 | 1 | OFF/ON | 0x03/0x09/0:1 | 0231 |
| 280 | 0x202fd81c | RTTY Decode New Line Code [Decode New Line Code] | 0x20481693 | 0x34468 | 1 | 0 | CR,LF,CR+LF/CR+LF | 0x03/0x09/0:1 | 0232 |
| 281 | 0x202fd858 | RTTY TX USOS [TX USOS] | 0x20481694 | 0x34469 | 1 | 1 | OFF/ON | 0x03/0x09/0:1 | 0233 |
| 282 | 0x202fd894 | RTTY Displayed Characters during Tx (Satellite) [Displayed Characters during Tx (Satellite)] | 0x20481695 | 0x3446a | 1 | 1 | RX/TX | 0x03/0x09/0:1 | 0234 |
| 283 | 0x202fd8d0 | RTTY Font Color (Receive) [Font Color (Receive)] | 0x20481699 | 0x3446e | 1 | 128 | 0..255 | 0x08/0x0f/0:3 | 0235 |
| 284 | 0x202fd90c | (cont.) | 0x2048169a | 0x3446f | 1 | 255 | 0..255 | 0x08/0x0f/1:3 |  |
| 285 | 0x202fd948 | (cont.) | 0x2048169b | 0x34470 | 1 | 128 | 0..255 | 0x08/0x0f/2:3 |  |
| 286 | 0x202fd984 | RTTY Font Color (Transmit) [Font Color (Transmit)] | 0x2048169c | 0x34471 | 1 | 255 | 0..255 | 0x08/0x0f/0:3 | 0236 |
| 287 | 0x202fd9c0 | (cont.) | 0x2048169d | 0x34472 | 1 | 106 | 0..255 | 0x08/0x0f/1:3 |  |
| 288 | 0x202fd9fc | (cont.) | 0x2048169e | 0x34473 | 1 | 106 | 0..255 | 0x08/0x0f/2:3 |  |
| 289 | 0x202fda38 | Decode Log | 0x2048169f | 0x34474 | 1 | 0 | OFF/ON | 0x03/0x09/0:1 | 0237 |
| 290 | 0x202fda74 | File Type | 0x204816a0 | 0x34475 | 1 | 0 | Text/HTML | 0x03/0x09/0:1 | 0238 |
| 291 | 0x202fdab0 | Time Stamp | 0x20481696 | 0x3446b | 1 | 1 | OFF/ON | 0x03/0x09/0:1 | 0239 |
| 292 | 0x202fdaec | Time Stamp (Time) | 0x20481697 | 0x3446c | 1 | 0 | Local/UTC | 0x03/0x09/0:1 | 0240 |
| 293 | 0x202fdb28 | Time Stamp (Frequency) | 0x20481698 | 0x3446d | 1 | 1 | OFF/ON | 0x03/0x09/0:1 | 0241 |
| 294 | 0x202fdb64 | TX REC Audio | 0x2048167b | 0x34450 | 1 | 0 | Direct/Monitor | 0x03/0x09/0:1 | 0242 |
| 295 | 0x202fdba0 | RX REC Condition | 0x2048167c | 0x34451 | 1 | 1 | Always/Squelch Auto | 0x03/0x09/0:1 | 0243 |
| 296 | 0x202fdbdc | File Split | 0x2048167d | 0x34452 | 1 | 1 | OFF/ON | 0x03/0x09/0:1 | 0244 |
| 297 | 0x202fdc18 | REC Operation | 0x2048167e | 0x34453 | 1 | 1 | MAIN/SUB Separate/MAIN/SUB Link | 0x03/0x09/0:1 | 0245 |
| 298 | 0x202fdc54 | PTT Auto REC | 0x2048167f | 0x34454 | 1 | 0 | OFF/ON | 0x03/0x09/0:1 | 0246 |
| 299 | 0x202fdc90 | PRE-REC for PTT Auto REC | 0x20481680 | 0x34455 | 1 | 2 | OFF/5sec/10sec/15sec | 0x03/0x09/0:1 | 0247 |
| 300 | 0x202fdccc | Skip Time | 0x20481683 | 0x34458 | 1 | 2 | 3sec/5sec/10sec/30sec | 0x03/0x09/0:1 | 0248 |
| 301 | 0x202fdd08 | SCAN Speed | 0x204816a1 | 0x34476 | 1 | 1 | Slow/Fast | 0x03/0x09/0:1 | 0249 |
| 302 | 0x202fdd44 | SCAN Resume | 0x204816a2 | 0x34477 | 1 | 1 | OFF/ON | 0x03/0x09/0:1 | 0250 |
| 303 | 0x202fdd80 | Pause Timer | 0x204816a3 | 0x34478 | 1 | 4 | 2sec/4sec/6sec/8sec/10sec/12sec/14sec/16sec/18sec/20sec/HOLD | 0x03/0x09/0:1 | 0251 |
| 304 | 0x202fddbc | Resume Timer | 0x204816a4 | 0x34479 | 1 | 2 | 0sec/1sec/2sec/3sec/4sec/5sec/HOLD | 0x03/0x09/0:1 | 0252 |
| 305 | 0x202fddf8 | Temporary Skip Timer | 0x204816a5 | 0x3447a | 1 | 0 | 5min/10min/15min/While Scanning/While Powered ON | 0x03/0x09/0:1 | 0253 |
| 306 | 0x202fde34 | MAIN DIAL Operation (SCAN) | 0x204816a6 | 0x3447b | 1 | 1 | OFF/Up/Down | 0x03/0x09/0:1 | 0254 |
| 307 | 0x202fde70 | SSB (600Hz - ) | 0x204816a7 | 0x3447c | 1 | 1 | SHARP/SOFT | 0x03/0x09/0:1 |  |
| 308 | 0x202fdeac | SSB-D (600Hz - ) | 0x204816a8 | 0x3447d | 1 | 0 | SHARP/SOFT | 0x03/0x09/0:1 |  |
| 309 | 0x202fdee8 | CW ( - 500Hz) | 0x204816a9 | 0x3447e | 1 | 0 | SHARP/SOFT | 0x03/0x09/0:1 |  |
| 310 | 0x202fdf24 | CW (600Hz - ) | 0x204816aa | 0x3447f | 1 | 0 | SHARP/SOFT | 0x03/0x09/0:1 |  |
| 311 | 0x202fdf60 | Auto Reply | 0x204816e4 | 0x344b9 | 1 | 0 | OFF/ON/Voice | 0x03/0x09/0:1 | 0075 |
| 312 | 0x202fdf9c | DV Data TX | 0x204816e5 | 0x344ba | 1 | 1 | PTT/Auto | 0x03/0x09/0:1 | 0076 |
| 313 | 0x202fdfd8 | Fast Data | 0x204816ee | 0x344c3 | 1 | 0 | OFF/ON | 0x03/0x09/0:1 | 0077 |
| 314 | 0x202fe014 | GPS Data Speed | 0x204816ef | 0x344c4 | 1 | 0 | Slow/Fast | 0x03/0x09/0:1 | 0078 |
| 315 | 0x202fe050 | TX Delay (PTT) | 0x204816f0 | 0x344c5 | 1 | 2 | OFF/1sec/2sec/3sec/4sec/5sec/6sec/7sec/8sec/9sec/10sec | 0x03/0x09/0:1 | 0079 |
| 316 | 0x202fe08c | Digital Monitor | 0x204816e6 | 0x344bb | 1 | 0 | Auto/Digital/Analog | 0x03/0x09/0:1 | 0080 |
| 317 | 0x202fe0c8 | Digital Repeater Set | 0x204816ed | 0x344c2 | 1 | 1 | OFF/ON/ON (GW) | 0x03/0x09/0:1 | 0081 |
| 318 | 0x202fe104 | DV Auto Detect | 0x204816e7 | 0x344bc | 1 | 0 | OFF/ON | 0x03/0x09/0:1 | 0082 |
| 319 | 0x202fe140 | RX Record (RPT) | 0x204816e8 | 0x344bd | 1 | 0 | ALL/Latest Only | 0x03/0x09/0:1 | 0083 |
| 320 | 0x202fe17c | BK | 0x204816e9 | 0x344be | 1 | 0 | OFF/ON | 0x03/0x09/0:1 | 0084 |
| 321 | 0x202fe1b8 | EMR | 0x204816ea | 0x344bf | 1 | 0 | OFF/ON | 0x03/0x09/0:1 | 0085 |
| 322 | 0x202fe1f4 | EMR AF Level | 0x204816eb | 0x344c0 | 1 | 128 | 0..255 | 0x04/0x0a/0:1 | 0086 |
| 323 | 0x202fe230 | Standby Beep | 0x204816ec | 0x344c1 | 1 | 3 | OFF/ON/ON (to me:High Tone)/ON (to me:Alarm/High Tone) | 0x03/0x09/0:1 | 0074 |
| 324 | 0x202fe26c | Voice Error | 0x204816f1 | 0x344c6 | 1 | 0 | OFF/ON | 0x03/0x09/0:1 |  |
| 325 | 0x202fe2a8 | Digital Carrier Sense | 0x204106a7 |  | 1 | 0 | OFF/ON | 0x03/0x09/0:1 |  |
| 326 | 0x202fe2e4 | Repeater Monitor Timer (Japan) | 0x204816f4 | 0x344c9 | 1 | 0 | 10min/20min/30min/60min | 0x03/0x09/0:1 | 0351 |
| 327 | 0x202fe320 | (cont.) | 0x204816f5 | 0x344ca | 28 | - | string/blob 28 B | 0xff/0x1c/0:1 |  |
| 328 | 0x202fe35c | DD TX Inhibit (Power ON) | 0x204816f2 | 0x344c7 | 1 | 1 | OFF/ON | 0x03/0x09/0:1 | 0087 |
| 329 | 0x202fe398 | DD Packet Output | 0x204816f3 | 0x344c8 | 1 | 0 | Normal/All | 0x03/0x09/0:1 | 0088 |
| 330 | 0x202fe3d4 | QSO Log | 0x20481711 | 0x344e6 | 1 | 0 | OFF/ON | 0x03/0x09/0:1 | 0089 |
| 331 | 0x202fe410 | RX History Log | 0x20481712 | 0x344e7 | 1 | 0 | OFF/ON | 0x03/0x09/0:1 | 0090 |
| 332 | 0x202fe44c | Separator/Decimal | 0x20481713 | 0x344e8 | 1 | 0 | Sep [,]  Dec [.]/Sep [;]  Dec [.]/Sep [;]  Dec [,] | 0x03/0x09/0:1 | 0091 |
| 333 | 0x202fe488 | Date | 0x20481714 | 0x344e9 | 1 | 0 | yyyy/mm/dd/mm/dd/yyyy/dd/mm/yyyy | 0x03/0x09/0:1 | 0092 |
| 334 | 0x202fe4c4 | Separator/Decimal | 0x20481715 | 0x344ea | 1 | 0 | Sep [,]  Dec [.]/Sep [;]  Dec [.]/Sep [;]  Dec [,] | 0x03/0x09/0:1 | 0185 |
| 335 | 0x202fe500 | Date | 0x20481716 | 0x344eb | 1 | 0 | yyyy/mm/dd/mm/dd/yyyy/dd/mm/yyyy | 0x03/0x09/0:1 | 0186 |
| 336 | 0x202fe53c | UTC OFFSET [UTC OFFSET:] | 0x204106be |  | 2 | 0 | -168..168 | 0x3d/0x0b/0:1 |  |
| 337 | 0x202fe578 | GROUP [GROUP:] | 0x204106b5 |  | 1 | 0 | 0..49 | 0x31/0x12/0:1 |  |
| 338 | 0x202fe5b4 | USE (FROM) [USE (FROM):] | 0x204106b6 |  | 1 | 0 | NO/YES | 0x31/0x09/0:1 |  |
| 339 | 0x202fe5f0 | DUP [DUP:] | 0x204106b7 |  | 1 | 0 | OFF/DUP－/DUP＋ | 0x31/0x09/0:1 |  |
| 340 | 0x202fe62c | POSITION [POSITION:] | 0x204106b8 |  | 1 | 0 | None/Approximate/Exact | 0x31/0x09/0:1 |  |
| 341 | 0x202fe668 | TONE [TONE:] | 0x204106ba |  | 1 | 0 | OFF/TONE/TSQL | 0x31/0x09/0:1 |  |
| 342 | 0x202fe6a4 | REPEATER TONE [REPEATER TONE:] | 0x204106bb |  | 1 | 8 | 0..49 | 0x44/0x0b/0:1 |  |
| 343 | 0x202fe6e0 | TYPE [TYPE:] | 0x204106bc |  | 1 | 0 | DV Repeater/DV Simplex/FM Repeater/FM Simplex/DD Repeater/DD Simplex | 0x31/0x09/0:1 |  |
| 344 | 0x202fe71c | Gateway Select | 0x2048145c | 0x34231 | 1 | 0 | Internal Gateway (LAN)/External Gateway (DATA) | 0x03/0x09/0:1 |  |
| 345 | 0x202fe758 | (cont.) | 0x2048145d | 0x34232 | 64 | - | string/blob 64 B | 0xff/0x1c/0:1 |  |
| 346 | 0x202fe794 | (cont.) | 0x2048149d | 0x34272 | 8 | - | string/blob 8 B | 0xff/0x1c/0:1 |  |
| 347 | 0x202fe7d0 | Gateway Type | 0x204814a5 | 0x3427a | 1 | 1 | Japan/Global | 0x03/0x09/0:1 |  |
| 348 | 0x202fe80c | UDP Hole Punch | 0x204814a6 | 0x3427b | 1 | 0 | OFF/ON | 0x03/0x09/0:1 |  |
| 349 | 0x202fe848 | Allowed Call Sign (Access Point Mode) | 0x204814a7 | 0x3427c | 1 | 0 | Disable/Enable | 0x03/0x09/0:1 |  |
| 350 | 0x202fe884 | GPS TX Mode | 0x2048171a | 0x344ef | 1 | 0 | OFF/D-PRS/NMEA | 0x03/0x09/0:1 | 0258 |
| 351 | 0x202fe8c0 | GPS Auto TX | 0x20481721 | 0x344f6 | 1 | 0 | OFF/5sec/10sec/30sec/1min/3min/5min/10min/30min | 0x03/0x09/0:1 | 0319 |
| 352 | 0x202fe8fc | GPS Select | 0x20481717 | 0x344ec | 1 | 1 | OFF/External GPS/Manual | 0x03/0x09/0:1 | 0255 |
| 353 | 0x202fe938 | GPS Receiver Baud Rate | 0x20481718 | 0x344ed | 1 | 1 | 4800/9600 | 0x03/0x09/0:1 | 0256 |
| 354 | 0x202fe974 | (cont.) | 0x20480fbf | 0x38c9d | 12 | - | string/blob 12 B | 0xff/0x1c/0:1 | 0257 |
| 355 | 0x202fe9b0 | (cont.) | 0x20480fe9 | 0x38cc7 | 56 | - | string/blob 56 B | 0xff/0x1c/0:1 | 0259 |
| 356 | 0x202fe9ec | TX FORMAT [TX Format] | 0x20480fe8 | 0x38cc6 | 1 | 0 | Position/Object/Item/Weather | 0x03/0x09/0:1 | 0260 |
| 357 | 0x202fea28 | (cont.) | 0x20481022 | 0x38d00 | 1 | 0 | 0..3 | 0x29/0x00/0:1 | 0261 |
| 358 | 0x202fea64 | Symbol No.1 | 0x20481023 | 0x38d01 | 2 | 5 | 0..74 | 0x2a/0x14/0:1 |  |
| 359 | 0x202feaa0 | Symbol No.2 | 0x20481025 | 0x38d03 | 2 | 12 | 0..74 | 0x2a/0x14/0:1 |  |
| 360 | 0x202feadc | Symbol No.3 | 0x20481027 | 0x38d05 | 2 | 44 | 0..74 | 0x2a/0x14/0:1 |  |
| 361 | 0x202feb18 | Symbol No.4 | 0x20481029 | 0x38d07 | 2 | 38 | 0..74 | 0x2a/0x14/0:1 |  |
| 362 | 0x202feb54 | Symbol No.1 | - |  | 0 | - | string/blob 0 B | 0xff/0x15/0:2 | 0262 |
| 363 | 0x202feb90 | Symbol No.2 | - |  | 0 | - | string/blob 0 B | 0xff/0x15/0:2 | 0263 |
| 364 | 0x202febcc | Symbol No.3 | - |  | 0 | - | string/blob 0 B | 0xff/0x15/0:2 | 0264 |
| 365 | 0x202fec08 | Symbol No.4 | - |  | 0 | - | string/blob 0 B | 0xff/0x15/0:2 | 0265 |
| 366 | 0x202fec44 | SSID | 0x20481021 | 0x38cff | 1 | 0 | ---/(-0)/-1/-2/-3/-4/-5/-6/-7/-8/-9/-10/-11/-12/-13/-14/-15/-A/-B/-C/-D/-E/-F/-G/-H/-I/-J/-K/-L/-M/-N/-O/-P/-Q/-R/-S/-T/ | 0x03/0x09/0:1 | 0266 |
| 367 | 0x202fec80 | Comment | 0x2048102b | 0x38d09 | 1 | 0 | 0..3 | 0x28/0x09/0:1 | 0267 |
| 368 | 0x202fecbc | (cont.) | 0x2048102c | 0x38d0a | 43 | - | string/blob 43 B | 0xff/0x1c/0:1 | 0268 |
| 369 | 0x202fecf8 | (cont.) | 0x20481057 | 0x38d35 | 43 | - | string/blob 43 B | 0xff/0x1c/0:1 | 0269 |
| 370 | 0x202fed34 | (cont.) | 0x20481082 | 0x38d60 | 43 | - | string/blob 43 B | 0xff/0x1c/0:1 | 0270 |
| 371 | 0x202fed70 | (cont.) | 0x204810ad | 0x38d8b | 43 | - | string/blob 43 B | 0xff/0x1c/0:1 | 0271 |
| 372 | 0x202fedac | Time Stamp | 0x204810dd | 0x38dbb | 1 | 0 | OFF/DHM/HMS | 0x03/0x09/0:1 | 0272 |
| 373 | 0x202fede8 | Altitude | 0x204810de | 0x38dbc | 1 | 0 | OFF/ON | 0x03/0x09/0:1 | 0273 |
| 374 | 0x202fee24 | Data Extension | 0x204810d8 | 0x38db6 | 1 | 0 | OFF/Course/Speed/Power/Height/Gain/Directivity | 0x03/0x09/0:1 | 0274 |
| 375 | 0x202fee60 | Power | 0x204810d9 | 0x38db7 | 1 | 0 | 0W/1W/4W/9W/16W/25W/36W/49W/64W/81W | 0x03/0x09/0:1 | 0275 |
| 376 | 0x202fee9c | Height | 0x204810da | 0x38db8 | 1 | 0 | 3m/6m/12m/24m/49m/98m/195m/390m/780m/1561m | 0x03/0x09/0:1 | 0276 |
| 377 | 0x202feed8 | Height | 0x204810da | 0x38db8 | 1 | 0 | 10ft/20ft/40ft/80ft/160ft/320ft/640ft/1280ft/2560ft/5120ft | 0x03/0x09/0:1 |  |
| 378 | 0x202fef14 | Gain | 0x204810db | 0x38db9 | 1 | 0 | 0dB/1dB/2dB/3dB/4dB/5dB/6dB/7dB/8dB/9dB | 0x03/0x09/0:1 | 0277 |
| 379 | 0x202fef50 | Directivity | 0x204810dc | 0x38dba | 1 | 0 | Omni/45ﾟNE/90ﾟE/135ﾟSE/180ﾟS/225ﾟSW/270ﾟW/315ﾟNW/360ﾟN | 0x03/0x09/0:1 | 0278 |
| 380 | 0x202fef8c | (cont.) | 0x204810df | 0x38dbd | 9 | - | string/blob 9 B | 0xff/0x1c/0:1 | 0279 |
| 381 | 0x202fefc8 | Data Type | 0x204810e8 | 0x38dc6 | 1 | 0 | Live Object/Killed Object | 0x03/0x09/0:1 | 0280 |
| 382 | 0x202ff004 | Symbol | 0x204810e9 | 0x38dc7 | 2 | 57 | 0..74 | 0x29/0x14/0:1 |  |
| 383 | 0x202ff040 | Symbol | - |  | 0 | - | string/blob 0 B | 0xff/0x15/0:2 | 0281 |
| 384 | 0x202ff07c | (cont.) | 0x204810eb | 0x38dc9 | 43 | - | string/blob 43 B | 0xff/0x1c/0:1 | 0282 |
| 385 | 0x202ff0b8 | (cont.) | 0x20481116 | 0x38df4 | 4 | 0 | 0..0 | 0xff/0x1c/0:1 | 0283 |
| 386 | 0x202ff0f4 | Data Extension | 0x20481126 | 0x38e04 | 1 | 0 | OFF/Course/Speed/Power/Height/Gain/Directivity | 0x03/0x09/0:1 | 0284 |
| 387 | 0x202ff130 | course | 0x20481122 | 0x38e00 | 2 | 0 | 0..360 | 0xff/0x1c/0:1 | 0285 |
| 388 | 0x202ff16c | speed | 0x20481124 | 0x38e02 | 2 | 0 | 0..9990 | 0xff/0x1c/0:1 | 0286 |
| 389 | 0x202ff1a8 | Power | 0x20481127 | 0x38e05 | 1 | 0 | 0W/1W/4W/9W/16W/25W/36W/49W/64W/81W | 0x03/0x09/0:1 | 0287 |
| 390 | 0x202ff1e4 | Height | 0x20481128 | 0x38e06 | 1 | 0 | 3m/6m/12m/24m/49m/98m/195m/390m/780m/1561m | 0x03/0x09/0:1 | 0288 |
| 391 | 0x202ff220 | Height | 0x20481128 | 0x38e06 | 1 | 0 | 10ft/20ft/40ft/80ft/160ft/320ft/640ft/1280ft/2560ft/5120ft | 0x03/0x09/0:1 |  |
| 392 | 0x202ff25c | Gain | 0x20481129 | 0x38e07 | 1 | 0 | 0dB/1dB/2dB/3dB/4dB/5dB/6dB/7dB/8dB/9dB | 0x03/0x09/0:1 | 0289 |
| 393 | 0x202ff298 | Directivity | 0x2048112a | 0x38e08 | 1 | 0 | Omni/45ﾟNE/90ﾟE/135ﾟSE/180ﾟS/225ﾟSW/270ﾟW/315ﾟNW/360ﾟN | 0x03/0x09/0:1 | 0290 |
| 394 | 0x202ff2d4 | SSID | 0x2048112b | 0x38e09 | 1 | 0 | ---/(-0)/-1/-2/-3/-4/-5/-6/-7/-8/-9/-10/-11/-12/-13/-14/-15/-A/-B/-C/-D/-E/-F/-G/-H/-I/-J/-K/-L/-M/-N/-O/-P/-Q/-R/-S/-T/ | 0x03/0x09/0:1 | 0291 |
| 395 | 0x202ff310 | Time Stamp | 0x2048112c | 0x38e0a | 1 | 1 | OFF/DHM | 0x03/0x09/0:1 | 0292 |
| 396 | 0x202ff34c | (cont.) | 0x2048112d | 0x38e0b | 9 | - | string/blob 9 B | 0xff/0x1c/0:1 | 0293 |
| 397 | 0x202ff388 | Data Type | 0x20481136 | 0x38e14 | 1 | 0 | Live Item/Killed Item | 0x03/0x09/0:1 | 0294 |
| 398 | 0x202ff3c4 | Symbol | 0x20481137 | 0x38e15 | 2 | 57 | 0..74 | 0x29/0x14/0:1 |  |
| 399 | 0x202ff400 | Symbol | - |  | 0 | - | string/blob 0 B | 0xff/0x15/0:2 | 0295 |
| 400 | 0x202ff43c | (cont.) | 0x20481139 | 0x38e17 | 43 | - | string/blob 43 B | 0xff/0x1c/0:1 | 0296 |
| 401 | 0x202ff478 | (cont.) | 0x20481164 | 0x38e42 | 4 | 0 | 0..0 | 0xff/0x1c/0:1 | 0297 |
| 402 | 0x202ff4b4 | Data Extension | 0x20481174 | 0x38e52 | 1 | 0 | OFF/Course/Speed/Power/Height/Gain/Directivity | 0x03/0x09/0:1 | 0298 |
| 403 | 0x202ff4f0 | course | 0x20481170 | 0x38e4e | 2 | 0 | 0..360 | 0xff/0x1c/0:1 | 0299 |
| 404 | 0x202ff52c | speed | 0x20481172 | 0x38e50 | 2 | 0 | 0..9990 | 0xff/0x1c/0:1 | 0300 |
| 405 | 0x202ff568 | Power | 0x20481175 | 0x38e53 | 1 | 0 | 0W/1W/4W/9W/16W/25W/36W/49W/64W/81W | 0x03/0x09/0:1 | 0301 |
| 406 | 0x202ff5a4 | Height | 0x20481176 | 0x38e54 | 1 | 0 | 3m/6m/12m/24m/49m/98m/195m/390m/780m/1561m | 0x03/0x09/0:1 | 0302 |
| 407 | 0x202ff5e0 | Height | 0x20481176 | 0x38e54 | 1 | 0 | 10ft/20ft/40ft/80ft/160ft/320ft/640ft/1280ft/2560ft/5120ft | 0x03/0x09/0:1 |  |
| 408 | 0x202ff61c | Gain | 0x20481177 | 0x38e55 | 1 | 0 | 0dB/1dB/2dB/3dB/4dB/5dB/6dB/7dB/8dB/9dB | 0x03/0x09/0:1 | 0303 |
| 409 | 0x202ff658 | Directivity | 0x20481178 | 0x38e56 | 1 | 0 | Omni/45ﾟNE/90ﾟE/135ﾟSE/180ﾟS/225ﾟSW/270ﾟW/315ﾟNW/360ﾟN | 0x03/0x09/0:1 | 0304 |
| 410 | 0x202ff694 | SSID | 0x20481179 | 0x38e57 | 1 | 0 | ---/(-0)/-1/-2/-3/-4/-5/-6/-7/-8/-9/-10/-11/-12/-13/-14/-15/-A/-B/-C/-D/-E/-F/-G/-H/-I/-J/-K/-L/-M/-N/-O/-P/-Q/-R/-S/-T/ | 0x03/0x09/0:1 | 0305 |
| 411 | 0x202ff6d0 | Symbol | 0x2048117c | 0x38e5a | 2 | 30 | 0..74 | 0x29/0x14/0:1 |  |
| 412 | 0x202ff70c | Symbol | - |  | 0 | - | string/blob 0 B | 0xff/0x15/0:2 | 0306 |
| 413 | 0x202ff748 | SSID | 0x2048117b | 0x38e59 | 1 | 0 | ---/(-0)/-1/-2/-3/-4/-5/-6/-7/-8/-9/-10/-11/-12/-13/-14/-15/-A/-B/-C/-D/-E/-F/-G/-H/-I/-J/-K/-L/-M/-N/-O/-P/-Q/-R/-S/-T/ | 0x03/0x09/0:1 | 0307 |
| 414 | 0x202ff784 | (cont.) | 0x2048117e | 0x38e5c | 43 | - | string/blob 43 B | 0xff/0x1c/0:1 | 0308 |
| 415 | 0x202ff7c0 | Time Stamp | 0x204811a9 | 0x38e87 | 1 | 1 | OFF/DHM/HMS | 0x03/0x09/0:1 | 0309 |
| 416 | 0x202ff7fc | GPS Sentence | 0x2048171b | 0x344f0 | 1 | 0 | 0..1 | 0x2d/0x13/0:6 | 0310 |
| 417 | 0x202ff838 | GPS Sentence | 0x2048171c | 0x344f1 | 1 | 1 | 0..1 | 0x2d/0x13/1:6 | 0311 |
| 418 | 0x202ff874 | GPS Sentence | 0x2048171d | 0x344f2 | 1 | 0 | 0..1 | 0x2d/0x13/2:6 | 0312 |
| 419 | 0x202ff8b0 | GPS Sentence | 0x2048171e | 0x344f3 | 1 | 0 | 0..1 | 0x2d/0x13/3:6 | 0313 |
| 420 | 0x202ff8ec | GPS Sentence | 0x2048171f | 0x344f4 | 1 | 0 | 0..1 | 0x2d/0x13/4:6 | 0314 |
| 421 | 0x202ff928 | GPS Sentence | 0x20481720 | 0x344f5 | 1 | 0 | 0..1 | 0x2d/0x13/5:6 | 0315 |
| 422 | 0x202ff964 | (cont.) | 0x20480fd4 | 0x38cb2 | 20 | - | string/blob 20 B | 0xff/0x1c/0:1 | 0316 |
| 423 | 0x202ff9a0 | DATE [DATE:] | 0x20465be8 |  | 1 | 0 | 0..0 | 0x33/0x0e/0:3 |  |
| 424 | 0x202ff9dc | DATE [DATE:] | 0x20465be9 |  | 1 | 0 | 0..0 | 0x33/0x0e/1:3 |  |
| 425 | 0x202ffa18 | DATE [DATE:] | 0x20465bea |  | 1 | 0 | 0..0 | 0x33/0x0e/2:3 |  |
| 426 | 0x202ffa54 | TIME [TIME:] | 0x20465beb |  | 1 | 0 | 0..0 | 0x33/0x0e/0:3 |  |
| 427 | 0x202ffa90 | TIME [TIME:] | 0x20465bec |  | 1 | 0 | 0..0 | 0x33/0x0e/1:3 |  |
| 428 | 0x202ffacc | TIME [TIME:] | 0x20465bed |  | 1 | 0 | 0..0 | 0x33/0x0e/2:3 |  |
| 429 | 0x202ffb08 | GROUP [GROUP:] | 0x20465c02 |  | 1 | 0 | 0..26 | 0x33/0x12/0:1 |  |
| 430 | 0x202ffb44 | Alarm Area (Group) | 0x20480fd2 | 0x38cb0 | 2 | 250 | 80..86 | 0x4c/0x0d/0:2 | 0317 |
| 431 | 0x202ffb80 | (cont.) | - |  | 0 | - | string/blob 0 B | 0x4c/0x0d/1:2 |  |
| 432 | 0x202ffbbc | Alarm Area (RX/Memory) | 0x20481719 | 0x344ee | 1 | 2 | Limited/Extended/Both | 0x03/0x09/0:1 | 0318 |
| 433 | 0x202ffbf8 | DTMF Speed | 0x20481722 | 0x344f7 | 1 | 0 | 100ms/200ms/300ms/500ms | 0x03/0x09/0:1 | 0320 |
| 434 | 0x202ffc34 | Save Form | 0x204815f9 | 0x343ce | 1 | 0 | Now Ver/Old Ver (1.40 - 1.44)/Old Ver (1.31 - 1.32)/Old Ver (1.30)/Old Ver (1.20 - 1.24)/Old Ver (1.10 - 1.13)/Old Ver ( | 0x03/0x09/0:1 |  |
| 435 | 0x202ffc70 | Link to Reflector [Direct Input] | - |  | 0 | - | string/blob 0 B | 0x00/0x11/0:3 |  |
| 436 | 0x202ffcac | Link to Reflector [Direct Input] | - |  | 0 | - | string/blob 0 B | 0x00/0x11/1:3 |  |
| 437 | 0x202ffce8 | Link to Reflector [Direct Input] | - |  | 0 | - | string/blob 0 B | 0x00/0x11/2:3 |  |
| 438 | 0x202ffd24 | Picture Size | 0x20481725 | 0x344fa | 1 | 1 | 160×120/320×240/640×480 | 0x03/0x09/0:1 |  |
| 439 | 0x202ffd60 | Picture Quality | 0x20481726 | 0x344fb | 1 | 1 | Low (25%)/Standard (50%)/High (75%) | 0x03/0x09/0:1 |  |
| 440 | 0x202ffd9c | (cont.) | 0x20481727 | 0x344fc | 8 | - | string/blob 8 B | 0xff/0x00/0:1 |  |
| 441 | 0x202ffdd8 | Mode | 0x204793ec |  | 1 | 0 | LSB/LSB-D/USB/USB-D/CW/CW-R/RTTY/RTTY-R/AM/AM-D/FM/FM-D/DV/DD | 0x03/0x09/0:1 |  |
| 442 | 0x202ffe14 | Filter | 0x204793ed |  | 1 | 0 | FIL1/FIL2/FIL3 | 0x03/0x09/0:1 |  |
| 443 | 0x202ffe50 | Filter BW (144M) | 0x204793ee |  | 1 | 0 | 0..0 | 0x3a/0x0b/0:1 |  |
| 444 | 0x202ffe8c | Filter BW (430M) | 0x204793ef |  | 1 | 0 | 0..0 | 0x3a/0x0b/0:1 |  |
| 445 | 0x202ffec8 | Filter BW (1200M) | 0x204793f0 |  | 1 | 0 | 0..0 | 0x3a/0x0b/0:1 |  |
| 446 | 0x202fff04 | Filter Type | 0x204793f1 |  | 1 | 0 | SHARP/SOFT | 0x03/0x09/0:1 |  |
| 447 | 0x202fff40 | USB Output Select | 0x204793fa |  | 1 | 0 | AF/IF | 0x03/0x09/0:1 |  |
| 448 | 0x202fff7c | USB AF Output Level | 0x204793fc |  | 1 | 0 | 0..255 | 0x04/0x0a/0:1 |  |
| 449 | 0x202fffb8 | USB AF SQL | 0x204793fd |  | 1 | 0 | OFF (Open)/ON | 0x03/0x09/0:1 |  |
| 450 | 0x202ffff4 | USB IF Output Level | 0x204793fe |  | 1 | 0 | 0..255 | 0x04/0x0a/0:1 |  |
| 451 | 0x20300030 | USB MOD Level | 0x204793fb |  | 1 | 0 | 0..255 | 0x04/0x0a/0:1 |  |
| 452 | 0x2030006c | DATA MOD | 0x204793f4 |  | 1 | 0 | MIC/ACC/MIC, ACC/USB/MIC, USB/LAN | 0x03/0x09/0:1 |  |
| 453 | 0x203000a8 | SSB-D TX Bandwidth | 0x204793f8 |  | 1 | 0 | 0..3 | 0x48/0x0d/0:2 |  |
| 454 | 0x203000e4 | SSB-D TX Bandwidth | 0x204793f9 |  | 1 | 0 | 0..3 | 0x48/0x0d/1:2 |  |
| 455 | 0x20300120 | DATA OFF MOD | 0x204793f3 |  | 1 | 0 | MIC/ACC/MIC, ACC/USB/MIC, USB/LAN | 0x03/0x09/0:1 |  |
| 456 | 0x2030015c | COMP | 0x204793f2 |  | 1 | 0 | OFF/ON | 0x03/0x09/0:1 |  |
| 457 | 0x20300198 | SSB TBW | 0x204793f5 |  | 1 | 0 | WIDE/MID/NAR | 0x03/0x09/0:1 |  |
| 458 | 0x203001d4 | SSB TX Bandwidth | 0x204793f6 |  | 1 | 0 | 0..3 | 0x48/0x0d/0:2 |  |
| 459 | 0x20300210 | SSB TX Bandwidth | 0x204793f7 |  | 1 | 0 | 0..3 | 0x48/0x0d/1:2 |  |
| 460 | 0x2030024c | USB SEND | 0x204793ff |  | 1 | 0 | OFF/USB (A) DTR/USB (A) RTS/USB (B) DTR/USB (B) RTS | 0x03/0x09/0:1 |  |
| 461 | 0x20300288 | USB Keying (CW) | 0x20479400 |  | 1 | 0 | OFF/USB (A) DTR/USB (A) RTS/USB (B) DTR/USB (B) RTS | 0x03/0x09/0:1 |  |
| 462 | 0x203002c4 | USB Keying (RTTY) | 0x20479401 |  | 1 | 0 | OFF/USB (A) DTR/USB (A) RTS/USB (B) DTR/USB (B) RTS | 0x03/0x09/0:1 |  |
| 463 | 0x20300300 | Inhibit Timer at USB Connection | 0x20479402 |  | 1 | 0 | OFF/ON | 0x03/0x09/0:1 |  |
| 464 | 0x2030033c | CI-V Baud Rate | 0x20479403 |  | 1 | 0 | 4800/9600/19200/Auto | 0x03/0x09/0:1 |  |
| 465 | 0x20300378 | CI-V Address | 0x20479404 |  | 1 | 0 | 2..223 | 0x3b/0x0b/0:1 |  |
| 466 | 0x203003b4 | CI-V Transceive | 0x20479405 |  | 1 | 0 | OFF/ON | 0x03/0x09/0:1 |  |
| 467 | 0x203003f0 | CI-V USB Port | 0x20479406 |  | 1 | 0 | Link to [REMOTE]/Unlink from [REMOTE] | 0x03/0x09/0:1 |  |
| 468 | 0x2030042c | CI-V USB Baud Rate | 0x20479407 |  | 1 | 0 | 4800/9600/19200/38400/57600/115200/Auto | 0x03/0x09/0:1 |  |
| 469 | 0x20300468 | CI-V USB Echo Back | 0x20479408 |  | 1 | 0 | OFF/ON | 0x03/0x09/0:1 |  |
| 470 | 0x203004a4 | (cont.) | 0x20481723 | 0x344f8 | 1 | 1 | 0..1 | 0xff/0x00/0:1 | 0338 |
| 471 | 0x203004e0 | (cont.) | 0x20481724 | 0x344f9 | 1 | 1 | 0..2 | 0xff/0x00/0:1 | 0339 |
| 472 | 0x2030051c | (cont.) | 0x204811aa | 0x38e88 | 1 | 0 | 2..0 | 0xff/0x00/0:1 |  |

## 9. Action rows (kind 3, table 0x202f242c, 124 × 20 bytes)

{fn action, fn enable-or-visible (0 = always), u32 flags, char* English, char* Japanese} [C].
Flags byte 0 is the row style: 0x00 plain action, 0x0a "Select" load-option check row, 0x19
file/slot row filled at run time (label 0), 0x13/0x23 information rows, 0x15/0x1d/0x1f/0x20/0x27
DR/list rows [C for values, I for names]. Rows with an empty label are filled at run time
(file names, call signs, repeater names) [I]. The full list is in section 14.

## 10. Popups, QUICK menus and the MULTI knob

**Popup record** (0x48 bytes, table 0x202f2f9c, 210 entries) [C for layout, I for hook roles]:

| Off | Meaning |
|---|---|
| +0x00 | byte0 style (0 list), byte1 item count, byte2 rows |
| +0x04 | draw/open hook (0x200b36ec for the two main QUICK menus) |
| +0x08 | per-item activation hook (item popups 50-209: the function that runs the item) |
| +0x0c | hook (0x200b37c0 = cursor fix-up for most lists) |
| +0x10 | hook (0x200b3950 = build visible list for most lists) |
| +0x14 | item filter (index → hidden?), e.g. 0x200b39e8 maps the index through the id list and asks `quick_item_is_hidden` 0x200b34c0 |
| +0x20 | pointer to the cursor byte (0x20479905) for QUICK 1/2 |
| +0x24 | pointer to the saved cursor (0x20482000/0x20482001, settings block 3) |
| +0x28 | style words (0x02020000 etc.) |
| +0x2c | 0x101 |
| +0x30 / +0x34 | English title / English item label |
| +0x38 / +0x3c | Japanese title / item label |
| +0x44 | pointer to the item-id byte list (ids are popup indexes) |

So QUICK menus are popups whose items are themselves popup records (50-209) carrying a label at
+0x34 and an action at +0x08. Current popup state: 0x20479904 (+0 popup id, +2 last index,
+0x24 up to four visible ids per page) [C]. 25 popups are titled QUICK MENU; the main-screen ones
are popup 1 (VFO/memory) and popup 2 (DR) [I from their item lists]:

- popup 1: <<Normal Mode>> (0x80), VFO/MEMORY, Meter Select, Multi-func. Meter OFF, GPS
  Information, GPS Position, Weather Information, Temporary Skip Set/Cancel, Home CH Set
- popup 2 (DR): adds <<Select from All Repeaters>>, Group Select ×2, Repeater Detail, Memory
  Write, SKIP
- popup 14-19 SCAN SELECT (13 items: ⊿F scan, memory scan, select memory scan ★1/★2/★3/★1,2,3,
  mode select scan, Normal, Near Repeater (DV/FM), (DV), (FM)), popup 20 HOME CH SET, popup 33 DTMF
  (d0..d#, Direct Input), 37 METER SELECT, 38 SELECT, 39 SELECT ALL CLEAR, 40 TONE SET,
  41 DISPLAY FILE, 42/43 GROUP SELECT (49 groups), 44 GPS TX MODE, 45 RX>CS, 46 ADD TO
  REPEATER LIST, 47 ADD TO YOUR MEMORY, 48 COMPASS DIRECTION, 49 DISPLAY SELECT (MAIN/SUB);
  the others are QUICK menus of the list screens (file, memory, keyer, repeater list, GPS memory,
  RX/TX history, preset...) [C for the titles and item lists].

The QUICK key is function 0x39 → 0x2007a5b8 → `popup_open` 0x2007081c(1, 0) [C for the call,
I for the role].

**MULTI knob menu** (table 0x2030a940, 22 × 16 bytes) [C for content, I for field names]:
{u32 widget class, char* label, u32 format, u32 parameter id}. Items 1-21: RF POWER, MIC GAIN,
COMP, MONITOR, KEY SPEED, CW PITCH, TPF, TX INHIBIT, NB LEVEL, NB DEPTH, NB WIDTH, NR LEVEL,
NOTCH POSITION, NOTCH WIDTH, VOX GAIN, ANTI VOX, VOX DELAY, VOICE DELAY, BK-IN DELAY, RPT MONI,
LIMIT. Toggle items (TPF, TX INHIBIT, NOTCH WIDTH, VOICE DELAY, RPT MONI) carry a selector id in
the low half of the format word (0x75, 0x76, 0x46, 0x72, 0x77) [C], the others a level-parameter
id (1, 0xa, 0xc, ...) into the level parameter table around 0x2030aabc (records {u8* var, min,
max, ..., apply fn 0x2009bf18}) [I]. MULTI code: 0x2009c050..0x2009d68c [I].

**FUNCTION screen → MULTI sub-menus** (table 0x2030a8c0: 8-byte records {char* label or 0,
u8 item[4]}, indexed by list number, read at 0x2009c194 and 0x2009c374; the NB/NR/NOTCH/VOX/BKIN
records are entries 10-14 at 0x2030a910-0x2030a930; entries 1-9 and 15 have no label and hold
lists such as {1,2,3,4} RF POWER/MIC GAIN/COMP/MONITOR and {1,5,6} RF POWER/KEY SPEED/CW PITCH,
most likely the per-mode MULTI menus [I]; verifier correction of the base, which was given as
0x2030a900) [C for the lists]: holding a FUNCTION-screen button opens a
MULTI list made of item numbers: NB → 9, 10, 11 (LEVEL, DEPTH, WIDTH); NR → 12; NOTCH → 13, 14
(POSITION, WIDTH); VOX → 15-18 (GAIN, ANTI VOX, DELAY, VOICE DELAY); BKIN → 19 (DELAY). The
FUNCTION screen itself is base screen 5 (`keyfn_function` 0x20076dc8) [C]; its button layout is
in the layout database (part ids) and the touch zones, not in a list table [I].

## 11. Dialogs and messages

**Dialog record** (16 bytes, table 0x202eaaa8, 279 dialogs 0x000-0x116) [C]:

| Off | Meaning |
|---|---|
| +0x00 | flags: low nibble = number of buttons (1 OK/CLOSE, 2 YES/NO, 3 YES/NO/CANCEL); 0x10 = modal with buttons; 0x20 = error style with CLOSE; 0x08 = timed toast (closes itself); 0x04 = copied into the state flags (bit 1 of 0x2042187c+5); 0x40 = also call 0x2007ccb4 |
| +0x01 | 0 |
| +0x02 / +0x04 | timeout in ticks for toasts (100 or 200; the UI tick is about 125/s, so roughly 0.8 or 1.6 s) [I for the unit] |
| +0x06 | message id (row in 0x203148a4); 0x132 = none |
| +0x08 | pre-draw hook (progress dialogs, firmware update 0x2003d52c, capture complete...) |
| +0x0c | open hook, called by `dlg_prepare` |

`dlg_show` 0x2003c2cc(id, alt, arg) → `dlg_prepare` 0x2003c1f0 stores the id at 0x2042187c,
stops overlays (0x200b2b44, 0x200f0918, 0x20082858, 0x200d4438, 0x2003e274, 0x2006e528/4bc),
runs the +0xc hook, then sets bit 6 of 0x204105fd to request a redraw [C]. *Verifier correction:* the
second argument does **not** select an alternate message. When it is non-zero, `dlg_show` copies
the record's timeout halfword into 0x2042187c+2 (the toast timer): +0x02 normally, +0x04 when
0x2008773c() returns 1 (current screen 0xea with sub-state 0xc5/0xc6 and a further flag); when it
is zero the timer is 0 (no auto-close). The message id is always +0x06, read e.g. at 0x2003d27c
[C].

**Message row** (76 bytes, table 0x203148a4, 306 rows) [C]: {u8 icon type, 3 pad, char* en[9],
char* ja[9]}. Unused lines point to the empty string 0x203e16b8. Button captions are the last
lines of the row ("YES", "NO", "CLOSE", "CANCEL", "NEXT") [C]. The icon type indexes
0x2031a49c (4-byte {u8 enable, u8, u16 image}) [C for the access, U for the image ids]. The
language column comes from `msg_lang_index` 0x201624fc [C]. *Verifier note:* that helper
returns 0, 1 **or 2** (`f(bit1, bit0, r2)`: 0 if bit 0 of 0x204f54f0+8 is clear, 2 if the third
argument is 1, else bit 1). All message-box callers pass 0 so only columns 0/1 are used there, but
22 of its 100 call sites pass 1 and can get 2; what index 2 selects there (a font or layout
variant rather than a third language, since no table has a third column) is [U].

Start-up alarms: `alarm_table_walk` 0x20037b18 walks {flag byte*, dialog id} at 0x202ea84c and
shows the first set flag (bring-up gate 15) [C]. The unit-version dialogs are 0xab (SUB CPU not
working, msg 0x9f), 0xac (SUB CPU wrong version), 0xad (FPGA wrong version), 0xae (FPGA not
working), 0xaf (DV DSP wrong version), 0xb0 (DV DSP not working); the update screens are
0x9d-0xa0 (MAIN, SUB, FRONT CPU, DV DSP/FPGA), 0xa1 (complete), 0xa2-0xa7 (update errors) [C].
Note for bring-up.md: ids live in two spaces. Gate 15's dead-end walk of the 76-byte rows at
0x203148a4 gave **message** 0x9f, which is exactly the message that **dialog** 0xab shows ("SUB CPU
is not working"), so both numbers were right in their own table. Gate 10's "Updating FRONT CPU"
screen is dialog 0x9f = message 0x8e [C].

## 12. Touch, keys and soft keys

- `touch_poll` 0x200eff50 runs every main-loop pass: `touch_read_xy` copies X/Y (big-endian,
  9999 = no touch) from the front register mirror 0x2047a03c+0x14 with interrupts off; on a new
  press it calls `touch_hit_test` and dispatches key code 0x1c with the zone id [C].
- `touch_hit_test` 0x200efd9c picks the zone set by context: calibration/keyboard (0x2041064b,
  0x20410650), dialog (`touch_hit_dialog` 0x200efc74 / 0x200efad4 for dialog type 0xc), popup
  (`touch_hit_popup` 0x200efb24), list screens (0x200efb18/0x200efc10), else the main screen
  (`touch_hit_main` 0x200ef908, with `touch_zone_context` 0x200eeee8 choosing by screen and
  state) [C for the dispatch, I for the names].
- `touch_hit_rect_list` 0x200eee70(x, y, zone**, n): first zone with x0 ≤ x ≤ x1 and y0 ≤ y ≤ y1
  wins; it stores x, y at 0x204af1ae+6/+8 and returns the zone id [C]. Zone record: 10 bytes
  {u16 id, u16 x0, u16 x1, u16 y0, u16 y1} in 0x2030e800-0x20311500 [C]. Dialog buttons use
  0x203114d0: three {zone** list, u32 count} for 1, 2 and 3 buttons [C]. Example zones: id 2
  x 356-417 y 0-26, id 3 x 427-489 y 0-26 (top-right header keys) [C].
- After a touch is taken, bit 0x20 of 0x204af1ae (`touch_lock` 0x200eff0c) blocks further input
  until cleared (front-panel.md's ~0.7 s busy window) [I].
- Hard keys and the touch soft keys share one path: key code (front-panel.md) → function
  (0x202f0050, index = code − 1) → handler (0x202f009c, 434 entries, `key_func_handler_lookup`
  0x2006c954, linear search, falls back to a no-op) [C]. Codes 0x1c/0x1d are the touch soft
  keys, so on-screen buttons become key functions too [C, from front-panel.md and the table].
  MENU 0x0a → func 0x36, FUNCTION 0x0b → 0x22, M.SCOPE 0x0c → 0x35, QUICK 0x0d → 0x39,
  EXIT 0x0e → 0x32 [C].

## 13. Strings

- String pool: 0x203dd000-0x203f1000 (labels, options, messages), English ASCII and Japanese
  Shift-JIS mixed, no per-language blocks [C]. About 4,850 printable ASCII strings in the tail
  of E1.50 (3,321 in J1.02) [C, census.py].
- Every table carries the two languages side by side (node +0x08/+0x10, SET item +0x24/+0x30,
  action +0x0c/+0x10, popup +0x30/+0x38, message +0x04/+0x28) [C]. Display Language
  (`0x204815b1`, 1A 05 0177) chooses labels; System Language (`0x204815b2`, 0178) [I: messages and
  speech-independent system texts]; SPEECH Language is separate (SET 61).
- Other string areas: long firmware-update caution pages at 0x20334be2.. (in the code/data gap,
  drawn by the update screens) [I]; CW keyer and RTTY memory defaults at 0x203dfb11.. (the
  `CQ CQ CQ DE ICOM` texts) [C]; HTML log templates (`<font color = "#FFFFFF">`) at 0x202efccc for
  the RTTY/PSK decode log HTML file type [C]; `IcomCloneFormat3` (clone/settings file tag) at
  0x203e0234 [C]; `IC-9700 Voice Recorder Data` / `Voice TX Data` WAV tags at 0x2031334a [C].
- Error/warning messages and when they appear: the dialog table in section 15 lists, for each
  dialog, the message and the functions that raise it (from `dlg_show`/`dlg_show_ex` call sites
  with a constant id; 107 dialog ids have a constant-id caller, the rest are raised through a
  variable id) [C for the call sites].


## 14. Action rows (0x202f242c)

| Row | Record | Action fn | Enable fn | Flags | Label (EN) |
|---|---|---|---|---|---|
| 0 | 0x202f242c | 0x2008e040 | 0x2008e014 | 0x10715 |  |
| 1 | 0x202f2440 | 0x200f0a28 | 0x0 | 0x10700 | Touch Screen Calibration |
| 2 | 0x202f2454 | 0x2008e2ec | 0x0 | 0x10700 | Clone Mode |
| 3 | 0x202f2468 | 0x2008e348 | 0x0 | 0x10700 | Partial Reset |
| 4 | 0x202f247c | 0x2008e3c8 | 0x0 | 0x10700 | All Reset |
| 5 | 0x202f2490 | 0x200e10f4 | 0x200e10d8 | 0x10700 | Save Setting |
| 6 | 0x202f24a4 | 0x200e1460 | 0x200e1444 | 0x10700 | Load Setting |
| 7 | 0x202f24b8 | 0x200e1270 | 0x200e1254 | 0x10719 |  |
| 8 | 0x202f24cc | 0x200e1270 | 0x200e1254 | 0x10700 | <<New File>> |
| 9 | 0x202f24e0 | 0x200e1548 | 0x200e152c | 0x10719 |  |
| 10 | 0x202f24f4 | 0x200e1558 | 0x0 | 0x10700 | ALL |
| 11 | 0x202f2508 | 0x200e1578 | 0x0 | 0x10700 | Repeater List Only |
| 12 | 0x202f251c | 0x200e1598 | 0x0 | 0x1070a | CI-V Address |
| 13 | 0x202f2530 | 0x200e15cc | 0x0 | 0x1070a | REF Adjust |
| 14 | 0x202f2544 | 0x200e1600 | 0x0 | 0x1070a | Network Settings |
| 15 | 0x202f2558 | 0x200e1634 | 0x0 | 0x1070a | My Station |
| 16 | 0x202f256c | 0x200e1668 | 0x0 | 0x1070a | DV Gateway Settings |
| 17 | 0x202f2580 | 0x200e169c | 0x0 | 0x1070a | Antenna Memory |
| 18 | 0x202f2594 | 0x2008dff0 | 0x2008dff4 | 0x1070a | Other Settings & Memories |
| 19 | 0x202f25a8 | 0x200e16d0 | 0x0 | 0x10700 | <<Load>> |
| 20 | 0x202f25bc | 0x200e32c8 | 0x200e2228 | 0x10700 | Import |
| 21 | 0x202f25d0 | 0x200e32ec | 0x200e2228 | 0x10700 | Repeater List |
| 22 | 0x202f25e4 | 0x200e3310 | 0x200e2228 | 0x10700 | Your Call Sign |
| 23 | 0x202f25f8 | 0x200e3334 | 0x200e2228 | 0x10700 | GPS Memory |
| 24 | 0x202f260c | 0x200e3358 | 0x200e152c | 0x10719 |  |
| 25 | 0x202f2620 | 0x200e33f4 | 0x200e152c | 0x10719 |  |
| 26 | 0x202f2634 | 0x200e349c | 0x200e152c | 0x10719 |  |
| 27 | 0x202f2648 | 0x200e3544 | 0x0 | 0x10700 | Keep RPT order/SKIP settings |
| 28 | 0x202f265c | 0x200e35f0 | 0x0 | 0x10700 | Keep SKIP settings |
| 29 | 0x202f2670 | 0x200e3618 | 0x0 | 0x10700 | Rewrite all |
| 30 | 0x202f2684 | 0x200e363c | 0x200e3660 | 0x10700 | Export |
| 31 | 0x202f2698 | 0x200e36e0 | 0x200e3660 | 0x10700 | Repeater List |
| 32 | 0x202f26ac | 0x200e3704 | 0x200e3660 | 0x10700 | Your Call Sign |
| 33 | 0x202f26c0 | 0x200e3728 | 0x200e3660 | 0x10700 | GPS Memory |
| 34 | 0x202f26d4 | 0x200e374c | 0x200e1254 | 0x10700 | <<New File>> |
| 35 | 0x202f26e8 | 0x200e374c | 0x200e1254 | 0x10719 |  |
| 36 | 0x202f26fc | 0x200e374c | 0x200e1254 | 0x10719 |  |
| 37 | 0x202f2710 | 0x200e374c | 0x200e1254 | 0x10719 |  |
| 38 | 0x202f2724 | 0x200e17c4 | 0x200e17a8 | 0x10700 | Firmware Update |
| 39 | 0x202f2738 | 0x200e18b4 | 0x200e1898 | 0x10719 |  |
| 40 | 0x202f274c | 0x200e1a68 | 0x200e1a4c | 0x10700 | Screen Capture View |
| 41 | 0x202f2760 | 0x200db774 | 0x200e1a78 | 0x10719 |  |
| 42 | 0x202f2774 | 0x200e1b84 | 0x200e1b68 | 0x10700 | TX/RX Picture View |
| 43 | 0x202f2788 | 0x200e1c50 | 0x200e1c34 | 0x10719 |  |
| 44 | 0x202f279c | 0x200e0e40 | 0x200e0dd4 | 0x10700 | Format |
| 45 | 0x202f27b0 | 0x200e0f98 | 0x200e0f28 | 0x10700 | Unmount |
| 46 | 0x202f27c4 | 0x2008e10c | 0x2008e0a8 | 0x10700 | <<NTP TIME SYNC>> |
| 47 | 0x202f27d8 | 0x2008e190 | 0x2008e14c | 0x10700 | SD Card Info |
| 48 | 0x202f27ec | 0x2008e1c0 | 0x0 | 0x10700 | Version |
| 49 | 0x202f2800 | 0x2008dff0 | 0x0 | 0x10713 | MAC Address |
| 50 | 0x202f2814 | 0x2008dff0 | 0x2008dff4 | 0x10723 |  |
| 51 | 0x202f2828 | 0x2008e500 | 0x2008e4f0 | 0x1071f |  |
| 52 | 0x202f283c | 0x2008e500 | 0x2008e4f0 | 0x10720 | Same as the DV Mode Setting |
| 53 | 0x202f2850 | 0x2008e60c | 0x2008e5fc | 0x10700 | CQCQCQ |
| 54 | 0x202f2864 | 0x2008e674 | 0x2008e664 | 0x1071d |  |
| 55 | 0x202f2878 | 0x2008e8ac | 0x2008e754 | 0x1071d |  |
| 56 | 0x202f288c | 0x2008eb1c | 0x2008e988 | 0x1071d |  |
| 57 | 0x202f28a0 | 0x2008e5a0 | 0x2008e590 | 0x10700 | OFF |
| 58 | 0x202f28b4 | 0x2008e5cc | 0x2008e5bc | 0x10122 |  |
| 59 | 0x202f28c8 | 0x2008f0e8 | 0x2008f090 | 0x1070c |  |
| 60 | 0x202f28dc | 0x2008efd8 | 0x2008eff0 | 0x1071d |  |
| 61 | 0x202f28f0 | 0x2008f000 | 0x2008f018 | 0x10700 | <<Move End>> |
| 62 | 0x202f2904 | 0x2008f028 | 0x2008f04c | 0x1071d |  |
| 63 | 0x202f2918 | 0x2008f05c | 0x2008f080 | 0x10700 | <<Move End>> |
| 64 | 0x202f292c | 0x2008ec68 | 0x2008ec58 | 0x10700 | NOT USED* |
| 65 | 0x202f2940 | 0x2008ec68 | 0x2008ec58 | 0x1071d | GW |
| 66 | 0x202f2954 | 0x2008ec68 | 0x2008ec58 | 0x1071d |  |
| 67 | 0x202f2968 | 0x2008eef8 | 0x2008ef38 | 0x10700 | <<Add Write>> |
| 68 | 0x202f297c | 0x2008ef68 | 0x2008efa8 | 0x10700 | <<Overwrite>> |
| 69 | 0x202f2990 | 0x2008ee50 | 0x2008ee90 | 0x10700 | <<Add Write>> |
| 70 | 0x202f29a4 | 0x2008eea4 | 0x2008eee4 | 0x10700 | <<Overwrite>> |
| 71 | 0x202f29b8 | 0x2008ed48 | 0x2008eccc | 0x1071d |  |
| 72 | 0x202f29cc | 0x2008f540 | 0x2008f530 | 0x10700 | Local CQ |
| 73 | 0x202f29e0 | 0x2008f560 | 0x2008f6a8 | 0x10000 | Use Reflector |
| 74 | 0x202f29f4 | 0x2008f580 | 0x0 | 0x10000 | Link to Reflector |
| 75 | 0x202f2a08 | 0x2008f588 | 0x2008f6a8 | 0x10000 | Unlink Reflector |
| 76 | 0x202f2a1c | 0x2008f5a8 | 0x2008f6a8 | 0x10000 | Echo Test |
| 77 | 0x202f2a30 | 0x2008f5c8 | 0x2008f6a8 | 0x10000 | Repeater Information |
| 78 | 0x202f2a44 | 0x2008f648 | 0x2008f5e8 | 0x10700 | Internet |
| 79 | 0x202f2a58 | 0x2008f668 | 0x2008f6a8 | 0x10019 |  |
| 80 | 0x202f2a6c | 0x2008f6b8 | 0x2008f76c | 0x10725 |  |
| 81 | 0x202f2a80 | 0x2008f828 | 0x2008f82c | 0x10701 | No Repeater Found |
| 82 | 0x202f2a94 | 0x2008f83c | 0x2008f86c | 0x1071d |  |
| 83 | 0x202f2aa8 | 0x2008f8c8 | 0x2008f910 | 0x10700 | <<Terminal Mode>> |
| 84 | 0x202f2abc | 0x2008f8e0 | 0x2008f910 | 0x10700 | <<Access Point Mode>> |
| 85 | 0x202f2ad0 | 0x2008f8f8 | 0x2008f910 | 0x10700 | <<Normal Mode>> |
| 86 | 0x202f2ae4 | 0x2008f9ec | 0x2008f9dc | 0x10700 | ------ |
| 87 | 0x202f2af8 | 0x2008fa0c | 0x2008f9fc | 0x10700 | CQCQCQ |
| 88 | 0x202f2b0c | 0x2008f0fc | 0x0 | 0x1072a |  |
| 89 | 0x202f2b20 | 0x2008f1c0 | 0x2008f1ec | 0x10700 | All Memories |
| 90 | 0x202f2b34 | 0x2008f1fc | 0x2008f23c | 0x10700 | (No Group) |
| 91 | 0x202f2b48 | 0x2008f1fc | 0x2008f23c | 0x10727 |  |
| 92 | 0x202f2b5c | 0x2008f2c4 | 0x2008f37c | 0x10327 |  |
| 93 | 0x202f2b70 | 0x2008f2c4 | 0x2008f37c | 0x10700 | <<Move End>> |
| 94 | 0x202f2b84 | 0x2008f3ac | 0x0 | 0x10700 | OFF |
| 95 | 0x202f2b98 | 0x2008f3b4 | 0x0 | 0x10700 | RX |
| 96 | 0x202f2bac | 0x2008f3d8 | 0x2008f3ec | 0x10700 | <<Add Write>> |
| 97 | 0x202f2bc0 | 0x2008f418 | 0x2008f42c | 0x10700 | <<Overwrite>> |
| 98 | 0x202f2bd4 | 0x2008f4e8 | 0x2008f520 | 0x10700 | <<Write>> |
| 99 | 0x202f2be8 | 0x2008f4fc | 0x0 | 0x10128 |  |
| 100 | 0x202f2bfc | 0x2008e460 | 0x2008e3dc | 0x1070b |  |
| 101 | 0x202f2c10 | 0x2008e4d0 | 0x2008e490 | 0x1070d |  |
| 102 | 0x202f2c24 | 0x2008fa20 | 0x2008e3dc | 0x1010f |  |
| 103 | 0x202f2c38 | 0x2008fa28 | 0x2008e3dc | 0x10710 |  |
| 104 | 0x202f2c4c | 0x2008fa30 | 0x2008e3dc | 0x10710 |  |
| 105 | 0x202f2c60 | 0x200e0d88 | 0x200e0d64 | 0x10712 |  |
| 106 | 0x202f2c74 | 0x200e0dc0 | 0x200e0d9c | 0x10712 |  |
| 107 | 0x202f2c88 | 0x200e2438 | 0x200e2344 | 0x1070e |  |
| 108 | 0x202f2c9c | 0x200e1f94 | 0x200e1f78 | 0x10700 |  |
| 109 | 0x202f2cb0 | 0x2008dff0 | 0x2008dff4 | 0x10700 | <<REC Start>> |
| 110 | 0x202f2cc4 | 0x2008dff0 | 0x2008dff4 | 0x10700 | <<REC Stop>> |
| 111 | 0x202f2cd8 | 0x200e2070 | 0x200e2054 | 0x10700 | Play Files |
| 112 | 0x202f2cec | 0x200e2114 | 0x200e20f8 | 0x10718 |  |
| 113 | 0x202f2d00 | 0x200e22a8 | 0x200e21e0 | 0x1071a |  |
| 114 | 0x202f2d14 | 0x2008dff0 | 0x2008dff4 | 0x10701 | -- No Folder -- |
| 115 | 0x202f2d28 | 0x2008dff0 | 0x2008dff4 | 0x10701 | -- No File -- |
| 116 | 0x202f2d3c | 0x2008ec48 | 0x2008ec4c | 0x10701 | -- Blank -- |
| 117 | 0x202f2d50 | 0x2008fa34 | 0x0 | 0x10617 |  |
| 118 | 0x202f2d64 | 0x2008fa44 | 0x2008fa58 | 0x1071b |  |
| 119 | 0x202f2d78 | 0x2008fac0 | 0x2008fad4 | 0x10700 | <<Write>> |
| 120 | 0x202f2d8c | 0x200e2528 | 0x200e250c | 0x1052f | Connection IP Address List |
| 121 | 0x202f2da0 | 0x200e2538 | 0x0 | 0x10700 | Not Use |
| 122 | 0x202f2db4 | 0x200e2574 | 0x200e152c | 0x10719 |  |
| 123 | 0x202f2dc8 | 0x2008fae4 | 0x2008dff4 | 0x10200 |  |

## 15. Dialogs (0x202eaaa8)

Timeout in UI ticks; "Shown from" lists functions that call `dlg_show`/`dlg_show_ex` with this id as a constant [C].

| Dialog | Flags | Timeout | Msg | Hook (+8) | Hook (+0xc) | First line(s) of message | Shown from (function) |
|---|---|---|---|---|---|---|---|
| 0x000 | 0x00 | 0 | 0x132 |  |  |  | 0x2003d1a4 |
| 0x001 | 0x12 | 0 | 0xa9 |  |  | Clear? / YES | 0x200c74b4 |
| 0x002 | 0x12 | 0 | 0xaa |  |  | Clear the recorded voice and name? / YES | 0x200ab0e8, 0x200ac1b8, 0x200ac23c |
| 0x003 | 0x12 | 0 | 0xb0 |  |  | Cancel edit? / YES | 0x20047704, 0x20078878, 0x200788e8, 0x20078940, 0x200789b4,  |
| 0x004 | 0x08 | 100 | 0x0 |  |  | Duplicate Call Sign. | 0x2000d6fc, 0x2000da14, 0x20027214, 0x20027408, 0x200468d0,  |
| 0x005 | 0x08 | 100 | 0x1 |  |  | Duplicate Call Sign in the / same band. |  |
| 0x006 | 0x08 | 100 | 0x2 |  |  | MEMORY FULL! | 0x2000d6fc, 0x2000da14, 0x20027214, 0x20027408, 0x20065454,  |
| 0x007 | 0x12 | 0 | 0xf1 |  |  | Delete? / YES | 0x200b5110 |
| 0x008 | 0x12 | 0 | 0xf1 |  |  | Delete? / YES |  |
| 0x009 | 0x12 | 0 | 0xf1 |  |  | Delete? / YES |  |
| 0x00a | 0x12 | 0 | 0xf3 |  |  | Delete all? / YES | 0x200b54e0 |
| 0x00b | 0x12 | 0 | 0xf2 |  |  | Delete all in group? / YES |  |
| 0x00c | 0x12 | 0 | 0xf5 |  |  | Add write? / YES | 0x200c77d0, 0x200f3ef0 |
| 0x00d | 0x12 | 0 | 0xf4 |  |  | Overwrite? / YES | 0x200c74b4, 0x200f3dac |
| 0x00e | 0x12 | 0 | 0xf6 |  |  | Write? / YES |  |
| 0x00f | 0x08 | 100 | 0x3 |  |  | Please set Call Sign. | 0x200468d0, 0x2021a148, 0x2021a2e0 |
| 0x010 | 0x08 | 100 | 0x5 |  |  | Memory is used in DR / function. |  |
| 0x011 | 0x08 | 100 | 0x6 |  |  | Set a frequency. |  |
| 0x012 | 0x08 | 100 | 0x4 |  |  | No repeater is found. | 0x200ec270 |
| 0x013 | 0x08 | 100 | 0x4 |  |  | No repeater is found. |  |
| 0x014 | 0x08 | 100 | 0x7 |  |  | GPS is invalid, position data / is not fixed. | 0x200b6020, 0x200cfdec, 0x200d6c2c |
| 0x015 | 0x08 | 100 | 0x8 |  |  | No repeater found. | 0x20214da0 |
| 0x016 | 0x08 | 200 | 0x9 |  |  | GPS is invalid. / Search by last valid position. | 0x200b5fac, 0x200cfdec, 0x200d6ce8 |
| 0x017 | 0x08 | 100 | 0xa |  |  | No SD Card is found. |  |
| 0x018 | 0x08 | 100 | 0xb |  |  | Mounting SD Card. / Please wait... |  |
| 0x019 | 0x08 | 200 | 0xc |  |  | The SD Card is not formatted / in FAT/FAT32. |  |
| 0x01a | 0x08 | 100 | 0xd |  |  | Unmount is completed. | 0x200df81c |
| 0x01b | 0x08 | 100 | 0x11 |  |  | No USB Flash Drive is found. |  |
| 0x01c | 0x08 | 100 | 0x12 |  |  | Mounting USB Flash Drive. / Please wait... |  |
| 0x01d | 0x08 | 200 | 0x13 |  |  | The USB Flash Drive is not / formatted in FAT/FAT32. |  |
| 0x01e | 0x08 | 100 | 0xe |  |  | Recording started. | 0x200e1c60 |
| 0x01f | 0x08 | 100 | 0xf |  |  | Recording stopped. | 0x200e1e3c |
| 0x020 | 0x12 | 0 | 0xde |  |  | Delete file? / YES | 0x200b5110 |
| 0x021 | 0x12 | 0 | 0xdf |  |  | Delete all files? / YES | 0x200b54e0 |
| 0x022 | 0x12 | 0 | 0xe0 |  |  | Delete folder? / YES | 0x200b5110 |
| 0x023 | 0x12 | 0 | 0xe1 |  |  | Delete all folders? / YES |  |
| 0x024 | 0x13 | 0 | 0xe4 |  |  | Keep 'SKIP' settings in the Repeater / List? |  |
| 0x025 | 0x12 | 0 | 0xe5 |  |  | Load file? / YES |  |
| 0x026 | 0x12 | 0 | 0xe6 |  |  | Load file? / The new "REF Adjust" setting |  |
| 0x027 | 0x00 | 0 | 0x1b |  |  | COMPLETED! / Restart the IC-9700. | 0x200dce90 |
| 0x028 | 0x00 | 0 | 0x1c |  |  | COMPLETED! / Restart the IC-9700. | 0x200dce90 |
| 0x029 | 0x12 | 0 | 0xe7 |  |  | Save file? / YES |  |
| 0x02a | 0x12 | 0 | 0xe8 |  |  | Settings will be saved in / old format (1.00 - 1.06). |  |
| 0x02b | 0x12 | 0 | 0xe9 |  |  | Settings will be saved in / old format (1.10 - 1.13). |  |
| 0x02c | 0x12 | 0 | 0xea |  |  | Settings will be saved in / old format (1.20 - 1.24). |  |
| 0x02d | 0x12 | 0 | 0xeb |  |  | Settings will be saved in / old format (1.30). |  |
| 0x02e | 0x12 | 0 | 0xec |  |  | Settings will be saved in / old format (1.31 - 1.32). |  |
| 0x02f | 0x12 | 0 | 0xed |  |  | Settings will be saved in / old format (1.40 - 1.44). |  |
| 0x030 | 0x12 | 0 | 0xf4 |  |  | Overwrite? / YES |  |
| 0x031 | 0x12 | 0 | 0xf7 |  |  | Overwrite read-only file? / YES |  |
| 0x032 | 0x12 | 0 | 0xef | 0x2003d604 |  | Overwrite? / YES | 0x200a96f0 |
| 0x033 | 0x12 | 0 | 0xf0 | 0x2003d604 |  | Overwrite read-only file? / YES | 0x200a96f0 |
| 0x034 | 0x08 | 100 | 0x1f |  |  | COMPLETED! | 0x200dc06c |
| 0x035 | 0x00 | 0 | 0x20 |  |  | Converting the setting data takes up / to 30 seconds. |  |
| 0x036 | 0x12 | 0 | 0xee |  |  | Depending on the version, / all the settings and memories | 0x200dacac |
| 0x037 | 0x12 | 0 | 0xef | 0x2003d638 |  | Overwrite? / YES |  |
| 0x038 | 0x12 | 0 | 0xf0 | 0x2003d638 |  | Overwrite read-only file? / YES |  |
| 0x039 | 0x08 | 100 | 0x21 | 0x2003d670 |  | COMPLETED! | 0x200dc540 |
| 0x03a | 0x12 | 0 | 0x120 |  |  | The Application has requested to / transfer a picture. | 0x200aa0ec |
| 0x03b | 0x01 | 0 | 0x121 | 0x2003d6b8 |  | IP Address: / Network Name: | 0x200a9450 |
| 0x03c | 0x12 | 0 | 0xf8 |  |  | Write Memory? / YES |  |
| 0x03d | 0x08 | 100 | 0x2d |  |  | The frequency will be skipped. / (For 5 minutes) |  |
| 0x03e | 0x08 | 100 | 0x2e |  |  | The frequency will be skipped. / (For 10 minutes) |  |
| 0x03f | 0x08 | 100 | 0x2f |  |  | The frequency will be skipped. / (For 15 minutes) |  |
| 0x040 | 0x08 | 100 | 0x30 |  |  | The frequency will be skipped. / (While Scanning) |  |
| 0x041 | 0x08 | 100 | 0x31 |  |  | The frequency will be skipped. / (While Powered ON) |  |
| 0x042 | 0x08 | 200 | 0x32 |  |  | The frequency will be skipped. / (For 5 minutes) |  |
| 0x043 | 0x08 | 200 | 0x33 |  |  | The frequency will be skipped. / (For 10 minutes) |  |
| 0x044 | 0x08 | 200 | 0x34 |  |  | The frequency will be skipped. / (For 15 minutes) |  |
| 0x045 | 0x08 | 200 | 0x35 |  |  | The frequency will be skipped. / (While Scanning) |  |
| 0x046 | 0x08 | 200 | 0x36 |  |  | The frequency will be skipped. / (While Powered ON) |  |
| 0x047 | 0x08 | 100 | 0x37 |  |  | The memory will be skipped. / (For 5 minutes) |  |
| 0x048 | 0x08 | 100 | 0x38 |  |  | The memory will be skipped. / (For 10 minutes) |  |
| 0x049 | 0x08 | 100 | 0x39 |  |  | The memory will be skipped. / (For 15 minutes) |  |
| 0x04a | 0x08 | 100 | 0x3a |  |  | The memory will be skipped. / (While Scanning) |  |
| 0x04b | 0x08 | 100 | 0x3b |  |  | The memory will be skipped. / (While Powered ON) |  |
| 0x04c | 0x08 | 200 | 0x3c |  |  | The memory will be skipped. / (For 5 minutes) |  |
| 0x04d | 0x08 | 200 | 0x3d |  |  | The memory will be skipped. / (For 10 minutes) |  |
| 0x04e | 0x08 | 200 | 0x3e |  |  | The memory will be skipped. / (For 15 minutes) |  |
| 0x04f | 0x08 | 200 | 0x3f |  |  | The memory will be skipped. / (While Scanning) |  |
| 0x050 | 0x08 | 200 | 0x40 |  |  | The memory will be skipped. / (While Powered ON) |  |
| 0x051 | 0x08 | 100 | 0x41 |  |  | All Temporary Skip channels are / deleted. |  |
| 0x052 | 0x12 | 0 | 0xbd |  |  | Stop recording? / YES | 0x200e1020, 0x200e12f8, 0x200e138c, 0x200e16f0 |
| 0x053 | 0x00 | 0 | 0x1d |  |  | Data error. / Restart the IC-9700. | 0x200dce90 |
| 0x054 | 0x00 | 0 | 0x1e |  |  | Data error. / Restart the IC-9700. | 0x200dd4c8 |
| 0x055 | 0x08 | 100 | 0x10 |  |  | Illegal file name. | 0x200da998 |
| 0x056 | 0x08 | 100 | 0x14 |  |  | SD Card error. | 0x200aafc4, 0x200dbee4, 0x200dc540, 0x200dfb60 |
| 0x057 | 0x08 | 100 | 0x17 |  |  | USB Flash Drive error. |  |
| 0x058 | 0x08 | 100 | 0x15 |  |  | SD Card is full. | 0x200dbee4, 0x200dc06c, 0x200dc540 |
| 0x059 | 0x08 | 100 | 0x18 |  |  | USB Flash Drive is full. |  |
| 0x05a | 0x12 | 0 | 0xf9 |  |  | Format OK? / YES | 0x200dad60 |
| 0x05b | 0x12 | 0 | 0xfa |  |  | Unmount OK? / YES | 0x200dada8 |
| 0x05c | 0x08 | 100 | 0x22 |  |  | Cannot open the folder. | 0x200de6a4, 0x200dec64 |
| 0x05d | 0x08 | 100 | 0x23 |  |  | Exit Play Files screen first. |  |
| 0x05e | 0x08 | 100 | 0x24 |  |  | Exit Save Setting screen first. |  |
| 0x05f | 0x08 | 100 | 0x25 |  |  | Exit Load Setting screen first. |  |
| 0x060 | 0x08 | 100 | 0x26 |  |  | Cannot playback this file. | 0x200e2124 |
| 0x061 | 0x08 | 100 | 0x27 |  |  | Cannot delete during playback. | 0x200b5110 |
| 0x062 | 0x21 | 0 | 0xbe |  |  | SD Card is full. / Recorder function was |  |
| 0x063 | 0x21 | 0 | 0xbe |  |  | SD Card is full. / Recorder function was |  |
| 0x064 | 0x21 | 0 | 0xbf |  |  | SD Card was removed. / CLOSE |  |
| 0x065 | 0x21 | 0 | 0xc0 |  |  | USB Flash Drive was removed. / CLOSE |  |
| 0x066 | 0x21 | 0 | 0xc1 |  |  | SD Card error. / QSO recording has stopped. |  |
| 0x067 | 0x21 | 0 | 0xc2 |  |  | SD Card error. / Voice TX recording has |  |
| 0x068 | 0x08 | 100 | 0x2c |  |  | Too many files exist in this / folder. | 0x200dc540, 0x200e1104 |
| 0x069 | 0x21 | 0 | 0x9c |  |  | Too many folders in the voice / folder. |  |
| 0x06a | 0x21 | 0 | 0x9d |  |  | Too many files exist in this / folder. |  |
| 0x06b | 0x08 | 100 | 0x16 |  |  | SD Card is locked. | 0x2007aa78, 0x2007ada4, 0x200b5110, 0x200b54e0, 0x200b5a80,  |
| 0x06c | 0x08 | 100 | 0x19 |  |  | USB Flash Drive is locked. |  |
| 0x06d | 0x08 | 100 | 0x1a |  |  | Cannot save file in read-only / folder. |  |
| 0x06e | 0x21 | 0 | 0xc3 |  |  | SD Card is locked. / Recorder function was |  |
| 0x06f | 0x21 | 0 | 0xc3 |  |  | SD Card is locked. / Recorder function was |  |
| 0x070 | 0x21 | 0 | 0xc4 |  |  | Cannot record in read-only / folder. |  |
| 0x071 | 0x21 | 0 | 0xc5 |  |  | Cannot record in read-only / folder. | 0x20037a78 |
| 0x072 | 0x21 | 0 | 0xc6 |  |  | SD Card error. / RTTY Decode logging has |  |
| 0x073 | 0x21 | 0 | 0xc7 |  |  | SD Card is full. / RTTY Decode Log has paused. |  |
| 0x074 | 0x21 | 0 | 0xc8 |  |  | SD Card is locked. / RTTY Decode Log has paused. |  |
| 0x075 | 0x21 | 0 | 0xc9 |  |  | Cannot make log file in / read-only folder. |  |
| 0x076 | 0x21 | 0 | 0xca |  |  | SD Card error. / PSK Decode logging has |  |
| 0x077 | 0x21 | 0 | 0xcb |  |  | SD Card is full. / PSK Decode Log has paused. |  |
| 0x078 | 0x21 | 0 | 0xcc |  |  | SD Card is locked. / PSK Decode Log has paused. |  |
| 0x079 | 0x21 | 0 | 0xcd |  |  | Cannot make log file in / read-only folder. |  |
| 0x07a | 0x21 | 0 | 0xce |  |  | SD Card error. / QSO logging has failed. |  |
| 0x07b | 0x21 | 0 | 0xcf |  |  | SD Card is full. / QSO Log has paused. |  |
| 0x07c | 0x21 | 0 | 0xd0 |  |  | SD Card is locked. / QSO Log has paused. |  |
| 0x07d | 0x21 | 0 | 0xd1 |  |  | SD Card error. / RX History logging has failed. |  |
| 0x07e | 0x21 | 0 | 0xd2 |  |  | SD Card is full. / RX History Log has paused. |  |
| 0x07f | 0x21 | 0 | 0xd3 |  |  | SD Card is locked. / RX History Log has paused. |  |
| 0x080 | 0x21 | 0 | 0xd4 |  |  | SD Card error. / TX picture setting has been | 0x200aa978 |
| 0x081 | 0x21 | 0 | 0xd5 |  |  | SD Card error. / Cannot save TX Picture |  |
| 0x082 | 0x21 | 0 | 0xd6 |  |  | SD Card is full. / Cannot save TX Picture |  |
| 0x083 | 0x21 | 0 | 0xd7 |  |  | SD Card is locked. / Cannot save TX Picture |  |
| 0x084 | 0x21 | 0 | 0xd8 |  |  | Cannot save TX Picture / History in read-only folder. |  |
| 0x085 | 0x21 | 0 | 0xd9 |  |  | SD Card error. / Cannot save RX Picture |  |
| 0x086 | 0x21 | 0 | 0xda |  |  | SD Card is full. / Cannot save RX Picture |  |
| 0x087 | 0x21 | 0 | 0xdb |  |  | SD Card is locked. / Cannot save RX Picture |  |
| 0x088 | 0x21 | 0 | 0xdc |  |  | Cannot save RX Picture / History in read-only folder. |  |
| 0x089 | 0x21 | 0 | 0xdd |  |  | An error has occurred. / CLOSE | 0x200aa0ec |
| 0x08a | 0x09 | 100 | 0x9a |  |  | Canceled. | 0x200aa0ec |
| 0x08b | 0x12 | 0 | 0xab |  |  | Clear the memory contents and / name? |  |
| 0x08c | 0x08 | 100 | 0x28 |  |  | Cannot delete while logging. | 0x200b5110, 0x200b54e0 |
| 0x08d | 0x08 | 100 | 0x29 |  |  | Now recording QSO. | 0x200765e4, 0x2007aa78, 0x200e1f9c |
| 0x08e | 0x08 | 100 | 0x2a |  |  | RTTY Decode Log is active. |  |
| 0x08f | 0x08 | 100 | 0x2b |  |  | PSK Decode Log is active. | 0x200e0c14 |
| 0x090 | 0x08 | 100 | 0x42 | 0x2003d510 |  | SCREEN CAPTURE Completed. | 0x200dd7ec |
| 0x091 | 0x08 | 100 | 0x43 | 0x2003d554 |  | Saving picture Completed. | 0x200ab198 |
| 0x092 | 0x08 | 100 | 0x44 | 0x2003d57c |  | Transferring picture has completed. | 0x200ac2cc |
| 0x093 | 0x08 | 100 | 0x45 |  |  | Illegal Data. |  |
| 0x094 | 0x21 | 0 | 0x9e |  |  | Illegal Data. / CLOSE | 0x200ddc0c, 0x200e0258 |
| 0x095 | 0x08 | 200 | 0x46 |  |  | This instant viewer displays only the  / oldest 5 pages. | 0x2008b8fc |
| 0x096 | 0x08 | 100 | 0x47 |  |  | Too many files exist in the Log folder. / Only 1000 files can be displ | 0x200db790 |
| 0x097 | 0x08 | 100 | 0x49 |  |  | Cannot turn OFF all sentences. | 0x2008cf8c |
| 0x098 | 0x08 | 100 | 0x4a |  |  | Only four sentences can be / set. | 0x2008cf8c |
| 0x099 | 0x00 | 200 | 0x4b |  |  | Cannot capture because of / no data or invalid data. | 0x2008c3c8 |
| 0x09a | 0x00 | 200 | 0x4c |  |  | Only lat/lon was captured / because of invalid altitude. | 0x2008c3c8 |
| 0x09b | 0x12 | 0 | 0xfb |  |  | Overwrite the Manual Position? / YES |  |
| 0x09c | 0x12 | 0 | 0xfc |  |  | Overwrite the Position? / YES |  |
| 0x09d | 0x00 | 0 | 0x8c | 0x2003d52c |  | Updating MAIN CPU firmware. | 0x200ddc0c |
| 0x09e | 0x00 | 0 | 0x8d | 0x2003d52c |  | Updating SUB CPU firmware. | 0x200ddc0c |
| 0x09f | 0x00 | 0 | 0x8e | 0x2003d52c |  | Updating FRONT CPU firmware. | 0x200ddc0c |
| 0x0a0 | 0x00 | 0 | 0x8f | 0x2003d52c |  | Updating DV DSP/FPGA firmware. | 0x200ddc0c |
| 0x0a1 | 0x00 | 0 | 0x90 |  |  | Firmware updating has completed. / The IC-9700 will automatically | 0x200ddc0c |
| 0x0a2 | 0x00 | 0 | 0x91 |  |  | File read error. / Firmware updating has |  |
| 0x0a3 | 0x00 | 0 | 0x92 |  |  | SD Card error. / Firmware updating has |  |
| 0x0a4 | 0x00 | 0 | 0x93 |  |  | USB Flash Drive error. / Firmware updating has |  |
| 0x0a5 | 0x00 | 0 | 0x94 |  |  | Failed to update SUB CPU / firmware. Firmware updating |  |
| 0x0a6 | 0x00 | 0 | 0x95 |  |  | Failed to update FRONT CPU / firmware. Firmware updating |  |
| 0x0a7 | 0x00 | 0 | 0x96 |  |  | Failed to update DV DSP/ / FPGA firmware. Firmware |  |
| 0x0a8 | 0x08 | 200 | 0x97 |  |  | Cannot delete the history that is set / to RE TX (retransmit). | 0x200b5110, 0x200b54e0 |
| 0x0a9 | 0x08 | 200 | 0x98 |  |  | Cannot set to a larger size than / the original image. |  |
| 0x0aa | 0x08 | 100 | 0x99 |  |  | Transmitting picture. | 0x200a8b20 |
| 0x0ab | 0x21 | 0 | 0x9f |  |  | SUB CPU is not working / correctly. |  |
| 0x0ac | 0x21 | 0 | 0xa0 |  |  | SUB CPU firmware is wrong / version. Retry updating the |  |
| 0x0ad | 0x21 | 0 | 0xa1 |  |  | FPGA firmware is wrong / version. Retry updating the |  |
| 0x0ae | 0x21 | 0 | 0xa2 |  |  | FPGA is not working correctly. / CLOSE |  |
| 0x0af | 0x21 | 0 | 0xa3 |  |  | DV DSP firmware is wrong / version. Retry updating the |  |
| 0x0b0 | 0x21 | 0 | 0xa4 |  |  | DV DSP is not working / correctly. |  |
| 0x0b1 | 0x21 | 0 | 0xa5 |  |  | Because a short circuit at the / antenna terminal was |  |
| 0x0b2 | 0x21 | 0 | 0xa6 |  |  | The "." (period) cannot be / used as the 1st character of | 0x20046484 |
| 0x0b3 | 0x21 | 0 | 0xa7 |  |  | The password must have at / least 8 characters. | 0x20046740 |
| 0x0b4 | 0x12 | 0 | 0xa8 |  |  | Set CQ OK? / YES | 0x20047500 |
| 0x0b5 | 0x12 | 0 | 0xac |  |  | SELECT (★1) All Clear? / YES |  |
| 0x0b6 | 0x12 | 0 | 0xad |  |  | SELECT (★2) All Clear? / YES |  |
| 0x0b7 | 0x12 | 0 | 0xae |  |  | SELECT (★3) All Clear? / YES |  |
| 0x0b8 | 0x12 | 0 | 0xaf |  |  | SELECT (★1, 2, 3) All Clear? / YES |  |
| 0x0b9 | 0x12 | 0 | 0xfd |  |  | Reset All Edges? / YES |  |
| 0x0ba | 0x12 | 0 | 0xfe |  |  | Delete all memo pads? / YES |  |
| 0x0bb | 0x12 | 0 | 0x103 |  |  | Go to the Clone Mode? / YES |  |
| 0x0bc | 0x12 | 0 | 0x104 |  |  | All Reset? / Carefully read the next |  |
| 0x0bd | 0x12 | 0 | 0x105 |  |  | Clears all settings and / memories. |  |
| 0x0be | 0x12 | 0 | 0x106 |  |  | Partial Reset? / YES |  |
| 0x0bf | 0x21 | 0 | 0xb1 | 0x2003d5a4 |  | NTP Time Sync. / Please wait. |  |
| 0x0c0 | 0x21 | 0 | 0xb4 |  |  | Time Sync completed. / OK | 0x2008e1f0 |
| 0x0c1 | 0x21 | 0 | 0xb5 |  |  | Time Sync failed. / OK | 0x2008e0a8, 0x2008e1f0 |
| 0x0c2 | 0x08 | 100 | 0x4d |  |  | The Access Point Mode is running. | 0x200d7d10 |
| 0x0c3 | 0x08 | 100 | 0x4e |  |  | The Terminal Mode is running. | 0x200d7d10 |
| 0x0c4 | 0x12 | 0 | 0x110 |  |  | Reset the Gateway Repeater? / YES |  |
| 0x0c5 | 0x08 | 100 | 0x4f |  |  | Allowed Call sign is incorrect. | 0x2008f910 |
| 0x0c6 | 0x08 | 100 | 0x50 |  |  | Terminal/AP Call sign is  / incorrect. | 0x20046d1c, 0x2008f910 |
| 0x0c7 | 0x21 | 0 | 0x111 |  |  | Gateway Repeater (Sever IP/ / Domain) cannot be found. |  |
| 0x0c8 | 0x21 | 0 | 0x112 |  |  | A Network error occurred. / CLOSE |  |
| 0x0c9 | 0x21 | 0 | 0x113 |  |  | Failed to connect to the network. / CLOSE |  |
| 0x0ca | 0x08 | 200 | 0x51 |  |  | Now, acquiring the connection / destination information. | 0x20077b7c |
| 0x0cb | 0x61 | 0 | 0x117 |  |  | The set time of the Repeater / Monitor Timer has elapsed. |  |
| 0x0cc | 0x21 | 0 | 0x118 |  |  | Failed to connect to the repeater. / CLOSE |  |
| 0x0cd | 0x21 | 0 | 0x119 |  |  | Disconnected by the repeater. / CLOSE |  |
| 0x0ce | 0x08 | 200 | 0x52 |  |  | "My Call Sign" is not set.  / Please set it. | 0x20077b7c |
| 0x0cf | 0x08 | 200 | 0x53 |  |  | Your "My Call Sign" is not / registered on the trust server. |  |
| 0x0d0 | 0x08 | 200 | 0x54 |  |  | Connect the IC-9700 to the Network. | 0x20077b7c |
| 0x0d1 | 0x08 | 200 | 0x55 |  |  | Now, connecting to the network. |  |
| 0x0d2 | 0x21 | 0 | 0x11a |  |  | Disconnected by the repeater due / to the connection timeout. |  |
| 0x0d3 | 0x08 | 200 | 0x56 |  |  | The maximum number of / connections to the repeater has |  |
| 0x0d4 | 0x22 | 0 | 0x11b |  |  | Some data cannot be loaded. / Are you sure you want to select it? | 0x200e0258 |
| 0x0d5 | 0x08 | 200 | 0x57 |  |  | The file of the Connecting IP Address / List does not exist on the SD  | 0x20077b7c |
| 0x0d6 | 0x08 | 200 | 0x58 |  |  | Now, loading the file of the / Connecting IP Address List... | 0x20077b7c |
| 0x0d7 | 0x08 | 200 | 0x59 |  |  | The file of the Connecting IP Address / List is corrupt. | 0x20077b7c |
| 0x0d8 | 0x08 | 200 | 0x5a |  |  | The Connecting IP Address List item / is set to "Not Use." | 0x20077b7c |
| 0x0d9 | 0x12 | 0 | 0x11c |  |  | Will transmitting remaining / blocks. | 0x200a925c |
| 0x0da | 0x12 | 0 | 0x11d |  |  | Stop transmitting remaining / blocks? | 0x200a8b20 |
| 0x0db | 0x32 | 0 | 0x11e |  |  | There is unsupported or / invalid TX Picture History. |  |
| 0x0dc | 0x32 | 0 | 0x11f |  |  | There is unsupported or / invalid RX Picture History.  |  |
| 0x0dd | 0x00 | 0 | 0x126 | 0x2003d5e4 |  | FORMATTING / Please wait... | 0x200df614 |
| 0x0de | 0x00 | 0 | 0x127 | 0x2003d744 |  | LOADING / Please wait... | 0x200dd4c8 |
| 0x0df | 0x00 | 0 | 0x128 | 0x2003d5e4 |  | SAVING / Please wait... | 0x200dc06c |
| 0x0e0 | 0x00 | 0 | 0x129 | 0x2003d6a8 |  | SAVING / Please wait... | 0x200dc540 |
| 0x0e1 | 0x00 | 0 | 0x12a | 0x2003d5e4 |  | Checking the file. / Please wait... | 0x200daccc, 0x200dd4c8 |
| 0x0e2 | 0x00 | 0 | 0x12b | 0x2003d540 |  | Capturing. | 0x20112254 |
| 0x0e3 | 0x00 | 0 | 0x12c | 0x2003d568 |  | Saving picture. | 0x200a74dc, 0x200a96f0, 0x200ab198 |
| 0x0e4 | 0x00 | 0 | 0x12d | 0x2003d590 |  | Transferring the picture. | 0x200a7538, 0x200ac2cc |
| 0x0e5 | 0x00 | 0 | 0x12e | 0x2003d5e4 |  | FILE LOADING / Please wait... | 0x200dd9ec, 0x200ddaf8 |
| 0x0e6 | 0x12 | 0 | 0xb6 |  |  | Input Reference signal (10 MHz). / Start syncing now? | 0x2007a490 |
| 0x0e7 | 0x21 | 0 | 0xb7 | 0x2003d5c4 |  | Synchronizing. / Please wait. | 0x200c4da0 |
| 0x0e8 | 0x00 | 100 | 0x48 |  |  | Synchronized. | 0x200c4f38 |
| 0x0e9 | 0x21 | 0 | 0xba |  |  | Synchronization failed. / CLOSE | 0x200c4ea4 |
| 0x0ea | 0x12 | 0 | 0xbb |  |  | Do you want to cancel the external / synchronization? | 0x2007a490 |
| 0x0eb | 0x22 | 0 | 0xbc |  |  | Synchronization failed. / Check the input of the  | 0x200c4ea4 |
| 0x0ec | 0x12 | 0 | 0x10f |  |  | Exit Repeater Mode? / YES | 0x20072594 |
| 0x0ed | 0x00 | 0 | 0x5d |  |  | Data error. / Restart the IC-9700. |  |
| 0x0ee | 0x12 | 0 | 0x10d |  |  | Import file? / YES |  |
| 0x0ef | 0x12 | 0 | 0xe2 |  |  | Import file, keeping the SKIP settings / in the Repeater List? |  |
| 0x0f0 | 0x12 | 0 | 0xe3 |  |  | Import file, keeping the Repeater / order and SKIP settings in the |  |
| 0x0f1 | 0x00 | 0 | 0x12f | 0x2003d764 |  | IMPORTING / Please wait... |  |
| 0x0f2 | 0x12 | 0 | 0x10e |  |  | Export file? / YES |  |
| 0x0f3 | 0x08 | 100 | 0x5b |  |  | There is no data to be exported. |  |
| 0x0f4 | 0x00 | 0 | 0x130 | 0x2003d7a4 |  | EXPORTING / Please wait... |  |
| 0x0f5 | 0x00 | 0 | 0x5c |  |  | COMPLETED! / Restart the IC-9700. |  |
| 0x0f6 | 0x00 | 0 | 0x5e |  |  |  |  |
| 0x0f7 | 0x00 | 0 | 0x5f |  |  | Data error. / (Your Call Signs will be deleted.) |  |
| 0x0f8 | 0x00 | 0 | 0x60 |  |  | COMPLETED! / Restart the IC-9700. |  |
| 0x0f9 | 0x00 | 0 | 0x61 |  |  |  |  |
| 0x0fa | 0x00 | 0 | 0x62 |  |  | (Memory channel contents will be / deleted.) |  |
| 0x0fb | 0x00 | 0 | 0x63 |  |  | (Memory channel contents in / imported group will be deleted.) |  |
| 0x0fc | 0x00 | 0 | 0x64 |  |  | (P-Scan Edge will be deleted.) |  |
| 0x0fd | 0x00 | 0 | 0x65 |  |  | COMPLETED! / Restart the IC-9700. |  |
| 0x0fe | 0x00 | 0 | 0x66 |  |  | COMPLETED! / Restart the IC-9700. |  |
| 0x0ff | 0x00 | 0 | 0x67 |  |  | COMPLETED! / Restart the IC-9700. |  |
| 0x100 | 0x00 | 0 | 0x68 |  |  | COMPLETED! / Restart the IC-9700. |  |
| 0x101 | 0x00 | 0 | 0x69 |  |  | COMPLETED! / Restart the IC-9700. |  |
| 0x102 | 0x00 | 0 | 0x6a |  |  | COMPLETED! / Restart the IC-9700. |  |
| 0x103 | 0x00 | 0 | 0x6b |  |  | COMPLETED! / Restart the IC-9700. |  |
| 0x104 | 0x00 | 0 | 0x6c |  |  | COMPLETED! / Restart the IC-9700. |  |
| 0x105 | 0x00 | 0 | 0x6d |  |  | COMPLETED! / Restart the IC-9700. |  |
| 0x106 | 0x00 | 0 | 0x6e |  |  | COMPLETED! / Restart the IC-9700. |  |
| 0x107 | 0x00 | 0 | 0x6f |  |  | COMPLETED! / Restart the IC-9700. |  |
| 0x108 | 0x00 | 0 | 0x70 |  |  | COMPLETED! / Restart the IC-9700. |  |
| 0x109 | 0x00 | 0 | 0x71 |  |  | COMPLETED! / Restart the IC-9700. |  |
| 0x10a | 0x00 | 0 | 0x72 |  |  | COMPLETED! / Restart the IC-9700. |  |
| 0x10b | 0x00 | 0 | 0x73 |  |  | COMPLETED! / Restart the IC-9700. |  |
| 0x10c | 0x00 | 0 | 0x74 |  |  | COMPLETED! / Restart the IC-9700. |  |
| 0x10d | 0x00 | 0 | 0x75 |  |  | COMPLETED! / Restart the IC-9700. |  |
| 0x10e | 0x00 | 0 | 0x76 |  |  | COMPLETED! / Restart the IC-9700. |  |
| 0x10f | 0x00 | 0 | 0x77 |  |  | COMPLETED! / Restart the IC-9700. |  |
| 0x110 | 0x12 | 0 | 0x122 |  |  | Load the preset memory? / YES |  |
| 0x111 | 0x12 | 0 | 0x123 |  |  | Unload the preset memory? / YES | 0x2007a780 |
| 0x112 | 0x12 | 0 | 0x124 |  |  | Reset to the default settings? / YES |  |
| 0x113 | 0x11 | 0 | 0x125 |  |  | The USB SEND/Keying settings were / corrected. | 0x200ae7f0, 0x200af26c |
| 0x114 | 0x08 | 200 | 0x9b |  |  | This preset memory is in use and / cannot be edited. Please unload it. |  |
| 0x115 | 0x00 | 200 | 0x131 | 0x2003d898 | 0x2003d7e4 |  |  |
| 0x116 | 0x08 | 200 | 0x131 | 0x2003d898 | 0x2003d864 |  | 0x200d59e4 |

## 16. Messages (0x203148a4)

Icon type, number of English and Japanese lines, first English line (truncated) [C].

| Msg | Icon | Lines EN | JP | First line |
|---|---|---|---|---|
| 0x000 | 2 | 1 | 2 | Duplicate Call Sign. |
| 0x001 | 2 | 2 | 2 | Duplicate Call Sign in the |
| 0x002 | 2 | 1 | 1 | MEMORY FULL! |
| 0x003 | 2 | 1 | 1 | Please set Call Sign. |
| 0x004 | 2 | 1 | 2 | No repeater is found. |
| 0x005 | 2 | 2 | 1 | Memory is used in DR |
| 0x006 | 2 | 1 | 1 | Set a frequency. |
| 0x007 | 2 | 2 | 1 | GPS is invalid, position data |
| 0x008 | 2 | 1 | 1 | No repeater found. |
| 0x009 | 2 | 2 | 2 | GPS is invalid. |
| 0x00a | 2 | 1 | 1 | No SD Card is found. |
| 0x00b | 0 | 2 | 2 | Mounting SD Card. |
| 0x00c | 2 | 2 | 2 | The SD Card is not formatted |
| 0x00d | 0 | 1 | 1 | Unmount is completed. |
| 0x00e | 0 | 1 | 1 | Recording started. |
| 0x00f | 0 | 1 | 1 | Recording stopped. |
| 0x010 | 0 | 1 | 1 | Illegal file name. |
| 0x011 | 2 | 1 | 2 | No USB Flash Drive is found. |
| 0x012 | 0 | 2 | 2 | Mounting USB Flash Drive. |
| 0x013 | 2 | 2 | 2 | The USB Flash Drive is not |
| 0x014 | 2 | 1 | 1 | SD Card error. |
| 0x015 | 2 | 1 | 1 | SD Card is full. |
| 0x016 | 2 | 1 | 2 | SD Card is locked. |
| 0x017 | 2 | 1 | 1 | USB Flash Drive error. |
| 0x018 | 2 | 1 | 2 | USB Flash Drive is full. |
| 0x019 | 2 | 1 | 2 | USB Flash Drive is locked. |
| 0x01a | 2 | 2 | 2 | Cannot save file in read-only |
| 0x01b | 0 | 2 | 2 | COMPLETED! |
| 0x01c | 0 | 3 | 3 | COMPLETED! |
| 0x01d | 2 | 3 | 3 | Data error. |
| 0x01e | 2 | 2 | 2 | Data error. |
| 0x01f | 0 | 1 | 1 | COMPLETED! |
| 0x020 | 0 | 3 | 3 | Converting the setting data takes up |
| 0x021 | 0 | 1 | 1 | COMPLETED! |
| 0x022 | 2 | 1 | 1 | Cannot open the folder. |
| 0x023 | 0 | 1 | 1 | Exit Play Files screen first. |
| 0x024 | 0 | 1 | 1 | Exit Save Setting screen first. |
| 0x025 | 0 | 1 | 1 | Exit Load Setting screen first. |
| 0x026 | 2 | 1 | 1 | Cannot playback this file. |
| 0x027 | 0 | 1 | 1 | Cannot delete during playback. |
| 0x028 | 0 | 1 | 1 | Cannot delete while logging. |
| 0x029 | 0 | 1 | 1 | Now recording QSO. |
| 0x02a | 0 | 1 | 1 | RTTY Decode Log is active. |
| 0x02b | 0 | 1 | 1 | PSK Decode Log is active. |
| 0x02c | 2 | 2 | 1 | Too many files exist in this |
| 0x02d | 0 | 2 | 2 | The frequency will be skipped. |
| 0x02e | 0 | 2 | 2 | The frequency will be skipped. |
| 0x02f | 0 | 2 | 2 | The frequency will be skipped. |
| 0x030 | 0 | 2 | 2 | The frequency will be skipped. |
| 0x031 | 0 | 2 | 2 | The frequency will be skipped. |
| 0x032 | 0 | 3 | 3 | The frequency will be skipped. |
| 0x033 | 0 | 3 | 3 | The frequency will be skipped. |
| 0x034 | 0 | 3 | 3 | The frequency will be skipped. |
| 0x035 | 0 | 3 | 3 | The frequency will be skipped. |
| 0x036 | 0 | 3 | 3 | The frequency will be skipped. |
| 0x037 | 0 | 2 | 2 | The memory will be skipped. |
| 0x038 | 0 | 2 | 2 | The memory will be skipped. |
| 0x039 | 0 | 2 | 2 | The memory will be skipped. |
| 0x03a | 0 | 2 | 2 | The memory will be skipped. |
| 0x03b | 0 | 2 | 2 | The memory will be skipped. |
| 0x03c | 0 | 3 | 3 | The memory will be skipped. |
| 0x03d | 0 | 3 | 3 | The memory will be skipped. |
| 0x03e | 0 | 3 | 3 | The memory will be skipped. |
| 0x03f | 0 | 3 | 3 | The memory will be skipped. |
| 0x040 | 0 | 3 | 3 | The memory will be skipped. |
| 0x041 | 0 | 2 | 1 | All Temporary Skip channels are |
| 0x042 | 0 | 1 | 1 | SCREEN CAPTURE Completed. |
| 0x043 | 0 | 1 | 1 | Saving picture Completed. |
| 0x044 | 0 | 1 | 1 | Transferring picture has completed. |
| 0x045 | 2 | 1 | 1 | Illegal Data. |
| 0x046 | 0 | 4 | 3 | This instant viewer displays only the  |
| 0x047 | 0 | 2 | 2 | Too many files exist in the Log folder. |
| 0x048 | 0 | 1 | 1 | Synchronized. |
| 0x049 | 2 | 1 | 2 | Cannot turn OFF all sentences. |
| 0x04a | 2 | 2 | 2 | Only four sentences can be |
| 0x04b | 2 | 2 | 2 | Cannot capture because of |
| 0x04c | 2 | 2 | 2 | Only lat/lon was captured |
| 0x04d | 0 | 1 | 1 | The Access Point Mode is running. |
| 0x04e | 0 | 1 | 1 | The Terminal Mode is running. |
| 0x04f | 2 | 1 | 2 | Allowed Call sign is incorrect. |
| 0x050 | 2 | 2 | 2 | Terminal/AP Call sign is  |
| 0x051 | 0 | 4 | 2 | Now, acquiring the connection |
| 0x052 | 0 | 2 | 2 | "My Call Sign" is not set.  |
| 0x053 | 0 | 2 | 2 | Your "My Call Sign" is not |
| 0x054 | 0 | 1 | 1 | Connect the IC-9700 to the Network. |
| 0x055 | 0 | 1 | 1 | Now, connecting to the network. |
| 0x056 | 0 | 4 | 2 | The maximum number of |
| 0x057 | 0 | 3 | 3 | The file of the Connecting IP Address |
| 0x058 | 0 | 2 | 1 | Now, loading the file of the |
| 0x059 | 0 | 3 | 3 | The file of the Connecting IP Address |
| 0x05a | 0 | 3 | 3 | The Connecting IP Address List item |
| 0x05b | 0 | 1 | 1 | There is no data to be exported. |
| 0x05c | 0 | 2 | 2 | COMPLETED! |
| 0x05d | 0 | 2 | 2 | Data error. |
| 0x05e | 0 | 0 | 3 |  |
| 0x05f | 0 | 2 | 2 | Data error. |
| 0x060 | 0 | 3 | 3 | COMPLETED! |
| 0x061 | 0 | 0 | 3 |  |
| 0x062 | 0 | 2 | 1 | (Memory channel contents will be |
| 0x063 | 0 | 2 | 2 | (Memory channel contents in |
| 0x064 | 0 | 1 | 1 | (P-Scan Edge will be deleted.) |
| 0x065 | 0 | 3 | 3 | COMPLETED! |
| 0x066 | 0 | 3 | 4 | COMPLETED! |
| 0x067 | 0 | 3 | 3 | COMPLETED! |
| 0x068 | 0 | 3 | 3 | COMPLETED! |
| 0x069 | 0 | 4 | 4 | COMPLETED! |
| 0x06a | 0 | 4 | 4 | COMPLETED! |
| 0x06b | 0 | 5 | 5 | COMPLETED! |
| 0x06c | 0 | 5 | 4 | COMPLETED! |
| 0x06d | 0 | 5 | 5 | COMPLETED! |
| 0x06e | 0 | 5 | 5 | COMPLETED! |
| 0x06f | 0 | 5 | 5 | COMPLETED! |
| 0x070 | 0 | 4 | 4 | COMPLETED! |
| 0x071 | 0 | 5 | 5 | COMPLETED! |
| 0x072 | 0 | 5 | 5 | COMPLETED! |
| 0x073 | 0 | 5 | 5 | COMPLETED! |
| 0x074 | 0 | 4 | 4 | COMPLETED! |
| 0x075 | 0 | 5 | 5 | COMPLETED! |
| 0x076 | 0 | 5 | 5 | COMPLETED! |
| 0x077 | 0 | 5 | 5 | COMPLETED! |
| 0x078 | 0 | 4 | 4 | COMPLETED! |
| 0x079 | 0 | 5 | 5 | COMPLETED! |
| 0x07a | 0 | 5 | 5 | COMPLETED! |
| 0x07b | 0 | 5 | 5 | COMPLETED! |
| 0x07c | 0 | 0 | 4 |  |
| 0x07d | 0 | 6 | 5 | COMPLETED! |
| 0x07e | 0 | 6 | 5 | COMPLETED! |
| 0x07f | 0 | 5 | 5 | COMPLETED! |
| 0x080 | 0 | 4 | 4 | COMPLETED! |
| 0x081 | 0 | 5 | 5 | COMPLETED! |
| 0x082 | 0 | 5 | 5 | COMPLETED! |
| 0x083 | 0 | 5 | 5 | COMPLETED! |
| 0x084 | 0 | 4 | 4 | COMPLETED! |
| 0x085 | 0 | 5 | 5 | COMPLETED! |
| 0x086 | 0 | 5 | 5 | COMPLETED! |
| 0x087 | 0 | 5 | 5 | COMPLETED! |
| 0x088 | 0 | 4 | 4 | COMPLETED! |
| 0x089 | 0 | 5 | 5 | COMPLETED! |
| 0x08a | 0 | 5 | 5 | COMPLETED! |
| 0x08b | 0 | 5 | 5 | COMPLETED! |
| 0x08c | 0 | 1 | 2 | Updating MAIN CPU firmware. |
| 0x08d | 0 | 1 | 2 | Updating SUB CPU firmware. |
| 0x08e | 0 | 1 | 2 | Updating FRONT CPU firmware. |
| 0x08f | 0 | 1 | 2 | Updating DV DSP/FPGA firmware. |
| 0x090 | 0 | 3 | 2 | Firmware updating has completed. |
| 0x091 | 2 | 5 | 5 | File read error. |
| 0x092 | 2 | 5 | 5 | SD Card error. |
| 0x093 | 2 | 5 | 5 | USB Flash Drive error. |
| 0x094 | 2 | 6 | 5 | Failed to update SUB CPU |
| 0x095 | 2 | 6 | 5 | Failed to update FRONT CPU |
| 0x096 | 2 | 6 | 6 | Failed to update DV DSP/ |
| 0x097 | 0 | 2 | 1 | Cannot delete the history that is set |
| 0x098 | 0 | 2 | 2 | Cannot set to a larger size than |
| 0x099 | 0 | 1 | 1 | Transmitting picture. |
| 0x09a | 0 | 1 | 1 | Canceled. |
| 0x09b | 0 | 2 | 3 | This preset memory is in use and |
| 0x09c | 2 | 5 | 3 | Too many folders in the voice |
| 0x09d | 2 | 5 | 3 | Too many files exist in this |
| 0x09e | 2 | 2 | 2 | Illegal Data. |
| 0x09f | 2 | 3 | 3 | SUB CPU is not working |
| 0x0a0 | 2 | 4 | 4 | SUB CPU firmware is wrong |
| 0x0a1 | 2 | 4 | 4 | FPGA firmware is wrong |
| 0x0a2 | 2 | 2 | 2 | FPGA is not working correctly. |
| 0x0a3 | 2 | 4 | 4 | DV DSP firmware is wrong |
| 0x0a4 | 2 | 3 | 3 | DV DSP is not working |
| 0x0a5 | 2 | 5 | 4 | Because a short circuit at the |
| 0x0a6 | 2 | 4 | 3 | The "." (period) cannot be |
| 0x0a7 | 2 | 5 | 5 | The password must have at |
| 0x0a8 | 0 | 3 | 3 | Set CQ OK? |
| 0x0a9 | 0 | 3 | 3 | Clear? |
| 0x0aa | 0 | 3 | 3 | Clear the recorded voice and name? |
| 0x0ab | 0 | 4 | 3 | Clear the memory contents and |
| 0x0ac | 1 | 3 | 4 | SELECT (★1) All Clear? |
| 0x0ad | 1 | 3 | 4 | SELECT (★2) All Clear? |
| 0x0ae | 1 | 3 | 4 | SELECT (★3) All Clear? |
| 0x0af | 1 | 3 | 4 | SELECT (★1, 2, 3) All Clear? |
| 0x0b0 | 0 | 3 | 3 | Cancel edit? |
| 0x0b1 | 0 | 3 | 3 | NTP Time Sync. |
| 0x0b2 | 0 | 3 | 3 | NTP Time Sync. |
| 0x0b3 | 0 | 3 | 3 | NTP Time Sync. |
| 0x0b4 | 0 | 2 | 2 | Time Sync completed. |
| 0x0b5 | 0 | 2 | 2 | Time Sync failed. |
| 0x0b6 | 0 | 4 | 4 | Input Reference signal (10 MHz). |
| 0x0b7 | 0 | 3 | 3 | Synchronizing. |
| 0x0b8 | 0 | 3 | 3 | Synchronizing. |
| 0x0b9 | 0 | 3 | 3 | Synchronizing. |
| 0x0ba | 0 | 2 | 2 | Synchronization failed. |
| 0x0bb | 0 | 4 | 3 | Do you want to cancel the external |
| 0x0bc | 1 | 5 | 5 | Synchronization failed. |
| 0x0bd | 0 | 3 | 4 | Stop recording? |
| 0x0be | 2 | 4 | 3 | SD Card is full. |
| 0x0bf | 2 | 2 | 2 | SD Card was removed. |
| 0x0c0 | 2 | 2 | 2 | USB Flash Drive was removed. |
| 0x0c1 | 2 | 3 | 3 | SD Card error. |
| 0x0c2 | 2 | 4 | 3 | SD Card error. |
| 0x0c3 | 2 | 4 | 4 | SD Card is locked. |
| 0x0c4 | 2 | 5 | 4 | Cannot record in read-only |
| 0x0c5 | 2 | 3 | 3 | Cannot record in read-only |
| 0x0c6 | 2 | 4 | 3 | SD Card error. |
| 0x0c7 | 2 | 3 | 3 | SD Card is full. |
| 0x0c8 | 2 | 3 | 4 | SD Card is locked. |
| 0x0c9 | 2 | 4 | 4 | Cannot make log file in |
| 0x0ca | 2 | 4 | 3 | SD Card error. |
| 0x0cb | 2 | 3 | 3 | SD Card is full. |
| 0x0cc | 2 | 3 | 4 | SD Card is locked. |
| 0x0cd | 2 | 4 | 4 | Cannot make log file in |
| 0x0ce | 2 | 3 | 3 | SD Card error. |
| 0x0cf | 2 | 3 | 3 | SD Card is full. |
| 0x0d0 | 2 | 3 | 4 | SD Card is locked. |
| 0x0d1 | 2 | 3 | 3 | SD Card error. |
| 0x0d2 | 2 | 3 | 3 | SD Card is full. |
| 0x0d3 | 2 | 3 | 4 | SD Card is locked. |
| 0x0d4 | 2 | 4 | 3 | SD Card error. |
| 0x0d5 | 2 | 4 | 3 | SD Card error. |
| 0x0d6 | 2 | 4 | 4 | SD Card is full. |
| 0x0d7 | 2 | 4 | 5 | SD Card is locked. |
| 0x0d8 | 2 | 3 | 5 | Cannot save TX Picture |
| 0x0d9 | 2 | 4 | 3 | SD Card error. |
| 0x0da | 2 | 4 | 4 | SD Card is full. |
| 0x0db | 2 | 4 | 5 | SD Card is locked. |
| 0x0dc | 2 | 3 | 5 | Cannot save RX Picture |
| 0x0dd | 2 | 2 | 2 | An error has occurred. |
| 0x0de | 0 | 3 | 3 | Delete file? |
| 0x0df | 1 | 3 | 3 | Delete all files? |
| 0x0e0 | 0 | 3 | 3 | Delete folder? |
| 0x0e1 | 1 | 3 | 3 | Delete all folders? |
| 0x0e2 | 0 | 4 | 4 | Import file, keeping the SKIP settings |
| 0x0e3 | 0 | 5 | 4 | Import file, keeping the Repeater |
| 0x0e4 | 0 | 5 | 4 | Keep 'SKIP' settings in the Repeater |
| 0x0e5 | 0 | 3 | 3 | Load file? |
| 0x0e6 | 1 | 5 | 4 | Load file? |
| 0x0e7 | 0 | 3 | 3 | Save file? |
| 0x0e8 | 1 | 6 | 6 | Settings will be saved in |
| 0x0e9 | 1 | 6 | 6 | Settings will be saved in |
| 0x0ea | 1 | 6 | 6 | Settings will be saved in |
| 0x0eb | 1 | 6 | 6 | Settings will be saved in |
| 0x0ec | 1 | 6 | 6 | Settings will be saved in |
| 0x0ed | 1 | 6 | 6 | Settings will be saved in |
| 0x0ee | 1 | 6 | 6 | Depending on the version, |
| 0x0ef | 1 | 3 | 3 | Overwrite? |
| 0x0f0 | 1 | 3 | 4 | Overwrite read-only file? |
| 0x0f1 | 1 | 3 | 3 | Delete? |
| 0x0f2 | 1 | 3 | 3 | Delete all in group? |
| 0x0f3 | 1 | 3 | 3 | Delete all? |
| 0x0f4 | 1 | 3 | 3 | Overwrite? |
| 0x0f5 | 1 | 3 | 3 | Add write? |
| 0x0f6 | 1 | 3 | 3 | Write? |
| 0x0f7 | 1 | 3 | 4 | Overwrite read-only file? |
| 0x0f8 | 0 | 3 | 3 | Write Memory? |
| 0x0f9 | 1 | 3 | 3 | Format OK? |
| 0x0fa | 0 | 3 | 3 | Unmount OK? |
| 0x0fb | 0 | 3 | 3 | Overwrite the Manual Position? |
| 0x0fc | 0 | 3 | 3 | Overwrite the Position? |
| 0x0fd | 1 | 3 | 3 | Reset All Edges? |
| 0x0fe | 1 | 3 | 3 | Delete all memo pads? |
| 0x0ff | 1 | 6 | 6 | Changing will clear the |
| 0x100 | 1 | 4 | 4 | Clear all tuner preset |
| 0x101 | 1 | 4 | 4 | Clear ANT1 tuner preset |
| 0x102 | 1 | 4 | 4 | Clear ANT2 tuner preset |
| 0x103 | 0 | 3 | 3 | Go to the Clone Mode? |
| 0x104 | 1 | 5 | 4 | All Reset? |
| 0x105 | 1 | 5 | 5 | Clears all settings and |
| 0x106 | 1 | 3 | 3 | Partial Reset? |
| 0x107 | 0 | 4 | 4 | You can transmit on 4630 kHz for |
| 0x108 | 0 | 6 | 6 | Expands max. matching ratio for |
| 0x109 | 0 | 5 | 5 | Expands max. matching ratio for |
| 0x10a | 0 | 3 | 3 | Set Timer? |
| 0x10b | 0 | 3 | 3 | Cancel edit? |
| 0x10c | 0 | 5 | 4 | The Date and Time have not been |
| 0x10d | 0 | 3 | 3 | Import file? |
| 0x10e | 0 | 3 | 3 | Export file? |
| 0x10f | 0 | 3 | 3 | Exit Repeater Mode? |
| 0x110 | 0 | 3 | 3 | Reset the Gateway Repeater? |
| 0x111 | 0 | 3 | 2 | Gateway Repeater (Sever IP/ |
| 0x112 | 0 | 2 | 2 | A Network error occurred. |
| 0x113 | 0 | 2 | 2 | Failed to connect to the network. |
| 0x114 | 0 | 2 | 2 | The Radio is not connected. |
| 0x115 | 2 | 2 | 2 | Failed to allocate main memory. |
| 0x116 | 2 | 2 | 2 | Failed to allocate RFN memory. |
| 0x117 | 0 | 5 | 4 | The set time of the Repeater |
| 0x118 | 0 | 2 | 2 | Failed to connect to the repeater. |
| 0x119 | 0 | 2 | 2 | Disconnected by the repeater. |
| 0x11a | 0 | 3 | 3 | Disconnected by the repeater due |
| 0x11b | 0 | 4 | 4 | Some data cannot be loaded. |
| 0x11c | 0 | 4 | 3 | Will transmitting remaining |
| 0x11d | 0 | 4 | 4 | Stop transmitting remaining |
| 0x11e | 1 | 6 | 6 | There is unsupported or |
| 0x11f | 1 | 6 | 6 | There is unsupported or |
| 0x120 | 0 | 6 | 6 | The Application has requested to |
| 0x121 | 0 | 3 | 3 | IP Address: |
| 0x122 | 0 | 3 | 3 | Load the preset memory? |
| 0x123 | 0 | 3 | 4 | Unload the preset memory? |
| 0x124 | 0 | 3 | 3 | Reset to the default settings? |
| 0x125 | 0 | 3 | 3 | The USB SEND/Keying settings were |
| 0x126 | 0 | 2 | 2 | FORMATTING |
| 0x127 | 0 | 2 | 2 | LOADING |
| 0x128 | 0 | 2 | 2 | SAVING |
| 0x129 | 0 | 2 | 2 | SAVING |
| 0x12a | 0 | 2 | 2 | Checking the file. |
| 0x12b | 0 | 1 | 1 | Capturing. |
| 0x12c | 0 | 1 | 1 | Saving picture. |
| 0x12d | 0 | 1 | 1 | Transferring the picture. |
| 0x12e | 0 | 2 | 2 | FILE LOADING |
| 0x12f | 0 | 2 | 2 | IMPORTING |
| 0x130 | 0 | 2 | 2 | EXPORTING |
| 0x131 | 0 | 0 | 0 |  |

## 17. Popups and QUICK menus (0x202f2f9c)

| Popup | Record | Count | Draw fn (+4) | Item filter (+0x14) | Title / item label | Items (popup ids) |
|---|---|---|---|---|---|---|
| 0 | 0x202f2f9c | 0 | 0x0 | 0x0 |  |  |
| 1 | 0x202f2fe4 | 10 | 0x200b36ec | 0x200b39e8 | QUICK MENU | 0x80, 0x32, 0x25, 0x36, 0xac, 0xab, 0xad, 0x33, 0x34, 0x35 |
| 2 | 0x202f302c | 15 | 0x200b36ec | 0x200b39f4 | QUICK MENU | 0x80, 0x3c, 0x2a, 0x2b, 0x3a, 0x7f, 0x25, 0x36, 0xac, 0xab, 0xad, 0x33, 0x34, 0x3b, 0x35 |
| 3 | 0x202f3074 | 16 | 0x0 | 0x200b3a00 | QUICK MENU | 0x3d, 0xae, 0xaf, 0x3e, 0x90, 0x3f, 0x4b, 0xbc, 0xbd, 0x31, 0xbe, 0xbf, 0x30, 0xc1, 0xc2, 0xc3 |
| 4 | 0x202f30bc | 3 | 0x0 | 0x200b3a0c | QUICK MENU | 0x3f, 0xc0, 0x6c |
| 5 | 0x202f3104 | 2 | 0x0 | 0x200b34b8 | QUICK MENU | 0x40, 0x41 |
| 6 | 0x202f314c | 8 | 0x0 | 0x200b3a48 | QUICK MENU | 0x43, 0x44, 0x45, 0x46, 0x47, 0x48, 0x49, 0x4a |
| 7 | 0x202f3194 | 5 | 0x0 | 0x200b3a54 | QUICK MENU | 0x26, 0x52, 0x50, 0x51, 0x53 |
| 8 | 0x202f31dc | 1 | 0x0 | 0x200b3a60 | QUICK MENU | 0x54 |
| 9 | 0x202f3224 | 1 | 0x0 | 0x200b3a6c | QUICK MENU | 0x44 |
| 10 | 0x202f326c | 2 | 0x0 | 0x200b34b8 | EDIT/SET | 0x4c, 0x4d |
| 11 | 0x202f32b4 | 1 | 0x0 | 0x200b34b8 | REC/SET | 0x56 |
| 12 | 0x202f32fc | 3 | 0x0 | 0x200b3a78 | MEMORY MENU | 0x52, 0x50, 0x51 |
| 13 | 0x202f3344 | 1 | 0x0 | 0x200b34b8 | QUICK MENU | 0x58 |
| 14 | 0x202f338c | 13 | 0x200b5d40 | 0x200b5e98 | SCAN SELECT | 0x5a, 0x5b, 0x5c, 0x5e, 0x5f, 0x60, 0x61, 0x62, 0x63, 0x5d, 0x64, 0x65, 0x66 |
| 15 | 0x202f33d4 | 13 | 0x200b5d40 | 0x200b5e98 | SCAN SELECT | 0x5a, 0x5b, 0x5c, 0x5e, 0x5f, 0x60, 0x61, 0x62, 0x63, 0x5d, 0x64, 0x65, 0x66 |
| 16 | 0x202f341c | 13 | 0x200b5d40 | 0x200b5e98 | SCAN SELECT | 0x5a, 0x5b, 0x5c, 0x5e, 0x5f, 0x60, 0x61, 0x62, 0x63, 0x5d, 0x64, 0x65, 0x66 |
| 17 | 0x202f3464 | 13 | 0x200b5d40 | 0x200b5ea4 | SCAN SELECT | 0x5a, 0x5b, 0x5c, 0x5e, 0x5f, 0x60, 0x61, 0x62, 0x63, 0x5d, 0x64, 0x65, 0x66 |
| 18 | 0x202f34ac | 13 | 0x200b5d40 | 0x200b5ea4 | SCAN SELECT | 0x5a, 0x5b, 0x5c, 0x5e, 0x5f, 0x60, 0x61, 0x62, 0x63, 0x5d, 0x64, 0x65, 0x66 |
| 19 | 0x202f34f4 | 13 | 0x200b5d40 | 0x200b5ea4 | SCAN SELECT | 0x5a, 0x5b, 0x5c, 0x5e, 0x5f, 0x60, 0x61, 0x62, 0x63, 0x5d, 0x64, 0x65, 0x66 |
| 20 | 0x202f353c | 3 | 0x0 | 0x200b4894 | HOME CH SET | 0x68, 0x69, 0x6a |
| 21 | 0x202f3584 | 3 | 0x0 | 0x200b3a18 | QUICK MENU | 0x6e, 0x6f, 0x70 |
| 22 | 0x202f35cc | 9 | 0x0 | 0x200b3a24 | QUICK MENU | 0x72, 0x2d, 0x73, 0x74, 0x30, 0x75, 0x2e, 0x2f, 0x76 |
| 23 | 0x202f3614 | 0 | 0x0 | 0x200b34b8 | QUICK MENU |  |
| 24 | 0x202f365c | 0 | 0x0 | 0x200b34b8 | QUICK MENU |  |
| 25 | 0x202f36a4 | 2 | 0x0 | 0x200b3a30 | QUICK MENU | 0x44, 0x7a |
| 26 | 0x202f36ec | 1 | 0x0 | 0x200b34b8 | QUICK MENU | 0x7c |
| 27 | 0x202f3734 | 0 | 0x0 | 0x200b3a84 | QUICK MENU |  |
| 28 | 0x202f377c | 7 | 0x0 | 0x200b3a90 | QUICK MENU | 0x81, 0x82, 0x83, 0x84, 0x86, 0x85, 0x6c |
| 29 | 0x202f37c4 | 13 | 0x0 | 0x200b3a9c | QUICK MENU | 0x87, 0x88, 0x7e, 0x89, 0x8a, 0x8b, 0x8c, 0x8d, 0x8e, 0x8f, 0x92, 0x91, 0x6c |
| 30 | 0x202f380c | 0 | 0x0 | 0x200b3aa8 | QUICK MENU |  |
| 31 | 0x202f3854 | 4 | 0x0 | 0x200b3ab4 | QUICK MENU | 0x7e, 0x94, 0x95, 0x96 |
| 32 | 0x202f389c | 1 | 0x0 | 0x200b3acc | QUICK MENU | 0x98 |
| 33 | 0x202f38e4 | 16 | 0x200b3cd8 | 0x200b3dc8 | DTMF | 0xaa, 0x9a, 0x9b, 0x9c, 0x9d, 0x9e, 0x9f, 0xa0, 0xa1, 0xa2, 0xa3, 0xa4, 0xa5, 0xa6, 0xa7, 0xa8 |
| 34 | 0x202f392c | 13 | 0x0 | 0x200b3ac0 | QUICK MENU | 0xb0, 0xb1, 0xb2, 0xb3, 0xb4, 0xb5, 0xb6, 0xb7, 0xb8, 0xb9, 0xba, 0xbb, 0x6c |
| 35 | 0x202f3974 | 2 | 0x0 | 0x200b3a3c | QUICK MENU | 0xc5, 0xc6 |
| 36 | 0x202f39bc | 3 | 0x0 | 0x200b3b1c | QUICK MENU | 0xc8, 0xc9, 0xca |
| 37 | 0x202f3a04 | 5 | 0x200b3bc0 | 0x200b34b8 | METER SELECT / Meter Select |  |
| 38 | 0x202f3a4c | 3 | 0x200b3bf0 | 0x200b34b8 | SELECT / SELECT |  |
| 39 | 0x202f3a94 | 3 | 0x200b3b28 | 0x200b34b8 | SELECT ALL CLEAR / SELECT All Clear |  |
| 40 | 0x202f3adc | 7 | 0x200b3dd4 | 0x200b34b8 | TONE SET / TONE SET |  |
| 41 | 0x202f3b24 | 3 | 0x200b3e58 | 0x200b34b8 | DISPLAY FILE / Display File |  |
| 42 | 0x202f3b6c | 49 | 0x200b4458 | 0x200b4448 | GROUP SELECT / Group Select |  |
| 43 | 0x202f3bb4 | 49 | 0x200b44c8 | 0x200b44c4 | GROUP SELECT / Group Select |  |
| 44 | 0x202f3bfc | 2 | 0x200b4538 | 0x200b34b8 | GPS TX MODE |  |
| 45 | 0x202f3c44 | 1 | 0x200b3fac | 0x200b3f88 | RX>CS / RX>CS |  |
| 46 | 0x202f3c8c | 3 | 0x200b4154 | 0x200b4104 | ADD TO REPEATER LIST / Add To Repeater List |  |
| 47 | 0x202f3cd4 | 1 | 0x200b42c4 | 0x200b4274 | ADD TO YOUR MEMORY / Add To Your Memory |  |
| 48 | 0x202f3d1c | 2 | 0x200b430c | 0x200b34b8 | COMPASS DIRECTION / Compass Direction |  |
| 49 | 0x202f3d64 | 2 | 0x200b433c | 0x200b34b8 | DISPLAY SELECT (MAIN/SUB) / Display Select (MAIN/SUB) |  |
| 50 | 0x202f3dac | 0 | 0x0 | 0x200b34b8 | VFO/MEMORY |  |
| 51 | 0x202f3df4 | 0 | 0x0 | 0x200b34b8 | Temporary Skip Set |  |
| 52 | 0x202f3e3c | 0 | 0x0 | 0x200b34b8 | Temporary Skip Cancel |  |
| 53 | 0x202f3e84 | 0 | 0x0 | 0x200b34b8 | Home CH Set |  |
| 54 | 0x202f3ecc | 0 | 0x0 | 0x200b34b8 | Multi-func. Meter OFF |  |
| 55 | 0x202f3f14 | 0 | 0x0 | 0x200b34b8 |  |  |
| 56 | 0x202f3f5c | 0 | 0x0 | 0x200b34b8 | <<REC Start>> |  |
| 57 | 0x202f3fa4 | 0 | 0x0 | 0x200b34b8 | <<REC Stop>> |  |
| 58 | 0x202f3fec | 0 | 0x0 | 0x200b34b8 | Repeater Detail |  |
| 59 | 0x202f4034 | 0 | 0x0 | 0x200b34b8 | SKIP |  |
| 60 | 0x202f407c | 0 | 0x0 | 0x200b34b8 | <<Select from All Repeaters>> |  |
| 61 | 0x202f40c4 | 0 | 0x0 | 0x200b34b8 | Edit |  |
| 62 | 0x202f410c | 0 | 0x0 | 0x200b34b8 | Clear |  |
| 63 | 0x202f4154 | 0 | 0x0 | 0x200b34b8 | Default |  |
| 64 | 0x202f419c | 0 | 0x0 | 0x200b34b8 | Insert |  |
| 65 | 0x202f41e4 | 0 | 0x0 | 0x200b34b8 | Delete |  |
| 66 | 0x202f422c | 0 | 0x0 | 0x200b34b8 | Default |  |
| 67 | 0x202f4274 | 0 | 0x0 | 0x200b34b8 | Folder Information |  |
| 68 | 0x202f42bc | 0 | 0x0 | 0x200b34b8 | File Information |  |
| 69 | 0x202f4304 | 0 | 0x0 | 0x200b34b8 | Delete |  |
| 70 | 0x202f434c | 0 | 0x0 | 0x200b34b8 | Delete All Folders |  |
| 71 | 0x202f4394 | 0 | 0x0 | 0x200b34b8 | Delete All |  |
| 72 | 0x202f43dc | 0 | 0x0 | 0x200b34b8 | Delete All (MAIN only) |  |
| 73 | 0x202f4424 | 0 | 0x0 | 0x200b34b8 | Delete All (SUB only) |  |
| 74 | 0x202f446c | 0 | 0x0 | 0x200b34b8 | Delete All (SATELLITE only) |  |
| 75 | 0x202f44b4 | 0 | 0x0 | 0x200b34b8 | IP Information |  |
| 76 | 0x202f44fc | 0 | 0x0 | 0x200b34b8 | EDIT |  |
| 77 | 0x202f4544 | 0 | 0x0 | 0x200b34b8 | 001 SET |  |
| 78 | 0x202f458c | 0 | 0x0 | 0x200b34b8 | CW-KEY SET |  |
| 79 | 0x202f45d4 | 0 | 0x0 | 0x200b34b8 | Select Memory |  |
| 80 | 0x202f461c | 0 | 0x0 | 0x200b34b8 | Memory Write |  |
| 81 | 0x202f4664 | 0 | 0x0 | 0x200b34b8 | Memory Write |  |
| 82 | 0x202f46ac | 0 | 0x0 | 0x200b34b8 | Edit Name |  |
| 83 | 0x202f46f4 | 0 | 0x0 | 0x200b34b8 | Memory Clear |  |
| 84 | 0x202f473c | 0 | 0x0 | 0x200b34b8 | Edit Name |  |
| 85 | 0x202f4784 | 0 | 0x0 | 0x200b34b8 | Clear |  |
| 86 | 0x202f47cc | 0 | 0x0 | 0x200b34b8 | REC |  |
| 87 | 0x202f4814 | 0 | 0x0 | 0x200b34b8 | SET |  |
| 88 | 0x202f485c | 0 | 0x0 | 0x200b34b8 | Edit |  |
| 89 | 0x202f48a4 | 0 | 0x0 | 0x200b34b8 | Clear |  |
| 90 | 0x202f48ec | 0 | 0x0 | 0x200b34b8 |  |  |
| 91 | 0x202f4934 | 0 | 0x0 | 0x200b34b8 |  |  |
| 92 | 0x202f497c | 0 | 0x0 | 0x200b34b8 |  |  |
| 93 | 0x202f49c4 | 0 | 0x0 | 0x200b34b8 | ⊿F SCAN |  |
| 94 | 0x202f4a0c | 0 | 0x0 | 0x200b34b8 | MEMORY SCAN |  |
| 95 | 0x202f4a54 | 0 | 0x0 | 0x200b34b8 | SELECT MEMORY SCAN (★1) |  |
| 96 | 0x202f4a9c | 0 | 0x0 | 0x200b34b8 | SELECT MEMORY SCAN (★2) |  |
| 97 | 0x202f4ae4 | 0 | 0x0 | 0x200b34b8 | SELECT MEMORY SCAN (★3) |  |
| 98 | 0x202f4b2c | 0 | 0x0 | 0x200b34b8 | SELECT MEMORY SCAN (★1,2,3) |  |
| 99 | 0x202f4b74 | 0 | 0x0 | 0x200b34b8 | MODE SELECT SCAN |  |
| 100 | 0x202f4bbc | 0 | 0x0 | 0x200b34b8 | Normal |  |
| 101 | 0x202f4c04 | 0 | 0x0 | 0x200b34b8 | Near Repeater (DV/FM) |  |
| 102 | 0x202f4c4c | 0 | 0x0 | 0x200b34b8 | Near Repeater (DV) |  |
| 103 | 0x202f4c94 | 0 | 0x0 | 0x200b34b8 | Near Repeater (FM) |  |
| 104 | 0x202f4cdc | 0 | 0x0 | 0x200b34b8 | Set Frequency |  |
| 105 | 0x202f4d24 | 0 | 0x0 | 0x200b34b8 | Set Channel |  |
| 106 | 0x202f4d6c | 0 | 0x0 | 0x200b34b8 | Set Repeater |  |
| 107 | 0x202f4db4 | 0 | 0x0 | 0x200b34b8 | Clear |  |
| 108 | 0x202f4dfc | 0 | 0x0 | 0x200b34b8 | Switch to Tenkey |  |
| 109 | 0x202f4e44 | 0 | 0x0 | 0x200b34b8 | Switch to Full Keyboard |  |
| 110 | 0x202f4e8c | 0 | 0x0 | 0x200b34b8 | Edit |  |
| 111 | 0x202f4ed4 | 0 | 0x0 | 0x200b34b8 | Clear |  |
| 112 | 0x202f4f1c | 0 | 0x0 | 0x200b34b8 | Add To Repeater List |  |
| 113 | 0x202f4f64 | 0 | 0x0 | 0x200b34b8 | Add To Your Memory |  |
| 114 | 0x202f4fac | 0 | 0x0 | 0x200b34b8 | Detail |  |
| 115 | 0x202f4ff4 | 0 | 0x0 | 0x200b34b8 | Name Display |  |
| 116 | 0x202f503c | 0 | 0x0 | 0x200b34b8 | Call Sign Display |  |
| 117 | 0x202f5084 | 0 | 0x0 | 0x200b34b8 | Add To GPS Memory |  |
| 118 | 0x202f50cc | 0 | 0x0 | 0x200b34b8 | Delete |  |
| 119 | 0x202f5114 | 0 | 0x0 | 0x200b34b8 | Delete All |  |
| 120 | 0x202f515c | 0 | 0x0 | 0x200b34b8 | Clear |  |
| 121 | 0x202f51a4 | 0 | 0x0 | 0x200b34b8 | Default |  |
| 122 | 0x202f51ec | 0 | 0x0 | 0x200b34b8 | Delete |  |
| 123 | 0x202f5234 | 0 | 0x0 | 0x200b34b8 | Delete All |  |
| 124 | 0x202f527c | 0 | 0x0 | 0x200b34b8 | Delete |  |
| 125 | 0x202f52c4 | 0 | 0x0 | 0x200b34b8 | Delete All |  |
| 126 | 0x202f530c | 0 | 0x0 | 0x200b34b8 | Detail |  |
| 127 | 0x202f5354 | 0 | 0x0 | 0x200b34b8 | Memory Write |  |
| 128 | 0x202f539c | 0 | 0x0 | 0x200b34b8 | <<Normal Mode>> |  |
| 129 | 0x202f53e4 | 0 | 0x0 | 0x200b34b8 | Add |  |
| 130 | 0x202f542c | 0 | 0x0 | 0x200b34b8 | Edit |  |
| 131 | 0x202f5474 | 0 | 0x0 | 0x200b34b8 | Move |  |
| 132 | 0x202f54bc | 0 | 0x0 | 0x200b34b8 | Delete |  |
| 133 | 0x202f5504 | 0 | 0x0 | 0x200b34b8 | Overwrite |  |
| 134 | 0x202f554c | 0 | 0x0 | 0x200b34b8 | Add Write |  |
| 135 | 0x202f5594 | 0 | 0x0 | 0x200b34b8 | Edit Name |  |
| 136 | 0x202f55dc | 0 | 0x0 | 0x200b34b8 | SKIP |  |
| 137 | 0x202f5624 | 0 | 0x0 | 0x200b34b8 | Add |  |
| 138 | 0x202f566c | 0 | 0x0 | 0x200b34b8 | Edit |  |
| 139 | 0x202f56b4 | 0 | 0x0 | 0x200b34b8 | SKIP All ON |  |
| 140 | 0x202f56fc | 0 | 0x0 | 0x200b34b8 | SKIP All OFF |  |
| 141 | 0x202f5744 | 0 | 0x0 | 0x200b34b8 | Move |  |
| 142 | 0x202f578c | 0 | 0x0 | 0x200b34b8 | Delete |  |
| 143 | 0x202f57d4 | 0 | 0x0 | 0x200b34b8 | Frequency Clear |  |
| 144 | 0x202f581c | 0 | 0x0 | 0x200b34b8 | Clear |  |
| 145 | 0x202f5864 | 0 | 0x0 | 0x200b34b8 | Overwrite |  |
| 146 | 0x202f58ac | 0 | 0x0 | 0x200b34b8 | Add Write |  |
| 147 | 0x202f58f4 | 0 | 0x0 | 0x200b34b8 | Add To Your Memory |  |
| 148 | 0x202f593c | 0 | 0x0 | 0x200b34b8 | Add To Your Memory |  |
| 149 | 0x202f5984 | 0 | 0x0 | 0x200b34b8 | Add To Repeater List |  |
| 150 | 0x202f59cc | 0 | 0x0 | 0x200b34b8 | Delete |  |
| 151 | 0x202f5a14 | 0 | 0x0 | 0x200b34b8 | Delete All |  |
| 152 | 0x202f5a5c | 0 | 0x0 | 0x200b34b8 | Delete |  |
| 153 | 0x202f5aa4 | 0 | 0x0 | 0x200b34b8 | Delete All |  |
| 154 | 0x202f5aec | 0 | 0x0 | 0x200b34b8 | d0: |  |
| 155 | 0x202f5b34 | 0 | 0x0 | 0x200b34b8 | d1: |  |
| 156 | 0x202f5b7c | 0 | 0x0 | 0x200b34b8 | d2: |  |
| 157 | 0x202f5bc4 | 0 | 0x0 | 0x200b34b8 | d3: |  |
| 158 | 0x202f5c0c | 0 | 0x0 | 0x200b34b8 | d4: |  |
| 159 | 0x202f5c54 | 0 | 0x0 | 0x200b34b8 | d5: |  |
| 160 | 0x202f5c9c | 0 | 0x0 | 0x200b34b8 | d6: |  |
| 161 | 0x202f5ce4 | 0 | 0x0 | 0x200b34b8 | d7: |  |
| 162 | 0x202f5d2c | 0 | 0x0 | 0x200b34b8 | d8: |  |
| 163 | 0x202f5d74 | 0 | 0x0 | 0x200b34b8 | d9: |  |
| 164 | 0x202f5dbc | 0 | 0x0 | 0x200b34b8 | dA: |  |
| 165 | 0x202f5e04 | 0 | 0x0 | 0x200b34b8 | dB: |  |
| 166 | 0x202f5e4c | 0 | 0x0 | 0x200b34b8 | dC: |  |
| 167 | 0x202f5e94 | 0 | 0x0 | 0x200b34b8 | dD: |  |
| 168 | 0x202f5edc | 0 | 0x0 | 0x200b34b8 | d*: |  |
| 169 | 0x202f5f24 | 0 | 0x0 | 0x200b34b8 | d#: |  |
| 170 | 0x202f5f6c | 0 | 0x0 | 0x200b34b8 | Direct Input |  |
| 171 | 0x202f5fb4 | 0 | 0x0 | 0x200b34b8 | GPS Position |  |
| 172 | 0x202f5ffc | 0 | 0x0 | 0x200b34b8 | GPS Information |  |
| 173 | 0x202f6044 | 0 | 0x0 | 0x200b34b8 | Weather Information |  |
| 174 | 0x202f608c | 0 | 0x0 | 0x200b34b8 | Edit Symbol |  |
| 175 | 0x202f60d4 | 0 | 0x0 | 0x200b34b8 | Direct Input |  |
| 176 | 0x202f611c | 0 | 0x0 | 0x200b34b8 | Detail |  |
| 177 | 0x202f6164 | 0 | 0x0 | 0x200b34b8 | Detail |  |
| 178 | 0x202f61ac | 0 | 0x0 | 0x200b34b8 | Add |  |
| 179 | 0x202f61f4 | 0 | 0x0 | 0x200b34b8 | Edit |  |
| 180 | 0x202f623c | 0 | 0x0 | 0x200b34b8 | Edit Name |  |
| 181 | 0x202f6284 | 0 | 0x0 | 0x200b34b8 | Move |  |
| 182 | 0x202f62cc | 0 | 0x0 | 0x200b34b8 | Delete |  |
| 183 | 0x202f6314 | 0 | 0x0 | 0x200b34b8 | Delete All In Group |  |
| 184 | 0x202f635c | 0 | 0x0 | 0x200b34b8 | Add Write |  |
| 185 | 0x202f63a4 | 0 | 0x0 | 0x200b34b8 | Overwrite |  |
| 186 | 0x202f63ec | 0 | 0x0 | 0x200b34b8 | Clear |  |
| 187 | 0x202f6434 | 0 | 0x0 | 0x200b34b8 | Default |  |
| 188 | 0x202f647c | 0 | 0x0 | 0x200b34b8 | GPS Memory Select |  |
| 189 | 0x202f64c4 | 0 | 0x0 | 0x200b34b8 | Alarm Select |  |
| 190 | 0x202f650c | 0 | 0x0 | 0x200b34b8 | Add To GPS Memory |  |
| 191 | 0x202f6554 | 0 | 0x0 | 0x200b34b8 | GPS Memory |  |
| 192 | 0x202f659c | 0 | 0x0 | 0x200b34b8 | Clear |  |
| 193 | 0x202f65e4 | 0 | 0x0 | 0x200b34b8 | Capture From GPS |  |
| 194 | 0x202f662c | 0 | 0x0 | 0x200b34b8 | Set From GPS Memory |  |
| 195 | 0x202f6674 | 0 | 0x0 | 0x200b34b8 | Default |  |
| 196 | 0x202f66bc | 0 | 0x0 | 0x200b34b8 | Write |  |
| 197 | 0x202f6704 | 0 | 0x0 | 0x200b34b8 | Add |  |
| 198 | 0x202f674c | 0 | 0x0 | 0x200b34b8 | Edit |  |
| 199 | 0x202f6794 | 0 | 0x0 | 0x200b34b8 | Delete |  |
| 200 | 0x202f67dc | 0 | 0x0 | 0x200b34b8 | Edit the Preset Memory |  |
| 201 | 0x202f6824 | 0 | 0x0 | 0x200b34b8 | Save to the Preset Memory |  |
| 202 | 0x202f686c | 0 | 0x0 | 0x200b34b8 | Default |  |
| 203 | 0x202f68b4 | 0 | 0x0 | 0x200b34b8 | Write |  |
| 204 | 0x202f68fc | 1 | 0x0 | 0x200b34b8 |  |  |
| 205 | 0x202f6944 | 1 | 0x0 | 0x200b34b8 |  |  |
| 206 | 0x202f698c | 1 | 0x0 | 0x200b34b8 |  |  |
| 207 | 0x202f69d4 | 1 | 0x0 | 0x200b34b8 |  |  |
| 208 | 0x202f6a1c | 1 | 0x0 | 0x200b34b8 |  |  |
| 209 | 0x202f6a64 | 1 | 0x0 | 0x200b34b8 |  |  |

## 18. Node table (0x202f6aac) with screen descriptors (0x2030c104)

| Node | Screen ID | Record | Handler | Flags | Class | List | Title (EN) | Row label (EN) |
|---|---|---|---|---|---|---|---|---|
| 0 | 0x15 | 0x202f6aac | 0x20092a7c | 0x1010008 | 16 | 0 | SET |  |
| 1 | 0x16 | 0x202f6ac4 | 0x20092a7c | 0x1010208 | 16 | 1 | TONE CONTROL/TBW | Tone Control/TBW |
| 2 | 0x17 | 0x202f6adc | 0x20092a7c | 0x1010008 | 16 | 2 | RX | RX |
| 3 | 0x18 | 0x202f6af4 | 0x20092a7c | 0x1010008 | 16 | 3 | SSB | SSB |
| 4 | 0x19 | 0x202f6b0c | 0x20092a7c | 0x1010008 | 16 | 4 | AM | AM |
| 5 | 0x1a | 0x202f6b24 | 0x20092a7c | 0x1010008 | 16 | 5 | FM | FM |
| 6 | 0x1b | 0x202f6b3c | 0x20092a7c | 0x1010008 | 16 | 6 | DV | DV |
| 7 | 0x1c | 0x202f6b54 | 0x20092a7c | 0x1010008 | 16 | 7 | CW | CW |
| 8 | 0x1d | 0x202f6b6c | 0x20092a7c | 0x1010008 | 16 | 8 | RTTY | RTTY |
| 9 | 0x1e | 0x202f6b84 | 0x20092a7c | 0x1010008 | 16 | 9 | TX | TX |
| 10 | 0x1f | 0x202f6b9c | 0x20092a7c | 0x1010008 | 16 | 10 | SSB | SSB |
| 11 | 0x20 | 0x202f6bb4 | 0x20092a7c | 0x1010008 | 16 | 11 | SSB-D | SSB-D |
| 12 | 0x21 | 0x202f6bcc | 0x20092a7c | 0x1010008 | 16 | 12 | AM | AM |
| 13 | 0x22 | 0x202f6be4 | 0x20092a7c | 0x1010008 | 16 | 13 | FM | FM |
| 14 | 0x23 | 0x202f6bfc | 0x20092a7c | 0x1010008 | 16 | 14 | DV | DV |
| 15 | 0x24 | 0x202f6c14 | 0x20092a7c | 0x1010208 | 16 | 15 | FUNCTION | Function |
| 16 | 0x25 | 0x202f6c2c | 0x20092a7c | 0x1010008 | 17 | 16 | User Band Edge | User Band Edge |
| 17 | 0x26 | 0x202f6c44 | 0x20092a7c | 0x1010008 | 16 | 28 | SUB BAND MUTE (TX) | Sub Band Mute (TX) |
| 18 | 0x27 | 0x202f6c5c | 0x20092a7c | 0x1010008 | 16 | 17 | TX DELAY | TX Delay |
| 19 | 0x28 | 0x202f6c74 | 0x20092a7c | 0x1010008 | 16 | 18 | SPLIT | SPLIT |
| 20 | 0x29 | 0x202f6c8c | 0x20092a7c | 0x1010008 | 16 | 19 | SPEECH | SPEECH |
| 21 | 0x2a | 0x202f6ca4 | 0x20092a7c | 0x1010008 | 16 | 161 | FRONT KEY CUSTOMIZE | Front Key Customize |
| 22 | 0x2b | 0x202f6cbc | 0x20092a7c | 0x1010008 | 16 | 162 | MIC KEY CUSTOMIZE | MIC Key Customize |
| 23 | 0x2c | 0x202f6cd4 | 0x20092a7c | 0x1010208 | 16 | 116 | MY STATION | My Station |
| 24 | 0x2d | 0x202f6cec | 0x20092a7c | 0x1011e08 | 26 | 98 | MY CALL SIGN (DV) | My Call Sign (DV) |
| 25 | 0x2e | 0x202f6d04 | 0x20092a7c | 0x1012108 | 16 | 117 | TX MESSAGE (DV) | TX Message (DV) |
| 26 | 0x2f | 0x202f6d1c | 0x20092a7c | 0x1011e08 | 26 | 99 | MY CALL SIGN (DD) | My Call Sign (DD) |
| 27 | 0x30 | 0x202f6d34 | 0x20092a7c | 0x1010208 | 16 | 21 | DV/DD SET | DV/DD Set |
| 28 | 0x31 | 0x202f6d4c | 0x20092a7c | 0x1010008 | 16 | 22 | DV FAST DATA | DV Fast Data |
| 29 | 0x32 | 0x202f6d64 | 0x20092a7c | 0x1010008 | 16 | 23 | SET | DV Set |
| 30 | 0x33 | 0x202f6d7c | 0x20092a7c | 0x1010208 | 16 | 165 | DV REPEATER MONITOR SET | DV Repeater Monitor Set |
| 31 | 0x34 | 0x202f6d94 | 0x20092a7c | 0x1010008 | 16 | 166 | Connection IP Address List | Connection IP Address List |
| 32 | 0x35 | 0x202f6dac | 0x20092a7c | 0x1010208 | 16 | 24 | QSO/RX LOG | QSO/RX Log |
| 33 | 0x36 | 0x202f6dc4 | 0x20092a7c | 0x1010008 | 16 | 25 | CSV FORMAT | CSV Format |
| 34 | 0x37 | 0x202f6ddc | 0x20092a7c | 0x1010208 | 16 | 26 | CONNECTORS | Connectors |
| 35 | 0x38 | 0x202f6df4 | 0x20092a7c | 0x1010008 | 16 | 20 | EXTERNAL P.AMP | External P.AMP |
| 36 | 0x39 | 0x202f6e0c | 0x20092a7c | 0x1010008 | 16 | 27 | PHONES | Phones |
| 37 | 0x3a | 0x202f6e24 | 0x20092a7c | 0x1010008 | 16 | 29 | ACC AF/IF OUTPUT | ACC AF/IF Output |
| 38 | 0x3b | 0x202f6e3c | 0x20092a7c | 0x1010008 | 16 | 30 | USB AF/IF OUTPUT | USB AF/IF Output |
| 39 | 0x3c | 0x202f6e54 | 0x20092a7c | 0x1010008 | 16 | 31 | LAN AF/IF OUTPUT | LAN AF/IF Output |
| 40 | 0x3d | 0x202f6e6c | 0x20092a7c | 0x1010008 | 16 | 32 | MOD INPUT | MOD Input |
| 41 | 0x3e | 0x202f6e84 | 0x20092a7c | 0x1010008 | 16 | 33 | ACC SEND OUTPUT | ACC SEND Output |
| 42 | 0x3f | 0x202f6e9c | 0x20092a7c | 0x1010008 | 16 | 34 | USB SEND/KEYING | USB SEND/Keying |
| 43 | 0x40 | 0x202f6eb4 | 0x20092a7c | 0x1010008 | 16 | 35 | EXTERNAL KEYPAD | External Keypad |
| 44 | 0x41 | 0x202f6ecc | 0x20092a7c | 0x1010008 | 16 | 36 | CI-V | CI-V |
| 45 | 0x42 | 0x202f6ee4 | 0x20092a7c | 0x1010008 | 16 | 37 | USB (B)/DATA FUNCTION | USB (B)/DATA Function |
| 46 | 0x43 | 0x202f6efc | 0x20092a7c | 0x1010208 | 16 | 38 | NETWORK | Network |
| 47 | 0x44 | 0x202f6f14 | 0x20092a7c | 0x1010008 | 16 | 39 | NETWORK USER1 | Network User1 |
| 48 | 0x45 | 0x202f6f2c | 0x20092a7c | 0x1010008 | 16 | 40 | NETWORK USER2 | Network User2 |
| 49 | 0x46 | 0x202f6f44 | 0x20092a7c | 0x1010208 | 16 | 41 | DISPLAY | Display |
| 50 | 0x47 | 0x202f6f5c | 0x20092a7c | 0x1010008 | 16 | 42 | DISPLAY UNIT | Display Unit |
| 51 | 0x48 | 0x202f6f74 | 0x20092a7c | 0x1010208 | 16 | 43 | TIME SET | Time Set |
| 52 | 0x49 | 0x202f6f8c | 0x20092a7c | 0x1010008 | 16 | 44 | DATE/TIME | Date/Time |
| 53 | 0x4a | 0x202f6fa4 | 0x20092a7c | 0x1010208 | 16 | 45 | SD CARD | SD Card |
| 54 | 0x4b | 0x202f6fbc | 0x200958c4 | 0x1010008 | 19 | 46 | SAVE SETTING | Save Setting |
| 55 | 0x4c | 0x202f6fd4 | 0x200958c4 | 0x1010008 | 19 | 47 | LOAD SETTING | Load Setting |
| 56 | 0x4d | 0x202f6fec | 0x20092a7c | 0x1010008 | 21 | 48 | LOAD FILE | File Load |
| 57 | 0x4e | 0x202f7004 | 0x200958e8 | 0x1010008 | 21 | 49 | LOAD OPTION | Select |
| 58 | 0x4f | 0x202f701c | 0x20092a7c | 0x1010008 | 16 | 50 | IMPORT/EXPORT | Import/Export |
| 59 | 0x50 | 0x202f7034 | 0x20092a7c | 0x1010008 | 16 | 51 | IMPORT |  |
| 60 | 0x51 | 0x202f704c | 0x20092a7c | 0x1010008 | 19 | 52 | REPEATER LIST |  |
| 61 | 0x52 | 0x202f7064 | 0x20092a7c | 0x1010008 | 19 | 53 | YOUR CALL SIGN |  |
| 62 | 0x53 | 0x202f707c | 0x20092a7c | 0x1010008 | 19 | 54 | GPS MEMORY |  |
| 63 | 0x54 | 0x202f7094 | 0x20092a7c | 0x1010008 | 16 | 167 | REPEATER LIST |  |
| 64 | 0x55 | 0x202f70ac | 0x20092a7c | 0x1010008 | 16 | 55 | EXPORT |  |
| 65 | 0x56 | 0x202f70c4 | 0x20092a7c | 0x1010008 | 19 | 56 | REPEATER LIST |  |
| 66 | 0x57 | 0x202f70dc | 0x20092a7c | 0x1010008 | 19 | 57 | YOUR CALL SIGN |  |
| 67 | 0x58 | 0x202f70f4 | 0x20092a7c | 0x1010008 | 19 | 58 | GPS MEMORY |  |
| 68 | 0x59 | 0x202f710c | 0x20092a7c | 0x1010008 | 16 | 59 | CSV FORMAT | CSV Format |
| 69 | 0x5a | 0x202f7124 | 0x20095818 | 0x1010017 | 21 | - | SD CARD INFO | SD Card Info |
| 70 | 0x5b | 0x202f713c | 0x200958c4 | 0x1010008 | 19 | 60 | SCREEN CAPTURE VIEW | Screen Capture View |
| 71 | 0x5c | 0x202f7154 | 0x20095900 | 0x1010005 | 19 | 60 |  |  |
| 72 | 0x5d | 0x202f716c | 0x200958c4 | 0x1010008 | 38 | 160 | TX/RX PICTURE VIEW | TX/RX Picture View |
| 73 | 0x5e | 0x202f7184 | 0x200993c8 | 0x1010031 | 38 | 160 | TX/RX PICTURE VIEW |  |
| 74 | 0x5f | 0x202f719c | 0x200958c4 | 0x1010008 | 19 | 61 | FIRMWARE UPDATE | Firmware Update |
| 75 | 0x60 | 0x202f71b4 | 0x20095904 | 0x1010018 | 19 | - | FIRMWARE UPDATE | Firmware Update |
| 76 | 0x61 | 0x202f71cc | 0x20095950 | 0x1010019 | 19 | - | FIRMWARE UPDATE | Firmware Update |
| 77 | 0x62 | 0x202f71e4 | 0x2009599c | 0x101001a | 19 | - | FIRMWARE UPDATE | Firmware Update |
| 78 | 0x63 | 0x202f71fc | 0x20092a7c | 0x1010208 | 16 | 62 | OTHERS | Others |
| 79 | 0x64 | 0x202f7214 | 0x20092a7c | 0x1010008 | 16 | 63 | INFORMATION | Information |
| 80 | 0x65 | 0x202f722c | 0x20093d10 | 0x101001b | 20 | - | VERSION | Version |
| 81 | 0x66 | 0x202f7244 | 0x20092a7c | 0x1010008 | 16 | 64 | CLONE | Clone |
| 82 | 0x67 | 0x202f725c | 0x20092a7c | 0x1010008 | 16 | 65 | RESET | Reset |
| 83 | 0x68 | 0x202f7274 | 0x20092a7c | 0x1010008 | 16 | 66 | SCOPE SET |  |
| 84 | 0x69 | 0x202f728c | 0x20092a7c | 0x1010008 | 16 | 67 | Fixed Edges | Fixed Edges |
| 85 | 0x6a | 0x202f72a4 | 0x20092a7c | 0x1011608 | 16 | 68 | Fixed Edges (144M) | 144M |
| 86 | 0x6b | 0x202f72bc | 0x20092a7c | 0x1011608 | 16 | 69 | Fixed Edges (430M) | 430M |
| 87 | 0x6c | 0x202f72d4 | 0x20092a7c | 0x1011608 | 16 | 70 | Fixed Edges (1200M) | 1200M |
| 88 | 0x6d | 0x202f72ec | 0x20092a7c | 0x1010008 | 16 | 80 | AUDIO SCOPE SET |  |
| 89 | 0x6e | 0x202f7304 | 0x20092a7c | 0x1010008 | 16 | 81 | VOICE TX SET |  |
| 90 | 0x6f | 0x202f731c | 0x20092a7c | 0x1010008 | 23 | 154 | VOICE TX RECORD | REC |
| 91 | 0x70 | 0x202f7334 | 0x200954d8 | 0x1010e29 | 23 | - | VOICE TX RECORD   |  |
| 92 | 0x71 | 0x202f734c | 0x20092a7c | 0x1010008 | 16 | 82 | KEYER MEMORY | EDIT |
| 93 | 0x72 | 0x202f7364 | 0x20093b80 | 0x1010f1f | 16 | - | KEYER MEMORY |  |
| 94 | 0x73 | 0x202f737c | 0x20092a7c | 0x1010008 | 16 | 83 | KEYER 001 | 001 SET |
| 95 | 0x74 | 0x202f7394 | 0x20092a7c | 0x1010008 | 16 | 84 | CW-KEY SET | CW-KEY SET |
| 96 | 0x75 | 0x202f73ac | 0x20092a7c | 0x1010008 | 25 | 85 | RTTY MEMORY |  |
| 97 | 0x76 | 0x202f73c4 | 0x2009398c | 0x101101e | 16 | - | RTTY MEMORY |  |
| 98 | 0x77 | 0x202f73dc | 0x20092a7c | 0x1010008 | 16 | 86 | RTTY DECODE SET |  |
| 99 | 0x78 | 0x202f73f4 | 0x20092a7c | 0x1010008 | 16 | 87 | RTTY DECODE LOG |  |
| 100 | 0x79 | 0x202f740c | 0x20092a7c | 0x1010008 | 16 | 88 | RTTY DECODE LOG SET | Log Set |
| 101 | 0x7a | 0x202f7424 | 0x200958c4 | 0x1010008 | 19 | 89 | RTTY DECODE LOG VIEW |  |
| 102 | 0x7b | 0x202f743c | 0x20093c38 | 0x1010020 | 19 | - | RTTY DECODE LOG VIEWER |  |
| 103 | 0x7c | 0x202f7454 | 0x20092a7c | 0x1010008 | 16 | 90 | QSO RECORDER |  |
| 104 | 0x7d | 0x202f746c | 0x20093da0 | 0x1010008 | 19 | 91 | PLAY FILES | Play Files |
| 105 | 0x7e | 0x202f7484 | 0x20093dc4 | 0x1010008 | 19 | 92 |  |  |
| 106 | 0x7f | 0x202f749c | 0x20095080 | 0x1011a21 | 24 | - | VOICE PLAYER |  |
| 107 | 0x80 | 0x202f74b4 | 0x20092a7c | 0x1010008 | 16 | 93 | RECORDER SET | Recorder Set |
| 108 | 0x81 | 0x202f74cc | 0x20092a7c | 0x1010008 | 16 | 94 | PLAYER SET | Player Set |
| 109 | 0x82 | 0x202f74e4 | 0x200959d0 | 0x1010008 | 26 | 95 | CALL SIGN | Call Sign |
| 110 | 0x83 | 0x202f74fc | 0x20092a7c | 0x1012308 | 26 | 96 | YOUR SELECT |  |
| 111 | 0x84 | 0x202f7514 | 0x20095ca4 | 0x1012308 | 26 | 97 | RPT2 SELECT |  |
| 112 | 0x85 | 0x202f752c | 0x20092a7c | 0x1012408 | 26 | 98 | MY CALL SIGN (DV) |  |
| 113 | 0x86 | 0x202f7544 | 0x20092a7c | 0x1012408 | 26 | 99 | MY CALL SIGN (DD) |  |
| 114 | 0x87 | 0x202f755c | 0x20092a7c | 0x1010008 | 29 | 106 | REPEATER GROUP | Gateway CQ |
| 115 | 0x88 | 0x202f7574 | 0x20095d54 | 0x1010008 | 32 | 100 | YOUR CALL SIGN | Your Call Sign |
| 116 | 0x89 | 0x202f758c | 0x20095d68 | 0x1010008 | 33 | 101 | RX HISTORY | RX History |
| 117 | 0x8a | 0x202f75a4 | 0x20095d78 | 0x1010008 | 34 | 102 | TX HISTORY | TX History |
| 118 | 0x8b | 0x202f75bc | 0x20096408 | 0x1010028 | 35 | - | RX HISTORY | RX History |
| 119 | 0x8c | 0x202f75d4 | 0x20096d64 | 0x1010028 | 35 | - | RX HISTORY | RX History |
| 120 | 0x8d | 0x202f75ec | 0x20096e2c | 0x1010008 | 33 | 104 | RX>CS |  |
| 121 | 0x8e | 0x202f7604 | 0x20096e74 | 0x1011c08 | 29 | 105 | REPEATER LIST GROUP  |  |
| 122 | 0x8f | 0x202f761c | 0x200971dc | 0x1010022 | 29 | 120 | REPEATER DETAIL |  |
| 123 | 0x90 | 0x202f7634 | 0x200971dc | 0x1010022 | 29 | 120 | REPEATER DETAIL |  |
| 124 | 0x91 | 0x202f764c | 0x200971dc | 0x1010022 | 29 | 120 | REPEATER DETAIL |  |
| 125 | 0x92 | 0x202f7664 | 0x200971dc | 0x1010022 | 29 | 120 | REPEATER DETAIL |  |
| 126 | 0x93 | 0x202f767c | 0x200971dc | 0x1010022 | 29 | 120 | REPEATER DETAIL |  |
| 127 | 0x94 | 0x202f7694 | 0x200971dc | 0x1010022 | 29 | 120 | REPEATER DETAIL |  |
| 128 | 0x95 | 0x202f76ac | 0x200971c0 | 0x1010008 | 29 | 120 | REPEATER LIST |  |
| 129 | 0x96 | 0x202f76c4 | 0x20095d34 | 0x1010008 | 32 | 121 | YOUR CALL SIGN |  |
| 130 | 0x97 | 0x202f76dc | 0x20092a7c | 0x1010008 | 27 | 107 | TO SELECT |  |
| 131 | 0x98 | 0x202f76f4 | 0x20092a7c | 0x1010008 | 29 | 106 | REPEATER GROUP | Gateway CQ |
| 132 | 0x99 | 0x202f770c | 0x20095d54 | 0x1010008 | 32 | 100 | YOUR CALL SIGN | Your Call Sign |
| 133 | 0x9a | 0x202f7724 | 0x20092a7c | 0x1010008 | 28 | 111 | REFLECTOR | Reflector |
| 134 | 0x9b | 0x202f773c | 0x20095d68 | 0x1010008 | 33 | 101 | RX HISTORY | RX History |
| 135 | 0x9c | 0x202f7754 | 0x20095d78 | 0x1010008 | 34 | 102 | TX HISTORY | TX History |
| 136 | 0x9d | 0x202f776c | 0x20092a7c | 0x1010008 | 27 | 108 | FROM SELECT |  |
| 137 | 0x9e | 0x202f7784 | 0x20092a7c | 0x1010008 | 29 | 106 | REPEATER GROUP | Repeater List |
| 138 | 0x9f | 0x202f779c | 0x20092a7c | 0x1010008 | 27 | 109 | NEAR REPEATER | Near Repeater |
| 139 | 0xa0 | 0x202f77b4 | 0x20096e3c | 0x1010008 | 27 | 110 | NEAR REPEATER (ALL) | Near Repeater (ALL) |
| 140 | 0xa1 | 0x202f77cc | 0x20096e3c | 0x1010008 | 27 | 110 | NEAR REPEATER (DV) | Near Repeater (DV) |
| 141 | 0xa2 | 0x202f77e4 | 0x20096e3c | 0x1010008 | 27 | 110 | NEAR REPEATER (FM) | Near Repeater (FM) |
| 142 | 0xa3 | 0x202f77fc | 0x20096e3c | 0x1010008 | 27 | 110 | NEAR REPEATER (DD) | Near Repeater (DD) |
| 143 | 0xa4 | 0x202f7814 | 0x20092a7c | 0x1010008 | 27 | 103 | TX HISTORY | TX History |
| 144 | 0xa5 | 0x202f782c | 0x20095d78 | 0x1010008 | 34 | 102 | TX HISTORY (DV) | TX History (DV) |
| 145 | 0xa6 | 0x202f7844 | 0x20095d78 | 0x1010008 | 34 | 102 | TX HISTORY (FM) | TX History (FM) |
| 146 | 0xa7 | 0x202f785c | 0x20095d78 | 0x1010008 | 34 | 102 | TX HISTORY (DD) | TX History (DD) |
| 147 | 0xa8 | 0x202f7874 | 0x20092a7c | 0x1010008 | 27 | 155 | DESTINATION |  |
| 148 | 0xa9 | 0x202f788c | 0x20095d64 | 0x1010008 | 32 | 113 | DESTINATION |  |
| 149 | 0xaa | 0x202f78a4 | 0x20096ea8 | 0x1010008 | 29 | 114 | DESTINATION |  |
| 150 | 0xab | 0x202f78bc | 0x20092a7c | 0x1010008 | 16 | 115 | DV/DD MEMORY |  |
| 151 | 0xac | 0x202f78d4 | 0x20095d54 | 0x1010008 | 32 | 100 | YOUR CALL SIGN | Your Call Sign |
| 152 | 0xad | 0x202f78ec | 0x20092a7c | 0x1010008 | 29 | 106 | REPEATER GROUP | Repeater List |
| 153 | 0xae | 0x202f7904 | 0x20092a7c | 0x1010008 | 36 | 156 | ALLOWED CALL SIGN LIST | Allowed Call Sign List |
| 154 | 0xaf | 0x202f791c | 0x20095d44 | 0x1010008 | 32 | 118 | YOUR CALL SIGN EDIT |  |
| 155 | 0xb0 | 0x202f7934 | 0x200971a4 | 0x1010008 | 29 | 119 | REPEATER LIST EDIT |  |
| 156 | 0xb1 | 0x202f794c | 0x20092a7c | 0x1010008 | 16 | 148 | DTMF MEMORY |  |
| 157 | 0xb2 | 0x202f7964 | 0x20092a7c | 0x1010008 | 16 | 149 | DTMF SET | DTMF SET |
| 158 | 0xb3 | 0x202f797c | 0x200954d8 | 0x1010029 | 23 | - | DV Auto Reply | DV Auto Reply |
| 159 | 0xb4 | 0x202f7994 | 0x20092a7c | 0x1010008 | 16 | 122 | DV GATEWAY | DV Gateway |
| 160 | 0xb5 | 0x202f79ac | 0x20092a7c | 0x1010008 | 16 | 123 | INTERNAL GATEWAY SETTINGS | Internal Gateway Settings |
| 161 | 0xb6 | 0x202f79c4 | 0x20092a7c | 0x1010008 | 16 | 124 | GPS | GPS |
| 162 | 0xb7 | 0x202f79dc | 0x20092a7c | 0x1010008 | 16 | 125 | GPS SET | GPS Set |
| 163 | 0xb8 | 0x202f79f4 | 0x20097844 | 0x1010008 | 16 | 126 | MANUAL POSITION | Manual Position |
| 164 | 0xb9 | 0x202f7a0c | 0x20092a7c | 0x101ff08 | 16 | 127 | MANUAL POSITION EDIT |  |
| 165 | 0xba | 0x202f7a24 | 0x20092a7c | 0x101ff08 | 16 | 128 | D-PRS SET |  |
| 166 | 0xbb | 0x202f7a3c | 0x20093a50 | 0x1012f1e | 16 | - | Unproto Address | Unproto Address |
| 167 | 0xbc | 0x202f7a54 | 0x20092a7c | 0x1010008 | 16 | 129 | POSITION |  |
| 168 | 0xbd | 0x202f7a6c | 0x20092a7c | 0x1010008 | 16 | 130 | OBJECT |  |
| 169 | 0xbe | 0x202f7a84 | 0x20092a7c | 0x1010008 | 16 | 131 | ITEM |  |
| 170 | 0xbf | 0x202f7a9c | 0x20092a7c | 0x1010008 | 16 | 132 | WEATHER |  |
| 171 | 0xc0 | 0x202f7ab4 | 0x20092a7c | 0x1012908 | 16 | 133 | Symbol | Symbol |
| 172 | 0xc1 | 0x202f7acc | 0x20092a7c | 0x1012f08 | 16 | 134 | Comment | Comment |
| 173 | 0xc2 | 0x202f7ae4 | 0x20097848 | 0x1010008 | 16 | 135 | POSITION | Position |
| 174 | 0xc3 | 0x202f7afc | 0x20092a7c | 0x101ff08 | 16 | 136 | POSITION EDIT |  |
| 175 | 0xc4 | 0x202f7b14 | 0x20093b68 | 0x1012f1e | 16 | - | Comment | Comment |
| 176 | 0xc5 | 0x202f7b2c | 0x20097878 | 0x1010008 | 16 | 137 | POSITION | Position |
| 177 | 0xc6 | 0x202f7b44 | 0x20092a7c | 0x101ff08 | 16 | 138 | POSITION EDIT |  |
| 178 | 0xc7 | 0x202f7b5c | 0x20093b70 | 0x1012f1e | 16 | - | Comment | Comment |
| 179 | 0xc8 | 0x202f7b74 | 0x20093b78 | 0x1012f1e | 16 | - | Comment | Comment |
| 180 | 0xc9 | 0x202f7b8c | 0x20092a7c | 0x101ff08 | 16 | 139 | NMEA SET |  |
| 181 | 0xca | 0x202f7ba4 | 0x2009398c | 0x1012f1e | 16 | - | GPS Message | GPS Message |
| 182 | 0xcb | 0x202f7bbc | 0x20098a78 | 0x1010024 | 16 | - | GPS INFORMATION | GPS Information |
| 183 | 0xcc | 0x202f7bd4 | 0x20098940 | 0x1010023 | 16 | - | GPS POSITION | GPS Position |
| 184 | 0xcd | 0x202f7bec | 0x20098a2c | 0x101ff23 | 16 | - | GPS MEMORY DETAIL |  |
| 185 | 0xce | 0x202f7c04 | 0x20092a7c | 0x1010008 | 30 | 140 | GPS MEMORY | GPS Memory |
| 186 | 0xcf | 0x202f7c1c | 0x20097620 | 0x1010008 | 30 | 142 |  |  |
| 187 | 0xd0 | 0x202f7c34 | 0x200977fc | 0x1010008 | 30 | 143 | GPS MEMORY |  |
| 188 | 0xd1 | 0x202f7c4c | 0x2009780c | 0x1010008 | 30 | 144 | GPS MEMORY EDIT |  |
| 189 | 0xd2 | 0x202f7c64 | 0x2009781c | 0x1010008 | 30 | 145 | DESTINATION |  |
| 190 | 0xd3 | 0x202f7c7c | 0x20092a7c | 0x1010008 | 30 | 141 | GROUP | Group |
| 191 | 0xd4 | 0x202f7c94 | 0x20092a7c | 0x1010008 | 30 | 140 | MEMORY | Memory |
| 192 | 0xd5 | 0x202f7cac | 0x20092a7c | 0x1010008 | 30 | 140 | GPS MEMORY | GPS Memory |
| 193 | 0xd6 | 0x202f7cc4 | 0x20092a7c | 0x1010008 | 30 | 140 | GPS MEMORY | GPS Memory |
| 194 | 0xd7 | 0x202f7cdc | 0x20092a7c | 0x1010008 | 30 | 140 | GPS MEMORY | GPS Memory |
| 195 | 0xd8 | 0x202f7cf4 | 0x20092a7c | 0x1010008 | 16 | 146 | GPS ALARM | GPS Alarm |
| 196 | 0xd9 | 0x202f7d0c | 0x20098c60 | 0x1012608 | 16 | 147 | Alarm Select | Alarm Select |
| 197 | 0xda | 0x202f7d24 | 0x20092a7c | 0x1010008 | 16 | 151 | SCAN SET |  |
| 198 | 0xdb | 0x202f7d3c | 0x20092a7c | 0x1010008 | 22 | 152 | MEMORY |  |
| 199 | 0xdc | 0x202f7d54 | 0x20092a7c | 0x1010008 | 22 | 153 | MEMORY |  |
| 200 | 0xdd | 0x202f7d6c | 0x20092a7c | 0x1010008 | 31 | 112 | Link to Reflector |  |
| 201 | 0xde | 0x202f7d84 | 0x20098dc8 | 0x101002d | 38 | - | RX PICTURE |  |
| 202 | 0xdf | 0x202f7d9c | 0x20098ee0 | 0x101002e | 38 | - | RX PICTURE HISTORY |  |
| 203 | 0xe0 | 0x202f7db4 | 0x20099054 | 0x101002f | 38 | - | TX PICTURE |  |
| 204 | 0xe1 | 0x202f7dcc | 0x20099098 | 0x1010030 | 38 | - | TX PICTURE BLOCK SELECT |  |
| 205 | 0xe2 | 0x202f7de4 | 0x20092a7c | 0x1010008 | 38 | 157 | TX PICTURE SET |  |
| 206 | 0xe3 | 0x202f7dfc | 0x200990f8 | 0x1012b31 | 38 | 158 | TX Picture Select | TX Picture |
| 207 | 0xe4 | 0x202f7e14 | 0x20092a7c | 0x1012c08 | 38 | 159 | RECEIVER | Receiver |
| 208 | 0xe5 | 0x202f7e2c | 0x200992d0 | 0x1010032 | 38 | - | TX PICTURE HISTORY |  |
| 209 | 0xe6 | 0x202f7e44 | 0x20095d54 | 0x1010008 | 38 | 100 | YOUR CALL SIGN | Your Call Sign |
| 210 | 0xe7 | 0x202f7e5c | 0x20095d68 | 0x1010008 | 38 | 101 | RX HISTORY | RX History |
| 211 | 0xe8 | 0x202f7e74 | 0x20092a7c | 0x1010008 | 39 | 163 | PRESET |  |
| 212 | 0xe9 | 0x202f7e8c | 0x200993cc | 0x1010008 | 39 | 164 | PRESET |  |
| 213 | 0xea | 0x202f7ea4 | 0x200938e4 | 0x1010009 | 16 | - |  |  |
| 214 | 0xeb | 0x202f7ebc | 0x20048588 | 0x1012d1c | 18 | - | SPLIT Offset | SPLIT Offset |
| 215 | 0xec | 0x202f7ed4 | 0x20048588 | 0x101001c | 18 | - | User Band Edge |  |
| 216 | 0xed | 0x202f7eec | 0x20048588 | 0x101001c | 18 | - | Fixed Edges |  |
| 217 | 0xee | 0x202f7f04 | 0x20048588 | 0x101301c | 18 | - | IP Address (Valid after Restart) | IP Address (Valid after Restart) |
| 218 | 0xef | 0x202f7f1c | 0x20048588 | 0x101301c | 18 | - | Default Gateway (Valid after Restart) | Default Gateway (Valid after Restart) |
| 219 | 0xf0 | 0x202f7f34 | 0x20048588 | 0x101301c | 18 | - | Primary DNS Server (Valid after Restart) | Primary DNS Server (Valid after Restart) |
| 220 | 0xf1 | 0x202f7f4c | 0x20048588 | 0x101301c | 18 | - | 2nd DNS Server (Valid after Restart) | 2nd DNS Server (Valid after Restart) |
| 221 | 0xf2 | 0x202f7f64 | 0x20048588 | 0x101001c | 18 | - | Offset Frequency |  |
| 222 | 0xf3 | 0x202f7f7c | 0x20048588 | 0x101311c | 29 | - | FREQUENCY | FREQUENCY: |
| 223 | 0xf4 | 0x202f7f94 | 0x20048588 | 0x101311c | 29 | - | OFFSET FREQ | OFFSET FREQ: |
| 224 | 0xf5 | 0x202f7fac | 0x20048588 | 0x101311c | 29 | - | LATITUDE | LATITUDE: |
| 225 | 0xf6 | 0x202f7fc4 | 0x20048588 | 0x101311c | 29 | - | LONGITUDE | LONGITUDE: |
| 226 | 0xf7 | 0x202f7fdc | 0x20048588 | 0x101301c | 29 | - | GW IP ADDRESS | GW IP ADDRESS: |
| 227 | 0xf8 | 0x202f7ff4 | 0x20048588 | 0x101331c | 30 | - | LATITUDE | LATITUDE: |
| 228 | 0xf9 | 0x202f800c | 0x20048588 | 0x101331c | 30 | - | LONGITUDE | LONGITUDE: |
| 229 | 0xfa | 0x202f8024 | 0x20048588 | 0x101331c | 30 | - | ALTITUDE | ALTITUDE: |
| 230 | 0xfb | 0x202f803c | 0x20048588 | 0x101341c | 18 | - | LATITUDE | LATITUDE: |
| 231 | 0xfc | 0x202f8054 | 0x20048588 | 0x101341c | 18 | - | LONGITUDE | LONGITUDE: |
| 232 | 0xfd | 0x202f806c | 0x20048588 | 0x101341c | 18 | - | ALTITUDE | ALTITUDE: |
| 233 | 0xfe | 0x202f8084 | 0x20048588 | 0x1012d1c | 18 | - | Course | Course |
| 234 | 0xff | 0x202f809c | 0x20048588 | 0x1012d1c | 18 | - | Speed | Speed |
| 235 | 0x100 | 0x202f80b4 | 0x20048588 | 0x1012d1c | 18 | - | Course | Course |
| 236 | 0x101 | 0x202f80cc | 0x20048588 | 0x1012d1c | 18 | - | Speed | Speed |
| 237 | 0x102 | 0x202f80e4 | 0x20048588 | 0x1012d1c | 18 | - | MY CALL SIGN |  |
| 238 | 0x103 | 0x202f80fc | 0x20048588 | 0x1012d1c | 18 | - | YOUR CALL SIGN |  |
| 239 | 0x104 | 0x202f8114 | 0x20048588 | 0x1012d1c | 18 | - | RPT1 CALL SIGN |  |
| 240 | 0x105 | 0x202f812c | 0x20048588 | 0x1012d1c | 18 | - | RPT2 CALL SIGN |  |
| 241 | 0x106 | 0x202f8144 | 0x20048588 | 0x101001c | 18 | - | MEMORY NAME |  |
| 242 | 0x107 | 0x202f815c | 0x20048588 | 0x101001c | 18 | - | FILE NAME |  |
| 243 | 0x108 | 0x202f8174 | 0x20048588 | 0x1010e1c | 18 | - | VOICE TX RECORD |  |
| 244 | 0x109 | 0x202f818c | 0x20048588 | 0x101001c | 18 | - | KEYER MEMORY |  |
| 245 | 0x10a | 0x202f81a4 | 0x20048588 | 0x101001c | 18 | - | RTTY MEMORY |  |
| 246 | 0x10b | 0x202f81bc | 0x20048588 | 0x1012d1c | 18 | - | NETWORK NAME | Network Name |
| 247 | 0x10c | 0x202f81d4 | 0x20048588 | 0x1012d1c | 18 | - | NETWORK USER1 ID | Network User1 ID |
| 248 | 0x10d | 0x202f81ec | 0x20048588 | 0x1012d1c | 18 | - | NETWORK USER1 PASSWORD | Network User1 Password |
| 249 | 0x10e | 0x202f8204 | 0x20048588 | 0x1012d1c | 18 | - | NETWORK USER2 ID | Network User2 ID |
| 250 | 0x10f | 0x202f821c | 0x20048588 | 0x1012d1c | 18 | - | NETWORK USER2 PASSWORD | Network User2 Password |
| 251 | 0x110 | 0x202f8234 | 0x20048588 | 0x1012e1c | 18 | - | NETWORK RADIO NAME | Network Radio Name |
| 252 | 0x111 | 0x202f824c | 0x20048588 | 0x1012f1c | 18 | - | NTP SERVER ADDRESS | NTP Server Address |
| 253 | 0x112 | 0x202f8264 | 0x20048588 | 0x101321c | 32 | - | NAME | NAME: |
| 254 | 0x113 | 0x202f827c | 0x20048588 | 0x101321c | 32 | - | CALL SIGN | CALL SIGN: |
| 255 | 0x114 | 0x202f8294 | 0x20048588 | 0x101191c | 18 | - | ALLOWED CALL SIGN | Allowed Call Sign List |
| 256 | 0x115 | 0x202f82ac | 0x20048588 | 0x101311c | 29 | - | NAME | NAME: |
| 257 | 0x116 | 0x202f82c4 | 0x20048588 | 0x101311c | 29 | - | SUB NAME | SUB NAME: |
| 258 | 0x117 | 0x202f82dc | 0x20048588 | 0x101311c | 29 | - | CALL SIGN | CALL SIGN: |
| 259 | 0x118 | 0x202f82f4 | 0x20048588 | 0x101311c | 29 | - | GW CALL SIGN | GW CALL SIGN: |
| 260 | 0x119 | 0x202f830c | 0x20048588 | 0x101001c | 18 | - | GROUP NAME |  |
| 261 | 0x11a | 0x202f8324 | 0x20048588 | 0x101001c | 18 | - | DIRECT INPUT (UR) | Direct Input (UR) |
| 262 | 0x11b | 0x202f833c | 0x20048588 | 0x101001c | 18 | - | DIRECT INPUT (RPT) | Direct Input (RPT) |
| 263 | 0x11c | 0x202f8354 | 0x20048588 | 0x101ff1c | 18 | - | TX MESSAGE |  |
| 264 | 0x11d | 0x202f836c | 0x20048588 | 0x1012f1c | 18 | - | GATEWAY REPEATER (SERVER IP/DOMAIN) | Gateway Repeater (Server IP/Domain) |
| 265 | 0x11e | 0x202f8384 | 0x20048588 | 0x1012d1c | 18 | - | TERMINAL/AP CALL SIGN | Terminal/AP Call sign |
| 266 | 0x11f | 0x202f839c | 0x20048588 | 0x101001c | 18 | - | DIRECT INPUT | Direct Input |
| 267 | 0x120 | 0x202f83b4 | 0x20048588 | 0x101ff1c | 18 | - | GPS Message |  |
| 268 | 0x121 | 0x202f83cc | 0x20048588 | 0x101ff1c | 18 | - | Unproto Address |  |
| 269 | 0x122 | 0x202f83e4 | 0x20048588 | 0x1012e1c | 18 | - | Comment | Comment |
| 270 | 0x123 | 0x202f83fc | 0x20048588 | 0x1012d1c | 18 | - | Object Name | Object Name |
| 271 | 0x124 | 0x202f8414 | 0x20048588 | 0x1012e1c | 18 | - | Comment | Comment |
| 272 | 0x125 | 0x202f842c | 0x20048588 | 0x1012d1c | 18 | - | Item Name | Item Name |
| 273 | 0x126 | 0x202f8444 | 0x20048588 | 0x1012e1c | 18 | - | Comment | Comment |
| 274 | 0x127 | 0x202f845c | 0x20048588 | 0x1012e1c | 18 | - | Comment | Comment |
| 275 | 0x128 | 0x202f8474 | 0x20048588 | 0x101001c | 18 | - | GROUP NAME |  |
| 276 | 0x129 | 0x202f848c | 0x20048588 | 0x101331c | 30 | - | NAME | NAME: |
| 277 | 0x12a | 0x202f84a4 | 0x200483d0 | 0x101111d | 18 | - | DTMF MEMORY |  |
| 278 | 0x12b | 0x202f84bc | 0x200483d0 | 0x101001d | 18 | - | DTMF DIRECT INPUT |  |
| 279 | 0x12c | 0x202f84d4 | 0x20048588 | 0x1012e1c | 18 | - | Preset Name | Preset Name |

## 19. SQ6EMM v14: what changes in this subsystem

Compared region by region with E1.50 (`main.bin` of both builds, same load address) [C]:

| Table | v14 |
|---|---|
| dialogs, messages, action rows, popups, option strings, CI-V `1A 05` map, MULTI table, VDC5 tables, string pool | byte-identical |
| SET item table 0x202f967c | 12 bytes differ: items 48-50 (TX Delay 144M/430M/1200M) maximum raised from 5 to 13, so the option list grows from OFF..30 ms to OFF, 10, 15, 20, 25, 30, 40, 50, 75, 100, 150, 200, 250, 300 ms (new option strings in the appended area) |
| node table | moved from 0x202f6aac to **0x2030beb8** (over the old base-screen descriptor table) and extended to 291 nodes: node 280 (a second "Preset Name"), 281 TRANSVERTER (row label with icon byte 1), 282-289 TRV1..TRV8, 290 APPS (icon byte 7) |
| base screen descriptors | moved to **0x2040ad64** (appended area) |
| node screen descriptors | moved to **0x2040afb0** (appended area); the new nodes are class 16 lists with list index 0x3e and new entry hooks 0x2040e0e4 (TRANSVERTER, TRV1-8) and 0x2040db3c (APPS), which build their rows at run time |
| list index 0x203098b4 | entry 0 (SET root) now points to a new row list at 0x2040a634 with 14 rows: the 12 stock categories plus TRANSVERTER (screen 0x12e) and APPS (screen 0x137); entry 66 (SCOPE SET) points to 0x2040ee2c with 17 rows, adding a row whose id (0x49f7) is outside the 473-item SET table, so the code that draws it must special-case it [C for the bytes, I for the special case] |
| old node area 0x202f6aac.. | reused for 17 new action rows {0x2040daa0 + 8·n, 0, 0x10700, label buffer, label buffer}; the label pointers (0x202f7190, stride 0x20) are 32-byte RAM buffers filled at run time [C for the layout, I for the use: dynamic TRV/app rows] |
| option table for TX Delay (v14) | at 0x20306b14, a block that is all zero in E1.50 (padding between the SET table and the node area), 14 English + 14 Japanese pointers (Japanese = the same strings); the new strings "40ms".."300ms" are at 0x2040ad0f.. in the appended area [C, verifier] |
| code in the UI data region (v14) | 0x2030a094-0x2030a128, also former zero padding, holds patch code reached by `b` from 0x200eb06c: it maps TX Delay values 6..13 through byte/halfword tables at 0x2040d04a/0x2040d058. It belongs to the TX-delay patch (radio-core study), not to the UI, but a scan of the UI tables meets it [C for the location and caller, I for the role, verifier] |
| `ui_screen_desc` 0x200d7d80 and the other users of the moved tables | literals repointed (0x200d7d8c, 0x200d7d9c, 0x200d7de8, 0x200d7f7c, 0x200d9228 and the node-table users) [C] |

So SQ6EMM's menu additions use Icom's own framework: new nodes, new descriptors, a longer root
list, dynamic list builders. A tool that walks the menu tree must take the node and descriptor
table addresses from `ui_screen_desc` and the node-table literals rather than hard-coding the
E1.50 addresses [C].

## 20. Across the 31 official builds (census.py, census2.py)

| Build | SET items | Nodes | Messages | QUICK MENU popups |
|---|---|---|---|---|
| J1.02-1.06, E1.05-1.06 | 423 | 259 | 243 | 20 |
| 1.10-1.11 | 426 | 259 | 245 | 20 |
| 1.13 | 426 | 259 | 250 | 20 |
| 1.20-1.24 | 431 | 272 | 275 | 24 |
| 1.30 | 471 | 277 | 281 | 25 |
| 1.31-1.32 | 471 | 277 | 283 | 25 |
| J1.40-1.44 | 473 | 279 | 299 | 25 |
| 1.50 | 473 | 280 | 306 | 25 |

Counts come from shape scans (census.py) of each build. The verifier re-derived the SET table
base from the `civ_1a05_set_setitem` code and the descriptor bases from `ui_screen_desc` in
1.30-E, 1.44-J and 1.50-E: bases agree with census.py and a descriptor walk gives the same node
counts (277, 279, 280) [C for those three]; for builds before 1.30 the code pattern differs and
only the shape scan stands [I].

What each step added (labels compared as multisets) [C as recorded by the author; not re-run by
the verifier]:
- **1.10**: SET Home CH Beep, UDP Hole Punch, Save Form; messages for Sync to REF IN (10 MHz
  reference) and the first old-format save warning (1.00-1.06).
- **1.13**: messages SCREEN CAPTURE Completed, Overwrite?, Overwrite read-only file?, SAVING.
- **1.20**: SET PTT Port Function, RX Picture Indicator, Picture Size, Picture Quality; 13 nodes for
  Share Pictures (TX/RX picture view, RX picture, history, TX picture, block select, receiver,
  direct input); 25 picture/SD messages.
- **1.30**: 40 SET items: front-key and MIC-key customisation ([VOX/BK-IN], [AUTOTUNE/AFC],
  [TONE/RX>CS], [UP], [DN]), the preset-memory working set (Mode, Filter, Filter BW per band,
  Filter Type, USB levels, DATA MOD, SSB TX bandwidths, COMP, USB SEND/Keying, CI-V settings),
  Fixed Edges No.4 per band, and "Marker Position (FIX Type)" renamed to "(FIX Type/SCROLL
  Type)"; nodes FRONT KEY CUSTOMIZE, MIC KEY CUSTOMIZE, PRESET ×2, Preset Name.
- **1.31**: messages for setting-data conversion and the 1.30 save format.
- **1.40**: SET Repeater Monitor Timer (Japan) and one hidden item; nodes DV REPEATER MONITOR SET,
  Connection IP Address List; 16 repeater-monitor/connection messages.
- **1.50**: node REPEATER LIST (import options), messages for the repeater-list import options
  (keep SKIP / keep order) and the 1.40-1.44 save format.
- No SET item, node or message was ever removed; the only rename is the scope marker item [C].

The SET item index is therefore **not stable across builds**: items are inserted in the middle
(e.g. 1.30's front-key items sit at 74-78). The CI-V `1A 05` numbers stay stable because the
map at 0x202e8872 is rebuilt per build (new items get new numbers at the end: 0338-0351) [C for
the E1.50 map, I for older builds, which I did not dump].

## 21. Open questions

1. Image id → graphics-pack offset: no literal points into 0x0c000000-0x0c2675bc, so a directory
   must be built at run time or computed from the headers. Watch writes after `gfx_pack_load`
   on the emulator.
2. Base screens 1-3 and 6-0x14: which on-screen view each one is (scope, audio scope, voice TX,
   keyer, RTTY decode, recorder, DR, ...). A screenshot per `ui_open_base_screen` call on the
   emulator would settle it in minutes.
3. Layout set byte 0x20410b2a (values 0-2) and palette byte 0x20410b28 (0-1): confirm they follow
   Display Font and Display Type.
4. Format 1 images in the graphics pack: both formats are 4 bytes/pixel (verifier), so what
   distinguishes format 1 (channel order, premultiplied alpha)?
5. The per-band function table behind `1A 05` 0321-0337 (table 1): its base and record layout.
6. The level-parameter table at 0x2030aabc (MULTI parameters): full layout and the meaning of the
   widget-class and format bytes.
7. Byte 2 of the SET format word (0x0a, 0xc8, 0x32, 0x19, 0x7d, 0x14, 0x25, 0x64, 0x0e): scale
   class or display width?
8. The VDC5 layer set-up (how many graphics layers, pixel formats, frame buffer addresses) was not
   traced: the driver is linked whole, and its use is in 0x2011afc0 and NCGSYS frame memory.
9. The v14 SCOPE SET row with id 0x49f7: what SQ6EMM's code draws there (likely the
   "Scope dB/div" item named in SQ6EMM-REVIEW.md).
10. System Language vs Display Language: exactly which strings each one switches.
11. What `msg_lang_index` value 2 selects for the 22 callers that pass a third argument of 1
    (verifier).
12. The second condition (0x2021dc48/0x2021b68c) that greys DATA Function with an external
    gateway (verifier).

## 22. Cross-references (other subsystems)

- CI-V dispatcher and `1A 05` handlers belong to the CI-V study; the map in section 6 is offered
  to it.
- Settings blocks and EEPROM layout (0x202ebea4): settings/EEPROM study (fwdiff-a).
- Front-panel key scanning, MULTI counter and hold timing: front-panel.md / front-CPU study.
- Firmware update screens and dialogs 0x9d-0xa7: SD updater study.
- The graphics pack loader shares the slot marker logic with the bootloader study.
- Scope colour items (Waveform Color, FFT colours) feed the scope renderer study.
- REF Adjust (SET 88/89, 1A 05 0072/0073) and Sync to REF IN messages: reference-oscillator study.
- Share Pictures (SET 438-440, nodes 201-209, picture messages): DV data / picture study.


## 23. Verification (skeptic pass)

An independent pass re-disassembled the cited addresses in both images (own capstone linear
disassembly, own table readers; scripts in `scratch/fwstudy/03-ui-screens-strings-verify/`).
No emulator runs. Results per key claim:

| # | Claim | Verdict | Evidence checked |
|---|---|---|---|
| 1 | SET table 473 × 60 B at 0x202f967c | confirmed [C] | `rsb r2,r7,r7,lsl#4; add r5,r0,r2,lsl#2` at 0x200152e8; record 473 is not a record; item 172 Display Type var 0x20481599 default 0, 0..1, options A/B |
| 2 | 1A 05 map 0x202e8872, n 1..0x15f, table 1 = 0321-0337 | confirmed [C] | `cmp r0,#0x160` at 0x200151a4; table byte 1 exactly for 321-337; set/read handlers dispatch on it |
| 3 | 0046 "redirected" to SET item 57 | **overstated, corrected** | the substitution feeds only the availability check 0x20087f38; set/read paths re-read item 56 from the map; 56 and 57 share var 0x204811fd and range 0..2 |
| 4 | screen id = node + 0x15; 28-byte descriptors; +6 = child list | confirmed [C] | 0x200d7d80; 0x200d8d4c copies descriptor +6 to 0x20410734+4 and calls +8; 280 node descriptors end at 0x2030df88 |
| 5 | rows {kind,u16 id}; kinds 1/2/3 | confirmed [C] | switch at 0x20092b8c; 0x20091c68 subtracts 0x15 and indexes the node table ×24; 0x200909f8 indexes 0x202f242c ×20 |
| 6 | MENU fn 0x36 → screen 4, FUNCTION fn 0x22 → screen 5 | confirmed [C] | handler table records {0x22, 0x20076dc8}, {0x36, 0x200763d4}; key codes 0x0a/0x0b → 0x36/0x22 in 0x202f0050, matching front-panel.md; both call 0x200d9ab4 with 4/5 (at 0x20076410/0x20076df0, not at the function entries) |
| 7 | dialogs 279 × 16 B, messages 306 × 76 B | confirmed [C], one field corrected | indexing `lsl #4` and ×19×4; record 0x117 is garbage; **dlg_show's second argument selects a timeout, not an alternate message** (section 11 and `dlg_state` corrected) |
| 8 | dialog 0x9f → message 0x8e; row 0x8e +4 = 0x203172d0 | confirmed [C] | record bytes; bring-up gate 10 cites 0x203172d0 |
| 9 | popups 0x48 B, +1/+0x14/+0x44; 25 QUICK MENU; popup 82 "Edit Name" | confirmed [C] | 0x200b3950; table ends exactly at the node table; 25 titles counted |
| 10 | Renesas TxtRender / FreeType / R-GPVG 2.6.2 / libpng 1.6.12 / VDC5 | confirmed [C] | inline error strings in 0x2017d404, 0x2017ecb0, 0x2017c280, 0x2017b9e4, 0x2017bafc; "R-GPVG 2.6.2/" text starts at 0x2025dc50 (the claim's 0x2025dc4e is two bytes early); libpng 1.6.12 at 0x20182b01 |
| 11 | pack → SDRAM 0x0c000000, slot by marker, 541 images | confirmed [C], one detail corrected | 0x20068364; 12 uses of 0x0c2675c0; pack size 0x2675bc; 541 headers; **format 1 is 4 bytes/pixel, not 1** (section 2 corrected) |
| 12 | two 78-entry palettes; three layout sets; 14-byte rects | confirmed [C] | 0x2011f7e0 `cmp r1,#0x4e`; 0x2011f824 ×7×2; 7 of 10 palette calls load 0x20410b28, all 33 rect calls load 0x20410b2a |
| 13 | touch zones 10 B, first hit wins; dialog zones 0x203114d0 | confirmed [C] | 0x200eee70 walks an array of *pointers* to zone records; 0x200efc74 indexes by (buttons−1)×8 |
| 14 | EN/JP only | confirmed with a note [C] | Display Language options English/Japanese; `msg_lang_index` can return 2 for 22 callers (meaning [U], note added) |
| 15 | disabled-row rules | confirmed with corrections | DATA Function needs a second condition (0x2021b68c); preset list is 442-446 + 458, not 447 |
| 16 | v14 node table at 0x2030beb8, descriptors 0x2040ad64/0x2040afb0, TRANSVERTER/APPS in root list | confirmed [C] | v14 0x200d7d80 literals; 26 node-table literals repointed; root list 0x2040a634 has 14 rows ending 0x12e, 0x137 |
| 17 | v14 TX Delay 5 → 13; other UI tables identical | confirmed [C] | 12-byte diff in items 48-50; dialogs/messages/actions/popups/1A05 map/MULTI 0-byte diff; added: the new option table and some patch code sit in former zero padding inside the UI data area (section 19) |
| 18 | census 423→473 etc. | confirmed for 1.30, 1.44, 1.50 [C]; older builds [I] | code-derived bases and descriptor walks match census.py for three builds |
| 19 | FUNCTION → MULTI lists NB 9-11, NR 12, NOTCH 13-14, VOX 15-18, BKIN 19 | lists confirmed [C]; **base corrected** | the table is 0x2030a8c0 (8-byte records), the five button lists are its entries 10-14; MULTI items table is 0x2030a940 (JSON had 0x2030a950) |

Random sample of JSON functions (18 table-derived names plus 12 others): every table-derived
name pointed at the address the table holds (dialog 0xf4 +8, popups 33/47/48/203, SET item
327 callback, nodes 102/184, action rows 14/61/63, descriptors of screens 0x87, 0x95, 0xc5,
0xc6, 0xd3, 0xe2, 0x120), and the labels agree. Also checked: `gdw_startup`, `gdw_shutdown`,
`gdw_swap_buffers`, `gdw_create_pbuffer_surface`, `TxtRender_FT2_Init`, `TxtRender_VG_Glyph`
(by their error strings), `ui_open_base_screen`, `keyfn_open_screen3` (fn 0x4e → screen 3),
`touch_read_xy`, `touch_hit_dialog`, `key_func_handler_lookup`, `gfx_pack_load`.
Table layouts checked: SET item, node, screen descriptor, dialog, message, popup, action row,
1A 05 entry, touch zone, MULTI item.

Changes made:
- Section 2: format-1 images are 4 bytes/pixel.
- Section 3: 0x200d5320 serves 79 node screens (76 class 16), not 75.
- Section 4: DATA Function condition; preset items 442-446 and 458 (not 447).
- Section 6: the 0046 switch affects only the availability check; the lookup returns the map
  index; table-1 entries skip the check.
- Section 10: FUNCTION → MULTI table base 0x2030a8c0 and record shape.
- Section 11: dlg_show's second argument; `msg_lang_index` can return 2.
- Section 19: v14 option table at 0x20306b14 and patch code at 0x2030a094 in former padding.
- Section 20: which census counts were cross-checked against code.
- JSON: roles of `civ_1a05_item_lookup`, `dlg_show`, `scr_enter_list`, `msg_lang_index`,
  `menu_setitem_is_disabled`; `dlg_state` +2; `gfx_pack_sdram`; data entries moved to
  0x2030a8c0 (`multi_list_table`) and 0x2030a940; added `setitem_is_unavailable` 0x20087f38 [I];
  267 entries whose names were shared by more than one address (label-derived, e.g. the action
  row handlers named after "<<Move End>>") got an address suffix so names are unique.

Not re-checked (left as written): the full menu-tree dump (section 7), every SET row of
section 8, the per-dialog caller lists in section 15, the "nothing ever removed" multiset
comparison across builds, the VDC5 range and FreeType module list, and the v14 SCOPE SET row
0x49f7 (the bytes are as stated; what draws it is still open).

<!-- synthesis-notes:start -->
## Synthesis notes (15, cross-study)

Added by the synthesis pass. See README.md for the whole-firmware view.

**Incoming cross-references**
- 02-interrupts-drivers: VDC5 driver tables 0x20313894/0x20313ac0/0x20314500, OpenVG ISR 0x20181ae8 (GIC 130-133).
- 04-civ: the screen attribute table 0x2030e7a0[screen id 0x2041073c] and the modal flag 0x20410652 decide CI-V busy-block (civ_set_busy_check 0x2000f6c4).
- 06-radio-core: close-screen helpers 0x200d9680..0x200d97d4 via 0x200d9578; redraw flag 0x204105fd bit6 and its consumer 0x200824c0.
- 07-audio-dsp: audio-scope/RTTY drawing 0x20055aa8, TX meter draw 0x20099dc8, screen id getter 0x200315e8 (0x0e = RTTY DECODE).
- 08-hw-links-fpga-subcpu: the waterfall/scope draws from scope_trace_convert output; meter display builder 0x20099f84.
- 09-dstar-dvdsp: D-PRS/GPS/CSV field-name dictionary 0x203df6a8..0x203dfab8.
- 11-storage-update: SD menu UI 0x200da000-0x200e0400; popup ids 0x62, 0x94, 0x9d-0xa7; screen-change function 0x200d9090 (40 callers, hooked by v14).
- 12-front-usb-io: screen ids 0x5c/0x5f-0x62 in 0x2047f042; the soft-key table 0x2030b784 holds a hidden 5-step sequence (functions 0x1c3-0x1c7).
- 13-v14-icap: big-frequency renderer 0x2013ed28..0x2014c308, glyph lookup 0x2011f824, text draw 0x20120460, keypad 0x200495ec.
- 14-misc-protection-power: service "- ADJUST -" menu 0x2014d768.

**Open questions answered elsewhere**
- v14 SCOPE SET row 0x49f7: 13-v14-icap lists Scope dB/div among v14's compiled-in features [I link].

**Conflicts noted**
- 0x20081e68: 06-radio-core treats it as a redraw consumer, while 14-misc-protection-power calls it FRONT CHECK MODE. Unresolved.
<!-- synthesis-notes:end -->
