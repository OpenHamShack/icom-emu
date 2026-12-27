# 13 - SQ6EMM v14 patches and the ICAP runtime

Study of the IC-9700 E1.50 main image against SQ6EMM's patched build `20261119v14`, of his A/B
bootloader, and of the ICAP app runtime that the patched image loads from the SD card. It was
done 23 Nov 2026 by static analysis with Capstone. The emulator results quoted come from earlier
agents (forum18, forum19, forum21, icap, ft8tx), whose runs this note builds on.

Tags: **[C]** confirmed by reading the code (or by an emulator run where that is said),
**[I]** inferred, **[U]** unknown.

Inputs: `out/main.bin` (E1.50), `out_v14/main.bin` and `bootstrap.bin` (v14, MD5s as in
`CUSTOM-FW.md`), the patch JSON `9700E150_20261119v14.json` (640 ops, plus 61 bootstrap ops), and the
v14 runtime bundle `ICAP-apps-9700-20261119v14` (ICAPRT/ICAPCOLD/ICAPTX/ICAPSPOT.BIN and the .APP files).

The machine-readable output, 367 functions and 61 data items, is private:
`private/ic9700/re/13-v14-icap.json`. The scratch scripts are in
`scratch/fwstudy/13-v14-icap/`: `diff.py`, `sites2.py`, `xrefs.py`, `fanal.py`, `dump*.py` and `mkjson.py`.

---

## 1. Overview

v14 consists of three layers.

1. **A new bootloader** (64 KiB bootstrap sector). It adds an A/B fallback and a manual switch
   between slots: hold POWER while connecting DC. See section 3.
2. **The patched main image**, which is 23,260 bytes longer than E1.50. It holds:
   - About 95 small patch sites in Icom code. Almost all are a `b`/`bl` redirect or a replaced
     pointer.
   - Four regions of added code and data:

     | Region | Content |
     | --- | --- |
     | `0x202f6aac..0x202f84ec` | Apps menu, ICAPRT loader and hook trampolines. ICAPTX is loaded here at run time. |
     | `0x2030a094..0x2030a12c` | TX-delay selector |
     | `0x2030beb8..0x2030dfa4` | Relocated and extended SET-menu tables, plus ATT/P.AMP code |
     | `0x2040a334..0x2040fe10` | Appended block: transverter, CI-V, frequency display, scope dB/div, banner |

   These features are **compiled into the image**: transverter (TRV1-8), RF-aware CI-V, the
   private CI-V command `0x1D`, TX delay up to 300 ms, per-transverter power cap, PTT inhibit and
   ATT/P.AMP, a frequency display up to 122 GHz, Scope dB/div and the opening banner.
3. **The ICAP runtime on the SD card**, which is not in the image.

   | File | Load address | Role |
   | --- | --- | --- |
   | `ICAPRT.BIN` | `0x207f1800` | The runtime proper: app loader, task, service table, audio tap, net, files, hooks |
   | `ICAPCOLD.BIN` | `0x209fc000` | @MODECFG, QSO mode, ADIF log, APRS GPS-mode integration, PSKReporter sender, DECODE > SET |
   | `ICAPTX.BIN` | `0x202f75ec` | Gated transmit path, the @TX/@CLOCK/@FREQ/@MYCALL/@MYLOC/@QTX files |
   | `ICAPSPOT.BIN` | `0x2080c42c` | Spot queue and PSKReporter IPFIX builder |

   The image only carries a loader stub and a table of 15 hook pointers. Every ICAP behaviour
   comes from these files, and ICAPRT also patches more Icom code at run time (section 6.4).

How v14 reports itself:
- The version string is unchanged: `AVSX3913 V5.43-E00`. The Version screen shows 1.50 [C, manifest].
- The opening screen draws `customized by Dawid SQ6EMM - 20261119v14` (string at `0x2040fa10`,
  drawn by `opening_banner_hook` 0x2040ebdc, which is patched in at 0x2014dabc) [C].
- A stale `... - 20261114v5` string sits unused at `0x2040d124` [C]. forum18 saw it in RAM.
- The ICAP service table reports `radio_id 0x9700` and `fw_build 0x97001710` [C].
- The ICAPRT header must carry the tag `0x8943657c` (image word at `0x202f7158`) [C]. Where that
  value comes from is [U]: it is not the CRC-32 of either image or of the cave.

---

## 2. Byte-level difference E1.50 -> v14 (main image)

- E1.50 is 4,215,604 bytes and ends at `0x2040a334`. v14 is 4,238,864 bytes and ends at
  `0x2040fe10` [C].
- The appended block is not in use in stock: the scatter table at `0x20005310` copies RW data
  from `0x20408970` (0x19c4 bytes) to `0x20410000`, and zeroes from `0x204119c4`. So
  `0x2040a334..0x20410000` is a free gap of 23,756 bytes in RAM, and v14 fills 23,260 of it [C].
- Because the main image runs from on-chip RAM, the "code" region also holds v14's writable
  variables, for example `0x2040a340` and `0x2040d040` [C].
- `cmp` finds 98 changed byte runs (`diff.txt`). The JSON has 330 `hex` ops and 310 `copy_from`
  ops. `copy_from` copies existing Icom strings and records into the new tables [C].

### 2.1 Every patched site in Icom code

Format: site, then the stock instruction or word, then what v14 does there. Unless noted, these
are [C] from the disassembly of both images.

**CI-V**

| Site | Stock | v14 |
| --- | --- | --- |
| 0x2000fa58 | `push {r3-fp,lr}`, the entry of the CI-V dispatcher | `b civ_dispatch_prehook` (0x2040f150). Handles the private command 0x1D. Rewrites RF to IF in `00`/`05` (5 or 6 data bytes) and in `25 00`/`25 01`. Then replays the prologue (`push`) and continues at 0x2000fa5c (verifier: not 0x2000fa60). |
| 0x200100b0, 0x200100d8, 0x20010100, 0x20010128 | `bl 0x2001000c` (frequency to BCD) | `bl civ_encode_freq_trv` (0x2040efbc). The receiver comes from 0x2047f032 bit 3. |
| 0x2001a240 | `b 0x2001000c` | `b 0x2040efbc` |
| 0x2001d67c | `b 0x2001000c` | `b civ_encode_freq_trv_main` (0x2040efd0) |

**Transmit: power, PTT and TX delay**

| Site | Stock | v14 |
| --- | --- | --- |
| 0x20025bd4 | `mov r0,r4` | `b trv_ptt_inhibit_hook` (0x2040eb3c): TX refused on a TRV slot whose PTT is OFF [I] |
| 0x200261b8 | `mov r0,r4` | `b trv_tx_power_cap` (0x2040e93c): caps the power level |
| 0x200535a4 | `ldrb r1,[r1,r0]` (TX-delay table) | `b txdelay_line_len_hook` (0x2040eab8) |
| 0x200eb06c..74 | `ldrb r0,[r0,#0x49]; pop; mov r0,#0` | `b trv_txdelay_select` (0x2030a094), then `b trv_txdelay_override_clear` (0x2040ea14) |
| 0x200f15f8 | `strb r1,[r2]` | `b txdelay_gate_reset_hook` (0x2040ea3c) |
| 0x200f1b38 | `ldr r0,[pc,#-0x124]` (second TX gate) | `b txdelay_gate_hook` (0x2040ea5c) |
| 0x202fa1cc/1f4, 0x202fa208/230, 0x202fa244/26c | TX Delay 144M/430M/1200M menu descriptors: max 5, choice list 0x202f8534 | max 13, list 0x20306b14 (OFF, 10, 15, 20, 25, 30, 40, 50, 75, 100, 150, 200, 250, 300 ms). **The stock SET > Function > TX Delay item therefore also offers up to 300 ms.** |

**Settings persistence**

| Site | Stock | v14 |
| --- | --- | --- |
| 0x200520a0 | `bl 0x20053e04` | `bl trv_after_settings_save` (0x2040d994) |
| 0x2006a198, 0x2006a228, 0x2006b254 | `bl 0x20053b38` (settings load) | `bl trv_after_settings_load` (0x2040d96c) |
| 0x2006a0ac | `bl 0x20067f70` (reset) | `bl trv_factory_reset` (0x2040d9a4) |
| 0x200b8f5c | `bl 0x20053c34` | `bl trv_after_settings_tick` (0x2040d97c) |

**SET menu (Transverter, Apps, TX Delay, keypad)**

| Site | Stock | v14 |
| --- | --- | --- |
| 0x2004d10c | `mov r1,#0x4d` ('M') | `b keypad_unit_letter_hook` (0x2040e1e0): 'k' while a TRV kHz value is being entered [I] |
| 0x20087d00 | `ldr r2,=0x20410734` | `b hook_87d00_index_clamp` (0x2040e030). Purpose [U]. |
| 0x200828d0, 0x20092060, 0x200a8e10, 0x200efcd0, 0x201291bc, 0x20132568, 0x20155e00, 0x20157434, 0x2015cea8, 0x20160978, 0x20163e0c, 0x20165fe0, 0x20166d5c, 0x20167610, 0x20168c8c, 0x201694c8, 0x20174110, 0x20177814, 0x2017834c, 0x2017930c, 0x20179a4c, 0x2017a790, 0x2017ac68 (23 literals) | `0x202f6aac` (a table of 0x18-byte records: handler, flags, four string pointers) | `0x2030beb8`. The table is moved and extended. 0x1a40 bytes match exactly; new records follow. |
| 0x200d569c | `mov r0,#2` | `b trv_menu_draw_hook` (0x2040dbc4) |
| 0x200d81a0/a4, 0x200d9c60/64 | `0x2030beb8` / `0x2030c104` | `0x2040ad64` / `0x2040afb0`. These two tables are moved to the appended block to free their space, and 8 records are added after them (to 0x2040cf80). |
| 0x200d89d8 | `cmp r5,#0x12c` | `b menu_item_id_hook_b` (0x2040e0b0): accepts item ids 0x12e..0x137 |
| 0x200d9090 | `push {r4-r6,lr}` | `b menu_item_id_hook_a` (0x2040e08c) |
| 0x203098b4/b8 | `{12, 0x2030919c}`: the SET top-level item list | `{14, 0x2040a634}`, which adds 0x12e (Transverter) and 0x137 (Apps) |
| 0x20309bcc/d0 | `{16, 0x20309616}`: the Scope Set list | `{17, 0x2040ee2c}`, which adds resource 0x49f7 (Scope dB/div) |

**ATT / P.AMP per transverter slot**

| Site | Stock | v14 |
| --- | --- | --- |
| 0x200acadc, 0x200acee0 | `strb r0,[r1,r4]` | `bl trv_apply_rfflags_store` (0x2030db74) |
| 0x200acbbc | `strb r1,[r0,#0x1cb]` | `bl trv_pamp_store_hook` (0x2030dba4) [I that this is P.AMP] |
| 0x200acd1c | `strb r1,[r0,#0x1cb]` | `bl trv_att_store_hook` (0x2030dbac) [I that this is ATT] |

**Scope dB/div**

| Site | Stock | v14 |
| --- | --- | --- |
| 0x200d2be0 | `and fp,r0,#0xff` | `bl scope_dbdiv_hook_spectrum` (0x2040fdac) |
| 0x200d2c18 | `ldr r0,[sp,#8]` | `bl scope_dbdiv_hook_waterfall` (0x2040fde8) |
| 0x20127160 | `add r4,r1,r0,lsl#1` | `bl scope_dbdiv_label_suffix` (0x2040ed74) |
| 0x201271d4, 0x201271dc, 0x201271f0 | `ldr r0/r1,=...` (scope reference labels) | `bl 0x2040ed2c` / `bl 0x2040ed50` / `bl 0x2040ed2c` |

**Frequency display up to 122 GHz**

| Site | Stock | v14 |
| --- | --- | --- |
| 0x20081464 | `add sp,sp,#0x18` | `b freq_text_trv` (0x2040e210), which writes RF digits into the display strings |
| 0x2011f824 | `push {r4-r6,lr}` (glyph lookup) | `b freqdisp_glyph_hook` (0x2040e40c) |
| 0x2013ed28, 0x2013f974, 0x2013fa98, 0x2013fcb4 | MAIN big-frequency drawing | `b 0x2040f6dc`, `0x2040f728`, `0x2040f7f8`, `0x2040e78c` |
| 0x2014b5b0, 0x2014bfe8, 0x2014c10c, 0x2014c308 | SUB big-frequency drawing | `b 0x2040f830`, `0x2040f87c`, `0x2040f94c`, `0x2040e8d0` |

**Other UI**

| Site | Stock | v14 |
| --- | --- | --- |
| 0x200eb90c | `push {r4-fp,lr}` (MAIN/SUB exchange) | `b trv_main_sub_exchange_hook` (0x2040f3b0): swaps MAIN and SUB Active too |
| 0x2014dabc | `ldr r1,[pc,#0x48]` | `b opening_banner_hook` (0x2040ebdc) |
| 0x2015813c | `mov r1,#4` | `ldrb r1,[r0,#8]`: mode-label length taken from the descriptor [I] |
| 0x201581a0 | `mov r3,#4` | `bl 0x202f75d0` (strlen of r2): 3- and 4-character decoder names [I] |
| 0x2015e108 | `0x20321598` (RTTY decode screen title descriptor) | `0x202f715c` (a copy, "RTTY DECODE", that the runtime can rewrite to `<NAME> DECODE`) [I] |

**ICAP hooks (each ends in the hook table at 0x202f73b0)**

| Site | Stock | v14 |
| --- | --- | --- |
| 0x200824c0 | `push {r4,lr}` (function entry) | `b icapl_tramp_tick` (0x202f7400) -> `icapl_poll_tick` |
| 0x2011a900 | `b 0x2011ab38` (case in a screen-draw switch) | `b 0x202f7414`, hook 4 |
| 0x2011abfc | `ldr r0,[pc,#0x7e0]` | `b 0x202f7430`, hook 5 |
| 0x202f0208 | fn-pointer `0x20078b6c` | `0x202f7458`, hook 6 |
| 0x200f023c | `push {r4-sl,lr}` | `b 0x202f7484`, hook 7 |
| 0x200f5328 | `bl 0x200f515c` (recorder consumer) | `bl 0x202f74b8`, hook 8 (RX audio tap) |
| 0x202f0308 | fn-pointer `0x2006fe98` | `0x202f74e0`, hook 9 |
| 0x200b8e70 | `bl 0x20031610` | `bl 0x202f750c`, hook 10 |
| 0x20055f48 | `bl 0x200255d8` | `bl 0x202f7540`, hook 11 |
| 0x20055e78 | `bl 0x200e6a38` | `bl 0x202f7560`, hook 12 |
| 0x20055e94 | `bl 0x200e6a90` | `bl 0x202f7580`, hook 13 |
| 0x20076ad8 | `bne 0x20076aec` | `bne 0x202f75a0`, hook 14 |

Not patched in the image, but patched at run time by the ICAP files: 0x200e76d0, 0x200543a4,
0x20138d4c, 0x20138dac (ICAPTX); 0x2005641c, 0x20056710, 0x20055d78, 0x20055d94, 0x20055ec8,
0x2015d7c4, 0x2015d7d8, 0x2007e9cc, 0x20076b0c (ICAPRT); 0x200efa08, 0x2008a90c and the GPS TX
Mode descriptor at 0x202fe884 (ICAPCOLD). See section 6.4.

### 2.2 Added regions

| Range | Content |
| --- | --- |
| 0x202f6aac..0x202f6c10 | Apps-menu row records: 17 x 0x14 bytes, handlers 0x2040daa0+8k. Verifier: record 0 has a different shape. It is {0x20092a7c, 0x01010008, stock "SET" string, 0x2040daa0, 0}. Records k = 1..16 are {0x10700, name, name, handler, 0}, with name = 0x202f7190+0x20(k-1). A partial 18th record (name 0x202f7390) sits at 0x202f6c00. Exact field meaning [I]. |
| 0x202f6c10..0x202f7020 | Thumb ICAPRT loader (`icapl_*`) |
| 0x202f7020..0x202f7178 | Loader strings, the status-text table 0x202f7110, the path, the tag at 0x202f7158, the title descriptor at 0x202f715c |
| 0x202f7178..0x202f73ec | Loader state; 17 rows x 32 bytes; hook table 0x202f73b0..0x202f73e8 |
| 0x202f73f8 | `"ISTB"` marker [U] |
| 0x202f7400..0x202f75cc | ARM trampolines for the hooks |
| 0x202f75d0 | strlen helper |
| 0x202f75ec..0x202f84e8 | Space for ICAPTX, overwritten at run time |
| 0x2030a094..0x2030a12c | `trv_txdelay_select` |
| 0x20306b14..0x20306b84 | Two copies of the 14-entry TX-delay choice list |
| 0x2030beb8..0x2030da00 | Relocated and extended SET label table (formerly 0x202f6aac) |
| 0x2030da60..0x2030dd30 | ATT/P.AMP sub-page: state, items, code |
| 0x2040a334..0x2040ad64 | TRV configuration, menu records, labels, choice lists |
| 0x2040ad64..0x2040cf80 | The two relocated tables, plus new records |
| 0x2040cf90..0x2040d150 | Display cache, TX-delay override tables, banner parameters |
| 0x2040d150..0x2040fe10 | Code. Some of it is dead "legacy" code from earlier builds (section 4.6). Also the banner string and scope state at 0x2040fa40. |

---

## 3. The A/B bootloader (bootstrap sector, v14)

The bootstrap differs from stock in only three places [C]:
- Offset 0x88: the length of the loader copied to RAM grows from 0x890 to 0xf00 [I for the meaning].
- 0x4840: the loader main's `bl 0x200045b8` (stock slot logic) becomes `bl boot_ab_select_slot`
  (0x20004890).
- 0x4890..0x4e68 (1,496 bytes), previously erased flash: the new code.

The loader runs from on-chip RAM at 0x20004000. Its functions are in the JSON (`boot_*`).

```
boot_loader_main 0x20004808
  -> ... clock/SPIBSC init (stock)
  -> boot_ab_select_slot 0x20004890
       enable PMU cycle counter
       cur = boot_marker_is_slot_b()   ; 16 B at 0x18ff0000 == "SX3913 V0.10-000" -> B
       A = 0x18010000, B = 0x18800000 ; r6 = current, r7 = other
       if !boot_power_key_held():          ; normal boot
            if boot_slot_image_valid(cur): boot cur
       if boot_slot_image_valid(other):   ; key held, or current slot damaged
            cur==B ? erase marker sector 0xff0000 (-> A) : program marker (-> B)
            cur = re-read marker
       decompress slot cur+8 (len at +4) to 0x20005000 (stock LZSS 0x200044a0)
  -> set VBAR 0x20005000, MMU/cache off, jump 0x20005000
```

`boot_power_key_held` [C code, I pin meaning]:
1. Return at once if 0xfcfe0004 bit 7 is set. What that register is, is [U].
2. Set bit 5 of 0xfcfe7004, which is probably the port-1 input-buffer enable.
3. After 768 cycles, require that PPR1 (0xfcfe3204) bit 5 reads 0.
4. Keep checking for 300 x 3,840,000 PMU cycles, about 2.9 s at 400 MHz.
5. Restore 0xfcfe7004 and return 1 if the key was held all along.

forum18's emulator runs agree: releasing POWER at 1 s kept slot A, and releasing at 3 s or 5 s
switched to slot B and rewrote the marker [C emulator].

`boot_slot_image_valid` (0x20004a78) is a purely structural check [C]:
- The header length is non-zero and at most 0x3dfff0.
- The decompressed size is 0x1000..0x40b000.
- The second segment's lengths are sane: length at most 0x1000000.
- A dry LZSS walk (0x20004b60) of each segment ends inside its compressed length, and no more
  than 7 bytes short of it.

There is no CRC and no MD5. So the "fallback on structural damage" catches a truncated or
erased slot, not a corrupted one [C].

Flash writes go through SPIBSC manual mode (0x3fefa000):
- erase: `0xd8 @0xff0000`
- program: `0x02 @0xff0000` with 16 bytes
- status polling: `0x05`
- then back to XIP, with a cache-line invalidate of 0x18ff0000

The marker semantics match stock: an erased marker is slot A [C].

Risk, unchanged from earlier notes: installing v14, and going back to official firmware, each
rewrite sector 0 once (firmware-versions-diff.md section 2).

---

## 4. Transverter feature (compiled into the image)

### 4.1 Configuration block `trv_cfg` at 0x2040a340 (128 bytes, EEPROM 0x3e000) [C]

| Off | Type | Meaning |
| --- | --- | --- |
| +0x00 | char[4] | `"TRV9"` |
| +0x04 | u32 | 0x00800001: size 0x80, version 1 |
| +0x08 | u16 | checksum: sum of the u16 words at +0x0c..+0x7f |
| +0x0a | u16 | layout revision. Not 1 -> migrate (zero +0x50..+0x7f), then set to 1 (`trv_cfg_migrate`) |
| +0x0c | u8 | MAIN Active slot (0 = off, 1..8) |
| +0x0d | u8 | SUB Active slot |
| +0x0e | u8 | 1 once SUB Active was initialised from MAIN (`trv_cfg_load_and_migrate`) |
| +0x10 | {u32 rf_khz, u32 if_khz}[8] | TRV1..TRV8. A slot counts as configured only if both are non-zero. |
| +0x50 | u8[4][8] | Per slot: [0] MAX TX Power index 0..4, [1] TX Delay index 0..14, [2] PTT (non-zero = inhibit), [3] RF flags (bit 0 P.AMP, bit 2 ATT) |
| +0x70 | u8 | Scope dB/div: 0 = 10 dB, 1 = 6, 2 = 3, 3 = 1 (read at 0x2040a3b0) |

Related state:
- `0x2040a440`: dirty flag.
- `0x2040a441`: load state; 1 = from EEPROM, 2 = defaults.
- `0x2040a442`: save counter.

Persistence:
- Loaded by `trv_cfg_load_eeprom` (0x2040d848) through stock EEPROM read 0x20051ce4(0x3e000, buf, 0x80).
- Saved by `trv_cfg_save_if_dirty` (0x2040d8f0) when the load state is non-zero, the dirty flag
  is set and stock 0x20051f20(0x3e000, 0x80) returns 1; it then recomputes the checksum and writes
  with 0x20051e04. (Verifier: 0x20051f20 is not a compare against the EEPROM copy. It takes only
  an address and a length and checks a per-64-byte-block table at 0x20410838; stock 0x20052008
  uses it the same way before a queued write. "EEPROM block not busy" is [I].)
- `trv_cfg_load_eeprom` reads into a staging buffer at 0x2040a3c0 and copies to 0x2040a340 only
  if magic, size/version word, checksum and MAIN slot <= 8 all pass [C].
- The calls ride on the stock settings load, save and tick (section 2.1).
- The stock "all reset" zeroes the block (`trv_factory_reset`).

This block lives outside the five stock settings blocks of bring-up gate 22. It does not move
with `1A 05` settings, and an official reflash does not clear it [I].

### 4.2 Behaviour [C unless noted]

- **Bands.** `trv_band_of_khz`:
  - < 100 MHz -> none
  - 100-430 MHz -> 2 m
  - 430-1240 MHz -> 70 cm
  - 1240-1400 MHz -> 23 cm
  - >= 1.4 GHz -> none

  A slot applies to a receiver only when that receiver's frequency lies on the slot's IF band
  (`trv_if_to_rf_rx`). This agrees with forum19: TRV1 with IF 432 did nothing to SUB on 145
  [C emulator].
- **Frequency mapping.** RF_kHz = dial_kHz + (rf - if). The Hz remainder is kept.
- **Limits.** RF at most 990,000,000 kHz. IF at most 4,294,966 kHz, and it must be a frequency
  the radio accepts (stock check 0x20025818, bit 7 clear). The display handles up to 122 GHz
  (release notes); layout 6 is used at 100 GHz and above.
- **MAIN/SUB.**
  - Separate Active slots at +0x0c and +0x0d (`trv_active_entry_rx`).
  - The display and CI-V use the operating band (0x2047f032 bit 3).
  - Transmit settings use 0x2047f032 bit 1 (`trv_active_entry_tx`), which selects SUB in
    satellite mode [I for the bit's meaning, C that bit 1 is read]. This is the release note
    "SAT mode: transmit settings follow SUB Active".
  - MAIN/SUB exchange swaps the two Active bytes (`trv_main_sub_exchange_hook`).
- **MAX TX Power.**
  - Choices 1%, 2%, 3%, 4%, 5% (strings at 0x2040acd8).
  - `trv_tx_power_cap` limits the power level to table 0x2040d048 = 3, 5, 8, 10, 13. These are
    stock power units [I].
  - Index above 4 means no cap.
- **PTT.** ON/OFF. Non-zero +2 makes `trv_ptt_inhibit_hook` report "inhibit" [I].
- **ATT / P.AMP.**
  - Stored per slot.
  - Written back when the owner changes them on the band (`trv_att_store_hook`,
    `trv_pamp_store_hook`).
  - Re-applied when the slot becomes active (`trv_apply_rfflags_store`, `trv_apply_rfflags_now`,
    which calls stock 0x2009bf18 and 0x200acea4 for each receiver).
  - ATT and P.AMP are mutually exclusive in the TRV page.
- **TX Delay.** Per slot:
  - Choices: Stock, OFF, 10, 15, 20, 25, 30, 40, 50, 75, 100, 150, 200, 250, 300 ms.
  - Index 1..6 map to the stock settings 0..5. Index 7..14 use the override tables.
  - The stock TX Delay item now offers the same long values (section 2.1).
  - Mechanism, matching forum19 [C static + emulator RAM]:
    - `trv_txdelay_select` sets `0x2040d040` (delay-line passes, from 0x2040d04a[idx] = 17, 22,
      34, 47, 72, 97, 122, 147) and `0x2040d058` (gate, from 0x2040d064 = 80, 100, 150, 200, 300,
      400, 500, 600, in 0.5 ms units).
      Verifier: idx is 6..13. The pass table is indexed from 0x2040d04a, so its data is at
      0x2040d050..0x2040d057. The gate table is indexed as halfwords from 0x2040d058, the gate
      variable itself, so its data is at 0x2040d064..0x2040d073 [C].
    - `txdelay_line_len_hook` uses the override and, above 12 passes, moves the delay buffer to
      0x2040d074 (160 bytes) by rewriting the literal at 0x2005394c.
    - `txdelay_gate_hook` replaces the second gate with an accumulated count.
  - 147 passes x 2 ms + about 6 ms fixed = about 300 ms.

### 4.3 Private CI-V command 0x1D (not in SQ6EMM's documentation) [C]

`civ_dispatch_prehook` sends cmd 0x1D to `civ_cmd_1d_trv_v2` (0x2040f22c), which falls back to
`civ_cmd_1d_trv` (0x2040d58c). Notation: n = number of bytes after the command byte (the frame
length at 0x20410056 minus 4). The reply carries `1D <sub> ...`, or FB/FA (stock 0x2000f5f4 /
0x2000f4a0).

| Request | n | Effect |
| --- | --- | --- |
| `1D 00` | 1 | Reply `1D 00 <MAIN slot>` |
| `1D 00 ss` | 2 | Set MAIN and SUB Active to ss (0..8; slot must be configured) -> FB |
| `1D 01 ss` | 2 | Reply `1D 01 ss <RF kHz 5 B BCD LE> <IF kHz 5 B BCD LE>` |
| `1D 01 ss RF5 IF5` | 12 | Set slot ss. RF <= 990 GHz; IF valid. RF = IF = 0 clears the slot and deactivates it. -> FB |
| `1D 02` | 1 | Reply `1D 02 <load state | 0x10 if unsaved>` |
| `1D 03` | 1 | Reply `1D 03 <MAIN slot> <SUB slot>` |
| `1D 03 rr ss` | 3 | Set receiver rr (0 MAIN, 1 SUB) to slot ss -> FB |

Every set marks the block dirty and sets redraw flag 0x204105fd |= 0x40.

### 4.4 RF-aware CI-V frequency [C]

- **Read.** `civ_encode_freq_trv` replaces stock 0x2001000c (frequency to BCD) at six of its 27
  call sites. When a TRV applies to the receiver, it writes **6 bytes (12 BCD digits, Hz)** of the
  RF frequency, whatever the frequency. Otherwise it calls the stock encoder (5 bytes).
  - The six sites are: the four ports of the transceive `00` broadcast (`civ_build_tc_freq`,
    0x200100b0..0x20010128), `03` read (0x2001a240) and `25` read (0x2001d67c, always MAIN).
  - **Not converted** (verifier, from the CI-V agent's handler map): the other 21 callers still
    give the IF in 5 bytes. They are `1C 03` TX frequency (0x2001b98c), `02` band edges, `1E 01`/`1E 03`
    TX band edges, `27 1E` scope fixed edges, `27 15` span and the `27 00` scope-waveform
    frames on LAN and USB. So "CI-V reports RF" holds for `00`/`03`/`25` only [C].
- **Write.** `civ_dispatch_prehook` accepts `00`/`05` with 5 or 6 bytes and `25 00`/`25 01` with
  6 or 7 bytes. It converts RF to IF (`civ_decode_freq_trv`, which checks band and range). A
  6-byte value is shortened in place to 5 bytes, with FD moved and the length decremented, before
  the stock handler sees it.
- forum19 saw the same on the emulator: `03` returned 10 369 000 000 Hz as 6 bytes [C emulator].
- `25 00`/`25 01` replied FA in satellite mode [C emulator, forum19]. Cause [U].

### 4.5 UI pages

**SET top list** (0x2040a634) gains two items:
- 0x12e **Transverter**: page item list 0x2040eed0. It contains MAIN Active and SUB Active
  (choices OFF, TRV1..TRV8, list 0x2040a6c4) and TRV1..TRV8 (items 0x12f..0x136).
- 0x137 **Apps**: 17 rows, ids 0x387..0x397, menu list 0x2040a691.

**A TRVn page** (`trv_menu_slot_page_open` 0x2040e0e4) has [I for the id meanings]:
- RF and IF, each a keypad entry in kHz: items 0xe00a+2k, titles "TRVn RF (kHz)".
- MAX TX Power, TX Delay and PTT (ids 0x48e2..0x48e4).
- An ATT / P.AMP sub-page (ids 0x567/0x568).

Rows show `RF  ---` until set, then e.g. `10368.000 GHz` (`trv_labels_rebuild`). Number entry
uses the stock numeric keypad (0x200495ec) with callbacks 0x2040dd8c, 0x2040ddec and 0x2040dde4.

The menu records added after the relocated tables (0x2040ce50..0x2040cf80) use handler
0x2040e0e4 for the 8 TRV pages and 0x2040db3c for Apps [C].

**Scope Set** gains **Scope dB/div** (10/6/3/1 dB). The implementation:
- tracks a per-receiver noise floor from a 161-bin histogram (`scope_floor_track`);
- rescales spectrum and waterfall (`scope_dbdiv_map`);
- relabels the scope reference strings (`/6dB` etc.).

### 4.6 Dead code

Earlier single-slot and display versions are still in the image but unreachable: no branch or
literal reaches them [C, `xrefs.py`]. They are:
- `civ_legacy_prehook` 0x2040d4b8
- `civ_legacy_encode_freq_trv` 0x2040d348
- `freqdisp_legacy_*` 0x2040e664/6b0/748/7a8/7f4/88c

Also only reachable from them: `trv_legacy_active_entry`, `trv_legacy_if_to_rf`,
`civ_legacy_decode_freq_trv`, `freqdisp_legacy_layout` and the v5 banner string.
`civ_cmd_1d_trv` (sub-commands 01 and 02) is still live.

Verifier: `trv_txdelay_select_v1` (0x2040e97c, an older copy of `trv_txdelay_select`) also has no
branch, literal or movw/movt reference, so it is dead too [C].

---

## 5. The ICAPRT loader stub in the image (cave 0x202f6c10, Thumb) [C]

```
stock fn 0x200824c0 (periodic) --patched--> icapl_tramp_tick 0x202f7400
  -> icapl_poll_tick 0x202f6f20
       runtime up (hook0 != 0)? -> hook1 (ICAPRT tick)
       else, SD present (0x20522000+0x6ec == 1): 3000 ms after SD first seen (tick 0x20411920)
            -> icapl_load_icaprt 0x202f6d04, status -> 0x202f7178
            if menu page 0x2047f042 == 0x137 (Apps): hook3 or icapl_apps_rows_fill_status
Apps row tap  -> 0x2040daa0+8k -> apps_menu_row_selected -> icapl_apps_row_select(k)
Apps open     -> apps_menu_open 0x2040db3c -> icapl_apps_menu_open
```

`icapl_load_icaprt` checks:
1. SD present, otherwise status 1 "No SD card".
2. `C:\IC-9700\Apps\ICAPRT.BIN` opens, otherwise status 2 "missing". The stock FatFs wrappers are:

   | Address | Function |
   | --- | --- |
   | 0x201d8b2c | open |
   | 0x201d8c8c | seek |
   | 0x201d8bdc | read |
   | 0x201d8b84 | close |
   | 0x20056bcc | error map |

3. A 32-byte header [C]:

   | Off | Field | Required |
   | --- | --- | --- |
   | +0 | magic | `ICRT` |
   | +4 | version | 0x00200001 |
   | +8 | firmware tag | 0x8943657c (= `[0x202f7158]`) |
   | +0xc | load address | 0x207f1800 |
   | +0x10 | size | 0x58..0x4800, a multiple of 4, file size = size + 0x20 |
   | +0x14 | CRC-32 of the body | must match |

   Failures map to status 3 bad header, 4 other firmware, 5 bad size, 6 read error, 7 bad CRC.
4. The body at 0x207f1800 has its own header (status 8 "bad table" if any check fails):
   - `ICRX`, the same tag, build 0x97001710, count 18;
   - 18 export pointers, each inside the image and above 0x207f1857.
5. D-cache clean, I-cache invalidate, then call export 0 (init). It must return 0x97001710,
   otherwise status 9 "init failed".
6. On success, status 10:
   - exports 1..14 go to `hook[1..14]` (0x202f73b4..0x202f73e8);
   - exports 15, 16 and 17 go into the vector-table literals 0x20005030 (data abort), 0x2000502c
     (prefetch abort) and 0x20005024 (undefined). ICAPRT owns those exceptions while it is loaded.
   - export 0 is stored last, in hook[0] (0x202f73b0), which marks the runtime as up.

The hook table (the export index equals the hook index):

| Hook | ICAPRT | Called from | Role |
| --- | --- | --- | --- |
| 0 | 0x207f4d75 `hook0_init` | loader | init; doubles as the "runtime up" flag |
| 1 | 0x207f4945 `hook1_tick` | 0x200824c0 entry | periodic runtime work |
| 2 | 0x207f32a5 | Apps row tap | start, show or stop an app |
| 3 | 0x207f3325 | Apps open / refresh | scan and fill the rows |
| 4 | 0x207f3101 | screen-draw switch case 0x2011a900 | draw the app window |
| 5 | 0x207f3d61 | 0x2011abfc | keep or close the app window |
| 6 | 0x207f3ea5 | fn-ptr 0x202f0208 (stock 0x20078b6c) | key: owner abort of TX, close window |
| 7 | 0x207f3ed9 | entry of 0x200f023c | consume EXIT while the window is open |
| 8 | 0x207f2a8f | 0x200f5328 | RX audio tap |
| 9 | 0x207f2e9d | fn-ptr 0x202f0308 (stock 0x2006fe98) | mode button: RTTY -> RTTY-R -> decoder modes [I] |
| 10 | 0x207f230d | after 0x20031610 at 0x200b8e70 | decode-text pump to the RTTY decode screen |
| 11 | 0x207f2fc9 | 0x20055f48 | returns 2 while a decoder is active [I: "decode type"] |
| 12 | 0x207f2fe1 | 0x20055e78 | RTTY task: number of recorder-queue blocks |
| 13 | 0x207f300d | 0x20055e94 | RTTY task: copy 36 samples of the selected channel |
| 14 | 0x207f238d | 0x20076ad8 | "decoder active on this band" |

Hooks 11-13 sit in the stock RTTY decoder task near 0x20055d00. While a decoder mode runs, that
task (and so the DECODE screen's audio mini-scope) is fed from the recorder queue [C for the data
flow, I for the purpose].

Verifier: the trampolines for hooks 11, 12 and 13 (0x202f7540/60/80) call the hook **instead of**
the stock callee (0x200255d8, 0x200e6a38, 0x200e6a90) whenever the hook pointer is non-zero. Each
hook then tail-calls the stock function itself when no decoder is active (`[state+0x368] == 0`).
Hook 14 returns a flag that picks between the two stock branch targets [C].

---

## 6. The ICAP runtime (SD-card files)

### 6.1 Memory map [C]

| Range | Use |
| --- | --- |
| 0x207f1800..0x207f5ff0 | ICAPRT image. The loader allows up to 0x207f6000. |
| 0x207f6000..0x20809000 | App image + bss (`app_base`), 0x13000 bytes |
| 0x20809000..0x2080b000 | App stack, 8 KiB (`stack_lo/hi`). `free_lo` = bss_end aligned to 8, `free_hi` = 0x20809000. |
| 0x2080c42c..0x2080ce00 | ICAPSPOT, placed after stock's 0x42c-byte area at 0x2080c000 |
| 0x209ad080..0x209ea000 | App heap, 0x3cf80 bytes. Offered and pointer-valid only when svc.abi_version > 1. |
| 0x209ea000..0x209eb000 | `icap_state`, the runtime state. It is zeroed at init. |
| 0x209eb000..0x209fb000 | RX ring, 32,768 x int16 at 8 kHz |
| 0x209fb000..0x209fb400 | Second-level page table for the 0x20900000 MB: 256 small-page entries, identity-mapped [C] |
| 0x209fc000..0x209fda20 | ICAPCOLD code; its data runs to 0x209fdb98 |
| 0x209fdc00..0x209fdff8 | ICAPSPOT data |
| 0x209fe000, 0x209ff000 | Stack / guard pages [I] |
| 0x202f75ec..0x202f84e8 | ICAPTX, inside the image cave |

`rt_app_ptr_ok` (0x207f26e8) gates every pointer an app passes [C]. A pointer is valid if it is
inside the app window (0x207f6000..0x2080b000, length at most 0x15000) or, for ABI > 1, inside the
heap. Strings must end within 256 bytes.

### 6.2 Sandbox and task model

**Init (`hook0_init` 0x207f4d74)** [C]:
1. Zero the state.
2. Read CP15 (`rt_cp15_read`): require a privileged mode (CPSR mode not user, else code 3) and
   SCTLR M and C set (else 4).
3. Check that TTBCR is 0 and TTBR0 points at 0x20000000 (else 5). Check that L1 entry +0x800 is
   0x20085c06 (else 6). (Corrected by the verifier: the TTBR check gives 5, not 6.)
4. Read L1 entry +0x824 (the 0x20900000 MB):
   - stock section 0x20984c12: go on;
   - 0x209fb009, left by an earlier load: put the stock section back first (0x207f47bc
     `rt_mmu_restore_section`, interrupts off);
   - anything else: status 6.
5. Build the L2 table at 0x209fb000 (`rt_pt_install` 0x207f29a0) and check it (`rt_pt_verify`,
   else 7). Clean the cache over 0x209ae000..0x209fe000.
6. Install the table (`rt_mmu_install_window` 0x207f47f8). This writes L1 +0x824 = 0x209fb009, then
   checks the new translations with ATS1CPR/PAR and puts the section back on a mismatch (else 8).
   The state becomes 1, or 2 if the entry was already 0x209fb009.

   An error status (3..9) does not abort init. It skips the MMU work and the ICAPCOLD load, but the
   Icom-code patches and the ICAPTX load still follow [C].

   **What the remap does** [C from the descriptors, by the ARMv7 short-descriptor format;
   `rt_pt_entry` 0x207f1afa]:
   - Stock maps the MB as one section: normal non-cacheable, AP full access, **XN**.
   - The new table maps 0x209ae000..0x209fdfff as cacheable (TEX 101, B 1), AP full access,
     XN except 0x209fc000..0x209fdfff, which is ICAPCOLD's code.
   - The rest of the MB (0x20900000..0x209adfff, which holds the heap's first page, and
     0x209fe000..) stays non-cacheable and XN.
   - Every page is AP=11, so this protects nothing. It exists to make ICAPCOLD executable and
     the runtime's data cacheable.
   - The app window 0x207f6000..0x2080b000 is in the 0x207 MB and is not touched.

   Steps 7-11 follow.
7. Patch Icom code (section 6.4).
8. CRC-32 its own code 0x207f186c..0x207f5f08, giving the tag `0xd8e99921`.
9. Load ICAPCOLD (if the state is 1 or 2) and ICAPTX. A failed load zeroes the destination.
10. Run `cold_init`.
11. Return 0x97001710.

**Apps** are scanned from `\IC-9700\Apps` (`rt_apps_scan`). The checks are:
- the header per `icap.h`: ABI 3, header size 64 or 96, the models bit, `fw_build` 0 or 0x97001710;
- the size fits the window;
- relocations apply;
- CRC-32.

The error strings are at 0x207f5ecc: no SD card, open failed, read error, bad header, wrong radio,
wrong firmware, too big, bad CRC, bad relocation, bad size.

Decoder-mode declarations (96-byte headers) are copied to `icap_state+0x324` (0x209ea32e+8n,
forum19).

**Running an app** [C]:
- `rt_task_create` makes a low-priority RTX task. If none is free it shows "No free RTX task slot".
- `rt_app_start` prepares the service table and the memory.
- `rt_app_task` calls the entry point and reports "App returned".
- Stop is cooperative. `should_stop` reads `+0x10`. After about 3 s the watchdog (`rt_app_watchdog`)
  kills the app ("App killed (no stop)").
- `hook1_tick` checks the stack guard ("Killed: stack overflow").
- A fault reaches `rt_exc_*`, then `rt_crash_report`: `CRASH pc .. fsr .. far ..`, and
  "App crashed at 0x..". The radio keeps running.
- Autostart: `AUTORUN.CFG`, whose first line names an .APP, starts about 15 s after boot
  (`rt_autorun`).

**There is no hardware privilege separation.** Apps run privileged in the same address space.
No CPS or MSR to user mode exists anywhere in ICAPRT. The MMU remap gives no protection: every
page is full access, see step 6. Only the pointer checks in the service calls and convention
keep an app in its place. This confirms CUSTOM-FW.md [C].

**The app window** is drawn by hook 4. It shows the title, 8 lines of 32 characters from
0x209ea21c, the state ("- running", "- stopping", ...) and the EXIT behaviour:
- `EXIT: close`
- `EXIT: stop`
- `EXIT: hide (keeps running)` for `ICAP_FLAG_BACKGROUND`

Hooks 5, 6 and 7 keep the window up (screen id 0x2b in 0x204f54f0) or close it.

### 6.3 Service table `icap_svc` at 0x207f5f08 [C]

The static header is {abi 1, 0x9700, 0x97001710, size 0x48}. `rt_app_start` sets the ABI/size
fields for the app it starts, and the heap fields are filled at load. The pointers below are
Thumb addresses (+1 omitted).

| Off | Field | Address | Behaviour |
| --- | --- | --- | --- |
| 0x10 | print | 0x207f29c8 | append a line, scroll 8 lines |
| 0x14 | set_line | 0x207f277c | line 0..7, string checked |
| 0x18 | clear | 0x207f1ce8 | |
| 0x1c | f_open | 0x207f3b94 | Names beginning with `@` go to ICAPCOLD 0x209fd300 if it is loaded, else to ICAPTX 0x202f8018, else -4. Otherwise a name check, then ROOT (0x10) or RADIO (0x20) folders. Up to 4 files; -2 when full. |
| 0x20 | f_read | 0x207f4780 | stock fs_read |
| 0x24 | f_write | 0x207f4770 | stock fs_write |
| 0x28 | f_close | 0x207f1da8 | |
| 0x2c | sleep_ms | 0x207f3814 | |
| 0x30 | yield | 0x207f1e1e | |
| 0x34 | tick_ms | 0x207f1e22 | `[0x20411920]` |
| 0x38 | mem_info | 0x207f2824 | layout as in 6.1 |
| 0x3c | radio_state | 0x207f2874 | MAIN/SUB frequency, mode code, is_tx |
| 0x40 | should_stop | 0x207f1e30 | |
| 0x44 | task_id | 0x207f1e40 | |
| 0x48/0x4c | heap_base/heap_size | filled at app start | 0x209ad080 / 0x3cf80 for ABI > 1 [I for the exact values] |
| 0x50 | clock_now | 0x207f2bd4 | RTC (0x20410577 / 0x2041057e) |
| 0x54 | audio_read | 0x207f279c | ring 0x209eb000. The first call only arms it. Returns -7 once after an overrun. |
| 0x58 | audio_rate | 0x207f1e18 | 8000 |
| 0x5c | decode_out | 0x207f3090 | queue of 8 x 0x54 bytes, drained by hook 10 into the native RTTY/DECODE text |
| 0x60 | tx_begin | filled by ICAPTX | 0x202f83f9 |
| 0x64 | tx_audio_write | filled by ICAPTX | 0x202f7e65 |
| 0x68 | tx_end | filled by ICAPTX | 0x202f7c25 |
| 0x6c | net_status | 0x207f1f0c | 0, or -9 if the LAN link check fails |
| 0x70 | net_open | 0x207f41cc | TCP or UDP over the wired LAN through the stock IP stack (0x201ed4d8..0x201f7f58). TLS -> -6. At most 2 connections. |
| 0x74 | net_send | 0x207f4030 | |
| 0x78 | net_recv | 0x207f3f58 | |
| 0x7c | net_close | 0x207f1fa8 | |
| 0x80 | net_error | 0x207f1f22 | |
| 0x84 | popup | 0x207f2cc0 | the radio's popup, up to 7 x 31 |
| 0x88 | remove | 0x207f3358 | stock unlink 0x201d8a24 |
| 0x8c | mode | 0x207f28d4 | registered decoder-mode name |

**Virtual `@` files** [C for the names and owners, I for some details]:
- **ICAPTX** `tx_vfile_dispatch` handles @MYCALL, @MYLOC, @CLOCK, @TX and @FREQ (name strings in
  ICAPRT at 0x207f5e5c), plus @QTX0 and @QTX1.
  - The @TX line fields come from the ICAPRT strings `err= under= peak= beacon= owner= clk= gate=`.
  - @FREQ is `f=<Hz> usb=1 rx=<main|sub> trv=<n>`. The true frequency comes from
    `tx_true_rf_freq`, which reads the image's TRV block at 0x2040a34c, so ICAPTX depends directly
    on the v14 image layout.
- **ICAPCOLD** `cold_vfile_dispatch` handles @MODECFG (`mode= sub= pskr= flo= fhi= scope= gen=`),
  @QSO (`n= cq= q= t=`), @QTXC, @QLOG and @SPOT, and passes everything else on to ICAPTX.

### 6.4 Run-time patches made by the ICAP files [C]

`rt_patch_word` / `rt_patch_blx` (0x207f23e0 / 0x207f2416) first verify the old word, then write
the new one with cache maintenance. Each patch is applied only if every expected word matches.
This is the "files refused by the other image" mechanism, together with the CRC tags.

| Site | Stock | New | By |
| --- | --- | --- | --- |
| 0x2007e9cc, 0x20076b0c | `bl 0x2006c748` | `blx rt_rtty_mode_wrap` (returns 2 while a decoder is active) | ICAPRT |
| 0x2005641c | `ldrh r0,[fp,#2]` | `bl 0x207f2474` (same load, clamped to 511) | ICAPRT |
| 0x20056710 | literal 0x202ee994 | 0x207f1858, a 16-byte copy of that table (writable by the runtime) | ICAPRT |
| 0x20055d94 | `add r0,r0,r4` | `blx 0x207f2469` -> `rt_rtty_scope_adjust` | ICAPRT (table 0x207f5e80) |
| 0x2015d7c4, 0x2015d7d8 | `bl 0x20121280` | `blx rt_rtty_draw_skip` | ICAPRT |
| 0x20055d78 | `movw r5,#0x8a2` | `blx 0x207f245d` (r5 = scope parameter) | ICAPRT |
| 0x20055ec8 | `mov r8,#0` | `blx 0x207f2451` (r8 = scope parameter) | ICAPRT |
| 0x200e76d0 | `bl 0x201fde48` (LAN TX audio fetch) | `blx tx_audio_hook` 0x202f75ed | ICAPTX |
| 0x200543a4 | `ldrb r0,[r0,r1]` | `blx 0x202f77d1` (modulation-source lookup override) [I] | ICAPTX |
| 0x20138d4c, 0x20138dac | `bl 0x20121f44` | `blx rt_emission_frame_draw` (red or green frame on the emission button) | ICAPTX |
| 0x200efa08 | expected 0xebfffd18 | `blx 0x207f25b5` (RX-History injection for APRS) [I] | ICAPCOLD |
| 0x2008a90c | `ldrb r2,[r2,#0x56f]` | `blx 0x207f25e5` | ICAPCOLD |
| desc 0x202fe884 | GPS TX Mode: setting pointer 0x2048171a, max 2, list 0x202f8ff4, handler 0x200e5114 | ICAPCOLD checks the pointer, max and list first. Then: setting pointer -> 0x209fdb64 (a COLD byte), max 3, list 0x209fdb70 (+"APRS"), handler 0x207f25f1 [C, verifier added the pointer swap] | ICAPCOLD |

### 6.5 Audio taps [C]

**RX.** Hook 8 receives each 36-frame block of the recorder queue (48 kHz stereo; L = MAIN,
R = SUB). It:
- picks one slot (`state+0x634`);
- runs a 96-tap FIR (`0x207f5d8c`);
- decimates by 6 into the ring.

Blocks are dropped while the selected receiver's band transmits. CUSTOM-FW.md section 2.2 and
forum19 measured the response: flat to 3 kHz, -6 dB at 4 kHz. The tap channel is MAIN for apps
started from the list; for a decoder mode it is the operating band at mode start (forum19).

**TX.** `tx_audio_hook` replaces the LAN-audio fetch:
- takes 8 kHz samples from the app ring;
- interpolates by 6 (6 phases x 6 taps, `0x207f5d08`);
- outputs 36 mono samples per block into the stock DR_MOD path (audio-path.md).

The signal therefore passes through the normal FM/SSB voice chain.

### 6.6 Decoder modes, TX path and QSO mode [C unless noted]

**Mode selection.** `rt_decoder_mode_start` (0x207f2214):
- With `radio_mode == 1`, switches to USB and then DATA (stock 0x2006fbe8(2,0), 0x2006fb74).
- Opens the DECODE screen, whose title is `<NAME> DECODE` (`rt_decode_title`).
- Starts the app.

Leaving the mode (`rt_decoder_mode_stop`) stops the app. The mode button cycles RTTY -> RTTY-R ->
registered modes through hook 9 [I].

The decoders in the bundle and their declarations [C, header parse]:

| App | Mode name | radio_mode | Flags | Notes |
| --- | --- | --- | --- | --- |
| FT8.APP | FT8 | 1 | background | |
| JT4.APP | JT4 | 1 | | |
| PI4.APP | PI4 | 1 | | |
| WSPR.APP | WSPR | 1 | | models 0x3 |
| Q65.APP | Q65 | 1 | split + background | `fw_build` pinned to 0x97001710, no relocations, seg2 0x5360 |
| APRS.APP | (none) | | 64-byte header | `fw_build` pinned to 0x97001710. Started by ICAPCOLD when GPS TX Mode = APRS. |
| SYSINFO.APP | | | | ABI 1 |
| CLOCK.APP, SPEED.APP | | | | |

**TX gate** (`tx_gate_check` 0x202f7838, reason strings in ICAPCOLD):
- missed slot
- not USB-D
- PTT lock / TOT
- power off
- no SD card
- WLAN remote (here: an RS-BA1/LAN audio session)
- clock not locked
- PTT refused
- radio did not key

`svc_tx_begin` returns the ms until the period boundary. `tx_state_machine` keys at the boundary
through stock 0x2006e65c / 0x20025b34 and gives up if the first sample is more than 300 ms late.
The `txmax`, `txlimit` and `txlevel` keys come from the app's .CFG (`rt_app_cfg_load`, which also
reads `scope`, `beacon` and `main`).

Owner aborts:
- hook 6 (key) -> `tx_abort(2)`
- hook 7 (EXIT)
- PTT -> `tx_owner_abort`

**QSO mode (ICAPCOLD).**
- `cold_tap_track` counts taps on DECODE rows (patch 0x200efa08 [I]).
- @QTX0, @QTX1 and @QTXC grant one transmission (`cold_qtx_request`).
- `cold_qlog_append` writes `ICAPQSO.ADI`. A new file gets the header
  `<ADIF_VER:5>3.1.4 <PROGRAMID:4>ICAP <EOH>`.
- The per-mode SUBMODE and PSKREPORT settings are kept in `ICAPSET.BIN` (magic `ICS2`,
  `cold_modeset_load_save`).

**PSKReporter.**
- `cold_spot_write` (@SPOT) -> ICAPSPOT `spot_add`, which parses
  `<call> <grid> <tone> <mode> <snr>`, de-duplicates with FNV-1a and queues the spot.
- `spot_flush` builds IPFIX (`ipfix_build`, software string "Icom IC-9700", and
  "IC-9700/SQ6EMM").
- `cold_pskr_send` opens UDP to `report.pskreporter.info:4739`.
- My call comes from 0x2047a83f, the locator from the GPS or manual position (`cold_myloc`).

### 6.7 Release-set coupling [C]

The four ICAP files are tied to each other and to the image as follows:
- ICAPRT carries the image tag 0x8943657c.
- COLD, TX and SPOT each carry {magic, exact size, CRC-32 of the body, tag = CRC-32 of the
  ICAPRT code (0xd8e99921)}, as checked by `rt_load_blob`.
- All of them also verify the stock instruction words before patching.

A mismatched set therefore loads partly or not at all, which is the "refused by the older image"
of the release notes.

---

## 7. Call graphs of the main paths

```
CI-V frame -> 0x2000fa58 -> civ_dispatch_prehook
                 |- 0x1D -> civ_cmd_1d_trv_v2 -> (civ_cmd_1d_trv) -> trv_* -> reply FB/FA/data
                 |- 00/05/25 + RF -> civ_decode_freq_trv -> util_bcd_* -> trv_band_of_khz
                 '-> stock dispatcher 0x2000fa5c
CI-V read freq -> stock -> civ_encode_freq_trv -> trv_if_to_rf_rx -> util_u32_to_digits/bcd

Settings load 0x20053b38 -> trv_after_settings_load -> trv_cfg_load_and_migrate -> trv_cfg_load_eeprom
Settings tick 0x20053c34 -> trv_after_settings_tick -> trv_cfg_save_if_dirty, trv_apply_pending

PTT -> stock TX gate 0x200f1b18 (txdelay_gate_hook) ; delay line 0x20053550 (txdelay_line_len_hook)
     <- trv_txdelay_select (from settings 0x200eb06c) <- trv_tx_slot_record <- trv_active_entry_tx

boot: stock periodic 0x200824c0 -> icapl_poll_tick -> icapl_load_icaprt -> ICAPRT hook0_init
      hook0_init -> [rt_mmu_restore_section], rt_pt_install, rt_mmu_install_window, rt_patch_*, rt_load_blob(COLD), rt_load_blob(TX)->tx_install, cold_init
      hook1_tick -> app state machine, rt_autorun, cold_periodic -> {cold_aprs_autostart, cold_spot_flush_tick, ...}
RX audio: DMA ISR 0x200e7110 -> queue 0x204ade76 -> task 0x200f5284 -> 0x200f5328 -> hook8_audio_tap -> ring
          -> svc_audio_read -> app -> svc_decode_out -> hook10_decode_text_pump -> RTTY/DECODE screen
TX audio: app -> svc_tx_begin/tx_audio_write -> ring -> tx_audio_hook (0x200e76d0) -> DR_MOD DMA
```

---

## 8. Constants and limits

| Item | Value |
| --- | --- |
| ICAP build id (`fw_build`) | 0x97001710 [C] |
| ICAPRT tag | 0x8943657c [C] |
| COLD/TX/SPOT tag | 0xd8e99921 (CRC-32 of ICAPRT 0x207f186c..0x207f5f08) [C] |
| ICRT header version | 0x00200001 [C] |
| ICRT size | at most 0x4800 [C] |
| Exports | 18 [C] |
| Hooks | 15 [C] |
| SD auto-load delay | 3000 ms [C] |
| AUTORUN delay | about 15 s [doc] |
| App window | 0x13000 image+bss, 8 KiB stack, 0x3cf80 heap [C] |
| Files | at most 4 open [C] |
| Net connections | at most 2 [C/doc] |
| Decode queue | 8 x 84-byte lines [C] |
| Audio | ring 32,768 samples at 8 kHz; decimation 6 (48 kHz -> 8 kHz) [C] |
| TRV | RF at most 990 GHz (display to 122 GHz); IF at most 4.29 GHz and stock-valid [C] |
| TX delay | override 17..147 passes x 2 ms; gate 80..600 (0.5 ms units) [C] |
| Bootloader hold | 300 x 3.84M cycles, about 2.9 s at 400 MHz [C/I] |
| Bootloader slots | A 0x18010000, B 0x18800000; marker at 0xff0000 [C] |

---

## 9. Differences across versions

- The patch JSON targets E1.50 only: its input MD5 is fixed. Every hook site is an absolute
  E1.50 address, and ICAPRT/COLD/TX verify the stock words before patching. firmware-versions-diff.md
  maps the two key ICAP sites (0x200f5328, 0x200e76d0) through all 31 versions; porting needs
  per-build addresses [C].
- Older SQ6EMM builds (v3, v4, v6, v13) exist in `icom-custom-firmware/patches/` but were not
  diffed here. The dead "legacy" code in v14 shows the earlier single-slot TRV design. Its banner
  was `20261114v5` [C].

## 10. Cross-references (other subsystems)

- CI-V dispatcher 0x2000fa58, the frame buffer at 0x20417d92 and the reply helpers
  0x2000f3e8/0x2000f5f4/0x2000f4a0/0x2000f3c0/0x2000f3fc: the CI-V agent.
- Stock FatFs API 0x201d8b2c, 0x201d8b84, 0x201d8bdc, 0x201d8c34, 0x201d8c8c, 0x201d8634..891c and
  0x201d8a24, with error map 0x20056bcc: the SD/filesystem agent.
- Stock LAN IP stack 0x201ed4d8..0x201f7f58: the network agent.
- EEPROM API: read 0x20051ce4, write 0x20051e04, block-free check 0x20051f20 [I]. The settings load/save/tick
  0x20053b38/0x20053e04/0x20053c34 and the all-reset 0x20067f70: the settings agent.
- The TX-delay line 0x20053550 and gate 0x200f1b18, and the power path 0x200261b8: the TX/PTT agent.
- Recorder queue 0x204ade76, RTTY decoder task near 0x20055d00, RTTY decode text 0x2041965c: the
  audio and RTTY agents.
- Scope rendering 0x200d2be0 and 0x20127160..0x201271f0; the big-frequency renderer
  0x2013ed28..0x2014c308 and glyph lookup 0x2011f824: the display/UI agent.
- Menu system: item tables 0x202f6aac and 0x2030beb8, list records 0x203098b4 and 0x20309b9c,
  current page 0x2047f042, keypad 0x200495ec, text draw 0x20120460: the UI agent.

## 11. Open questions

- Where the tag 0x8943657c comes from, and what the `ISTB` marker at 0x202f73f8 means.
- What register 0xfcfe0004 bit 7 is in the bootloader's key check. Confirm that the POWER key is
  P1_5.
- The meaning of `hook_87d00_index_clamp`: values 0x3e and 0 of 0x20410738.
- ~~The exact page permissions that `rt_mmu_protect` sets~~. Answered by the verifier: all pages
  are full access, and the only effect is cacheability plus execute permission for ICAPCOLD
  (section 6.2, step 6).
- Stock 0x200824c0 (the ICAP tick host), 0x200f023c, 0x20078b6c, 0x2006fe98 and the case at
  0x2011a900 have roles inferred only from the hooks.
- Whether `0x2047f032` bit 1 is exactly "satellite mode".
- Why `25 00`/`25 01` return FA in satellite mode (forum19).
- Verifier: the stock TX Delay setting byte (`+0x49` of the band record) can now hold 6..13.
  Not checked: whether any other stock reader assumes 0..5. Candidates are the CI-V `1A 05`
  read-back of TX Delay and any table indexed by that byte other than 0x200535a4.
- What MAX TX Power 3/5/8/10/13 is in watts. These are power units, from the 1%..5% labels [I].
- 0x2015813c/0x201581a0: confirm that the mode-label length change is for decoder names.
- The ICAPCOLD network init (`cold_net_init`, which touches 0x2080b409..0x2080c133) is not
  understood.
- Not done: diffing v14 against SQ6EMM's earlier patch JSONs, and an emulator run of the ICAP
  loader with the bundle (the icap and ft8tx agents ran apps; their screenshots exist but were not
  re-examined here).

---

## Verification (skeptic pass, 23 Nov 2026)

An independent verifier re-disassembled every cited address with its own Capstone helper, using
the same E1.50 and v14 images and the v14 runtime bundle (`src/apps9700`, the same ICAPRT MD5 as
`review/apps`). Scratch: `scratch/fwstudy/13-v14-icap-verify/`, which holds `v.py` and `xr.py`
(an xref scan over b/bl/blx, literals and movw/movt pairs). No emulator runs were made.

### Key claims

| # | Claim | Verdict |
| --- | --- | --- |
| 1 | Appended block sits in a stock RAM gap | **Confirmed.** The scatter table at 0x20005310 holds {0x20408970 -> 0x20410000, 0x19c4, copy 0x200052f0}, {ZI 0x204119c4, 0x3dfd7c, zero 0x20005300} and {0x2080c000, 0x42c, zero}. No stock literal or movw/movt points into 0x2040a334..0x20410000. The one 32-bit match, at 0x202a9fb0, is inside Thumb code. The ZI region ends at 0x207f1740, below ICAPRT's 0x207f1800. |
| 2 | A/B bootloader: POWER hold about 2.9 s; structural check only | **Confirmed** in code: 768 cycles, then 300 x 0x3a9800 PMU cycles on PPR1 bit 5 low, and PIBC1 (0xfcfe7004) bit 5 set for the duration. The check is the LZSS dry walk with no CRC. The erase/program routines (0xd8 / 0x06+0x02 at 0xff0000) are right. "2.9 s" assumes the 400 MHz core clock [I]. Added detail: when the key is held but the other slot fails the check, the current slot boots unchecked. |
| 3 | CI-V 0x1D sub-commands | **Confirmed**, every row of the 4.3 table, including LE BCD for RF/IF, RF <= 990,000,000 kHz, IF <= 4,294,966 kHz plus the stock 0x20025818 check, and the dirty and 0x204105fd flag. Corrected: the prehook resumes the stock dispatcher at **0x2000fa5c**, not 0x2000fa60. |
| 4 | TRV9 block at EEPROM 0x3e000 with checksum | **Confirmed** (magic, 0x00800001, u16 sum of +0x0c..+0x7f, staging buffer 0x2040a3c0). No stock literal is in 0x3c000..0x3ffff near 0x3e000. **Corrected**: the save is not gated on "EEPROM copy differs". 0x20051f20(addr, len) checks a per-block table at 0x20410838, probably busy or pending [I]. |
| 5 | CI-V reads give 6-byte RF whenever a TRV applies | **Overstated.** Only 6 of 27 callers of 0x2001000c are redirected: transceive `00`, `03` and `25`. `1C 03` TX frequency, band edges `02`/`1E`, scope edges and spans `27 1E`/`27 15`, and the `27 00` scope frames still report IF. The write side (00/05/25, 6 bytes shortened in place, IF re-encoded as 5 bytes) is confirmed. Section 4.4 is amended. |
| 6 | TX delay to 300 ms also in the stock SET item | **Confirmed.** The descriptors at 0x202fa1cc/208/244 go from max 5 to 13, list 0x202f8534 -> 0x20306b14 (OFF..300ms), and 0x20306b14 was zero-filled in stock. `trv_txdelay_select` falls back to the stock byte `[r4+0x49]` and applies the override for indices 6..13. Table indexing is clarified in 4.2. |
| 7 | MAX TX Power 1%..5% -> caps 3,5,8,10,13 | **Confirmed** (labels 0x2040acd8, table 0x2040d048, `movlo` cap at 0x2040e96c). Note: an all-zero slot record means index 0, so a configured slot caps at level 3 by default. On a 0..255 scale, 3..13 is 1.2%..5.1% [I]. |
| 8 | ICRT header, exports 1..14 to hooks, 15..17 to vector literals | **Confirmed.** Status codes 1..10 are as listed. The checks are file size == size+0x20, size 0x58..0x4800, reflected CRC-32 (0xedb88320) of the body, and the ICRX/tag/build/18 table with every export in (0x207f1857, end). The vector-table words are 0x20005030 = data abort, 0x2000502c = prefetch abort and 0x20005024 = undefined, all `ldr pc,[pc,#0x18]` slots. |
| 9 | COLD/TX/SPOT tag = CRC-32 of ICAPRT 0x207f186c..0x207f5f08 | **Confirmed**: recomputed as 0xd8e99921. Each blob has a 16-byte header {magic, size, CRC-32 of body, tag}, and size and CRC were recomputed for all three. `rt_load_blob` checks the file size, magic, size, tag and CRC. |
| 10 | Run-time patches of Icom code after verifying stock words | **Confirmed** for every site in 6.4. The stock words in E1.50 match the expected values. `rt_patch_word(addr, old, new, apply)` is called twice: once to check, once to apply. ICAPTX patches 0x200e76d0 and 0x200543a4, then 0x20138d4c/dac with ICAPRT target 0x207f2585. **Added**: ICAPCOLD also redirects the GPS TX Mode descriptor's setting pointer to 0x209fdb64. |
| 11 | App window and heap; every pointer range-checked | **Confirmed** for `rt_app_ptr_ok` (0x207f6000..0x2080b000 with len <= 0x15000, or for ABI > 1 0x209ad080..0x209ea000 with len <= 0x3cf80) and for `svc_mem_info`. The check was seen in 8 of the services (print/set_line through `rt_app_str_ok`, f_read/f_write, audio_read, net_send, net_recv, decode_out, popup). "Every" was not exhaustively checked. |
| 12 | RTTY task fed from recorder queue; decode text pump | **Confirmed**: hook 12 returns the block count `(byte[+0xf6] - state+0x630) & 7`, hook 13 copies 0x90 bytes, and hook 10 calls stock 0x2003329c(0x2041965c, line, 2) with CR framing. Added: the hooks *replace* the stock callee and tail-call it when idle. |
| 13 | ICAPRT remaps 0x20900000 MB through 0x209fb000; apps privileged | **Conclusion confirmed, mechanism wrong in the original.** 0x207f47bc *restores* the stock section (0x20984c12) and does not map the window; 0x207f47f8 installs 0x209fb009. The order and status codes are rewritten in 6.2. The page permissions are now decoded: all full access, so there is no protection. The remap makes 0x209ae000..0x209fdfff cacheable and ICAPCOLD's two pages executable, because the stock section is XN. Apps privileged: **confirmed**, with no user-mode switch anywhere in ICAPRT. The tag can rise from [I] to [C]. |
| 14 | Dead legacy code | **Confirmed** by an independent xref scan that also covers movw/movt pairs and the four ICAP files. The legacy helpers (0x2040d150, 0x2040d2dc, 0x2040d3cc, 0x2040e4c0) are referenced only from legacy code. **Added**: 0x2040e97c `trv_txdelay_select_v1` is dead too. |
| 15 | Version string unchanged; banner only | **Confirmed**: `AVSX3913 V5.43-E00` sits at the same offset (0x2000504e) in both images. The hook at 0x2014dabc draws 0x2040fa10, and the v5 string at 0x2040d124 has no reference. Nuance: an owner can also tell v14 by the Apps and Transverter SET items and by CI-V `1D`, so "only" holds for strings. |
| 16 | ICAPTX reads the image's TRV block directly | **Confirmed**: `tx_true_rf_freq` loads literal 0x2040a34c (MAIN/SUB active bytes), reads the slot pairs at 0x2040a348+8*slot and reads the frequency at 0x2041063c+4*rx. It is the only reference from any ICAP file into the v14 appended block. ICAPCOLD also references 0x2030df14, which v14 zero-fills, as a work area [I]. |

### JSON sample (22 functions checked)

Correct: `civ_dispatch_prehook`, `trv_slot_valid`, `trv_deactivate_slot`, `freqdisp_sub_reset`,
`svc_net_send`, `svc_net_close`, `rt_net_handle`, `rt_exc_prefetch_abort`, `svc_tx_begin`
(0x202f83f9 written into svc+0x60), `trv_att_store_hook` (stock bit 2 of +0x1cb; P.AMP is bit 0),
`trv_keypad_parse`, `tx_strcpy`, `freqdisp_legacy_layout`, `trv_cfg_migrate`,
`trv_tx_power_cap`, `civ_encode_freq_trv`, `civ_decode_freq_trv`, `boot_slot_image_valid`,
`boot_lzss_dry_run` and `boot_power_key_held`.

Corrected in the JSON:
- 0x207f186c `rt_tail_memcpy` -> `rt_tail_os_delay`. It is a veneer to stock 0x202e5a90, which is
  CMSIS `osDelay` (01-boot-rtos), and `svc_sleep_ms` calls it.
- 0x207f47bc `rt_mmu_map_window` -> `rt_mmu_restore_section`.
- 0x207f47f8 `rt_mmu_protect` -> `rt_mmu_install_window`.
- 0x207f2970 `rt_pt_build` -> `rt_pt_flush` (D-cache and PL310 clean+invalidate of
  0x209fb000..0x209fb400).
- 0x207f45c8 `rt_dsb` -> `rt_dcache_clean_range` (DCCMVAC plus PL310 clean by PA).
- 0x207f4598: index 2 is TTBCR, not DACR.
- 0x20004cd4: the timeout path sends 0x30 (Spansion CLSR, clear status), not a reset [I].
- 0x20004e48 erases and then programs the marker.
- `icap_pagetable` is 1 KiB (256 entries), not 2 KiB.
- `trv_tx_slot_record` is 0x2040a390 + 4*(slot-1).
- `trv_cfg_save_if_dirty`: gate corrected, as in claim 4.
- `rt_pt_entry` given its role.

### Table layouts checked (6)

TRV9 block (4.1), ICRT header (5), ICRX export table and hook table (5), service table
`icap_svc` (6.3, every pointer), ICAPRT run-time patch table 0x207f5e80 ({site, old word,
Thumb target} x 5) and the COLD/TX/SPOT blob header (6.7) all match. The Apps-row record table
(2.2) is only partly right: record 0 has a different shape, now noted.

### Not checked

- The TX-delay timing figures (forum19).
- The audio FIR and decimation details.
- The ICAPCOLD, ICAPSPOT and app-header specifics in 6.6.
- The scope dB/div code.
- The frequency-display code.
- Section 2.1 rows other than those above.

These keep their original tags.

<!-- synthesis-notes:start -->
## Synthesis notes (15, cross-study)

Added by the synthesis pass. See README.md for the whole-firmware view.

**Incoming cross-references**
- 01-boot-rtos: v14 adds 0x5adc bytes in the gap 0x2040a334-0x2040fe10. Startup, kernel, scatter table, RTX_Conf and thread table are byte-identical.
- 04-civ: v14 private code 0x2040a340 (TRV state) and 0x2040df30 (save); the 1D hook bypasses all stock dispatch gates.
- 05-settings-eeprom-cal: the 128-byte record at EEPROM 0x3e000; TX Delay descriptor item 48 at 0x202fa1bc.
- 06-radio-core: transverter hooks 0x2040efbc, 0x2040eb3c, 0x2040e93c, 0x2030db74, 0x2040f3b0.
- 07-audio-dsp: hook slots 0x202f73d0 (SSIF1), 0x202f73d8 (0x200b8e70), 0x202f73dc/e0/e4 (SSIF5 RTTY FFT feed); trampolines 0x202f7540/7560/7580 REPLACE the stock callee.
- 09-dstar-dvdsp: no D-STAR code differs; hooks 0x20087d00 and 0x200d569c are adjacent.
- 11-storage-update: no storage code changed; the ICAPRT loader is the only addition there.
- 12-front-usb-io: hooks for touch soft keys, keyer speed and keyer memory load/save (0x2040d96c/0x2040d97c/0x2040d9a4, 0x2040eab8).
- 14-misc-protection-power: site 0x2006a0ac is inside all_reset_body. Its trampoline resets the TRV block, then chains to the stock 16-byte EEPROM write 0x20067f70.

**Open questions answered elsewhere**
- 0xfcfe0004 bit7 in the loader's key check: in the RZ/A1H map this is WDT WRCSR, and bit7 is WOVF (watchdog overflow), so the POWER-hold test is skipped after a watchdog reset (01 §5, 14 §2) [C].
- The POWER key is P1_5 (12 §5, 14 §3) [C].
- 0x2047f032 bit1 = satellite mode (06 §3) [C].
- 0x200824c0 is the redraw consumer for flag 0x204105fd bit6 (06) [I].

**Conflicts resolved**
- The SD file layer is GR-FILE, not FatFs (11).
<!-- synthesis-notes:end -->
