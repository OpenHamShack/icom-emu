# IC-9700 main firmware: radio control core (frequency, band, mode, VFO, memories, tuning)

Study 06 of the firmware series. Image: E1.50 main (`AVSX3913 V5.43-E00`, loaded at 0x20005000, ARM),
compared with SQ6EMM's v14 build and with the 31 official releases. Addresses are E1.50 unless marked.
Tags: **[C]** confirmed by reading the code (and, where stated, the emulator), **[I]** inferred from
callers, data or naming, **[U]** unknown. No Icom bytes are reproduced here; the private machine-readable
list is `private/ic9700/re/06-radio-core.json`.

## 1. Overview

The radio core is a set of RAM structures plus a few hundred small functions around them. The
structures, not the functions, are the design:

- **Two receivers.** Index `rx` 0 = MAIN, 1 = SUB everywhere. Nearly every array in this area is `[2]`
  and indexed by `rx` [C].
- **Selected band** is bit 3 of `0x2047f032` (0 MAIN, 1 SUB). CI-V commands and the dial act on it
  (`07 D2` reads exactly this bit) [C].
- **Transmit is on MAIN, except in satellite mode, where it is on SUB.** Satellite mode is bit 1 of
  `0x2047f032` (`16 5A` reads it) and that same bit is used directly as the TX receiver index by the
  TX request and TX-inhibit code (`0x2006e65c`, `0x20025b34`), and as the index into the TX band-slot
  array for the RF-power read (`14 0A`) [C]. Split (`0x20025a50`) and duplex (`0x2002601c`) are forced off
  on SUB and in satellite mode [C] (split is also forced off when 0x2047f031 bit 4 is set [C]), which is why they only ever apply to MAIN. This matches the manual ("you can transmit on only the Main band"; in satellite mode the MAIN
  dial sets the downlink and SUB the uplink).
- **MAIN and SUB must be on different bands** (2 m, 70 cm, 23 cm). `0x200ec19c` refuses a frequency that
  would put both receivers on the same band [C], with conditions (verified): on SUB the refusal is
  unconditional; on MAIN it applies only while Dualwatch (bit 2 of 0x2047f032) is on; it is skipped when
  the other receiver is in DV special mode 2, and in satellite mode when the other receiver's channel is
  blank; and it also refuses when `band_change_blocked` 0x200eb834 says so [C].
- **Band struct per receiver** (`0x20482a55 + 73*rx`): one flags byte, then two 36-byte **VFO entries**
  (primary at +1, secondary at +37) [C]. All per-VFO state (frequency, mode, filter, data, tone,
  DTCS, duplex, offset, DV code squelch) is in the 36-byte entry, so a VFO entry is also the unit of
  memory channels, band-stacking registers and band-change saves [C].
- **Working copy.** Edits go to the 36-byte copy at `0x2047a3f8` (`vfo_load_working` 0x200e9fc4 copies
  the edited entry out), then `vfo_commit` (0x200ead60) stores it back, recomputes derived state and
  raises two dirty flags [C].
- **Derived state** (`vfo_recompute` 0x200e9694) is a set of per-receiver arrays at 0x20410603-0x20410649:
  band slots of VFO A/B, the TX frequency including duplex offset, the TX band slot, the front-end band
  slot and the "operating frequency" (RX, or TX while transmitting / monitoring the input) [C].
- **Hardware staging.** The main loop calls `hwif_params_update` (0x200b8914) every pass. It copies the
  derived state into 60-byte per-receiver blocks inside the large shared structure at `0x204799dc`
  (which other notes call the "version table"; the versions are only its first 0x40 bytes), and, when the
  dirty byte `0x20479a17` (= 0x204799dc+0x3b) is set, rebuilds the TX and DSP blocks [C]. The driver side
  (0x200fc000-0x20105000) turns those blocks into FPGA register images and the SCIF3 unit's register
  block (see §8) [C for the staging, I for the driver mapping].

Nothing in the main image computes a synthesiser word or NCO increment from the frequency: the RX
block carries the frequency in Hz (`hwif_rx[rx]+4`) and the FPGA register set carries frequency in Hz
too (scope unit word +0x4, see `hw/ic9700_fpga.c`). PLL/LO arithmetic therefore lives in the FPGA or the
sub CPU, not in main [I: absence of NCO/PLL constants and arithmetic in main, §8].

## 2. Main paths (call graphs)

### 2.1 Set frequency (CI-V `05`, also `00` and `25`)

```
civ 05 set (0x20012514) -> civ_set_freq_common 0x200121a8 (rx, bcd, ...)
  bcd -> binary 0x200116f8 (refuses invalid)                             [C]
  band_conflict_other_rx 0x200ec19c   (MAIN/SUB on same band -> refuse)  [C]
  freq_apply_duplex_for_tx 0x200ec0e4 (during TX / XFC: +- offset)       [C]
      (sign verified: DUP+ subtracts the offset, so a frequency given while
       transmitting/XFC is the TX frequency and is turned back into the VFO
       frequency; skipped for DD, split, blank channel)                  [C]
  dv_special_mode(rx)==2 -> refuse (0x2021b68c)                          [C]
  scan cancel / alt-profile hooks (0x2000b474, 0x200e9fc4, 0x20216ef8)   [I]
  freq_to_band 0x200e92c4 ; if band changes:
      close popups 0x200d9680/9728/9764/96a8 + 0x200ccb18                [C: calls] [I: UI]
      band_change 0x200eb418 -> band_change_core 0x200eb358
          -> band_state_save 0x200e9958, band_load_full 0x200e9d60,
             band_index_set 0x200e98e0                                   [I]
  vfo_work.freq = f ; vfo_commit(rx,1,src,0) 0x200ead60                  [C]
      vfo_commit_core 0x200ea7a8 -> vfo_store_working 0x200e9b4c         [C]
      vfo_recompute_and_flag 0x200e98a0
          vfo_recompute 0x200e9694 (derived arrays, operating freq)      [C]
          0x204105fd |= 0x40 (redraw)  ;  0x20479a17 = 1 (hw dirty)      [C]
      vfo_change_source_mark 0x200eac74                                  [C]
  scan_cancel 0x200ce9bc, 0x200f232c, 0x2021ad74 (alt profile)           [I]
main loop 0x200b8c74 -> hwif_params_update 0x200b8914                    [C]
  hwif_rx_params(0/1) 0x200b8344 -> 0x20479e9c+60*rx                     [C]
  if dirty: hwif_tx_params 0x200b7eb8, hwif_dsp_params 0x200b8530        [C]
driver side: fpga_rx_dsp_regs_build 0x200fd680 -> fpga_queue_write 0x200fc574 -> DMA
             SCIF3 unit block 0x201042ec ; DV DSP shadow (study 09)      [I]
```

### 2.2 Main dial

```
0x2003afe4 (poll step) -> dial_poll 0x200386fc               live 0x2047a054 vs snapshot 0x2047a034  [C]
  event: 0x20410139 = |delta| (cap 255), 0x2041013b = accel byte, 0x2041013e bit7 = direction        [C]
dial_handler_main(_vfo) 0x20038d6c / 0x20038ec0
  dial_row_select 0x20038d00 -> row 0..13 of 0x202ea9af (1 Hz,10 Hz,TS 100 Hz..100 kHz, 1 MHz)      [C]
  dial_tune_apply 0x20038ba8
     dial_tx_guard 0x20038840 ; dial_tune_freq 0x20038998 (snap, add, wrap via freq_wrap_to_segment)[C]
     vfo_commit 0x200ead60                                                                           [C]
```

The panel's MAIN DIAL gives 12 counts per detent (front-panel.md). The step value comes from
`dial_step_table` (0x202ea9e8, 24 `{step, modulus}` pairs: 1, 2, 5, 10, 20, 50, 100, 200, 500 Hz,
1, 2, 2.5, 5, 6.25, 10, 12.5, 20, 25, 40, 50, 100, 200 kHz, 1, 2 MHz) [C]. Each row of `dial_rows`
names a base step and two faster steps; the two faster columns match the "MAIN DIAL Auto TS"
Low/High setting (`1A 05 0061`) [I]. Indices ≥ 22 (1 and 2 MHz) keep the digits below 1 MHz and skip
whole MHz that fall outside every TX segment [C].

### 2.3 Mode (CI-V `06`, `01`, `26`)

`civ_set_mode_common` 0x20012540 → mode/filter written to `vfo_work+4` (high nibble mode, low nibble
filter 0-2), data mode to bit 0 of +5 → `vfo_commit_mode` 0x200eae88 / `vfo_commit` [C for the fields,
I for the call order]. Gate 23 observed the consequence on hardware: USB→FM changes FPGA reg
0x04000738 bit 0 and one port-10 serial word; FM→FM-D changes nothing in hardware [C, emulator,
bring-up gate 23].

### 2.4 VFO / memory / call

```
07 00/01 -> 0x20012968(rx, A/B) -> scan_cancel, vfo_load_working, (memory_mode_exit 0x200ec320,
            vm_set_memory_mode(rx,0) 0x20086f24) -> vm_select_vfo 0x20087048(rx,0,A/B)          [C calls]
08 xxxx  -> 0x20012d80 -> vm_set_memory_mode 0x20086f24, memch_select 0x2008662c,
            vm_select_call 0x200871a8 (0106/0107), scan-edge channels (0100-0105)               [I]
memch_select: 0x204105f7[rx]=ch; if the channel's bit in 0x204103fc[band] is SET ->
            bandplan_build_channel_default 0x20085094 (so a set bit = blank channel);
            else read 37+16 bytes from storage offset memch_offset(band,ch) via 0x20051ce4
            (EEPROM/flash reader, study 05/11), secondary VFO := primary VFO                     [C]
            (verifier: the original text had the bitmap sense inverted)
```

### 2.5 Satellite, dualwatch, exchange

- `16 5A` → 0x20014800: refuses while transmitting, or when `dv_special_mode(selected)==2` and the request
  is ON; closes popups and calls `satellite_mode_set(on,0)` 0x200cd2d4 [C].
- `satellite_mode_set` leaves memory mode on both receivers (0x200ec320), saves band states
  (0x200e9958), writes satellite bit 1 of 0x2047f032, keeps separate per-(sat,band) slots in
  0x20482002 (the slot address is `0x20482002 + sat*450 + band*150`, so satellite mode has its own
  frequencies per band) and separate tuning-step indices (0x2047f1bc instead of 0x2047f1a7) [C for the
  slot formula and TS arrays, I for the sequence].
- Dualwatch (`16 59`) is bit 2 of 0x2047f032 [C].
- `07 B0` exchange → `main_sub_exchange` 0x200eb90c (swaps receiver data, front-end flags via
  `frontend_flags_swap` 0x200acbe4) [C for 0x200acbe4, I for the rest].

### 2.6 TX permission

```
tx_request 0x2006e65c(on, source): txrx = sat bit (MAIN normally, SUB in satellite)
   refuse: 0x204105fb bit3 set (check skipped when dv_special_mode(txrx)==2),
           settings byte 0x204811f8, 0x20410879==2, 0x204106aa!=0,
           DV checks 0x2021bae0/0x2021bd3c; else 0x204105fa bit5 = on                        [C]
   (turning TX off, on==0, skips every check)                                               [C]
tx_inhibited 0x20025b34 -> 1 = refuse:
   dv_special_mode(txrx)==2              -> 0 (never inhibited here)                          [C]
   channel_blank(txrx)                   -> 1                                                 [C]
   0x204105fb & 0x48                     -> 1                                                 [C]
   f = tx_freq(txrx) 0x200e956c
   tx_out_of_band[txrx] (0x20410603, duplex TX freq outside TX segments)  \
   or freq_tx_restricted(f) 0x20025994 && tx_mode_permitted(f) 0x20025a94   > 1 unless 0x2041061b==1 [C]
   (tx_mode_permitted returns 1 = "restriction stands", 0 = exempt; see below)
```

- `freq_tx_restricted` reduces to `freq_outside_tx_limit` 0x20025930, because the dTX branch calls a
  stub that returns 0 (0x2002598c) [C]. It tests the frequency against the **default edge list**
  0x2047156c, or against the **user edges** 0x2047f1ff when SET > Function > Band Edge Beep is
  "ON (User) & TX Limit" (settings byte 0x204811ef = 3, `1A 05 0030` = 03) [C].
- `tx_mode_permitted` 0x20025a94 is the IC-7300's 60 m rule: when the band plan is 1 (the US plan;
  `region_class_is_1` 0x20084cec actually tests the plan byte 0x204103ee) and the TX VFO's internal mode is
  1 (USB), a frequency on the channel list 0x20308d34 (5.3305/5.3465/5.3665/5.3715/5.4035 MHz) returns 0,
  which *exempts* it from the TX-limit refusal; everything else returns 1 (restriction stands). The name is
  therefore inverted in meaning. On a 9700 no listed frequency is reachable, so it always returns 1 [C: code
  and table; the exemption is dead in practice]. (Verifier: the original text said it "allows TX only on
  the channel list" and gated on "region class 1"; both corrected.)
- The duplex TX frequency is checked against the **TX segment list** 0x20471508 by `vfo_recompute`
  (flag 0x20410603) [C].
- Which lists are built depends on two bits of the region byte 0x204103ef: with bit 5 clear the TX
  segment list is the fixed superset 144-148 / 430-450 / 1240-1300 MHz (0x203086a8), and with bit 7 clear
  the default edge list is that same superset (0x203086c4); with the bits set both come from the plan
  (§4) [C: code]. Which values a shipped radio carries is not known from main alone [U].
- `0x2041061b == 1` bypasses the band checks; what sets it is not established (its 59 references are
  spread over power sequencing, CI-V and UI) [U].

## 3. Structures

### 3.1 VFO entry (36 bytes) — `vfo_t`

The same layout is used in the band structs, the working copy 0x2047a3f8, memory channels, band-stacking
registers and the defaults template. Offsets are from the start of the entry.

| Off | Size | Field | Evidence |
|---|---|---|---|
| +0 | u32 | frequency, Hz (unaligned in band structs) | `03`/`05`/`25` paths, dial [C] |
| +4 | u8 | bits 7-4 internal mode (table below); bits 3-0 filter 0-2 (FIL1-3) | `04` read: CI-V mode = 0x202e8e40[mode], filter+1 [C] |
| +5 | u8 | bit 0 data mode; bits 3-1 tone mode (0 off, 1 TONE, 2 TSQL, 3 DTCS, higher = the cross modes of `16 5D`); bits 5-4 DV squelch (0 off, 1 DSQL, 2 CSQL); bits 7-6 duplex (0 simplex, 1 DUP-, 2 DUP+; with DD: 3 = RPS) | `1A 06`, `16 42/43/4B`, `16 5B`, `0F` reads [C]; cross-mode values [I] |
| +6 | u8 | bit 1 → high nibble, bit 0 → low nibble of the `1B 02` polarity byte [C]; by Icom's usual 1B 02 convention (high = TX, low = RX) bit 1 is TX and bit 0 RX polarity [I] (verifier: the original said bit 0 TX / bit 1 RX) | `1B 02` read 0x2001b8d4 → 0x20019e0c [C] |
| +7 | u8 | repeater tone index (CTCSS table) | `1B 00` read [C] |
| +8 | u8 | TSQL tone index | `1B 01` read [C] |
| +9 | u8 | DTCS code index | `1B 02` read [C] |
| +10 | u32 | duplex offset, Hz | `0C` read via 0x200e9620, `0D` set [C] |
| +14 | u8 | DV CSQL code (0-99) | `1B 07` read [C] |
| +15..+35 | 21 B | not decoded; +28 read by D-STAR code 0x2021b50c | [U] |

Internal mode index → CI-V mode (0x202e8e40) [C]: 0 LSB(00), 1 USB(01), 2 CW(03), 3 CW-R(07), 4 RTTY(04),
5 RTTY-R(08), 6 AM(02), 7 FM(05), 8 DV(17), 9 DD(22).

`mode_groups` 0x202e9d16 (2 bytes per mode) [C]: byte 0 = mode group (0 SSB, 1 CW, 2 RTTY, 3 AM, 4 FM,
5 DV, 6 DD), byte 1 = filter group (0 SSB, 2 CW, 3 RTTY, 4 AM, 5 FM, 6 DV, 7 DD; SSB with data = 1).
`mode_props` 0x202e9cf8 (3 bytes per mode): byte 2 bit 1 = data mode allowed (SSB, AM, FM), bit 0 set for
SSB/AM/FM/DV [C data; I meaning of bit 0 and bytes 0-1].

The defaults template 0x20308753 is a whole 73-byte band struct: flags 0, both VFOs with repeater and
TSQL tone index 8 (88.5 Hz) and DTCS index 0 (023); frequency, mode and offset are overwritten from the
band plan (§4) [C].

### 3.2 Band struct (73 bytes) — `rx_band_struct[2]` at 0x20482a55

| Off | Field | Evidence |
|---|---|---|
| +0 bit 0 | channel blank (memory channel with no data): CI-V `03`/`0C` answer a lone FF, TX is inhibited, TS reads 0 | [C] behaviour; [I] name |
| +0 bit 1 | split | `split_active` 0x20025a50 [C] |
| +1 | primary VFO entry (the receiving VFO) | `vfo_recompute`, `tx_freq` [C] |
| +37 | secondary VFO entry (TX VFO in split) | `tx_freq` [C] |

The 3-byte per-receiver array that follows at 0x20482ae7 + 3*rx [C]:

| Off | Field |
|---|---|
| +0 bits 1-0 | tuning-step mode: 0 = TS off (1/10 Hz, by flag 0x2047f031 bit 1/0), 1 = TS on (`10` read) |
| +1 bit 0 | memory mode (`vm_set_memory_mode` 0x20086f24) |
| +1 bit 1 | call-channel mode [I] |
| +1 bit 2 | VFO B selected [I: `07 00/01` path stores the A/B argument there] |
| +2 | memory channel number [I] |

A second 73-byte struct per receiver at 0x20482aed + 73*rx is saved together with the band struct by
`band_state_save` [C]; it is the VFO-mode copy kept while memory mode is active [I].

### 3.3 Selection and derived arrays (all `[2]`, index rx)

| Address | Meaning | Tag |
|---|---|---|
| 0x2047f032 | bit 1 satellite, bit 2 dualwatch (SUB on), bit 3 selected band | C |
| 0x204105ff / 0x20410601 | default / edited VFO entry index (0 = +1, 1 = +37); `vfo_index_commit` copies the first into the second | C (I for meaning) |
| 0x20410603 | duplex TX frequency outside TX segments | C |
| 0x20410609 | 1 MHz dial row selected | C |
| 0x20410618 | change-source marks (bit0/bit1/bit2) | C |
| 0x2041061c / 1e / 20 | AF, RF gain, squelch (0-255) | C |
| 0x20410627 / 29 | band slot of primary / secondary VFO | C |
| 0x2041062b | front-end slot, TX slot while transmitting or in satellite | C |
| 0x2041062d | band slot of the TX frequency | C |
| 0x2041062f | front-end slot (RX, or TX slot in XFC/TX) | C |
| 0x20410634 | u32 duplex TX frequency | C |
| 0x2041063c | u32 operating frequency (`operating_freq` 0x200e95d0) | C |
| 0x20410644 | band index 0 = 2 m, 1 = 70 cm, 2 = 23 cm | C |
| 0x20410647 | AGC (0 FAST, 1 MID, 2 SLOW; CI-V `16 12` adds 1) | C |
| 0x20410649 | bit 0 P.AMP, bit 1 EXT P.AMP, bit 2 ATT 10 dB | C |
| 0x204105fa | bit 5 TX request, bit 6 XFC (monitor TX frequency), bit 7 transmitting | C |
| 0x204105fd | bit 6 redraw request | C |
| 0x2047f2f8 | DV special mode per receiver (values 0/1/2; 2 blocks satellite ON, ATT, TX checks) — D-STAR side | I |
| 0x20482a53 | alternate profile (separate NR/NR-level store at 0x20480d1f/0x20480d21, band state not saved, duplex not reported) | I |

"Band slot" (0x2030eb44) and "band index" are both 0-2 here; the slot table exists so that a fourth
range (below 144 MHz, RX only from 108 MHz) can map to an RX-only slot [I].

### 3.4 Per-band settings referenced by the core (settings blocks B and C)

| Address | Meaning | Tag |
|---|---|---|
| 0x2047f033 + 4*band | NB on/off | C (`16 22` read) |
| 0x2047f120 + 15*band + 3*grp + fil | IF filter width per band, filter group (SSB, SSB-D, CW, RTTY, AM) and FIL1-3 | C (`1A 03` read) |
| 0x2047f1a7 + 7*band + grp | tuning-step index (0 = 100 Hz .. 10 = 100 kHz); satellite: 0x2047f1bc | C |
| 0x2047f1fc + slot | front-end flags stored per band | C |
| 0x2047f1ff | 30 user band edges {u32 lo, u32 hi} | C |
| 0x204816ab + band | RF power (0-255) | C (`14 0A` read) |
| 0x204816ae + band | power-limit enable / 0x204816b1 + band limit value | C |
| 0x204816bf + band | NB level | C (`14 12` read) |
| 0x204816c8 + band | NR level | C |
| 0x204816cb + band | notch mode (0 off, 1 auto, 2 manual) | C (`16 41`/`16 48`) |
| 0x204816ce + band | manual notch position | C |
| 0x204816d1 + 4*band + i | manual notch width per mode class (index via 0x202eff79) | C |
| 0x204811ef | Band Edge Beep setting (3 = User & TX limit) | C |

### 3.5 Hardware RX block (`hwif_rx[rx]` = 0x20479e9c + 60*rx), filled by 0x200b8344 [C]

| Off | Content |
|---|---|
| +0 | channel blank |
| +4 | u32 operating frequency (0x2041063c) |
| +8 | mode after `mode_cw_side_remap` 0x20025658 (CW and CW-R swapped when CW Normal Side 0x20481212 = LSB), +9 filter, +10 data (only if the mode allows data); +8/+9 come from the entry chosen by 0x204105ff, not 0x20410601 |
| +11 | front-end slot (0x2041062b), +12 band index |
| +13 | mode group, +14 RIT on, +15 dTX (stub 0), +16 s16 RIT offset |
| +20 | XFC active, +21 DV special mode == 2 |
| +33/+34 | settings 0x204811fe/0x204811ff |
| +35 | a receiver-select result of 0x2003141c when 0x20419644 bit 0 |
| +36 | 0x2047f0dd, +37 0x20481692 |
| +55/+56 | bit 7 / bits 6-3 of settings 0x2047f0bb + 2*rx |

The shared structure at 0x204799dc holds much more (offsets 0x3c-0x70 global, 0x44e-0x5de per-unit
status written back by the drivers). Its +0x3b byte is the hardware-dirty flag set by about 130 writers [C].

## 4. Band plans and region (0x20084450-0x200851d4, tables 0x203086a8-0x20308d34)

**Selection** [C]: the destination word (4 bytes at 0x204103ef, read from EEPROM 0x3fc81 at power-on by
0x200844b4/0x200844c4 and kept also in 0x204799dc) is decoded by `region_to_bandplan` 0x20084530:
bits 1,2,3,4 of its low byte form a 4-bit index (bit 1 most significant) into the 16-entry map at
0x20308728, which sends index 0 to plan 0, 1 to plan 1, 2 and 3 to plan 2, 4..9 to plans 3..8 and
10..15 to plan 0. `bandplan_init` 0x200847d8 stores the plan in
0x204103ee and builds the run-time lists:

| List | Built by | Source | Used for |
|---|---|---|---|
| TX segments 0x20471508 | 0x20084620 | plan list via 0x203086e0, or the fixed superset 0x203086a8 when region bit 5 is clear | dial wrap, CI-V `02`, duplex TX check, `1E 01` |
| default edges 0x2047156c | 0x200846c4 | plan list via 0x20308704, or the superset 0x203086c4 when region bit 7 is clear | band-edge beep, TX limit |
| per-band first/last segment 0x204103f3 | 0x20084774 | from TX segments | dial wrap |
| user edges 0x2047f1ff (30 entries) | user | reset to default edges when invalid | beep, optional TX limit |

**Plan table** 0x203087ac: 9 plans × 3 bands × 4 slots of `{u32 Hz, u8 mode byte, 3 pad}`; slots are
RX low, TX low, TX high, default frequency; the mode byte 0x70 (FM) is stored nibble-swapped into
VFO +4 [C]. Values (MHz):

| Plan | 2 m TX | default | 70 cm TX | default | 23 cm TX | default | default offsets 2 m / 70 cm / 23 cm (0x20308b0c) | Likely destination |
|---|---|---|---|---|---|---|---|---|
| 0 | 144-146 | 145.00 | 430-440 | 433.00 | 1260-1300 | 1295.0 | 0 / 5 / 20 MHz | Japan [I: JA band edges and JA repeater shifts] |
| 1 | 144-148 | 146.52 | 430-450 | 446.00 | 1240-1300 | 1294.5 | 0.6 / 5 / 12 MHz | USA [I] |
| 2 | 144-146 | 145.00 | 430-440 | 435.00 | 1240-1300 | 1297.5 | 0.6 / 7.6 / 28 MHz | Europe [I] |
| 3 | 144-146 | 145.00 | 430-438 | 435.00 | 1240-1298 | 1297.5 | 0.6 / 7.6 / 28 MHz | segmented TX list (430-434, 435-438; 1240-1245, 1270-1298) [C data] |
| 4 | 144-146 | 145.50 | 430-440 | 433.50 | 1240-1300 | 1297.5 | 0.6 / 7.6 / 28 MHz | [U] |
| 5 | 144-146 | 145.00 | 430-432 | 430.00 | 1260-1265 | 1262.1 | 0 / 0 / 0 | [U]; also uses a different call-channel template (0x20308da4) |
| 6 | 144-146 | 145.00 | 430-440 | 433.00 | 1260-1300 | 1295.0 | 0.6 / 5 / 20 MHz | [U] |
| 7 | 144-148 | 146.52 | 430-450 | 446.00 | 1240-1300 | 1294.5 | 0.6 / 5 / 12 MHz | [U] (a second US-like plan) |
| 8 | 144-147 | 146.52 | 430-440 | 433.00 | 1260-1270 | 1262.1 | 0.6 / 5 / 0 | [U] |

RX low is 108 MHz on 2 m, 420 on 70 cm and 1240 on 23 cm in every plan [C]. SQ6EMM's
`FREQUENCY_RANGES.md` calls plan 0 "EUR"; the defaults and offsets point to Japan instead [I].

Other plan data: 0x20308b78 (u32 per plan: 100 kHz for plan 0, 500 kHz else, 0 for plan 5;
`bandplan_default_offset_by_slot(0)`) [C data, U meaning]; 0x20308bc0/0x20308bcc band low/high bounds
(144/430/1240, 148/450/1300) [C]; 0x20308b9c per-plan pointer to a pair of default VFO entries (all plans
0x20308d4c except plan 5 0x20308da4) used for call channels [I]; 0x20308d34 is the IC-7300 60 m channel
list, still consulted by the dead class-1 rule (§2.6) [C].

**Band slots** 0x2030eb44: `{144 MHz, band 0}`, `{430 MHz, 1}`, `{1240 MHz, 2}`; `freq_to_bandslot`
returns 0 below 430 MHz, 1 below 1240 MHz, else 2, so any RX frequency maps onto one of the three
modules [C].

## 5. Tuning steps, tones, scan constants

- **TS (CI-V `10`)**: per band and mode group, index 0-10 = 100, 500 Hz, 1, 5, 6.25, 10, 12.5, 20, 25, 50,
  100 kHz (CI-V 01-11); TS mode 0 = OFF gives 10 Hz, or 1 Hz when the fine flag (0x2047f031 bit 1, bit 0 in
  satellite) is set [C]. Satellite mode has its own TS array (`0x2047f1bc`) — the fix for "satellite
  tracking step differs MAIN/SUB" (J1.32) is in this area [I].
- **Dial rows** 0x202ea9af (14 × 4 bytes): 1 Hz, 10 Hz, then the 11 TS values, then 1 MHz. Byte 0 values
  (1,1,2,2,2,4,5,6,7,12,15,30,60,60) are an unknown per-row parameter, probably the auto-TS speed threshold [U].
- **CTCSS** 0x2030eb5c (and a copy at 0x202ea0b4): 50 tones, 67.0-254.1 Hz in 0.1 Hz [C]. Index 8 =
  88.5 Hz is the default [C].
- **DTCS**: the code index (VFO +9) and two polarity bits; the code table itself was not located [U].
- **ΔF scan spans** 0x2030bb44: ±5, 10, 20, 50, 100, 500 kHz, 1 MHz (CI-V `0E A1-A7`) [C data, I use].
- **Scan state**: 0x204106d3 (scan active), 0x20410625, 0x204106d9, 0x2047a110 (scan work area),
  0x20483134 (scan settings) — referenced throughout 0x200ce000-0x200d1700 [I]. `scan_cancel`
  0x200ce9bc has 45 callers: every state-changing command stops the scan first [C calls].

## 6. Memories, call channels and band stacking

- **Channel record**: 53 bytes in storage = band-struct byte 0 + one VFO entry (37) + name (16). The RAM
  copy is 89 bytes (`0x2047a05c + 89*rx`): band struct (73) + name (16); on load the primary VFO is copied
  into the secondary [C].
- **Storage offset** `memch_offset(band, ch)` = (ch-1)*53 + {0, 0x1627, 0x2c4e}[band] (+37 for the name):
  107 records per band = 99 memories + 6 program-scan edges (1A-3B) + 2 call channels [C formula; I
  for the 107 split]. Read with 0x20051ce4 (storage driver, study 05/11).
- **Blank bitmap** per band via pointer 0x204103fc[band] (bit = ch-1): `memch_select` builds a default channel when the bit is *set*, so a set bit means blank/unwritten [C] (verifier: originally called the "written" bitmap, sense inverted).
- `memch_is_split_record` 0x20086514 is a stub returning 0: the 7300-style "split memory" never applies [C].
- **Band stacking registers** 0x2047e745 (first bytes of EEPROM-shadow block A): `[band 3][reg 3]` of 36-byte
  VFO entries; `bsr_band_of_freq` returns 3 for frequencies outside the three bands [C].
- **Per-band last state** (what the band key restores): 0x20482002 + sat*450 + band*150 (block D) [C].

## 7. Front end and levels

| Feature | State | CI-V | Tag |
|---|---|---|---|
| Preamp / ext. preamp / ATT | 0x20410649 bits 0/1/2, persisted per band slot at 0x2047f1fc | `16 02`, `11` | C |
| AF / RF / SQL | 0x2041061c / 1e / 20 | `14 01/02/03` | C |
| AGC | 0x20410647 | `16 12` | C |
| NB on / level | 0x2047f033+4*band / 0x204816bf+band | `16 22`, `14 12` | C |
| NR on / level | 0x2006e9d0 / 0x20025fb0 (alt profile store when 0x20482a53) | `16 40`, `14 06` | C |
| Notch | 0x204816cb (mode), 0x204816ce (pos), 0x204816d1 (width) | `16 41/48`, `14 0D`, `16 57` | C |
| IF filter | VFO +4 low nibble; widths 0x2047f120 | `1A 03` | C |
| RF power | 0x204816ab+band, optional per-band limit | `14 0A` | C |
| Tone / TSQL / DTCS / DSQL | VFO +5..+9, +14 | `16 42/43/4B/5D`, `1B xx`, `16 5B` | C |
| Squelch status | 0x20054980(rx) OR 0x20410605[rx] | `15 01` | C |

## 8. From state to hardware

1. Any change: `vfo_commit` / setters set 0x204105fd bit 6 (redraw) and 0x20479a17 (hw dirty) [C].
2. Main loop `radio_main_loop` 0x200b8c74 → `hwif_params_update` 0x200b8914: `hwif_global_params`
   0x200b7b54, `hwif_rx_params` for both receivers every pass; when dirty, `hwif_tx_params` 0x200b7eb8
   and `hwif_dsp_params` 0x200b8530 for both [C].
3. Driver side (study 08 owns the transports): `fpga_rx_dsp_regs_build` 0x200fd680 reads the hwif blocks
   (0x204799dc + 0x582 + 78*unit and 0x204b7b80 + 20*unit) and composes bit fields of a per-unit
   register image at 0x204b6a9c + 256*unit, then `fpga_queue_write` 0x200fc574 queues `{addr, value}`
   jobs (74 entries at 0x204b72c0) that DMA ch10 shifts out on port 10 [C for the queue, I for which
   field is which]. The SCIF3 unit (Icom's "sub CPU") gets a 0x13-byte register block whose byte 5 bit 0
   is TX (bring-up gate 23); the rest of that block's layout is not decoded [U].
4. The frequency in Hz is what leaves main (hwif block, FPGA scope word); no division by a reference
   clock, NCO width constant (2^32/fs) or PLL N/R arithmetic exists in main's radio code. The literals
   145 000 000 and 433 000 000 in `hwif_band_defaults` 0x200b79c4 are fallbacks [I].

The DV DSP gets its operating bits through its own shadow (study 09) and is shut off when neither band
is in DV (bring-up gate 25) [C, from that gate].

## 9. v14 (SQ6EMM) differences in this area

v14 leaves every table of this study unchanged (band plans, segment lists, dial steps, CTCSS) [C: byte
compare]. It changes 3-12 bytes at these sites, each a branch into appended code (0x2040a334+) or into
code placed in former data space (0x2030a094, 0x2030db74...) [C: byte diff + disassembly]:

| E1.50 site | In function | Was | v14 | Purpose |
|---|---|---|---|---|
| 0x200100b0/d8, 0x20010100/28 | CI-V transceive `00` sender | `bl 0x2001000c` (BCD freq) | `bl 0x2040efbc` | encode the transverter-mapped frequency (6 BCD bytes) [C] |
| 0x2001a240 | `03` read | `b 0x2001000c` | `b 0x2040efbc` | same [C] |
| 0x2001d67c | `25` read | `b 0x2001000c` | `b 0x2040efd0` | same, receiver 0 [C] |
| 0x20025bd4 | `tx_inhibited` return | `mov r0,r4` | `b 0x2040eb3c` | inhibit TX when the TX frequency maps to a transverter entry whose inhibit byte (+2) is set [C] |
| 0x200261b8 | `rf_power_get` return | `mov r0,r4` | `b 0x2040e93c` | transverter power override [I] |
| 0x200acadc, 0x200acee0 | front-end flags load | `strb` to 0x20410649 | `bl 0x2030db74` | P.AMP/ATT forced for transverter [I] |
| 0x200acbbc, 0x200acd1c | front-end flag store | `strb [r0,#0x1cb]` | `bl 0x2030dba4/dbac` | same [I] |
| 0x200eb06c..74 | `band_get_with_dv` | load | `b 0x2030a094`, `b 0x2040ea14` | band lookup through the TRV table [I] |
| 0x200eb90c | `main_sub_exchange` entry | `push` | `b 0x2040f3b0` | exchange with TRV state [I] |
| 0x200d2be0, 0x200d2c18 | frequency display | | `bl 0x2040fdac/fde8` | displayed TRV frequency [I] |
| 0x200b8e70, 0x200b8f5c | main loop | `bl 0x20031610`, `bl 0x20053c34` | `bl 0x202f750c`, `bl 0x2040d97c` | ICAP and TRV per-pass hooks [I] |
| 0x20081464, 0x200824c0 | indicator redraw | | `b 0x2040e210`, `b 0x202f7400` | TRV indicator / ICAP hook [I] |
| 0x20087d00, 0x200d569c | 0x20087xxx settings, 0x200d5xxx | | `b 0x2040e030`, `b 0x2040dbc4` | [U] |

The core state (band structs, VFO entries) is not extended: the transverter is a mapping applied at the
edges (CI-V encode, display, TX inhibit, power, front end), so the radio still runs on 2 m/70 cm/23 cm
internally [I]. SQ6EMM's review notes that transverter control over CI-V is not implemented, which
matches: only the encoders are hooked, not the `05` decoder [C for the hooks list].

## 10. Across official versions

- **Band plan table**: 8 plans in J1.02-1.10; plan 8 appears in 1.11 (144-147 / 430-450 / 1240-1300) and is
  changed in 1.13 to 430-440 / 1260-1270; identical from 1.13 to 1.50 in E and J [C: table located in all
  31 decoded images]. J builds carry a different TX segment list layout (the E plan-0 list is not found in
  J images; J has a list starting 144-146, 146.02-148, 430-435, 435.02-440...) [C data, U use].
- **J1.02→1.03**: CI-V `0F` and `0F 10-13` changed with the release note "auto repeater on SUB" [C diff,
  I tie] (fwdiff study).
- **J1.31→1.32**: CI-V `00`/`05` handlers changed; note "satellite tracking step differs MAIN/SUB" [C diff,
  I tie]. The separate satellite TS array (0x2047f1bc) is the related state [I].
- **J1.42→1.43**: one function changed, E1.50 0x20071954: a per-band table indexed with band 0 now uses
  the MAIN/SUB select bit; note "[kHz/M-CH] dead in satellite memory mode" [C diff].
- **1.10**: "CI-V 25 and 26 work correctly" while the `25`/`26` entry functions are unchanged; the shared
  callee `civ_set_freq_common` 0x200121a8 / `0x200184a8` is the likely site [I].

## 11. Constants and limits

| Constant | Value | Where | Tag |
|---|---|---|---|
| receivers | 2 (MAIN, SUB) | all `[2]` arrays | C |
| bands | 3; band slots by 430 MHz / 1240 MHz thresholds | 0x2030eb44 | C |
| VFO entry | 36 B; band struct 73 B; memory record 53 B storage / 89 B RAM | | C |
| memory records | 107 per band (99 + 6 edges + 2 call) | memch_offset | C formula / I split |
| band plans | 9 (8 before 1.11) | 0x203087ac | C |
| user band edges | 30 | 0x2047f1ff | C |
| FPGA write queue | 74 jobs | 0x204b72c0 | C |
| dial step table | 24 steps, 1 Hz - 2 MHz | 0x202ea9e8 | C |
| dial delta cap | 255 counts per poll | dial_poll | C |
| CTCSS | 50 tones | 0x2030eb5c | C |
| TS | 11 values + OFF (1/10 Hz) | 0x2047f1a7 | C |
| ΔF spans | 7 | 0x2030bb44 | C |
| default tone | index 8 (88.5 Hz) | template 0x20308753 | C |

## 12. Functions

Every function identified in this study, grouped by area. `proto` is given where the arguments were read.


### Band plan / region (0x20084450-0x200851d4)

| Address | Name | Role | Tag |
|---|---|---|---|
| 0x20084450 | region_load_from_vt | copies the 4-byte destination word from the version/hw table 0x204799dc into region struct 0x204103ec | I |
| 0x200844b4 | region_read_eeprom_word | reads the region word from EEPROM 0x3fc81 into 0x204103ef (tail call 0x20051ce4) | I |
| 0x200844c4 | region_read_and_check | reads region bytes from EEPROM 0x3fc81 and compares against stored copy | I |
| 0x20084508 | region_store_word | writes region word (from 0x204799dc) into 0x204103ec and EEPROM | I |
| 0x20084530 | region_to_bandplan `u8 f(u32 region)` | u8 (u32 regionword): plan = map[b1*8+b2*4+b3*2+b4] from 0x20308728 (bits of low byte, MSB-first) | C |
| 0x20084564 | region_is_plan0 | returns 1 when the region maps to plan 0 (Japan) | C |
| 0x20084590 | region_is_plan5_or_6 | returns 1 for plan 5 or 6 | C |
| 0x200845c4 | region_is_plan1 | returns 1 for plan 1 (USA) | C |
| 0x200845f0 | region_flag_bit7 | returns bit 7 of region byte 0x204103ef | C |
| 0x20084600 | region_flag_bit7_inv | returns !region_flag_bit7() (selects the alternate user-edge source list) | C |
| 0x20084620 | bandplan_build_tx_segments `u8 f(u8 plan, u32 *out, int alt)` | copies the plan's TX segment list (ptr table 0x203086e0, or fixed 0x203086a8 when r2) into {lo,hi} pairs at r1, merging adjacent segments; returns count | C |
| 0x200846c4 | bandplan_build_default_user_edges | same walk over ptr table 0x20308704 (or fixed 0x203086c4) into the default user-band-edge list 0x2047156c | C |
| 0x20084774 | bandplan_index_segments_by_band | scans TX segment list 0x20471508 and records first/last segment index per band in 0x204103f3[band*2] | C |
| 0x200847d8 | bandplan_init | plan=region_to_bandplan; 0x204103ee=plan; builds 0x20471508 (TX segments) and 0x2047156c (default user edges); then indexes segments | C |
| 0x20084830 | bandplan_check_segments_changed | rebuilds the plan segment list into a stack buffer and compares band-by-band (via 0x20025818); returns 1 on change | I |
| 0x200848ac | user_edges_reset_to_default | if r0==0 copies 0x2047156c into user edge list 0x2047f1ff (max 60 words) and clears 0x2047f2ef..f1 | C |
| 0x20084914 | user_edges_validate | checks the user edge list against the default list; resets it when invalid | I |
| 0x200849a4 | region_fixup_setting_0x52 | region-dependent fix-up of settings byte 0x204811fd (1->2) | I |
| 0x200849d8 | region_flag_byte1_bit6 | returns bit 6 of 0x204103f0 | C |
| 0x200849e8 | region_fixup_defaults | replaces settings bytes 0x20481220/21 when they hold 22 by region defaults from 0x202fa890/0x202fa8cc | I |
| 0x20084a2c | user_edges_count_valid | counts consecutive valid ascending entries in the user edge list (max 30) | I |
| 0x20084abc | user_edges_check_and_reset | user_edges_count_valid; resets list when 0 valid entries | I |
| 0x20084b5c | user_edges_neighbours | for user edge index n returns the nearest non-empty edges before and after it (0x2047f1ff entries of 8 bytes) | C |
| 0x20084c00 | region_power_on_init | power-on region processing: read EEPROM region, init band plan, compute 0x204103ed (0/1/2 from region bits), validate user edges; returns 1 if plan changed (forces reset) | I |
| 0x20084cb4 | region_flag_byte1_bit4 | returns bit 4 of 0x204103f0 | C |
| 0x20084ccc | region_feature_table_lookup | returns byte 0x20308738[plan*3 + r0 + 1], plan = 0x204103ee (verifier: was "indexed by 0x204103ed") | C |
| 0x20084cec | region_class_is_1 | returns 0x204103ee==1, i.e. **band plan 1** (US plan), not 0x204103ed (verifier correction; name kept for cross-reference) | C |
| 0x20084d04 | region_to_plan_alt | second decode of the region byte (bit order variant) | I |
| 0x20084dd8 | bandplan_seg_lookup_low | walks the plan segment list for the band low edge (0x20308bc0) | I |
| 0x20084e18 | bandplan_seg_lookup_high | walks the plan segment list for the band high edge (0x20308bcc) | I |
| 0x20084e54 | bandplan_fill_vfo_default `void f(vfo_t*, u8 band, u8 slot)` | fills a 36-byte VFO entry from plan table 0x203087ac[plan][band][slot]: freq, mode byte (nibble-swapped), and default offset 0x20308b0c[plan][band] at +10 | C |
| 0x20084ec0 | bandplan_init_band_struct `void f(band_t*, u8 band, u8 slot)` | memcpy 73-byte template 0x20308753 then fills VFO A (+1) and VFO B (+37) with bandplan_fill_vfo_default | C |
| 0x20084f04 | bandplan_init_band_struct_alt | template + two VFO entries copied from per-plan pointer table 0x20308b9c (plan 5 differs) | C |
| 0x20084f90 | bandplan_default_freq `u32 f(u8 band)` | returns slot 3 (default frequency) of plan table for band | C |
| 0x20084fbc | bandplan_default_offset `u32 f(u8 band)` | returns default duplex offset 0x20308b0c[plan*3+band] | C |
| 0x20084fe4 | bandplan_default_offset_by_slot | slot 0 -> 0x20308b78[plan], 1..3 -> bandplan_default_offset(slot-1), 5 -> 0 | C |
| 0x20085064 | bandplan_has_default_offset | returns default_offset_by_slot(n)!=0 | C |
| 0x20085094 | bandplan_build_channel_default | builds a default 89-byte channel record (band struct + 16-byte name) for a band; mode 1/2/3 variants | I |
| 0x20085164 | bandplan_call_channel_template | returns per-plan pointer 0x20308b9c[plan] | C |
| 0x20085180 | bandplan_table_bdc | returns 0x20308bdc[plan] (byte per plan) | C |
| 0x2008519c | bandplan_ptr_be8 | returns pointer 0x20308be8[plan] | C |

### Band/edge predicates (0x200255d8-0x2002622c)

| Address | Name | Role | Tag |
|---|---|---|---|
| 0x200255d8 | mode_group | u8 (mode): byte 0 of 2-byte entry 0x202e9d16[mode] (0 SSB,1 CW,2 RTTY,3 AM,4 FM,5 DV,6 DD) | C |
| 0x200255e8 | mode_filter_group | u8 (mode,data): byte 1 of 0x202e9d16[mode]; SSB+data -> 1 (SSB-D) | C |
| 0x20025610 | vfo_filter_group_cur | mode_filter_group of the selected VFO of a receiver; 0 if channel blank | C |
| 0x20025658 | mode_cw_side_remap | u8 (mode): when CW Normal Side (0x20481212, `1A 05 0067`) is 0 (LSB) swaps internal modes 2<->3 (CW/CW-R), else returns mode; used for hwif_rx +8 (verifier: was mis-named band_setting_byte_0x500) | C |
| 0x20025688 | mode_data_capable | bit 1 of byte 2 of 3-byte entry 0x202e9cf8[mode] | C |
| 0x200256a0 | is_sat_off_and_band23 | (sat==0 && band==2) | C |
| 0x200256c0 | rx_is_23cm_non_sat | is_sat_off_and_band23(sat flag, 0x20410644[rx]) | C |
| 0x200256d8 | freq_add_signed | *p = dir ? *p+step : *p-step | C |
| 0x200256fc | rit_offset_get | returns s16 RIT/dTX offset for a receiver from settings via 0x200b97f4 | I |
| 0x20025734 | rit_apply_to_freq | adds RIT offset to a frequency when RIT on | I |
| 0x20025754 | freq_find_segment `u8 f(u32 f, seg_t *list)` | scan {lo,hi} list until 0xff tag; returns index / 0x80 if not inside any segment | C |
| 0x200257ac | freq_find_user_edge | same over the 30-entry user edge list (entry 0 = empty) | C |
| 0x20025818 | freq_tx_segment | freq_find_segment(f, 0x20471508): TX segment index, bit7 = outside every TX segment | C |
| 0x20025820 | freq_edge_segment | user ? freq_find_user_edge(0x2047f1ff) : freq_find_segment(0x2047156c) (band-edge beep lists) | C |
| 0x20025838 | freq_wrap_to_segment | if f is outside TX segments of the band, snaps it to the next/prev segment edge in tuning direction | C |
| 0x200258e0 | freq_segment_neighbour | finds segment adjacent to a frequency | I |
| 0x20025930 | freq_outside_tx_limit | 1 if f is outside the TX-limit list: user edges 0x2047f1ff when Band Edge Beep setting (0x204811ef) is 3 "User & TX limit", else default list 0x2047156c | C |
| 0x20025928 | stub_true | returns 1 (IC-7300 leftover hook) | C |
| 0x2002598c | stub_dtx_active | returns 0: the IC-7300 dTX/XIT branch is dead on the 9700 | C |
| 0x20025994 | freq_tx_restricted | 1 = frequency outside the TX-limit list (freq_outside_tx_limit; dTX branch dead) | C |
| 0x20025a24 | freq_in_list | returns 0 if f equals any entry of a 0xffffffff-terminated list (60 m channel list leftover 0x20308d34) | C |
| 0x20025a50 | split_active `int f(u8 rx)` | split on for receiver (byte0 bit1 of band struct); 0 in satellite mode, on SUB, or when 0x2047f031 bit4 | C |
| 0x20025a94 | tx_mode_permitted | returns 0 (= exempt from the TX-limit refusal) only when plan==1, TX VFO mode is 1 (USB) and f is on the 60 m list 0x20308d34; else 1. IC-7300 60 m rule kept; name is inverted in meaning (verifier) | C |
| 0x20025b34 | tx_inhibited `int f(void)` | 1 = TX refused: blank channel; 0x204105fb&0x48; or (duplex TX freq out of segments, or freq_tx_restricted && !60m-exempt) unless 0x2041061b==1; never for DV special mode 2 | C |
| 0x20025bdc | tx_inhibit_reason | extended TX check returning a reason code (0x20410879, 0x204106aa, 0x204811ab) | I |
| 0x20025c90 | tx_inhibit_reason_a | wrapper of tx_inhibit_reason | I |
| 0x20025c98 | tx_inhibit_reason_b | wrapper of tx_inhibit_reason | I |
| 0x20025ca0 | bandslot_to_band | byte 5 of band table 0x2030eb44[slot] | C |
| 0x20025cb0 | region_tx_limit_check | region dependent check (uses 0x20084cb4) | I |
| 0x20025d08 | fine_1hz_flag_get | 1 Hz/10 Hz flag: 0x2047f031 bit1 (normal) / bit0 (satellite) | C |
| 0x20025d30 | fine_1hz_flag_set | sets the flag above | C |
| 0x20025d60 | ts_index_set | stores tuning step index for (band, mode group) at 0x2047f1a7+7*band (sat: 0x2047f1bc) | C |
| 0x20025d94 | ts_index_get | reads tuning step index for (band, mode group) | C |
| 0x20025dc4 | rit_on_get | RIT on/off state for receiver | I |
| 0x20025e3c | rit_dtx_combined | RIT/dTX combined state used by hwif params | I |
| 0x20025f44 | dtx_on_get | dTX state accessor | I |
| 0x20025fb0 | nr_level_get | NR level: 0x2047f522+0x17ff+rx in alt profile (a51), else 0x204811ab+0x51d+band | C |
| 0x20025ff0 | xfc_active | TX-frequency monitor (XFC/CHECK) active on selected receiver: 0x204105fa bit6 when rx==selected | C |
| 0x2002601c | duplex_dir `u8 f(u8 rx)` | 0 simplex, 1 DUP-, 2 DUP+ from VFO byte +5 bits 6-7; 0 on SUB or in satellite | C |
| 0x20026058 | tx_feature_a_get | selected-band feature flag (0x2047f031 bit7 of byte 1), 0 in DV special mode | I |
| 0x20026094 | tx_feature_b_get | selected-band feature flag (settings C) | I |
| 0x20026130 | rf_power_limit_get | per-band power limit byte 0x204811ab+0x503+band unless DV special mode 2 | C |
| 0x2002617c | rf_power_get | RF power for band 0x204816ab[band], clamped to limit 0x204816b1[band] when limit active; sets redraw flag | C |
| 0x20026374 | rf_power_ui_hook | calls 0x20215834 with settings | U |
| 0x20026388 | vfo_dv_callsign_sync | copies DV call-sign fields between VFO copy and DV state | I |

### Dial / tuning (0x20038400-0x2003a000)

| Address | Name | Role | Tag |
|---|---|---|---|
| 0x200386fc | dial_poll | compares MAIN DIAL counter (live 0x2047a054 vs snapshot 0x2047a034), writes /delta/ (max 255) to 0x20410139, accel byte to +3, direction bit7 of 0x2041013e | C |
| 0x200386ec | dial_step_scale | returns step value * dial count (0x20410138 event) | I |
| 0x20038924 | freq_snap_to_step | rounds *f down to a multiple of step table entry 0x202ea9e8[i].mod; returns 1 if changed | C |
| 0x20038964 | freq_snap_and_flag | freq_snap_to_step + flag | I |
| 0x20038998 | dial_tune_freq `int f(u8 rx, u8 stepidx)` | applies dial steps to working VFO 0x2047a3f8: idx>=22 (1/2 MHz) keeps sub-MHz digits and skips out-of-band MHz; else snap+add+wrap to TX segments | C |
| 0x20038acc | dial_tune_post | post-tuning checks (band crossing, 0x204811ab settings) | I |
| 0x20038ba8 | dial_tune_apply | dial_tune_freq, dial_tune_post, commit with vfo_commit (0x200ead60), UI refresh | C |
| 0x20038c60 | vfo_is_cw_rtty_ssbd | 1 if filter group of current VFO is 1..3 (SSB-D, CW, RTTY) | C |
| 0x20038ccc | dial_row_from_ts | row = ts_index_get(band, mode group) + 2 | C |
| 0x20038d00 | dial_row_select | row index into 0x202ea9af: 13 when MHz tuning (0x20410609), TS row when TS on, 1 (10 Hz) or 0 (1 Hz) when TS off | C |
| 0x20038d6c | dial_handler_main | MAIN DIAL handler for VFO/memory modes | I |
| 0x20038ec0 | dial_handler_main_vfo | MAIN DIAL handler, VFO path with auto-TS | I |
| 0x20038840 | dial_tx_guard | refuses dial while transmitting/ XFC per settings; stores pre-tune freq | I |
| 0x200387d8 | dial_lock_check | dial-lock / special-mode check before tuning | I |
| 0x20039144 | dial_handler_sub | dial handler for the other receiver | I |
| 0x20039224 | dial_handler_dv | dial handler in DV special modes | I |
| 0x2003940c | multi_dial_handler | MULTI knob handler (band dependent) | I |
| 0x2003952c | multi_dial_filter_handler | MULTI knob on filter/mode items | I |

### VFO / band state core (0x200e8000-0x200ed000)

| Address | Name | Role | Tag |
|---|---|---|---|
| 0x200e8450 | vfo_redraw_request | requests a redraw of the receiver frequency display | I |
| 0x200e8490 | vfo_redraw_if_selected | vfo_redraw_request if rx is the selected band and its VFO index is committed | C |
| 0x200e84cc | vfo_redraw_if_selected_b | vfo_redraw_request if rx==selected | C |
| 0x200e8ea4 | vfo_edit_flag_set | stores 0x204107e4 (VFO-edit/source flag) | C |
| 0x200e8eb0 | band_slot_clamp | 0->0, 1->1, >1->2 | C |
| 0x200e8ed8 | vfo_band_change_ui | closes popups and refreshes on band change | I |
| 0x200e8f80 | vfo_index_commit | 0x20410601[rx] = 0x204105ff[rx] | C |
| 0x200e8f98 | vfo_index_is_committed | 0x20410601[rx]==0x204105ff[rx] | C |
| 0x200e8fe8 | call_channel_init | builds call-channel defaults for a band (template 0x2030eab5) | I |
| 0x200e9110 | call_channel_init_alt | variant of call_channel_init | I |
| 0x200e91bc | band_default_lookup | lookup in 0x2030eaae by band | I |
| 0x200e920c | freq_to_bandslot | u8 (u32 f): 0 below 430 MHz, 1 below 1240 MHz, 2 above (table 0x2030eb44) | C |
| 0x200e9264 | band_indices_recompute_all | sets 0x20410646, recomputes 0x20410627..2f for both receivers | I |
| 0x200e92c4 | freq_to_band | band index (0 2 m,1 70 cm,2 23 cm) = 0x2030eb44[freq_to_bandslot(f)].b4 | C |
| 0x200e92dc | vfo_recompute_tx_params | recomputes TX-side derived state (TX band, power, region flags) | I |
| 0x200e94c0 | vfo_recompute_post | post step of vfo_recompute; UI and DV checks | I |
| 0x200e9568 | bandslot_to_band_w | tail call to band_slot_clamp | C |
| 0x200e956c | tx_freq `u32 f(u8 rx)` | TX freq of receiver: VFO B if split, freq+-offset (0x20410634) if duplex and in band, else primary VFO | C |
| 0x200e95d0 | operating_freq | primary VFO freq, or tx_freq while transmitting or XFC | C |
| 0x200e9620 | vfo_offset_get | duplex offset (+10) of the edited VFO entry | C |
| 0x200e9648 | vfo_tx_freq_with_offset | primary freq +- offset per duplex_dir | I |
| 0x200e9694 | vfo_recompute `void f(u8 rx, int full)` | derives VFO A/B band slots (0x20410627/29), TX freq 0x20410634 + out-of-band flag 0x20410603, TX slot 0x2041062d, front-end slot 0x2041062f/2b, operating freq 0x2041063c; redraws on change | C |
| 0x200e98a0 | vfo_recompute_and_flag | vfo_recompute + vfo_recompute_post, then sets redraw 0x204105fd bit6 and hw-dirty 0x20479a17=1 | C |
| 0x200e98e0 | band_index_set | 0x20410644[rx] = band; then band dependent settings reload (0x200ced70) | C |
| 0x200e9958 | band_state_save `void f(u8 rx, u8 band)` | saves the receiver band struct (+ TS/memory bytes, 6 per-receiver bytes) into the per-(sat,band) 150-byte slot at 0x20482002 | C |
| 0x200e9a58 | band_switch | save current band, load new band slot, set band index, recompute | I |
| 0x200e9b2c | vfo_store_primary | copies working VFO back to the band struct (non-memory) | I |
| 0x200e9b4c | vfo_store_working | memcpy(band_struct[rx]+1+36*idx, 0x2047a3f8, 36) then memory/alt-profile write-through | C |
| 0x200e9bd8 | vfo_store_and_recompute | vfo_store_working + vfo_recompute_and_flag | C |
| 0x200e9bfc | band_load | loads a band slot into the receiver struct | I |
| 0x200e9d60 | band_load_full | band_load + per-band settings reload | I |
| 0x200e9ee4 | band_power_on_restore | power-on restore of both receivers band state | I |
| 0x200e9fc4 | vfo_load_working `void f(u8 rx)` | memcpy(0x2047a3f8, band_struct[rx]+1+36*0x20410601[rx], 36) | C |
| 0x200e9ff4 | vfo_load_working_alt | variant of vfo_load_working | I |
| 0x200ea024 | vfo_store_both | stores working copy to both VFO entries | I |
| 0x200ea07c | vfo_equalize | copy edited VFO into the other (07 A0) | I |
| 0x200ea0f8 | vfo_split_prepare | prepares VFO B for split | I |
| 0x200ea144 | vfo_redraw_flags_update | updates redraw flags after VFO change | I |
| 0x200ea23c | vfo_mode_change_hook | mode-change follow-ups (0x2006f9e0) | I |
| 0x200ea298 | vfo_exchange_ab | VFO A/B exchange | I |
| 0x200ea3ac | vfo_equalize_cmd | 07 A0 core | I |
| 0x200ea468 | vfo_split_allowed | checks if split may be enabled (memory/band conditions) | I |
| 0x200ea4f8 | split_set | sets/clears split (band struct byte0 bit1) and recomputes | I |
| 0x200ea5f4 | split_offset_quick | quick split offset handling (settings 0x204811ab) | I |
| 0x200ea6e4 | vfo_edit_flag_get | returns 0x204107e4 | C |
| 0x200ea6f0 | vfo_commit_single | store working VFO and recompute for one receiver | I |
| 0x200ea7a8 | vfo_commit_core | store working VFO (0x200e9b4c), band change if needed, redraw | I |
| 0x200ea91c | vfo_commit_check_edges | band-edge beep / edge crossing check on commit | I |
| 0x200eaa54 | vfo_commit_check_edges_user | same with user edges | I |
| 0x200eab88 | vfo_commit_post | post-commit checks | I |
| 0x200eac00 | vfo_commit_pre | pre-commit (cancel things) | I |
| 0x200eac74 | vfo_change_source_mark | marks 0x20410618[rx] bit0/bit1 by change source (1 or 2) | C |
| 0x200eaca8 | vfo_commit_finish | finalises commit for one receiver | I |
| 0x200ead60 | vfo_commit `void f(u8 rx, int arg1, u8 src, int both)` | central commit of the working VFO: arg1 is passed to vfo_commit_core; when `both`!=0 runs the edge checks, redraws the other receiver and loops the redraw/recompute/mark over rx and then the other receiver; sets 0x204105fd bit6 (verifier: proto corrected, the 4th argument, not the 2nd, selects both receivers) | C |
| 0x200eae30 | vfo_commit_simple | simplified commit | I |
| 0x200eae88 | vfo_commit_mode | commit after mode/data change | I |
| 0x200eaf30 | vfo_store_and_recompute_b | wrapper | I |
| 0x200eaf58 | band_reload_after_change | reload band state and UI after memory/band changes | I |
| 0x200eb000 | channel_blank | band struct byte 0 bit 0 (memory channel blank) | C |
| 0x200eb018 | channel_blank_b | duplicate of channel_blank | C |
| 0x200eb034 | band_get_with_dv | band index aware of DV special mode | I |
| 0x200eb07c | operating_freq_get `u32 f(u8 rx)` | returns 0x2041063c[rx] | C |
| 0x200eb088 | vfo_change_mark_all | sets bit2 of 0x20410618[0..1] | C |
| 0x200eb0a8 | band_set_from_freq | band_index_set(freq_to_band(primary freq)) | I |
| 0x200eb0dc | band_main_sub_check | MAIN/SUB band arrangement check after swap | I |
| 0x200eb204 | band_main_sub_fix | fixes band indices after swap | I |
| 0x200eb2e4 | band_change_close_popups | closes popups (0x200d96xx) on band change | I |
| 0x200eb358 | band_change_core | core of band change for both receivers | I |
| 0x200eb418 | band_change | band_change_core then redraw/recompute | I |
| 0x200eb454 | dualwatch_or_band_reconfig | reconfigures audio/DV after band or MAIN/SUB change | I |
| 0x200eb514 | main_sub_swap_core | swap of MAIN/SUB data | I |
| 0x200eb608 | main_sub_select | select MAIN or SUB as operating band (07 D0/D1) | I |
| 0x200eb7c8 | main_sub_select_wrap | wrapper of main_sub_select | I |
| 0x200eb834 | band_change_blocked | returns nonzero when band change not allowed | I |
| 0x200eb880 | band_change_ui | UI after band change | I |
| 0x200eb8a8 | main_sub_exchange_allowed | checks if MAIN/SUB exchange is allowed | I |
| 0x200eb90c | main_sub_exchange | 07 B0 exchange MAIN and SUB bands (patched in v14 to 0x2040f3b0) | I |
| 0x200ec0e4 | freq_apply_duplex_for_tx | if TX/XFC and duplex (not DD) returns f+-offset (0 if out of band) | C |
| 0x200ec19c | band_conflict_other_rx `int f(u8 rx, u32 f)` | 1 if band change blocked (0x200eb834), or the new band equals the other receiver's (SUB: always; MAIN: only with Dualwatch on); 0 when the other rx is in DV mode 2 or (sat) blank | C |
| 0x200ec270 | band_conflict_dialog | shows the band-conflict dialog (0x2003c2cc) | I |
| 0x200ec2ec | vfo_reload_and_store | reload working VFO and store | I |
| 0x200ec320 | memory_mode_exit | leave memory / call mode to VFO | I |

### Memory / call channels (0x20085f80-0x2008778c)

| Address | Name | Role | Tag |
|---|---|---|---|
| 0x20085f80 | memch_offset `u32 f(u8 band, u8 ch, int namepart)` | offset of channel record in storage: (ch-1)*53 + {0, 0x1627, 0x2c4e}[band] (+37 for the 16-byte name part) | C |
| 0x20085ff4 | memch_read_full | reads a channel into the 0x204715d8 buffer | I |
| 0x200861c0 | memch_written_set | sets bit (ch-1) in a block-D bitmap at 0x20482002+572*band+0x392 (via 0x20063154), not the 0x204103fc bitmap; meaning not established (verifier) | U |
| 0x200861e0 | memch_written_clear | bitmap op (0x201085c8) on block-D bitmap 0x20482002+572*band+0x384; meaning not established (verifier) | U |
| 0x2008624c | rx_band | 0x20410644[rx] | C |
| 0x20086504 | memch_bitmap_get | bit test in bitmap 0x204103fc | I |
| 0x20086514 | memch_is_split_record | always 0 (stub) | C |
| 0x2008651c | memch_load_current | loads selected channel of a receiver into 0x2047a05c+89*rx | I |
| 0x20086610 | memch_is_written | bit (ch-1) of per-band bitmap pointer 0x204103fc[band]; set = channel BLANK (memch_select builds a default when 1), so the name is inverted (verifier) | C |
| 0x2008662c | memch_select | sets 0x204105f7[rx]=ch; reads 37+16 bytes from storage (0x20051ce4) or builds default; mirrors VFO A into VFO B | C |
| 0x2008671c | memch_store_or_band | helper: band struct or memory write | I |
| 0x2008673c | memch_write | 09 memory write | I |
| 0x20086924 | memch_to_band_struct | copies memory channel buffer into the receiver band struct | I |
| 0x20086abc | memch_clear | 0B memory clear | I |
| 0x20086c18 | memch_copy_to_vfo | 0A memory to VFO | I |
| 0x20086e48 | memch_scan_step | next written channel (scan / M-CH dial) | I |
| 0x20086f24 | vm_set_memory_mode | sets/clears memory-mode bit0 of 0x20482ae8+3*rx; saves/restores band struct via 0x204107e8[rx] | C |
| 0x20087048 | vm_select_vfo | VFO mode select (07 00/01 path): exits memory mode, selects VFO A/B (bit2 of +0x93) | I |
| 0x200871a8 | vm_select_call | call channel select (08 0106/0107) | I |
| 0x200872b0 | vm_select_edge | program-scan edge channel select | I |
| 0x20087358 | memch_written_toggle | bitmap helper | I |
| 0x20087388 | memch_read_raw | reads a raw channel record | I |
| 0x2008748c | memch_default | builds default channel | I |
| 0x200874d4 | memch_select_bit | select-memory bit test (0x20482002 area) | I |
| 0x200874fc | memch_select_bit_b | select-memory variant | I |
| 0x200875bc | memch_read_for_civ | 1A 00 read helper | I |

### Band stacking registers

| Address | Name | Role | Tag |
|---|---|---|---|
| 0x2000c1f8 | bsr_band_of_freq | band of freq via list 0x203086a8; 3 when outside | C |
| 0x2000c214 | bsr_recall | copy BSR entry to working VFO | I |
| 0x2000c2b4 | bsr_store | store working VFO into BSR entry | I |
| 0x2000c3f8 | bsr_entry `vfo_t* f(u8 band, u8 reg)` | &bsr[band][reg] = 0x2047e745 + band*108 + reg*36 | C |
| 0x2000c414 | bsr_push | push current frequency onto the band stack (shifts older registers) | I |

### Front end / levels / filters

| Address | Name | Role | Tag |
|---|---|---|---|
| 0x200acab8 | frontend_flags_load | 0x20410649[rx] = settings 0x2047f1fc[bandslot_to_band(0x2041062f[rx])] | C |
| 0x200acae4 | att_get | bit2 of 0x20410649[rx] (10 dB ATT); 0 if blank or DV mode 2 | C |
| 0x200acb2c | preamp_get | bit0 of 0x20410649[rx] when ATT off | C |
| 0x200acb8c | frontend_flags_store | writes preamp bit into per-bandslot settings | C |
| 0x200acbc4 | frontend_flags_store_rx | frontend_flags_store for a receiver | C |
| 0x200acbe4 | frontend_flags_swap | stores both receivers' flags, then swaps only bit 0 (P.AMP) of 0x20410649 between MAIN and SUB and re-stores per band slot (verifier: not all flags) | C |
| 0x200acc4c | ext_preamp_get | bit1 of 0x20410649[rx] | C |
| 0x200acdb0 | ip_plus_get | IP+ state (16 65) | I |
| 0x2006e9d0 | nr_on_get | NR on/off per band (alt profile in a51 mode) | C |
| 0x20071294 | notch_width_get | manual notch width per band and mode group (0x204811ab+0x526+band*4+grp via 0x202eff79) | C |
| 0x200712c8 | notch_width_set | stores notch width, marks hw dirty | C |
| 0x20071310 | notch_pos_get | manual notch position 0x204811ab+0x523+band | C |
| 0x20077574 | agc_set | AGC set (16 12) | I |
| 0x2006c748 | vfo_mode_group_rx | mode_group of the receiver current VFO mode, 0 if channel blank | C |
| 0x2006c798 | vfo_mode_group_selected | same for the selected band | C |
| 0x2006f094 | att_set | attenuator set (11) | I |
| 0x2006f160 | preamp_set | preamp set (16 02) | I |
| 0x2006f4d8 | ext_preamp_set | external preamp set | I |
| 0x2006f9e0 | data_mode_set | data mode set (1A 06) | I |
| 0x20070254 | ts_set | tuning step set (10) | I |
| 0x200626dc | filter_select | IF filter select / width (1A 03) | I |
| 0x20062950 | filter_shape_get | DSP filter shape SHARP/SOFT (16 56) | I |

### Scan / satellite / TX

| Address | Name | Role | Tag |
|---|---|---|---|
| 0x200cd2d4 | satellite_mode_set `void f(int on, int src)` | enter/leave satellite mode: exits memory mode, saves band states, sets 0x2047f032 bit1, reloads both receivers | I |
| 0x200ce9bc | scan_cancel | stops any scan (called before nearly every state change) | I |
| 0x200cf80c | scan_start | starts programmed/memory/dF/select scan (0E xx) | I |
| 0x200cf1b0 | scan_task | scan main step (resume/delay/next) | I |
| 0x200ce33c | scan_df_setup | dF scan setup using span table 0x2030bb36/44 | I |
| 0x2006e65c | tx_request `int f(int on, u8 source)` | TX key request: refuses for 0x204105fb bit3 (that check skipped in DV mode 2), settings 0x204811f8, 0x20410879==2, 0x204106aa, DV checks; sets 0x204105fa bit5 (verifier: DV mode 2 does not refuse) | C |

### Hardware parameter staging

| Address | Name | Role | Tag |
|---|---|---|---|
| 0x200b8914 | hwif_params_update | per main-loop pass: hwif_global_params, hwif_rx_params(0,1); if 0x20479a17 dirty -> hwif_tx_params, hwif_dsp_params(0,1) | C |
| 0x200b8344 | hwif_rx_params | fills 60-byte RX block at 0x20479e9c+60*rx: blank flag, freq, mode, filter, data, band slot, band, mode group, RIT, sat/DV flags, settings | C |
| 0x200b7b54 | hwif_global_params | global/TX-side parameters into hwif (power, region, TX state) | I |
| 0x200b7eb8 | hwif_tx_params | TX parameter block | I |
| 0x200b8530 | hwif_dsp_params | per-receiver DSP block (AGC, NB, NR, notch, preamp, ATT, filter) | I |
| 0x200b79c4 | hwif_band_defaults | band default constants (145/433 MHz) for hwif | I |
| 0x200b8958 | hwif_status_readback | reads status bytes back from hwif (+0x54a, +0x550, +0x584) | C |
| 0x200b8c74 | radio_main_loop | main control loop that calls hwif_params_update and peripheral pollers | I |
| 0x200fd680 | fpga_rx_dsp_regs_build | builds the per-receiver FPGA register image (0x204b6a9c+256*n) from hwif blocks; queues writes (0x200fce6c) | I |
| 0x200fe25c | fpga_tx_dsp_regs_build | TX-side FPGA register image | I |
| 0x200fc574 | fpga_queue_write | enqueue (addr,value) into the 74-entry FPGA write queue 0x204b72c0; kicks DMA | C |

### v14 hooks (SQ6EMM)

| Address | Name | Role | Tag |
|---|---|---|---|
| 0x2040efbc (v14) | v14_civ_freq_encode_trv | replaces 0x2001000c in 00/03 freq encode: maps the frequency through the transverter table and encodes 6 BCD bytes | C |
| 0x2040efd0 (v14) | v14_civ_freq_encode_trv_25 | same entry for 25 read (receiver 0) | C |
| 0x2040eb3c (v14) | v14_tx_inhibit_trv | tail of tx_inhibited: if not inhibited and the TX freq maps to a transverter entry with its inhibit byte set, inhibit | C |
| 0x2040e93c (v14) | v14_rf_power_trv | tail of rf_power_get: transverter power override | I |
| 0x2040f3b0 (v14) | v14_main_sub_exchange | replacement entry of main_sub_exchange | I |
| 0x2030db74 (v14) | v14_frontend_flags_store | replaces strb into 0x20410649 (ATT/P.AMP) in frontend paths | I |
| 0x2030a094 (v14) | v14_band_get_hook | replaces load in band_get_with_dv (0x200eb06c) | I |

## 13. Data

| Address | Name | Type | Size | Role | Tag |
|---|---|---|---|---|---|
| 0x20482a55 | rx_band_struct[2] | struct band_t (73 B) x2 | 146 | per-receiver band struct: byte0 flags (bit0 channel blank, bit1 split), +1 primary VFO entry (36 B), +37 secondary VFO entry | C |
| 0x20482ae7 | rx_vm_state[2] | u8[3] x2 | 6 | +0 bits0-1 TS mode (0 off), +1 bit0 memory mode, bit1 call mode, bit2 VFO B; +2 memory channel | C |
| 0x2047a3f8 | vfo_work | vfo_t | 36 | working copy of the edited VFO entry (CI-V and dial edit this, then vfo_commit) | C |
| 0x2047f032 | radio_flags1 | u8 | 1 | bit1 satellite mode, bit2 dualwatch (SUB on), bit3 selected band (0 MAIN,1 SUB) | C |
| 0x204105ff | vfo_idx_default[2] | u8[2] | 2 | default VFO entry index per receiver | I |
| 0x20410601 | vfo_idx_edit[2] | u8[2] | 2 | VFO entry index being edited/displayed | C |
| 0x20410603 | tx_out_of_band[2] | u8[2] | 2 | 1 when the duplex TX frequency is outside the TX segments | C |
| 0x2041061c | af_level[2] | u8[2] | 2 | AF gain (14 01) | C |
| 0x2041061e | rf_gain[2] | u8[2] | 2 | RF gain (14 02) | C |
| 0x20410620 | sql_level[2] | u8[2] | 2 | squelch (14 03) | C |
| 0x20410627 | vfoA_bandslot[2] | u8[2] | 2 | band slot of primary VFO | C |
| 0x20410629 | vfoB_bandslot[2] | u8[2] | 2 | band slot of secondary VFO | C |
| 0x2041062b | fe_bandslot_tx[2] | u8[2] | 2 | RX slot, TX slot while transmitting/satellite | C |
| 0x2041062d | tx_bandslot[2] | u8[2] | 2 | band slot of the TX frequency | C |
| 0x2041062f | fe_bandslot[2] | u8[2] | 2 | front-end band slot (RX or XFC/TX) | C |
| 0x20410634 | tx_freq_dup[2] | u32[2] | 8 | freq +- offset when duplex | C |
| 0x2041063c | operating_freq[2] | u32[2] | 8 | frequency in use per receiver (RX, or TX while TX/XFC) | C |
| 0x20410644 | rx_band[2] | u8[2] | 2 | band index 0 2 m, 1 70 cm, 2 23 cm | C |
| 0x20410647 | agc[2] | u8[2] | 2 | AGC 0 FAST 1 MID 2 SLOW (CI-V adds 1) | C |
| 0x20410649 | frontend_flags[2] | u8[2] | 2 | bit0 P.AMP, bit1 EXT P.AMP, bit2 ATT | C |
| 0x20410609 | mhz_tuning[2] | u8[2] | 2 | 1 MHz dial row selected (kHz/M-CH) | C |
| 0x204105fa | tx_state | u8 | 1 | bit5 TX request, bit6 XFC/monitor TX freq, bit7 transmitting | C |
| 0x204105fd | redraw_flags | u8 | 1 | bit6 = screen indicators need redraw | C |
| 0x20479a17 | hwif_dirty | u8 (0x204799dc+0x3b) | 1 | set by every parameter change; gates hwif_tx_params/hwif_dsp_params | C |
| 0x20479e9c | hwif_rx[2] | 60-byte blocks | 120 | RX parameter block for the hardware side (hwif_rx_params) | C |
| 0x204103ec | region_state | struct | 10 | +0 TX segment count, +1 "region class" (0x204103ed; meaning not re-verified), +2 plan (also what `region_class_is_1` tests), +3..6 region word, +7 per-band first/last TX segment | C |
| 0x20471508 | tx_segments | {u32 lo,u32 hi}[]  | ~100 | TX segment list of the plan, tag 0xff byte terminator | C |
| 0x2047156c | default_user_edges | {lo,hi}[] | ~100 | default band-edge list (beep) | C |
| 0x2047f1ff | user_edges | {lo,hi}[30] | 240 | user band edges (SET > Function > Band Edge Beep user) | C |
| 0x203087ac | bandplan_table | {u32 f,u8 mode,pad3}[9][3][4] | 864 | per plan, per band: [RX low, TX low, TX high, default] | C |
| 0x20308728 | region_plan_map | u8[16] | 16 | region bits -> plan | C |
| 0x203086e0 | plan_tx_seglist_ptr | ptr[9] | 36 | per-plan TX segment list | C |
| 0x20308704 | plan_edge_seglist_ptr | ptr[9] | 36 | per-plan default edge list | C |
| 0x20308c0c | plan_seglists | u32 pairs, -1 terminated | 296 | segment lists referenced above | C |
| 0x20308b0c | plan_default_offset | u32[9][3] | 108 | default duplex offset per plan/band | C |
| 0x20308753 | band_struct_template | 73 bytes | 73 | default band struct (tone idx 8 = 88.5 Hz) | C |
| 0x2030eb44 | bandslot_table | {u32 lo,u8 band,u8 b5,u8,u8}[3] | 24 | 144/430/1240 MHz slot boundaries | C |
| 0x202e8e40 | mode_to_civ | u8[10] | 10 | internal mode -> CI-V mode code | C |
| 0x202e9d16 | mode_groups | u8[2][10] | 20 | mode group / filter group | C |
| 0x202e9cf8 | mode_props | u8[3][10] | 30 | mode properties (byte2 bit1 data-capable) | C |
| 0x202ea9e8 | dial_step_table | {u32 step,u32 mod}[24] | 192 | 1 Hz..2 MHz | C |
| 0x202ea9af | dial_rows | u8[14][4] | 56 | per TS: [?, base step idx, auto-TS low idx, auto-TS high idx] | I |
| 0x2030eb5c | ctcss_table | u16[50] | 100 | CTCSS 67.0..254.1 Hz (0.1 Hz units) | C |
| 0x202ea0b4 | ctcss_table_b | u16[50] | 100 | second CTCSS copy (tone scan / UI) | C |
| 0x2030bb44 | df_scan_spans | u32[7] | 28 | 5k,10k,20k,50k,100k,500k,1M | C |
| 0x2047e745 | bsr | vfo_t[3][3] | 324 | band stacking registers (EEPROM block A start) | C |
| 0x20482002 | band_slots | struct | 0xa53 | EEPROM block D: per (sat,band) 150-byte band state slots, satellite saves +0xa3a.., alt-profile flags +0xa51 | C |
| 0x2047a05c | memch_buf[2] | 89-byte records | 178 | current memory channel per receiver | C |
| 0x204105f7 | memch_cur[2] | u8[2] | 2 | current memory channel number | C |
| 0x204103fc | memch_bitmap_ptr[3] | ptr[3] | 12 | per-band written-channel bitmaps | C |
| 0x204816ab | rf_power[3] | u8[3] | 3 | RF power per band (settings C +0x500) | C |
| 0x2047f2f8 | dv_special_mode[2] | u8[2] | 2 | per-receiver DV special mode (0 normal; 1 and 2 restrict VFO/TX features; 2 refuses satellite, ATT, TX checks) - D-STAR side | I |
| 0x20482a53 | alt_profile[2] | u8[2] (0x20482002+0xa51) | 2 | per-receiver alternate-profile flag: NR/NR-level/duplex come from a separate store, band state not saved | I |

## 14. Cross-references (other studies)

- **04 CI-V**: the handler table (0x202e8f94) entries used here: `00/05/25` → 0x200121a8, `01/06/26` →
  0x20012540, `07 xx` → 0x20012968/0x20012c94, `08` → 0x20012d80, `0E` → 0x200134cc, `0F` → 0x200138b8,
  `10` → 0x20013a78, `16 5A` → 0x20014800; full map in scratch `civcallees.txt`.
- **03 UI**: the 0x200d9680-0x200d97d4 helpers called on every band change close specific screens (IDs
  0x106, 0x109, 0x12, 6, 7, 0xf2, 0xa8 via 0x200d9578) and the "current screen" halfword is
  0x2047f031+17; the redraw consumer of 0x204105fd bit 6 is 0x200824c0/0x20081e68.
- **05 settings**: EEPROM shadow blocks A 0x2047e745 (BSR at its start), B 0x2047f031, E 0x2047f522,
  C 0x204811ab, D 0x20482002 (band slots); 0x20482a55 (band structs) starts right after block D and is
  not itself saved.
- **08 hw links**: FPGA write queue 0x204b72c0 (`fpga_queue_write` 0x200fc574), FPGA image builders
  0x200fd680/0x200fe25c, SCIF3 unit block (0x201042ec), 0x204799dc as the shared hw/status structure.
- **09 D-STAR**: `dv_special_mode` 0x2047f2f8 (written by 0x2021b818, D-STAR state 0x204114a0), alt
  profile 0x20482a53, VFO +14..+35 DV fields, 0x20216ef8/0x2021ad74 called on frequency changes.
- **11 storage**: 0x20051ce4 (channel/record reader) and the region word at EEPROM 0x3fc81.
- **12 front panel**: MAIN DIAL counter live 0x2047a054 / snapshot 0x2047a034; pots 0x200fb4d0.
- **13 v14**: all hooks listed in §9; transverter table and ICAP hooks 0x202f7400/0x202f750c.
- **14 protection/power**: `tx_request`, `tx_inhibited`, 0x2041061b (bypass), power sequence 0x2006a0c8.

## 15. Open questions

1. The 0x13-byte SCIF3-unit register block: which bytes carry band, mode, preamp/ATT and frequency (if
   any)? Only byte 5 bit 0 (TX) is known. A breakpoint on 0x201042ec while stepping the frequency across
   430 MHz and toggling ATT in the emulator would answer it.
2. Field-by-field mapping of `fpga_rx_dsp_regs_build` 0x200fd680 (FPGA register image 0x204b6a9c) to
   hwif fields — which register holds the RX frequency, and in what unit?
3. The value of region bits 5 and 7 on shipped E/J/USA radios (wide superset lists vs plan lists) and
   the plan numbers for each destination (only plans 0 = JA and 1 = USA are well supported by the data).
4. Meaning of `dv_special_mode` values 1 and 2 (DR / terminal / access-point?) and of the alt-profile
   flag 0x20482a53.
5. 0x2041061b: what sets it to 1 and why it bypasses the TX band checks.
6. VFO entry bytes +15..+35 (probably DV call signs / repeater refs); the DTCS code table; the tone-mode
   values 4-9 for `16 5D` cross modes.
7. Dial row byte 0 (0x202ea9af) — auto-TS threshold or counts per step?
8. The exact semantics of 0x204105ff vs 0x20410601 (default vs edited VFO entry index) when VFO B is
   selected: whether A/B selection swaps the two entries in place (the code reads the primary at +1 as
   "the receiving VFO" everywhere) — check with `07 01` then a memory dump of 0x20482a55.
9. Scan engine internals (0x200ce000-0x200d1700): resume timers, priority watch, select-memory lists.
10. Satellite mode details beyond the slot/TS separation: normal/reverse tracking implementation.
11. What 0x204103ed ("region class") really holds and who reads it: the two functions that were said to
    read it (0x20084cec, 0x20084ccc) read the plan byte 0x204103ee instead (verification).
12. The two block-D bitmaps at 0x20482002+572*band+0x384/+0x392 (0x200861c0/0x200861e0): skip or
    select-memory flags? And the 6 per-receiver bytes band_state_save copies to +0x42d of the same area.

## 16. Verification (skeptic pass)

An independent pass re-disassembled every cited address in E1.50 and v14 with its own capstone helper
(scratch `06-radio-core-verify/`), decoded the tables directly from `main.bin`, and located the band-plan
table in all 31 decoded official images. No emulator run was needed. Result: the structural claims hold;
several semantic details were wrong and are corrected in place above (each marked "verifier").

**Key claims checked**

| Claim | Verdict |
|---|---|
| Band struct 73 B = flags + VFO at +1 and +37, VFO entry 36 B (0x200e9fc4, 0x200e9b4c, 0x20084ec0, template period) | confirmed |
| VFO entry +0/+4/+5/+7/+8/+9/+10/+14 (CI-V `04`, `1A 06`, `16 42/43/5B`, `1B 00/01/02/07`, `0C`) | confirmed, except +6: polarity bit sense corrected (bit 1 = high nibble, TX by convention [I]) |
| Internal mode → CI-V table 0x202e8e40 | confirmed |
| 0x2047f032 bit3 selected / bit2 dualwatch / bit1 satellite = TX rx index (07 D2, 16 59, 16 5A, tx_request, tx_inhibited, 14 0A) | confirmed |
| Split/duplex forced off on SUB and in satellite | confirmed (split also off with 0x2047f031 bit 4) |
| MAIN/SUB same-band refusal (0x200ec19c from 0x200121a8) | overstated: conditional (MAIN only with Dualwatch on; skipped for DV mode 2 / sat-blank; also refuses on band-change-blocked) |
| Commit chain 0x200ead60 → 0x200ea7a8 → 0x200e9b4c; 0x200e98a0 → 0x200e9694; sets 0x204105fd bit6 and 0x204799dc+0x3b | confirmed (vfo_commit prototype corrected) |
| hwif_params_update / 60-byte RX blocks at 0x204799dc+0x4c0+60*rx; TX/DSP only when dirty | confirmed |
| No PLL/NCO arithmetic in main | not independently re-checked beyond hwif +4 = operating frequency in Hz; stays [I] |
| 9 plans × 3 bands × 4 slots, map 0x20308728, plan from region bits 1-4 | confirmed (all values in §4 table match) |
| Plan 0 = Japan | plausible, stays [I] |
| Region bit 5 / bit 7 select superset lists 0x203086a8 / 0x203086c4 | confirmed (bit clear → superset) |
| TX inhibit logic, 0x204811ef==3 user edges, stub 0x2002598c, bypass 0x2041061b | confirmed; tx_mode_permitted semantics corrected (returns 0 = exempt) |
| IC-7300 leftovers (60 m list, dTX stub, split-memory stub) | code confirmed; the 60 m rule is gated on **plan 1**, not a "region class"; "IC-7300" attribution is [I] |
| Memory record 53 B, offsets {0,0x1627,0x2c4e}, 107 per band | confirmed; bitmap 0x204103fc sense corrected (set = blank) |
| BSR 0x2047e745 + band*108 + reg*36 | confirmed |
| Per-(sat,band) 150-byte slots 0x20482002+sat*450+band*150 | confirmed (slot: band struct +0, 3 vm bytes +0x49, second band struct +0x4d) |
| Dial step table (24 pairs), 14 dial rows, ≥1 MHz handling | confirmed |
| Band plan 8 plans ≤1.10, plan 8 in 1.11, changed 1.13, identical 1.13-1.50 | confirmed in all 31 images |
| v14 patch sites and targets | all 24 instruction sites confirmed; core tables byte-identical |

**Random sample (functions)**, re-read and found as described: freq_to_bandslot, freq_to_band, tx_freq,
operating_freq, operating_freq_get, fine_1hz_flag_get, ts_index_set, nr_level_get, rf_power_limit_get,
rf_power_get, att_get, preamp_get, notch_pos_get, xfc_active, vfo_index_commit, region_is_plan0,
region_is_plan5_or_6, region_is_plan1, region_flag_bit7(_inv), bandplan_default_offset,
bandplan_init_band_struct_alt, bandplan_call_channel_template, mode_filter_group, is_sat_off_and_band23,
freq_add_signed, bandslot_to_band, channel_blank(_b), rx_band, vfo_edit_flag_set, band_slot_clamp,
freq_edge_segment, freq_in_list, bsr_band_of_freq, memch_is_split_record, dial_poll, fpga_queue_write
(74-entry check), freq_apply_duplex_for_tx (sign noted). **Wrong or overstated:** 0x20025658 (was
"per-band RF power accessor"; it is the CW Normal Side mode remap), region_class_is_1 and
region_feature_table_lookup (read the plan byte), memch_is_written / memch_written_set / _clear (bitmap
sense and location), tx_request (DV mode 2 does not refuse), frontend_flags_swap (only P.AMP bit swapped),
vfo_commit prototype.

**Tables sampled**: plan table 0x203087ac and default offsets 0x20308b0c, segment lists via 0x203086e0 /
0x20308704 and superset lists, region map 0x20308728, dial step table 0x202ea9e8 and dial rows 0x202ea9af,
CTCSS 0x2030eb5c / 0x202ea0b4, ΔF spans 0x2030bb44, mode groups 0x202e9d16 and props 0x202e9cf8, band
slots 0x2030eb44, 0x20308b78, 0x20308bc0 — all match the doc.

**Not checked** (left as written): J-image TX segment list layout (§10), the per-version CI-V changes in
§10 (taken from the fwdiff study), the hwif TX/DSP block contents, scan internals, the 0x20479a17 writer
count, v14 hook internals beyond 0x2040efbc and 0x2040eb3c.

<!-- synthesis-notes:start -->
## Synthesis notes (15, cross-study)

Added by the synthesis pass. See README.md for the whole-firmware view.

**Incoming cross-references**
- 02-interrupts-drivers: PA sensor ADC values (VDL/IDL/FORL/REFL/ALC) stored from 0x20479edc+0x5a..0x62; TX flag 0x20410a2a bit5.
- 04-civ: gateway-mode setters 0x2021b818/0x2021b834; "gw_band" 0x204114a0+5 (the band holding the DV gateway mode, not the TX band); frequency checks 0x200ec0e4/0x200ec19c/0x20025818.
- 05-settings-eeprom-cal: memory-channel body (0x25 + 0x10 name); destination class 0x204103ed; cal use in APC 0x20055084..0x200555d0 and 0x2007fccc; REF IN sync 0x20482df2/0x200c4f94.
- 07-audio-dsp: the parameter shadow 0x204799dc (+0x3b dirty; per-receiver stride 0x4e, 0x34 before J1.40); AF gate 0x20054dcc; mode class 0x200255d8.
- 08-hw-links-fpga-subcpu: per-rx flags 0x204799dc+0x582+0x46*rx drive P.AMP/ATT; power values +0x3e/+0x3f; frequency offset 0x204b7ba8.
- 13-v14-icap: TX delay line 0x20053550, gate 0x200f1b18, mode control 0x2006fbe8/0x2006fb74/0x2006c748.
- 14-misc-protection-power: tx_request 0x2006e65c, power sequence 0x2006a0c8.

**Open questions answered elsewhere**
- What sets 0x2041061b: the warm-restart dispatcher sets it to 1 for adjust mode (restart reason 1), and the MENU+EXIT power-on combination sets it to 5 (14 §4, §7). In adjust mode the TX band checks are therefore bypassed [C for the writes, I for intent].
- dv_special_mode 0x2047f2f8 values: 0 normal, 1 terminal, 2 access point, per band (09 §4, 04).
- The SCIF3 sub-CPU block: 08 §7 decodes the 19-byte block (MAIN/SUB frequencies in packed BCD Hz, TX bits). Frequency reaches the radio there, not through any FPGA receiver register.
- Satellite bit 0x2047f032 bit1: confirmed here and used the same way by v14's transverter code (13).
<!-- synthesis-notes:end -->
