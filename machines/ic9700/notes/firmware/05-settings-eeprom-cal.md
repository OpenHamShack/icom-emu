# 05 - Settings, EEPROM and calibration (IC-9700 main CPU, E1.50 and v14)

Static study of the main image E1.50 (base 0x20005000, ARM), with SQ6EMM's v14 compared and
all 31 official releases checked where noted. Tags: **[C]** confirmed (code read, or an
emulator-made EEPROM image agrees), **[I]** inferred, **[U]** unknown. "L" below means the
firmware's *logical* EEPROM address (0x00000-0x3ffff); bring-up gate 22 gives the mapping to
the two GT24C1024 chips. Private machine-readable output:
`private/ic9700/re/05-settings-eeprom-cal.json` (216 functions, 546 data items,
including every SET-menu field). Scratch scripts: `scratch/fwstudy/05-settings-eeprom-cal/`
(`menutab.py`, `civ1a05.py`, `eebases.py`, `gen.py`).

## 1. Overview

- Everything persistent lives in one 256 KiB logical EEPROM space. Nothing persistent is on the
  SD card except the user's own exports (settings saves, CSV lists, logs, captures). Memory
  channels, satellite memories, repeater list, call-sign and GPS memories are all in EEPROM [C].
- Settings are five RAM blocks, each shadowed. A main-loop differ writes back only the bytes
  that changed, 32 bytes at a time. A sixth record, the operating state (VFOs and so on), is
  wear-levelled over eight EEPROM slots [C].
- The calibration ("adjustment") record is 206 bytes at L 0x3fd00. It is written only by the
  hidden adjust mode, or from a firmware default table when the EEPROM is found unformatted.
  Neither All Reset nor Partial Reset touches it [C].
- Integrity rests on markers rather than checksums. There is a 16-byte settings signature at
  0x3fcc0, a clone-format marker at 0x3a6f0, a format byte at 0x3315b and a 128-byte "Chip2"
  marker at 0x3ff80. Reset paths invalidate the signature first, so a power cut during a reset
  repeats the reset [C].
- The SET menu is table driven. One 60-byte descriptor per item gives the variable, size,
  default, min, max, handler and label. CI-V `1A 05` is a second table that points into it.
  The defaults applied by a reset come from the same descriptors [C].

## 2. Access layer

| Path | Function | How | Tag |
|---|---|---|---|
| Synchronous read (136 callers) | `eeprom_read` 0x20051ce4 | bit-bang on P1_0/P1_1 (PMC switched by 0x20051c68, restored by 0x2004fc54); <=64-byte pieces, never crossing a 64-byte block | [C] |
| Synchronous read via RIIC (60 callers) | `eeprom_read_riic` 0x200520c8 | RIIC0 (0xfcfee000), same piece rule | [C] |
| Write (121 callers) | `eeprom_write` 0x20051e04 | one interrupt-driven RIIC0 transfer per <=64-byte piece (0x2004f454), the caller sleeps until it completes, so it is blocking rather than queued (verifier); then sets the chip's busy timer 0x20410838[bit 6 of L]=5 | [C] |
| Idle test | `eeprom_is_idle` 0x20051f20 | all four busy timers zero, or every chip touched by the range is idle | [C] |
| Async request | 0x20427130 `{u8 state(1 read, 2 write), L, buf, n}` serviced by 0x20052008 from the main loop | | [C] |
| Address map | `eeprom_logical_to_phys` 0x2004fc38 | `phys = ((L>>6)&1)<<17 \| (L>>7)<<6 \| (L&0x3f)`; chip = bit 6 of L (0x2004fc30) | [C] |

Because of the 64-byte interleave, consecutive 64-byte logical blocks alternate between the
two chip pairs, so a logical record larger than 64 bytes is split across both chips.
"Chip2" in the marker name therefore does not mean "the second physical part" [I].

## 3. Call graph of the main paths

```
power-on  boot_settings_init 0x2006b068
  |- sig_check_chip2_marker 0x20067fc4 --(blank chip)--> sig_invalidate, dest_set_default 0x20084508,
  |                                       cal_load_factory_defaults 0x20008370, cal_save(1) 0x20007558,
  |                                       sig_write_chip2_marker 0x20067f50
  |- cal_load(1) 0x2000657c            (L 0x3fd00 -> shadow 0x204119f2 -> work 0x20482d23)
  |- mac_load 0x2006afd8               (0x3fce0 marker ? 0x3fcd0 : 00:90:C7:FF:FF:FF)
  |- settings_load_all 0x200428d0      (5 blocks -> RAM and shadow)
  |- wearlevel_load 0x20053b38         (slot 0x3fc80 -> 0x20482a55)
  |- settings_probe_old_layout 0x20068224 -> settings_upconv_probe 0x2005b494
  |      match? -> ...UI init... -> settings_upconvert_and_commit 0x2006824c
  |                  -> settings_upconv_run 0x2005b524 (load old image to SDRAM, chain converters)
  |                  -> sig_invalidate, settings_upconv_commit 0x2005b34c, clone marker, signature
  |- dest_boot_check 0x20084c00 --1--> settings_all_reset 0x2006a090
  |- boot_reset_keycombo 0x2006af8c --1--> all reset
  |- sig_check 0x20068014 --!=0--> all reset
  |- mem_format_check 0x2002421c (0x3315b==7) --!=0--> all reset
  |- sig_check_clone_marker 0x20068178 --!=0--> all reset
  |- boot_reset_request_stub 0x2006af84 (always 0; would also lead to partial reset)
  |- sig_is_partial 0x200680e0 ==0 --> journals_recover(0), settings_partial_reset 0x2006a068   (finish an interrupted one)
  |- sig_is_vfo_reset 0x2006812c ==0 --> journals_recover(0), settings_vfo_reset 0x2006af68
  '- else eeprom_journals_recover(1) 0x2002ff04

main loop 0x200b8c74 (each pass, unless 0x20057d04() busy)
  |- settings_diff_step 0x200429b4    (one 32-byte chunk per tick-slot; writes the differing span)
  |- wearlevel_save_step 0x20053c34
  |- mac_commit 0x20053ac8
  '- eeprom_async_service 0x20052008

power-off 0x2006b984 / 0x20068f54 / 0x2006bdf0 -> eeprom_flush_all(1) 0x20052090
  -> eeprom_async_drain, settings_flush_all 0x20042acc, wearlevel_flush_all 0x20053e04,
     clock_backup_save 0x20051e94;   power_flags_save 0x20068d24 (L 0x3fb40)

reset requests: menu (pointer-called 0x2008e35c / 0x2008e300) or CI-V 1A D0/E0/E1/E2
  -> system_request_restart(mode) 0x2006c2f0 -> 0x20410669
  -> system_restart_dispatch 0x2006a0c8:
       1/0xa adjust mode | 2, 0xb reload from EEPROM | 3 all reset | 5 partial reset | 6..9 test sequences
settings_all_reset 0x2006a090:  sig_invalidate -> settings_load_defaults(1,0) 0x20069cd4 -> flush
                                 -> wearlevel flush -> clone marker -> signature -> journals clear
settings_partial_reset 0x2006a068: "Partial" mark -> settings_load_defaults(1,1) -> flush -> wearlevel flush -> signature -> journals clear
settings_load_defaults -> menu_defaults_apply_all 0x20087c78 -> menu_default_apply 0x2008778c (x473)
                       -> ~60 subsystem default initialisers (memories etc. only when full && !partial)
```

## 4. Complete EEPROM map (logical addresses)

| L start | Size | Content | Tag |
|---|---|---|---|
| 0x00000 | 3 x 0x1627 | **Memory channels**, 3 bands (144 at 0x0000, 430 at 0x1627, 1200 at 0x2c4e), 107 records x 53 B per band: 0x25 B channel data, then 0x10 B name (`mem_ch_eeprom_addr` 0x20085f80). 107 = 99 + 6 scan edges + 2 call channels [I] | [C] layout, [I] 107 split |
| 0x04275 | 99 x 0x58 | **Satellite memories** (0x200ccff4 reads 0x58 B at 0x4275+n*0x58) | [I] |
| 0x0647d | 5 x 0x2e, then 0x06563 5 x 0x1b | **Preset memories** (Function > Preset; 0x200ad254). A working/edit copy follows at 0x65ea (0x2e), 0x6618 (0x1b), 0x6633 (0xa), 0x663d (3), 0x6640 (1) | [I] |
| 0x0687d | 2500 x 0x37 | **Repeater list** entries (0x200c9fc8; count 0x9c4). Read in halves of 0x10c8e via RIIC by 0x2002e2b0 | [C] |
| 0x28199 | 2500 x 7 | repeater-list auxiliary bytes (read 0x445c by 0x2002e2d0) | [I] |
| 0x2c5f5 | 50 x 16 | repeater group names | [I] |
| 0x2c915 | 6 x 12 | MY call sign memories (0x20208188) | [I] |
| 0x2c95d | 300 x 8 | UR (your) call sign memories | [I] |
| 0x2d2bd | 300 x 16 | names for those 300 call signs | [I] |
| 0x2e57d-0x307d2 | ~8.8 KB | DV region (addresses from 0x2e5af computed by 0x20052264: histories/logs) | [U] |
| 0x307d3 | 300 x 0x22 | **GPS memories** | [I] |
| 0x32fab | 26 x 16 | GPS memory group names (A-Z) | [I] |
| 0x3314b | 16 | 16-character text, default 16 spaces, read masked to 7 bit (0x200234f8) | [C] layout, [U] meaning |
| 0x3315b | 1 | **memory/layout format byte = 7**; anything else forces All Reset | [C] |
| 0x3315c | 0x24 | pre-block header read by the layout loaders | [I] |
| 0x33180 | 0x8ec | settings block 0 | [C] |
| 0x33a80 | 0x4f1 | settings block 1 | [C] |
| 0x33f80 | 0xe57 | settings block 2 (SET menu; field map in 5.3) | [C] |
| 0x34e00 | 0xa53 | settings block 3 (memory bitmaps, call-channel records) | [C] |
| 0x35853-0x371ff | | unused in the 1.31+ layouts (block 5 moved out of here in 1.31) | [I] |
| 0x37200 | 0x1c89 | settings block 4 (repeater-list order table, APRS/GPS TX settings) | [C] |
| 0x38ec0 | 8 x 0x300 | **wear-levelled operating record**, 0x2d0 used per slot | [C] |
| 0x3a6c0-0x3a6ef | | end of the clone area | [I] |
| 0x3a6f0 | 16 | clone-format marker `IcomCloneFormat3` | [C] |
| 0x3e000 | 0x80 | **v14 only**: SQ6EMM's ICAP/app record (unused by stock) | [C] |
| 0x3fb40 | 2 | power flags (bit 7 of byte 0: the radio was on; auto power-on after a watchdog reset) | [C] |
| 0x3fb42 | 1 (written as 4) | DV "Digital Carrier Sense" (menu item 325 keeps its value here, not in a block) | [I] |
| 0x3fb43 / 44 / 45 | 1 each | bulk-write journals: repeater list / call-sign memories / GPS memories | [C] |
| 0x3fb46 | 10 | clock backup A (9 bytes + byte sum) | [I] |
| 0x3fb50 | 11 | clock backup B (10 bytes + byte sum) | [I] |
| 0x3fc80 | 1 | wear-level slot index 0..7 | [C] |
| 0x3fc81 | 4 | **destination record** (region code bytes) | [C] |
| 0x3fcc0 | 16 | **settings signature** `SX3913 V5.41-E00` (E) / `-J00` | [C] |
| 0x3fcd0 | 6 | MAC address | [C] |
| 0x3fce0 | 16 | MAC-valid marker `SX3913 V0.00-000` | [C] |
| 0x3fd00 | 0xce | **calibration (adjustment) record** | [C] |
| 0x3ff80 | 128 | EEPROM format marker `SX3913 V0.9P-000Chip2` + spaces | [C] |

Cross-check [C]: the emulator-made seed `private/ic9700/eeprom-net/seed0-3.bin`,
decoded with the mapping above, has the signature, Chip2 marker, clone marker, format byte 7,
slot index 1, journals 0, the text field all spaces, an unprogrammed MAC, and a calibration
record byte-identical to the firmware default table.

A `Chip1` variant of the marker string sits next to the Chip2 one (0x202efedc), but no code
references it, and nothing reads L 0x1ff80 [C, static].

## 5. Settings blocks

### 5.1 Table and mechanism

`settings_block_table` 0x202ebea4, five 16-byte entries `{ram, shadow, eeprom, size}` [C]:

| # | RAM | Shadow | EEPROM | Size | Content (from the users found) |
|---|---|---|---|---|---|
| 0 | 0x2047e745 | 0x20422c04 | 0x33180 | 0x8ec | not mapped by any menu table; holds e.g. a 0x5a-byte record at L 0x3341a, which 0x2000abb8 also reads and writes directly [U] |
| 1 | 0x2047f031 | 0x204234f0 | 0x33a80 | 0x4f1 | operating flags: +1 bit 3 = SUB band selected, +2*range+0x6d = scope REF per span range (calib agent), +0x2c1..0x2c5 = SD-load "keep" options [I] |
| 2 | 0x204811ab | 0x204239e1 | 0x33f80 | 0xe57 | the SET menu (5.3) and the level/parameter table (5.4) [C] |
| 3 | 0x20482002 | 0x20424838 | 0x34e00 | 0xa53 | per band (stride 0x23c): memory **blank** bitmap at +0x384 (bit set = channel empty; verifier corrected from "written"), skip flags at +0x392, plus 73-byte records at +0x1c2 (call channels?) [I] |
| 4 | 0x2047f522 | 0x2042528b | 0x37200 | 0x1c89 | +3: 2500-entry u16 repeater order table (0x1388 B); APRS/GPS-TX menu fields 0x38c9d..0x38e88; repeater group tables at 0x3858b (0x64) and 0x385ef (0x139) [C] |

Loader `settings_load_all` 0x200428d0 reads each block into RAM in 32-byte pieces, copies it to
the shadow, clears the force bit, and computes the throttle [C].

Differ `settings_diff_step` 0x200429b4 [C]:
- state 0x204101bc: `[0]` current block, `[1]` bit 7 = force (flush), `[2]` ticks per chunk, `[4]` u16 offset.
- If not forced, it waits until the tick counter (0x204aeeb4+4) reaches `ticks_per_chunk` and the
  EEPROM is idle for the chunk.
- It then compares one 32-byte chunk of RAM against the shadow, using `mem_diff_span`
  0x20108880 to trim equal bytes at both ends. Only the differing span is copied to the shadow
  and written.
- It moves to the next chunk, then wraps to the next block.
- `ticks_per_chunk = 650 / total_chunks`, where total = 72+40+115+83+229 = 539 chunks, so it is
  1 [C]. A full pass is therefore 539 differ calls. The "about 30 s lazy write" seen in bring-up
  matches this cadence [I].
- `settings_flush_all` 0x20042acc sets the force bit and loops until a whole pass is done [C].

### 5.2 Menu item descriptor (60 bytes, table 0x202f967c, 473 items, index 0..0x1d8) [C]

| Off | Type | Meaning |
|---|---|---|
| +0x00 | u32 | variable address (0 for display-only rows such as Date/Time) |
| +0x04 | u8 | size in bytes (1, 2, 4, or 0x0f/0x10/0x14/0x1c/0x2b/0x40 for strings) |
| +0x05 | u8 | menu group/page (0x00 tone control, 0x01 function, 0x02 connectors, 0x03 network, 0x04 display, 0x05 time, 0x06 SD, 0x07 voice REC, 0x09 scope, 0x0a audio scope, 0x0b scan, 0x0c voice TX, 0x0d QSO number, 0x0e keyer, 0x0f RTTY decode, 0x12 DTMF, 0x13 filter, 0x16-0x17 DV, 0x18 log, 0x19 near repeater, 0x1a GPS/APRS, 0x1b GPS info, 0x1c gateway, 0x1d picture, 0x1e preset edit) [I from labels] |
| +0x06 | u8 | display width or step class (0x0a, 0x0e, 0x14, 0x19, 0x25, 0x32, 0x64, 0x7d, 0xc8) [U] |
| +0x08 | u32 | default (for strings: pointer to the default text) |
| +0x0c | s32 | min (signed, e.g. UTC offset -168 shown as 65368) |
| +0x10 | s32 | max |
| +0x14 | fn | value/format handler (0x200e4138 generic; 0x200e4344 scope edge frequency, ...) |
| +0x18 | u32 | widget/layout code (byte 2 = sub-index for multi-part items) |
| +0x1c | u32 | 0x01010106 for most |
| +0x24 | char* | long label; +0x28 short label; +0x30/+0x34 choice-text or help pointers |

`menu_default_apply` 0x2008778c writes `default` to the variable. With `partial` set it
skips the REF Adjust pair (items 88/89), the network items 0x8b-0x9d and some others, so a
Partial Reset keeps them. (Verifier: the full partial-skip list is 0x58, 0x59, 0x8b-0xaa,
0x15a, 0x162, 0x170-0x173, 0x1a6 and 0xe5-0xfc. Not every item takes its descriptor default:
on a full reset items 88/89 (REF Adjust) are set from the **calibration** bytes +0x93/+0xcd
(0x20087910-0x20087958), so the user REF Adjust is re-seeded from the factory REF OSC 1/2 and
the descriptor's 128 is never applied; items 0xe5-0xfc go through 0x2008519c, and 0xcd, 0x162,
0x163, 0x166-0x169, 0x17e, 0x181, 0x18e, 0x191 and 0x19b have their own initialisers [C].) Items 0x38 and 0x39 (two versions of Auto Repeater) apply depending
on bit 1 of destination byte 0x204103ef[2] [C].

### 5.3 Block 2 field map: every SET-menu item

Generated from the descriptor table. *EEPROM* = L address (block 2 RAM 0x204811ab maps to
0x33f80, block 4 RAM 0x2047f522 maps to 0x37200). *1A 05* = the CI-V item number(s) that
reach it. Rows with RAM outside the blocks are not saved by the block differ: 0x204106xx are
live values, 0x204793xx are the Preset edit buffer, 0x20465bxx the GPS position display.
Continuation rows are the second, third or fourth byte of a multi-part item (HPF/LPF pairs,
RGB colours, IP octets, edge low/high). All [C] (descriptor read); meanings are the firmware's
own labels.

| Item | RAM | EEPROM | Size | Label | Default | Range | 1A 05 |
|---|---|---|---|---|---|---|---|
| 0 | 0x204811c1 | 0x33f96 | 1 | SSB RX HPF/LPF | 0 | 0..20 | 0001 |
| 1 | 0x204811c8 | 0x33f9d | 1 | SSB RX HPF/LPF | 25 | 5..25 |  |
| 2 | 0x204811b3 | 0x33f88 | 1 | SSB RX Bass | 5 | 0..10 | 0002 |
| 3 | 0x204811ba | 0x33f8f | 1 | SSB RX Treble | 5 | 0..10 | 0003 |
| 4 | 0x204811c2 | 0x33f97 | 1 | AM RX HPF/LPF | 0 | 0..20 | 0004 |
| 5 | 0x204811c9 | 0x33f9e | 1 | AM RX HPF/LPF | 25 | 5..25 |  |
| 6 | 0x204811b4 | 0x33f89 | 1 | AM RX Bass | 5 | 0..10 | 0005 |
| 7 | 0x204811bb | 0x33f90 | 1 | AM RX Treble | 5 | 0..10 | 0006 |
| 8 | 0x204811c3 | 0x33f98 | 1 | FM RX HPF/LPF | 0 | 0..20 | 0007 |
| 9 | 0x204811ca | 0x33f9f | 1 | FM RX HPF/LPF | 25 | 5..25 |  |
| 10 | 0x204811b5 | 0x33f8a | 1 | FM RX Bass | 5 | 0..10 | 0008 |
| 11 | 0x204811bc | 0x33f91 | 1 | FM RX Treble | 5 | 0..10 | 0009 |
| 12 | 0x204811c4 | 0x33f99 | 1 | DV RX HPF/LPF | 0 | 0..20 | 0010 |
| 13 | 0x204811cb | 0x33fa0 | 1 | DV RX HPF/LPF | 25 | 5..25 |  |
| 14 | 0x204811b6 | 0x33f8b | 1 | DV RX Bass | 5 | 0..10 | 0011 |
| 15 | 0x204811bd | 0x33f92 | 1 | DV RX Treble | 5 | 0..10 | 0012 |
| 16 | 0x204811c5 | 0x33f9a | 1 | CW RX HPF/LPF | 0 | 0..20 | 0013 |
| 17 | 0x204811cc | 0x33fa1 | 1 | CW RX HPF/LPF | 25 | 5..25 |  |
| 18 | 0x204811c6 | 0x33f9b | 1 | RTTY RX HPF/LPF | 0 | 0..20 | 0014 |
| 19 | 0x204811cd | 0x33fa2 | 1 | RTTY RX HPF/LPF | 25 | 5..25 |  |
| 20 | 0x204811ab | 0x33f80 | 1 | SSB TX Bass | 5 | 0..10 | 0015 |
| 21 | 0x204811af | 0x33f84 | 1 | SSB TX Treble | 5 | 0..10 | 0016 |
| 22 | 0x204811cf | 0x33fa4 | 1 | SSB TBW (WIDE) | 0 | 0..3 | 0017 |
| 23 | 0x204811d0 | 0x33fa5 | 1 | SSB TBW (WIDE) | 3 | 0..3 |  |
| 24 | 0x204811d1 | 0x33fa6 | 1 | SSB TBW (MID) | 2 | 0..3 | 0018 |
| 25 | 0x204811d2 | 0x33fa7 | 1 | SSB TBW (MID) | 1 | 0..3 |  |
| 26 | 0x204811d3 | 0x33fa8 | 1 | SSB TBW (NAR) | 3 | 0..3 | 0019 |
| 27 | 0x204811d4 | 0x33fa9 | 1 | SSB TBW (NAR) | 0 | 0..3 |  |
| 28 | 0x204811d5 | 0x33faa | 1 | SSB-D TBW | 2 | 0..3 | 0020 |
| 29 | 0x204811d6 | 0x33fab | 1 | SSB-D TBW | 1 | 0..3 |  |
| 30 | 0x204811ac | 0x33f81 | 1 | AM TX Bass | 5 | 0..10 | 0021 |
| 31 | 0x204811b0 | 0x33f85 | 1 | AM TX Treble | 5 | 0..10 | 0022 |
| 32 | 0x204811ad | 0x33f82 | 1 | FM TX Bass | 5 | 0..10 | 0023 |
| 33 | 0x204811b1 | 0x33f86 | 1 | FM TX Treble | 5 | 0..10 | 0024 |
| 34 | 0x204811ae | 0x33f83 | 1 | DV TX Bass | 5 | 0..10 | 0025 |
| 35 | 0x204811b2 | 0x33f87 | 1 | DV TX Treble | 5 | 0..10 | 0026 |
| 36 | 0x204811d7 | 0x33fac | 1 | Beep Level | 128 | 0..255 | 0027 |
| 37 | 0x204811d8 | 0x33fad | 1 | Beep Level Limit | 1 | 0..1 | 0028 |
| 38 | 0x204811d9 | 0x33fae | 1 | Beep (Confirmation) | 1 | 0..1 | 0029 |
| 39 | 0x204811da | 0x33faf | 1 | Home CH Beep | 1 | 0..1 | 0340 |
| 40 | 0x204811ef | 0x33fc4 | 1 | Band Edge Beep | 1 | 0..3 | 0030 |
| 41 | 0x204811f0 | 0x33fc5 | 1 | Beep Sound (MAIN) | 100 | 50..200 | 0031 |
| 42 | 0x204811f1 | 0x33fc6 | 1 | Beep Sound (SUB) | 100 | 50..200 | 0032 |
| 43 | 0x20481227 | 0x33ffc | 1 | Speaker/Phones | 0 | 0..1 | 0033 |
| 44 | 0x20481228 | 0x33ffd | 1 | USB | 0 | 0..1 | 0034 |
| 45 | 0x20481229 | 0x33ffe | 1 | LAN | 0 | 0..1 | 0035 |
| 46 | 0x204811f2 | 0x33fc7 | 1 | RF/SQL Control | 2 | 0..2 | 0036 |
| 47 | 0x204811f3 | 0x33fc8 | 1 | FM/DV Center Error | 1 | 0..1 | 0037 |
| 48 | 0x204811f4 | 0x33fc9 | 1 | TX Delay (144M) | 0 | 0..5 | 0038 |
| 49 | 0x204811f5 | 0x33fca | 1 | TX Delay (430M) | 0 | 0..5 | 0039 |
| 50 | 0x204811f6 | 0x33fcb | 1 | TX Delay (1200M) | 0 | 0..5 | 0040 |
| 51 | 0x204811f7 | 0x33fcc | 1 | Time-Out Timer | 0 | 0..5 | 0041 |
| 52 | 0x204811f8 | 0x33fcd | 1 | PTT Lock | 0 | 0..1 | 0042 |
| 53 | 0x204811f9 | 0x33fce | 1 | Quick SPLIT | 1 | 0..1 | 0043 |
| 54 | 0x204811fa | 0x33fcf | 2 | (continuation) | 0 | 55537..9999 | 0044 |
| 55 | 0x204811fc | 0x33fd1 | 1 | SPLIT LOCK | 0 | 0..1 | 0045 |
| 56 | 0x204811fd | 0x33fd2 | 1 | Auto Repeater | 1 | 0..2 | 0046 |
| 57 | 0x204811fd | 0x33fd2 | 1 | Auto Repeater | 2 | 0..2 |  |
| 58 | 0x204811fe | 0x33fd3 | 1 | RTTY Mark Frequency | 2 | 0..2 | 0047 |
| 59 | 0x204811ff | 0x33fd4 | 1 | RTTY Shift Width | 0 | 0..2 | 0048 |
| 60 | 0x20481200 | 0x33fd5 | 1 | RTTY Keying Polarity | 0 | 0..1 | 0049 |
| 61 | 0x20481201 | 0x33fd6 | 1 | SPEECH Language | 0 | 0..1 | 0050 |
| 62 | 0x20481202 | 0x33fd7 | 1 | Alphabet | 0 | 0..1 | 0051 |
| 63 | 0x20481203 | 0x33fd8 | 1 | SPEECH Speed | 1 | 0..1 | 0052 |
| 64 | 0x20481204 | 0x33fd9 | 1 | RX Call Sign SPEECH | 1 | 0..2 | 0053 |
| 65 | 0x20481205 | 0x33fda | 1 | RX>CS SPEECH | 1 | 0..1 | 0054 |
| 66 | 0x20481206 | 0x33fdb | 1 | S-Level SPEECH | 1 | 0..1 | 0055 |
| 67 | 0x20481207 | 0x33fdc | 1 | MODE SPEECH | 0 | 0..1 | 0056 |
| 68 | 0x20481208 | 0x33fdd | 1 | SPEECH Level | 128 | 0..255 | 0057 |
| 69 | 0x20481209 | 0x33fde | 1 | [SPEECH/LOCK] Switch | 0 | 0..1 | 0058 |
| 70 | 0x2048120a | 0x33fdf | 1 | Lock Function | 0 | 0..1 | 0059 |
| 71 | 0x2048120b | 0x33fe0 | 1 | Memo Pad Quantity | 0 | 0..1 | 0060 |
| 72 | 0x2048120c | 0x33fe1 | 1 | MAIN DIAL Auto TS | 2 | 0..2 | 0061 |
| 73 | 0x2048120d | 0x33fe2 | 1 | MIC Up/Down Speed | 1 | 0..1 | 0062 |
| 74 | 0x2048121d | 0x33ff2 | 1 | [VOX/BK-IN] Key | 0 | 0..8 | 0343 |
| 75 | 0x2048121e | 0x33ff3 | 1 | [AUTOTUNE/AFC] Key | 0 | 0..14 | 0344 |
| 76 | 0x2048121f | 0x33ff4 | 1 | [TONE/RX>CS] Key | 1 | 0..5 | 0345 |
| 77 | 0x20481220 | 0x33ff5 | 1 | [UP] Key | 3 | 0..27 | 0346 |
| 78 | 0x20481221 | 0x33ff6 | 1 | [DN] Key | 4 | 0..27 | 0347 |
| 79 | 0x2048120e | 0x33fe3 | 1 | AFC Limit | 1 | 0..1 | 0063 |
| 80 | 0x2048120f | 0x33fe4 | 1 | [NOTCH] Switch (SSB) | 2 | 0..2 | 0064 |
| 81 | 0x20481210 | 0x33fe5 | 1 | [NOTCH] Switch (AM) | 2 | 0..2 | 0065 |
| 82 | 0x20481211 | 0x33fe6 | 1 | SSB/CW Synchronous Tuning | 0 | 0..1 | 0066 |
| 83 | 0x20481212 | 0x33fe7 | 1 | CW Normal Side | 1 | 0..1 | 0067 |
| 84 | 0x20481218 | 0x33fed | 1 | Keyboard Type | 1 | 0..1 | 0068 |
| 85 | 0x20481219 | 0x33fee | 1 | Full Keyboard Layout | 0 | 0..2 | 0069 |
| 86 | 0x20481216 | 0x33feb | 1 | Screen Capture [POWER] Switch | 0 | 0..1 | 0070 |
| 87 | 0x20481217 | 0x33fec | 1 | Screen Capture File Type | 0 | 0..1 | 0071 |
| 88 | 0x2048121a | 0x33fef | 1 | REF Adjust | 128 in the descriptor; All Reset applies cal +0x93 (REF OSC 1) instead [C, verify] | 0..255 | 0072 |
| 89 | 0x2048121b | 0x33ff0 | 1 | REF Adjust | 128 in the descriptor; All Reset applies cal +0xcd (REF OSC 2) instead [C, verify] | 0..255 | 0073 |
| 90 | 0x20481213 | 0x33fe8 | 1 | External P.AMP (144M) | 0 | 0..1 | 0093 |
| 91 | 0x20481214 | 0x33fe9 | 1 | External P.AMP (430M) | 0 | 0..1 | 0094 |
| 92 | 0x20481215 | 0x33fea | 1 | External P.AMP (1200M) | 0 | 0..1 | 0095 |
| 93 | 0x20481224 | 0x33ff9 | 1 | External Speaker Separate | 0 | 0..1 | 0096 |
| 94 | 0x20481225 | 0x33ffa | 1 | Phones Level | 15 | 0..30 | 0097 |
| 95 | 0x20481226 | 0x33ffb | 1 | Phones L/R Mix | 2 | 0..2 | 0098 |
| 96 | 0x2048122a | 0x33fff | 1 | ACC AF/SQL Output Select | 0 | 0..1 | 0099 |
| 97 | 0x2048122b | 0x34000 | 1 | ACC Output Select | 0 | 0..1 | 0100 |
| 98 | 0x2048122c | 0x34001 | 1 | ACC AF Output Level | 128 | 0..255 | 0101 |
| 99 | 0x2048122d | 0x34002 | 1 | ACC AF SQL | 0 | 0..1 | 0102 |
| 100 | 0x2048122e | 0x34003 | 1 | ACC AF Beep/Speech... Output | 0 | 0..1 | 0103 |
| 101 | 0x2048122f | 0x34004 | 1 | ACC IF Output Level | 128 | 0..255 | 0104 |
| 102 | 0x20481230 | 0x34005 | 1 | USB Output Select | 0 | 0..1 | 0105 |
| 103 | 0x20481231 | 0x34006 | 1 | USB AF Output Level | 128 | 0..255 | 0106 |
| 104 | 0x20481232 | 0x34007 | 1 | USB AF SQL | 0 | 0..1 | 0107 |
| 105 | 0x20481233 | 0x34008 | 1 | USB AF Beep/Speech... Output | 0 | 0..1 | 0108 |
| 106 | 0x20481234 | 0x34009 | 1 | USB IF Output Level | 128 | 0..255 | 0109 |
| 107 | 0x20481235 | 0x3400a | 1 | LAN Output Select | 0 | 0..1 | 0110 |
| 108 | 0x20481236 | 0x3400b | 1 | LAN AF SQL | 1 | 0..1 | 0111 |
| 109 | 0x20481237 | 0x3400c | 1 | ACC MOD Level | 128 | 0..255 | 0112 |
| 110 | 0x20481238 | 0x3400d | 1 | USB MOD Level | 128 | 0..255 | 0113 |
| 111 | 0x20481239 | 0x3400e | 1 | LAN MOD Level | 128 | 0..255 | 0114 |
| 112 | 0x2048123a | 0x3400f | 1 | DATA OFF MOD | 2 | 0..5 | 0115 |
| 113 | 0x2048123b | 0x34010 | 1 | DATA MOD | 1 | 0..5 | 0116 |
| 114 | 0x2048123c | 0x34011 | 1 | ACC SEND Output (144M) | 1 | 0..1 | 0117 |
| 115 | 0x2048123d | 0x34012 | 1 | ACC SEND Output (430M) | 1 | 0..1 | 0118 |
| 116 | 0x2048123e | 0x34013 | 1 | ACC SEND Output (1200M) | 1 | 0..1 | 0119 |
| 117 | 0x2048123f | 0x34014 | 1 | USB SEND | 0 | 0..4 | 0120 |
| 118 | 0x20481240 | 0x34015 | 1 | USB Keying (CW) | 0 | 0..4 | 0121 |
| 119 | 0x20481241 | 0x34016 | 1 | USB Keying (RTTY) | 0 | 0..4 | 0122 |
| 120 | 0x20481242 | 0x34017 | 1 | Inhibit Timer at USB Connection | 1 | 0..1 | 0123 |
| 121 | 0x20481730 | 0x34505 | 1 | PTT Port Function | 1 | 0..1 | 0341 |
| 122 | 0x20481243 | 0x34018 | 1 | External Keypad (VOICE) | 0 | 0..1 | 0124 |
| 123 | 0x20481244 | 0x34019 | 1 | External Keypad (KEYER) | 0 | 0..1 | 0125 |
| 124 | 0x20481245 | 0x3401a | 1 | External Keypad (RTTY) | 0 | 0..1 | 0126 |
| 125 | 0x20481246 | 0x3401b | 1 | CI-V Baud Rate | 3 | 0..3 |  |
| 126 | 0x20481247 | 0x3401c | 1 | CI-V Address | 162 | 2..223 |  |
| 127 | 0x20481248 | 0x3401d | 1 | CI-V Transceive | 1 | 0..1 | 0127 |
| 128 | 0x20481249 | 0x3401e | 1 | (continuation) | 0 | 0..223 | 0128 |
| 129 | 0x2048124a | 0x3401f | 1 | CI-V USB Port | 1 | 0..1 | 0129 |
| 130 | 0x2048124b | 0x34020 | 1 | CI-V USB Baud Rate | 6 | 0..6 |  |
| 131 | 0x2048124c | 0x34021 | 1 | CI-V USB Echo Back | 0 | 0..1 | 0130 |
| 132 | 0x2048124d | 0x34022 | 1 | CI-V DATA Baud Rate | 1 | 0..2 |  |
| 133 | 0x2048124e | 0x34023 | 1 | CI-V DATA Echo Back | 0 | 0..1 | 0131 |
| 134 | 0x2048124f | 0x34024 | 1 | USB (B) Function | 0 | 0..2 | 0132 |
| 135 | 0x20481250 | 0x34025 | 1 | DATA Function | 3 | 0..4 | 0133 |
| 136 | 0x20481251 | 0x34026 | 1 | GPS Out | 0 | 0..1 | 0134 |
| 137 | 0x20481252 | 0x34027 | 1 | DV Data/GPS Out Baud Rate | 1 | 0..1 | 0135 |
| 138 | 0x20481253 | 0x34028 | 1 | RTTY Decode Baud Rate | 1 | 0..3 | 0136 |
| 139 | 0x20481254 | 0x34029 | 1 | DHCP (Valid after Restart) | 1 | 0..1 | 0137 |
| 140 | 0x20481255 | 0x3402a | 1 | (continuation) | 192 | 0..255 | 0138,0139 |
| 141 | 0x20481256 | 0x3402b | 1 | (continuation) | 168 | 0..255 |  |
| 142 | 0x20481257 | 0x3402c | 1 | (continuation) | 0 | 0..255 |  |
| 143 | 0x20481258 | 0x3402d | 1 | (continuation) | 10 | 0..255 |  |
| 144 | 0x20481259 | 0x3402e | 1 | Subnet Mask (Valid after Restart) | 24 | 1..30 | 0140 |
| 145 | 0x2048125a | 0x3402f | 1 | (continuation) | 0 | 0..255 | 0141 |
| 146 | 0x2048125b | 0x34030 | 1 | (continuation) | 0 | 0..255 |  |
| 147 | 0x2048125c | 0x34031 | 1 | (continuation) | 0 | 0..255 |  |
| 148 | 0x2048125d | 0x34032 | 1 | (continuation) | 0 | 0..255 |  |
| 149 | 0x2048125e | 0x34033 | 1 | (continuation) | 0 | 0..255 | 0142 |
| 150 | 0x2048125f | 0x34034 | 1 | (continuation) | 0 | 0..255 |  |
| 151 | 0x20481260 | 0x34035 | 1 | (continuation) | 0 | 0..255 |  |
| 152 | 0x20481261 | 0x34036 | 1 | (continuation) | 0 | 0..255 |  |
| 153 | 0x20481262 | 0x34037 | 1 | (continuation) | 0 | 0..255 | 0143 |
| 154 | 0x20481263 | 0x34038 | 1 | (continuation) | 0 | 0..255 |  |
| 155 | 0x20481264 | 0x34039 | 1 | (continuation) | 0 | 0..255 |  |
| 156 | 0x20481265 | 0x3403a | 1 | (continuation) | 0 | 0..255 |  |
| 157 | 0x20481266 | 0x3403b | 15 | (continuation) | (string/array) | - | 0144 |
| 158 | 0x20481275 | 0x3404a | 1 | Network Control (Valid after Restart) | 0 | 0..1 | 0145 |
| 159 | 0x20481276 | 0x3404b | 1 | Power OFF Setting (for Remote Control) | 0 | 0..1 | 0146 |
| 160 | 0x20481277 | 0x3404c | 2 | Control Port (UDP) (Valid after Restart) | 50001 | 1..65535 | 0147 |
| 161 | 0x20481279 | 0x3404e | 2 | Serial Port (UDP) (Valid after Restart) | 50002 | 1..65535 | 0148 |
| 162 | 0x2048127b | 0x34050 | 2 | Audio Port (UDP) (Valid after Restart) | 50003 | 1..65535 | 0149 |
| 163 | 0x2048127d | 0x34052 | 1 | Internet Access Line (Valid after Restart) | 0 | 0..1 | 0150 |
| 164 | 0x2048127e | 0x34053 | 16 | (continuation) | (string/array) | - |  |
| 165 | 0x2048128e | 0x34063 | 16 | (continuation) | (string/array) | - |  |
| 166 | 0x2048129e | 0x34073 | 1 | Network User1 Administrator | 0 | 0..1 |  |
| 167 | 0x2048129f | 0x34074 | 16 | (continuation) | (string/array) | - |  |
| 168 | 0x204812af | 0x34084 | 16 | (continuation) | (string/array) | - |  |
| 169 | 0x204812bf | 0x34094 | 1 | Network User2 Administrator | 0 | 0..1 |  |
| 170 | 0x2048144c | 0x34221 | 16 | (continuation) | (string/array) | - | 0151 |
| 171 | 0x20481598 | 0x3436d | 1 | LCD Backlight | 128 | 0..255 | 0152 |
| 172 | 0x20481599 | 0x3436e | 1 | Display Type | 0 | 0..1 | 0153 |
| 173 | 0x2048159a | 0x3436f | 1 | Display Font | 0 | 0..1 | 0154 |
| 174 | 0x2048159b | 0x34370 | 1 | Meter Peak Hold | 1 | 0..1 | 0155 |
| 175 | 0x2048159c | 0x34371 | 1 | Memory Name | 1 | 0..1 | 0156 |
| 176 | 0x2048159d | 0x34372 | 1 | (continuation) | 1 | 0..1 | 0157 |
| 177 | 0x2048159e | 0x34373 | 1 | BW Popup (PBT) | 1 | 0..1 | 0158 |
| 178 | 0x2048159f | 0x34374 | 1 | BW Popup (FIL) | 1 | 0..1 | 0159 |
| 179 | 0x204815a0 | 0x34375 | 1 | RX Call Sign Display | 1 | 0..3 | 0160 |
| 180 | 0x204815a1 | 0x34376 | 1 | RX Position Indicator | 1 | 0..1 | 0161 |
| 181 | 0x204815a2 | 0x34377 | 1 | RX Position Display | 1 | 0..2 | 0162 |
| 182 | 0x204815a3 | 0x34378 | 1 | RX Position Display Timer | 1 | 0..4 | 0163 |
| 183 | 0x204815a4 | 0x34379 | 1 | Reply Position Display | 1 | 0..1 | 0164 |
| 184 | 0x2048172f | 0x34504 | 1 | RX Picture Indicator | 1 | 0..1 | 0342 |
| 185 | 0x204815a5 | 0x3437a | 1 | TX Call Sign Display | 1 | 0..2 | 0165 |
| 186 | 0x204815a6 | 0x3437b | 1 | Scroll Speed | 1 | 0..1 | 0166 |
| 187 | 0x204815a7 | 0x3437c | 1 | Screen Saver | 3 | 0..3 | 0167 |
| 188 | 0x204815a8 | 0x3437d | 1 | Opening Message | 1 | 0..1 | 0168 |
| 189 | 0x204815a9 | 0x3437e | 1 | Power ON Check | 1 | 0..1 | 0169 |
| 190 | 0x204815aa | 0x3437f | 1 | Latitude/Longitude | 0 | 0..2 | 0170 |
| 191 | 0x204815ab | 0x34380 | 1 | Altitude/Distance | 0 | 0..1 | 0171 |
| 192 | 0x204815ac | 0x34381 | 1 | Speed | 0 | 0..2 | 0172 |
| 193 | 0x204815ad | 0x34382 | 1 | Temperature | 0 | 0..1 | 0173 |
| 194 | 0x204815ae | 0x34383 | 1 | Barometric | 0 | 0..3 | 0174 |
| 195 | 0x204815af | 0x34384 | 1 | Rainfall | 0 | 0..1 | 0175 |
| 196 | 0x204815b0 | 0x34385 | 1 | Wind Speed | 1 | 0..3 | 0176 |
| 197 | 0x204815b1 | 0x34386 | 1 | Display Language | 0 | 0..1 | 0177 |
| 198 | 0x204815b2 | 0x34387 | 1 | System Language | 0 | 0..1 | 0178 |
| 199 | 0x0 | - | 0 | Date | 0 | 0..0 | 0179 |
| 200 | 0x0 | - | 0 | Date | 0 | 0..0 |  |
| 201 | 0x0 | - | 0 | Date | 0 | 0..0 |  |
| 202 | 0x0 | - | 0 | Time | 0 | 0..0 | 0180 |
| 203 | 0x0 | - | 0 | Time | 0 | 0..0 |  |
| 204 | 0x204815b3 | 0x34388 | 1 | NTP Function | 1 | 0..1 | 0181 |
| 205 | 0x204815b4 | 0x34389 | 64 | (continuation) | (string/array) | - | 0182 |
| 206 | 0x204815f4 | 0x343c9 | 1 | GPS Time Correct | 1 | 0..1 | 0183 |
| 207 | 0x204815f5 | 0x343ca | 2 | UTC Offset | 0 | 65368..168 | 0184 |
| 208 | 0x204815fa | 0x343cf | 1 | Scope during Tx (CENTER Type) | 1 | 0..1 | 0187 |
| 209 | 0x204815fb | 0x343d0 | 1 | Max Hold | 1 | 0..2 | 0188 |
| 210 | 0x20481600 | 0x343d5 | 1 | CENTER Type Display | 0 | 0..2 | 0189 |
| 211 | 0x20481601 | 0x343d6 | 1 | Marker Position (FIX Type/SCROLL Type) | 1 | 0..1 | 0190 |
| 212 | 0x2048160b | 0x343e0 | 1 | VBW | 0 | 0..1 | 0191 |
| 213 | 0x2048160c | 0x343e1 | 1 | Averaging | 0 | 0..3 | 0192 |
| 214 | 0x204815fc | 0x343d1 | 1 | Waveform Type | 0 | 0..1 | 0193 |
| 215 | 0x20481602 | 0x343d7 | 1 | Waveform Color (Current) | 172 | 0..255 | 0194 |
| 216 | 0x20481603 | 0x343d8 | 1 | (continuation) | 191 | 0..255 |  |
| 217 | 0x20481604 | 0x343d9 | 1 | (continuation) | 191 | 0..255 |  |
| 218 | 0x20481605 | 0x343da | 1 | Waveform Color (Line) | 56 | 0..255 | 0195 |
| 219 | 0x20481606 | 0x343db | 1 | (continuation) | 24 | 0..255 |  |
| 220 | 0x20481607 | 0x343dc | 1 | (continuation) | 0 | 0..255 |  |
| 221 | 0x20481608 | 0x343dd | 1 | Waveform Color (Max Hold) | 45 | 0..255 | 0196 |
| 222 | 0x20481609 | 0x343de | 1 | (continuation) | 86 | 0..255 |  |
| 223 | 0x2048160a | 0x343df | 1 | (continuation) | 115 | 0..255 |  |
| 224 | 0x204815fd | 0x343d2 | 1 | Waterfall Display | 1 | 0..1 | 0197 |
| 225 | 0x204815ff | 0x343d4 | 1 | Waterfall Speed | 1 | 0..2 | 0198 |
| 226 | 0x2048160d | 0x343e2 | 1 | Waterfall Size (Expand Screen) | 1 | 0..2 | 0199 |
| 227 | 0x204815fe | 0x343d3 | 1 | Waterfall Peak Color Level | 7 | 0..7 | 0200 |
| 228 | 0x2048160e | 0x343e3 | 1 | Waterfall Marker Auto-hide | 1 | 0..1 | 0201 |
| 229 | 0x2048160f | 0x343e4 | 4 |  (144M) No.1 | 0 | 144000000..147995000 | 0202 |
| 230 | 0x20481613 | 0x343e8 | 4 | (continuation) | 0 | 144005000..148000000 |  |
| 231 | 0x20481617 | 0x343ec | 4 |  (144M) No.2 | 0 | 144000000..147995000 | 0203 |
| 232 | 0x2048161b | 0x343f0 | 4 | (continuation) | 0 | 144005000..148000000 |  |
| 233 | 0x2048161f | 0x343f4 | 4 |  (144M) No.3 | 0 | 144000000..147995000 | 0204 |
| 234 | 0x20481623 | 0x343f8 | 4 | (continuation) | 0 | 144005000..148000000 |  |
| 235 | 0x20481627 | 0x343fc | 4 |  (144M) No.4 | 0 | 144000000..147995000 | 0348 |
| 236 | 0x2048162b | 0x34400 | 4 | (continuation) | 0 | 144005000..148000000 |  |
| 237 | 0x2048162f | 0x34404 | 4 |  (430M) No.1 | 0 | 430000000..449995000 | 0205 |
| 238 | 0x20481633 | 0x34408 | 4 | (continuation) | 0 | 430005000..450000000 |  |
| 239 | 0x20481637 | 0x3440c | 4 |  (430M) No.2 | 0 | 430000000..449995000 | 0206 |
| 240 | 0x2048163b | 0x34410 | 4 | (continuation) | 0 | 430005000..450000000 |  |
| 241 | 0x2048163f | 0x34414 | 4 |  (430M) No.3 | 0 | 430000000..449995000 | 0207 |
| 242 | 0x20481643 | 0x34418 | 4 | (continuation) | 0 | 430005000..450000000 |  |
| 243 | 0x20481647 | 0x3441c | 4 |  (430M) No.4 | 0 | 430000000..449995000 | 0349 |
| 244 | 0x2048164b | 0x34420 | 4 | (continuation) | 0 | 430005000..450000000 |  |
| 245 | 0x2048164f | 0x34424 | 4 |  (1200M) No.1 | 0 | 1240000000..1299995000 | 0208 |
| 246 | 0x20481653 | 0x34428 | 4 | (continuation) | 0 | 1240005000..1300000000 |  |
| 247 | 0x20481657 | 0x3442c | 4 |  (1200M) No.2 | 0 | 1240000000..1299995000 | 0209 |
| 248 | 0x2048165b | 0x34430 | 4 | (continuation) | 0 | 1240005000..1300000000 |  |
| 249 | 0x2048165f | 0x34434 | 4 |  (1200M) No.3 | 0 | 1240000000..1299995000 | 0210 |
| 250 | 0x20481663 | 0x34438 | 4 | (continuation) | 0 | 1240005000..1300000000 |  |
| 251 | 0x20481667 | 0x3443c | 4 |  (1200M) No.4 | 0 | 1240000000..1299995000 | 0350 |
| 252 | 0x2048166b | 0x34440 | 4 | (continuation) | 0 | 1240005000..1300000000 |  |
| 253 | 0x2048166f | 0x34444 | 1 | FFT Scope Waveform Type | 1 | 0..1 | 0211 |
| 254 | 0x20481670 | 0x34445 | 1 | FFT Scope Waveform Color | 51 | 0..255 | 0212 |
| 255 | 0x20481671 | 0x34446 | 1 | (continuation) | 153 | 0..255 |  |
| 256 | 0x20481672 | 0x34447 | 1 | (continuation) | 255 | 0..255 |  |
| 257 | 0x20481673 | 0x34448 | 1 | FFT Scope Waterfall Display | 1 | 0..1 | 0213 |
| 258 | 0x20481674 | 0x34449 | 1 | Oscilloscope Waveform Color | 0 | 0..255 | 0214 |
| 259 | 0x20481675 | 0x3444a | 1 | (continuation) | 255 | 0..255 |  |
| 260 | 0x20481676 | 0x3444b | 1 | (continuation) | 0 | 0..255 |  |
| 261 | 0x20481679 | 0x3444e | 1 | (continuation) | 128 | 0..255 | 0215 |
| 262 | 0x20481677 | 0x3444c | 1 | Auto Monitor | 1 | 0..1 | 0216 |
| 263 | 0x20481678 | 0x3444d | 1 | Repeat Time | 5 | 1..15 | 0217 |
| 264 | 0x20481684 | 0x34459 | 1 | Number Style | 0 | 0..4 | 0218 |
| 265 | 0x20481685 | 0x3445a | 1 | Count Up Trigger | 2 | 1..8 | 0219 |
| 266 | 0x20481686 | 0x3445b | 2 | Present Number | 1 | 1..9999 | 0220 |
| 267 | 0x204815f7 | 0x343cc | 1 | Side Tone Level | 128 | 0..255 | 0221 |
| 268 | 0x204815f8 | 0x343cd | 1 | Side Tone Level Limit | 1 | 0..1 | 0222 |
| 269 | 0x20481688 | 0x3445d | 1 | Keyer Repeat Time | 2 | 1..60 | 0223 |
| 270 | 0x20481689 | 0x3445e | 1 | Dot/Dash Ratio | 30 | 28..45 | 0224 |
| 271 | 0x2048168a | 0x3445f | 1 | Rise Time | 1 | 0..3 | 0225 |
| 272 | 0x2048168b | 0x34460 | 1 | Paddle Polarity | 0 | 0..1 | 0226 |
| 273 | 0x2048168c | 0x34461 | 1 | Key Type | 2 | 0..2 | 0227 |
| 274 | 0x2048168d | 0x34462 | 1 | MIC Up/Down Keyer | 0 | 0..1 | 0228 |
| 275 | 0x2048168e | 0x34463 | 1 | RTTY FFT Scope Averaging | 0 | 0..3 | 0229 |
| 276 | 0x2048168f | 0x34464 | 1 | RTTY FFT Scope Waveform Color | 51 | 0..255 | 0230 |
| 277 | 0x20481690 | 0x34465 | 1 | (continuation) | 153 | 0..255 |  |
| 278 | 0x20481691 | 0x34466 | 1 | (continuation) | 255 | 0..255 |  |
| 279 | 0x20481692 | 0x34467 | 1 | RTTY Decode USOS | 1 | 0..1 | 0231 |
| 280 | 0x20481693 | 0x34468 | 1 | RTTY Decode New Line Code | 0 | 0..1 | 0232 |
| 281 | 0x20481694 | 0x34469 | 1 | RTTY TX USOS | 1 | 0..1 | 0233 |
| 282 | 0x20481695 | 0x3446a | 1 | RTTY Displayed Characters during Tx (Satellite) | 1 | 0..1 | 0234 |
| 283 | 0x20481699 | 0x3446e | 1 | RTTY Font Color (Receive) | 128 | 0..255 | 0235 |
| 284 | 0x2048169a | 0x3446f | 1 | (continuation) | 255 | 0..255 |  |
| 285 | 0x2048169b | 0x34470 | 1 | (continuation) | 128 | 0..255 |  |
| 286 | 0x2048169c | 0x34471 | 1 | RTTY Font Color (Transmit) | 255 | 0..255 | 0236 |
| 287 | 0x2048169d | 0x34472 | 1 | (continuation) | 106 | 0..255 |  |
| 288 | 0x2048169e | 0x34473 | 1 | (continuation) | 106 | 0..255 |  |
| 289 | 0x2048169f | 0x34474 | 1 | Decode Log | 0 | 0..1 | 0237 |
| 290 | 0x204816a0 | 0x34475 | 1 | File Type | 0 | 0..1 | 0238 |
| 291 | 0x20481696 | 0x3446b | 1 | Time Stamp | 1 | 0..1 | 0239 |
| 292 | 0x20481697 | 0x3446c | 1 | Time Stamp (Time) | 0 | 0..1 | 0240 |
| 293 | 0x20481698 | 0x3446d | 1 | Time Stamp (Frequency) | 1 | 0..1 | 0241 |
| 294 | 0x2048167b | 0x34450 | 1 | TX REC Audio | 0 | 0..1 | 0242 |
| 295 | 0x2048167c | 0x34451 | 1 | RX REC Condition | 1 | 0..1 | 0243 |
| 296 | 0x2048167d | 0x34452 | 1 | File Split | 1 | 0..1 | 0244 |
| 297 | 0x2048167e | 0x34453 | 1 | REC Operation | 1 | 0..1 | 0245 |
| 298 | 0x2048167f | 0x34454 | 1 | PTT Auto REC | 0 | 0..1 | 0246 |
| 299 | 0x20481680 | 0x34455 | 1 | PRE-REC for PTT Auto REC | 2 | 0..3 | 0247 |
| 300 | 0x20481683 | 0x34458 | 1 | Skip Time | 2 | 0..3 | 0248 |
| 301 | 0x204816a1 | 0x34476 | 1 | SCAN Speed | 1 | 0..1 | 0249 |
| 302 | 0x204816a2 | 0x34477 | 1 | SCAN Resume | 1 | 0..1 | 0250 |
| 303 | 0x204816a3 | 0x34478 | 1 | Pause Timer | 4 | 0..10 | 0251 |
| 304 | 0x204816a4 | 0x34479 | 1 | Resume Timer | 2 | 0..6 | 0252 |
| 305 | 0x204816a5 | 0x3447a | 1 | Temporary Skip Timer | 0 | 0..4 | 0253 |
| 306 | 0x204816a6 | 0x3447b | 1 | MAIN DIAL Operation (SCAN) | 1 | 0..1 | 0254 |
| 307 | 0x204816a7 | 0x3447c | 1 | SSB (600Hz - ) | 1 | 0..1 |  |
| 308 | 0x204816a8 | 0x3447d | 1 | SSB-D (600Hz - ) | 0 | 0..1 |  |
| 309 | 0x204816a9 | 0x3447e | 1 | CW ( - 500Hz) | 0 | 0..1 |  |
| 310 | 0x204816aa | 0x3447f | 1 | CW (600Hz - ) | 0 | 0..1 |  |
| 311 | 0x204816e4 | 0x344b9 | 1 | Auto Reply | 0 | 0..2 | 0075 |
| 312 | 0x204816e5 | 0x344ba | 1 | DV Data TX | 1 | 0..1 | 0076 |
| 313 | 0x204816ee | 0x344c3 | 1 | Fast Data | 0 | 0..1 | 0077 |
| 314 | 0x204816ef | 0x344c4 | 1 | GPS Data Speed | 0 | 0..1 | 0078 |
| 315 | 0x204816f0 | 0x344c5 | 1 | TX Delay (PTT) | 2 | 0..10 | 0079 |
| 316 | 0x204816e6 | 0x344bb | 1 | Digital Monitor | 0 | 0..2 | 0080 |
| 317 | 0x204816ed | 0x344c2 | 1 | Digital Repeater Set | 1 | 0..2 | 0081 |
| 318 | 0x204816e7 | 0x344bc | 1 | DV Auto Detect | 0 | 0..1 | 0082 |
| 319 | 0x204816e8 | 0x344bd | 1 | RX Record (RPT) | 0 | 0..1 | 0083 |
| 320 | 0x204816e9 | 0x344be | 1 | BK | 0 | 0..1 | 0084 |
| 321 | 0x204816ea | 0x344bf | 1 | EMR | 0 | 0..1 | 0085 |
| 322 | 0x204816eb | 0x344c0 | 1 | EMR AF Level | 128 | 0..255 | 0086 |
| 323 | 0x204816ec | 0x344c1 | 1 | Standby Beep | 3 | 0..3 | 0074 |
| 324 | 0x204816f1 | 0x344c6 | 1 | Voice Error | 0 | 0..1 |  |
| 325 | 0x204106a7 | RAM only | 1 | Digital Carrier Sense | 0 | 0..1 |  |
| 326 | 0x204816f4 | 0x344c9 | 1 | Repeater Monitor Timer (Japan) | 0 | 0..3 | 0351 |
| 327 | 0x204816f5 | 0x344ca | 28 | (continuation) | (string/array) | - |  |
| 328 | 0x204816f2 | 0x344c7 | 1 | DD TX Inhibit (Power ON) | 1 | 0..1 | 0087 |
| 329 | 0x204816f3 | 0x344c8 | 1 | DD Packet Output | 0 | 0..1 | 0088 |
| 330 | 0x20481711 | 0x344e6 | 1 | QSO Log | 0 | 0..1 | 0089 |
| 331 | 0x20481712 | 0x344e7 | 1 | RX History Log | 0 | 0..1 | 0090 |
| 332 | 0x20481713 | 0x344e8 | 1 | Separator/Decimal | 0 | 0..2 | 0091 |
| 333 | 0x20481714 | 0x344e9 | 1 | Date | 0 | 0..2 | 0092 |
| 334 | 0x20481715 | 0x344ea | 1 | Separator/Decimal | 0 | 0..2 | 0185 |
| 335 | 0x20481716 | 0x344eb | 1 | Date | 0 | 0..2 | 0186 |
| 336 | 0x204106be | RAM only | 2 | UTC OFFSET | 0 | 65368..168 |  |
| 337 | 0x204106b5 | RAM only | 1 | GROUP | 0 | 0..49 |  |
| 338 | 0x204106b6 | RAM only | 1 | USE (FROM) | 0 | 0..1 |  |
| 339 | 0x204106b7 | RAM only | 1 | DUP | 0 | 0..2 |  |
| 340 | 0x204106b8 | RAM only | 1 | POSITION | 0 | 0..2 |  |
| 341 | 0x204106ba | RAM only | 1 | TONE | 0 | 0..2 |  |
| 342 | 0x204106bb | RAM only | 1 | REPEATER TONE | 8 | 0..49 |  |
| 343 | 0x204106bc | RAM only | 1 | TYPE | 0 | 0..5 |  |
| 344 | 0x2048145c | 0x34231 | 1 | Gateway Select | 0 | 0..1 |  |
| 345 | 0x2048145d | 0x34232 | 64 | (continuation) | (string/array) | - |  |
| 346 | 0x2048149d | 0x34272 | 8 | (continuation) | (string/array) | - |  |
| 347 | 0x204814a5 | 0x3427a | 1 | Gateway Type | 1 | 0..1 |  |
| 348 | 0x204814a6 | 0x3427b | 1 | UDP Hole Punch | 0 | 0..1 |  |
| 349 | 0x204814a7 | 0x3427c | 1 | Allowed Call Sign (Access Point Mode) | 0 | 0..1 |  |
| 350 | 0x2048171a | 0x344ef | 1 | GPS TX Mode | 0 | 0..2 | 0258 |
| 351 | 0x20481721 | 0x344f6 | 1 | GPS Auto TX | 0 | 0..8 | 0319 |
| 352 | 0x20481717 | 0x344ec | 1 | GPS Select | 1 | 0..2 | 0255 |
| 353 | 0x20481718 | 0x344ed | 1 | GPS Receiver Baud Rate | 1 | 0..1 | 0256 |
| 354 | 0x20480fbf | 0x38c9d | 12 | (continuation) | (string/array) | - | 0257 |
| 355 | 0x20480fe9 | 0x38cc7 | 56 | (continuation) | (string/array) | - | 0259 |
| 356 | 0x20480fe8 | 0x38cc6 | 1 | TX FORMAT | 0 | 0..3 | 0260 |
| 357 | 0x20481022 | 0x38d00 | 1 | (continuation) | 0 | 0..3 | 0261 |
| 358 | 0x20481023 | 0x38d01 | 2 | Symbol No.1 | 5 | 0..74 |  |
| 359 | 0x20481025 | 0x38d03 | 2 | Symbol No.2 | 12 | 0..74 |  |
| 360 | 0x20481027 | 0x38d05 | 2 | Symbol No.3 | 44 | 0..74 |  |
| 361 | 0x20481029 | 0x38d07 | 2 | Symbol No.4 | 38 | 0..74 |  |
| 362 | 0x0 | - | 0 | Symbol No.1 | 0 | 0..0 | 0262 |
| 363 | 0x0 | - | 0 | Symbol No.2 | 0 | 0..0 | 0263 |
| 364 | 0x0 | - | 0 | Symbol No.3 | 0 | 0..0 | 0264 |
| 365 | 0x0 | - | 0 | Symbol No.4 | 0 | 0..0 | 0265 |
| 366 | 0x20481021 | 0x38cff | 1 | SSID | 0 | 0..42 | 0266 |
| 367 | 0x2048102b | 0x38d09 | 1 | Comment | 0 | 0..3 | 0267 |
| 368 | 0x2048102c | 0x38d0a | 43 | (continuation) | (string/array) | - | 0268 |
| 369 | 0x20481057 | 0x38d35 | 43 | (continuation) | (string/array) | - | 0269 |
| 370 | 0x20481082 | 0x38d60 | 43 | (continuation) | (string/array) | - | 0270 |
| 371 | 0x204810ad | 0x38d8b | 43 | (continuation) | (string/array) | - | 0271 |
| 372 | 0x204810dd | 0x38dbb | 1 | Time Stamp | 0 | 0..2 | 0272 |
| 373 | 0x204810de | 0x38dbc | 1 | Altitude | 0 | 0..1 | 0273 |
| 374 | 0x204810d8 | 0x38db6 | 1 | Data Extension | 0 | 0..2 | 0274 |
| 375 | 0x204810d9 | 0x38db7 | 1 | Power | 0 | 0..9 | 0275 |
| 376 | 0x204810da | 0x38db8 | 1 | Height | 0 | 0..9 | 0276 |
| 377 | 0x204810da | 0x38db8 | 1 | Height | 0 | 0..9 |  |
| 378 | 0x204810db | 0x38db9 | 1 | Gain | 0 | 0..9 | 0277 |
| 379 | 0x204810dc | 0x38dba | 1 | Directivity | 0 | 0..8 | 0278 |
| 380 | 0x204810df | 0x38dbd | 9 | (continuation) | (string/array) | - | 0279 |
| 381 | 0x204810e8 | 0x38dc6 | 1 | Data Type | 0 | 0..1 | 0280 |
| 382 | 0x204810e9 | 0x38dc7 | 2 | Symbol | 57 | 0..74 |  |
| 383 | 0x0 | - | 0 | Symbol | 0 | 0..0 | 0281 |
| 384 | 0x204810eb | 0x38dc9 | 43 | (continuation) | (string/array) | - | 0282 |
| 385 | 0x20481116 | 0x38df4 | 4 | (continuation) | 0 | 0..0 | 0283 |
| 386 | 0x20481126 | 0x38e04 | 1 | Data Extension | 0 | 0..2 | 0284 |
| 387 | 0x20481122 | 0x38e00 | 2 | course | 0 | 0..360 | 0285 |
| 388 | 0x20481124 | 0x38e02 | 2 | speed | 0 | 0..9990 | 0286 |
| 389 | 0x20481127 | 0x38e05 | 1 | Power | 0 | 0..9 | 0287 |
| 390 | 0x20481128 | 0x38e06 | 1 | Height | 0 | 0..9 | 0288 |
| 391 | 0x20481128 | 0x38e06 | 1 | Height | 0 | 0..9 |  |
| 392 | 0x20481129 | 0x38e07 | 1 | Gain | 0 | 0..9 | 0289 |
| 393 | 0x2048112a | 0x38e08 | 1 | Directivity | 0 | 0..8 | 0290 |
| 394 | 0x2048112b | 0x38e09 | 1 | SSID | 0 | 0..42 | 0291 |
| 395 | 0x2048112c | 0x38e0a | 1 | Time Stamp | 1 | 1..2 | 0292 |
| 396 | 0x2048112d | 0x38e0b | 9 | (continuation) | (string/array) | - | 0293 |
| 397 | 0x20481136 | 0x38e14 | 1 | Data Type | 0 | 0..1 | 0294 |
| 398 | 0x20481137 | 0x38e15 | 2 | Symbol | 57 | 0..74 |  |
| 399 | 0x0 | - | 0 | Symbol | 0 | 0..0 | 0295 |
| 400 | 0x20481139 | 0x38e17 | 43 | (continuation) | (string/array) | - | 0296 |
| 401 | 0x20481164 | 0x38e42 | 4 | (continuation) | 0 | 0..0 | 0297 |
| 402 | 0x20481174 | 0x38e52 | 1 | Data Extension | 0 | 0..2 | 0298 |
| 403 | 0x20481170 | 0x38e4e | 2 | course | 0 | 0..360 | 0299 |
| 404 | 0x20481172 | 0x38e50 | 2 | speed | 0 | 0..9990 | 0300 |
| 405 | 0x20481175 | 0x38e53 | 1 | Power | 0 | 0..9 | 0301 |
| 406 | 0x20481176 | 0x38e54 | 1 | Height | 0 | 0..9 | 0302 |
| 407 | 0x20481176 | 0x38e54 | 1 | Height | 0 | 0..9 |  |
| 408 | 0x20481177 | 0x38e55 | 1 | Gain | 0 | 0..9 | 0303 |
| 409 | 0x20481178 | 0x38e56 | 1 | Directivity | 0 | 0..8 | 0304 |
| 410 | 0x20481179 | 0x38e57 | 1 | SSID | 0 | 0..42 | 0305 |
| 411 | 0x2048117c | 0x38e5a | 2 | Symbol | 30 | 0..74 |  |
| 412 | 0x0 | - | 0 | Symbol | 0 | 0..0 | 0306 |
| 413 | 0x2048117b | 0x38e59 | 1 | SSID | 0 | 0..42 | 0307 |
| 414 | 0x2048117e | 0x38e5c | 43 | (continuation) | (string/array) | - | 0308 |
| 415 | 0x204811a9 | 0x38e87 | 1 | Time Stamp | 1 | 0..2 | 0309 |
| 416 | 0x2048171b | 0x344f0 | 1 | GPS Sentence | 0 | 0..1 | 0310 |
| 417 | 0x2048171c | 0x344f1 | 1 | GPS Sentence | 1 | 0..1 | 0311 |
| 418 | 0x2048171d | 0x344f2 | 1 | GPS Sentence | 0 | 0..1 | 0312 |
| 419 | 0x2048171e | 0x344f3 | 1 | GPS Sentence | 0 | 0..1 | 0313 |
| 420 | 0x2048171f | 0x344f4 | 1 | GPS Sentence | 0 | 0..1 | 0314 |
| 421 | 0x20481720 | 0x344f5 | 1 | GPS Sentence | 0 | 0..1 | 0315 |
| 422 | 0x20480fd4 | 0x38cb2 | 20 | (continuation) | (string/array) | - | 0316 |
| 423 | 0x20465be8 | RAM only | 1 | DATE | 0 | 0..0 |  |
| 424 | 0x20465be9 | RAM only | 1 | DATE | 0 | 0..0 |  |
| 425 | 0x20465bea | RAM only | 1 | DATE | 0 | 0..0 |  |
| 426 | 0x20465beb | RAM only | 1 | TIME | 0 | 0..0 |  |
| 427 | 0x20465bec | RAM only | 1 | TIME | 0 | 0..0 |  |
| 428 | 0x20465bed | RAM only | 1 | TIME | 0 | 0..0 |  |
| 429 | 0x20465c02 | RAM only | 1 | GROUP | 0 | 0..26 |  |
| 430 | 0x20480fd2 | 0x38cb0 | 2 | Alarm Area (Group) | 250 | 80..86 | 0317 |
| 431 | 0x0 | - | 0 | (continuation) | 0 | 0..0 |  |
| 432 | 0x20481719 | 0x344ee | 1 | Alarm Area (RX/Memory) | 2 | 0..2 | 0318 |
| 433 | 0x20481722 | 0x344f7 | 1 | DTMF Speed | 0 | 0..3 | 0320 |
| 434 | 0x204815f9 | 0x343ce | 1 | Save Form | 0 | 0..6 |  |
| 435 | 0x0 | - | 0 | Link to Reflector | 0 | 0..0 |  |
| 436 | 0x0 | - | 0 | Link to Reflector | 0 | 0..0 |  |
| 437 | 0x0 | - | 0 | Link to Reflector | 0 | 0..0 |  |
| 438 | 0x20481725 | 0x344fa | 1 | Picture Size | 1 | 0..2 |  |
| 439 | 0x20481726 | 0x344fb | 1 | Picture Quality | 1 | 0..2 |  |
| 440 | 0x20481727 | 0x344fc | 8 | (continuation) | (string/array) | - |  |
| 441 | 0x204793ec | RAM only | 1 | Mode | 0 | 0..13 |  |
| 442 | 0x204793ed | RAM only | 1 | Filter | 0 | 0..2 |  |
| 443 | 0x204793ee | RAM only | 1 | Filter BW (144M) | 0 | 0..0 |  |
| 444 | 0x204793ef | RAM only | 1 | Filter BW (430M) | 0 | 0..0 |  |
| 445 | 0x204793f0 | RAM only | 1 | Filter BW (1200M) | 0 | 0..0 |  |
| 446 | 0x204793f1 | RAM only | 1 | Filter Type | 0 | 0..1 |  |
| 447 | 0x204793fa | RAM only | 1 | USB Output Select | 0 | 0..1 |  |
| 448 | 0x204793fc | RAM only | 1 | USB AF Output Level | 0 | 0..255 |  |
| 449 | 0x204793fd | RAM only | 1 | USB AF SQL | 0 | 0..1 |  |
| 450 | 0x204793fe | RAM only | 1 | USB IF Output Level | 0 | 0..255 |  |
| 451 | 0x204793fb | RAM only | 1 | USB MOD Level | 0 | 0..255 |  |
| 452 | 0x204793f4 | RAM only | 1 | DATA MOD | 0 | 0..5 |  |
| 453 | 0x204793f8 | RAM only | 1 | SSB-D TX Bandwidth | 0 | 0..3 |  |
| 454 | 0x204793f9 | RAM only | 1 | SSB-D TX Bandwidth | 0 | 0..3 |  |
| 455 | 0x204793f3 | RAM only | 1 | DATA OFF MOD | 0 | 0..5 |  |
| 456 | 0x204793f2 | RAM only | 1 | COMP | 0 | 0..1 |  |
| 457 | 0x204793f5 | RAM only | 1 | SSB TBW | 0 | 0..2 |  |
| 458 | 0x204793f6 | RAM only | 1 | SSB TX Bandwidth | 0 | 0..3 |  |
| 459 | 0x204793f7 | RAM only | 1 | SSB TX Bandwidth | 0 | 0..3 |  |
| 460 | 0x204793ff | RAM only | 1 | USB SEND | 0 | 0..4 |  |
| 461 | 0x20479400 | RAM only | 1 | USB Keying (CW) | 0 | 0..4 |  |
| 462 | 0x20479401 | RAM only | 1 | USB Keying (RTTY) | 0 | 0..4 |  |
| 463 | 0x20479402 | RAM only | 1 | Inhibit Timer at USB Connection | 0 | 0..1 |  |
| 464 | 0x20479403 | RAM only | 1 | CI-V Baud Rate | 0 | 0..3 |  |
| 465 | 0x20479404 | RAM only | 1 | CI-V Address | 0 | 2..223 |  |
| 466 | 0x20479405 | RAM only | 1 | CI-V Transceive | 0 | 0..1 |  |
| 467 | 0x20479406 | RAM only | 1 | CI-V USB Port | 0 | 0..1 |  |
| 468 | 0x20479407 | RAM only | 1 | CI-V USB Baud Rate | 0 | 0..6 |  |
| 469 | 0x20479408 | RAM only | 1 | CI-V USB Echo Back | 0 | 0..1 |  |
| 470 | 0x20481723 | 0x344f8 | 1 | (continuation) | 1 | 0..1 | 0338 |
| 471 | 0x20481724 | 0x344f9 | 1 | (continuation) | 1 | 0..2 | 0339 |
| 472 | 0x204811aa | 0x38e88 | 1 | (continuation) | 0 | 2..0 |  |

### 5.4 Level/parameter table 0x2030aabc (55 x 28 bytes, block 2 0x34480-0x344b6) [C layout, I meaning]

Each entry is `{u32 var, u32 size, u32 default, u32 min, u32 max, u32 step, fn}`. These are the
front-panel levels and function parameters rather than SET-menu items. Entry 16 is a u16,
default 600 with range 300..900, which fits CW pitch. The 0..255 entries with default 128 fit
level controls (monitor, VOX, compressor and so on). Entry 54 has default 75 and range 20..130,
which fits break-in delay. Per-entry names need the CI-V `14`/`16` handlers (04-civ). CI-V
`1A 05` items 0321-0337 are "kind 1" and reach entries 4-9, 21-29, 52 and 53 of this table
through 0x20015208 -> 0x2009d098 [I].

| # | EEPROM / RAM | Size | Default | Min | Max | Step/unit | Handler |
|---|---|---|---|---|---|---|---|
| 1 | 0x34480 | 1 | 255 | 0 | 255 | 80 | 0x2009bf18 |
| 2 | 0x34481 | 1 | 255 | 0 | 255 | 80 | 0x2009bf18 |
| 3 | 0x34482 | 1 | 255 | 0 | 255 | 80 | 0x2009bf18 |
| 4 | 0x34483 | 1 | 0 | 0 | 1 | 0 | 0x2009bf18 |
| 5 | 0x34484 | 1 | 0 | 0 | 1 | 0 | 0x2009bf18 |
| 6 | 0x34485 | 1 | 0 | 0 | 1 | 0 | 0x2009bf18 |
| 7 | 0x34486 | 1 | 0 | 0 | 255 | 80 | 0x2009bf18 |
| 8 | 0x34487 | 1 | 0 | 0 | 255 | 80 | 0x2009bf18 |
| 9 | 0x34488 | 1 | 0 | 0 | 255 | 80 | 0x2009bf18 |
| 10 | 0x34489 | 1 | 128 | 0 | 255 | 80 | 0x2009bf60 |
| 11 | 0x3448a | 1 | 0 | 0 | 1 | 0 | 0x2009bf50 |
| 12 | 0x3448b | 1 | 5 | 0 | 10 | 0 | 0x2009bf50 |
| 13 | 0x3448c | 1 | 0 | 0 | 1 | 0 | 0x2009bf50 |
| 14 | 0x3448d | 1 | 128 | 0 | 255 | 80 | 0x2009bf50 |
| 15 | 0x3448e | 1 | 85 | 0 | 255 | 40 | 0x2009bf80 |
| 16 | 0x3448f | 2 | 600 | 300 | 900 | 80 | 0x2009bf94 |
| 17 | 0x34491 | 1 | 0 | 0 | 1 | 0 | 0x2009bf50 |
| 18 | 0x34492 | 1 | 0 | 0 | 1 | 0 | 0x2009bf50 |
| 19 | 0x34493 | 1 | 0 | 0 | 1 | 0 | 0x2009bf50 |
| 20 | RAM 0x204106ad | 1 | 0 | 0 | 1 | 0 | 0x2009bf14 |
| 21 | 0x34494 | 1 | 128 | 0 | 255 | 80 | 0x2009bf50 |
| 22 | 0x34495 | 1 | 128 | 0 | 255 | 80 | 0x2009bf50 |
| 23 | 0x34496 | 1 | 128 | 0 | 255 | 80 | 0x2009bf50 |
| 24 | 0x34497 | 1 | 7 | 0 | 9 | 0 | 0x2009bf50 |
| 25 | 0x34498 | 1 | 7 | 0 | 9 | 0 | 0x2009bf50 |
| 26 | 0x34499 | 1 | 7 | 0 | 9 | 0 | 0x2009bf50 |
| 27 | 0x3449a | 1 | 128 | 0 | 255 | 80 | 0x2009bf50 |
| 28 | 0x3449b | 1 | 128 | 0 | 255 | 80 | 0x2009bf50 |
| 29 | 0x3449c | 1 | 128 | 0 | 255 | 80 | 0x2009bf50 |
| 30 | 0x3449d | 1 | 4 | 0 | 15 | 0 | 0x2009bf50 |
| 31 | 0x3449e | 1 | 4 | 0 | 15 | 0 | 0x2009bf50 |
| 32 | 0x3449f | 1 | 4 | 0 | 15 | 0 | 0x2009bf50 |
| 33 | b4 0x389ff | 1 | 4 | 0 | 15 | 0 | 0x2009bf50 |
| 34 | b4 0x38a00 | 1 | 4 | 0 | 15 | 0 | 0x2009bf50 |
| 35 | 0x344a3 | 1 | 128 | 0 | 255 | 160 | 0x2009bf50 |
| 36 | 0x344a4 | 1 | 128 | 0 | 255 | 160 | 0x2009bf50 |
| 37 | 0x344a5 | 1 | 128 | 0 | 255 | 160 | 0x2009bf50 |
| 38 | 0x344a6 | 1 | 1 | 0 | 2 | 0 | 0x2009bf50 |
| 39 | 0x344a7 | 1 | 1 | 0 | 2 | 0 | 0x2009bf50 |
| 40 | 0x344a8 | 1 | 1 | 0 | 2 | 0 | 0x2009bf50 |
| 41 | 0x344a9 | 1 | 1 | 0 | 2 | 0 | 0x2009bf50 |
| 42 | 0x344aa | 1 | 1 | 0 | 2 | 0 | 0x2009bf50 |
| 43 | 0x344ab | 1 | 1 | 0 | 2 | 0 | 0x2009bf50 |
| 44 | 0x344ac | 1 | 1 | 0 | 2 | 0 | 0x2009bf50 |
| 45 | 0x344ad | 1 | 1 | 0 | 2 | 0 | 0x2009bf50 |
| 46 | 0x344ae | 1 | 1 | 0 | 2 | 0 | 0x2009bf50 |
| 47 | 0x344af | 1 | 1 | 0 | 2 | 0 | 0x2009bf50 |
| 48 | 0x344b0 | 1 | 1 | 0 | 2 | 0 | 0x2009bf50 |
| 49 | 0x344b1 | 1 | 1 | 0 | 2 | 0 | 0x2009bf50 |
| 50 | 0x344b2 | 1 | 128 | 0 | 255 | 80 | 0x2009bfc8 |
| 51 | 0x344b3 | 1 | 128 | 0 | 255 | 80 | 0x2009bfcc |
| 52 | 0x344b4 | 1 | 2 | 0 | 20 | 0 | 0x2009bf14 |
| 53 | 0x344b5 | 1 | 0 | 0 | 3 | 0 | 0x2009bfd0 |
| 54 | 0x344b6 | 1 | 75 | 20 | 130 | 80 | 0x2009bfe0 |
| 55 | RAM 0x204106af | 1 | 0 | 0 | 1 | 0 | 0x2009bf14 |

### 5.5 CI-V `1A 05` mapping (table 0x202e8872, 351 x 4 bytes) [C]

The entry for item N (BCD 0001-0351, converted to binary by 0x201083e8) is
`{u8 fmt, u8 kind, u16 idx}`:
- **kind 0:** `idx` is a menu-table index. `fmt` picks one of 24 format cases in
  `civ_1a_05_set_menu_item` 0x200152d0 / `civ_1a_05_read_menu_item` 0x2001ae2c. Inferred from
  the items they serve:
  - 0 one byte as 2 BCD digits
  - 2 0..255 as 4 digits
  - 3 4-digit number
  - 4 time; 5 UTC offset; 6 date
  - 7 split offset
  - 8 band-edge pair
  - 9 TBW pair
  - 10 RGB colour
  - 11/13 IP address; 12/14 gateway/DNS
  - 15/16/17 strings
  - 18 UDP port
  - 19 HPF/LPF pair
  - 20 alarm area
  - 21 auto repeater
  - 22 APRS symbol
  - 23 APRS object/time.
- **kind 1:** items 0321-0337 go to the level table (5.4).
- `civ_1a_05_lookup` 0x20015174 rejects items outside 1..0x15f, and asks 0x20087f38 whether
  the item is available for this destination. Item 0x38 becomes 0x39 when destination bit
  0x204103ef[2]&2 is set [C].

The per-item mapping is the *1A 05* column of 5.3. Spot checks against Icom's CI-V guide:
- 0072/0073 = REF Adjust (coarse/fine)
- 0152 = LCD Backlight
- 0178 = System Language
- 0147-0149 = UDP control/serial/audio ports, defaults 50001-50003. [C]

## 6. Wear-levelled operating record

- RAM 0x20482a55, 0x2ce bytes. It sits directly before the calibration working copy
  0x20482d23 [C].
- It is stored in eight slots of 0x300 bytes at L 0x38ec0 + slot*0x300, with the current slot
  in L 0x3fc80 [C].
- `wearlevel_load` 0x20053b38 reads slot `s` (forced to 0 if >= 8), 0x2d0 bytes, into a staging
  copy at 0x204271d6, then copies 0x2ce bytes into RAM [C].
- `wearlevel_save_step` 0x20053c34 runs from the main loop [C]:
  - If the slot is unchanged, it writes only the differing parts of each 32-byte piece.
  - If the slot changed (`wearlevel_advance_slot` 0x20053bb8 rotates it), it rewrites the
    whole record into the new slot, and only then updates 0x3fc80.
  - Verifier [C]: the rotation trigger is a write counter, not a heuristic. Every 25 ticks the
    RAM record is compared with the staged copy 0x204274a6; on a change it is copied there and,
    after a further 13-tick debounce, `wearlevel_advance_slot` increments the u16 at record
    +0x2ce (bytes 0x2ce-0x2cf of each 0x2d0 slot, i.e. the two stored bytes beyond the 0x2ce RAM
    record) and moves to the next slot only when that counter wraps to 0, i.e. once every 65536
    saves. Each save pass then writes the 0x2d0 bytes in 32-byte pieces, differing spans only.
  - A power cut therefore leaves the old slot valid.
- What it holds: per-band VFO records of 0x49 (73) bytes, the same record size as a memory
  channel's 0x25 + 0x10 plus the preset split. They are read at slot+0x49*band and
  slot+0x98+... by the SD export 0x200247e4. Live band and VFO state is here, which is why it
  is the record that changes most often [I].
- Older layouts: 8 x 0x140 at 0x37280 (V2.92-V3.91) and at 0x37680 (V4.62). 1.31 moved the
  slots to 0x38ec0 and grew them to 0x300 [C, from the loaders' constants].
- The bring-up note that choosing System Language writes L 0x39d46 fits this record:
  0x39d46 is slot 4 + 0x286 [I].

## 7. Signature, markers, resets

### 7.1 Signature at L 0x3fcc0 (16 bytes) [C]
- The normal value is `SX3913 V5.41-E00` (`-J00` in J builds). It is written last by
  `sig_write_current` 0x20067f60.
- `sig_invalidate` 0x20067f84 writes 16 x 0xff. This is the first step of an all reset, a
  settings-load and an up-conversion.
- `sig_mark_partial` 0x20067f94 overwrites the first 7 bytes with `Partial`, giving
  `PartialV5.41-E00`. `sig_mark_vfo_reset` 0x20067fa4 overwrites them with `VFO Rst`.
- `sig_check` 0x20068014 accepts all three forms. At boot, a `Partial` or `VFO Rst` prefix
  means a reset was interrupted, and it is redone (0x2006b374 / 0x2006b380).
- So the signature is also a crash-safe intent log [C].

### 7.2 Other markers [C]
- L 0x3ff80, 128 bytes: `SX3913 V0.9P-000Chip2` plus spaces. If it is missing (a blank or
  replaced EEPROM), boot:
  - invalidates the signature;
  - sets the default destination (0x203086a4);
  - loads the default calibration table and saves it;
  - writes the marker.
  This is the only path that writes default calibration.
- L 0x3a6f0, 16 bytes: `IcomCloneFormat3`. If it is missing, or format byte 0x3315b != 7,
  boot does an All Reset.

### 7.3 Reset kinds [C unless noted]

| Request | Path | What changes |
|---|---|---|
| All Reset (MENU > SET > Others > Reset > All Reset; CI-V `1A D0`, no password) | mode 3 -> `cal_load(0)` + `settings_all_reset` + 0x200875a8 + 0x200ccfac | Everything is defaulted. `settings_load_defaults(1,0)` also clears memory channels (0x20085ff4), satellite memories (0x200ccc0c), presets (0x200ad0cc), repeater list (0x200c5ddc), GPS memories (0x200f36b4), the 0x3314b text (0x200242b0), the clock (0x2023abd8) and more, then writes format byte 7. **Calibration, MAC and destination are kept.** |
| Partial Reset (menu) | mode 5 -> `settings_partial_reset` | Menu items are defaulted except REF Adjust and network. Memories, call signs, lists, cal and MAC are kept. |
| VFO reset | `sig_mark_vfo_reset` from the SD-load epilogue 0x20022ad8, then `settings_vfo_reset` at next boot | VFO/operating state only [I] |
| Power-on key combination | `boot_reset_keycombo` 0x2006af8c: front-register byte 0x2047a03c+0xf has bits 0x80 and 0x08 at boot | All Reset [I]: which keys those bits are belongs to 12-front |
| Destination changed | `dest_boot_check` 0x20084c00 returns 1 when the region class of 0x3fc81 changes | All Reset |
| Signature/format/clone marker bad | boot checks | All Reset, unless the signature matches an older layout (section 8) |
| `1A E1` (no password, needs adjust state not busy) | mode 2 | reload settings and calibration from EEPROM (leave adjust mode without saving) |

## 8. Settings version up-conversion (E1.50)

Table `settings_upconv_table` 0x202efa38, seven 28-byte entries
`{char* sig, u32 idx, u32 imgsize, up, down, load, probe}` [C]:

| idx | Signature | imgsize | up | down | load | probe |
|---|---|---|---|---|---|---|
| 1 | V2.92 | 0x37400 | 0x200b9a78 | 0x200bad70 | 0x200b9914 | 0x200b99f4 |
| 2 | V3.62 | 0x37400 | 0x200bc174 | 0x200bd188 | 0x200bc014 | 0x200bc0f4 |
| 3 | V3.91 | 0x37400 | 0x200be2dc | 0x200bf67c | 0x200be170 | 0x200be250 |
| 4 | V4.62 | 0x37800 | 0x200c09e0 | 0x200c0d58 | 0x200c087c | 0x200c095c |
| 5 | V4.72 | 0x39200 | 0x200c1270 | 0x200c2208 | 0x200c10cc | 0x200c11ac |
| 6 | V4.92 | 0x39200 | 0x200c3280 | 0x200c3f24 | 0x200c311c | 0x200c31fc |
| 7 | V5.41 (current) | 0x39200 | 0x2005a5a8 | - | 0x200c4c04 | 0x200c4ce4 |

The boot flow [C]:
1. `settings_upconv_probe` 0x2005b494 reads 0x3fcc0 through RIIC and compares it with entries
   0-5.
2. On a match, it calls that entry's `probe`. The probe reads a few old fields (language,
   display type, LCD backlight, stored at block-2 +0x3ed) so the UI can come up correctly
   before conversion.
3. `settings_upconv_run` 0x2005b524 calls `load`, which reads the whole old layout into SDRAM
   at 0x0c2675c0. Each loader reads the pre-block header, the five blocks at their old
   addresses, 0x3fc80 and the old wear slots.
4. `settings_upconv_chain` 0x2005b3dc then applies the up-converters from that version to the
   current one.
5. On success, `settings_upconvert_and_commit` 0x2006824c:
   - invalidates the signature;
   - writes the image back (0x2005b2b8, 0x400-byte pieces, only pieces that differ);
   - copies the blocks and the wear record to RAM and flushes;
   - writes the clone marker and the new signature.
6. On failure the signature stays foreign, and `sig_check` sends the boot to All Reset.

Down-converters are present but nothing on the boot path calls them. (Verifier [C]: they
*are* used, by the SD settings save: `icf_save_prepare` 0x2005af9c loops from entry 5 down to
the target and calls each entry's `down` at 0x2005aff8 when SET > SD > **Save Form** (block-2
+0x44e, item 434, 0..6) selects an older layout. The V5.41 entry's `up` 0x2005a5a8 is a no-op
returning 0.) A downgrade of the firmware therefore resets, and an upgrade from any listed layout converts. Per-version layouts and signatures are
in `firmware-versions-diff.md` section 4 (fwdiff-a); the 1.30->1.31 conversion was confirmed on
the emulator in `results.md`. E1.50 adds the V4.92 entry and keeps the 1.40 layout, so
J1.4x -> 1.50 converts with the signature bump only [I].

## 9. Destination, MAC, power flags, clock, journals

- **Destination** (L 0x3fc81, 4 bytes; RAM 0x204103ef) [C]:
  - `dest_boot_check` 0x20084c00 loads it and takes the live code from 0x204799dc+0x464..0x466
    (supplied by the hardware/version path, see 14-misc).
  - It saves the record if different, and sets 0x204103ed = 1 or 2 from bits 2/3 of byte 2.
  - It returns "reset" if the folded region class (`dest_region_class` 0x20084530) changed.
  - CI-V `1A D5` returns the three bytes bit-reversed as 6 nibbles (0x20084d04 / 0x2001b7cc).
- **MAC** (L 0x3fcd0, valid only when L 0x3fce0 holds `SX3913 V0.00-000`) [C]:
  - With no marker, the radio uses 00:90:C7:FF:FF:FF (Icom OUI 00:90:C7).
  - CI-V `1A D7` with the password `SX-3913 MAC Write` sets the permit 0x20410681. It is
    refused when 0x20410054[6]==1.
  - The MAC is then staged through `mac_stage` 0x20053a90 from the LAN side (0x201f945c) and
    committed by `mac_commit` 0x20053ac8.
  - `1A D7` exists only in 1.50 (E and J). The storage and marker go back to at least 1.31.
  - SQ6EMM's table lists 9700 `D7` as "model string"; for the 9700 it is the MAC write.
- **Power flags** L 0x3fb40 (u16, RAM 0x2041065a; bit 7 of byte 0 = "was on") [C]. They are
  written on change by 0x20068d24, read once at boot by 0x2006b6e4. The emulator seed holds
  0x6f 0x00; the other bits are [U].
- **Clock backup** L 0x3fb46 (9 bytes + sum) and L 0x3fb50 (10 bytes + sum). They are written
  at power-off by 0x20051e94, verified and restored by 0x20051d60 (mode 0xc path); a bad sum
  gives the default clock [I: the date/time content is inferred from 0x2023ac04/0x2023ac4c].
- **Bulk-write journals** 0x3fb43/44/45 [C]:
  - A bulk importer sets its flag to 1 before rewriting the repeater list, the call-sign
    memories or the GPS memories (0x2002df90, 0x2002de40, 0x2002e5e0/0x2002e7c8), and clears
    it after.
  - At boot `eeprom_journals_recover` 0x2002ff04 re-initialises any list whose flag is still
    set.
  - The resets clear all three (0x2002fee4).

## 10. Memories and lists: EEPROM, not SD

Memory channels (all 3 bands, including scan edges and call channels), satellite memories,
presets, the 2500-entry repeater list with 50 group names, MY/UR call signs, GPS memories and
group names are all EEPROM-resident (section 4) [C for memories, repeater list and UR
call/names; I for the rest]. The SD card is used only for import and export:
- `sd_export_settings` 0x200247e4 reads them out of the EEPROM.
- SD load commits through 0x200dd4c8 -> 0x20024654 -> `sd_import_finish` 0x20022ad8.
- The bulk importers above handle the lists.

Memory-channel record (53 bytes) = 0x25-byte body + 0x10-byte name. The CI-V `1A 00` memory
format (wfview/Icom guide, 67 bytes) is a re-encoding of it; the body's field layout belongs
to 06-radio-core / 04-civ [I].

## 11. Calibration

### 11.1 Storage and life cycle [C]
- L 0x3fd00, 0xce (206) bytes.
- `cal_load` 0x2000657c reads it into the shadow 0x204119f2 and copies it to the working copy
  0x20482d23. It then:
  - zeroes the u16 "MIN" power points (+0x12, +0x1c, +0x26);
  - mirrors the 100% drive bytes (+0x34, +0x39, +0x3e -> +0xad, +0xb0, +0xb5);
  - mirrors the 100% u16 values (+0x1a, +0x24, +0x2e -> +0xb9, +0xbf, +0xc9).
- `cal_save(force)` 0x20007558 writes the differing span, or the whole record, at
  0x3fd00 + offset.
- `cal_load_factory_defaults` 0x20008370 copies the 0xce-byte default table 0x202e7f29.
  **That table is byte-identical in all 31 official releases** [C]. It is used only when the
  Chip2 marker is missing (section 7.2).
- The adjust mode edits the working copy, and the per-item save path (0x200075bc) calls
  `cal_save(0)`.

### 11.2 Calibration record layout (offsets into 0x20482d23 / L 0x3fd00)

| Off | Size | Field | Adjust item(s) | Tag |
|---|---|---|---|---|
| 0x00-0x11 | 9 x u16 (0..0x3ff) | S-meter points: VHF S0, S9, S9+60; UHF S0, S9, S9+60; 1.2G S0, S9, S9+60 (ADC counts) | 22-30 | [C] |
| 0x12-0x1b | 5 x u16 | VHF power-curve reference, points MIN/1%/10%/50%/100% (MIN zeroed at load) | 44-48 | [I] |
| 0x1c-0x25 | 5 x u16 | UHF power-curve reference | 61-65 | [I] |
| 0x26-0x2f | 5 x u16 | 1.2G power-curve reference | 78-82 | [I] |
| 0x30-0x34 | 5 x u8 | VHF power drive set points MIN/1/10/50/100% (loaded into the test-power variable 0x20410624 when the item is entered) | 44-48, AM ratio uses 100% | [C] |
| 0x35-0x39 | 5 x u8 | UHF drive set points | 61-65 | [C] |
| 0x3a-0x3e | 5 x u8 | 1.2G drive set points | 78-82 | [C] |
| 0x3f | u8 | POWER DOWN (reduced-power drive) | 10 | [C] |
| 0x40-0x6e | 47 | ALC, DRIVE (17/23/23 sub-steps), ID-APC, SWR2 tables for the three bands (auto-measured items; offsets not resolved) | 54-57, 72-74, 89-91 | [U] |
| 0x6f | u8 | TX Total VHF Gain | 43 | [C] |
| 0x70-0x77 | 8 | VHF TX tables (continued) | | [U] |
| 0x78 | u8 | TX Total UHF Gain | 60 | [C] |
| 0x79-0x86 | 14 | UHF TX tables (continued) | | [U] |
| 0x87 | u8 | TX Total 1.2G Gain | 77 | [C] |
| 0x88-0x8a | 3 | 1.2G TX (continued) | | [U] |
| 0x8b-0x92 | 8 x u8 | RX total gain: VHF PRE OFF/ON, UHF PRE OFF/ON, 1.2G-A PRE OFF/ON, 1.2G-B PRE OFF/ON (the "ref" item reads, the "set" item stores) | 97-115 | [C] |
| 0x93 | u8 | REF OSC 1 (reference oscillator coarse trim) | 92 | [C] |
| 0x94-0x96 | 3 x u8 | FINAL Id reference VHF/UHF/1.2G (bias current) | 11, 13, 15 | [C] |
| 0x97-0x99 | 3 x u8 | DRIVER Id reference VHF/UHF/1.2G | 12, 14, 16 | [C] |
| 0x9a-0x9c | 3 x u8 | FIDV (final Id vs Vd) VHF/UHF/1.2G | 33, 36, 39 | [C] |
| 0x9d-0x9f | 3 x u8 | DIDV (driver) VHF/UHF/1.2G | 34, 37, 40 | [C] |
| 0xa0-0xa2 | 3 x u8 | ID APC reference VHF/UHF/1.2G (current-limit APC) | 17-19 | [C] |
| 0xa3 / 0xa4 | u8, u8 | VD APC START / VD APC 75% (supply-voltage fold-back) | 20, 21 | [C] |
| 0xa5-0xa7 | 3 x u8 | AM carrier ratio VHF/UHF/1.2G | 53, 71, 88 | [C] |
| 0xa8-0xab | 4 | | | [U] |
| 0xac-0xb6 | 11 x u8 | power-balance per PA chain at 100%: VHF1, VHF2, VHF3; UHF1-UHF4; 1.2G1-1.2G4 (order ac=VHF1, ad=VHF2, ae=VHF3, af=UHF1, b0=UHF2, b1=UHF3, b2=UHF4, b3=1.2G1, b4=1.2G2, b5=1.2G3, b6=1.2G4) | 48-51, 65-69, 82-86 | [C] |
| 0xb7-0xcc | 11 x u16 | the same chains' 100% u16 reference (VHF1 b7, VHF2 b9, VHF3 bb, UHF1 bd, UHF2 bf, UHF3 c1, UHF4 c3, 1.2G1 c5, 1.2G2 c7, 1.2G3 c9, 1.2G4 cb) | same | [C] |
| 0xcd | u8 | REF OSC 2 (fine trim) | 93 | [C] |

Thermistor levels (items 94-96, "VTHML/UTHML/12THML LEVEL") are display-only ADC readings, not
stored. CI-V `1A E7` returns them as ADC*255/1023 when the current item is 0x5e/0x5f/0x60 [C].
**Temperature is therefore measured but not calibrated** [I].

What is calibrated, in summary:
- frequency reference (2 trims)
- S-meter (3 points x 3 bands)
- RX gain (PRE on/off per band, with two 1.2G paths A/B)
- TX gain per band
- power curve (5 points x 3 bands)
- per-PA-chain balance (11 chains)
- driver/final bias currents and their Vd compensation
- current-limit and voltage-limit APC
- AM carrier ratio
- ALC, drive and SWR-bridge tables

**Not stored:** Po, ALC, SWR, Id and Vd meter scale constants beyond the above. Those meters are
presumably derived from the power-curve and SWR2 items [I].

### 11.3 How the calibration is used (consumers of 0x20482d23) [C sites, I semantics]
- **VD APC:** 0x20055084 builds supply-voltage thresholds into 0x20427784 as
  `(table[dest][i] + cal[0xa3|0xa4]) * 1754/100 * 1023/3300`. The per-destination base table
  is at 0x202ed946.
- **Power control:** 0x20055174 and 0x2005556c (+0x30/+0x33/+0x34) and 0x2007fccc/0x2007fd40
  (+0x34) take the drive bytes. 0x200555d0 reads +0x6a.
- **REF:** `ref_osc_get` 0x200c5028 picks the reference trim. If Sync-to-REF-IN is active, it
  uses the sync result (0x20482df2); in adjust mode, cal +0x93 / +0xcd; otherwise the user's
  REF Adjust items in block 2 (0x33fef / 0x33ff0 via RAM 0x2048121a/b). So user REF Adjust
  and factory REF OSC are separate *storage*, but they are not independent: All Reset copies
  cal +0x93/+0xcd into the user REF Adjust items (0x20087910), so after a reset the user trim
  starts at the factory value. (A further branch: sync state 2 with 0x20482df2+0x29 set uses
  +0x2a.) [C, verify] A successful sync can store into cal +0x93 / +0xcd
  (0x200c4f94).
- 0x20087914 (+0x93) and 0x20087950 (+0xcd): `menu_default_apply` seeding REF Adjust on All Reset [C, verify].
- Others: 0x2000f8dc, 0x2003a5bc, 0x2009970c (+0x0f), 0x200b81d8 [U].

### 11.4 Adjust (service) mode

**Entry** [C]:
- CI-V `1A E0` with data `SX-3913 Adjust` calls `system_request_restart(1)`. The dispatcher sets
  `adjust_mode_flag` 0x2041061b = 1 (copied to 0x204799dc+0x3c), and the radio restarts into
  the adjust UI.
- No key-combination entry was found. The only other writers of mode 1/0xa are the
  test-sequence return paths (0x2000e574, 0x20079b28).

**CI-V service set** (the 9700 has D0 D2 D5 D6 D7 E0-E7) [C]:

| Cmd | Handler | Password | Action |
|---|---|---|---|
| `1A D0` | 0x20017078 | none | restart mode 3 = **All Reset** |
| `1A D2` | 0x2001708c | `SX-3913 DV Check` | DV self-test (0x2022ddd8), once (0x2041039f) |
| `1A D5` | 0x2001b7cc (read) | none | destination, 6 nibbles |
| `1A D6` | 0x2001b81c (read) | none | ADC (0x20099e58) *255/1023 |
| `1A D7` | 0x200170d0 | `SX-3913 MAC Write` | enable MAC write (1.50 only) |
| `1A E0` | 0x20017118 | `SX-3913 Adjust` | restart into adjust mode |
| `1A E1` | 0x2001714c | none | if adjust idle: restart mode 2 (reload: leave without saving) |
| `1A E2 n` | 0x20017170 -> 0x20006d34 | none | n=6..9: restart into test sequence 0/0x1b/0x29/0x34 (mode 4); else select adjust item n |
| `1A E3` | 0x200171bc -> 0x20006dec | none | execute the current item's action (type) |
| `1A E4` | 0x2001b844 (read) | none | adjust state byte 0x204119c4+0xa |
| `1A E5 i v` | 0x200171dc -> 0x200072a8 | none | write value v to the cal field of the current item (range per subtype: 1..100, 0..255, <0x400 for S-meter, <=0x8a for VD APC) and mark it changed |
| `1A E6` | - | | entry with no handlers |
| `1A E7` | 0x2001b854 (read) | none | thermistor ADC for items 94-96 |

**State** 0x204119c4: +0 page, +1 line, +2 current item, +3 busy, +5 running, +8 u16 step,
+0xa sub-state. Item = sum of page sizes (0x202e74ed) + line (0x20108958) [C/I].

**Item table** 0x202e7504: 117 entries of `{u16 step, u8 type, u8 subtype, char* name}`. `step`
indexes the 187-entry 7-byte step table 0x202e7a0c, which describes the radio configuration
for each adjust step: band code 0x11/0x15/0x1b TX VHF/UHF/1.2G, 0x12/0x16/0x1c/0x19 RX, mode and
path bits. Multi-step items run consecutive steps; DRIVE has 17 (VHF) or 23 (UHF, 1.2G).
`type` selects the measuring/automatic action, `subtype` the storage rule used by `1A E5`
[C layout, I semantics]. Items 0-5 are blank page fillers; items 41, 58 and 75 are band headers.


## 12. v14 (SQ6EMM) differences

v14 is E1.50 patched in place. All the tables listed below are byte-identical between the two
images [C]:
- block table
- menu table (except the TX Delay rows)
- `1A 05` table
- level table
- up-conversion table
- adjust item and step tables
- default calibration
- the adjust module 0x20005e00-0x20008700
- the settings differ

The changes in this subsystem [C]:

| Site (E1.50 call) | v14 | Effect |
|---|---|---|
| 0x2006b254, 0x2006a198, 0x2006a228: `bl wearlevel_load` | `bl 0x2040d96c` | also loads SQ6EMM's record (0x2040f350 -> 0x2040d848: 0x80 bytes from **L 0x3e000**) |
| 0x200b8f5c: `bl wearlevel_save_step` | `bl 0x2040d97c` | also saves that record when dirty (0x2040d8f0), checksum at +8 (0x2040d81c) |
| 0x200520a0: `bl wearlevel_flush_all` (power-off) | `bl 0x2040d994` | flush plus record save |
| 0x2006a0ac: `bl sig_write_clone_marker` (All Reset) | `bl 0x2040d9a4` | zeroes the record (RAM 0x2040a340 + 0xc..0x7f), writes it to 0x3e000, then the clone marker |
| menu items 48-50 (TX Delay 144/430/1200), descriptors 0x202fa1bc / 0x202fa1f8 / 0x202fa234 (0x202fa1cc is item 48's max field) | max 5 -> 13 | longer TX-delay choices (new choice texts) |

So v14 adds a 128-byte EEPROM record at L 0x3e000, which stock leaves unused. Stock firmware
neither reads nor clears it; going back to E1.50 leaves it in place [I]. The settings
signature is unchanged (`V5.41-E00`), so moving between E1.50 and v14 keeps settings [C].
The extra SET page (Transverter/Apps) is in the changed data region 0x202f6ab8-0x202f84ec
(13-v14-icap).

## 13. Across versions

- **Block layouts and signatures:** see `firmware-versions-diff.md` section 4. Seven signatures
  from V2.92 to V5.41. The wear slots moved and grew in 1.31.
- **Up-conversion:**
  - Up to 1.30 any change of signature reset everything.
  - 1.31 introduced the table (5 entries); 1.40 and 1.50 have 6 old entries.
  - E1.50 is the first E build to know V4.92.
  - Downgrades always reset.
- **Default calibration table:** identical in all 31 [C].
- **Adjust items** (names checked) and the `1A E0` password: identical in all 31 [C].
- **`1A D7` MAC Write:** only in 1.50-E and 1.50-J [C].
- **The other service subs** (D0 D2 D5 D6 E0-E7): present in every release [C].
- **The fixed records** (0x3fcd0/0x3fce0/0x3fd00/0x3fc81/0x3a6f0): referenced from 1.31,
  1.44-J and 1.50 [C]; earlier releases not checked.

## 14. Adjust items (E1.50, table 0x202e7504)

Columns: item number, step index, action type, `1A E5` subtype, the firmware's item name, and
where `1A E5` stores the value.

| # | Step | Type | Sub | Name | Cal field |
|---|---|---|---|---|---|
| 6 | 0x01 | 1 | 0 | KEY Check |  |
| 7 | 0x01 | 1 | 0 | VR Check |  |
| 8 | 0x01 | 1 | 0 | LED Check |  |
| 9 | 0x01 | 1 | 0 | TW Calibration Check |  |
| 10 | 0x01 | 9 | 1 | POWER DOWN | +0x3f |
| 11 | 0x01 | 20 | 3 | VHF FINAL ID REF | +0x94 |
| 12 | 0x01 | 20 | 3 | VHF DRIVER ID REF | +0x97 |
| 13 | 0x01 | 20 | 3 | UHF FINAL ID REF | +0x95 |
| 14 | 0x01 | 20 | 3 | UHF DRIVER ID REF | +0x98 |
| 15 | 0x01 | 20 | 3 | 1.2G FINAL ID REF | +0x96 |
| 16 | 0x01 | 20 | 3 | 1.2G DRIVER ID REF | +0x99 |
| 17 | 0x01 | 10 | 4 | ID APC REF VHF | +0xa0 |
| 18 | 0x01 | 10 | 4 | ID APC REF UHF | +0xa1 |
| 19 | 0x01 | 10 | 4 | ID APC REF 1.2G | +0xa2 |
| 20 | 0x01 | 11 | 5 | VD APC START | +0xa3 |
| 21 | 0x01 | 11 | 5 | VD APC 75% | +0xa4 |
| 22 | 0x02 | 18 | 12 | VHF S0 LEVEL | +0x00 u16 |
| 23 | 0x02 | 18 | 12 | VHF S9 LEVEL | +0x02 u16 |
| 24 | 0x02 | 18 | 12 | VHF S9+60 LEVEL | +0x04 u16 |
| 25 | 0x03 | 18 | 12 | UHF S0 LEVEL | +0x06 u16 |
| 26 | 0x03 | 18 | 12 | UHF S9 LEVEL | +0x08 u16 |
| 27 | 0x03 | 18 | 12 | UHF S9+60 LEVEL | +0x0a u16 |
| 28 | 0x04 | 18 | 12 | 1.2G S0 LEVEL | +0x0c u16 |
| 29 | 0x04 | 18 | 12 | 1.2G S9 LEVEL | +0x0e u16 |
| 30 | 0x04 | 18 | 12 | 1.2G S9+60 LEVEL | +0x10 u16 |
| 31 | 0x05 | 19 | 0 | VDL IDL SET |  |
| 32 | 0x07 | 1 | 0 | VHF ID SET |  |
| 33 | 0x08 | 4 | 7 | VHF FIDV | +0x9a |
| 34 | 0x0a | 4 | 7 | VHF DIDV | +0x9d |
| 35 | 0x0c | 1 | 0 | UHF ID SET |  |
| 36 | 0x0d | 4 | 7 | UHF FIDV | +0x9b |
| 37 | 0x0f | 4 | 7 | UHF DIDV | +0x9e |
| 38 | 0x11 | 1 | 0 | 1.2G ID SET |  |
| 39 | 0x12 | 4 | 7 | 1.2G FIDV | +0x9c |
| 40 | 0x14 | 4 | 7 | 1.2G DIDV | +0x9f |
| 41 | 0x00 | 1 | 0 | TX VHF |  |
| 42 | 0x16 | 1 | 0 | TX POWER VHF SET |  |
| 43 | 0x17 | 21 | 10 | TX Total VHF Gain | +0x6f |
| 44 | 0x18 | 6 | 2 | POWER VHF2 MIN | drive +0x30, meas +0x12 u16 [I] |
| 45 | 0x18 | 6 | 2 | POWER VHF2 1% | drive +0x31, meas +0x14 u16 [I] |
| 46 | 0x18 | 6 | 2 | POWER VHF2 10% | drive +0x32, meas +0x16 u16 [I] |
| 47 | 0x18 | 6 | 2 | POWER VHF2 50% | drive +0x33, meas +0x18 u16 [I] |
| 48 | 0x18 | 6 | 2 | POWER VHF2 100% | drive +0x34, meas +0x1a u16 [I]; bal +0xad, u16 +0xb9 |
| 49 | 0x19 | 1 | 0 | POWER VHF Balance SET |  |
| 50 | 0x1a | 24 | 11 | POWER VHF1 100% | bal +0xac, u16 +0xb7 |
| 51 | 0x1b | 24 | 11 | POWER VHF3 100% | bal +0xae, u16 +0xbb |
| 52 | 0x1c | 1 | 0 | POWER AM Ratio VHF |  |
| 53 | 0x1d | 7 | 8 | POWER AM Ratio VHF | +0xa5 |
| 54 | 0x1e | 12 | 0 | ALC VHF |  |
| 55 | 0x22 | 13 | 0 | DRIVE VHF |  |
| 56 | 0x33 | 8 | 0 | ID-APC |  |
| 57 | 0x36 | 14 | 0 | SWR2(VHF) |  |
| 58 | 0x00 | 1 | 0 | TX UHF |  |
| 59 | 0x38 | 1 | 0 | TX POWER UHF SET |  |
| 60 | 0x39 | 21 | 10 | TX Total UHF Gain | +0x78 |
| 61 | 0x3a | 6 | 2 | POWER UHF2 MIN | drive +0x35, meas +0x1c u16 [I] |
| 62 | 0x3a | 6 | 2 | POWER UHF2 1% | drive +0x36, meas +0x1e u16 [I] |
| 63 | 0x3a | 6 | 2 | POWER UHF2 10% | drive +0x37, meas +0x20 u16 [I] |
| 64 | 0x3a | 6 | 2 | POWER UHF2 50% | drive +0x38, meas +0x22 u16 [I] |
| 65 | 0x3a | 6 | 2 | POWER UHF2 100% | drive +0x39, meas +0x24 u16 [I]; bal +0xb0, u16 +0xbf |
| 66 | 0x3b | 1 | 0 | POWER UHF Balance SET |  |
| 67 | 0x3c | 24 | 11 | POWER UHF1 100% | bal +0xaf, u16 +0xbd |
| 68 | 0x3d | 24 | 11 | POWER UHF3 100% | bal +0xb1, u16 +0xc1 |
| 69 | 0x3e | 24 | 11 | POWER UHF4 100% | bal +0xb2, u16 +0xc3 |
| 70 | 0x3f | 1 | 0 | POWER AM Ratio UHF |  |
| 71 | 0x40 | 7 | 8 | POWER AM Ratio UHF | +0xa6 |
| 72 | 0x41 | 12 | 0 | ALC UHF |  |
| 73 | 0x45 | 13 | 0 | DRIVE UHF |  |
| 74 | 0x5c | 14 | 0 | SWR2(UHF) |  |
| 75 | 0x00 | 1 | 0 | TX 1.2G |  |
| 76 | 0x5e | 1 | 0 | TX POWER 1.2G SET |  |
| 77 | 0x5f | 21 | 10 | TX Total 1.2G Gain | +0x87 |
| 78 | 0x60 | 6 | 2 | POWER 1.2G3 MIN | drive +0x3a, meas +0x26 u16 [I] |
| 79 | 0x60 | 6 | 2 | POWER 1.2G3 1% | drive +0x3b, meas +0x28 u16 [I] |
| 80 | 0x60 | 6 | 2 | POWER 1.2G3 10% | drive +0x3c, meas +0x2a u16 [I] |
| 81 | 0x60 | 6 | 2 | POWER 1.2G3 50% | drive +0x3d, meas +0x2c u16 [I] |
| 82 | 0x60 | 6 | 2 | POWER 1.2G3 100% | drive +0x3e, meas +0x2e u16 [I]; bal +0xb5, u16 +0xc9 |
| 83 | 0x61 | 1 | 0 | POWER 1.2G Balance SET |  |
| 84 | 0x62 | 24 | 11 | POWER 1.2G2 100% | bal +0xb4, u16 +0xc7 |
| 85 | 0x63 | 24 | 11 | POWER 1.2G4 100% | bal +0xb6, u16 +0xcb |
| 86 | 0x64 | 24 | 11 | POWER 1.2G1 100% | bal +0xb3, u16 +0xc5 |
| 87 | 0x65 | 1 | 0 | POWER AM Ratio 1.2G |  |
| 88 | 0x66 | 7 | 8 | POWER AM Ratio 1.2G | +0xa7 |
| 89 | 0x67 | 12 | 0 | ALC 1.2G |  |
| 90 | 0x6b | 13 | 0 | DRIVE 1.2G |  |
| 91 | 0x82 | 14 | 0 | SWR2(1.2G) |  |
| 92 | 0x84 | 2 | 6 | REF OSC 1 | +0x93 |
| 93 | 0x84 | 2 | 6 | REF OSC 2 | +0xcd |
| 94 | 0x00 | 22 | 0 | VTHML LEVEL |  |
| 95 | 0x00 | 22 | 0 | UTHML LEVEL |  |
| 96 | 0x00 | 22 | 0 | 12THML LEVEL |  |
| 97 | 0x87 | 15 | 0 | Total Gain VHF PRE OFF ref | +0x8b |
| 98 | 0x89 | 16 | 9 | Total Gain VHF PRE OFF set | +0x8b |
| 99 | 0x8c | 15 | 0 | Total Gain VHF PRE ON ref | +0x8c |
| 100 | 0x8e | 16 | 9 | Total Gain VHF PRE ON set | +0x8c |
| 101 | 0x91 | 23 | 0 | VHF AGC set |  |
| 102 | 0x94 | 15 | 0 | Total Gain UHF PRE OFF ref | +0x8d |
| 103 | 0x96 | 16 | 9 | Total Gain UHF PRE OFF set | +0x8d |
| 104 | 0x99 | 15 | 0 | Total Gain UHF PRE ON ref | +0x8e |
| 105 | 0x9b | 16 | 9 | Total Gain UHF PRE ON set | +0x8e |
| 106 | 0x9e | 23 | 0 | UHF AGC set |  |
| 107 | 0xa1 | 15 | 0 | Total Gain 1.2GA PRE OFF ref | +0x8f |
| 108 | 0xa3 | 16 | 9 | Total Gain 1.2GA PRE OFF set | +0x8f |
| 109 | 0xa6 | 15 | 0 | Total Gain 1.2GA PRE ON ref | +0x90 |
| 110 | 0xa8 | 16 | 9 | Total Gain 1.2GA PRE ON set | +0x90 |
| 111 | 0xab | 23 | 0 | 1.2GA AGC set |  |
| 112 | 0xae | 15 | 0 | Total Gain 1.2GB PRE OFF ref | +0x91 |
| 113 | 0xb0 | 16 | 9 | Total Gain 1.2GB PRE OFF set | +0x91 |
| 114 | 0xb3 | 15 | 0 | Total Gain 1.2GB PRE ON ref | +0x92 |
| 115 | 0xb5 | 16 | 9 | Total Gain 1.2GB PRE ON set | +0x92 |
| 116 | 0xb8 | 23 | 0 | 1.2GB AGC set |  |

## 15. Functions identified

All ARM. Roles as in the text; the same list with more detail is in the private JSON.

| Address | Image | Name | Prototype | Role | Tag |
|---|---|---|---|---|---|
| 0x2000617c | e150 | `adj_item_subtype` | `(u8 sel)->u8` | subtype byte (+3) of current adjust item when sel==0 | [C] |
| 0x200061a4 | e150 | `adj_item_name` | `()->char*` | name pointer of current adjust item | [C] |
| 0x200061bc | e150 | `adj_is_busy` | `()->bool` | adjust state +3 or +5 set | [I] |
| 0x200061e0 | e150 | `adj_is_running` | `()->bool` | +3 clear and +5 set | [I] |
| 0x2000620c | e150 | `adj_state_clear` | `(void)` | clear adjust state 0x204119c4 | [I] |
| 0x2000657c | e150 | `cal_load` | `(bool from_eeprom)` | read 0xce B at 0x3fd00 into shadow 0x204119f2, copy to working 0x20482d23, zero MIN power points, mirror 100% points | [C] |
| 0x200065f0 | e150 | `adj_enter_item` | `(u8 item)` | select item (page/line -> item), reload cal, preload power-step value into 0x20410624, set step index | [C] |
| 0x200068c0 | e150 | `adj_select_page_line` | `(u8)` | map page/line to item via tables 0x202e74d4..0x202e78ac | [I] |
| 0x20006984 | e150 | `adj_key_handler` | `(void)` | adjust-mode key/handler (pointer-called) | [U] |
| 0x20006c34 | e150 | `adj_run_item_type` | `(u8 type,u8)` | run the per-type action of the current item (auto measure etc.) | [I] |
| 0x20006d00 | e150 | `adj_exit_reload` | `(void)` | request restart mode 2 (leave adjust, reload) | [C] |
| 0x20006d34 | e150 | `civ_adj_select` | `(u8 n)->err` | 1A E2: n=6..9 start test sequences, else select adjust item n; checks only the busy byte, not the adjust-mode flag (verifier) | [C] |
| 0x20006dec | e150 | `civ_adj_execute` | `()->err` | 1A E3: execute current item's type action | [I] |
| 0x20006e30 | e150 | `cal_ptr_smeter` | `()->u16*` | S-meter items 0x16..0x1e -> cal+0x00..+0x10 (u16) | [C] |
| 0x20006ec0 | e150 | `cal_ptr_power_balance` | `()->u8*` | power 100% items -> cal+0xac..+0xb6 (u8) | [C] |
| 0x20007038 | e150 | `cal_ptr_vd_apc` | `()->u8*` | VD APC START/75% -> cal+0xa3/+0xa4 | [C] |
| 0x2000706c | e150 | `cal_ptr_tx_total_gain` | `()->u8*` | TX Total Gain VHF/UHF/1.2G -> cal+0x6f/+0x78/+0x87 | [C] |
| 0x200070b0 | e150 | `cal_ptr_rx_total_gain` | `()->u8*` | RX gain set items -> cal+0x8b..+0x92 | [C] |
| 0x20007160 | e150 | `cal_ptr_am_ratio` | `()->u8*` | AM ratio items -> cal+0xa5..+0xa7 | [C] |
| 0x200071a4 | e150 | `cal_ptr_id_ref` | `()->u8*` | ID REF/ID APC REF/FIDV/DIDV items -> cal+0x94..+0xa2 | [C] |
| 0x200072a8 | e150 | `civ_adj_write_value` | `(u8 sel,u16 val)->err` | 1A E5: write value into the cal field of the current item, by subtype; marks redraw | [C] |
| 0x20007558 | e150 | `cal_save` | `(bool force)` | write differing span (or all) of working cal vs shadow to 0x3fd00+off | [C] |
| 0x200075bc | e150 | `adj_save_and_refresh` | `(void)` | save cal (diff) and re-enter item | [I] |
| 0x200075ec | e150 | `adj_reenter_item` | `(void)` | re-run item entry and redraw | [I] |
| 0x2000760c | e150 | `cal_ptr_power_100_u16` | `()->u16*` | power 100% items -> cal+0xb7..+0xcb (u16) | [C] |
| 0x20007718 | e150 | `adj_mode_set` | `(u8)` | set adjust sub-state +0xa and clear +3/+4 | [I] |
| 0x20008334 | e150 | `adj_step_is_rx` | `()->bool` | step-table byte3 bits3-5 !=1 | [I] |
| 0x20008370 | e150 | `cal_load_factory_defaults` | `(void)` | memcpy 0xce-byte default table 0x202e7f29 to working cal | [C] |
| 0x200083ec | e150 | `adj_power_scale` | `(u16,u8)->u16` | scale for power-type steps 7/8 | [U] |
| 0x2000e4d0 | e150 | `adj_sequence_step` | `(void)` | test-sequence engine; at step 0x34 returns to adjust (mode 0xa) | [I] |
| 0x2000e5e4 | e150 | `adj_sequence_start` | `(u8 start)` | start sequence at step 0/0x1b/0x29/0x34 (0x2041004e) | [C] |
| 0x2000ea0c | e150 | `civ_settings_snapshot` | `(void)` | read CI-V settings 0x3401b..0x34022 early at boot | [I] |
| 0x20015174 | e150 | `civ_1a_05_lookup` | `(bcd*)->u16` | BCD item 1..0x15f -> table index, availability check | [C] |
| 0x20015208 | e150 | `civ_1a_05_set_special` | `(..)` | kind-1 items (0321..0337) | [I] |
| 0x200152d0 | e150 | `civ_1a_05_set_menu_item` | `(fmt,len,item)` | format-specific set of a menu-table variable | [C] |
| 0x20016a4c | e150 | `civ_1a_05_set` | `(frame)` | 1A 05 set: item -> table 0x202e8872 -> menu item or special | [C] |
| 0x20017078 | e150 | `civ_1a_d0_all_reset` | `(frame)` | request restart mode 3 (all reset), no password | [C] |
| 0x2001708c | e150 | `civ_1a_d2_dv_check` | `(frame)` | password 'SX-3913 DV Check' -> DV self test | [C] |
| 0x200170d0 | e150 | `civ_1a_d7_mac_write_enable` | `(frame)` | password 'SX-3913 MAC Write' -> 0x20410681=1 (E1.50 only) | [C] |
| 0x20017118 | e150 | `civ_1a_e0_enter_adjust` | `(frame)` | password 'SX-3913 Adjust' -> restart mode 1 (adjust) | [C] |
| 0x2001714c | e150 | `civ_1a_e1_reload` | `(frame)` | if adjust not busy: restart mode 2 (leave adjust/reload) | [C] |
| 0x20017170 | e150 | `civ_1a_e2_select` | `(frame)` | decode byte, call civ_adj_select | [C] |
| 0x200171bc | e150 | `civ_1a_e3_execute` | `(frame)` | call civ_adj_execute | [C] |
| 0x200171dc | e150 | `civ_1a_e5_write` | `(frame)` | decode item+value, call civ_adj_write_value | [C] |
| 0x2001adb4 | e150 | `civ_1a_05_read_special` | `(..)` | kind-1 read | [I] |
| 0x2001ae2c | e150 | `civ_1a_05_read_menu_item` | `(..)` | format-specific read | [I] |
| 0x2001b57c | e150 | `civ_1a_05_read` | `(out)` | 1A 05 read | [C] |
| 0x2001b7cc | e150 | `civ_1a_d5_read_dest` | `(out)` | 3 destination bytes as 6 nibbles | [C] |
| 0x2001b81c | e150 | `civ_1a_d6_read_adc` | `(out)` | ADC*255/1023 as BCD | [C] |
| 0x2001b844 | e150 | `civ_1a_e4_read` | `(out)` | adjust state byte +0xa | [C] |
| 0x2001b854 | e150 | `civ_1a_e7_read_adc` | `(out)` | ADC channel per item 0x5e/0x5f/0x60 (thermistors) | [C] |
| 0x20022ad8 | e150 | `sd_import_finish` | `(bool)` | SD import epilogue: sig write or 'VFO Rst' mark | [I] |
| 0x20023020 | e150 | `clone_image_write` | `(..)` | write clone-image chunks into 0x38ec0..0x3a6ff incl. marker | [I] |
| 0x200233d8 | e150 | `clone_image_read` | `(..)` | read clone-image chunks | [I] |
| 0x200234f8 | e150 | `eeprom_text16_read` | `(u8*dst)` | read 16 chars at 0x3314b masked to 7 bits | [C] |
| 0x2002421c | e150 | `mem_format_check` | `()->bool` | 1 if memory-format byte 0x3315b != 7 | [C] |
| 0x20024248 | e150 | `mem_format_write` | `(void)` | write 7 to 0x3315b | [C] |
| 0x200242b0 | e150 | `eeprom_text16_clear` | `(void)` | write 16 spaces to 0x3314b | [C] |
| 0x20024654 | e150 | `eeprom_image_write_chunks` | `(..)` | write 0x40-byte chunks from a buffer to EEPROM | [I] |
| 0x200246a8 | e150 | `eeprom_image_read_chunks` | `(..)` | read 0x40-byte chunks (base 0x39200) | [I] |
| 0x200247e4 | e150 | `sd_export_settings` | `(..)` | export: reads wear record slot, VFO records, block-3 call channel records, memories (SD settings save) | [I] |
| 0x2002de40 | e150 | `ucall_bulk_write` | `(buf,..,phase)` | journaled (0x3fb44) write of 300 x 8 B calls (0x2c95d) and 300 x 16 B names (0x2d2bd) | [C] |
| 0x2002df90 | e150 | `rptlist_bulk_write` | `(..)` | journaled (0x3fb43) write of repeater list and groups | [C] |
| 0x2002e5e0 | e150 | `gpsmem_bulk_write` | `(..)` | journaled (0x3fb45) write of GPS memories (0x307d3) and 26 group names (0x32fab) | [I] |
| 0x2002e7c8 | e150 | `gpsmem_bulk_write2` | `(..)` | second GPS memory writer (journaled 0x3fb45) | [I] |
| 0x2002fee4 | e150 | `eeprom_journals_clear` | `(void)` | clear 0x3fb43/44/45 | [C] |
| 0x2002ff04 | e150 | `eeprom_journals_recover` | `(bool flush)` | at boot redo/clean lists whose bulk write was interrupted | [C] |
| 0x2004285c | e150 | `settings_select_block` | `(void)` | copy table entry [cur] of 0x202ebea4 to working entry 0x20422bf4 | [C] |
| 0x20042888 | e150 | `settings_calc_interval` | `(void)` | sum ceil(size/32) over the 5 blocks (539 chunks) and set ticks-per-chunk = 650/total | [C] |
| 0x200428d0 | e150 | `settings_load_all` | `(void)` | for each of 5 blocks: read EEPROM into RAM block (32-byte pieces) then copy RAM to shadow | [C] |
| 0x200429b4 | e150 | `settings_diff_step` | `(void)` | compare next 32-byte chunk of current block vs shadow; write only the differing span; advance; throttled unless flush bit set | [C] |
| 0x20042acc | e150 | `settings_flush_all` | `(void)` | set force bit 0x204101bd.7 and run settings_diff_step until a full pass completes | [C] |
| 0x20042b18 | e150 | `settings_copy_shadow_to_ram` | `(void)` | memcpy shadow->RAM for all 5 blocks | [I] |
| 0x2004f454 | e150 | `eeprom_riic_write_queue` | `(u32 phys, u8*buf, u8 n)` | queue one <=64-byte chunk to RIIC0 (0xfcfee000) for page write; state at 0x204270dc | [I] |
| 0x2004f4e8 | e150 | `eeprom_riic_read_chunk` | `(u32 phys, u8*buf, u8 n)` | synchronous RIIC0 read of one <=64-byte chunk | [I] |
| 0x2004f598 | e150 | `eeprom_bb_start` | `(void)` | bit-bang I2C START on P1_0/P1_1 | [I] |
| 0x2004f670 | e150 | `eeprom_bb_stop` | `(void)` | bit-bang I2C STOP | [I] |
| 0x2004fc30 | e150 | `eeprom_chip_of` | `(u32 L)->u8` | chip index = bit 6 of logical address (busy-timer slot) | [C] |
| 0x2004fc38 | e150 | `eeprom_logical_to_phys` | `(u32 L)->u32` | phys = ((L>>6)&1)<<17 / (L>>7)<<6 / (L&0x3f); 64-byte interleave over chip pairs | [C] |
| 0x2004fc54 | e150 | `eeprom_bb_leave` | `(void)` | restore P1_0/P1_1 to RIIC0 function | [I] |
| 0x20050f9c | e150 | `eeprom_bb_restart` | `(void)` | bit-bang repeated-start helper | [U] |
| 0x20050fa4 | e150 | `eeprom_bb_write_byte` | `(u8)->ack` | bit-bang one byte, returns NAK flag | [I] |
| 0x20051bbc | e150 | `eeprom_bb_send_word_addr` | `(u16)->nak` | send 16-bit word address | [I] |
| 0x20051be0 | e150 | `eeprom_bb_send_dev_addr` | `(u32 phys)` | send device-select byte 0x50/chip | [I] |
| 0x20051be8 | e150 | `eeprom_bb_read_chunk` | `(u32 phys,u8*,u8 n)` | bit-bang random read of one chunk | [I] |
| 0x20051c68 | e150 | `eeprom_bb_enter` | `(void)` | switch P1_0/P1_1 from RIIC function to GPIO (PMC/PFC at 0xfcfe3000), save RIIC state | [I] |
| 0x20051ce4 | e150 | `eeprom_read` | `(u32 L, u8*dst, u32 n)->0` | synchronous read in <=64-byte pieces (never crossing a 64-byte block) via bit-bang; 136 callers | [C] |
| 0x20051d60 | e150 | `clock_backup_restore` | `(void)` | read 0x3fb46 (10 B) and 0x3fb50 (11 B), verify byte-sum checksums, restore clock or set default | [I] |
| 0x20051e04 | e150 | `eeprom_write` | `(u32 L, const u8*src, u32 n)->0` | queue writes in <=64-byte pieces via RIIC; sets per-chip busy timer 0x20410838[chip]=5 | [C] |
| 0x20051e94 | e150 | `clock_backup_save` | `(void)` | write 0x3fb46/0x3fb50 records with checksums at power-off | [I] |
| 0x20051f20 | e150 | `eeprom_is_idle` | `(u32 L, u32 n)->bool` | true if every chip touched by [L,L+n) has busy timer 0 (all four idle => 1) | [C] |
| 0x20052008 | e150 | `eeprom_async_service` | `(void)` | service one pending async request at 0x20427130 {state 1=read 2=write, L, buf, n} | [C] |
| 0x20052068 | e150 | `eeprom_async_drain` | `(void)` | loop eeprom_async_service until queue empty | [C] |
| 0x20052090 | e150 | `eeprom_flush_all` | `(bool save_clock)` | power-off flush: drain async, settings_flush_all, wearlevel_flush_all, optional clock save | [C] |
| 0x200520b8 | e150 | `settings_ram_restore_from_shadow` | `(void)` | copy shadows back into RAM blocks (cancel edits) and wear-level record | [I] |
| 0x200520c8 | e150 | `eeprom_read_riic` | `(u32 L,u8*,u32 n)` | synchronous read via RIIC0 (60 callers: old-layout loaders, repeater list, up-conv) | [C] |
| 0x20052140 | e150 | `eeprom_bb_page_write` | `(u32 phys,u8*,u8 n)` | bit-bang page write with ACK polling | [I] |
| 0x200521c8 | e150 | `eeprom_write_bitbang` | `(u32 L,u8*,u32 n)` | bit-bang write variant (no direct BL callers; pointer use?) | [U] |
| 0x20052264 | e150 | `eeprom_dv_record_addr` | `(struct*)->u32` | switch computing addresses in the 0x2e5af.. region (DV history/log records) | [U] |
| 0x20052a6c | e150 | `eeprom_journal_rpt_get` | `()->u8` | read 0x3fb43 (repeater-list bulk-write in progress) | [C] |
| 0x20052a88 | e150 | `eeprom_journal_rpt_set` | `(u8)` | write 0x3fb43 | [C] |
| 0x20052aa0 | e150 | `eeprom_journal_ucall_get` | `()->u8` | read 0x3fb44 (call-sign memory bulk-write in progress) | [C] |
| 0x20052abc | e150 | `eeprom_journal_ucall_set` | `(u8)` | write 0x3fb44 | [C] |
| 0x20052ad4 | e150 | `eeprom_journal_gps_get` | `()->u8` | read 0x3fb45 (GPS-memory bulk-write in progress) | [C] |
| 0x20052af0 | e150 | `eeprom_journal_gps_set` | `(u8)` | write 0x3fb45 | [C] |
| 0x20053a7c | e150 | `mac_stage_clear` | `(void)` | clear staged-MAC flags 0x204101ec | [C] |
| 0x20053a90 | e150 | `mac_stage` | `(u8 mac[6])->bool` | stage a new MAC (once) for commit | [C] |
| 0x20053ac8 | e150 | `mac_commit` | `(void)` | write staged MAC to 0x3fcd0 and marker 'SX3913 V0.00-000' to 0x3fce0 | [C] |
| 0x20053b38 | e150 | `wearlevel_load` | `(void)` | read slot index 0x3fc80 (0..7), read 0x2d0 B at 0x38ec0+slot*0x300 into 0x204271d6, copy 0x2ce to RAM 0x20482a55 | [C] |
| 0x20053bb8 | e150 | `wearlevel_advance_slot` | `(void)` | on a changed record: bump the u16 write counter at record +0x2ce, advance the slot when it wraps (every 65536 saves), arm a 0x2d0-byte save pass (verifier) | [C] |
| 0x20053c34 | e150 | `wearlevel_save_step` | `(void)` | save differing 32-byte pieces of the 0x2ce record into current slot; on slot change rewrite whole record then 0x3fc80 | [C] |
| 0x20053e04 | e150 | `wearlevel_flush_all` | `(void)` | force-run wearlevel_save_step to completion | [C] |
| 0x20053e44 | e150 | `wearlevel_shadow_init` | `(void)` | copy RAM record to both shadow halves and clear state | [C] |
| 0x2005a5a8 | e150 | `upconv_v541_final` | `()` | no-op returning 0 (identity step for the current layout) (verifier) | [C] |
| 0x2005b2b8 | e150 | `settings_image_write` | `(void)` | write SDRAM image to EEPROM from 0x33180 in 0x400 pieces, only differing pieces | [I] |
| 0x2005b34c | e150 | `settings_upconv_commit` | `(void)` | write converted image to EEPROM (0x2005b2b8) and copy blocks+wear record to RAM, flush | [C] |
| 0x2005b3dc | e150 | `settings_upconv_chain` | `(u8 idx)->int` | apply up-converters idx..current | [I] |
| 0x2005b494 | e150 | `settings_upconv_probe` | `(u8*idx, ...)->bool` | read 0x3fcc0 via RIIC and match the six old signatures; call entry probe fn | [C] |
| 0x2005b524 | e150 | `settings_upconv_run` | `(u8 idx)->int` | load old image into SDRAM 0x0c2675c0 with entry.load then chain up-converters | [C] |
| 0x2005b56c | e150 | `settings_upconv_commit_entry` | `(void)` | clear flag and tail-call commit | [C] |
| 0x20067f50 | e150 | `sig_write_chip2_marker` | `(void)` | write 128-byte 'SX3913 V0.9P-000Chip2' record to 0x3ff80 | [C] |
| 0x20067f60 | e150 | `sig_write_current` | `(void)` | write current settings signature 'SX3913 V5.41-E00' to 0x3fcc0 | [C] |
| 0x20067f70 | e150 | `sig_write_clone_marker` | `(void)` | write 'IcomCloneFormat3' to 0x3a6f0 | [C] |
| 0x20067f84 | e150 | `sig_invalidate` | `(void)` | write 16 x 0xff to 0x3fcc0 (forces all-reset if interrupted) | [C] |
| 0x20067f94 | e150 | `sig_mark_partial` | `(void)` | overwrite first 7 bytes of 0x3fcc0 with 'Partial' | [C] |
| 0x20067fa4 | e150 | `sig_mark_vfo_reset` | `(void)` | overwrite first 7 bytes of 0x3fcc0 with 'VFO Rst' | [C] |
| 0x20067fb4 | e150 | `sig_invalidate_clone_marker` | `(void)` | write 16 x 0xff to 0x3a6f0 | [C] |
| 0x20067fc4 | e150 | `sig_check_chip2_marker` | `()->int` | memcmp 0x3ff80 (128 B) vs Chip2 marker; 0 = formatted | [C] |
| 0x20068014 | e150 | `sig_check` | `()->int` | read 0x3fcc0; accept current sig or 'Partial'/'VFO Rst' prefixed variants; else -1/1 | [C] |
| 0x200680e0 | e150 | `sig_is_partial` | `()->int` | 0 if 0x3fcc0 starts with 'Partial' | [C] |
| 0x2006812c | e150 | `sig_is_vfo_reset` | `()->int` | 0 if 0x3fcc0 starts with 'VFO Rst' | [C] |
| 0x20068178 | e150 | `sig_check_clone_marker` | `(u8 strict)->bool` | 1 (bad) if 0x3a6f0 != 'IcomCloneFormat3' or format byte 0x3315b wrong | [C] |
| 0x20068224 | e150 | `settings_probe_old_layout` | `(out..)->bool` | if 0x20410666!=1 call settings_upconv_probe | [C] |
| 0x2006824c | e150 | `settings_upconvert_and_commit` | `(u8 old_idx)` | run conversion chain; on success invalidate sig, commit image, write clone marker and sig | [C] |
| 0x20068d24 | e150 | `power_flags_save` | `(void)` | write 0x2041065a to 0x3fb40 if changed | [C] |
| 0x20069cd4 | e150 | `settings_load_defaults` | `(bool full, bool partial)` | menu defaults + every subsystem default initialiser; full&&!partial also clears memories, call signs, GPS, presets, clock | [C] |
| 0x2006a068 | e150 | `settings_partial_reset` | `(void)` | mark 'Partial'; defaults(1,1); flush; write sig; clear journals | [C] |
| 0x2006a090 | e150 | `settings_all_reset` | `(void)` | invalidate sig; defaults(1,0); flush; clone marker; sig; clear journals | [C] |
| 0x2006a0c8 | e150 | `system_restart_dispatch` | `(void)` | act on restart request 0x20410669: 1/0xa adjust, 2/0xb reload, 3 all reset, 5 partial reset, 6-9 test sequences | [C] |
| 0x2006af68 | e150 | `settings_vfo_reset` | `(void)` | VFO reset path: 0x200e9ee4; flush; write sig | [I] |
| 0x2006af8c | e150 | `boot_reset_keycombo` | `()->bool` | 1 if front reg 0x2047a03c+0xf has 0x80 and 0x08 set at power-on (key-combo all reset) | [I] |
| 0x2006afd8 | e150 | `mac_load` | `(void)` | if 0x3fce0 holds marker read MAC from 0x3fcd0 else use default 00:90:C7:FF:FF:FF into 0x2041067b | [C] |
| 0x2006b068 | e150 | `boot_settings_init` | `(void)` | power-on: chip2 check, cal load, MAC, settings_load_all, wear-level, up-conversion, destination, sig/format/clone checks -> reset paths | [C] |
| 0x2006b6e4 | e150 | `power_flags_load` | `(void)` | read 0x3fb40 (2 B) into 0x2041065a | [C] |
| 0x2006c2f0 | e150 | `system_request_restart` | `(u8 mode)` | store mode in 0x20410669 and trigger the restart path | [C] |
| 0x20084450 | e150 | `dest_sync_live` | `(void)` | unless override 0x204799dc+0x480 is set, copy stored 0x204103ef[0..2] to the live bytes +0x464..466; then copy live back to 0x204103ef[0..2] with byte 3 cleared (verifier: direction corrected) | [I] |
| 0x200844b4 | e150 | `dest_load` | `(void)` | read 4 B destination record 0x3fc81 into 0x204103ef | [C] |
| 0x200844c4 | e150 | `dest_save_if_changed` | `(void)` | write 0x204103ef to 0x3fc81 if different | [C] |
| 0x20084508 | e150 | `dest_set_default` | `(void)` | on blank chip: set destination from 0x203086a4 and save | [C] |
| 0x20084530 | e150 | `dest_region_class` | `(u32)->u8` | fold destination bits into a region index | [I] |
| 0x20084c00 | e150 | `dest_boot_check` | `()->bool` | load/sync/save destination; return 1 (forces all reset) when region class changed | [C] |
| 0x20084d04 | e150 | `dest_read_bitrev` | `(u8 out[3])` | bit-reverse 3 destination bytes (CI-V 1A D5) | [C] |
| 0x20085f80 | e150 | `mem_ch_eeprom_addr` | `(u8 band,u16 ch,bool name)->u32` | band base 0/0x1627/0x2c4e + (ch-1)*0x35 (+0x25 for name) | [C] |
| 0x20085ff4 | e150 | `mem_clear_all` | `(void)` | all-reset: clear memory channels | [I] |
| 0x2008651c | e150 | `mem_ch_write` | `(band,ch,..)` | write 0x59/0x25+0x10 byte memory records | [I] |
| 0x20087388 | e150 | `mem_ch_write_eeprom` | `(band,ch,rec,..)` | refresh the two cached copies 0x2047a05c (2 x 0x59) matching band/ch, then write 0x25 data + 0x10 name to EEPROM (verifier; was `mem_ch_write2`) | [C] |
| 0x200874d4 | e150 | `mem_ch_is_blank` | `(band,ch)->bool` | test bit ch-1 of block-3 bitmap 0x20482002+band*0x23c+0x384; set = channel blank (mem_ch_read then builds a default record, CI-V memory read returns 0xFF) (verifier: was `mem_ch_is_written`) | [C] |
| 0x200874fc | e150 | `mem_ch_skip_flag` | `(band,ch)->u8` | read 2-bit flag from 0x20482002+band*0x23c+0x392 | [I] |
| 0x200875bc | e150 | `mem_ch_read` | `(band,ch,u8*dst)` | read 0x25 data + 0x10 name of a memory channel | [C] |
| 0x2008778c | e150 | `menu_default_apply` | `(u16 item, bool partial)` | write menu-table default to the item var; partial skips REF Adjust, network items etc. | [C] |
| 0x20087c78 | e150 | `menu_defaults_apply_all` | `(bool partial)` | for item 0..0x1d8 call menu_default_apply | [C] |
| 0x20087ca4 | e150 | `settings_clear_misc` | `(void)` | zero 0x2ec bytes at 0x20481ae3 and 0x231 at 0x20481dcf (block 2 tail) | [I] |
| 0x2008e300 | e150 | `menu_partial_reset_confirm` | `(void)` | request mode 5 (partial reset) (pointer-called) | [I] |
| 0x2008e35c | e150 | `menu_all_reset_confirm` | `(void)` | request mode 3 (all reset) (pointer-called) | [I] |
| 0x20099e2c | e150 | `adc_read_channel` | `(u8)->u16` | 10-bit ADC by channel used by 1A E7 | [I] |
| 0x20099e58 | e150 | `adc_read_meter` | `()->u16` | 10-bit ADC value used by 1A D6 | [I] |
| 0x200acf88 | e150 | `preset_mem_write` | `(n,src)` | write preset record | [I] |
| 0x200ad0cc | e150 | `preset_mem_defaults` | `(void)` | all-reset defaults for presets | [I] |
| 0x200ad254 | e150 | `preset_mem_read` | `(n,dst)` | read 0x2e B at 0x647d+n*0x2e and 0x1b B at 0x6563+n*0x1b | [I] |
| 0x200af26c | e150 | `preset_work_read` | `(void)` | read 0x65ea/0x6618/0x633/0x663d | [I] |
| 0x200b9914 | e150 | `upconv_v292_load` | `()` | read V2.92 layout (blocks at 0x32d40.., wear slots 0x37280+n*0x140) | [C] |
| 0x200b99f4 | e150 | `upconv_v292_probe` | `(out*)` | fetch a few V2.92 fields (language, display, backlight) | [I] |
| 0x200b9a78 | e150 | `upconv_v292_to_v362` | `()` | convert V2.92 image to V3.62 | [I] |
| 0x200bad70 | e150 | `downconv_v292` | `()` | down-converter (unused by boot) | [U] |
| 0x200bc014 | e150 | `upconv_v362_load` | `()` | read V3.62 layout | [C] |
| 0x200bc0f4 | e150 | `upconv_v362_probe` | `(out*)` | probe V3.62 fields | [I] |
| 0x200bc174 | e150 | `upconv_v362_to_v391` | `()` | convert to V3.91 | [I] |
| 0x200bd188 | e150 | `downconv_v362` | `()` | down-converter | [U] |
| 0x200be170 | e150 | `upconv_v391_load` | `()` | read V3.91 layout | [C] |
| 0x200be250 | e150 | `upconv_v391_probe` | `(out*)` | probe V3.91 fields | [I] |
| 0x200be2dc | e150 | `upconv_v391_to_v462` | `()` | convert to V4.62 | [I] |
| 0x200bf67c | e150 | `downconv_v391` | `()` | down-converter | [U] |
| 0x200c087c | e150 | `upconv_v462_load` | `()` | read V4.62 layout (wear slots 0x37680+n*0x140) | [C] |
| 0x200c095c | e150 | `upconv_v462_probe` | `(out*)` | probe V4.62 fields | [I] |
| 0x200c09e0 | e150 | `upconv_v462_to_v472` | `()` | convert to V4.72 (block 5 moved 0x35840->0x37200) | [I] |
| 0x200c0d58 | e150 | `downconv_v462` | `()` | down-converter | [U] |
| 0x200c10cc | e150 | `upconv_v472_load` | `()` | read V4.72 layout (wear slots 0x38ec0+n*0x300) | [C] |
| 0x200c11ac | e150 | `upconv_v472_probe` | `(out*)` | probe V4.72 fields | [I] |
| 0x200c1270 | e150 | `upconv_v472_to_v492` | `()` | convert to V4.92 (blocks +0x40) | [I] |
| 0x200c2208 | e150 | `downconv_v472` | `()` | down-converter | [U] |
| 0x200c311c | e150 | `upconv_v492_load` | `()` | read V4.92 layout | [C] |
| 0x200c31fc | e150 | `upconv_v492_probe` | `(out*)` | probe V4.92 fields | [I] |
| 0x200c3280 | e150 | `upconv_v492_to_v541` | `()` | convert to V5.41 (layout unchanged, sig bump) | [I] |
| 0x200c3f24 | e150 | `downconv_v492` | `()` | down-converter | [U] |
| 0x200c4c04 | e150 | `upconv_v541_load` | `()` | read current layout | [C] |
| 0x200c4ce4 | e150 | `upconv_v541_probe` | `(out*)` | probe current fields | [I] |
| 0x200c5028 | e150 | `ref_osc_get` | `(bool fine)->u8` | REF trim: sync result, cal +0x93/+0xcd in adjust mode, else block-2 REF Adjust | [C] |
| 0x200c5ddc | e150 | `rptlist_defaults` | `(void)` | reset repeater list | [I] |
| 0x200c9fc8 | e150 | `rptlist_load_index` | `(void)` | read 2500-entry order table (0x37203, 0x1388 B), group table 0x3858b/0x385ef, entries 0x37 B at 0x687d | [C] |
| 0x200ccc0c | e150 | `sat_mem_clear_all` | `(void)` | all-reset: clear satellite memories | [I] |
| 0x200ccff4 | e150 | `sat_mem_read` | `(n)` | read 0x58-byte satellite memory at 0x4275+n*0x58 | [I] |
| 0x200dd104 | e150 | `settings_restore_live_net_ref` | `(void)` | write boot-time REF Adjust and network values (0x204107xx) back into block-2 EEPROM | [I] |
| 0x200dd4c8 | e150 | `sd_settings_load_commit` | `(void)` | SD settings load: invalidate sig/clone, write image, keep options, restore live values, finish | [I] |
| 0x200e4138 | e150 | `menu_fmt_generic` | `(..)` | generic menu value handler (most items) | [I] |
| 0x200e4344 | e150 | `menu_fmt_freq_edge` | `(..)` | scope fixed-edge frequency item handler | [I] |
| 0x200e5578 | e150 | `net_settings_snapshot` | `(void)` | read network settings 0x34029.. at boot into 0x204ab5xx | [I] |
| 0x20108880 | e150 | `mem_diff_span` | `(u8**a,u8**b,u32 n)->u32` | trim equal head/tail of two buffers, return differing length and advance pointers | [C] |
| 0x20208860 | e150 | `dv_carrier_sense_load` | `()->u8` | read 0x3fb42 | [I] |
| 0x2020ba8c | e150 | `dv_carrier_sense_save` | `(u32)` | write 4 B at 0x3fb42 | [I] |
| 0x2040d81c | v14 | `v14_icap_record_checksum` | `(u8*)->u16` | checksum stored at record+8 | [I] |
| 0x2040d848 | v14 | `v14_icap_record_load` | `(void)` | read 0x80 B from EEPROM 0x3e000 | [I] |
| 0x2040d8f0 | v14 | `v14_icap_record_save` | `(void)` | if dirty and EEPROM idle: checksum (0x2040d81c) and write 0x80 B to 0x3e000 | [C] |
| 0x2040d96c | v14 | `v14_wearlevel_load_hook` | `(void)` | wearlevel_load then load ICAP record (0x2040f350) | [C] |
| 0x2040d97c | v14 | `v14_wearlevel_save_hook` | `(void)` | wearlevel_save_step then save ICAP record (0x2040d8f0, 0x2040ebbc) | [C] |
| 0x2040d994 | v14 | `v14_wearlevel_flush_hook` | `(void)` | wearlevel_flush_all then ICAP record save | [C] |
| 0x2040d9a4 | v14 | `v14_all_reset_hook` | `(void)` | zero ICAP 0x80-byte record 0x2040a340, checksum, write to EEPROM 0x3e000, then sig_write_clone_marker | [C] |

## 16. Globals, tables and structures (summary)

| Address | Layout | Meaning | Tag |
|---|---|---|---|
| 0x202ebea4 | `{ram, shadow, eeprom, size}[5]` | settings block table | [C] |
| 0x204101bc | `u8 cur; u8 flags(b7 force); u8 ticks; u8; u16 off` | differ state | [C] |
| 0x20422bf4 | 16 B | working copy of the current block entry | [C] |
| 0x20410838 | `u8[4]` | per-chip write busy timers | [C] |
| 0x20427130 | `{u8 state; u32 L; u8* buf; u32 n}` | async EEPROM request | [C] |
| 0x20482a55 / 0x204271d6 | 0x2ce / 2 x 0x2d0 | wear-level record / shadows | [C] |
| 0x204101f4 | `u8 slot, saved_slot, ...; u16 off; u16 left` | wear-level state | [I] |
| 0x20482d23 / 0x204119f2 | 0xce | calibration working / shadow | [C] |
| 0x204119c4 | 0x2e | adjust state | [I] |
| 0x202e7504 / 0x202e7a0c / 0x202e74ed | | adjust items / steps / page sizes | [C]/[I] |
| 0x202e7f29 | 0xce | default calibration | [C] |
| 0x2041061b | u8 | adjust mode (0, 1, 4) | [C] |
| 0x20410669 | u8 | restart request mode | [C] |
| 0x20410681 | u8 | MAC write permit | [C] |
| 0x2041067b | u8[6] | MAC | [C] |
| 0x204103ec..0x204103f2 | | destination: +1 class (0/1/2), +3..+6 record | [C] |
| 0x2041065a / 0x2041065c | u16 / u16 | power flags / last-saved copy | [C] |
| 0x202efa38 | `{sig, idx, imgsize, up, down, load, probe}[7]` | up-conversion table | [C] |
| 0x202efe84 | pointer + strings | clone-marker pointer, default MAC, `Partial`/`VFO Rst`, Chip2/Chip1 markers, signature, 16 x 0xff | [C] |
| 0x202f967c | 60-byte descriptor x 473 | SET-menu table | [C] |
| 0x202e8872 | `{fmt, kind, idx}[351]` | CI-V `1A 05` table | [C] |
| 0x2030aabc | 28-byte entry x 55 | level/parameter table | [C]/[I] |
| 0x2041074x / 0x204ab5xx | | boot-time snapshots of REF Adjust and "valid after restart" network values | [I] |
| 0x20482df2 | | Sync-to-REF-IN state | [I] |
| 0x0c2675c0 | SDRAM 0x40000 | up-conversion work image | [C] |
| 0x2040a340 (v14) | u8[0x80] | ICAP record, L 0x3e000 | [C] |

## 17. Constants and limits

- **EEPROM pieces:** <=64 bytes, never crossing a 64-byte block. The differ chunk is 32 bytes.
  The write busy timer is 5 ticks.
- **Differ:** 539 chunks per pass, throttle 650/539 -> 1 tick per chunk.
- **Wear level:** 8 slots x 0x300 bytes, 0x2d0 bytes stored, 0x2ce used.
- **Calibration:** 0xce bytes. S-meter values are 10-bit (< 0x400). `1A E5` ranges: ID REF 1..100;
  VD APC <= 0x8a; the rest 0..255.
- **Memory channels:** 107 per band x 53 bytes. Satellite 99 x 88.
- **Lists:**
  - repeater list 2500 x 55 bytes, 50 groups
  - UR call signs 300
  - MY call signs 6
  - GPS memories 300 in 26 groups
- **Menu:** 473 items (0..0x1d8). CI-V `1A 05` items 0001-0351.
- **UDP ports:** defaults 50001/50002/50003. IP default 192.168.0.10/24.
- **Default MAC:** 00:90:C7:FF:FF:FF.

## 18. Cross-references (other subsystems)

- **04-civ:** `1A 05` format handlers 0x200152d0 / 0x2001ae2c (24 cases); level table 0x2030aabc
  vs `14`/`16` commands; `1A 00`/`1A 07`/`1A 08` memory, satellite and DV memory encodings over
  the EEPROM records here.
- **06-radio-core:**
  - memory-channel 0x25-byte body layout
  - VFO record (0x49) in the wear record
  - band-edge tables and destination class (0x204103ed)
  - power/APC use of cal +0x30..0x3e, +0x6a, +0xa3/a4 (0x20055084 .. 0x200555d0)
  - REF IN sync 0x20482df2 / 0x200c4f94
- **14-misc-protection-power:**
  - source of the live destination bytes 0x204799dc+0x464..0x466 and flag +0x480
  - power-off sequence that calls `eeprom_flush_all`
  - power flags bit meanings other than bit 7
  - key-combination bits 0x2047a03c+0xf (12-front)
- **11-storage-update:**
  - SD settings save/load (0x200247e4, 0x200dd4c8, 0x20022ad8)
  - clone image 0x38ec0..0x3a6ff / 0x39200 (0x20023020, 0x200233d8, 0x200246a8)
  - settings-restore after a firmware update (0x2005b2b8 / 0x20068224)
- **09-dstar-dvdsp:** `1A D2` DV check 0x2022ddd8; DV region 0x2e57d-0x307d2 (0x20052264);
  Digital Carrier Sense at 0x3fb42.
- **10-network:** MAC staging from 0x201f945c; network settings snapshot 0x200e5578; "valid
  after restart" write-back 0x200dd104.
- **13-v14-icap:** record at L 0x3e000 and its hooks; SET page 4/4 data at 0x202f6ab8.
- **02-interrupts-drivers:** RIIC0 driver 0x2004f454 / 0x2004f4e8; bit-bang on P1_0/P1_1
  (PFC at 0xfcfe3000 / 0xfcfe3404).

## 19. Open questions

1. Calibration offsets 0x40-0x6e, 0x70-0x77, 0x79-0x86, 0x88-0x8a and 0xa8-0xab: which bytes
   are ALC, DRIVE (17/23/23 steps), ID-APC and SWR2 per band? The per-type action functions
   (`adj_run_item_type` 0x20006c34 and its callees) need reading, or an emulator run of
   `1A E0` + `1A E2` + `1A E3` with a write watch on 0x20482d23.
2. Do the u16 values at +0x12..+0x2f really hold measured Po at the five points (the Po meter
   calibration)? And why are the MIN points zeroed at load?
3. Block 0 (0x33180, 0x8ec) and most of block 1: no descriptor table covers them. Needs
   per-field xrefs (VFO, band stack, scope settings, mode memories...).
4. 0x3314b 16-character text: Opening Message or something else? Find the UI user of 0x200234f8.
5. Region 0x2e57d-0x307d2 (DV RX/TX histories?) and the exact use of the 0x28199 7-byte records.
6. Satellite memory 0x58-byte and preset 0x49-byte record layouts.
7. Power-on key combination for All Reset: which keys are front-register bits 0x80/0x08 of
   byte 0xf? Is there also a combination for Partial Reset?
8. Adjust UI: the screens behind item types 1 (KEY/VR/LED/TW checks), 9, 20-24, and what the
   test sequences started by `1A E2 6..9` do (0x2000e140 engine, steps 0x00/0x1b/0x29/0x34).
9. The clock-backup record format at 0x3fb46/0x3fb50 (0x2023ac04/0x2023ac4c).
10. ~~Down-converters exist but no caller was found.~~ Answered by the verifier: yes, the SD
    Save Form path (0x2005af9c) calls them. Still open: which Save Form value maps to which
    layout, and whether the 1.50 .icf saved this way loads in the older firmware.
11. Emulator confirmation still to do: enter adjust mode with `1A E0`; check that All Reset
    leaves 0x3fd00 untouched; check v14's 0x3e000 record.

## 20. Verification (skeptic pass)

An independent check by disassembling every cited address (capstone, plus small Unicorn runs of
the cal pointer helpers). Scripts are in `scratch/fwstudy/05-settings-eeprom-cal-verify/`
(`da.py`, `helpers.py`, `t.py`, `fixjson.py`). No emulator boot was run.

**Key claims**

| # | Claim | Verdict | Notes |
|---|---|---|---|
| 1 | 64-byte interleave and <=64-byte pieces | confirmed | The formula at 0x2004fc38 is exact; read, write and idle all cut at 64-byte boundaries. Wording fix: a write piece is a blocking interrupt-driven RIIC0 transfer, not a queued one. "Two chip pairs" matches the emulator's four 64 KiB seed files (2 x GT24C1024, each with two device addresses), but the busy timers used by writes are indexed by bit 6 only (0/1). |
| 2 | Differ: one 32-byte chunk per call, 539 chunks, 650/539 | confirmed | 72+40+115+83+229 = 539; `0x28a` / sum gives 1. |
| 3 | 473 x 60-byte descriptors; defaults come from them | **overstated** | 473 (0..0x1d8) and the layout are confirmed. But many items do not take the descriptor default: REF Adjust 88/89 are seeded from cal +0x93/+0xcd, and about 20 other items have their own initialisers (5.2). Corrected in 5.2 and 5.3. |
| 4 | `1A 05` 351 x {fmt,kind,idx}; kind 1 = 0321-0337 | confirmed | Exactly 17 kind-1 entries, idx 4-9, 21-29, 52, 53. 0072/0073 lead to items 0x58/0x59, RAM 0x2048121a/b = L 0x33fef/0x33ff0. The level table is indexed 1-based from 0x2030aaa0 (0x2009d098), which matches the doc's numbering. |
| 5 | Wear level 0x2ce at 0x20482a55, 8 x 0x300 at 0x38ec0, index 0x3fc80 | confirmed | Added the mechanism: a u16 write counter at record +0x2ce, with the slot advancing every 65536 saves (`wearlevel_advance_slot` upgraded from [I] to [C]). |
| 6 | Signature as a reset intent log | confirmed | `sig_check` accepts the `Partial` and `VFO Rst` 7-byte prefixes over the current string (table at 0x202efe84+0xb8). |
| 7 | All Reset triggers at boot | confirmed | Order: dest, keycombo, sig, format byte, clone marker. Added the stub 0x2006af84 (always 0) that precedes the partial check. The up-conversion runs before these checks. |
| 8 | Cal 0xce at 0x3fd00; resets keep it; factory only via the Chip2 branch | confirmed | The only direct caller of 0x20008370 is 0x2006b214, and there are no pointer references. All Reset/Partial call only `cal_load(0)` (shadow to working, no EEPROM write). |
| 9 | Default cal identical in all 31 releases; seed equals it | confirmed | The 0xce bytes were found in all 31 decoded main images (fwdiff-b `img/*/main.bin`) and in v14. `seed0-3.bin`, decoded with the mapping, holds the same cal plus the signature, Chip2, clone marker, format 7 and slot 1. |
| 10 | Cal layout | confirmed | The 8 pointer helpers, emulated for items 0..116, return exactly the offsets in 11.2 and section 14. |
| 11 | 117 adjust items, 187 steps | confirmed | Item 117 is past the end of the table; the step table ends exactly at the default cal table (0x202e7a0c + 187*7 = 0x202e7f29). |
| 12 | 1A E0/D0/E1/E2/E5 | confirmed | The dispatcher modes 1/0xa, 2, 3, 5, 6-9 and 0xb agree. Added: `1A E2 6..9` checks only the busy byte, not the adjust-mode flag. |
| 13 | 1A D7 MAC Write only in 1.50 E/J; MAC marker; default 00:90:C7:FF:FF:FF | confirmed | The password string is present only in the 1.50-E and 1.50-J decoded mains. |
| 14 | Up-conversion table; down-converters never called on boot | **overstated** | The table and boot flow are confirmed. The down-converters are called by the SD Save Form export (0x2005af9c, 0x2005aff8). The V5.41 `up` is a no-op. Corrected in section 8, the function table, open question 10 and the JSON. |
| 15 | Memory channels and repeater list geometry | confirmed | Fixed a related name: the block-3 bitmap at +0x384 marks **blank** channels, so `mem_ch_is_written` was renamed `mem_ch_is_blank`. |
| 16 | Journals 0x3fb43/44/45 | confirmed | "Repaired" means the affected list is re-initialised to its defaults, not salvaged. |
| 17 | User REF Adjust separate from cal REF OSC | **overstated** | The storage is separate and `ref_osc_get` is confirmed. But All Reset copies cal +0x93/+0xcd into the user items, so the two are linked (11.3). |
| 18 | v14 hooks, signature V5.41, TX Delay max 13 | confirmed | All six patched `bl` sites, the four hooks, the 0x80-byte record at 0x3e000 (magic `TRV9`), the signature and the three TX Delay rows (only rows that differ in the menu table). The row address was corrected to 0x202fa1bc (0x202fa1cc is a field within it). |

**Sampled functions** (22 random JSON entries, plus about 30 cited in the claims above): roles
were confirmed for `adj_item_subtype`, `eeprom_text16_read`, `civ_1a_d2_dv_check`,
`settings_image_write`, `cal_ptr_am_ratio`, `v14_icap_record_save`, `civ_1a_e4_read`,
`mem_format_write`, `eeprom_read`, `wearlevel_save_step`, `eeprom_journal_ucall_get`,
`upconv_v292_to_v362` (table), `v14_wearlevel_flush_hook`, `upconv_v362_load` and
`eeprom_bb_send_dev_addr` ([I] kept). The following were corrected:
- `upconv_v541_final` [U] -> no-op [C].
- `dest_sync_live`: the copy direction was reversed.
- `mem_ch_write2` -> `mem_ch_write_eeprom` (the real EEPROM write plus a cache refresh) [C].
- `mem_ch_is_written` -> `mem_ch_is_blank`.

Not checked: `adj_key_handler` [U] and `menu_fmt_freq_edge`.

**Tables re-walked:**
- block table 0x202ebea4
- menu descriptor 0x202f967c
- `1A 05` table 0x202e8872
- level table 0x2030aabc
- up-conversion table 0x202efa38
- adjust items 0x202e7504

All match the doc.

**Also noted:** selecting an adjust item calls `cal_load(0)` (0x20006650). Unsaved working-copy
edits from `1A E5` are therefore discarded when the item changes unless they were saved first [C].

<!-- synthesis-notes:start -->
## Synthesis notes (15, cross-study)

Added by the synthesis pass. See README.md for the whole-firmware view.

**Incoming cross-references**
- 01-boot-rtos: settings loader 0x200428d0 and the v14 settings hook 0x2040d96c -> 0x2040f350.
- 02-interrupts-drivers: the RIIC0 ISR state machine 0x2004f12c-0x2004f3e4 and the bit-bang readers 0x2004f598-0x20051c68.
- 03-ui-screens-strings: block 2 at 0x204811ab is EEPROM 0x33f80; the preset working set is in block 4.
- 04-civ: settings save 0x2003c59c; adjust state 0x204119c4, window 0x20482d23, store 0x20007558; MAC write enable 0x20410681 (set by 1A D7).
- 06-radio-core: blocks A 0x2047e745 (band stacking at the start), B 0x2047f031, E 0x2047f522, C 0x204811ab, D 0x20482002; the band structs at 0x20482a55 are just past block D and are not saved.
- 08-hw-links-fpga-subcpu: DAC calibration sources +0x56c..+0x579 and the meter calibration items (ALC/SWR2) in 0x20482d23.
- 09-dstar-dvdsp: gateway mode 0x2047f2f8, gateway type 0x2048145c, Terminal/AP call sign 0x2048149d, USB(B)/DATA function 0x204811ab+0xa5.
- 10-network: network settings EEPROM offsets were left to this doc; 10 records only the run-time struct net_settings_rt 0x20662684.
- 11-storage-update: clone image 0x38ec0..0x3a6ff, .icf and the map-revision table 0x202efa38; settings restore after an update 0x2005b2b8.
- 13-v14-icap: the 128-byte TRV record at EEPROM 0x3e000 (RAM 0x2040a340) and its hooks.
- 14-misc-protection-power: power flags 0x2041065a (EEPROM 0x3fb40, bit7 = auto power-on); its v14 site 0x2006a0ac is inside all_reset_body.

**Open questions answered elsewhere**
- Power-on key bits 0x2047a03c+0xf 0x80/0x08 are PBT+V/M, All Reset (12-front-usb-io §6, 14). There is no Partial Reset key combination: the partial-reset slot 0x2006af84 always returns 0 (14).
- Adjust mode can also be entered at power-on with MENU+FUNCTION and a shunt plug in [REMOTE] (P3_2 low), as well as with CI-V 1A E0 (12 §6).

**Conflicts resolved**
- 0x2008778c: 10-network named it ntp_trust_config. The code indexes the 60-byte SET-item table by item (r4*60) and special-cases items 56/57, so this doc's menu_default_apply is right. The merged symbols keep the other name as an alias.
<!-- synthesis-notes:end -->
