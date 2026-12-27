# IC-9700 main CPU: FPGA, CPLD, sub CPU and RF control (E1.50, v14)

Study 08 of the firmware series. Subsystem: everything the main CPU (RZ/A1H) uses to drive the
radio's hardware outside the SoC: the CPLD on CS2, the serial control bus on port 10, the FPGA
register window on CS1 and its configuration, the "sub CPU" on SCIF3, the spectrum-scope data
path, TX/RX switching, metering, thermal protection and the fan.

Addresses are main-image addresses (E1.50, load 0x20005000, ARM) unless marked v14. Tags:
**[C]** confirmed (code read and/or seen on the emulator), **[I]** inferred, **[U]** unknown.
"Emulator" means the workstation QEMU build of 23 Nov, E1.50, English
seed, driven over CI-V on the USB port; the probe scripts are in the scratch directory named at
the end. No real radio was touched. Machine-readable list (private):
`private/ic9700/re/08-hw-links-fpga-subcpu.json` (173 functions, 40 data items).

## 1. Overview

```
                     +-------------------- RZ/A1H main CPU --------------------+
 CS2 0x08000000  <-->| CPLD (8-bit regs at even offsets 0..0xe)                 |
                     |   +0x2 nCONFIG / +0x8 FPGA status / +0xc data phase  --> FPGA configuration
                     |   +0xe chip select for the port-10 serial bus            |
 P10_12/13/15    --->| serial bus (clock / data / strobe), bit-banged by DMAC ch10 into PSR10
                     |   devices: 8-bit word (144/430 front ends), 16-bit word (1200 front
                     |   end, routing, power, mode filters), 12-channel 8-bit DAC (power, drive, fan, cal)
 CS1 0x04000000  <-->| FPGA register window 0x400-0x7ff (writes paced by MTU2 ch4 TGIC ISR,
                     |   reads as bus reads), scope units 0x800 / 0xc00 (DMAC ch1 reads)
 SCIF3 sync      <-->| "sub CPU": 19-byte control block out (MAIN/SUB frequency BCD, TX bits),
 P0_5,P5_3/4/5       |   52-byte status block back (versions, PA temperatures, flags)
 SPIBSC1         --->| IC331 serial flash: FPGA bitstream streamed while the CPLD clocks it
 ADC AN1-AN6     --->| Vd, Id, forward/reflected power, ALC
 RSPI0           <-->| DV DSP (study 09)
                     +----------------------------------------------------------+
```

Key results:
- **The sub CPU on SCIF3 is the RF controller.** Main sends it both receivers' frequencies in
  packed BCD Hz plus the TX state; a 10 kHz step inside one band touched nothing else in the
  receiver hardware (no FPGA register in 0x400-0x7ff, no port-10 word, no DAC) [C emulator].
  The only other change was the scope unit's centre frequency, which *is* an FPGA write
  (CS1 0x804) [C emulator; verifier wording]. A band change does move port-10 bits and DAC6. It returns its version strings, three PA temperatures (one per
  band; they drive the fan and the thermal protection) and status bits [C static].
- **The port-10 bus has three devices**: an 8-bit word for the 144 and 430 MHz front ends
  (preamp, attenuator, one more bit per band), a 16-bit word (1200 MHz front end, band routing,
  AF unmute, mode-dependent filters, power enables) and a **12-channel 8-bit serial DAC**
  (4-bit address + 8 data bits) carrying RF-power reference, TX drive, fan speed
  and calibration voltages [C code + emulator].
- **FPGA writes do not go by port 10** (correcting bring-up.md gate 17): they are queued in the
  shared HW job ring and stored to CS1 one per MTU2 ch4 compare-C interrupt (TGI4C, GIC 161 =
  0xa1) [C].
- **FPGA write handshake**: after each batch main bumps a 4-bit sequence in 0x73c; the FPGA
  echoes it in 0x7e8, and main computes no new register values until the echo matches
  [C static, confirmed by forcing it on the emulator]. The current emulator FPGA model reads
  0x7e8 as 0, so after the first batch it never updates the FPGA registers again (section 5.6).
- **The FPGA bitstream is not pushed by the CPU**: main issues one SPI READ at IC331 0x100000
  with chip select held, then lets the CPLD clock the data into the FPGA while it does 2500
  steps of unrelated initialisation [C static / I for the CPLD's role].
- Metering is on the main CPU's own ADC (Po, SWR, ALC, Vd, Id), temperature comes from the sub
  CPU, fan speed is a DAC channel driven from a 14-step thermal table [C static].
- **v14 does not patch any code in this subsystem**; its only nearby patches are the TX-delay
  hooks already documented in forum19 [C diff].

## 2. Call graph of the main paths

Power-up (from 0x2006b068, in this order; only this subsystem's calls listed) [C static]:
```
hw_gpio_init 0x20100608, cpld_init 0x20100c8c (cpld_reset_regs 0x20100c5c twice)
scif3_init 0x201047e0 -> subcpu_send_cmd1 0x201044cc ("FB 01 FE")
p10_dma_init 0x201026b8 -> p10_init_words 0x20102a18 (8-bit=0, 16-bit=0) -> p10_dac_init_all 0x20102acc
extpamp_state_reset 0x20102f04
CS2+2 |= 0x08 ; wait 100 ms
fpga_write_isr_init 0x200fc694
DV DSP start 0x2020c968 / 0x2020c67c / dvdsp_start_and_wait 0x20100dfc      (study 09)
fpga_configure 0x20101060 -> fpga_cfg_spibsc1_setup / fpga_cfg_flash_read_start / ... release
p10_word16_set_bit2_sync 0x20102870
0x20102134 (port-10 helper state), fpga_initial_load 0x200fed20
CS2+2 &= ~0x10
fpga_check_identity 0x200fcbb0 ("Icom"), fpga_read_version_a/b 0x200fcca8/0x200fcd00
scope_dma_init 0x201030b8, scope_init 0x2010335c
... subcpu_powerup_exchange 0x20104a58 (versions into the table at 0x204799dc)
```

Periodic, `hw_tick` 0x20101d48 -> `hw_tick_body` 0x20101cd4 [C static]:
```
0x2010149c (TX/RX state -> 0x204109e1..e3)        p10_frontend paths:
0x20105694 cpld0_outputs_update                    0x200ff1e4 p10_refresh_routing
0x200ff298 af_route_mute_update                     0x20102b98 p10_update_tick
0x200ff70c, 0x200fc234, 0x200ffbe0, 0x200ff900       0x20102f9c extpamp_monitor_tick
0x20102350, 0x200fee38 fpga_recompute_if_acked       0x20103ed0 scope_tick
0x2020b12c (DV DSP, unless 0x204103a3)              0x200ff8b0 / 0x200ff8f0 DAC6 / DAC7
0x20102998 p10_enqueue_pending                      0x200ffe14 rx_mute_tick
0x20104d98 subcpu_tick                              0x20105a9c io_detect_tick
tail: 0x201018bc hw_status_tick (ADC samples, FPGA read requests)
then 0x20103f78 scope_alternate_units
```

Job ring (one queue for all bus work) [C]:
```
fpga_write(val,addr) 0x200fc574 ----\
fpga_read_request(row) 0x200fc760 ---+--> ring 0x204b72c0 (74 x 12 B) --> hwq_run_next 0x201025b4
p10_enqueue_pending 0x20102998 -----/        type 0: p10_build_job -> CS2+0xe -> p10_dma_start
                                             type 1: enable IRQ 0xa1 -> fpga_write_isr 0x200fc62c
                                             type 2: fpga_read_batch 0x200fcb24 (bus reads)
completion: p10_dma_done_isr 0x20102660 (DMAINT10) or fpga_write_rearm 0x200fc5f4 -> hwq_run_next
```

## 3. CPLD registers (CS2, 0x08000000)

8-bit registers on even offsets (low byte lane of a 16-bit bus). Reset/initial value written by
`cpld_reset_regs`: +0 = 0x10, +2 = 0x10, others 0 [C].

| Off | Dir | Bit | Meaning | Where | Tag |
| --- | --- | --- | --- | --- | --- |
| +0x0 | W | 0, 1 | outputs set from computed state | 0x20105650 (in cpld0_outputs_update) | C/U meaning |
| | | 3 | DV DSP related (set/clear with DV mode) | 0x2020c8fc / 0x2020c918 | C/I |
| | | 4 | set at 0x201053d0 (then waits up to a timer while +4 bit 1 is high); 0x20105440 (from hw_tick) sets it when 0x204799dc+0x60 is 0 and clears it otherwise; both read +0x4 bit1 into 0x204799dc+0x54e | | C/U |
| | | 5 | DV DSP reset (and "DSP ready" cleared) | 0x2020c850 | I |
| | | 6 | set from a computed flag | 0x20101760 | U |
| +0x2 | W | 0 | FPGA nCONFIG (1 = released) | fpga_configure | C |
| | | 1 | set once, with interrupts re-enabled after | 0x2017f970 | U |
| | | 3 | set early in power-up, then 100 ms wait before FPGA/DSP start | 0x2006b148 | C/I power or reset release |
| | | 4 | set in the power-off paths (0x20068eb4, 0x200697dc, 0x2006be14), cleared after FPGA load (0x2006b180) | | C/I mute or hold |
| +0x4 | R | 0 | input, used with +0x44c setting | 0x200ff7e4 | U |
| | | 1 | input sampled after +0 bit4 release | 0x20105460 | U |
| | | 2, 3 | per-receiver input (rx0, rx1) sampled on MTU2 ch0 compare C/D every 0x1f40 counts | 0x200fbf3c / 0x200fbf80 | C/U meaning |
| +0x6 | R | 0-3 | inputs returned by cpld6_input(k=2,1,4,3) | 0x20105ae0 | C/U |
| | | 4, 5 | detect inputs n=0/1, with a 5000-tick hold | 0x20105a04 | C/U |
| +0x8 | R | 3 / 4 / 5 | FPGA INIT_DONE / nSTATUS / CONF_DONE | fpga_configure | C |
| | | 1, 2 | inputs | 0x200ff930 | U |
| +0xa | R | 0 | input used by DV code (0x2041143c) | 0x20210e4c | U |
| | | 1 | DV DSP request line | 0x2020e2c8 | C |
| +0xc | W | 6 | FPGA configuration data phase (CPLD passes the flash data / clock) | 0x20101158 | C/I |
| | | 7 | set at FPGA configuration start, cleared later | 0x20100e18 / 0x2005bf70 | C/U |
| +0xe | W | 0-2 | port-10 bus chip select: 0x02 8-bit word, 0x01 16-bit word, 0x04 DAC; 0 when idle | hwq_run_next, p10_dma_done_isr | C |

## 4. Port-10 serial bus

### 4.1 Waveform [C static + emulator]
`p10_encode_word` writes 32-bit words for PSR10 (upper half = mask, lower = value):
per bit, MSB first: `mask 0x3000, data on bit 13, bit 12 low`, then `0x10001000` (bit 12 high);
after the last bit `0x30000000`, `0x80008000` (bit 15 high), `0x80000000`. So **P10_12 is the
clock (data valid on its rising edge), P10_13 data, P10_15 the latch strobe**; 2n+3 words per
n-bit word. These are the MCK/MDAT/MSTB nets the audio notes mention. DMAC ch10 (CHCFG
0x00222162, 32-bit words, fixed destination 0xFCFE3128 = PSR10, DMARS5 low 0x4b) moves the
words, paced by MTU2 ch2 (TCNT_2 cleared, TSTR bit 2 started; DMARS 0x4b taken to be that
timer's request [I]); the job ends on DMAINT10 (GIC 0x33),
which stops the timer, zeroes CS2+0xe and starts the next job. The chip select (CS2+0xe) is set
before the DMA starts, so the CPLD routes the strobe to one device.

### 4.2 The three devices

**Device "8-bit" (select 0x02): 144 and 430 MHz front ends** [C emulator for PAMP/ATT]

| Bits | Band | Meaning (emulator, MAIN 145 / SUB 433) |
| --- | --- | --- |
| 2 | 144 | P.AMP on (`16 02 01`), cleared while that band transmits (statically the band's whole code goes to 0, so ATT and the B bit clear too; only the P.AMP case was seen) |
| 3 | 144 | front-end code bit "2" (see below); watched by the ext-preamp monitor |
| 4 | 144 | ATT on (`11 10`); P.AMP bit drops with it |
| 5 | 430 | P.AMP on |
| 6 | 430 | code bit "2" |
| 7 | 430 | ATT on |
| 0, 1 | - | never set by the code found |

Seen: idle 0x24, MAIN ATT 0x30, MAIN P.AMP off 0x20, SUB P.AMP off 0x00, SUB ATT 0x80,
TX on 144 0x20.

The per-band code is computed by `p10_frontend_compute` 0x20102d2c from three flags per
receiver at 0x204799dc+0x582+0x46*rx (+0x23, +0x24, +0x25 = absolute +0x5a5..+0x5a7):
code 1 = flag A only, 2 = B only, 3 = C only, 4 = A+B, 5 = C+B, 0 = none or band transmitting
or band unused. Tables: 144 `0x203137bc` (0,04,08,10,0C,18), 430 `0x203137c2` (0,20,40,80,60,C0),
1200 `0x203137c8` (u16, indexed directly by code 0-5: 2000,1000,6000,A000,5000,E000; the
verifier corrected an off-by-one in the original list). So on all three bands flag A = P.AMP and
flag C = ATT [C emulator]: for 1200 bit 12 = P.AMP, bit 15 = ATT, bit 14 = B, and bit 13 is set
whenever P.AMP is off (code 0, 2, 3, 5); flag B is the bit the ext-preamp monitor watches (section 4.4), probably the
external preamp DC feed [I].

**Device "16-bit" (select 0x01)** [C emulator unless marked]

| Bits | Meaning |
| --- | --- |
| 0-4 | cleared together at power-off (`p10_word16_clear_power_sync`); bit 2 set at power-up after the FPGA loads (`p10_word16_set_bit2_sync`); bits 0,1,3,4 stay 0 in every state seen (enables) [C static / I] |
| 5 | AF unmute of the operating receiver (`af_route_mute_update`): 1 in SSB/CW/AM, 0 in FM (no signal; that this is the squelch state is I), 0 in TX [C emulator / I name] |
| 6, 7 | mode filter select: SSB none, AM bit 6, FM bit 7, CW and RTTY bits 7+5 [C emulator; I: analogue IF/AF filter or path select] |
| 8 | = setting +0x545 bit 2 while the P1_6 detect input is active (`p10_bit8_update`) [C/U] |
| 9, 10, 11 | band-combination routing from table 0x20313788 by MAIN/SUB band pair (9 entries), the TX band's bit dropped; idle 145/433 = bits 9,10; TX clears bit 9 [C] |
| 12-15 | 1200 MHz front end, codes as above, bits 12-13 applied after a short delay (`p10_update_tick`, counter 0x204b80ca+7 >= 4): MAIN on 1295 P.AMP on 0x1000, P.AMP off 0x2000, ATT 0xA000; band unused 0x2000; TX on 1200 0x2000 [C emulator] |

Seen: idle 0x2687 (FM) / 0x2627 (USB); TX USB on 144 0x2407; TX FM 0x2487; MAIN 1295
0x1627.

**Device "DAC" (select 0x04): 12 channels x 8 bits.** Each frame is 12 bits: a 4-bit channel
address, sent as the bit-reverse of (ch+1), then the value [C static]. That is the framing of a
Renesas R2A20169SA (IC2851), a 12-channel serial DAC [C: service manual S-15513XZ; the earlier "M62364-class" guess was wrong; channel->net roles still [I], recheck vs SM Ao1-12]. Shadow 0x204b763e+ch, dirty mask
0x204b763c; `dac_set` 0x200ff0f8.

| Ch | Source | Seen | Meaning |
| --- | --- | --- | --- |
| 0-5 | 0x204799dc+0x573..+0x578 (ch0 573, ch1 574, ch2 575, ch3 576, ch4 577, ch5 578) | 0 | calibration/bias voltages, probably two per band [I] |
| 6 | +0x3e | 144 FM/USB 100 %: 0x78, 50 %: 0x50, ~15 %: 0x20; AM 0x3a; 1295 MHz: 0x6b | RF power reference (APC) [C emulator / I name] |
| 7 | +0x3f | RX 0 (all modes); TX 144 100 %: 0x64, 50 %: 0x58, low: 0x4b; TX 1200: 0x61 | TX drive / bias level, TX only [C emulator for USB and FM TX / I name; CW and AM TX were not keyed in any probe] |
| 8 | +0x579 | 0xa8 | calibration [I] |
| 9 | +0x541 | 0 (cold) | **fan speed**, from the thermal table (section 9.3) [C static] |
| 10, 11 | +0x56c, +0x56d | 0x7f, 0x7f | calibration (mid-scale) [I] |

### 4.3 Job words and state (0x204109b8) [C]
- `+0x00` queue active, `+0x02` DMA busy, `+0x0a` waveform word count, `+0x10` pending job word
  (bit 0 send 8-bit, bit 1 send 16-bit, bits 16-27 DAC channel mask), `+0x14` 8-bit desired,
  `+0x16` 16-bit desired, `+0x18`/`+0x1a` last sent, `+0x1e..0x20` ext-preamp state per band,
  `+0x25..0x28` four "refresh" flags (0x204109dd..e0) that force recomputation (set on
  power-up, on detect events, by +0x3b), `+0x29` TX/RX state bits (bit 4 = transmitting).
- One job carries one device; a DAC job sends one 12-bit frame per dirty channel.

### 4.4 External-preamp monitor (`extpamp_monitor_tick` 0x20102f9c) [C mechanism, I meaning]
For each receiver's band, when the band's "B" bit (144 bit 3, 430 bit 6, 1200 bit 14) turns on,
a state machine starts: state 1 waits 0x19 ticks, state 2 watches the sub CPU's per-band flag
(reply byte 0x33 bit 4+band, stored at 0x204799dc+0x490+band); while that flag is set, state 3
counts 0x0a ticks and then sets 0x204799dc+0x57f+band = 1 and stops. That reads as "DC fed to an
external preamp, then over-current detected by the sub CPU -> fault" [I].

## 5. FPGA (Cyclone V) on CS1

### 5.1 Configuration (`fpga_configure` 0x20101060) [C static]
State machine, step counter 0x20410a22 (gives up at 30 ticks):
1. wait CS2+8 bit 4 (nSTATUS) high, then CS2+2 bit 0 (nCONFIG) low;
2. wait nSTATUS low, then: SPIBSC1 set-up (`fpga_cfg_spibsc1_setup`: STBCR9 clock on, P2_0/1/4/5
   to SPIBSC1, CMNCR 0x81fff368), **one SPI-mode READ: SMCMR 0x030000 (command 0x03),
   SMADR 0x100000, SMENR 0x4700, SMCR 0x101 (SSL kept asserted)** (`fpga_cfg_flash_read_start`),
   then P2_4 is taken out of SPIBSC1 (PMC2/PM2 bit 4 cleared), driven low then high through PSR2,
   and left as an input (PM2 bit 4 set); then nCONFIG high. SMENR 0x4700 enables command and
   24-bit address but **no data phase** (SPIDE = 0), so the CPU never reads the bitstream itself
   [C verifier; P2_4's role U];
3. wait nSTATUS high, set CS2+0xc bit 6 (data phase);
4. loop until CS2+8 bit 5 (CONF_DONE): each pass runs one of 2500 steps of an unrelated
   initialisation (0x202362c8(i), which posts records 0x0c2675c0+71*i to a queue); afterwards
   clear bit 6 and wait 1 s;
5. wait CS2+8 bit 3 (INIT_DONE); then release SPIBSC1 and nCONFIG high; finish the 2500 steps.

So the bitstream (IC331 0x100000, the 8 MB compressed .rbf in dsp-fpga-images.md) flows from
the flash to the FPGA while the CPLD's data phase is on; the CPU only addresses the flash [C],
and the CPLD presumably generates DCLK and routes the flash output to DATA0 [I]. bring-up.md's
"stream 2500 chunks" is the unrelated work done while waiting.

### 5.2 Write path [C]
`fpga_write(val, addr)` 0x200fc574 queues a type-1 job. `hwq_run_next` enables IRQ 0xa1 (MTU2
ch4 compare C); each interrupt (`fpga_write_isr` 0x200fc62c) pops one job, stores the 32-bit
value, and re-arms the compare 0x460 counts later (`fpga_write_rearm`: TGRC_4 = TCNT_4 + 0x460,
TSR_4 bit 2 cleared). The channel is **MTU2 ch4, compare C** (registers 0xFCFF0209 TIER_4,
0xFCFF0212 TCNT_4, 0xFCFF0228 TGRC_4, 0xFCFF022D TSR_4; GIC 161 = TGI4C), not ch3 as first
written [C verifier]. The ISR does not check the job type: it relies on `hwq_run_next` enabling
IRQ 0xa1 only when the ring tail is a type-1 job. Registers are kept
as two shadows indexed by (addr - 0x04000400): **desired 0x204b6a9c** and **sent 0x204b6e9c**
(initialised to 0xffffffff, so every register is written once); `fpga_flush_*` functions write
only registers whose desired value differs from the sent one, and set 0x204b6a8a+0x10 (batch
dirty).

### 5.3 Commit/acknowledge handshake [C]
`fpga_commit_seq` 0x200fd3ac: if a batch was written, 0x73c = (old & 0xf) + 1. The FPGA reports
the last applied value in the low nibble of 0x7e8. `fpga_recompute_if_acked` 0x200fee38 and
`fpga_read_batch` (for ids < 16) do nothing until `0x7e8 & 0xf == sent(0x73c) & 0xf`.
`fpga_recompute_if_acked` is additionally gated by the refresh flag 0x204109de (cleared when it
runs), and calls `fpga_calc_738` before either gate, which is why 0x738 still changes on the
emulator; `fpga_set_rx_af_enable` also writes 0x738 directly. The sequence is (old & 0xf) + 1,
so after 0x0f it writes 0x10 (nibble 0) [C verifier].

### 5.4 Read path [C]
`fpga_read_request(row)` 0x200fc760 queues a type-2 job; `fpga_read_batch` reads id 15 (0x7e8)
first, then each id of the row's mask (table 0x20313691, **9 rows** (0-8) x 21 bytes; the bytes
after row 8 are not 0/1 masks and no caller passes a row above 5 from `hw_status_tick` [C verifier]). Reads are plain
32-bit bus reads into the readback shadow 0x204b68f4 + 0x84*group (+0x80 valid, +0x81 flag).

| Id | Address | Shadow | Row(s) | Use |
| --- | --- | --- | --- | --- |
| 0 / 6 | 0x740 / 0x780 | +0x00 | 0,1 / 2,3 | rx status [U] |
| 1 / 7 | 0x744 / 0x784 | +0x04 | 0,1 / 2,3 | rx status, cleared unless 0x204b6e9c+0x100g bit 22 [U] |
| 2 / 8 | 0x74c / 0x78c | +0x0c | 0 / 2 | bits 8-15 a counter: each step pushes the low byte into FIFO 0x204b729c (`fpga_event_push`, at most 9) [C/U meaning] |
| 3 / 9 | 0x748 / 0x788 | +0x08 | 0 / 2 | sets flag +0x81 [C/U] |
| 4 / 10 | 0x750 / 0x790 | +0x10 | 1 / 3 | when 0x204799dc+0x3c == 1: bits 0-7, 8, 10, 9 to 0x204b6a80+5*rx (pairs with writes to 0x4e0/0x4e4) [C/U] |
| 5 / 11 | 0x754 / 0x794 | +0x14 | 0 / 2 | [U] |
| 12, 13 | 0x7c0, 0x7c4 | | 4 | read in a start-up loop at 0x200065f0 [U] |
| 14 | 0x7e0 | | 5 | [U] |
| 15 | 0x7e8 | | always | commit echo (low nibble) |
| 16 | 0x7ec | | 6 | "Icom" identity |
| 17, 18 | 0x7f0, 0x7f4 | | 7 | version -> table +0x10 (two 6-char fields) |
| 19, 20 | 0x7f8, 0x7fc | | 8 | second version pair -> table +0x1d |

`hw_status_tick` requests, every pass: row 1 and row 3 when either 0x204b6a80+1/+2 is set
(the id 4/10 status path), otherwise rows 0 and 2; then row 4, and row 5 when
0x204799dc+0x4a7 is set [C].

### 5.5 Register map (writes)
Per-receiver block at 0x400 + 0x100*rx (rx 0 = MAIN, 1 = SUB), second per-receiver block at
0x680 + 0x40*rx, common block 0x600-0x73c. Values from the emulator with the handshake
forced (section 5.6), MAIN 145 MHz / SUB 433 MHz FM unless stated.

| Reg | Writer | Idle | Behaviour seen | Tag |
| --- | --- | --- | --- | --- |
| 0x400 (+0x100rx) | fpga_calc_rx_ctrl / fpga_flush_rx_ctrl | 0x400100 | bit 14 NB on; bit 21 CW; bit 22 receiver idle, bit 23 receiver transmitting (TX: 0x800100); bit 9 a one-shot that also triggers a receiver mute | C emulator / I names |
| 0x404 | fpga_calc_rx_dsp | 0x8000 | bit 15 set when this receiver is the TX band and not CW (moves to 0x504 in satellite mode); DV adds bits 16-17 (0x38000) | C |
| 0x420 | | 0 | CW 0x1da8; satellite mode bit 15 | C/U |
| 0x440 | | FM 0x80270000 | USB 0x414c006c, LSB 0x614c006c, CW 0x800a0078, AM 0x00c80078, DV 0x80170000: demodulator / filter configuration (bits 29-30 sideband) | C/I |
| 0x444 | | 0xc00 | bits 8-12 mode: USB 0, LSB 1, CW 2, AM 0xa, FM 0xc, DV 0x10 | C |
| 0x448 | | 0xff00 | bits 8-15 RF gain (0xff max, 0x80 at 50 %); bits 0-7 per mode/band: FM 0, USB 0x0c (0x07 on 1295 MHz and for MAIN in satellite mode), CW 3, AM 0x0b | C/I |
| 0x44c | | 0x78080 | | U |
| 0x450 | fpga_calc_reg450 | 0 | | U |
| 0x454 | | 0x4b3c | 0x8e0a with ATT on or P.AMP off: front-end gain compensation (S-meter / AGC reference) | C/I |
| 0x480 | | 0x80000000 | | U |
| 0x488 | | 0x80020000 | | U |
| 0x484, 0x48c, 0x490 | | 0 | | U |
| 0x4e0, 0x4e4 | fpga_flush_rx_block | - | written only when 0x204799dc+0x3c == 1 (a special mode, possibly adjustment) from +0x49a.. fields | C/U |
| 0x680 (+0x40rx) | | 0 | | U |
| 0x684 | | 0x42000001 | | U |
| 0x688, 0x68c | | 0x10000064 | bit 27 set while transmitting (MAIN block only) | C |
| 0x690 / 0x694 | | 4 / 0x808000 | | U |
| 0x698-0x6a0 | | 0 | | U |
| 0x600 | fpga_flush_600 | 6 | TX 0x1800010; bits 4 and 24 cleared by fpga_clear_600_bits | C |
| 0x604, 0x614, 0x618, 0x648 | fpga_flush_common | 0 | | U |
| 0x610 | | 0xff | | U |
| 0x620 | | 0x10c0003 | bits 16-23 TX-band mode (same codes as 0x444) | C |
| 0x640 / 0x644 | | 0x505 / 0x3c20 | | U |
| 0x700 | | 0x2b2b00 | | U |
| 0x704 | | 0 | TX 0x640080 (0x64 = 100 at full power) | C/I |
| 0x738 | fpga_set_rx_af_enable, fpga_calc_738 | | one byte per receiver: bit 0 AF enabled (0 in FM with no signal and in TX; squelch as the cause is I), bit 1 from +0x4d5 (+0x3c*rx); SUB byte set in satellite mode (0x101) | C values / I meaning |
| 0x73c | fpga_commit_seq | | commit sequence nibble | C |

The receiver frequency is **not** in any FPGA receiver register (0x400-0x7ff): a 10 kHz step
changed only the sub CPU block and the scope unit's centre register 0x804 [C emulator]. Mode, filter-independent demodulator settings, NB, RF gain, the
front-end gain compensation and TX state are. Filter width (FIL1-3), AGC, NR, notch and PBT
changed nothing in the hardware shadows, so those run elsewhere (study 07) [C emulator].

### 5.6 Emulator gap (for hw/ic9700_fpga.c)
The model returns 0 for 0x7e8. Main writes 0x73c = 1 after the first batch, so the ack never
matches and the register file stays as first written: in a normal emulator run only 0x738,
0x73c and a handful of registers ever change [C emulator]. Making 0x7e8's low nibble follow the
last value written to 0x73c lets main update the FPGA as on the radio. The probe here forced
it by zeroing the 0x73c shadows through the gdb stub before each step.

## 6. Spectrum scope pipeline [C static + emulator; builds on calib/scope agents and the model]
- Settings (scope struct 0x204799dc + 0x1f4*unit) -> `scope_build_params` 0x201034a0 -> unit
  table 0x204b7fbc + 40n -> desired regs 0x204b7bc0 + 16n -> `scope_flush_unit` 0x2010328c
  writes changed 0x800/0xc00 + 0..0xc by `fpga_write`.
- `+0x0` flags: bit 1 hold, bits 3-4 sweep speed (`27 1A 00 02` sets bit 4), bit 5 const,
  bit 30 satellite mode, bit 31 transmitting (TX 0x80000030) [C emulator]. Scope off: 0x2.
- `+0x4` centre frequency in Hz (SSB adds +-1500); fixed mode: centre of the fixed edges
  (144.250 MHz for 144.000-144.500) [C emulator].
- `+0x8` full span in 100 Hz (+-25 kHz 0x1f4, +-5 kHz 0x64; fixed 500 kHz 0x1388; off 0x32).
- `+0xc` bits 0-3 request number, bits 8-11 settings generation (byte +0x26 of the unit table).
- `scope_poll_start_dma` 0x20103134 waits until status +0x10 echoes both nibbles, then DMAC ch1
  copies 0x1dc bytes from unit+0x40 to 0x204b7c00; `scope_dma_done_isr` 0x20103098 ->
  `scope_trace_convert` 0x20103eec adds REF/5-80, clamps to 0..0xa0 (the CI-V waveform scale),
  and the next request is issued. MAIN and SUB units alternate (`scope_alternate_units`).
  The waterfall is drawn from the same converted trace (UI side, study 03).

## 7. Sub CPU on SCIF3

### 7.1 Physical link and handshake [C static]
SCIF3 in clock-synchronous mode, TX by DMAC ch15 (0xE82005C0..), RX by the RXI interrupt.
Lines: P0_5 ready (sub -> main), P5_5 request (main -> sub, low = request), P5_4 = RxD3, used
as "reply waiting" (low) while idle, P5_3 = TxD3, switched to GPIO and driven low to say "send
now". `subcpu_send` 0x201042ec: link state 1, 0.4 ms, wait P0_5 high (or 32 ms first time),
drop P5_5, wait P0_5 low, pins to SCIF, DMA the frame, MTU2 compare timeout (0x80 counts per
byte, IRQ 0x9f, `subcpu_link_timeout_isr`) which waits TEND and raises P5_3/P5_5. Receive:
`subcpu_receive_start` (link state 2) pins to SCIF, P5_3 low, timeout 0x640 counts;
`subcpu_rx_isr` 0x201045c8 parses until FE, then P5_3 high, state 0. Power-off waits for state
0 (`subcpu_link_busy` 0x20104228, seen from 0x20068f54).

### 7.2 Frames [C static]
| Type | Bytes | Use |
| --- | --- | --- |
| 0 | FB 01 FE | sent once at power-up (`subcpu_send_cmd1`) [meaning I: start/ hello] |
| 1 | FB 02 FE | built by `subcpu_send_cmd2`, no static caller [U] |
| 2 | FC off data.. FE | write `data` into the sub CPU's block at `off` (off + n <= 0x13) |
| reply | FC off data.. FE | the sub CPU's block, stored at 0x204b8082 + off (<= 0x34 bytes) |
Escape: a data byte 0xFB..0xFF is sent as FF, byte - 0xF0 (receiver accepts FF 0B..0F) [C].
Main never needs to escape its own block (BCD and small flags) [C].
Partial updates: `subcpu_tick` builds the desired block and `diff_span` 0x20108880 finds the
first and last changed byte; only that span is sent [C]. Hence `05 01 01` at key-down = offset
5, two bytes.

### 7.3 Main -> sub CPU block (19 bytes, sent copy 0x204b806f) [C static + emulator]
| Off | Content |
| --- | --- |
| 0x00-0x04 | MAIN frequency, packed BCD Hz, 10 digits, MSB first (`bcd_encode`); value = 0x204799dc+0x4c4 + offset 0x204b7ba8 (signed, e.g. RIT/transverter-related) [C emulator: 145.000000 -> 01 45 00 00 00] |
| 0x05 | bit 0: MAIN transmitting (TX band = MAIN and 0x204109e1 bit 4) |
| 0x06 | bit 0 TX (0x204109e1 bit 4); bit 1 = 0x204109e2+txband; bit 5 periodic refresh request (every 50 ticks, cleared after a successful send); bits 2-6 set during the two power-up sends |
| 0x07-0x0b | SUB frequency, BCD (0x204799dc+0x500 + 0x204b7ba8[3]) [C emulator: 433.000000; in satellite mode MAIN 435.9 / SUB 145.9] |
| 0x0c | bit 0 SUB transmitting, bit 4 = 0x204799dc+0x51 (SUB receiver on; 1 normally) |
| 0x0d-0x12 | 04 40 04 40 04 40 from power-up, never changed [U: three per-band 16-bit values] |

Transmit (`1C 00 01`): `05 01 01`; receive: `05 00 00` [C emulator, every band]. A frequency
change sends only bytes 0-4 or 7-11 [C emulator].

### 7.4 Sub CPU -> main block (52 bytes, 0x204b8082) [C static]
| Off | Use |
| --- | --- |
| 0x00-0x02 | -> 0x20479e40 (0x204799dc+0x464) [U] |
| 0x03-0x08 | version "X.YY-ZZZ" -> table +0 (must be "2.10-E00" in E1.50) |
| 0x09-0x0e | version -> table +8 (must not be a placeholder) |
| 0x0f-0x26 | 24 bytes -> 0x20479e44 [U] |
| 0x27-0x32 | six 14-bit values, 7 bits per byte (hi, lo) -> 0x204799dc+0x484..0x48e: values 0-2 unused by main [I], **values 3-5 PA temperature 144/430/1200** (`pa_temp_raw` 0x20099e2c) [C static / I unit] |
| 0x33 | bits 4,5,6 per-band flag (+0x490..0x492, ext-preamp monitor); NOT bit 0 -> +0x493, NOT bit 1 -> +0x494: two active-low inputs that feed the PTT logic (section 8) |

These are decoded at the start of every `subcpu_tick` [C].

## 8. TX/RX switching
PTT sources [C static, I for which jack]: `ptt_inputs_hw` 0x20053480 builds 0x204101d1: bit 7 =
sub CPU input +0x494 (reply 0x33 bit 1, active low), bit 6 = +0x493 (bit 0) when setting
0x204811ab+0x4e1 allows it, optional front-unit register bits (0x2047a03c+0x11 bits 6/7, when
+0x4e2), bit 5 = +0x54b (a CS2+6 input chosen by +0x453). `ptt_inputs_merge` 0x20053388 swaps
or combines them per settings +0x4e0/+0x4e1. These are the external SEND/PTT inputs (ACC and
DATA jacks are the natural candidates) [I].

`tx_sequencer_2ms` 0x20053538 (forum19): PTT in = 0x204105fa bit 4, delay line, out = bits 0/1.
The hardware effects of key-down, in the order the firmware emits them [C emulator, forum19
timings]:
1. SCIF3 `FC 05 01 01 FE` (sub CPU: TX), within ~2 ms;
2. port-10: 8-bit word drops the TX band's P.AMP bit; 16-bit word drops bit 5 (AF) and bit 9
   (band routing), 1200 bits to 0x2000 when TX is on 1200; DAC7 to the drive value;
3. FPGA: 0x400 bit 23 (and 0x404/0x620 as set up), 0x600 0x1800010, 0x688/0x68c bit 27,
   0x704 0x640080, 0x738 bit 0 cleared (receiver muted); the scope unit +0x0 bit 31.
Key-up reverses them; SCIF3 `05 00 00` comes after the delay line has run out. Which of these
the delay holds back on the radio is still open (forum19's point) [U].

## 9. Metering, protection, fan

### 9.1 ADC (RZ/A1H ADC at 0xE8005800) [C static]
`adc_start` 0x200fb994: ADC clock on, P1 pins (mask 0x5e00) to analogue, ADCSR 0x20bf (start,
scan AN0-AN7 continuously). `hw_status_tick` samples:

| Store (0x204799dc+) | Source | When | Meter |
| --- | --- | --- | --- |
| +0x55a | ADDRD (AN3) >> 6 | TX only (0x20410a2a bit 5) | forward power (Po, SWR) |
| +0x55c | ADDRE (AN4) >> 6 | TX only | reflected power (SWR) |
| +0x55e | ADDRG (AN6) >> 6 | TX only | ALC |
| +0x560 | ADDRC (AN2) >> 4 | always | Id (drain current) |
| +0x562 | ADDRB (AN1) >> 6 | always | Vd (supply voltage) |
| +0x564 | not ADC | - | COMP (from the audio DSP side) [I] |

Note on study 14 (14-misc-protection-power.md section 6), which maps these channels from the
service manual's net names: it has 0x2009a6b8 as VD and +0x62 (AN1) as TEMP. The code says
otherwise [C static]: +0x55a/+0x55c/+0x55e are only sampled while transmitting and are zero in
receive; `swr_calc` takes +0x55a as the forward value (returns 0 while it is below 0x14) and
+0x55c as the reflected one; +0x55e uses the ALC calibration items; AN1 (+0x562) is sampled
always and is meter 4 (CI-V 15 15, Vd). TEMP is a separate display value: the meter-display
builder 0x20099f84 runs `pa_temp_hyst` (the hottest of the three PA temperatures **reported by
the sub CPU**) through a 3-point table at 0x2030a5fc, next to `vd_hyst` (AN1) through
0x2030a5f0. 0x200551d4 (which study 14 calls temp_meter_render) reads AN1 for the power
control code (VD APC) [I].

### 9.2 Meter conversion [C static, I for the order]
`meter_get(idx)` uses the table 0x2030a70c: 0 Po (`meter_po`, peak-held fwd, per-band
calibration from settings block 0x20482d23, 5-point table), 1 SWR (`swr_calc`: 0 below fwd
0x14, ratio clamp 0x3ff, then a 10-point table), 2 ALC (2-point calibration), 3 COMP (6 pts),
4 Vd (3 pts), 5 Id (peak-held, 5 pts). The order matches CI-V 15 11..15 16. `lerp_table`
0x20108794 does all the interpolation. `meter_tick` 0x2009a730 runs the peak hold and every
fifth call latches the peaks and runs the thermal check.

### 9.3 Thermal protection and fan [C static, I for the effects]
`thermal_fan_protect_tick` 0x20053ee8: each band's PA temperature (sub CPU) is mapped to a step
0..13 through a per-band threshold table (0x202ed8c8; raw thresholds rise from 138 to 1023,
with hysteresis on the way down). The hottest band's step indexes 0x202ed91c
(3 bytes per step): byte 0 is interpolated into **DAC9 = fan drive** (0 at steps 0-1, about
53..124 from step 2 up; 0x35 held at step 1 in one mode), byte 1 a fan mode. Byte 2 is read
with a **different band's step**: the band at 0x20410644[bit 1 of 0x2047f032] (one receiver's
band, probably the TX/operating one [I]), not the hottest [C verifier]. Its low 2 bits give
bit 5 and bits 2-3 give bit 3 (value 2 = leave unchanged); it carries two protection bits into
0x204105fb: bit 5 from step 11 (raw ~706) and bit 3 from step 12 (raw
~772), each with one step of hysteresis; bit 3 also calls 0x2021b68c/0x2006e65c (TX limiting
or stop) [I]. A change sets 0x204799dc+0x3b, which raises all hardware refresh flags.
`pa_temp_hyst` (+-9) and `vd_hyst` (+-0x31) smooth the displayed values.
High SWR: `swr_calc` feeds the meter; no separate SWR fold-back was found in this subsystem
[U, cross-ref 14]. `dac_power_ref_zero_now` 0x200ff8c0 (DAC6 = 0 at once) has no static caller
and is probably a protection hook [I].

## 10. External connectors (what this subsystem sees)
- Two active-low inputs reported by the sub CPU (reply 0x33 bits 0/1) feed PTT (section 8)
  [C static / I jack].
- CS2+6 bits 0-5, +4 bits 0-3, +8 bits 1-2, +0xa bit 0: inputs through the CPLD; the code reads
  them but their jacks are not identified [U]. CS2+4 bits 2/3 are sampled per receiver on a
  timer, which suits a keyed input or a tone-detect line [U].
- P1_6 (active low, debounced 50 ticks) is a detect input whose arrival re-initialises all
  hardware and drives P8_12 (`p1_6_detect_update`) [C/U what is detected].
- KEY/paddle and the CW keyer are not in this subsystem's code [U; cross-ref 12].

## 11. Functions
E1.50 unless noted. Full list (with prototypes) in the private JSON.

| Address | Name | Role | Tag |
| --- | --- | --- | --- |
| 0x201023a8 | p10_dma_start | program/start DMAC ch10 + MTU2 ch2 | C |
| 0x20102468 | p10_encode_word | bit-bang waveform for one word | C |
| 0x201024cc | p10_build_job | build job, return device select | C |
| 0x201025b4 | hwq_run_next | run HW job ring head | C |
| 0x20102660 | p10_dma_done_isr | DMAINT10 completion | C |
| 0x201026b8 | p10_dma_init | ch10 / ISR set-up | C |
| 0x2010273c | p10_band_change_mute | mute on band change | I |
| 0x201027a0 | p10_frontend_change_mute | mute on front-end change | I |
| 0x2010285c | p10_band_cache_reset | force band-change detection | C |
| 0x20102870 | p10_word16_set_bit2_sync | power-up enable | C |
| 0x201028fc | p10_word16_clear_power_sync | power-off | C |
| 0x20102998 | p10_enqueue_pending | queue pending word | C |
| 0x20102a18 | p10_init_words | zero both words | C |
| 0x20102acc | p10_dac_init_all | zero all DACs | C |
| 0x20102b98 | p10_update_tick | delayed bits, enqueue | C |
| 0x20102d2c | p10_frontend_compute | per-band front-end codes | C |
| 0x20102f04 | extpamp_state_reset | | C |
| 0x20102f1c | sub_band_status_flag | sub-CPU per-band flag | C |
| 0x20102f58 | p10_band_ext_bit | band "B" bit | C |
| 0x20102f9c | extpamp_monitor_tick | ext-preamp fault monitor | I |
| 0x200ff0f8 | dac_set | set DAC channel | C |
| 0x200ff128 | dac_set_ch10_11 | | C |
| 0x200ff14c | dac_set_fan | DAC9 | C |
| 0x200ff15c | dac_set_ch0_5 | | C |
| 0x200ff1b0 | dac_set_ch8 | | C |
| 0x200ff8b0 | dac_set_power_ref | DAC6 | C |
| 0x200ff8c0 | dac_power_ref_zero_now | DAC6 = 0 now | I |
| 0x200ff8f0 | dac_set_drive | DAC7 | C |
| 0x200ff1e4 | p10_refresh_routing | | C |
| 0x200fef94 | p10_band_combo_bits | bits 9-11 | C |
| 0x200ff0c4 | p10_bit8_update | bit 8 | C |
| 0x200ff298 | af_route_mute_update | AF mute logic | I |
| 0x200fc574 | fpga_write | queue a write | C |
| 0x200fc5e4 | fpga_write_exec | store | C |
| 0x200fc5f4 | fpga_write_rearm | MTU2 ch4 TGRC_4 = TCNT_4 + 0x460 | C |
| 0x200fc62c | fpga_write_isr | IRQ 0xa1 | C |
| 0x200fc694 | fpga_write_isr_init | | C |
| 0x200fc6fc | fpga_ack_matches | 0x7e8 vs 0x73c | C |
| 0x200fc728 | fpga_read_row_mask | | C |
| 0x200fc760 | fpga_read_request | | C |
| 0x200fc814 | fpga_read_reg | | C |
| 0x200fcb24 | fpga_read_batch | | C |
| 0x200fcbb0 | fpga_check_identity | "Icom" | C |
| 0x200fcc18 | fpga_present | | C |
| 0x200fcc24 | fpga_format_version | | C |
| 0x200fcc78 | version_slot_clear | | C |
| 0x200fcca8 | fpga_read_version_a | | C |
| 0x200fcd00 | fpga_read_version_b | | C |
| 0x200fcd58 | fpga_flush_rx_ctrl | 0x400 | C |
| 0x200fce44 | fpga_flush_738 | | C |
| 0x200fce6c | fpga_flush_rx_block | | C |
| 0x200fd374 | fpga_flush_600 | | C |
| 0x200fd3ac | fpga_commit_seq | 0x73c | C |
| 0x200fd3e4 | fpga_flush_common | | C |
| 0x200fd558 | fpga_calc_helper_a | | U |
| 0x200fd57c | fpga_calc_helper_b | | U |
| 0x200fd5a0 | fpga_calc_reg450 | | I |
| 0x200fd680 | fpga_calc_rx_ctrl | 0x400 bits | C |
| 0x200fd9b0 | fpga_calc_rx_dsp | per-rx DSP regs | I |
| 0x200fe25c | fpga_calc_common | common regs | I |
| 0x200fe67c | fpga_calc_738 | | C |
| 0x200fe708 | fpga_set_rx_af_enable | | C |
| 0x200fe740 | fpga_clear_600_bits | | C |
| 0x200fe764 / 0x200fe8c0 / 0x200fe950 / 0x200fea78 / 0x200feaf4 | af_route_helper_a..e | | U |
| 0x200feb78 | rx_mute_apply | | I |
| 0x200fec0c | fpga_init_defaults | | I |
| 0x200fed20 | fpga_initial_load | | I |
| 0x200fee38 | fpga_recompute_if_acked | | C |
| 0x200ffd00 | rx_mute_request | | I |
| 0x200ffe14 | rx_mute_tick | | I |
| 0x20101ea8 / 0x20101e64 / 0x20101f30 | fpga_event_push / pop / process | FIFO 0x204b729c | U |
| 0x201030b8 | scope_dma_init | | C |
| 0x20103098 | scope_dma_done_isr | | C |
| 0x2010312c | scope_dma_irq_enable | | C |
| 0x20103134 | scope_poll_start_dma | | C |
| 0x201031dc | scope_write_reg | | C |
| 0x201031e0 | scope_request_read | | C |
| 0x201031f4 | scope_abort_read | | C |
| 0x20103244 | scope_unit_band | | C |
| 0x2010328c | scope_flush_unit | | C |
| 0x2010335c | scope_init | | C |
| 0x201033c8 | scope_unit_is_tx | | I |
| 0x20103434 | scope_hold_flag | | I |
| 0x201034a0 | scope_build_params | | C |
| 0x201035a4 | scope_set_flags | | I |
| 0x2010367c | scope_update_unit | | I |
| 0x20103890 | scope_reset_state | | C |
| 0x20103ba0 | scope_tick_unit | | I |
| 0x20103ed0 | scope_tick | | C |
| 0x20103eec | scope_trace_convert | | C |
| 0x20103f78 | scope_alternate_units | | C |
| 0x20104038 | scif3_pins_mode | | C |
| 0x20104168 | subcpu_link_timeout_isr | | C |
| 0x201041f8 | subcpu_link_ready | | C |
| 0x20104228 | subcpu_link_busy | | C |
| 0x20104248 | subcpu_build_frame | | C |
| 0x201042ec | subcpu_send | | C |
| 0x201044cc | subcpu_send_cmd1 | FB 01 FE | C (meaning I) |
| 0x201044fc | subcpu_send_cmd2 | FB 02 FE | U |
| 0x20104528 | subcpu_tx_dma_done | | C |
| 0x2010453c | subcpu_receive_start | | C |
| 0x201045c8 | subcpu_rx_isr | | C |
| 0x201047e0 | scif3_init | | C |
| 0x20104a2c | scif3_shutdown | | I |
| 0x20104a58 | subcpu_powerup_exchange | | C |
| 0x20104d98 | subcpu_tick | | C |
| 0x201084d4 | bcd_encode | | C |
| 0x20108880 | diff_span | | C |
| 0x20100e48 | fpga_cfg_spibsc1_setup | | C |
| 0x20100f5c | fpga_cfg_flash_read_start | | C |
| 0x20100fb8 | fpga_cfg_spibsc1_release | | C |
| 0x20101060 | fpga_configure | | C |
| 0x20100c5c | cpld_reset_regs | | C |
| 0x20100c8c | cpld_init | | I |
| 0x20100608 | hw_gpio_init | | I |
| 0x20100d8c | hw_state_reset | | C |
| 0x20100dfc | dvdsp_start_and_wait | | I |
| 0x201053cc / 0x20105440 | cpld0_bit4_assert_wait / cpld0_bit4_update | assert bit 4, wait (timer 200) while +4 bit 1 is high / bit 4 = NOT radio_state+0x60; both sample +4 bit 1 into +0x54e | C mechanism, U meaning |
| 0x20105694 | cpld0_outputs_update | | U |
| 0x20105920 | p1_6_detect_update | | C |
| 0x20105a04 | cpld6_detect | | U |
| 0x20105a9c | io_detect_tick | | C |
| 0x20105ad4 | p1_6_detect_state | | C |
| 0x20105ae0 | cpld6_input | | U |
| 0x200fbf3c / 0x200fbf80 | cpld4_bit2_capture / cpld4_bit3_capture | | U |
| 0x200fc060 | cpld4_rx_input_process | | U |
| 0x20101cd4 | hw_tick_body | | C |
| 0x20101d48 | hw_tick | | C |
| 0x201018bc | hw_status_tick | | C |
| 0x200fb994 / 0x200fba34 | adc_start / adc_stop | | C |
| 0x2009a6b8 / 0x2009a8ec / 0x2009a8e0 / 0x2009a6ac / 0x20099ee8 / 0x2009a8f8 | meter_raw_fwd / ref / alc / id / vd / comp | | C (comp I) |
| 0x2009a6c4 / 0x2009a684 / 0x2009a9b0 | meter_peak_hold / latch / reset | | C |
| 0x2009a730 | meter_tick | | C |
| 0x2009a9e4 / 0x2009aa04 | meter_fwd_peak / meter_id_peak | | C |
| 0x2009aa48 | meter_po | | C |
| 0x2009ab18 | swr_calc | | C |
| 0x2009aba0 / 0x2009ac00 / 0x2009acb8 / 0x20099ef4 / 0x2009acd4 | meter_swr / alc / comp / vd / id | | C |
| 0x20099f68 | meter_get | | I |
| 0x20108794 | lerp_table | | C |
| 0x20099e2c / 0x20099e58 / 0x20099e90 | pa_temp_raw / max / hyst | | C |
| 0x20099f10 | vd_hyst | | C |
| 0x20053ee8 | thermal_fan_protect_tick | | C (effects I) |
| 0x20053480 / 0x20053388 | ptt_inputs_hw / ptt_inputs_merge | | I |
| 0x20053538 | tx_sequencer_2ms | | C |
| 0x2020c850 / 0x2020e2c8 | dvdsp_reset_assert / dvdsp_req_poll | (study 09) | I / C |
| v14 0x2040eab8 / 0x2040ea5c / 0x2040ea3c | TX-delay patch bodies | (forum19) | C |

## 12. Data

| Address | Name | Layout / meaning | Tag |
| --- | --- | --- | --- |
| 0x08000000 | cpld_regs | section 3 | C |
| 0x04000400-0x7ff | fpga_regs | section 5.5 | C |
| 0x04000800 / 0xc00 | scope units | +0..+0xc params, +0x10 status, +0x40 trace (0x1dc) | C |
| 0x204b6a9c | fpga_shadow_desired | u32[256] for 0x400+off | C |
| 0x204b6e9c | fpga_shadow_sent | u32[256], init 0xffffffff | C |
| 0x204b68f4 | fpga_readback | 3 groups x 0x84 (+0x80 valid, +0x81 flag) | C |
| 0x204b6a8a | fpga_state | +0 present, +1/+2, +0xa.. event counts per group, +0x10 batch dirty | C/I |
| 0x204b6a80 | fpga_rx_status | 5 bytes x 2 from ids 4/10 | C/U |
| 0x204b729c | fpga_event_fifo | | U |
| 0x204b72c0 | hw_job_ring | 74 x {u8 type, u32 a, u32 b}; head +0x378, tail +0x379 | C |
| 0x204b7660 | p10_waveform | PSR10 words for DMAC ch10 | C |
| 0x204109b8 | p10_state | section 4.3 | C |
| 0x204b763c | dac_shadow | u16 dirty mask + u8[12] | C |
| 0x203137ac | p10_select_table | 0x02, 0x01, 0x04 | C |
| 0x203137bc / c2 / c8 | front-end code tables | 144 / 430 / 1200 | C |
| 0x20313788 | band_combo_table | 9 x 4 bytes: byte 0 -> bit 11, byte 1 -> bit 9, byte 2 -> bit 10, byte 3 = which of the bit-9/10 slots is cleared for the TX side; index = MAIN band (SUB off) or 3..8 by band pair | C |
| 0x20313691 | fpga_read_rows | 9 rows (0-8) x 21 ids (verifier: was "12 rows") | C |
| 0x204b8020 | subcpu_link | +0 TX frame, +0x16 RX frame, +0x4c RX count, +0x4d noise count, +0x4e link state, +0x4f block sent (19), +0x62 reply (52), +0x96 block desired (19) | C |
| 0x204799dc | radio_state | versions +0..+0x29; scope struct +0x1f4n; sub CPU +0x464..+0x494; present +0x458; ADC +0x55a..+0x564; fan +0x541; DACs +0x56c..+0x579; per-rx flags +0x582+0x46rx; ext-pamp fault +0x57f.. | C/I |
| 0x204b7bc0 / 0x204b7be0 | scope regs desired / sent | 2 x 16 bytes | C |
| 0x204b7fbc | scope unit table | 2 x 40 bytes | C |
| 0x204b7c00 | scope trace buffer | 0x1e0 | C |
| 0x203137d4 | scope defaults | | C |
| 0x2041042c | meter_state | peaks, hysteresis | C |
| 0x202ed8c8 | thermal steps | u16[14] per band | C |
| 0x202ed91c | thermal actions | 3 bytes per step | C |
| 0x2030a70c | meter getters | 6 function pointers | C |
| 0x20410a22 | fpga_cfg_ticks | timeout counter | C |
| 0x204105fa / 0x204105fb | TX sequencer / protection flags | | C/I |
| 0x204101d1 | PTT sources | | I |

## 13. Constants and limits
- Job ring 74 entries; FPGA write spacing 0x460 MTU2 ch4 counts (TGRC_4); sub-CPU send timeout 0x80
  counts per byte, receive 0x640; scope poll 0x1dc bytes, 475 points; FPGA configuration
  timeout 30 ticks, 2500 side steps, 1 s after CONF_DONE.
- Sub CPU block 19 bytes, reply 52; frame start FC, end FE, escape FF (+0xF0), short frames FB.
- FPGA read ids 0..20; the version fields format as "B2.B1B0" + 2 digits.
- DAC: 12 channels, 4-bit address, 8-bit value, 12 bits per frame.
- Thermal: 14 steps per band, protection from step 11 / 12.
- 1200 front-end bits 12-13 delayed by 4 ticks of 0x204b80ca+7.

## 14. v14 and other versions
- v14 (SQ6EMM) has the same layout as E1.50 (patches are branches into code at 0x2040xxxx).
  **No patch touches 0x200fb000-0x20107000, 0x2020b000-0x20211000, the meter code at
  0x20099000-0x2009b000 or 0x20053ee8** [C byte diff]. Nearby patches are the TX-delay hooks
  0x200535a4, 0x200f1b38, 0x200f15f8 (forum19) and band-change/TRV hooks 0x200eb06c, 0x200eb90c
  (0x200eb90c calls into this subsystem's 0x200fb268/0x200fb3fc), 0x2006a198/0x2006b254 (power-up
  call to 0x20053b38 redirected). The hardware link protocols are therefore identical in v14.
  Note that 0x200535a4 lies inside `tx_sequencer_2ms` (0x20053538, listed in section 11), so
  that one function in this document's list *is* patched in v14 [C verifier byte diff].
- Older official versions: the main images in versions/*/flash.bin are stored compressed, so a
  byte-signature search found nothing and no per-version comparison was done here. The unit
  versions each file expects (sub CPU / FPGA) are in bring-up.md gate 24.

## 15. Corrections to earlier notes
- bring-up.md gate 17 and ic9700_fpga.c's header: FPGA **writes are bus stores to CS1** from the
  MTU2 ch4 compare-C ISR, not DMA ch10 on port 10. Port 10 carries the three serial devices only.
- bring-up.md gate 8: the 2500-iteration loop is unrelated initialisation run while the FPGA
  configures; the bitstream comes straight from IC331 under one SPI READ.
- ic9700_scif3unit.c: byte 5 bit 0 is "MAIN transmitting"; byte 6 bit 0 is "transmitting";
  `05 01 01` sets both. The unit receives both frequencies (BCD) in bytes 0-4 / 7-11.
- The ch10 transfer is paced by MTU2 ch2 (the job code clears TCNT_2 and sets TSTR bit 2, CST2)
  rather than OSTM0 as gate 6 guessed [C for the timer start, I for DMARS 0x4b = MTU2 ch2].

## 16. Open questions
1. What does the sub CPU do with the frequencies: PLL/LO only, or also the FPGA DDC NCO (no
   FPGA register follows the frequency)? Its firmware (aux2.bin?) would settle it.
2. Reply values 0-2 (0x204799dc+0x484..0x488) and bytes 0x00-0x02, 0x0f-0x26: meaning.
3. Main block bytes 0x0d-0x12 (04 40 x3) and frames FB 01 / FB 02.
4. 8-bit word bits 3/6 and 16-bit bit 14 ("B" code bit): confirm external preamp DC feed and
   the over-current flag from the sub CPU.
5. (Resolved by the verifier: the 1200 table was listed off by one; 1200 follows the same
   A = P.AMP, C = ATT pattern as 144/430.)
6. DAC channels 0-5, 8, 10, 11: which calibration item each is (adjustment menu / service
   manual).
7. 16-bit word bits 0-4 and 8, CPLD +0 bits 0/1/4/6, +2 bits 1/3/4, every CPLD input bit.
8. FPGA registers marked U in 5.5, and the read ids 0-5, 12-14 (S-meter is a likely occupant).
9. Which jacks drive the two active-low inputs (reply 0x33 bits 0/1) and the PTT settings
   +0x4e0..0x4e2 at 0x204811ab.
10. Which hardware effect the TX delay line actually holds back on the radio.
11. Whether any high-SWR fold-back exists beyond the meter (study 14).

## 17. Method and reproduction
Static: objdump/capstone disassembly, a literal-load index, a BL call graph and a crude
register tracker (scripts `idx.py`, `calls.py`, `x.py`, `summ.py`, `acc.py`, `dd.py` in
`scratch/fwstudy/08-hw-links-fpga-subcpu/`). Dynamic: `probe.py` (CI-V steps, then dumps of
the FPGA sent-shadow, port-10 words, DAC bytes, sub-CPU blocks and scope registers) and
`probe3.py` (the same with the 0x73c/0x7e8 handshake forced through the gdb stub); logs
`probe1.log`, `probe2.log`, `probe3.log` and the JSON snapshots there. The emulator was the
`icom-emu-9700-eth` build run on the workstation under a memory-capped scope.

## Cross-references
- 03 UI: scope/waterfall drawing from the converted trace; meter display.
- 04 CI-V: 15 xx meter reads map to `meter_get`; 27 xx scope commands to section 6.
- 06 radio core: writers of the per-rx flags +0x582.., power setting +0x3e/+0x3f, offsets
  0x204b7ba8.
- 07 audio/DSP: filters, AGC, NR, notch, PBT (not in hardware shadows); COMP level +0x564.
- 09 DV DSP: RSPI0 link, CPLD +0 bits 3/5 and +0xa bits 0/1.
- 12 front/USB/IO: front register file bits used by PTT, keyer.
- 14 protection/power: power-off sequence (0x201028fc, subcpu_link_busy), SWR handling.

## Verification (skeptic pass, 23 Nov)

Re-checked by independent disassembly of E1.50 `out/main.bin` (objdump, base 0x20005000), a
byte diff against `out_v14/main.bin`, the RZ/A1H MTU2 interrupt map in `hw/rza1/mtu2.c`, the FPGA
model header, and the original agent's probe logs (`probe1/2/3.log`, the probe3 JSON). No new
emulator run. Scratch: `scratch/fwstudy/08-hw-links-fpga-subcpu-verify/`.

Key claims:
| Claim | Verdict |
| --- | --- |
| Port-10 waveform (mask 0x3000, data bit 13, clock bit 12; 0x10001000; tail 0x30000000, 0x80008000, 0x80000000; 2n+3 words; DMAC ch10 N0DA = PSR10 0xFCFE3128; MTU2 ch2 CST2 start) | confirmed |
| CS2+0xe select: table 0x203137ac = 02 01 04 indexed by job kind (8-bit, 16-bit, DAC); 0x201028d0 writes 1, 0x20102b78 writes 4; DMAINT10 writes 0 | confirmed |
| DAC frame 12 bits: bit-reversed (ch+1) address then 8-bit value, 12 channels | confirmed (part name stays I) |
| 8-bit word bit layout, TX band P.AMP cleared | confirmed; refined: the band's whole code goes to 0 in TX (static); 430 MHz TX was never actually keyed (probe2 "tx430" transmitted on MAIN 1295) |
| 1200 front-end table | **wrong**: listed off by one; real codes 0-5 = 2000,1000,6000,A000,5000,E000; open question 5 resolved |
| DAC6 / DAC7 / DAC9 sources (+0x3e, +0x3f, +0x541) and probe values | confirmed (names I) |
| DAC7 0 in RX and set only in TX "in FM, USB, CW and AM" | **overstated**: RX = 0 in every mode is seen; TX was keyed only in USB and FM (and USB on 1200); CW/AM TX untested |
| FPGA writes as CS1 stores, one per timer interrupt, 0x460 spacing, ring 0x204b72c0 | confirmed, but **wrong timer**: MTU2 ch4 compare C (TGI4C, GIC 161), not ch3; fixed throughout |
| Commit handshake 0x73c/0x7e8, model reads 0x7e8 as 0 | confirmed; added the extra 0x204109de gate and the 0x738 bypass |
| FPGA configuration: one SPIBSC1 READ 0x03 @ 0x100000, SSLKP, CPLD +0xc bit 6, 2500 side steps | confirmed; added SMENR has no data phase; **"P3_4" was wrong**: the pin toggled is P2_4 (PM2/PMC2/PSR2) |
| Sub-CPU block bytes 0-4/7-11 BCD, byte5 bit0 MAIN TX, byte6 bit0 TX, bytes 0x0d-0x12 = 04 40 x3 | confirmed (code at 0x20104e54.. and probe3 base snapshot) |
| Frequency change reaches only the sub CPU | **overstated**: the scope unit centre register (FPGA 0x804) also changes; reworded to "no receiver register / port-10 / DAC change for an in-band step" |
| Frames FB 01 FE / FB 02 FE / FC off data FE, FF escape, changed span only | confirmed; the escape is decoded on receive only, main's builder copies raw |
| PA temperatures values 3-5, hottest band drives the fan, protection bits bit 5 from step 11, bit 3 from step 12 with one step of hysteresis | fan part confirmed; **protection uses a selected band's step** (0x20410644[bit 1 of 0x2047f032]), not the hottest |
| ADC AN3/AN4/AN6 TX-only, AN2 >> 4, AN1 >> 6; meter table order | confirmed |
| FPGA 0x738 bit 0 per receiver | values confirmed; "squelch closed" as the cause downgraded to I |
| 0x444 / 0x620 mode codes, 0x448 RF gain, 0x400 bit 14 NB | confirmed from probe3 (values computed with the handshake forced) |
| FPGA read ids 0..20 -> addresses | confirmed; **row table is 9 rows, not 12** |
| v14 patches nothing in the hardware-link ranges | confirmed for the stated ranges, plus 0x20313600-0x20313800, 0x202ed800.., 0x2030a500.., 0x20108000..; noted that 0x200535a4 is inside the listed `tx_sequencer_2ms` |

Random sample of JSON functions re-read (19): fpga_write, fpga_write_exec, fpga_write_rearm,
fpga_write_isr, fpga_flush_738, fpga_commit_seq, fpga_ack_matches, fpga_read_row_mask,
fpga_read_request, fpga_read_reg, fpga_read_batch, p10_enqueue_pending, dac_set, dac_set_ch10_11,
dac_set_fan, dac_set_power_ref, dac_set_drive, dac_power_ref_zero_now, p1_6_detect_state,
subcpu_link_ready, subcpu_send_cmd1/cmd2, subcpu_build_frame, meter_peak_latch, meter_swr,
swr_calc, meter_get, pa_temp_raw/max/hyst, dvdsp_reset_assert, scope_tick,
fpga_cfg_spibsc1_release, fpga_set_rx_af_enable, fpga_calc_738, p10_band_combo_bits,
p10_frontend_compute. All roles held except `cpld0_bit4_release` 0x20105440, which is not a
release: it sets or clears CS2+0 bit 4 from radio_state+0x60 (renamed `cpld0_bit4_update`;
0x201053cc renamed `cpld0_bit4_assert_wait`).

Tables re-read (7): 0x203137ac select, 0x203137bc/c2/c8 front-end codes (1200 fixed),
0x20313788 band combos (byte 3 described), 0x20313691 read rows (9 rows), 0x202ed8c8 /
0x202ed91c thermal (thresholds 138..1023, step 11 = 706, step 12 = 772 confirmed), 0x2030a70c
meter getters, ring 0x204b72c0 (74 x 12, head +0x378, tail +0x379).

Not re-checked (left as written): DMAC ch10 CHCFG/DMARS values, CPLD input bit meanings, the
MTU2 channel of the sub-CPU timeout and the CPLD +4 capture, sub-CPU reply decode offsets
0x00-0x26, scope pipeline details, the PTT input builder.

<!-- synthesis-notes:start -->
## Synthesis notes (15, cross-study)

Added by the synthesis pass. See README.md for the whole-firmware view.

**Incoming cross-references**
- 01-boot-rtos: CS1 0x04000000 (CS1BCR 0x14890c00) and CS2 0x08000000 (CS2BCR 0x12490a00); cpld_regs_reset 0x20100c5c; DMAC ch10 handler 0x20102660.
- 02-interrupts-drivers: port-10 bus on P10_12/13/15, MTU2 ch2 pacing, DMA ch0 DREQ0 40000-byte FPGA blocks -> ch6 -> SDRAM, which starts ch10.
- 05-settings-eeprom-cal: APC/power use of calibration at 0x20055084..0x200555d0 and 0x2007fccc.
- 06-radio-core: fpga_queue_write 0x200fc574, image builders 0x200fd680/0x200fe25c, SCIF3 block 0x201042ec.
- 09-dstar-dvdsp: CPLD +0 bit3 (DSP sleep), +0 bit5 (DSP reset, 0x2020c850), +0xa bit1 (DSP request).
- 12-front-usb-io: CS2+6 (CP2102N lines and port state), CS2+2 bits written at power-off; paddle bytes 0x20479e6f/0x20479e70.
- 14-misc-protection-power: APC/ALC limits and the calibration-limit strings near 0x203deexx-0x203df1xx.

**Open questions answered elsewhere**
- Per-version comparison: the official main images can be decompressed with 11-storage-update's .dat decoder and LZSS (scratch/fwstudy/11-storage-update/lzss.py, 11-storage-update-verify/vdat.py); 01, 03 and 04 compared all 31 that way.
- Source of the paddle bytes 0x20479e6f/70 (12's question): a candidate is the two active-low sub-CPU inputs in reply byte 0x33 [I link, unproven].

**Conflicts resolved**
- ADC channel names: 14 first put TEMP at +0x62 and VD at 0x2009a6b8. Its verify pass lowered those names to [I]. This doc's mapping (AN1 Vd, AN2 Id, AN3/AN4/AN6 forward/reflected/ALC, TEMP from the sub CPU) is used in the README.
- Filter/AGC/NR not reaching hardware conflicts with 07's FPGA-DSP reading; see the note in 07.
<!-- synthesis-notes:end -->
