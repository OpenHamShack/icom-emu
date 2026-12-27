# IC-705 firmware across all 24 official releases

Every IC-705 update Icom publishes (E 1.10-1.40, J 1.08-1.40; files and release notes in
private/ic705/firmware/), compared statically: SQ6EMM's decoder, the IC-9700's function
fingerprinting, and objdump on the updater, settings and CI-V code. All 24 boot in the emulator
(notes/firmware-matrix.md). No Icom bytes here: 705E140 addresses unless stated, sizes, truncated
hashes, version strings, paraphrases. Tags: [confirmed: how] or [inferred]. `tools/fw_diff.py`
regenerates the tables (`decode` and `funcs` on the build host, then `tables`; outputs in
`firmware/analysis/`).

## Summary

- **Bootloader: never changed.** The first 64 KiB (bootstrap and loader) is byte-identical in all
  24 files. The updater compares every 64 KiB block with the flash before it erases it, and the
  bootstrap block goes through the same writer, so an official-to-official update never erases
  sector 0. Only SQ6EMM's loader going on, or a stock file replacing it, rewrites that single copy.
  An emulated SD update now shows it (section 2, "Emulated update").
- **Update checks: never tightened.** The pre-write MD5 check of every domain is the same code
  in all 24. No signature, CRC or downgrade protection. What grew is the updater's state machine
  (AH-705 tuner stage at 1.20).
- **Settings: five layouts, and conversion since 1.26.** Up to 1.24 any signature change resets
  everything. From 1.26 the first boot converts any older layout. A downgrade to an older signature
  will most likely reset all settings, and below 1.26 it loses audio on later-serial radios (Icom).
- **Container:** main image, graphics, and the FPGA flash (DV-DSP boot and firmware, IF-DSP
  program, FPGA, DSP data) plus a WLAN service pack and, in E only, the sub-CPU image. The sub CPU,
  fonts, FPGA bitstream and DSP data never changed.
- **Code:** the big releases are 1.20 (+369 functions), 1.30, 1.32 and 1.40, which rebuilt the font
  engine and shrank the image by 78 KB. E and J of one version are the same code.
- **CI-V:** 185 → 190 entries, nothing removed, E and J identical: `1A D3/D7/D8` (1.20), `27 20`
  (1.24), `1A 0C` (1.30).
- **Anchors:** no SQ6EMM site keeps its address in any other release, J140 included. 120 of his 127
  E140 code sites map to his own J140 port by function matching. His 15 hooks are found in 13-15
  of 15 per release.

## 1. Container and its parts

.dat: header (versions at 4-0x2b, WLAN FW/PHY/NWP bytes at 0x2c-0x37, then lengths, including
the constant region's flash address 0xC00000 and size 0x3C0000), the 0x9C0000 main domain, aux1+aux2
(E only), the FPGA-flash domain ("dsp", 2 MiB) and the WLAN domain, each with an MD5
[confirmed: decoder checks all 24].

- **Main domain:**
  - bootstrap 0-0x3FFF and loader 0x4000-0xFFFF;
  - main LZSS at 0x10000;
  - an embedded copy of aux1/aux2 at 0x262000 (empty in J);
  - graphics 0x26B000-0x5EFFFF;
  - two TrueType fonts at 0x600000 and 0x9A2588, and the tag `SX4075 V1.00-000` (= header field 1)
    in the last 16 bytes [confirmed].
- **Header field 0** is the main image's own build tag (`SX4075 V4.52-E00`, image +0x50).
  This closes the firmware-matrix open question [confirmed: all 24].
- **aux1 (0x380) and aux2 (64 KiB at 0x08000000)** are the sub CPU (IC901 STM32L051). They are
  absent from J files.
- **FPGA flash**, split by its record stamps:
  - 0x0000 and 0x10000: C55x boot tables (`09AA`), the DV-DSP boot and firmware. They change exactly
    when the header's DV-DSP field does [confirmed: hashes; "DV DSP" inferred from the correlation].
  - 0x40000: IF-DSP (SHARC) program, record 0 [confirmed: ifdspboot].
  - 0x80000: FPGA bitstream, record 2 [confirmed: fpgacfg DMA source].
  - 0x180000: record 1, probably Icom's "DSP Data" [inferred].

Bold = changed against the previous release of the same region. Hashes are sha256[:8].

| Rel | hdr main / DV / rec0 | boot+loader | main image | graphics | sub CPU | DV-DSP fw | IF-DSP prog | FPGA, DSP data | WLAN |
|---|---|---|---|---|---|---|---|---|---|
| J108 | 2.30 / 1.30 / 1.11 | 8c55e7f4 | 40222282 0x34d7dc | 376ad283 | — | e6278b5f | d06c9458 | stamp 0.10, 1.01 | 28dbdca1 |
| J109 | 2.90 / 1.30 / 1.15 | 8c55e7f4 | **fd44473e 0x34fa0c** | 376ad283 | — | e6278b5f | **945454ea** | 0.10, 1.01 | 28dbdca1 |
| J110 | 3.01 / 1.30 / 3.00 | 8c55e7f4 | **f3f0a861 0x34fc98** | 376ad283 | — | e6278b5f | **26eb2472** | **restamped 3.00** | 28dbdca1 |
| E110 | 3.01 / 1.30 / 3.00 | 8c55e7f4 | 4ebea788 0x34ff78 | 376ad283 | 0853e094/a079302f | e6278b5f | 26eb2472 | 3.00 | 28dbdca1 |
| 1.11 | 3.13 / 1.30 / 3.01 | 8c55e7f4 | **bfdacdbe 0x350d7c** | **f66a9b0b** | same | e6278b5f | **49f11ed6** | 3.00 | 28dbdca1 |
| 1.12 | 3.22 / 1.30 / 3.01 | 8c55e7f4 | **11134fb4 0x351aa8** | f66a9b0b | same | e6278b5f | 49f11ed6 | 3.00 | 28dbdca1 |
| 1.20 | 3.41 / 1.30 / 3.02 | 8c55e7f4 | **b022f803 0x367a1c** | **0a5ef449** | same | e6278b5f | **9dd585cf** | 3.00 | **77d4dffa** |
| 1.24 | 3.81 / 1.30 / 3.02 | 8c55e7f4 | **d146b8c0 0x367cbc** | 0a5ef449 | same | e6278b5f | 9dd585cf | 3.00 | 77d4dffa |
| 1.26 | 4.04 / 1.30 / 3.03 | 8c55e7f4 | **3a78b7c3 0x369318** | 0a5ef449 | same | e6278b5f | **4dd7e331** | 3.00 | 77d4dffa |
| 1.27 | 4.11 / 1.30 / 3.03 | 8c55e7f4 | **58c0447d 0x369338** | 0a5ef449 | same | e6278b5f | 4dd7e331 | 3.00 | 77d4dffa |
| 1.30 | 4.27 / 1.32 / 3.06 | 8c55e7f4 | **a70e6631 0x37395c** | **96afe322** | same | **176f699b** | **7a8c613b** | 3.00 | 77d4dffa |
| 1.31 | 4.34 / 1.32 / 3.06 | 8c55e7f4 | **8da97177 0x373be8** | 96afe322 | same | 176f699b | 7a8c613b | 3.00 | 77d4dffa |
| 1.32 | 4.47 / 1.41 / 3.06 | 8c55e7f4 | **682a5be7 0x378140** | **2b9aab5b** | same | **bfaa3046** | 7a8c613b | 3.00 | 77d4dffa |
| 1.40 | 4.52 / 1.41 / 3.06 | 8c55e7f4 | **3df33f33 0x364ddc** | **2e762767** | same | bfaa3046 | 7a8c613b | 3.00 | 77d4dffa |

E rows 1.11-1.40. The J build of each version has the same parts apart from the main image
(E/J noise floor, section 3) and the sub CPU, which J omits [confirmed: `fw_diff.py tables`].
J main images: 1.11 187de3b1, 1.12 c206a43b, 1.20 95dc18a4, 1.24 a74dbc59, 1.26 376827b9,
1.27 fc639877, 1.30 dade7b4a, 1.31 b5bd87e1, 1.32 e2367bf6, 1.40 d25971de (each 0x2e0-0x320
bytes shorter than E).
- **Never changed:** fonts (12e16df5/f406dc43) and the sub-CPU pair. The FPGA bitstream and DSP data
  differ between J109 and J110 in their 2-byte version stamp only.
- **WLAN** is the CC3120 service pack, 3.11.1.0 → 3.17.0.4 at 1.20 (FW/PHY 2.0.0.0/2.2.0.6 → 2.2.0.7).

## 2. Bootloader verdict

bootstrap+loader sha256 8c55e7f4… is identical in all 24 files [confirmed].

Does an official update ever touch it? No, because the updater skips unchanged blocks
[confirmed: disassembly]:
- **The block writer** (E140 0x20069af0, present in all 24, J108 0x20066878) works one 64 KiB block
  at a time:
  1. reads it from the card and adds it to the running MD5;
  2. descrambles it;
  3. `memcmp`s it with the memory-mapped flash at 0x18000000+addr (0x20069bd4);
  4. erases (0xD8) and programs the block only when they differ, and records that something changed.
- **Its callers** (update routine 0x2006dab0) write, in order:
  - flash 0, length 0x10000: the bootstrap block, compared like any other;
  - the inactive slot: flash 0x10000 or 0x600000, length 0x5F0000;
  - the constant region at 0xC00000;
  - then the slot marker at 0xBF0000. The code reads as "only if a block changed", but the
    emulated update below flips it on every update, so that reading was wrong.

  The other branch is taken when a 16-byte value in the running state differs from a constant. It
  writes a fixed marker and then rewrites from flash 0, through the same compare [confirmed code;
  what the condition means was not traced].
- **All 24 have this pattern and these call sites** (`fw_diff.updater_writes`).

So an official-to-official update never erases sector 0; power loss during one leaves the loader
intact. SQ6EMM's single-copy loader write happens when his .dat goes on and again when any official
file restores the stock loader, as his README warns. The IC-9700 showed the same in an emulator
erase log.

**Emulated update (22 Nov 2026, tools/sd_update.sh, commit 94c20f0's spibsc log)** [confirmed: run]:
- E1.32 -> E1.40 from the menus (run 1122-130543-ec769b): WRSR 0x42 just before the first erase
  (the boot writes 0x40), then 82 64 KiB erases and 20,633 page programs, all in slot B
  (0x600000-0xBE0000), and last the marker sector, erased and given a 16-byte tag that is also
  stored twice in the loader sector. Sector 0 and the constant region at 0xC00000 untouched.
  The firmware then releases PWRDS; after POWER the radio boots E1.40 from slot B. E1.12 and
  E1.40 -> E1.24 (a downgrade, accepted without a word) give the same pattern.
- The same release three times running (run 1122-132021-36b1a7): pass 1 writes slot B and sets
  the marker; pass 2 writes all of slot A (82 erases) and leaves the marker erased (slot A);
  pass 3 writes nothing but the marker. The updater always writes the slot it is not running
  from and always selects it afterwards.
- One erased byte of the bootstrap sector changed (BOOT_FLIP, run 1122-130013-e6ccd7): sector 0
  is erased and reprogrammed first. So "never erased" holds only because every official file
  carries the bootstrap a stock radio already has.
- E1.12 -> E1.40 also shows "Updating WLAN firmware." with P2_0 high and P2_4 (CC3120 reset)
  low; RSPI2, which only the updater uses, has no model behind it, so the WLAN bytes were not
  seen.

## 3. Changed functions, matched to release notes

**Method.** The IC-9700's: ARM functions (push prologues, BL targets with two or more callers) up
to the CI-V table, SHA-1 over words with relocations masked, longest ordered chain of identical
functions, opcode similarity ≥ 0.55 in the gaps. Each changed pair is either trivial (≤ 2 words) or
substantive. Calibration: E vs J of one version gives 28-38 substantive and 4-6 added/removed.
That is the noise floor. 11.8k functions (J108) to 12.4k (1.32).

| Step | Same | Triv | Subst | Add | Rem | Release notes (abridged) | Code evidence |
|---|---|---|---|---|---|---|---|
| J108→109 | 10513 | 604 | 681 | 51 | 22 | RS-BA1 v2, opening picture, SWR plot from KEY, WLAN audio | the routine that copies `\IC-705\Opening` to flash 0xFC0000 (0x200693b0) grows 72 B [confirmed] |
| J109→110 | 11711 | 51 | 82 | 6 | 5 | USB charging failed with some chargers | changes cluster in the power/battery code 0x2000b698-0x2000e5c0 (source and ADC grading) [confirmed cluster; tie inferred] |
| 1.10→1.11 | 11545 | 130 | 168 | 29 | 6 | battery gauge accuracy, red icon, freeze at power-off | power-source function 0x2000d320 grows 80 B; same power cluster; GUI 0x2013-0x2017 [confirmed] |
| 1.11→1.12 | 11505 | 196 | 159 | 27 | 12 | BP-307 battery selection | battery ADC grading 0x2000bbcc +76 B [confirmed] |
| 1.12→1.20 | 9398 | 1320 | 1058 | 369 | 111 | scroll scope, 4 FIX EDGE, presets, AH-705, WLAN AP, key customisation | scope CI-V `27 14-1E` handlers changed; three new `1A Dx`; the updater gains AH-705 states (58→62) [confirmed] |
| 1.20→1.24 | 11857 | 197 | 81 | 12 | 10 | RS-BA1 scope, 64-hex WPA key | new `27 20`, `27 1E` changed [confirmed] ↔ RS-BA1 scope [inferred] |
| 1.24→1.26 | 11473 | 479 | 191 | 22 | 4 | scope REF in TX; settings no longer reset; no downgrade on new serials | new boot-time EEPROM converter 0x20068d68; IF-DSP program 3.02→3.03 [confirmed] |
| 1.26→1.27 | 12010 | 27 | 35 | 93 | 93 | forced All Reset with RIT+XFC at DC connect | boot key check 0x2007b0bc +16 B: the two-key test now also runs on the DC-connect path [confirmed diff; meaning inferred]; 27 functions moved |
| 1.27→1.30 | 9780 | 1352 | 961 | 252 | 72 | RX/TX route icons, AP-list delete, CI-V `1F 01` with UR only | `1F 01` set/read handler changed [confirmed]; new `1A 0C`; DV-DSP 1.30→1.32 |
| 1.30→1.31 | 12222 | 63 | 56 | 9 | 4 | DV RX popup | GUI cluster 0x2020e-0x20210 [confirmed] |
| 1.31→1.32 | 10981 | 838 | 496 | 79 | 35 | DV Repeater Monitor (DPlus), GW callsign 7th char | `1A 0C` handler changed; DV-DSP 1.41 [confirmed] |
| 1.32→1.40 | 9662 | 889 | 757 | 945 | 1083 | repeater-list import, near-repeater dial, Share Pictures %, SDXC 256 GB | font engine (FreeType) block 0x2025-0x202b rebuilt: 1083 functions / 353 KB out, 945 / 271 KB in; module-name strings (`pshinter`, `type1`) gone [confirmed strings; "smaller FreeType build" inferred] |

The J steps from 1.10 on reproduce the E counts within a few functions.
- **E 1.30 already had J 1.30's domestic DV Repeater Monitor code**, `1A 0C` included, two
  releases before E's notes announce the feature [confirmed: E/J at the floor].
- **Against E140**, J108 shares 53% of functions, 1.20 63%, 1.30 75% and 1.32 79%.

## 4. Settings (EEPROM) layout per version

The table holds five {RAM, shadow, EEPROM, size} entries (E140 0x202de924). The signature, a
16-byte string, is at EEPROM 0x3FCC0 [confirmed: all 24]:

| Versions | Signature | Blocks (EEPROM:size) | Converts at boot |
|---|---|---|---|
| J1.08-1.12, E1.10-1.12 | V1.94 | 35180:2190 37340:90a 37c80:1098 38d40:165 38ec0:1d34 | — |
| 1.20-1.24 | V3.39 | 35580:2190 37740:90b 38080:1098 39140:165 392c0:1d34 | — |
| 1.26-1.27 | V4.01 | 35580:2190 37740:90b 392c0:1098 3a780:14c 3ab80:1c7f | V1.94, V3.39 |
| 1.30-1.31 | V4.21 | 355c0:2190 37780:90b 392c0:1099 3a780:14c 3ab80:1c7f | + V4.01 |
| 1.32 | V4.41 | same as 1.30 | + V4.21 |
| 1.40 | V4.51 | same as 1.30 | + V4.41 |

Signature suffix `-E00`/`-J00`. The 1.32 and 1.40 signature bumps changed no block.

Boot path [confirmed: E140 disassembly]:
- From 1.26, 0x20068d68 reads the stored signature and looks it up in a table of older layouts.
  Each entry is {signature, index, file size, four converters}; 0x202e2130 holds five older entries
  plus the current one. A match calls that entry's converter.
- Then 0x20077d30 compares the signature with the image's own, accepting the partial-reset markers.
  The caller (0x2007b4d4) sends **any** remaining mismatch to the all-reset at 0x2007a1b0.
- Before 1.26 there is no converter, so every layout change reset everything. That matches Icom's
  1.20 notes.
- The same table serves SD "Load Setting" of older files [inferred].

**Downgrades:**
- **Within one signature** (1.20↔1.24, 1.26↔1.27, 1.30↔1.31, or within ≤1.12) settings are kept.
- **To an older signature,** the older image does not know the newer one, so it most likely does an
  all reset [inferred from the code path].
- **Below 1.26 on serials 31/32/33/36/37001001 and later,** Icom warns that audio fails. 1.26 is
  where the IF-DSP program went 3.02→3.03. The codec is on the DSP, and the board exists in
  AK4951 and TLV320AIC3105 versions. So a later board probably needs the 3.03 DSP program, which an
  older .dat would overwrite [inferred].

Calibration lives outside the five blocks. The S-meter record's EEPROM address (0x3FD00) is the
same literal in all 24 [confirmed].

## 5. CI-V command table

The dispatcher is the IC-7300/9700 design (E140 0x2001b688): command < 0x29, 8-byte entries
{base, sub length, FD-terminated sub list}, and 16-byte handler entries {flags, set, read, precheck}
at 0x202dab48 [confirmed]. It has 185 (cmd, sub) entries up to 1.12 and 190 from 1.30. Nothing was
ever removed, and E and J are identical in every version [confirmed: all 24].

| Version | Added | Likely feature |
|---|---|---|
| 1.20 | `1A D3`, `1A D7`, `1A D8` | service range; 1.20 features [inferred] |
| 1.24 | `27 20` | RS-BA1 scope improvement [inferred] |
| 1.30 | `1A 0C` | DV Repeater Monitor (J 1.30, E 1.32) [inferred] |

Set/read handlers substantively changed without a table change (E = J): 1 at 1.12 (`27 19`),
20 at 1.20 (`27 14-1E` among them), 4 at 1.24, 5 at 1.26, 8 at 1.30 (`1F 01`, the documented
fix), 5 at 1.32 (`1A 0C`, `1F 01`), 6 at 1.40, none at 1.27 or 1.31 [confirmed].

**Undocumented:** `1A D0-D3, D5-D8, E0-E7` (16 codes from 1.20, 13 before) are the same kind of
factory/service block as the 9700's. `1A D6` was reworked at 1.20. The `1A 05` menu-item table
was not diffed. Icom's CI-V reference was not checked here [not verified].

## 6. Stable vs moving code and data

- **Only start-up code below 0x20006544-0x2000f04c keeps its address** (37-235 functions, under 2%).
- **Drift, E140 minus release,** near 0x20100000: +0x174c8 (J108), +0x15c54 (1.10), +0x9eac
  (1.20), +0x88fc (1.26), +0x5ca8 (1.30), +0x3618 (1.32). Near 0x20200000 it runs from +0x1ea44
  (J108) to +0x42bc (1.32). J140 sits within ±0xf0 of E140, either way. Data (the CI-V table) moved
  0x140c0 down at 1.40.
- **SQ6EMM's patch** has 882 ops: 127 in code (3 of them vector-table words, which do not move), 347
  in UI data tables, 408 appended. Function matching maps 120 of the 127 to exactly the addresses
  his own J140 port uses, which validates the method [confirmed]. Of his 124 other code sites, the
  table's "same/mapped" column gives how many sit in byte-identical functions and how many can be
  found at all. **None keeps its E140 address in any release.**
- **ICAP runtime hooks** are his 15 BL/B patches into appended code, plus the IRQ/FIQ vector
  words. Each release finds 13-15 hook sites. The 1.30/1.31 miss is in a function changed there;
  the two misses at ≤1.12 are in a function that only appears later [confirmed].

| Rel | CI-V dispatch | CI-V table | settings table | block writer | MD5 check | boot ver check | EEPROM converter | SQ6EMM sites same/mapped | hooks found, drift |
|---|---|---|---|---|---|---|---|---|---|
| J108 | 2001aec0 | 202cc68c | 202d01fc | 20066878 | 2006993c | 20074a60 | — | 21/88 | 13, +2498..+1c5c0 |
| E110 | 2001b0f0 | 202ce93c | 202d24cc | 20067094 | 2006a164 | 200753b8 | — | 26/92 | 13, +21e0..+1a52c |
| E112 | 2001b668 | 202cfdb8 | 202d3958 | 200676f8 | 2006a7c8 | 20075a2c | — | 26/97 | 13, +1c88..+19958 |
| E120 | 2001b680 | 202dff0c | 202e3bdc | 20067f88 | 2006b1d0 | 20077bc0 | — | 40/104 | 15, +176c..+ab74 |
| E124 | 2001b680 | 202e015c | 202e3e3c | 20068068 | 2006b2b0 | 20077ca0 | — | 41/106 | 15, +168c..+a990 |
| E126 | 2001b67c | 202e157c | 202e527c | 2006838c | 2006b5d4 | 2007804c | 20067604 | 45/107 | 15, +1638..+95b8 |
| E130 | 2001b608 | 202eab68 | 202ee974 | 200686c4 | 2006b90c | 20078418 | 2006793c | 65/117 | 14, +1380..+64dc |
| E132 | 2001b670 | 202eeac0 | 202f2944 | 200688d8 | 2006bb20 | 20078748 | 20067b50 | 64/120 | 15, +1218..+3a18 |
| E140 | 2001b688 | 202daa00 | 202de924 | 20069af0 | 2006cd38 | 200799d8 | 20068d68 | (ref) | 15 |
| J140 | 2001b77c | 202da920 | 202de844 | 20069b88 | 2006cdd0 | 20079a70 | 20068e00 | 120/122 | 15, -f0..+e4 |

The full 24-row table is in `firmware/analysis/` (anchors.json). A patch for another release has
to re-resolve every site. Function fingerprint plus offset works; fixed addresses never do.

## 7. Fixes that reveal hardware or timing quirks

- **A board revision Icom handled in DSP code.** At 1.26 later serials became unable to go back to
  1.24 ("audio not output"), and the IF-DSP program changed in the same release. The codec hangs
  off the DSP and exists in two parts. The emulator does not run the SHARC, so it cannot show this
  [inferred].
- **A second Bluetooth module.** Icom's 1.40 page says the BT version reads 1.12 or 2.01 depending
  on ship date, and no BT image is in any .dat. So the main code supports both modules [inferred].
- **Battery and charging thresholds were tuned three times**: J1.10 (USB chargers), 1.11 (gauge
  accuracy) and 1.12 (BP-307), all in the power/ADC grading cluster at 0x2000b6-0x2000e5. Emulated
  sub-CPU ADC readings should match the release's thresholds [confirmed cluster].
- **Power sequencing.** 1.11 fixed a freeze at power-off. 1.27 added an All Reset reachable without
  the POWER key, by holding RIT+XFC while connecting DC. That points to field radios wedged unable
  to switch on or off; the change is in the boot key check [confirmed diff].

## 8. Update and integrity checks

- **The pre-write check** (E140 0x2006cd38, J108 0x2006993c) reads the header fields and MD5s main,
  aux, FPGA-flash and WLAN domains. Its compares, error codes and calls are identical in all 24
  [confirmed: semantic diff of mnemonics, compare immediates and call order].
- **The writer re-MD5s while it writes** and compares at the end. That compare comes after the slot
  marker is written (0x2006e090, then 0x2006e0b4). A card read error in the second pass would leave
  the new slot selected, although the first check already passed [confirmed order; consequence
  inferred].
- **The state machine grew.** Its jump-table bound goes from 56 (J108) to 58 (1.10), 62 (1.20, with
  "Updating the AH-705 firmware" and "This update is not needed") and 63 (1.32) [confirmed].
- **Not present in any release:** a signature, a CRC over the image, or rollback protection. Any
  official file of the right region installs over any other.
- **E/J lock:** each image carries a 16-character region code before its build tag, one value per
  region in all 24, and E140 compares it with a second fixed code (0x2002f318). Whether the updater
  refuses cross-region files was not traced [not verified].
