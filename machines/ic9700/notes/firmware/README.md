# IC-9700 main-CPU firmware study: index and architecture

This is the synthesis of a fourteen-part reverse-engineering study of the IC-9700 main CPU
(Renesas RZ/A1H, R7S721001). It covers Icom's E1.50 and SQ6EMM's patched "v14". Each part has
its own document in this folder and a machine-readable symbol file in the private tree. This
page holds four things:
- the index of the fourteen documents;
- a whole-firmware architecture overview;
- the coverage and verification statistics;
- a single ranked list of open questions.

Evidence tags are used throughout: **[C]** confirmed by reading the code or by running it in the
emulator, **[I]** inferred, **[U]** unknown. A tag on this page is the tag of the claim in the
subsystem document it comes from. Icom's bytes are not reproduced here: the page contains only
addresses, names, layouts and short identifying labels.

Images: E1.50 main `private/ic9700/out/main.bin` and v14 `private/ic9700/out_v14/main.bin`,
both loaded at 0x20005000 (mostly ARM, with the RTX kernel and the C library in Thumb-2).
E1.50 ends at 0x2040a334 and v14 at 0x2040fe10.

## Contents

- [1. Index](#1-index)
- [2. Architecture overview](#2-architecture-overview)
- [3. SQ6EMM v14 at a glance](#3-sq6emm-v14-at-a-glance)
- [4. Across the 31 official releases](#4-across-the-31-official-releases)
- [5. Cross-references and conflicts between the studies](#5-cross-references-and-conflicts-between-the-studies)
- [6. Machine-readable output and Ghidra](#6-machine-readable-output-and-ghidra)
- [7. Coverage](#7-coverage)
- [8. Verification](#8-verification)
- [9. Open questions, ranked by value](#9-open-questions-ranked-by-value)

---

## 1. Index

**[01 Boot, memory map and RTOS](01-boot-rtos.md).** This covers everything from the first
instruction in SPI flash to Icom's main loop.
- Boot chain: stage 0 at 0x18000000, then the loader copied to 0x20004000, which LZSS-decodes the
  main image from the active slot (marker at flash 0xff0000).
- Main reset path: the main image itself sets up the external bus, SDRAM and the MMU tables, waits
  for P4_11 and scatter-loads, then starts the kernel.
- RTOS: CMSIS-RTOS RTX v4 for Cortex-A, with a 1 ms OSTM0 tick and 55 task slots. Every thread,
  semaphore, queue, pool and timer is tabulated, with live state from an emulator RAM dump.
- Also covered: the 4 kHz MTU2 ch3 application tick, the memory map, the C library (ARM microlib),
  the v14 A/B loader, and task counts across releases (45, 50, 57, 55).

**[02 Interrupts and peripheral drivers](02-interrupts-drivers.md).**
- The IRQ path (HPPIR/IAR, a nested dispatch through a 587-entry handler table at 0x204f49a8) and
  the GIC set-up.
- Every one of the 71 handler installs (67 distinct IDs), each with its priority.
- A table of 2714 resolved register accesses (521 registers, 391 functions).
- All 11 DMA channels, all timer allocations, the five SSIFs (all clocked from SSIF0), the SCIF
  roles, and the CS1 FPGA / CS2 CPLD windows.
- A full GPIO pin map decoded against the RZ/A1H pin-function tables, with service-manual net
  names ([I]).
- The ADC scan, PWM, and the power-fail input P4_11 (IRQ3).

**[03 UI, screens, menus and strings](03-ui-screens-strings.md).** The UI is driven by tables.
- Settings and menus: the 473-record SET item table at 0x202f967c (variable, size, default,
  min/max, callback, English and Japanese labels); 280 menu nodes, 168 child lists, 124 action
  rows, 279 dialogs, 306 messages, 210 popups/QUICK menus, the MULTI knob table and touch zones.
  The doc also gives the whole MENU > SET tree with each item's variable, default, range and 1A 05
  number.
- Graphics stack: Icom's part/layout layer, then Renesas TxtRender on FreeType 2, then R-GPVG
  2.6.2 (OpenVG 1.1 + EGL), then VDC5 at 480x272. The graphics pack (541 images) sits in SDRAM at
  0x0c000000.
- Census across all releases: SET items went 423 to 473 and menu nodes 259 to 280.

**[04 CI-V](04-civ.md).**
- One interpreter in the main loop is fed by four mailboxes: [REMOTE] on SCIF2, LAN serial,
  [DATA] on SCIF5 (only when DATA Function = CI-V) and USB(A) on SCIF0.
- The 41-command / 192-slot handler table is decoded, including its flags word (permission,
  busy-block, save-after, read and set lengths).
- Also covered: transceive rules; [REMOTE] collision handling (echo compare, CBSY on P3_0, FC
  jam); all 351 `1A 05` items mapped to variables; and the undocumented service block `1A D0..E7`
  (All Reset, DV Check, region, ADC, MAC Write, adjust mode).
- In v14: the RF<->IF frequency hook and the private command `1D`.

**[05 Settings, EEPROM and calibration](05-settings-eeprom-cal.md).**
- The full map of the 256 KiB logical EEPROM: memories, the 2500-entry repeater list, call signs,
  GPS memories, five shadowed settings blocks, 8 wear-levelled operating-state slots, markers, MAC,
  and calibration at 0x3fd00 (206 bytes).
- Behaviour: lazy 32-byte diff write-back, marker-based integrity (no checksums), reset intent
  logging, and up-conversion of older layouts.
- Adjust mode (117 items, 187 configuration steps) and its CI-V entry points.
- In v14: the 128-byte record at EEPROM 0x3e000.

**[06 Radio core](06-radio-core.md).** This covers the RAM structures that are the radio:
- two receivers, each with a 73-byte band struct holding two 36-byte VFO entries, plus the
  working copy, commit and recompute steps;
- the selection flags at 0x2047f032 (selected band, dualwatch, satellite = TX receiver);
- `hwif_params_update`, which copies all of this into the 0x204799dc hardware struct;
- band plans (9 plans x 3 bands), TX inhibit rules, tuning steps, memories (107 per band), band
  stacking, the front end and levels;
- where v14 hooks in to do transverter mapping.

**[07 Audio path and DSP](07-audio-dsp.md).** The main CPU does no AF DSP. Its five jobs on
samples are:
- LAN audio in both directions;
- the QSO recorder and voice-TX memories (16 kHz WAV via SDRAM rings);
- the audio scope (1024-point Hann FFT and a 48 kHz oscilloscope);
- the RTTY FFT tuning display;
- CTCSS/DTCS decoding on SSIF5.

The doc also covers beep sequencing (`beep_request` 0x2000bb58), MOD-input selection, and the
five v14 hook sites that give ICAP its audio.

**[08 FPGA, CPLD, sub CPU and RF control](08-hw-links-fpga-subcpu.md).**
- Sub CPU (SCIF3): a 19-byte block carries the MAIN/SUB frequencies in packed BCD and the TX bits.
  Only changed spans are sent. The 52-byte reply carries versions, analogue values and the PA
  temperatures.
- Port-10 bit-banged bus: three devices, namely the 144/430 front ends, a 16-bit routing/enable
  word, and a 12-channel DAC (power reference, drive, fan).
- FPGA: plain CS1 stores paced by MTU2 ch4, with a sequence-number commit handshake (0x73c/0x7e8)
  that the emulator model lacks. FPGA configuration is an SPI read from IC331. The emulator was
  used to map mode, NB, RF gain, the AF enables and the scope registers.
- Metering on the CPU's own ADC, the thermal table and the fan.

**[09 D-STAR, DV-DSP link, gateway, GPS, D-PRS](09-dstar-dvdsp.md).**
- The DV-DSP link on RSPI0: every frame type, the 0xA0-byte shadow with its 13-step round robin,
  and the RX state and events.
- Header layout.
- The terminal and access-point modes: the DSP framing is reused on SCIF5 / the internal gateway.
- NMEA parsing and synthesis, D-PRS TX/RX and CRC, the CSV engine.
- The internal gateway (G2 "DSVT", hole-punch, repeater list over HTTP), located but not fully
  decoded.
- 1131 functions, many still [U].

**[10 Network](10-network.md).**
- The Treck TCP/IP stack on the RZ/A1H ETHER with a LAN8710A PHY (MDIO bit-banged), and no TLS
  anywhere.
- The RS-BA1 server on UDP 50001/50002/50003: control header, login, a random session ID, two
  session slots (0x2048 stride), a 1364-byte payload cap, and credential scrambling.
- Also: the DV gateway's UDP and plain HTTP use, NTP, and a telnet engine of unknown use.

**[11 SD card, file formats and firmware update](11-storage-update.md).**
- GR-FILE (not FatFs) over the Renesas SD driver 4.01; the SD service task with its 0x36 commands.
- The `.dat` update format, fully decoded: domains, scrambler, MD5s, and the image-ID lock at
  image+0x40.
- The write sequence: IC181 slot and marker, sub CPU, IC331 DSP/FPGA, front CPU.
- The unit bootloader protocol.
- The `.icf` settings file (an EEPROM image with an MD5) and the map-revision migrations.

**[12 Front unit, keys, power, USB and I/O](12-front-usb-io.md).**
- The SCIF4 front link protocol: identify, ack, register writes, changed-span output registers,
  LEDs and backlight.
- The key-code to function map, hold/short-press, MIC keys and the keypad.
- The POWER key on P1_5 (IRQ5), PDV on P4_11 and VBUS on P1_6.
- Power-on key combinations (adjust mode, touch calibration, All Reset, DHCP off).
- USB as the main CPU sees it: CP2102N lines through CPLD CS2+6, with no USB stack in main.
- The RX-8803 RTC, the screen saver and the keyer inputs.

**[13 SQ6EMM v14 and ICAP](13-v14-icap.md).**
- v14's A/B bootloader (POWER-hold slot switch, structural fallback).
- Every one of about 95 patched sites in the main image, with the stock and new content.
- The compiled-in features: transverter (TRV9 block at EEPROM 0x3e000), RF-aware CI-V and private
  command `1D`, 300 ms TX delay, 122 GHz display, scope dB/div.
- The ICAP runtime loaded from SD (ICAPRT/ICAPCOLD/ICAPTX/ICAPSPOT): its loader stub, hook table,
  MMU remap, service table, audio taps, decoders, ADIF/APRS/PSKReporter.

**[14 Power, protection, timers, reset and miscellany](14-misc-protection-power.md).**
- The power state machine (cold power-on, software standby with WFI, power off, warm restart
  reasons) and the watchdog used as the reset primitive.
- The fault classifiers.
- ADC metering and the OSTM1/MTU2 timers.
- Hidden service features: power-on combinations, FRONT CHECK, the "- ADJUST -" menu and an
  unreachable telnet shell.
- The third-party library inventory and build ID (AVSX3913 V5.43-E00).

Each document ends with a "Synthesis notes (15, cross-study)" section. It lists the references
other studies made into that subsystem, the answers to its open questions found elsewhere, and how
conflicts were resolved.

---

## 2. Architecture overview

### 2.1 Hardware as the main CPU sees it

| Link | Peripheral | Peer | Doc |
|---|---|---|---|
| CS1 bus 0x04000000 | BSC | FPGA (Cyclone V): demod/DSP, scope, parameter registers, commit handshake 0x73c/0x7e8 | 08 |
| CS2 bus 0x08000000 | BSC | CPLD: FPGA config, DV-DSP reset/sleep/request, keys, CP2102N lines (+6), power latch | 08, 09, 12 |
| SCIF3 | UART | Icom sub CPU on the RF side: frequencies (BCD), TX bits, PA temperatures, analogue values | 08 |
| SCIF4 | UART | Front-unit MCU (RL78 [I]): keys, dials, touch, LEDs, backlight | 12 |
| RSPI0 + DMA ch13/14 | SPI 1 MHz | DV-DSP (AMBE / D-STAR framing) | 09 |
| PSR10 via DMA ch10 (MTU2 ch2 paced) | GPIO bit-bang | Port-10 bus: 144/430 front ends, 16-bit routing word, 12-ch DAC | 02, 08 |
| SSIF0..5 (SSIF0 clocks) | I2S | FPGA audio hub: DX_REC, DX_IF, DX_MIC, DX_FMT, DR_MOD, DR_PLY | 07 |
| SCIF0 / SCIF1 | UART | CP2102N USB(A) CI-V / USB(B) data | 04, 12 |
| SCIF2 + P3_0 CBSY | UART | [REMOTE] CI-V single-wire bus | 04 |
| SCIF5 | UART | [DATA] jack: CI-V, terminal/AP DV framing, GPS, by DATA Function | 04, 09 |
| RIIC0 | I2C | 256 KiB EEPROM (interrupt-driven, plus bit-bang on P1_0/P1_1) | 05 |
| RIIC1 | I2C | RX-8803 RTC (address 0x32, 1 Hz /INT on IRQ4) | 12 |
| SDHI0 + DMA ch7 | SD | SD card (GR-FILE) | 11 |
| SPIBSC0 / SPIBSC1 | QSPI | IC181 boot/program flash (XIP 0x18000000) / IC331 DSP+FPGA images | 01, 11 |
| ETHER + MDIO bit-bang | MAC | LAN8710A PHY | 10 |
| ADC AN1-AN4, AN6 | S12AD | Vd, Id, forward, reflected, ALC | 02, 08, 14 |
| VDC5 + R-GPVG | LCD | 480x272 TFT | 03 |
| P1_5 IRQ5, P4_11 IRQ3, P1_6 IRQ6 | GPIO | POWER key, PDV supply sense, VBUS (drives P8_12 UPWS) | 12, 14 |

### 2.2 Boot and memory

Boot runs flash 0x18000000 (stage 0), then the loader in on-chip RAM 0x20004000, which LZSS-decodes
the active slot (marker at flash 0xff0000, slots at 0x18010000 / 0x18800000) to 0x20005000. Then:
1. `reset_handler` 0x20005060 sets up the BSC and SDRAM and builds the MMU tables at 0x20000000.
2. It waits for P4_11 and initialises the GIC.
3. `__main` scatter-loads .data to 0x20410000 and .bss to 0x207f1740, plus the non-cacheable
   regions.
4. RTX starts. `os_main_thread` (0x20106e98) turns the MMU and caches on through SVC #1 and enters
   the application loop 0x200843f4. [C] (01)

Later on, the graphics pack is decompressed to SDRAM 0x0c000000; audio rings and scope buffers also
live in SDRAM. Ethernet descriptors sit at non-cacheable 0x2080c000, ICAP uses 0x207f1800 and
0x209xxxxx in v14, and the IRQ handler table is at 0x204f49a8. [C] (01, 02, 03, 07, 13)

### 2.3 Tasks and ticks

The firmware is a **big main loop plus helper threads**, not a set of cooperating tasks.

- **Main loop** (RTX priority 244, above every application thread). `main_task` 0x200843f4 loops
  over the power state machine (`power_boot_top` 0x2006b70c). While the radio is on it runs the
  step list at 0x200b8c74..0x200b9048: about 130 `bl` calls per pass, woken by the 250 us tick.
  Nearly all radio behaviour lives here: front-panel I/O, key handling, CI-V, the transceive
  engine, the DV gateway tick, meters, tone decoders, beeps, settings write-back and
  `hwif_params_update` (called twice per pass). [C] (01, 04, 06)
- **Interrupt-level work** comes from four timers:
  - MTU2 ch3 at 4 kHz (250 us, TGRA 8000 at P0phi 32 MHz [I clock]): wakes the main loop, polls
    the seven SSIF audio pumps, runs the CI-V busy timers and polls the network.
  - MTU2 ch4 compare C: paces the FPGA write ring.
  - MTU2 ch2: paces DMA ch10 on the port-10 bus.
  - OSTM0: the 1 ms RTX tick. OSTM1 is the microsecond busy-wait. [C] (01, 02, 07, 08)
- **Threads** (55 slots; 31 alive including idle in a running radio):

| Group | Entries | RTX prio | Doc |
|---|---|---|---|
| Treck / Ethernet | 0x201fcd88, 0x201fcca4, 0x201fc550, 0x201fd8f8, 0x201fac28 (TX), 0x201fad70 (RX), 0x201fa264, 0x201f91b8, 0x201f9a04, 0x201fc8c0 | 251..43 | 10 |
| RS-BA1 (start on demand) | 0x2020109c tick, 0x20201890 server, 0x202022cc, 0x201fe194/0x201fe6ec packetisers, 0x20200740/0x20200900/0x20202738/0x20202ab4 | 204..184 | 10, 04, 07 |
| DV gateway (start on demand) | 0x2023c2a4 .. 0x202480b0 (15) | 174/169 | 09, 10 |
| Audio helpers | 0x200f9fe4, 0x200fa1a0, 0x200f8af4, 0x200faba4 | 119 | 07 |
| SD service | 0x20061eec `sd_task_main` | 114 | 11 |
| File system (GR-FILE) | 0x201d9bcc, 0x201d5b6c | 224 / 124 | 11 |
| Audio-scope FFT | 0x200568b8 `dsp_fft_task` | 44 | 07 |
| Unidentified | 0x2011afc0 (234->238), 0x2022f75c, 0x20064e44/0x20064e84, 0x20036c18, 0x200328a4, 0x2011241c, 0x2024b388/0x2024b7dc/0x2024c6d4 | 238..54 | 01 |

### 2.4 Control flow: keys, CI-V and LAN to hardware

```
front MCU --SCIF4--> live regs 0x2047a03c --key scan (1 row/pass)--> key code
     --> function table 0x202f0050 / handlers 0x202f009c (434) ------------------+
touch 0x2047a03c+0x14 --> zone hit-test 0x200eee70/0x200efd9c ----------------------+
MAIN DIAL 0x2047a054 --> step table 0x202ea9e8 ------------------------------------+
                                                                                   |
[REMOTE] SCIF2 -> mbox 0x204170b0 \                                                v
USB(A)   SCIF0 -> mbox 0x204172f8  > civ_poll_mailboxes 0x2000fcc4 -> civ_dispatch 0x2000fa58
LAN UDP 50002 -> mbox 0x20417788  /     (cmd table 0x202e8e4c -> handlers 0x202e8f94)
[DATA]   SCIF5 -> mbox 0x20417540 /                         |
                                                            v
              setters (freq/mode/level/menu item 0x202f967c) -> working VFO 0x2047a3f8
              vfo_commit 0x200ead60 -> vfo_recompute 0x200e9694 -> per-rx arrays 0x20410603..
              settings blocks (0x2047e745.., 0x204811ab..) -> lazy EEPROM write-back (RIIC0)
                                                            |
              hwif_params_update 0x200b8914 (each pass; dirty byte 0x20479a17)
                                                            v
              hw struct 0x204799dc (RX blocks +0x4c0 [=0x20479e9c], TX, DSP shadow, meters)
     +-------------------+----------------------+------------------------+-------------------+
     v                   v                      v                        v                   v
 FPGA images          sub CPU block          port-10 words            DV-DSP shadow       front out-regs
 0x200fd680..         19 B, BCD Hz,          front-end codes,         0x20664000 (0xA0)   0x20479ffc
 job ring 0x204b72c0  changed span only      routing word, DAC        RSPI0 round robin   SCIF4 changed span
 CS1 stores (MTU2 ch4) SCIF3                 DMA ch10 -> PSR10                            (LEDs, backlight)
 commit seq 0x73c/0x7e8
```

Things worth knowing on this path:
- **Frequency never reaches an FPGA receiver register.** It goes to the sub CPU as BCD Hz; only the
  scope centre (CS1 0x804) follows it. [C] (08)
- Transceive: a frequency or mode change on the selected band from any source causes a `00`/`01`
  broadcast to the other ports. The originating port's pending flags are cleared, so it does not
  get its own echo. [C] (04)
- TX: `tx_request` 0x2006e65c and `tx_inhibited` 0x20025b34 (blank channel, outside the TX
  segments or TX limits, flags in 0x204105fb), then `tx_sequencer_2ms` 0x20053538 and the TX-delay
  line, then the sub-CPU TX bits, the DAC power reference and drive, and the front-end routing.
  [C] (06, 08, 13)

### 2.5 Signal flow: RF to screen, speaker and LAN

```
RF -> sub CPU / front ends -> FPGA (demod, AF filters, NR, AGC [I], tones)
  +- I2S (SSIF0 clocks) -> SSIF1 DX_REC, SSIF3 DX_IF, SSIF5 DX_FMT, SSIF4 DX_MIC (TX)
  |    4 kHz tick pumps 7 DMA streams into 0x480-byte double buffers 0x204ab8c0..
  |    +- LAN audio: drop/zero-stuff to 8..48 kHz -> RS-BA1 audio UDP 50003 (cap 0x554)
  |    +- recorder: 16 kHz -> SDRAM rings 0x0c2e3600 -> WAV on SD (GR-FILE)
  |    +- audio scope: 1024-pt Hann FFT (16 kHz) / 48 kHz oscilloscope -> UI
  |    +- RTTY tuning FFT: SSIF5 /8 -> 6 kHz, 1024-pt Hamming (v14 ICAP taps here)
  |    +- CTCSS/DTCS decoders on SSIF5 -> AF gate 0x20054dcc
  |    TX: SSIF0 TX (DR_MOD) <- LAN audio or voice-TX player; SSIF3 TX (DR_PLY) <- player
  +- scope: scope units on CS1 +0x800/+0xc00 -> DMAC ch1 -> scope_trace_convert (0x20103eec)
  |    -> waterfall/scope draw; CI-V 27 00 frames / LAN scope queues (see 08 §6)
  +- (unknown consumer) FPGA FIFO -> DMA ch0 (DREQ0, 40000-byte blocks) -> RAM -> DMA ch6 -> SDRAM:
  |    buffers 0x204671e0 / 0x0c2d99c0 appear only in fpga_bulk_dma_init's literal pool (E1.50 and
  |    v14), no known code consumer; init one caller @0x2006b1f8 (power-on), stop three callers
  |    (@0x20068e60/0x200697b4/0x2006bb60, pre power-off/standby). [OpenHamShack 2026-11-30]
  +- DV: DV-DSP <-RSPI0-> 0x206640a0 RX state, events 0x204113cc -> UI, CI-V 20 xx,
  |    terminal/AP framing on SCIF5, internal gateway (UDP/HTTP)
  +- meters: ADC (Vd, Id, FWD, REF, ALC; FWD/REF/ALC only in TX) + sub-CPU PA temperatures
       -> meter shadow 0x20479edc -> UI meters, CI-V 15 11..16, fan DAC ch9 and thermal bits
screen: UI tables -> gui layer -> TxtRender/FreeType -> R-GPVG (OpenVG) -> VDC5 480x272
```

### 2.6 Persistence, power and update

- **EEPROM** is the only persistent store for settings, memories and lists. Write-back is lazy and
  differential, and the operating state is wear-levelled. Calibration lives at 0x3fd00, written
  only by adjust mode. SD holds only user exports (`.icf`, CSV, WAV, logs, captures). [C] (05, 11)
- **Power**: cold power-on runs `power_on_hw_init` 0x2006b068. Software standby is STBCR1 plus WFI,
  woken by POWER on IRQ5 or by CI-V/LAN. Power off quiesces every module, flushes the EEPROM and
  saves the flags. A warm restart (reason byte 0x20410669) is how All Reset, adjust mode and some
  CI-V service actions restart. The watchdog is only ever a deliberate reset. [C] (14, 12, 04)
- **Firmware update**: a `.dat` on SD is unscrambled and checked against its MD5s and the image-ID
  lock, then written in order: the inactive IC181 slot, the sub CPU, IC331 (DSP/FPGA), the slot
  marker and the front CPU. It finishes with a watchdog reset. [C] (11)

---

## 3. SQ6EMM v14 at a glance

- **Bootstrap.** Three changed places; a 1496-byte A/B slot selector at 0x20004890; POWER held
  about 3 s switches slot (ignored after a watchdog reset, WRCSR.WOVF); structural LZSS fallback
  with no CRC. [C] (01, 13)
- **Main image.**
  - +0x5adc bytes of new code and data in the scatter gap 0x2040a334..0x2040fe10.
  - About 95 patched Icom sites, almost all branch or pointer redirects. The read-only region
    0x202f6ab8..0x202f84eb is rewritten (ICAP stub, trampolines, hook table 0x202f73b0, SET page
    data).
  - Startup, kernel, thread table, IRQ set, D-STAR, network and storage code are byte-identical.
    [C] (01, 02, 09, 10, 11, 13)
- **Features.**
  - Transverter: TRV9 record at EEPROM 0x3e000 (RAM 0x2040a340), with hooks in the CI-V frequency
    encoders, tx_inhibited, RF power, the front-end flags, the MAIN/SUB exchange and the display.
  - TX Delay up to 300 ms (stock table widened 5 -> 13).
  - Private CI-V command `1D`, which bypasses all stock gates.
  - Frequency display to 122 GHz, Scope dB/div, and the SET entries TRANSVERTER and APPS.
  - [C] (04, 05, 06, 13)
- **ICAP** (SD-loaded, privileged, no isolation).
  - The stub at 0x202f6c10 validates ICAPRT.BIN (ICRT header, CRC-32) and fills a 15-entry hook
    table reached from 14 Icom sites.
  - ICAPRT remaps 0x20900000 and patches more Icom code at run time, checking each word first.
  - Audio taps on SSIF1 and the SSIF5 RTTY feed; TX audio replaces the LAN fetch.
  - [C] (07, 13)

## 4. Across the 31 official releases

| Item | History | Doc |
|---|---|---|
| RTX task count | 45 (1.02-1.13), 50 (1.20-1.32), 57 (1.40-1.44-J), 55 (1.50) | 01 [C] |
| IRQ ID set | identical in all 31 releases (67 IDs); handlers and priorities compared only for v14 | 02 [C] |
| SET items / menu nodes | 423/259 -> 426 (1.10) -> 431 (1.20) -> 471 (1.30) -> 473 (1.40); nodes 280 at 1.40 | 03 [C for 1.30/1.44/1.50, I earlier] |
| `1A 05` item limit | 339 (1.02-1.06), 340 (1.10), 342 (1.20), 350 (1.30), 351 (1.40+) | 04 [C] |
| Band plans | 8 plans before 1.11; plan 8 added in 1.11, changed in 1.13 | 06 [C] |
| Audio-scope FFT | 512 -> 1024 points in J1.42; LAN audio tasks +12 B in E1.23 | 07 [C] |
| HW parameter shadow | per-receiver stride 0x34 -> 0x4e at J1.40 | 07 [C] |
| Factory calibration defaults | byte-identical in all 31 | 05 [C] |
| Bootstrap + loader, front firmware | identical in all 31; J `.dat` files carry no sub-CPU firmware | 01, 11 [C] |
| Update tooling | factory-folder scan from 1.30; ICF map-revision table from 1.31 | 11 [C] |
| MAC Write `1A D7` | new in 1.50 | 05 [C] |
| Power sequence fix | J1.44: flag check before a LAN-side call cures an RS-BA1 standby delay | 10, 14 [C] |

Studies 08, 09 and 10 did not diff versions. The official main images are compressed inside
`versions/*/flash.bin`; 11's LZSS and `.dat` decoders (`scratch/fwstudy/11-storage-update/lzss.py`,
`11-storage-update-verify/vdat.py`) produce them.

---

## 5. Cross-references and conflicts between the studies

Every `cross_refs` item from the fourteen studies was placed in the target document's "Synthesis
notes" section. Each of those sections also says which of the document's open questions another
study answers. The conflicts, and what this synthesis decided:

| Topic | Docs | Resolution |
|---|---|---|
| Name of 0x2008778c | 05 `menu_default_apply` vs 10 `ntp_trust_config` | The code indexes the 60-byte SET table by item and special-cases items 56/57, so 05 is right. 10's name is kept as an alias. |
| RTOS identity | 14 "unknown, maybe Renesas" vs 01 | RTX v4 for Cortex-A [C] (01). |
| MTU2 tick period | 14 "~8 ms" vs 01/02 | 250 us (ch3, TGRA 8000) [C, clock I]. |
| IRQ table size | 608 vs 587 | Handler table 587 (IRQCount); GIC distributor set up for 608 [C] (02 verify). |
| ADC meter mapping | 14 (TEMP at +0x62) vs 08 | 08: AN1 Vd (+0x62), AN2 Id (+0x60), AN3/4/6 FWD/REF/ALC (TX only); TEMP from sub CPU [C]. |
| SD file system | 13 "FatFs" vs 11 | GR-FILE (Grape Systems) [I, with a literal "GR-FILE" string] (11). |
| FPGA write pacing | 08 draft "MTU2 ch3" | MTU2 ch4 compare C, GIC 161 [C] (08 verify, 02). |
| AF DSP location | 07 "FPGA does filters/NR/AGC via shadow" vs 08 "no HW register changes" | **Unresolved**, ranked first among the open questions below. |
| LCD backlight | 02 "PWM1A P8_8" vs 12 "front out-reg 3" | 12 [C] for the backlight; what PWM1A drives is open. |
| DD mode | 10 "probably absent" | The IC-9700 manual has a DD mode chapter (1200 MHz, 128 kbps). The path exists and has not been found. |
| 0x20081e68 | 06 redraw consumer vs 14 FRONT CHECK MODE | Unresolved. |
| 0x20106e98 | 01 `os_main_thread`, 02 `rtx_irq_setup`, 14 `main_task_start` | One function: the RTX main thread entry that installs SGI0/OSTM0 and enters the app loop. The merged name follows the best-evidenced record; the others are aliases. |
| "TX band" 0x204114a0+5 | 04 draft | It is the band holding the DV gateway mode (`gw_band`) [C] (04 verify). |

The merge found 885 addresses that more than one study named (426 functions, 459 data). Of these,
881 were named by different studies. All of them are listed in
`scratch/fwstudy/15-synthesis/merge_report.json`. Section 6 gives the rule used to choose a name.

---

## 6. Machine-readable output and Ghidra

All of this is private (`private/ic9700/re/`):

| File | Content |
|---|---|
| `NN-<slug>.json` | each study's functions and data (14 files) |
| `symbols-e150.json` | merged E1.50: 4279 functions, 1168 data; per record `src`, `aliases[]`, `also_in[]` |
| `symbols-v14.json` | merged v14: 4441 main-image functions, of which 4271 are inherited from E1.50 where the bytes at the address are identical; plus 21 v14-bootstrap, 216 ICAP-image functions (icaprt/icapcold/icaptx/icapspot), and 1226 data |
| `ghidra-symbols-<img>.txt` | Ghidra `ImportSymbolsScript.py` format (`name 0xaddr f|l`); ICAP images in `ghidra-symbols-v14-icap.txt` |
| `ghidra-apply-<img>.tsv` | richer input: memory blocks plus one row per symbol with mode, type, size, tag, source and comment |
| `ghidra/scripts/ApplyIC9700Symbols.java` | creates the RAM/SDRAM/IO/bootstrap/loader/EEPROM-overlay blocks, sets Thumb context, creates functions and labels, types scalar and array data, and writes plate comments (role, prototype, tag, source study, aliases); safe to re-run |
| `ghidra/scripts/CountIC9700.java`, `ExportIC9700Functions.java` | statistics and function-list export |
| `ghidra/run_headless.sh` | rebuilds the project `ghidra/IC9700` |
| `ghidra/IC9700.gpr` | Ghidra 12.2 project: `IC9700_E150_main.bin` and `IC9700_v14_main.bin`, ARM:LE:32:v7 at 0x20005000, analysed, symbols applied |

**Merge rule.** Records are keyed by (image, address). When names compete, the winner has the
higher tag (C > I > U); then a descriptive name beats an auto-generated one (`*_acc_*`,
`*_<8 hex>`); then a verifier-touched record wins; then the study that owns the address range;
then the longer role. Losing names stay as `aliases`. Names are made unique per image with an
address suffix. Data with no image field goes to E1.50 unless it comes from study 13 or lies in
v14's gap.

**Ghidra install.**
- Ghidra 12.2 is under `~/.local/opt/ghidra`. It needs JDK 25: Temurin 25 is under
  `~/.local/opt/jdk`, and `JAVA_HOME_OVERRIDE` is set in Ghidra's `support/launch.properties`.
  The system has only a JRE 21.
- To open the project: `~/.local/opt/ghidra/ghidraRun`, then File > Open Project >
  `private/ic9700/re/ghidra/IC9700.gpr`.
- To rebuild it: `re/ghidra/run_headless.sh both` (about 3 minutes per image on the workstation).

---

## 7. Coverage

### 7.1 How much of the image is named

| Image | Functions Ghidra finds in main (seeded with our starts) | Heuristic estimate (BL targets + push-lr prologues) | Named by the study | Share |
|---|---|---|---|---|
| E1.50 | 14,558 | 13,278 | 4,247 | 29.2% |
| v14 | 14,705 | 13,348 | 4,411 | 29.8% (4,389 applied as functions) |

The code is about 2.7 MB (0x20005000..~0x202e8000); read-only data follows up to 0x2040a334.
Tags of the 4,247 named E1.50 main-image functions: 1,751 [C], 1,588 [I], 908 [U].

### 7.2 By region (E1.50, 64 KiB buckets)

The share comes from Ghidra's function list. The "named" count includes all fourteen studies.

| Range | Ghidra functions | Named | Share | Main studies |
|---|---|---|---|---|
| 0x20000000 | 343 | 167 | 49% | 04 (52), 05 (29), 01 (25) |
| 0x20010000 | 464 | 415 | 89% | 04 (400), 02 (8), 14 (5) |
| 0x20020000 | 376 | 97 | 26% | 06 (45), 02 (22), 05 (16) |
| 0x20030000 | 376 | 70 | 19% | 03 (28), 06 (18), 02 (15) |
| 0x20040000 | 381 | 28 | 7% | 02 (14), 05 (11), 03 (2) |
| 0x20050000 | 325 | 221 | 68% | 11 (142), 05 (34), 07 (25) |
| 0x20060000 | 410 | 127 | 31% | 14 (33), 12 (32), 11 (19) |
| 0x20070000 | 443 | 55 | 12% | 12 (41), 03 (9), 06 (5) |
| 0x20080000 | 422 | 182 | 43% | 03 (107), 06 (57), 05 (15) |
| 0x20090000 | 344 | 87 | 25% | 03 (60), 08 (25), 07 (2) |
| 0x200a0000 | 407 | 12 | 3% | 06 (8), 05 (4) |
| 0x200b0000 | 391 | 226 | 58% | 03 (198), 05 (12), 06 (7) |
| 0x200c0000 | 311 | 51 | 16% | 05 (19), 12 (18), 02 (9) |
| 0x200d0000 | 541 | 213 | 39% | 03 (210), 05 (2), 11 (1) |
| 0x200e0000 | 559 | 366 | 65% | 03 (192), 06 (82), 07 (72) |
| 0x200f0000 | 379 | 126 | 33% | 08 (51), 07 (33), 02 (17) |
| 0x20100000 | 439 | 187 | 43% | 02 (88), 08 (56), 01 (17) |
| 0x20110000 | 157 | 8 | 5% | 03 (6), 01 (2) |
| 0x20120000 | 201 | 12 | 6% | 03 (12) |
| 0x20130000 | 83 | 0 | 0% |  |
| 0x20140000 | 55 | 1 | 2% | 14 (1) |
| 0x20150000 | 47 | 0 | 0% |  |
| 0x20160000 | 102 | 1 | 1% | 03 (1) |
| 0x20170000 | 169 | 40 | 24% | 03 (34), 02 (4), 14 (2) |
| 0x20180000 | 254 | 9 | 4% | 02 (8), 14 (1) |
| 0x20190000 | 186 | 0 | 0% |  |
| 0x201a0000 | 181 | 0 | 0% |  |
| 0x201b0000 | 130 | 0 | 0% |  |
| 0x201c0000 | 208 | 1 | 0% | 02 (1) |
| 0x201d0000 | 282 | 40 | 14% | 11 (36), 02 (1), 14 (1) |
| 0x201e0000 | 280 | 6 | 2% | 10 (5), 02 (1) |
| 0x201f0000 | 369 | 54 | 15% | 10 (21), 07 (17), 01 (9) |
| 0x20200000 | 553 | 357 | 65% | 09 (315), 10 (23), 07 (7) |
| 0x20210000 | 524 | 524 | 100% | 09 (511), 02 (10), 04 (3) |
| 0x20220000 | 431 | 299 | 69% | 09 (281), 02 (17), 01 (1) |
| 0x20230000 | 551 | 12 | 2% | 01 (10), 10 (2) |
| 0x20240000 | 422 | 15 | 4% | 01 (8), 10 (6), 09 (1) |
| 0x20250000 | 448 | 0 | 0% |  |
| 0x20260000 | 194 | 0 | 0% |  |
| 0x20270000 | 194 | 0 | 0% |  |
| 0x20280000 | 228 | 0 | 0% |  |
| 0x20290000 | 151 | 0 | 0% |  |
| 0x202a0000 | 245 | 0 | 0% |  |
| 0x202b0000 | 292 | 0 | 0% |  |
| 0x202c0000 | 280 | 0 | 0% |  |
| 0x202d0000 | 170 | 58 | 34% | 01 (45), 11 (13) |
| 0x202e0000 | 254 | 174 | 69% | 01 (170), 02 (3), 11 (1) |
| 0x20400000 | 6 | 6 | 100% | 14 (5), 01 (1) |

The large unnamed ranges are mostly third-party code, identified by the strings they reference:
- 0x20180000-0x201bffff: libpng and zlib;
- 0x201c0000: GR-FILE FAT;
- 0x20250000-0x202cffff: FreeType 2 and R-GPVG/EGL;
- 0x202d0000: microlib and VFP maths.

The unnamed Icom code that matters most sits in four places:
- 0x20230000-0x2024ffff (about 970 functions): the internal DV gateway (G2 "DSVT", hole punch,
  repeater list over HTTP). 09 and 10 located it but did not decode it.
- 0x201e0000-0x201fffff: the Treck stack internals below the socket API.
- 0x200a0000-0x200affff: the recorder engine.
- 0x20120000-0x2017ffff: UI drawing, including the big-frequency renderer and the "- ADJUST -"
  service menu.

Smaller pockets of application code are spread through 0x20030000-0x200cffff.

### 7.3 By study

| Doc | Functions | [C] | [I] | [U] | Data | Named functions matching a Ghidra/heuristic start |
|---|---|---|---|---|---|---|
| 01-boot-rtos | 421 | 286 | 120 | 15 | 249 | 267 |
| 02-interrupts-drivers | 459 | 270 | 127 | 62 | 116 | 203 |
| 03-ui-screens-strings | 906 | 65 | 836 | 5 | 56 | 453 |
| 04-civ | 497 | 399 | 91 | 7 | 380 | 319 |
| 05-settings-eeprom-cal | 217 | 131 | 81 | 5 | 547 | 155 |
| 06-radio-core | 263 | 121 | 139 | 3 | 53 | 241 |
| 07-audio-dsp | 183 | 160 | 22 | 1 | 79 | 174 |
| 08-hw-links-fpga-subcpu | 174 | 126 | 29 | 19 | 40 | 130 |
| 09-dstar-dvdsp | 1135 | 172 | 149 | 814 | 56 | 1076 |
| 10-network | 67 | 38 | 28 | 1 | 9 | 50 |
| 11-storage-update | 240 | 123 | 95 | 22 | 35 | 221 |
| 12-front-usb-io | 208 | 118 | 82 | 8 | 84 | 118 |
| 13-v14-icap | 367 | 263 | 97 | 7 | 64 | 63 (v14 main only; the rest are ICAP and bootstrap images) |
| 14-misc-protection-power | 136 | 80 | 56 | 0 | 32 | 78 |
| **Total (before merge)** | **5273** | **2352** | **1952** | **969** | **1800** | |

The study totals are higher than the merged figures because of overlaps. The last column counts
names whose address is also a heuristic start; the rest are pointer-only entries such as handler
tables and vectors, or mid-function addresses.

### 7.4 The main loop

The main-loop step list (0x200b8c74..0x200b9048, about 130 calls) is the best map of what the radio
does on each pass. About 55% of its callees are named. The unnamed ones are the most valuable next
targets:
- the first calls 0x2011b35c, 0x200f5794, 0x200fb010, 0x20055a60;
- 0x200f0c5c..0x200f2868 (probably the scope and UI tick);
- 0x200e8e68..0x200b8a60;
- 0x2022e178/0x2022d528 (DV);
- 0x200824c0 (redraw consumer);
- 0x20064958/0x200643c0/0x20064508.

---

## 8. Verification

Every study had a skeptic pass that re-checked a sample of its claims against the code.

| Doc | Checked | Confirmed | Corrected | Rate |
|---|---|---|---|---|
| 01-boot-rtos | 38 | 32 | 9 | 84% |
| 02-interrupts-drivers | 44 | 35 | 11 | 80% |
| 03-ui-screens-strings | 52 | 44 | 11 | 85% |
| 04-civ | 44 | 35 | 10 | 80% |
| 05-settings-eeprom-cal | 18 | 15 | 10 | 83% |
| 06-radio-core | 69 | 59 | 11 | 86% |
| 07-audio-dsp | 45 | 37 | 9 | 82% |
| 08-hw-links-fpga-subcpu | 45 | 37 | 11 | 82% |
| 09-dstar-dvdsp | 53 | 42 | 15 | 79% |
| 10-network | 50 | 44 | 5 | 88% |
| 11-storage-update | 46 | 40 | 8 | 87% |
| 12-front-usb-io | 18 | 13 | 9 | 72% |
| 13-v14-icap | 43 | 35 | 10 | 81% |
| 14-misc-protection-power | 16 | 7 | 14 | 44% |
| **Total** | **581** | **475** | **143** | **82%** |

"Corrected" counts the correction notes, which also cover items found outside the sample, so it
does not equal checked minus confirmed. All corrections were applied to the docs and JSON before
the merge. Two kinds of error recurred:
- **Function boundaries.** Addresses that were mid-function, or misnamed neighbours (14 had
  several).
- **Overstated mechanisms.** "Spins forever" where parity aborts retry; "fallback" where a
  trampoline replaces the callee; FPGA pacing on the wrong MTU2 channel. Statements of mechanism
  in the docs are therefore weaker than statements of address or layout, and section 9 favours
  checking them in the emulator.

Study 14 had the lowest rate. Its power and reset material was re-derived by 01, 02 and 12; where
they differ, the README follows those three.

---

## 9. Open questions, ranked by value

The ranking is by how much an answer unblocks: the emulator first, then understanding of radio
behaviour, then documentation completeness. Each line names the study that owns the question.

**A. Emulator fidelity (blocks bring-up or makes the model wrong)**
1. **Where does AF DSP live?** 07 reads filters, NR, AGC and PBT as FPGA parameters in the shadow
   at 0x204799dc. 08 saw none of them change any CS1 register, even with the commit handshake
   forced. Either a shadow range goes out on another path (sub CPU? CPLD?) or the FPGA model
   misses it. (07, 08)
2. **FPGA commit handshake.** 0x7e8 must echo the last 0x73c sequence, or main stops updating the
   FPGA after the first batch. The fix is in `hw/ic9700_fpga.c`. (08)
3. **The real P0phi/P1phi clocks** (12.8 MHz EXTAL or clock mode 1 from 48 MHz), and FRQCR 0x5035
   bit 14. Every baud rate, tick and bit rate depends on them. (01, 02)
4. **The 40000-byte FPGA FIFO blocks** (DMA ch0 DREQ0 -> RAM -> ch6 -> SDRAM 0x0c2d99c0): what they
   are, and why their completion starts the port-10 DMA. (02, 08)
5. **Sub-CPU protocol gaps**: reply values 0-2, bytes 0x0f-0x26, block bytes 0x0d-0x12, the FB 01 /
   FB 02 frames. Does the sub CPU also tune the DDC NCO? (08, 06)
6. **SCIF0 and RIIC1 pin setup**: no code found that puts P4_9/P4_10 and P1_2/P1_3 into alternate
   mode. Is it done by the bootstrap, by defaults, or by unfound code? (02)
7. **SCIF6 (P11_0-2) and the second SCIF5 mapping (P11_9/10)**: which chip? (02)

**B. Radio behaviour (needed to explain or reproduce user-visible features)**
8. **DD mode data path** (128 kbps on 1200 MHz, Ethernet bridging): it exists per the manual and
   has not been found; probably FPGA plus ETHER. (09, 10)
9. **Calibration record offsets** 0x40-0x8a and 0xa8-0xab (ALC, DRIVE, ID-APC, SWR2 per band), and
   the meaning of DAC channels 0-5, 8, 10, 11. One emulator session in adjust mode (1A E0/E2/E3)
   would settle both. (05, 08)
10. **Thermal and over-current protection**: the meaning of the sub-CPU per-band flags, the PA
    thermal bits, and whether there is a high-SWR fold-back beyond the meter. (08, 14)
11. **DV-DSP ops 06, 09, 41, the op08 items, the `08 01` operating bits** and the `12 30` / `0C 31`
    parameters: where auto-reply, EMR, BK and digital squelch reach the DSP. (09)
12. **RS-BA1 conninfo and capability bytes** (`rsba1_conninfo_build` 0x2020154c), and which server
    task binds which socket. The emulator can now capture this with a client. (10)
13. **The VFO entry bytes +15..+35**, DTCS table, cross tone modes 4-9, and satellite tracking.
    (06)
14. **0x2047f031 bit4** (blocks all CI-V and the 00/01 transceive: clone, update or capture?);
    power state 1 vs 4; flag 0x20482a53 and internal modes 7/8/9. (04, 06)
15. **The CTCSS detector maths and thresholds** (0x200eed54/0x200ee8f8), and SSIF3 RX (IF stream
    or a second AF tap). (07)

**C. Completeness and naming**
16. **Unidentified threads**: 0x2011afc0, 0x20036c18, 0x2022f75c, 0x20064e44/84, 0x200328a4,
    0x2011241c, the 0x2024b388/0x2024b7dc/0x2024c6d4 group. (01)
17. **The unnamed main-loop callees** in 7.4. (all)
18. **704 [U] functions in the DV/GPS UI range** 0x2020ec80-0x2021b100. (09)
19. **Telnet shell** 0x20207290 / option engine 0x20207528: dead code or a factory option? No thread
    or port was found. (10, 14)
20. **Image ids to graphics-pack offsets**; base screens 1-3 and 6-0x14; VDC5 layer set-up; whether
    VDC5 ch1 is used. (03, 02)
21. **The front-unit protocol remainder**: constant out-regs 0x04-0x0f, in-reg 0x13/0x1a, the
    front-update session, the unknown power-on combos and run mode 4, the 0x204aef06 tick period.
    (12)
22. **GR-FILE opcodes** 03/04/0A/0B/0D/14-1A; the unit bootloader commands 08 vs 00 and any
    read-back; the exact front MCU part. (11)
23. **ICAP**: where ICAPRT creates its app thread and at what priority; the tag 0x8943657c and the
    "ISTB" marker; MAX TX Power caps in watts; diffs against SQ6EMM's earlier patch sets. (01, 13)
24. **Why RAM page 4 is write-protected** (SYSCR2 0xef) before one watchdog reset. (02, 11, 14)
25. **0x20081e68**: redraw consumer or FRONT CHECK MODE? (06, 14)
26. **Minor**: RTX_Conf words 0x20313814/0x20313818; who sets 0x20411911; the libm routines
    0x202e2668/0x202e33ec; registers 0xFCFE1A10-24 after SDRAM init; who calls
    `mmu_xip_remap_*`. (01)

Each study's full list is in its own "Open questions" section; the list above merges duplicates and
leaves out the questions answered by another study (see the synthesis notes in each doc).
