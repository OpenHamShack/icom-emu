# IC-9700 bring-up log

Firmware: official `9700E150.dat` (main image `AVSX3913 V5.43-E00`), decoded into
`private/ic9700/`. Flash image built by `tools/build_flash.py`. Addresses below are
main-image addresses (load 0x20005000) unless marked as bootstrap.

Each entry: what the firmware did, how we know, and what the machine does about it.

## Boot gates, in the order the firmware meets them

### 1. External bus and SDRAM (bootstrap)
The bootstrap programs the BSC at 0x3FFFC000: CS2BCR/CS3BCR (+0x0c/+0x10),
CS3WCR = 0x2492 (+0x34), SDCR (+0x4c), RTCOR/RTCNT/RTCSR (+0x50..+0x58, with the
0xA55A key). The main image then writes ~6 MiB of 0x0C000000-0x0C5Bxxxx.
**Machine:** 8 MiB RAM at 0x0C000000 (IC102 MT48LC4M16A2P = 64 Mbit). The 7300 has
no SDRAM, so this is board-specific.

### 2. GIC size
Before any device work the firmware byte-writes GICD offsets 0x1b0-0x1cb (ICENABLER
for IDs 384-607) 32 times. QEMU's GIC rejected these when sized at 320 IDs.
**Machine:** 608 IDs. The RZ/A1H hardware manual lists IDs up to 586.

### 3. Power key released, main @0x20068aac
```
OSTM1 restart; loop:
  if (PPR1 & 0x20) == 0: if 10 ms not elapsed -> restart OSTM1, loop
  else:                  if 10 ms not elapsed -> loop, else proceed
```
It proceeds once **P1_5 has read high for 10 ms** (the timer helper at 0x20005b40
takes microseconds; OSTM1 runs at 32 MHz, the doubles at 0x20005d4c). Pressing
the key during this loop holds it here until release, which is how P1_5 was
confirmed to be **the power key** (active low, idle high).

### 4. Power-off standby, main @0x20068bd8
With the key released, the firmware checks two RAM flags (0x2041065e,
0x2041065f) and P4_11, disables some IRQs, sets ICR1 so IRQ3 is low-level, writes
STBCR1 = 0x80 (software standby; 0xA518/0x5AB1/0xA51E write-enable at
0xFCFE0000) and executes `wfi` at 0x20068c18. That is a real radio on DC with
the power off. The only external IRQs enabled at this point are IRQ0, 2, 5
and 6 (GICD_ISENABLER1 = 0x65).

### 5. Power-on press: IRQ5 handler, main @0x20068920
```
disable ID 37; clear IRQRR bit 5
if (PPR4 & 0x800) == 0: return              -> back to standby
wait while P1_5 low, up to 90 ms
if released before 90 ms: flag 0x204103a5 = 1 -> back to standby
else:                     flag 0x204103a5 = 0 -> power on
```
So **power on = P1_5 held low for at least 90 ms, with P4_11 high**. P4_11's net
is not read yet; a supply-good or front-unit-present line is likely. The
standby loop then returns to its caller (0x20068d04...), which carries on with
bring-up. Confirmed with tools/watch.py: the handler writes 0x204103a5 = 0 at
0x20068990 and 0x2041039a goes 3 -> 0 at 0x2006b558.
**Machine:** the GPIO model's PWRK line is P1_5 and its IRQ goes to GIC ID 37 (pin
via a local hack until the hw/rza1 GPIO property lands; IRQ wiring is in
ic9700.c). P4_11 idles high. Pressing: `boot_probe.py --pulse pwrk-pressed@T:2`
once PC sits at 0x20068c1c.

### 6. DMA-driven port-10 waveform, main @0x20102a18
After power-on the firmware programs DMAC channels beyond 7:
- ch10: N0SA 0x204b7660 (RAM) -> N0DA 0xFCFE3128 (GPIO PSR10), CHCFG 0x00222162
  (32-bit words, destination fixed), DMARS5 low = 0x4b (MID 0x12 RID 3, most
  likely OSTM0, i.e. a timer-paced waveform)
- ch15: N0SA 0x204b8020 -> N0DA 0xE800880C (SCIF3 FTDR), DMARS7 high = 0x6d
  (SCIF3 TXI)

The loop at 0x20102a40 writes table bytes to CS2+0xe and waits for DMAINT10 to
clear a busy flag (0x204109b8/+2). Writing a RAM table into a port set/reset
register is a bit-banged serial waveform on port 10. Three of them went out:
76, 140 and 1296 bytes (19, 35 and 324 words). The device on port 10 is not
identified yet.
**Fixed in hw/rza1/dmac.c** (fc93593): SETEN accepts a GPIO PSRn destination.

### 7. RSPI0, main @0x20408940
RSPI0 at 0xE800C800 is set up (SPPCR 0x20, SPBR 3, SPDCR 0x20, SPCMD0 0xe78c,
SPBFCR 0xf0), then SPSR0 is polled. No data has gone through it yet.
**Machine:** a temporary stub (hw/ic9700_rspi0_stub.c) until the generic
per-channel RSPI from the SoC refactor lands.

### 8. FPGA configuration handshake, main @0x20101060
A state machine on the CS2 block: wait nSTATUS high, pull nCONFIG low, wait
nSTATUS low, release, wait nSTATUS high, set the data-phase bit, stream 2500
chunks until CONF_DONE, then wait INIT_DONE. A tick counter at 0x20410a22
gives up after 30. See fpga-cpld-registers in the CS2 section below.
**Machine:** modelled in ic9700_cs2.c.

### 9. SPIBSC1 (IC331 configuration flash)
The bitstream comes out of IC331 through the second SPI multi-I/O bus
controller, SPIBSC1 at 0x3FEFB000, in SPI mode (CMNSR at +0x48 polled about 38M times).
The decoded "big" domain of the .dat (DV-DSP boot @0, DSP firmware @0x10000,
FPGA data @0x3fffc, FPGA program @0xffff8) looks like this flash's layout.
**Needs:** a second SPIBSC instance with its own flash. It has been requested
from the SoC refactor (flash-base/size, jedec-id). For now there is a local
uncommitted instance that reads the boot flash.

### 10. First screen: "Updating FRONT CPU firmware. Please wait for 15sec."
With gates 1-9 passed, the firmware brings up VDC5 and draws this message
(string 0x203e8ac4, from the per-language message table at 0x203172d0). That is
what a real radio shows when the front CPU's version does not match.
At this point the SCIF channels are:
- SCIF2: async, SCSCR 0x78, BRR 0xcf
- SCIF3: clock-synchronous (SCSMR 0x80), BRR 7; DMAC ch15 sends to its FTDR
- SCIF4: async, BRR 0x33
- SCIF6: SCSMR 0x80
The front unit's nets are LRXD/LTXD/FRES/PWRK/STBDV (service manual block
diagram), so the front-CPU link is very likely SCIF3, as on the IC-7300.
**Hazard:** hw/rza1/scif.c's IC-7300 SCIF3/SCIF5 responders write to IC-7300
RAM addresses. On the 9700 those addresses are something else. This is being
removed in the SoC refactor; until then, distrust anything after SCIF3/5 use.
Other new activity: SSIF3/4/5 set up (audio; DMAC ch8/9/11/12 to SSIF3 are
refused because only SSIF0/1 are modelled), and a CS1 device at 0x04000000
(writes to +0x8/+0x808/+0x80c/+0xc00..c0c; +0x0 read 10000 times).

## CS2 block, 0x08000000 (see fpga-cpld-registers.md once it has content)
First accesses, very early in main: byte writes 0x10, 0x10, 0, 0, 0, 0, 0, 0 to
offsets 0x0, 0x2, ..., 0xe (even offsets only: an 8-bit device on the low lane of
a 16-bit bus), done twice, plus one read of offset 0x2. Prime suspect: the
LCMXO256 CPLD IC301 that the service manual places between the CPU and the FPGA.

### 11. Front CPU on SCIF4, 7300-style frames
**Correction to gate 10:** the front unit's link is **SCIF4** (async, BRR 0x33),
not SCIF3. Its driver is interrupt-driven: SCSCR.TIE, then the TXI ISR at
0x2007b8e4. Captured at power-on with SCIF4 on a file chardev:
```
FE F0 FD   x~30          identify, repeated until answered
FE 00 00 00 00 00 67 80 90 a7 af c3 ca dc 86 aa 20 08 FD    main CPU's status
FE 01 01 FD
```
This is the IC-7300 front-panel framing (FE type data FD, 0xFF escapes the
next byte, sent as byte - 0x10). Frames from the front unit fill a register
file at 0x2047a01c, the type byte being the register offset. The power-up version check
(main @0x2005c900, called from 0x2006b3b4) formats registers 7..12 as
"R7.R8R9-R10R11R12" and memcmps it with "2.00-000" (0x2005cab8). A mismatch
sets 0x20410254+0x18, and the "Updating FRONT CPU firmware" path then runs a
32 KiB update protocol over the same UART (0xAA/0xFB acks, rolling-XOR payload
decode at 0x2005c97c).
**Machine:** tools/front_cpu.py answers on a socket chardev (`boot_probe.py
--front-cpu`). It acks F0 with FE F0 FD and sends FE 07 "200000" FD. The
firmware accepts this after two identifies and goes on to F1 keepalives and
status frames.
Debug-log note: hw/rza1/scif.c logs TX bytes only under the per-channel tag,
so use `RZA1H_DEBUG=scif4`; plain `scif` logs nothing for them.

### 12. Main screen, with "sub CPU not operating" dialog
With the front CPU answered, the firmware draws the real main screen: FM, FIL1,
P.AMP, AGC-F, VFO A, the S-meter and 400.000.00, with a red TX indicator. It
puts up a dialog: サブCPUが正常に動作していません ("The sub CPU is not
operating normally"). The UI is Japanese because the settings EEPROMs are
blank, so it uses the factory language default. Next: the sub CPU (STM32F030,
aux1.bin "Sub CPU 1.00"), most likely on SCIF2 (async, BRR 0xcf).

### 13. Sub CPU on RSPI0
The "sub CPU not operating" dialog comes from RSPI0, not a UART: no other SCIF
transmits anything. After the main screen, the firmware runs a 4-byte RSPI0
transaction by DMA: ch14 RAM 0x20664320 -> SPDR (sent 03 00 01 FF) and ch13
SPDR -> RAM 0x206643a0. It then polls CHSTAT_14 bit 5 (END) at
0x2020c3f0. Fixed in hw/rza1/dmac.c: transfers to and from any RSPI SPDR are
accepted, and peripheral transfers set CHSTAT EN, then END and TC.
With the RSPI0 stub answering 00 00 00 00, the firmware decides the sub CPU
needs updating and shows "Updating FRONT CPU firmware. Please wait for
14sec." (the same message string). The real reply format is being worked out
from main around 0x2020c3a0 and from aux1.bin's SPI slave handler.

Reply gate (main @0x2020c3c4): after each 4-byte exchange, reply byte 2 must be
0xFF, or the firmware takes the update path. With RZA1H_RSPI0_REPLY=00,00,ff,00
(the stub returns these bytes in turn), the update prompt goes and the main
screen comes back, still with the "sub CPU not operating" dialog. Only one
exchange happens, so the next ones presumably wait for a request from the sub
CPU. Replies after the gate are length-prefixed frames (byte 0 = length,
1..45), dispatched by opcode through a length table at 0x2020c110 (0x01:0x16,
0x03:4, 0x05:0x2c, 0x07:4, 0x09:9, 0x0c:4, 0x41:8, 0x60:0x10, 0x71:3, 0x73:3,
0x75:0x2c). English messages: "SUB CPU is not working" 0x203eb104, "SUB CPU
firmware is wrong" 0x203eb1e0.

Sub-CPU link protocol, as far as established:
- Each exchange is full duplex. The main CPU's frame goes out by DMA ch14 and
  the sub CPU's bytes come back on ch13 into 0x206643a0. The received bytes are
  parsed as frames (loop at 0x2020c264).
- Frame = L, then L bytes: opcode, payload, 0xFF terminator. L must equal
  the opcode's entry in the table at 0x2020c110; the terminator is checked at
  0x2020c348/0x2020c3c4. A bad frame sets an error flag (state 0x20664286+0x32)
  that only a later 0xFF clears.
- Byte mode: the RSPI0 receive interrupt SPRI0 (GIC 271, ISR 0x2020bd40,
  registered at 0x2020c788) reads one byte per dummy 0xFF write. 0xFF means idle.
  A length byte hands the frame's L bytes to DMA ch13 (ISR id 0x36 = DMAINT13,
  handler 0x2020c20c).
- Polling continues only while a frame is in progress (state +0x36). New
  exchanges start from the send side (0x2020c550, gated on state +0x35,
  caller around 0x2020dd30).
- Tested: replying 03 71 00 FF to the handshake (a valid op-0x71 frame) is
  accepted cleanly, but the main CPU then sends nothing more. The "sub CPU not
  working" dialog presumably waits for a status frame (op 0x00, L=0x16, 20 data
  bytes copied to 0x2066418a) or for the sub CPU to assert a request line.
  Not yet found; needs a dynamic trace of what sets state +0x35.
**Machine:** the RSPI0 stub raises SPRI0, plays RZA1H_RSPI0_REPLY once and then
idles at 0xFF, and keeps SPRI quiet for the L bytes after a length byte (DMA
reads them).

Sub-CPU request line and init sequence (found by tracing state +0x35/+0x36):
- CS2 +0xa bit 1 is the sub CPU's request line through the CPLD (read at
  main 0x2020e2c8 into state +0x33). That register was the one polled 6.7M times
  earlier.
- The main CPU's sub-CPU init is a 13-step machine (0x2020e280, step byte at
  0x20411398+8, senders 0x2020dd64..0x2020e190). It runs only while state +0x35
  (send pending) and +0x36 (frame in progress) are both clear. "Ready" is
  0x20411398+9, which the bring-up at 0x202080b0 waits on for 2 s, then calls
  0x2020cc8c(1) and waits 400 ms more. 0x2020c850 clears it and sets CS2+0
  bit 5.
- With the stub raising the request while it holds unread bytes, the firmware
  polls, takes the op-0x00 status frame (L=0x16) by DMA and moves on through its
  init steps. It sent `08 01 10 00 00 0c 00 01 ff` (op 0x01) and then a 19-byte
  frame starting `12 30 60 ...`. The "sub CPU not working" dialog stays,
  presumably because these commands get no answers. Next: a sub-CPU stand-in
  that answers each command, built from the captured command stream.
**Machine:** CS2 has a GPIO input for the request line, driven by the RSPI0
stub's second IRQ output.

### 14. Unit version checks (main @0x200698a8)
The power-up check reads a version table at 0x204799dc and passes a code to
0x200384a0, which picks the "Updating ... firmware" screen:
- code 0: slot +8 still holds the placeholder "0.00-000" (0x20104a58 fills
  the table with placeholders);
- code 1: slot +8 is "0.01-000", or slot +0 is not "2.10-E00" (unless +5..7
  is "JSP");
- code 4: slot +0x2a (sub CPU) is not "3.62";
- code 2: slot +0x10 is not "3.27".
The sub CPU's op-0x00 status (20 bytes) fills +0x32/+0x36 from bytes 0-7 and
+0x2a/+0x2e from bytes 8-15 (main @0x2020e4c4). Bytes 8-11 are its firmware
version, and must be "3.62" (confirmed live: "3.62" gives the main screen,
zeros give the update screen). The default sub-CPU script now reports 3.62.
The "SUB CPU is not working" dialog is a separate liveness check.
Tooling note: a -M value cannot contain commas (QEMU splits on them), so give
subcpu-script as run-together hex. boot_probe.py now deletes stale captures
and stops if QEMU exits at startup; an earlier batch of tests had silently
read old screenshots.

### 15. "SUB CPU is not working" is version-table slot +8 never filled
Found with a breakpoint on the dialog function 0x2003c2cc (tools/watch.py
b:ADDR): it is called with ID 0xab from 0x20037b18, which walks an alarm table
at 0x202ea84c of {flag byte pointer, dialog ID} pairs and shows the first one
set. Alarm 0 (flag 0x204217b8, dialog 0xab) is set by 0x200384a0(0), called
from the version check 0x200698a8 (via 0x2006abdc). Code 0 means slot +8 of
the version table at 0x204799dc still holds its "0.00-000" placeholder, so
some unit's version never arrives; gate 16 has which unit and how. Dead end recorded: the 76-byte message-row walk (base 0x203148a4,
giving "0x9f") was wrong; the real ID is 0xab.

### 16. Version slots +0/+8 come from the unit on SCIF3 (hw/ic9700_scif3unit.c)
Main @0x20104a58 fills +0 and +8 with placeholders, then sends the unit on SCIF3 a
register block and copies two version strings out of the block it sends back. The
addresses had been misread at first: 0xE8008800 is SCIF3 (SCIF0 is 0xE8007000, stride
0x800), not SCIF5, and 0xFCFE3200/+0x14 are GPIO PPR0/PPR5, not unit registers.
- Frames: FC <offset> <data> FE, a byte >= 0xFB escaped as FF, byte - 0xF0. Main sends
  offset 0 + 0x13 bytes by DMA ch15; the reply's data lands at 0x204b8020+0x62+offset.
- Handshake: P0_5 (CPLD_INT) is the unit's ready/ack, P5_5 main's request, P5_4 (RxD3)
  held low by the unit when a reply waits, P5_3 (TxD3 as a GPIO) driven low by main to
  say "send it now" (send @0x201042ec, receive @0x2010453c, RX ISR @0x201045c8).
- Reply bytes 3..8 -> +0 ("X.YY-ZZZ"), 9..14 -> +8. +0 must be "2.10-E00" (code 1
  otherwise); +8 anything but the two placeholders. 2.10-E00 / 1.00-000 are given.
Which chip this is is open (the ready line's CPLD_INT label suggests the FPGA side). The
first register block of the two at power-up used to be lost: a later DMA start (ch6's
40000-byte copy) pushed back the shared completion timer in hw/rza1/dmac.c past the
sender's timeout. Fixed there (22 Nov); both blocks now reach the unit.
With this the SUB CPU dialog is gone, and the next one is the FPGA's (gate 17).

### 17. FPGA identity and version on CS1 (hw/ic9700_fpga.c)
Next dialog: FPGAのファームウェアバージョンが異なります ("the FPGA firmware version is
different; redo the firmware update"), check code 2, slot +0x10 not "3.27". The slot is
formatted by main @0x200fcca8 from a shadow of FPGA registers, which a job queue at
0x204b72c0 (@0x201025b4) refreshes: writes by DMA ch10 on port 10 (gate 6), reads as bus
reads from 0x04000400 + group*0x40 + 0x340.. (@0x200fc814). Main @0x200fcbb0 first
reads 0x040007ec and needs the ASCII "Icom"; otherwise it clears the FPGA-present flag
0x204b6a8a and no read is ever queued again. 0x040007f0 is the version: bytes 2,1,0
ASCII ("3","2","7"), bits 24-27 a two-digit number after it. The model answers only
these; the rest of the window reads 0 and is logged as unimplemented, as before.

### 18. Clean main screen (milestone 1)
With gates 16 and 17 the firmware boots to its main screen with no dialog: FM, FIL1,
P.AMP, AGC-F, VFO A, 145.000.00 over 433.000.00, both S-meters. The red-outlined TX
badge is the normal "can transmit" indicator, not a fault (front-panel.md). Still open:
the UI is Japanese (blank EEPROMs).

### 19. Input: touch, keys, knobs (front-panel.md, tools/panel.py)
Touch, keys, MAIN DIAL, MULTI and the RF/SQL knob all work through front register
frames; front-panel.md has the map. While mapping them, the second key press froze the
radio: the key path spaces its CPLD writes with MTU2 ch0's TGRF compare (main @0x200060b4
arms it, @0x20105628 polls TSR2_0.TGFF). The shared mtu2.c did not model TGRE/TGRF, so
the poll spun forever; it does now.
### 20. Audio streams, SD card, settings (22 Nov)
- Audio: main waits for edges on P2_9 (SSIWS0) before it runs the SSIF handlers; the
  board now clocks it at 96 kHz and all seven streams run without overruns. The path is
  in audio-path.md.
- SD: SDHI0 with the SDHI's own card-detect bits; `-drive if=sd` (panel.py --sd) is all a
  card needs. The SD icon and the SD menu appear. Mounting stalled on a multi-block read
  until hw/rza1/sdhi.c dropped its DMA request between blocks. Now it mounts and the radio
  creates its IC-9700/ folder tree (Setting, Capture, QsoLog, Voice, ...) on a blank
  FAT32 card from machines/ic7300/tools/build_sdcard.py.
- Speed: with the audio streams running, emulation runs at about 0.22 of real time at
  full speed (sleep=off), down from about 0.31.
- Settings: the EEPROMs can be file-backed (-drive if=none,id=eepromN). System Language
  is under SET > Display (page 6). Two bugs kept settings from surviving a restart:
  power-off stalled at "POWER OFF..." (the SCIF3 unit re-announced a sent reply), and
  main's boot-time EEPROM reads, which bit-bang P1_0/P1_1 instead of using the RIIC,
  all read 0, so every boot took the factory-defaults path. With both fixed, the English
  seed made by tools/make_seed.py (choose English, wait 30 s for the lazy write, power
  off) boots in English; panel.py copies it per instance.

### 21. Icom's SD firmware updater (22 Nov, research agent, confirmed by screenshots)
The official 9700E150.dat runs through the updater on the emulator:
MENU > SET > SD Card > Firmware update > yes > (save settings? no) > file list > tap the
file > hold yes > "checking file" > "rewriting main CPU firmware" > "complete, restarting".
- The file goes in IC-9700\ on the card (not the root). Any *.dat there is listed by its
  8.3 name; the 9700_* pattern is not enforced. A junk file, or one with only the right
  header, gives "invalid data".
- Check (main @0x2005e8c0, inferred): bytes 0-3 = 33 99 11 33 and the last two = 39 13
  (model 0x1339). It then compares the header's unit versions (2.00-000 / 2.10-E00 / 3.62
  / 3.27) with what is installed, and descrambles from offset 0x38 with a key summed from
  the 8-character version near the end ("5.43-E00").
- On our flash, which already holds E1.50 in both slots, only the slot marker at 0xff0000
  was erased and rewritten ("SX3913 V0.10-000", slot B). The watchdog then reset the
  chip, and the radio boots from slot B after POWER. Not yet exercised: a bulk rewrite of
  a slot (try 9700_v14.dat), and the FPGA/DSP/sub-CPU update paths.
- **The updater compares before it writes, per 64 KiB sector** [confirmed, 22 Nov, three runs on
  flash copies, erase/program logs and dumps]: it always writes the slot it is not running, but
  erases and programs only the sectors that differ, then sets the marker.
  - A = E1.50 / B = E1.31: all 42 slot-B sectors rewritten, marker set, boots B.
  - The same update again (running B, A already E1.50): only the marker sector erased, and it
    switched to A. Every update switches to the slot it wrote.
  - One flipped byte in the inactive slot: only that sector rewritten.
  - The running slot is never touched. The bootstrap sector is compared like any other and
    rewritten when it differs: between official releases it never does (all 31 carry the same
    bootstrap), but E1.50 -> v14 erases sector 0 and installs SQ6EMM's loader, and v14 -> E1.50
    puts the stock one back (scratch/agents/sdupdate2, re-read for forum claim #18).
  - The IC-705 behaves the same way: its full rewrite in a logged update was this compare finding
    every sector of an older release different (Icom Docs, common/firmware/update-mechanism.md).
- After the update's watchdog reset the radio now powers itself back on to the main
  screen, settings intact (checked: English menus and a frequency set beforehand came
  back). It needed main's boot-time EEPROM reads to work (gate 20): the "was on" flag
  at 0x3fb40 had always read 0.
- A full slot rewrite works too: 9700_v14.dat (another 1.50 build, with an extra SET
  page for Transverter and Apps) erased 44 x 64K and programmed 10,490 pages, and slot
  B came out byte-identical to build_flash.py's image of it. Updating back to E1.50
  returned to slot A.
- The YES button that starts an update needs a long hold on the touch screen: about 6-9 s
  of wall time here.
Agent artefacts (SD images with the private .dat, logs, screenshots):
scratch/agents/sdupdate/.

### 22. How settings are kept (22 Nov, research agent; confirmed with gdb and dumps)
EEPROM addresses are linear 0x00000-0x3ffff across the four halves (address bits 16-17
choose 0x50..0x53). Writes go through RIIC0's queue; boot-time reads bit-bang P1_0/P1_1
(gate 20). Settings are five RAM blocks with shadow copies, listed at 0x202ebea4:

| RAM | EEPROM | Size |
| --- | --- | --- |
| 0x2047e745 | 0x33180 | 0x8ec |
| 0x2047f031 | 0x33a80 | 0x4f1 |
| 0x204811ab | 0x33f80 | 0xe57 |
| 0x20482002 | 0x34e00 | 0xa53 |
| 0x2047f522 | 0x37200 | 0x1c89 |

At boot the loader (around 0x200428d0) reads each block into RAM and its shadow; in the
background 0x200429b4 compares 32-byte chunks and writes only those that differ. The
settings signature is at 0x3fcc0 ("SX3913 V5.41-E00") and the power flags at 0x3fb40
(bit 7: the radio was on, for auto power-on after a watchdog reset). Choosing System
Language writes 0x39d46 at once (a sequence byte, it seems; the language itself is in
the blocks). A seed made while reads returned 0 has those blocks blank and its signature
missing, and must be regenerated from blank.

**EEPROM address mapping (22 Nov, from main @0x2004fc38, used by both the bit-bang read
and the RIIC write path):** the firmware's logical settings address L is interleaved across the
two chips in 64-byte blocks:

    phys = ((L>>6)&1)<<17 | (L>>7)<<6 | (L&0x3f)        L = ((phys>>6)&0x7ff)<<7 | (phys>>17)<<6 | (phys&0x3f)

The I2C address is 0x50 | (phys>>17)<<1 | (phys>>16)&1, and the word address is phys&0xffff. So
logical 0x3fcc0 (signature) is eeprom3.bin 0xfe40, and 0x3fb40 (power flags) is eeprom3.bin
0xfd80. That is the 0x180/0x240 "gap" once noted as open. Transfers are cut at 64-byte
boundaries, so no write crosses a 256-byte page, and the model's lack of page wrap never
matters. The emulator's eeprom0..3 images are therefore laid out like the real IC191/IC192 (a
real dump should compare directly). One logical record can be split across both chips.

### 23. Mode and TX traffic to the signal path (22 Nov, research agent, breakpoints + logs)
- FM to FM-D (DATA) sends nothing to the FPGA, the SCIF3 unit, the port-10 serial bus
  or the sub CPU; it only changes main-side state (probably the modulator's input,
  DATA MOD / DATA OFF MOD). The 9700 has no 9600 bps packet setting; its "9600"
  strings are CI-V, GPS, RTTY and DV baud rates.
- USB to FM writes FPGA register 0x04000738 from 1 to 0 (bit 0 set in SSB) and changes
  the 16-bit port-10 serial word 0x2627 to 0x2687.
- TX on/off: SCIF3 unit blocks `05 01 01` / `05 00 00` (its status poll `06 20` reads
  `06 21` while transmitting); FPGA 0x04000738 = 2 then 0; port-10 serial words (chip
  chosen via CPLD +0xe) 0x20 / 0x2487 / 0x164 on, 0x24 / 0x2687 / 0x100 off.
Logs: scratch/agents/data9600/NOTES.txt.

### 24. Every official firmware boots (22 Nov, research agent; a build host)
All 31 official IC-9700 updates Icom offers (E 1.05-1.31 and 1.50 from icomamerica.com;
J 1.02-1.50 from icom.co.jp; files and sources in private/ic9700/firmware/)
boot to a clean main screen once the emulated units report what that file expects.
- Each file's header carries the versions main's power-up check (gate 14) expects of the
  sub CPU and FPGA (from 2.40/3.04 in 1.02 to 3.62/3.27 in 1.4x-1.50); front CPU is
  2.00-000 in all. The emulated units take them as -global ic9700-fpga.fpga-version=,
  -global ic9700-scif3-unit.version-a= (region string) and -M subcpu-script= (hex).
- J builds leave the header's region field blank, but J main expects the SCIF3 unit to
  report "2.10-J00".
- **Unit names, corrected:** a wrong version from the unit on RSPI0 (version-table +0x2a,
  code 4) gives Icom's "DV DSP firmware version is different" dialog, and a wrong region
  string from the SCIF3 unit (code 1) gives "sub CPU firmware version is different". So
  Icom's "sub CPU" is the unit this tree models on SCIF3 (ic9700_scif3unit.c), and the
  unit modelled as the "sub CPU" on RSPI0 (ic9700_subcpu.c) is Icom's DV DSP. The early
  STM32F030 guess for RSPI0 came from the parts list, not the firmware. The model files
  keep their names for now; renaming them is a separate change.
- With the stock (E1.50) unit versions, older E builds show the DV DSP dialog and J
  builds the sub CPU dialog, as expected from the above.

### 25. The DV DSP answers its link (hw/ic9700_dvdsp.c, was ic9700_subcpu.c)
Read from both sides (main @0x2020bf10..0x2020ea48; the DSP's dispatcher 0x925F, its reply
scheduler 0x84AD and reply table at word 0xFE89). The model now parses main's frames and
answers them instead of playing a script.
- Main keeps every DSP setting in a shadow at 0x20664000 with a dirty bitmap at 0x204113a6,
  and a 13-step round robin sends what is dirty. Nearly all of it is fire-and-forget:
  08 01 operating bits, 29 03 TX header, 03 05, 09 07, 04 40, and 12 30 / 0C 31 (sent at
  init). Only four commands get answers: 03 00 (status, op 00), 10 70 / 10 77 (a 14-byte
  DV frame into one of two 8-deep queues, acked by op 71 / 78 echoing byte 0; main holds
  the next frame until then) and 02 72 (queue room, op 73).
- The only reply main waits for is the status: up to 2 s at power-up (@0x202080b0), then
  `03 00 01 ff` and 400 ms more. The real DSP sends one unprompted once it is up (DSP
  @0x18262), so the model does at reset. If main has cleared its "ready" since (below), it
  asks with 03 00 and is answered.
- Status bytes 0-7 are a second version ("1.10-000" in E1.50's DSP; main puts it in
  version-table +0x32 and checks nothing), 8-15 the DSP's version, 16-19 self-test flags.
- With neither band in DV, main stops talking to the DSP (@0x2020c878, the mode check
  @0x2020ed6c) and raises CPLD +0 bit 3; CPLD +0 bit 5 (@0x2020c850) looks like the DSP's
  reset and clears main's "DSP ready". Neither is wired to the model.
- Versions: -global ic9700-dvdsp.version= (4 characters are zero-padded, as the old
  script did); -M subcpu-script= still overrides, its op-00 frame becoming the status.
  The QOM child is /machine/dvdsp; logging is RZA1H_DEBUG=dvdsp (dvdspbyte for bytes).

### 26. CI-V: USB (A) on SCIF0, [REMOTE] on SCIF2 (22 Nov, research agent; emulator)
Main has four CI-V sources, each a mailbox of 0x248 bytes from 0x204170b0 (flag, frame, length
at +0x81, reply at +0x82); the poller around 0x2000fccc copies a ready frame to 0x20417d92, records the source
at 0x2041005a and calls the dispatcher 0x2000fa58 (table walk at 0x2000faac).
- SCIF2 fills source 0 and is **[REMOTE]**: driver 0x2001ef00-0x2001ff40, ISR shared by GIC
  IDs 0xe5-0xe7, 0xFC jam on collision. SCIF0 fills source 3 and is **USB (A)**: driver
  0x2001ff60-0x20022100; `1A 05 0130` (CI-V USB Echo Back) = 01 makes it echo the command
  on SCIF0 and nowhere else. Sources 1 and 2 are not on a SCIF (LAN, gate 27). SCIF1 and
  SCIF5 are async at the same speed but feed no mailbox (USB (B)/DATA, by elimination).
- Both start at BRR 0xcf with SMR 0 and SCR 0x78. Neither has a fixed speed: the drivers
  appear to time edges on the busy IRQ with MTU2 for auto baud [inferred], so a host-side socket at any speed works.
  The USB baud index the drivers settle on is at 0x2041753f (5 = 115200); `27 11` (scope
  output) answers FA on USB unless it is 5, as the CI-V guide's note *8 says. The emulator
  makes no edges, so it stays 0: write 5 there to test the scope.
- Each driver holds a reply while its busy-sense input reads low: **P3_0 (CBSY)** with IRQ2
  for [REMOTE] (0x2001fd70-0x2001fda8), **P4_8 (UDBSY)** with IRQ0 for USB (0x200206b8,
  0x20021e34). Read as 0 these left the radio parsing each command and building its reply
  in the mailbox, but never transmitting. The machine now pulls them up and pulses them,
  with their IRQ pins, for each byte the socket delivers (SCIF "rxd").
- In standby ICR1 is 0 (all eight IRQs low-level) and both CI-V receivers are off; a CI-V
  byte's IRQ wakes the CPU. It answers FA to everything but `18 01`, which it acks FB, then
  powers up and answers normally 5.7 s (emulated) later on either port. While a receiver is
  off the SCIF now drops arriving bytes at the byte rate, as the wire would, instead of
  holding them for later.
- [REMOTE] is a single wire, so SCIF2 has "echo" on (as the 7300's SCIF0). USB has none.
**Machine:** `panel.py serve --civ SOCK` ([REMOTE]) and `--civ-usb SOCK` (USB); with QEMU
directly, `-serial` order is SCIF0..3, so `-serial unix:usb.sock,server=on,wait=off -serial null
-serial unix:remote.sock,server=on,wait=off`. Checked: `FE FE A2 E0 03 FD` -> `03 00 00 00 45 01`
(145.000.000) and `19 00` -> `19 00 A2` on both ports.

### 27. LAN: ETHER, the LAN8710A, DHCP and the remote server (23 Nov; emulator)
The firmware's LAN works on the emulator: link up, DHCP from QEMU's user-mode network, and the
remote-control server answering on UDP 50001-50003.

**Models.** `hw/rza1/ether.c` is the RZ/A1H ETHER (E-DMAC + E-MAC + TSU, manual section 26,
0xE8203000-0xE82049FF, ETHERI = GIC 359), created only when a machine sets the SoC's
`has-ether` (the 9700 does; the 7300 and 705 keep the unimplemented catch-all there). The
cable is a QEMU NIC with `model=rza1h-ether`; a NIC with no model is not taken, so a plain run
has no cable. `hw/parts/lan8710.c` is IC1901, decoding clause-22 frames from ETHER's MDC/MDIO
pins (PIR), at address 0, nRST from P9_0 (LAN_RSTL). Debug: `RZA1H_DEBUG=ether,lan8710`.

**What E1.50 does** (main: init 0x201fb5a4, descriptor set-up 0x201fb408, receive
0x201fb69c, PHY read 0x201fc0f4, link check 0x201fc124 called from the poll loop 0x201fb8bc):
- 0.23 s: LAN_RSTL pulsed, ARSTR, EDMR reset, PHY powered down (BMCR 0, then 0x0800).
- After power-on (6.8 s here): ARSTR, EDMR reset, MAC 00:90:c7:ff:ff:ff into MAHR/MALR (from
  the settings), PHY SMR = 0x00e0, BMCR reset, 50 ms, BMCR 0x1200; 16 transmit and 50 receive
  descriptors of 16 bytes at 0x2080c000 (EDMR 0x40, little-endian frames; the descriptors'
  fourth word is the driver's own next pointer), 1600-byte buffers from 0x20558e80 (transmit,
  then receive at +0x6400),
  RMCR.RNC, EESIPR 0x3f7f009f, ECMR RE|TE, EDRRR.
- Then every 20 ms: MDIO read of BMSR (512 PIR writes, 16 reads); with the link up also
  register 5, for the duplex [inferred]. A received frame is dropped when RFE is set together with any of
  RFS 0-4, 6 or 9 (mask 0x025f0000); RMAF (multicast) alone is accepted.
- With the link up it sends DHCP (DISCOVER/REQUEST, 342 bytes), ARP, DNS and NTP whatever the
  Network Control setting. The server on 50001 only listens with Network Control on.

**Network settings** (MENU > SET (page 2/3) > Network; all "Valid after Restart", so power
off and on after changing):
| Page | Item | Default here | For the emulator |
| --- | --- | --- | --- |
| 1/4 | DHCP | ON | ON: shows "ON (10.0.2.15)" once leased |
| 2/4 | Network Control | OFF | **ON** |
| 3/4 | Control / Serial / Audio Port (UDP) | 50001 / 50002 / 50003 | unchanged |
| 4/4 | Network User1 (ID, Password, Administrator) | empty | ID `emu`, password `emulator` |
Touch points on 480x272: MENU, then SET (430,180); the SET list's up arrow (448,70) goes from
page 3/3 to 2/3; Network is the fourth row (150,242). In lists, rows are at y = 55, 117, 180,
242 and the arrows at (448,70) / (448,165), return (448,242). The keyboard's letter rows are at
y = 92 (q at x 22, step 40), 142 (a at 42) and 194 (z at 88); ENT is (442,194).

**EEPROM seed with all of the above:** `private/ic9700/eeprom-net/seed0-3.bin`
(the English seed plus Network Control ON and User1 emu/emulator, saved after a power-off).

**Running it:**

    machines/ic9700/tools/panel.py serve --eeprom-seed private/ic9700/eeprom-net \
        --net-fwd 50001            # host UDP 50001-50003 on 127.0.0.1 -> radio 50001-50003
    machines/ic9700/tools/lan_probe.py --port 50001
    machines/ic9700/tools/icomlan.py 127.0.0.1 --user emu --password emulator freq

or QEMU directly: `-nic user,model=rza1h-ether,hostfwd=udp:127.0.0.1:50001-:50001,hostfwd=udp:127.0.0.1:50002-:50002,hostfwd=udp:127.0.0.1:50003-:50003`.
Clients learn the serial and audio ports from the radio (50002/50003), so wfview / RS-BA1 need
the forwards on the same numbers; with another base use a client that takes all three ports
(`icomlan.py --ctl B --civ B+1 --audio B+2`). The radio's address inside is 10.0.2.15; the
host is 10.0.2.2. No tap or bridge, so the radio is not on the LAN itself.

**Checked** (23 Nov, workstation, E1.50, host ports 55001-55003):
- link up; the Network menu shows "DHCP ON (10.0.2.15)"; no `-d unimp,guest_errors` line
  from ETHER or the PHY in a full boot.
- `lan_probe.py`: type 3 -> type 4 "I am here" (radio id), type 6 -> type 6. A one-shot
  breakpoint on the control dispatcher 0x2020355c stopped with r1 pointing at our packet
  (`10000000 0300 0000 <our id> 00000000`).
- `icomlan.py ... probe`: login ok (connection "FTTH"), capabilities IC-9700, CI-V a2,
  streams granted on 50002/50003; `freq` over the LAN's CI-V stream read 145.000.000 MHz.
- wfview 2.03-2 (Debian package, unmodified) through `wfview_check.sh`: logs in, gets the
  streams, and `19 00` is answered with rig ID A2 (23 Nov).
- A second client while one holds the radio: busy=1 in its conninfo, then the stream request
  is answered with error FF FF FF FD and ports 0, the radio's refusal.

**Connect after the radio has its address.** The server has two session slots (the demux
around 0x201ff09c), and every "are you there" from a new id takes one and keeps it while that
client never says "ready" or "disconnect". A burst of 30 from new ids (23 Nov, after boot) got
2 "I am here" replies and then no answer to anyone until the slots timed out: the next probe
was answered about 70 s of emulated time later (about 12 minutes of wall time here). Clients
started before the radio was up hit this through slirp: it holds every UDP packet for
10.0.2.15 until it learns the radio's MAC from DHCP and then delivers them all at once (seen:
about 90 frames in one burst at the DHCPOFFER), so a client retrying from power-on wedges the
server before it ever answers. A real network drops those packets (no ARP reply before the
address), so this is the emulated network's doing, not the radio's. Wait for the Network menu
to show "ON (10.0.2.15)", or about 15 s of emulated time after power-on, before connecting;
`lan_probe.py` and `icomlan.py` disconnect when done, so repeated runs are fine.

**Not modelled:** the CAM filter, PAUSE frames, the intelligent checksum (the firmware writes
CSMR 0), transmit timing. ICMP echo from the host is not possible through slirp's user-mode
network; ARP and DHCP to slirp are the "ping".

### 28. USB: CAT port, sound card, MOD Input (23 Nov; emulator, stand-in card)
The radio as ham software sees it on USB, as the IC-7300 has it: `panel.py serve --usb`
makes a serial port for hamlib's IC-9700 (`rigctl -m 3081 -r $XDG_RUNTIME_DIR/icom-emu/ic9700-cat`)
on the USB (A) CI-V of gate 26, shared through a hub, and joins the codec's audio to a sound
card (or to named pipes in its place). How-to, WSJT-X settings and the evidence: usb.md.
- The codec is the audio peer's: on the board the PCM2901 (a plain USB sound chip) gets its
  RX audio by an ANALOGUE path -- the FPGA side's D/A output into UAFA/UAFB, not a digital I2S
  feed (it is not on the I2S hub; confirmed by icom-docs/SM) -- and UMOD goes to the modulation
  multiplexer, not through the main CPU. Two
  chardevs (usb-af out: MAIN/SUB as stereo, the SSIF1 pair; usb-mod in) at 48 kHz.
- Transmit is the SCIF3 unit's block byte 5 bit 0 (`05 01 01` at key-down, `05 00 00` at
  key-up, gate 23); the unit now drives a "transmit" line from it, and the modulation counts
  only while it is high.
- MOD Input: `1A 05 0115` DATA OFF MOD, `0116` DATA MOD, 0 MIC .. 3 USB, 4 MIC,USB, 5 LAN
  (found by reading the 1A 05 items: 0112-0114 are the three MOD levels at 50 %, 0115/0116
  the defaults MIC,ACC and ACC; 6 is refused). Checked on the host over CI-V before audio is
  sent, because the multiplexer's select, UMODS (IC2801 Q5), is on a shift register the
  machine does not decode yet.
- In satellite mode the firmware answers FA to `25 00`, so hamlib 4.6.2 cannot read a
  frequency there; setting MAIN and SUB works.
- Speed: at 0.14-0.22 of real time, a real sound card underruns; `-icount off` keeps
  the clock; CI-V then stopped because the firmware crashed on a loaded host (gate 29). The check runs
  through the pipes (`--usb-stand-in`), which have no clock. The IC9700 loopback card needs a
  snd-aloop reload shared with the IC-7300 (usb.md has the line).
Checked: `tools/usb_check.py` passes: CAT on MAIN, SUB, split and satellite mode; FT8 on MAIN
decodes from the left channel and SUB's from the right; an FT8 message played under CAT PTT
with DATA MOD = USB decodes from tx-file; nothing reaches TX with DATA MOD = ACC or while
receiving.

### 29. Real time: `-icount off` (23 Nov; emulator, the test hosts)
`panel.py serve --icount off` runs the emulated clock at the host's, which a sound card and
network audio need. On an idle host it always looked fine; on a loaded one CI-V stopped for
good (gate 28). The cause is not SCIF pacing or auto-baud: **the firmware crashes**. The CPU
ends in its undefined-instruction (`b .` at 0x20107024) or abort handler (0x20106f50), IRQs
masked, so the last CI-V byte stays in FRDR. Measured with `tools/rt_check.py` (CI-V on both
ports 4x a second, the 4 kHz tick counter at 0x20410008, vCPU CPU share, CPU mode; `--hog`,
`--cpus` and `--stop-ms` starve it on demand):
- The crashes are tasks resumed with another context's CPSR: the und frames show a return
  to ARM code (0x20216718, 0x20211b8c, after a `bl`) with T set, the abort ones Thumb-run ARM
  code's garbage (pointers like 0x02410670 for 0x20410670). They follow host starvation:
  pinned to one CPU, 30 ms SIGSTOPs every 0.3 s, or a loaded workstation (load 20: 3/3 crashed
  within 25 s). Without CI-V traffic it crashes too, slower. With the same SIGSTOPs under
  `-icount shift=1` it never does: there the clock stops while nothing executes.
- Without -icount the clock runs on while QEMU is descheduled, and every timer due in the
  gap fires at once on resume. **Fix (partial):** `qemu/patches/rt-clock-hold.patch` lets a
  machine cap that lead; the IC-9700 sets it to 250 us (`-M ...,rt-hold-us=N`, 0 off). A build host,
  16 emulators at once, 10 min each, CI-V both ports: 250 us 13/14 clean unstarved and 2/3
  with SIGSTOPs; 1000 us 2/4; 100 us 0/4; 50 us 1/4; no hold 0/7. Pinned with a busy loop
  on the same CPU it still crashes. Why a smaller hold is worse again is not understood.
- A second, separate loss: SCIF2 ([REMOTE]) re-initialises (SCR 0 -> 0x30 -> 0x78) while
  bytes arrive; a byte that came while RIE was off was never interrupted for (FSR 0x63, SCR
  0x78 at the end of a run). hw/rza1/scif.c now raises RXI when RIE comes on with a chardev
  byte waiting, as the chip does (RXI = RIE & RDF).
- Not the cause: the RTOS's ISR-to-task post queue (0x204f4848: write, read, count, capacity
  16, filled by 0x202e6784, drained by the SGI0 scheduler 0x202e66e4) was empty at every
  real-time crash. Overflowing it is its fatal error 2 (`b .` at 0x20106dac), which is how
  the firmware dies under `-icount shift=4/5` (too few instructions per ms for its interrupt
  load: posts outrun the lowest-priority SGI0). shift=2 and 3 ran 10 min clean.
- Disabling the DMAC audio streams, or the CI-V busy-sense wiring (rxd to P3_0/P4_8 and
  IRQ2/IRQ0), changed nothing; `-accel tcg,thread=single` does not run at all.

**Speed in real time** (the clock is real by definition; what lags is the firmware): its
4 kHz MTU2 tick reaches 2200-3800/s on an idle workstation, 900-2200/s on the build host under load,
because the ISR re-arms TGRA += 8000 after the audio pump, and a re-arm that lands behind
TCNT waits for the 16-bit wrap (2 ms). The vCPU thread is 55-80% busy, so the guest is
latency-bound, not saturated. Slower ticks mean slower key holds and fewer audio-pump passes
(DMAC stream overruns); the codec's USB audio is the FPGA side's and does not depend on them.

**Checked in real time** (workstation, rt-hold 250 us): `usb_check.py` PASS through the stand-in
pipes (hamlib 3081 CAT on MAIN/SUB, split, satellite; FT8 decoded from MAIN left and SUB
right; FT8 transmitted under CAT PTT decodes from tx-file; usb-af-dropped 0); LAN with the
eeprom-net seed: `icomlan.py probe`, `freq` (145.000 -> 145.100 after `enc MAIN_DIAL 5`), 2.6 s
of RX audio; MENU key and touch (SET icon) confirmed. In one run with a LAN client
connected, four taps came back "unconfirmed"; not reproduced since.

**Trade-offs:** real time needs a host core to spare and is still not crash-proof under
starvation; `-icount shift=1` is exact and never crashed but runs at 0.14-0.22 of real time,
too slow for a sound card. Use `--icount off` for live audio on a quiet host, `shift=1` for
anything that must not fail.

## CS1 block, 0x04000000 (FPGA register window; see gate 17)
A register window the firmware starts using around the first screen (the CS1 bus is 16-bit: CS1BCR 0x14890c00 has BSZ=01 and WE1 only; the firmware issues 32-bit transactions that the BSC splits into two 16-bit cycles):
- writes: +0x8 = 0x5501 (16-bit), and blocks at +0x400..0x454, +0x480..0x490,
  +0x500..0x520, +0x600, +0x738/+0x73c, +0xc00..0xc0c;
- reads: +0x0 is polled up to 10000 times, then the caller gives up;
- units at 0x04000800 + n*0x400 (main @0x20103134): status word at +0x10, whose
  low nibble and bits 8-11 are compared with a per-unit expectation in a table
  at 0x204b7fbc + 40*n (+0x26). On a match, DMAC ch1 is pointed at unit+0x40
  (N0SA 0xE8200040) and started (CHCTRL |= 5), so it pulls a block of data out
  of the unit.

This is a mailbox/FIFO device with several units. Candidates: the FPGA's own
register and data window (scope or audio blocks), or the C5517 DV-DSP's host
port. The service manual's RZ_CS1 net goes to whichever it is.

## Other unmodelled accesses seen so far (not blocking)
- 0xE8203000..0xE82049FF (ETHER, ARSTR at 0xE8204800): modelled since 23 Nov, gate 27.
- 0xE8200700: one access; not yet identified.
- 0xFCFE1A10-0xFCFE1A24: one write each (DRVCR/pin drive-strength area, not yet
  confirmed).
- 0xE800C800: one byte write.
