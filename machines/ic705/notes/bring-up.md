# IC-705 bring-up log

Firmware: official `705E140.dat` from icomamerica.com (MD5 `2c9c1d7f…`; main image MD5
`62fbe39f…`, matching SQ6EMM's patch input). Flash image from `tools/build_flash.py`, boot
loop `tools/probe_boot.py`. Addresses are 705E140 main-image addresses (load 0x20005000)
unless marked J140.

## Sources

- **IC-705 Service Manual** (Icom, May 2021 supplement), public third-party mirror:
  https://www.passion-radio.com/index.php?controller=attachment&id_attachment=787 .
  A local copy is in `private/ic705/docs/`. Page numbers below are PDF pages.
- **BI1BIF/IC-705-Firmware** (https://github.com/BI1BIF/IC-705-Firmware), an independent
  705 firmware project with a Unicorn-based harness that runs J140 routines.
  `docs/HARDWARE.md` maps the board from the service manual, and
  `docs/IC705_SD_RESOURCES.md` traces the SCIF3 sub-CPU wait, power key and first I²C
  request on J140. The repo carries no licence, so we use its facts with credit and copy
  none of its code. Its J140 addresses differ from E140's by small offsets.
- SQ6EMM's BYOF repo for the .dat format and flash layout.

## Board map (service manual, via BI1BIF's HARDWARE.md unless noted)

| Block | Part | Link to the main CPU |
|---|---|---|
| Main CPU | IC701 R7S721001VCBG (RZ/A1H, 10 MiB SRAM) | — |
| Sub CPU | IC901 STM32L051R8H6 (Cortex-M0+, 64 KiB/8 KiB); its image is `aux2` in the .dat | SCIF3: P5_2 SCSCK, P5_3 SCTXD, P5_4 SCRXD; P7_9 = SCACK (MAIN 6/8, 7/8) |
| IF DSP | IC202 ADSP-21478 (ADI SHARC) | via FPGA; RTTY data `RTD` to P0_5 |
| DV DSP | IC602 TMS320C5517 (D-STAR) | serial audio + control lines |
| FPGA | IC521 10CL025 (Cyclone 10 LP) | ADC/DAC, IF DSP |
| Boot flash | IC704 IS25LP128F (16 MiB QSPI) | SPIBSC, XIP 0x18000000 |
| EEPROM | IC705, IC706 GT24C1024 (128 KiB each, I²C) | J140's first transaction writes `A6 FD 80 80 00` (BI1BIF says RIIC0) |
| Charger | BQ25703A, I²C 0x6B | RIIC1 (observed) |
| USB charger detect | MAX14656, I²C 0x35 | RIIC1 (observed) |
| RTC | RX8130CE (I²C 0x32); its 1 Hz update interrupt on IRQ0 drives the radio clock (hw/rx8130.c) | RIIC1 |
| FPGA flash | IC553 IS25LP016D (2 MiB) | FPGA side |
| WLAN | IC1101 CC3120MOD (own 4 MiB flash); its image is `wlan` in the .dat | RSPI1, host IRQ = GIC 445, nHIB P2_1 (firmware; see "WLAN module") |
| GPS | Sony GNSS module on SCIF2, ASCII commands (see "GPS module on SCIF2") | SCIF2 |
| Bluetooth | IC1131 Hosiden HRM1016 (CSR8670); FE F1 control and FE FE CI-V at 38400 baud; hw/btmodule.c (see "Bluetooth module") | SCIF4 (P7_1 TxD4, P7_2 RxD4; SM PDF p45) |
| USB | IC1221 TUSB2046 hub, IC1191 PCM2901E audio codec | USB0 in function mode behind the hub: two CDC-ACM ports, A = CI-V (see "CI-V over USB") |
| Audio codec | AK4951 or TLV320AIC3105, depending on board revision | |
| Audio into CPU | `DCX_REC` to SSIF0 (recorder AF), `DCX_LAN` to SSIF5 | |
| Power | PWRK (power key) on P8_7, PWRDS (POWER LED) on P10_3, SCRES (sub CPU reset) on P10_7, VBUS (low = USB cable in) on P3_9, DCIN on P7_8, BTDET on P5_9 (service manual PDF p45, checked by eye; first labelled USB_INT here, which is P5_10) | |
| LCD | 4.3" 480×272, parallel RGB from VDC5 | |
| RTOS | CMSIS-RTOS RTX (Icom's manual lists it in its licences) | |

## Boot gates, in the order 705E140 meets them

1. **ADC single conversion, 0x201185c8.** Boot polls ADCSR for ADF=1 and ADST=0 after a
   conversion started from the MTU2 ch4 tick ISR. Fixed in hw/rza1/adc.c.
2. **RTOS tick and timeouts.** The system tick is MTU2 TGI4A (TGRA_4=8000), and the
   SCACK wait times out on TSR_0 TGFB. hw/rza1/mtu2.c now models the part.
3. **Sub-CPU handshake, 0x201209a0 / 0x20121e38.** The main CPU configures SCIF3, sends
   a frame by DMAC ch15 (to FTDR 0xE800880C) and polls SCACK (P7_9). On timeout it
   enables SCIF3 receive and waits with busy state 2 for a reply frame. Per BI1BIF's
   J140 trace, a frame `FC 00 39 FE` (FC start, FE end) clears busy. The main CPU
   listens first; `tools/subcpu_sim.py` sends reports unprompted and gets boot past this.
4. **Power key and the power-cycle reset.** With PWRK (P8_7) released, the board code
   idles in the power-state loop (0x2011d6ec reads P3_9 VBUS and P7_8). With it held,
   the firmware arms the watchdog, resets, and the loader and main image come back up
   into board bring-up (matches BI1BIF's J140 trace: the loader's wake section sets
   PWRDS, P10_3).
5. **USB0 VBSTS poll, 0x202461a0.** Millions of INTSTS0 reads; hw/rza1/usb.c answers.
6. **Charger and charger-detect on RIIC1** (after the reset). BQ25703A at 0x6B
   (service manual parts list), configured as a 2S charger: ChargeOption0 = 0x860F,
   MaxChargeVoltage = 0x20C0 (8.384 V), MinSystemVoltage = 0x1800 (6.144 V), then
   0x30-0x3B. MAX14656 at 0x35. Models: hw/ic705_i2c.c. riic.c's 7300-tuned phase
   machine mis-sequenced these transfers. hw/rza1/riic_v2.c models the controller as the
   part, and the machine attaches the slaves to its "i2c" bus.
7. **RTC, RX8130CE at 0x32** (RIIC1), next on the same bus. hw/rx8130.c. The firmware
   sets extension 0xD0 and a 0x19A countdown.
8. **Deep-standby wake cause, DSFR 0xFCFF1808.** The loader and board code decode DSFR
   bit by bit (13, 10, 4, 3: 0x2007bbac) as wake sources. Reading 0 means "nothing woke
   us", so the firmware powers down and resets, every time. With DSFR = 0x8400 (bit 10,
   the PWRK wake per BI1BIF, plus IOKEEP) it boots once and carries on. The board seeds it
   at power-on and on a PWRK wake only (see "POWER key and power-off").
9. **Relay shift-register stream, DMAC ch10 to PSR6 (0xFCFE3118)**, with MTU2 ch2. The
   firmware waits for DMAINT10 (0x2011f280). Covered by main's dmac_is_gpio_psr (3583475).
10. **RSPI0.** The firmware polls SPSR (0xE800C803) TEND, then streams over DMAC ch5.
   RSPI3 (0xE800E000) is configured too. hw/rza1/rspi_v2.c models RSPI0-4 with an SSI bus
   per channel. The peers are not yet identified (FPGA or DSP control, or the CC3120 WLAN);
   nothing is attached, so reads return 0. (Later: RSPI0 is the DV DSP, RSPI3 the IF DSP/FPGA,
   RSPI4 the FPGA flash, RSPI1 the CC3120.)
11. **SSIF0/3/5 idle, 0x200ff4c8.** Boot waits for SSISR.IIRQ on all three. hw/rza1/ssif_v2.c
   (SSIF0-5, board audio peer interface). No audio peer yet.
12. **Touch controller BUSY, 0x2008e8cc.** A TSC2046-style controller bit-banged on P3_4/5/6
   (DCLK/DIN/DOUT), P3_10 CS, P3_11 BUSY, P3_12 PENIRQ (schematic MAIN 6/8, nets TW*). The
   model, hw/tsc2046.c, waits on gpio's per-pin lines from the SoC refactor. Passed for now
   with a local hack holding BUSY and PENIRQ high.
13. **First pixels.** The stock UI draws: the main screen under an error dialog. Text needs
   the flash's upper half: slot B at 0x600000 and body[0x600000:] (fonts) at 0xC00000,
   now built by tools/build_flash.py.
14. **Settings EEPROMs on RIIC0** (0x50-0x53 NACKed about 80k times in 60 s). Two GT24C1024
   as four 64 KiB AT24C halves, blank. The UI is in Japanese, probably because
   region/language comes from a factory record that blank EEPROMs lack.
15. **Current gate: 「サブCPUが正常に動作していません。」** ("sub CPU not operating normally").
   Findings so far:
   - SCIF3 runs **clock-synchronous** (SMR = 0x80, SCSCK on P5_2). The main CPU clocks
     the link and receives only in windows it opens (SCR RE). The sub CPU cannot push
     reports at will; SCACK (P7_9) is its ready line. The socket stand-in's unprompted
     reports mostly land while RE is off, and the status mirror (0x20499553, 54 bytes)
     stays zero.
   - The parser drops any frame whose decoded length reaches 0x38, so a full 54-byte
     report must be split (the stand-in now sends 27-byte chunks).
   - Main's frame builder is 0x20120960 (commands 1, 2, 4 once at boot; 3 periodically
     with a 12- or 22-byte payload). Mirror bytes rel 2-7 are formatted as a "x.y-z"
     version/date, and rel 31-50 are ten 7-bit-packed 14-bit values (dial, pots and
     power/temperature measurements).
   - The "online" flag (0x203e1b30+0x270) is set unconditionally in board init
     (0x200788ec), so the error comes from report content or a missing reply, not from
     that flag.
   Next: the request/reply sequence from the STM32 image (aux2), then a C board model
   behind the SCIF board-peer hook that answers inside the main CPU's receive windows.

## Sub CPU accepted (gate 15 closed)

Two things were missing, both in hw/subcpu.c now:
1. **The SCACK handshake.** With SCACK (P7_9) high, the main CPU pulls P7_11 low to request
   a transfer and waits for SCACK to drop as the acknowledgement. Only then does it send
   (frame builder 0x20120960); otherwise it times out and the send returns 1. SCACK had
   been a fixed idle-high pin, so the main CPU never transmitted. The model now answers
   the request; the main CPU sends frames such as FC 0C 1F FE and the online flag
   (0x203e1b30+0x270) stays 1.
2. **Two ASCII version strings in the report.** 0x201213b4 formats report bytes 3-8 into
   S2+0 and bytes 9-14 into S2+8 as "X.YY-ZZZ". 0x200799f0 then requires S2+0 =
   "1.20-E00" (a J radio branches on 'J' at S2+5), and treats S2+8 = "0.00-000" (the
   default, no report) as "sub CPU not working" and "0.01-000" as wrong. The model reports
   "1.20-E00" and "1.01-E00" (1.01 per Icom's release notes).

The same routine (0x200799f0) then compares version fields from the radio side:
S2+0x10 with "3.06", S2+0x1d and S2+0x2a with "3.00", and S2+0x37 with "1.41". The UI
language turned English once the sub CPU reported.

## Radio side (gates 16-19, all closed)

16. **IF DSP/FPGA identity: RSPI3, not RSPI0** (hw/dspfpga.c). 0x20118e00 writes SPCR=0xE8
    and four SPDR bytes at 0xE800E000 by programmed I/O. Words are 32-bit and class-tagged.
    The identity query is 0xE0000000|rec<<1|half; the reply is class F, formatted by
    0x2011955c. Replies are not clocked out with commands. The DSP raises **P7_6** while it
    has data; the poll state machine (0x20118e68) then clocks FF FF FF FF and parses only
    that read (0x2011913c state 6, 0x20118fa4 files by class).
17. **Radio-side power-up is gated on P1_7** (0x2007b2f0). P1_7 sits on a pulled-up I2C
    line, so it is high on a real board. Low skips FPGA configuration and the DV DSP start.
18. **FPGA configuration** (0x2011d1d4) uses Altera passive serial: P2_2 nCONFIG, P2_3
    nSTATUS, P2_7 CONF_DONE (hw/fpgacfg.c). RSPI4 is the FPGA's configuration flash
    (IS25LP016D, QEMU m25p80). Its contents are the package's "dsp" part (2 MiB). The CPU
    reads it with READ 0x03 commands, and the FPGA takes the data off the same wires. Two
    RSPI behaviours were needed (rspi_v2): SPDR bytes written before SPE wait in the buffer,
    and SPDCR.TXDMY clocks dummy frames for the receive-only DMA (ch1, 0x7FFF8 bytes).
19. **DV DSP (C5517) on RSPI0** (hw/dvdsp.c): 45-byte DMA transactions (ch13 TX, ch5 RX).
    A message is `len type data… FF`, with FF idle. **P3_8** is the DSP's "data waiting"
    line. 0x201fb8e8 waits for a report, then sends a type-0 request. The 22-byte type-0
    reply has "1.41" at data bytes 8-11.

After 19 the stock firmware shows the main screen with no errors (about 110 s of host time
under -icount shift=1 then; about 33 s of QEMU CPU after the boot-speed work below).

## Boot speed (22 Nov 2026)

Tool: `tools/bench_boot.py --runs N` boots headless, compares a screendump with a reference
main screen (private/ic705/bench/, `--make-ref`) every poll, and reports wall, guest and QEMU
CPU time to the first match. The workstation runs at a load average of 40-100 from other sessions, so
wall time for one configuration varied 2-3x; CPU time stayed within a few percent and is the
number to compare. On an idle host wall time is about the CPU time.

| | QEMU CPU to main screen | wall (load 80-100) | guest time |
|---|---|---|---|
| before: -icount shift=1, sleep on | 101 s | 227 s (126 s at load 40) | 14-26 s, varies with load |
| after: shift=3,sleep=off + model fixes | 33 s (5/5 runs, 32.9-34.0) | 55-68 s | 10.8 s, deterministic |

Why it was slow: almost all of it is the firmware polling the OSTM counter (delay loop
0x20005b6c and its relatives) for fixed stretches of guest time. Under -icount every MMIO
access in the middle of a translation block is an I/O exit (cpu_io_recompile, a longjmp and a
one-instruction block), so a polled microsecond costs host microseconds. At shift=1 the guest
needs four times the polls of shift=3 to see the same time pass. Guest time per host second
was 0.03-0.1 during the waits.

Where the time went before (shift=1, guest seconds, wall at load ~40):
- FPGA load, 2.1 s (~30 s wall): the DMAC paced RSPI4 at the 7300's fixed 4 us/byte. Real
  RSPI4 rate (SPBR 1, 16.7 Mbit/s) is 0.13 s. Fixed by dmac "rspi-rate" (hw/rza1, default
  off), which the 705 machine sets.
- DV DSP version, 2.1 s (~25 s): 0x201fb8e8 listens 2 s (0x1e8480 us) for the DSP to announce
  itself before asking. hw/dvdsp.c now queues its type-0 report 100 ms after reset.
- IF DSP boot, 2 s (~20 s): gate 20 below; nothing drove P7_6/P7_7, so the firmware skipped
  the load and timed out. hw/ifdspboot.c.
- Splash screens after the RTOS starts: idle, sat out in real time with sleep on.

20. **IF DSP slave boot (0x2011d3e0)**. The CPU opens a flash READ on RSPI4, releases the DSP
    with P7_5, then clocks 0x40000 bytes one 32-bit word per RSPI4 SPRI interrupt (IRQ 283,
    0x2011d378) while the DSP takes them off the data line. P7_6 is flow control: low pauses
    the stream and arms IRQ 521 (the P7_6 pin interrupt, handler 0x2011d35c), which resumes
    it. P7_7 reads high while the DSP's loader runs (the CPU streams while it is high, at
    0x2011d514), low when the load is done, then high once the program runs (0x2011d5a0
    waits for that, 20 ticks of 0x20380bce, about 2 s, before giving up; the result is
    ignored). The IF DSP command sequence afterwards is unchanged.

Where the 33 s goes now (shift=3,sleep=off, QEMU CPU):
- 0-1.3 s guest (radio side, FPGA, both DSPs): ~3 s.
- Bit-banged I2C EEPROM read on P1_0/P1_1 (GPIO, 0x2005d0d0 per byte, 0x2005e2dc per chunk
  of up to 64): over 100 KiB, each bit a few GPIO MMIO accesses with ~150 NOPs between.
  1.3-5.6 s guest, ~11 s. Nothing models a slave on those pins, so SDA reads low (ACK, data
  0x00).
- RIIC0 EEPROM transfers (0x2005bb18), polled with 1 us delays: 5.6-6.4 s guest, ~4.5 s.
- RTOS, splash screens, main screen: 6.4-10.8 s guest, ~15 s. Dominated by audio: the
  firmware reads SSIF0/3/5 FIFO data (and writes SSIF0) by PIO at about 97k words/s each,
  about 17k interrupts/s, about 620k MMIO accesses per guest second.
What is left is MMIO under -icount, which costs the same per access whatever the shift; making
it cheaper needs QEMU's I/O-exit path, not the models. Running without -icount fails the
DSP/FPGA version check ("DSP/FPGA firmware is wrong version"), and shift=auto had not reached
the main screen after 150 s.

## Inputs that must idle correctly

- P1_6 TCON and P1_7 high (pull-ups); P4_13 EKEY high (TCON and EKEY are the external
  antenna tuner's control/start and Key lines, active low, 0x2010b3dc; not the [KEY] jack). P5_5 MICPTT low (the microphone PTT, active high at the CPU; see Transmit).
- ADC H (ch7), the battery: 0x380, a full battery. At mid-scale the radio refused to transmit.
- P1_0, P1_1 high: RIIC0's SCL/SDA, which the EEPROM driver also bit-bangs.
- ADC E, F, G (0x3c0): E and F are the [KEY] jack's DOT and DASH (0x2008de40; <= 372
  closed), G the HM-243 microphone's key ladder (0x2008dc10). At mid-scale they decode as
  held keys, and the radio tuned itself downwards at about 9 steps a second.
- MTU2 ch1 is the main dial in phase-counting mode (hw/rza1 mtu2 "phase" input).

Sub-CPU report bytes 51/52 are the 16 front-panel keys (active high). Byte 52 bit 0 is
M.SCOPE: `qom-set /machine/subcpu status 34:01`, then `34:00`.

## DV DSP messages (24 Nov 2026)

705E140's RSPI0 receive dispatcher is **0x201ffc0c**, its length check
**0x201ffe0c**, transmit builders **0x202019f4..0x20201f48**, and the ISR-to-task
consumer **0x20202128**. The following tables come from those routines; the
9700's `notes/firmware/09-dstar-dvdsp.md` was a useful lead, but its addresses and
interpretation of operating bit 0 must not be carried over to the 705.
All numbers in the length columns are hex. A frame is `L type payload FF`,
where L counts type, payload and terminator (payload size = L - 2).
Each exchange clocks 45 bytes, padded with FF. The model sends one whole report
per exchange: starting a 45-byte header behind a shorter report would split it
across exchanges. P3_8 stays high until every queued report has been clocked out.

**Main CPU to DSP:** configuration payloads are retained by `hw/dvdsp.c`.
There is no separate configuration-ACK opcode in the firmware's receive
dispatcher. The minimal model acknowledges accepted settings with its current
type-02 state, rather than echoing command types that mean something different
in the other direction. It makes no claim about the real DSP's precise response
schedule or the meaning of the opaque tuning parameters.

| Type | L | Payload / firmware use | Model |
|---|---|---|---|
| 00 | 03 | One-byte version/status request | Existing 00 version reply |
| 01 | 08 | Six operating bytes; setters at 0x202009b0..0x20200d44 | Retain; report 02 |
| 03 | 29 | TX header, 39 bytes without PFCS | Retain; report 02 |
| 05 | 03 | One configuration byte | Retain; report 02 |
| 07 | 09 | Seven data/slow-data configuration bytes | Retain; report 02 |
| 30 | 12 | Six BE halfwords, two bytes, one BE halfword | Retain; report 02 |
| 31 | 0C | Five BE halfwords | Retain; report 02 |
| 40 | 04 | Two configuration bytes | Retain; report 02 |
| 70 / 77 | 10 | Fourteen-byte queue A / B DV frames | Unmodelled |
| 72 | 02 | Queue room request | Unmodelled |
| 74 / 76 | 29 | Queue A / B headers, 39 bytes | Unmodelled |

**DSP to main CPU:** the complete E140 accepted-type/length list follows.
Only the normal receive path is injected; queue/gateway and voice decoding are
outside this model. Addresses are raw receive slots unless otherwise stated.

| Type | L | Filed at / meaning | Model |
|---|---|---|---|
| 00 | 16 | 0x205d9f4a: 20 version bytes, bytes 8..11 = "1.41" | Power-on and requested version |
| 02 | 04 | 0x203812b4: two state bytes, consumed at 0x205d9e74; byte 0 bit 3 = normal RX active | Configuration response; injectable state |
| 04 | 2C | 0x205d9f5e: 41-byte radio header + DSP status; normal copy 0x205d9e76 | Injectable header |
| 06 | 04 | 0x203812b6: two bytes, event bit 4; full meaning unconfirmed | Unmodelled |
| 08 | 09 | 0x205d9fc0: 12-entry ring of seven-byte decoded slow-data blocks | Injectable slow data |
| 09 | 05 | 0x203812c4: three bytes, event bit 5; full meaning unconfirmed | Unmodelled |
| 0C | 04 | 0x203812b8: two bytes; byte 1 bit 6/7 selects other paths; zero ends normal RX and clears RX-active | Injectable end |
| 41 | 08 | 0x203812d0: six bytes, global event bit 6; meaning unconfirmed | Unmodelled |
| 60 | 10 | 0x205d9f88: 14-byte DV frame, forwarded by gateway path | Unmodelled |
| 71 / 78 | 03 | 0x203812a5 / a7: queue A / B sequence ACK | Unmodelled |
| 73 | 03 | 0x203812a6: queue room | Unmodelled |
| 75 | 2C | 0x205d9f96: queue header | Unmodelled |

**Mode is also a wire.** 0x2020056c drives **P7_14** high to sleep the DSP when
DV is not selected, low to run it. The machine wires this to the model's `sleep`
input; read-only `/machine/dvdsp` `enabled` reflects it. Type-01 payload byte 0
bit 0 is controlled by 0x20200ac0 from the TX state at 0x2020323c, not a DV-mode
enable. Switching from USB to DV by CI-V (`06 17 01`) wakes P7_14 and sends
operating configuration without setting that bit.

**Header field meanings:** JARL's public [D-STAR specification](https://www.jarl.com/d-star/)
defines flags[3], RPT2[8], RPT1[8], YOUR[8], MY[8], MY suffix[4], PFCS[2], in that
order. RPT1 is the access/source repeater, RPT2 the onward repeater or gateway,
YOUR the addressee (`CQCQCQ` for a general call), MY the caller, and the suffix
supplemental identification. Callsigns are space padded, not NUL terminated.
The corresponding byte offsets are 0, 3, 11, 19, 27, 35 and 39. PFCS is reflected
CRC-16/CCITT, polynomial 0x8408, initial/final XOR FFFF, low byte first
(`123456789` gives `6e 90`). These field offsets are independently confirmed by
the E140 accessors at 0x20201558..0x202016a0. No JARL PDF was available locally
for this offline run; the reference identifies the standard, not a fetched copy.
The test generates its own ordinary DV header, with synthetic `N0EMU /EMU`,
`N0EMU  B`, `N0EMU  G` and `CQCQCQ` fields; no captured Icom header is used.

The 20-character text message is **slow data, not part of the radio header**.
The DSP reports an already descrambled six-byte block (two three-byte slow-data
fields) plus a status byte. Blocks `40`..`43` followed by five text characters
each form the message. Status 00 selects normal RX. 0x2020471c dispatches these
blocks and 0x2020435c assembles them; 0x202043f4 publishes the completed text at
0x203e24a5. The model does not scramble/FEC-decode on-air bits or decode AMBE.

`qom-set /machine/dvdsp event "02 08 00"` queues an RX-active report. The string
is type then payload as space-separated hex; length and FF are added by the
model. Accepted types are 02/04/08/0C with exactly 2/42/7/2 payload bytes.
Malformed/unsupported events, injection while asleep and queue overflow return
QMP errors without changing the queue. `commands`, `configurations` and `events`
are read-only counters reset with the device. This interface supplies decoded
DSP events only: it never edits guest RAM or draws callsigns itself.

`tools/dv_rx_check.py` (use the emu Python environment) boots stock E140, selects
145.670 MHz DV over emulated USB CI-V, queues state plus header together, sends
four text blocks, then ends reception. It checks the application's header and
message copies, opens **MENU > page 2 > CD (RX HISTORY)** using sub-CPU keys and
touch, and checks the saved entry loaded into the UI's RAM at 0x203e2585:
caller/suffix +1, RPT1 +0x0d, RPT2 +0x15, YOUR +0x1d, message +0x31. This readback
is separate from the SPI and current-call buffers and requires the firmware's
normal history/EEPROM path. `--caller`, `--rpt1`, `--rpt2`, `--message` replace
the synthetic content. QMP uses stdio and CI-V uses local FIFOs; no networking.
Screens/logs stay in private/ic705/runs or an external `--out` directory.

Validation with stock 705E140: the receive check passes, including the saved
history fields and malformed-event rejection. The LCD shows `RX: N0EMU /EMU`
and RX HISTORY shows `HELLO FROM EMULATOR`. `regress_boot.sh` passes with its
existing EXPECTED hash; no shared hw/rza1 or hw/parts files changed.

## Audio and band scope (hw/audio.c, hw/dspfpga.c)

- P2_9 is SSIWS0, clocked at 48 kHz (gpio "clock-pins"). 0x200ff160 starts the audio pumps
  (flag 0x20380874) only after seeing it toggle.
- SSIF0 L carries receive audio into ring 0x204014A2. SSIF3 L feeds the RTTY spectrum,
  SSIF3 R the RF spectrum, and SSIF5 the LAN audio. The source is QOM /machine/audio "af"
  or IC705_AF: band (the default: beat notes of the model's carriers in the passband), off,
  tone:HZ:LEVEL, or file:PATH (16-bit WAV at 48 kHz). See "The band" below.
- Optional `-chardev socket,id=audio,path=ASOCK,server=on,wait=off` (or a file/pipe
  backend with `id=audio`) streams the speaker's receive audio as **s16le mono 48 kHz**.
  It uses the same sample as SSIF0 L, before its 24-bit rounding, then applies AF gain
  and the speaker mute; SSIF/recorder audio and the S-meter stay before AF gain.
  No backend means no output work. Samples follow the guest clock, so a slow host can
  produce playback gaps. Writes never block the guest: a 40 ms queue retains the newest
  samples, drops the oldest whole samples if full, and clears on disconnect/reconnect or
  reset. An odd short write leaves one pending high byte; that byte is retained to finish
  its sample before fresh whole samples, so dropping cannot shift s16le framing.
  Read-only `/machine/audio` properties: `af-gain` (0..255), `rx-open` (effective speaker
  gate), `audio-samples` and `audio-dropped` (lifetime counts while connected).
- **705E140 speaker controls [confirmed: trace]:** `50xxxxGG` carries the AF index
  in its low byte. The full-range fpctl sweep and the main CPU's compensation-table
  reads are documented in [af-gain.md](af-gain.md), with all 101 observed detents in
  [af-gain-705e140.csv](af-gain-705e140.csv). The complete word reaches the audio
  peer and is visible as `af-word`; `af-gain` remains its low byte.
- **Speaker gain law remains unresolved [inferred]:** the DSP's conversion from that
  index to PCM amplitude is unknown. The model still uses its explicitly labelled
  legacy square estimate. `audio_out_check.py` no longer compares that estimate
  against itself: it exits 2 by default. `--transport-only` runs trace-derived word
  comparisons and PCM transport/mute checks, without certifying amplitude.
- **Speaker squelch [confirmed: trace, 24 Nov]:** `01` bit 11 is the gate:
  `01845e50` open -> `01845650` closed after CI-V `14 03 0255`, then back after
  `14 03 0000`; `15 01` reads 1 -> 0 -> 1. RX also mutes while `00` bit 23 says TX.
  Beeps, voice playback, sidetone and microphone/modulation are outside this receive
  path [inferred].
- **Hearing it in the web panel:**
  `emu/.venv/bin/python3 machines/ic705/tools/webpanel.py --bind 127.0.0.1 --audio --af tone:1000:0.25`
  exposes `/audio.pcm` and a **Sound** button. The page starts its Web Audio context only
  after a tap; it schedules 10 ms blocks at most about 40 ms ahead and cancels old
  scheduled audio when a burst runs ahead. It reports emulator speed/gaps.
  Multiple browser listeners share one chardev connection; each retains at most two
  20 ms chunks (40 ms) and loses the oldest chunks if it falls behind. The last
  listener leaving disconnects the chardev. Without `--audio`, `/audio.pcm` returns 404.
  Host checks (24 Nov 2026): `machines/ic705/tools/audio_queue_check.sh` passes a
  one-second stall and every possible nonempty short-write length, verifying the exact
  retained sample sequence, drop counts, 40 ms bound and odd-byte framing.
  `emu/.venv/bin/python3 machines/ic705/tools/webpanel_test.py` passes 6/6, including
  the actual listener queue and the page's JavaScript executed in Node with a stalled
  Web Audio clock and fragmented PCM. These bounds apply to each application queue;
  OS/HTTP transport buffers and the audio device can add latency.
  Manual browser check (not run in the headless sandbox): open `http://127.0.0.1:8805/`,
  wait for the main screen, click Sound and hear the 1 kHz tone. Turn AF/RF-SQL clockwise
  and counterclockwise to hear the level change; take AF to zero and back. Change the
  RX source to `off` and back to `tone:1000:0.25`; verify silence and return of the tone.
  Toggle Sound off/on, then open a second tab and verify both play, and closing one leaves
  the other playing. A default `band` source is silent at 14.100 MHz; tune to 14.104 MHz
  to hear the model's 14.105 MHz carrier as a 1 kHz beat. For interactive playback use the
  panel's default `-icount shift=1`; host load can still cause gaps.
- Scope stream (receiver 0x201204d8; only word 0 of each 36-word DMA block is checked):
  - Header: 01 in bits 31:30, the tag nibble in bits 19:16, the data offset in bits 15:8.
  - Then 238 words, each with 10 in bits 31:30 and two 9-bit points.
  - The tag is echoed from the CPU's 0x30xxxxxx RSPI3 word.
  - 0x201203b4 maps raw to 0-160 with offset u16[0x203e1bb6]/5-80 (-40 at the default).
  - Published points are at 0x203e1bb8, with the new-data flag 0x203e1d93.

## The band, the S-meter and the TX indicator (22 Nov 2026)

### What the CPU tells the IF DSP (RSPI3, hw/dspfpga.c)

| Word | Meaning | Evidence |
|---|---|---|
| `13xxxxxx` | receive frequency, bits 23:0 in 100 Hz | 14.100.20 sends `130226ca`; a 10 Hz step sends nothing |
| `12xxxxxx` | resolved scope-window midpoint offset from RX, Hz, signed 24-bit | `120005dc` (1500) once M.SCOPE is on in USB: the default "filter centre" type; built by 0x2011fc24 |
| `30xxxxxx` | scope config: bits 23:20 tag, 17:8 full width in kHz, 4:3 sweep SPEED | `30103206` at +-25 kHz; same builder |
| `31xxxxxx` | span-dependent decimation/compensation (9-bit and 7-bit fields, bit 16) | not applied again to synthetic RF bins; see [scope.md](scope.md) |
| `01xxxxxx` | bit 0 toggles once when PTT is pressed (`01845e50` -> `51` -> `50`) | see Transmit |
| `80000000` | idle poll, about 1 kHz | |

### Replies the CPU files by class (0x20118fa4 into 0x20498770 + 4 * class; 0x2011e024 unpacks)

- Class 1 (9 aliases to it, bit 31 to 0x203e1ea8): bits 25:16 are the raw S-meter, filed at
  0x203e1ea6. Bits 11:10 = 1 sets a flag, 2 runs a sequence-number stream (0x2011e448).
- Class 0: bit 15 -> 0x203e1e6d (1 or 2: transmit feedback that the TX state machine checks),
  bit 5 -> 0x203e1e68, bit 4 -> 0x203e1e69 (BI1BIF: early keying feedback), bit 8 -> 0x203e1ef7.
- Class 2: bits 23:16 -> 0x203e1e7c when 0x20118c24 allows (probably ALC). Class 7: signed
  14 bits -> 0x203e1ee0. Class 8: bits 25:16 into the class-1 slot's upper half, plus flags.
- Not modelled yet: everything but class 1 and the class-F identity.

### The model's band

dspfpga.c holds a fixed list of carriers at absolute frequencies (14.088 -85 dBm, 14.0935
-100, 14.105 -60, 14.1123 -79, 14.1175 -97, plus 7.074, 21.074, 28.074) over a -125 dBm floor.
The scope plots each where it falls in [centre - span/2, centre + span/2], centre = frequency
+ the 0x12 offset, so tuning walks them across. The S-meter is the power within +-1.5 kHz of
the passband centre, or the "af" tone/file level if louder (0.25 of full scale = S9), sent as
a class-1 word about 60 times a second in place of an idle poll. With "af" = band, the audio
is each in-passband carrier's beat |carrier - frequency| at an AGC'd 0.2 of full scale.
Receive modulation mode is not decoded. `qom-set /machine/dspfpga inject 10fc0000,...` queues raw reply words.

Scope modes were checked on 24 Nov 2026: the CPU resolves FIX edges and SCROLL-C/SCROLL-F
into the same midpoint offset and full width. All eight spans (±2.5 through ±500 kHz) use
that window. Sweep SPEED reaches the model in `30` bits 4:3; REF and the separate
Waterfall Speed setting are CPU-side. [scope.md](scope.md) records the words, controls,
resolution limit and the fpctl pixel-column check (`tools/scope_check.py`).

Verified: S0 at 14.100.00; S9+13 (raw 0x13e) at 14.102.55 with 14.105 in the passband, and
the waterfall shifts with the dial; S9 (raw 0xfc) with IC705_AF=tone:800:0.25; at 14.102.55
the receive ring 0x204014A2 holds a 2.45 kHz sine at 0.2.

### S-meter calibration and the bit-banged EEPROM bus

0x200b45cc maps the raw level through the S-meter adjustment, three u16 points per band (HF,
50, 144, 430; band from the table at 0x20307a9c) at 0x203ebd97, onto 0/8191/16383 = S0, S9,
S9+60 (the service manual's adjustment uses -97, -73 and -13 dBm). With all points 0 the
interpolation divides 0 by 0 between the last two and returns S9 whatever the input: the
permanent S9.

The record (404 bytes) lives at logical EEPROM address 0x3FD00 and is read by 0x200068f8.
It was always zero because the EEPROM driver **bit-bangs RIIC0's own pins**: SCL P1_0 via
PSR1, SDA P1_1 via PMSR1 (released or pulled low) and PPR1 (0x2005bc8c start, 0x2005d698
send, 0x2005d0d0 receive). With nothing on those pins every read came back blank, so every
boot took the first-power-up path and nothing written was ever read back. ic705_i2c.c's
ic705-i2c-bitbang (QEMU bitbang_i2c) now decodes the pins onto RIIC0's I2CBus. Addressing:
logical bit 6 picks the chip, the rest shifts down a bit (0x2005c32c); device 0x50 | chip << 1
| A16 (0x2005d660). The firmware's default record (0x202d78f4, written on first power-up)
gives HF 61/252/558, 50 MHz 57/249/552, 144 117/213/519, 430 111/195/500; the model's raw
scale uses the HF points. The signature at logical 0x3FF80 is "SX4075 V1.91-000Chip2" /
"...Chip1", space padded to 64 bytes each (0x20077ce0); the EEPROMs are still blank at power-on,
so the first-power-up path still runs every boot (it now shows the battery and "RF Power (HF)
50%" start-up screens first, as a real 705 does).

### The TX indicator

Top left is the TX indicator (Icom's Japanese manual via BI1BIF): red outline = receive,
solid = transmitting, dotted = out of band, grey = transmit inhibited. It was grey, and the
radio was never transmitting (0x203806f4 bit 7, the published TX state, stayed 0). Grey comes
from 0x20095704 when 0x203806f5 & 0x48 or 0x203806f6 bit 0. Bit 0 is set by 0x200607dc while
the 10-bit reading at 0x203e1dd0 is <= 6 or >= 983. That reading is sub-CPU report bytes 43/44
(the seventh of ten 7-bit-packed values, 0x201215b4), which the model reported as 0; it now
reports 150 (also below 0x2000bbcc's error threshold of 382). Which sensor it is is unknown.
The icon is now the red outline.

### Transmit (22 Nov 2026)

A PTT now transmits: solid red TX icon, Po at the RF POWER setting, SWR 1.0, ALC in its zone,
Vd 7.4 V, Id 0.9 A at 2.5 W; on release the radio returns to receive with the main screen
pixel-identical to before. `qom-set /machine ptt true|false`, or the webpanel's POST /ptt.

**The PTT line is P5_5 MICPTT**, not P4_13. The service manual's CPU sheet (PDF page 45 in
`pdftotext -bbox`: each net label sits about 2 pt above its pin) names P1_6 TCON, P1_7 SCEN,
P1_8 PHOTOL, P1_9 IDL, P1_10 FORL, P1_11 REFL, P4_13 EKEY, P5_5 MICPTT, P5_6 BTPTT.
- MICPTT is high while pressed (gpio idles it low). 0x2011df58 copies it to 0x203e1e6b.
  0x201095f8 debounces it (a count of 35 to press, 20 to release) and sets bit 10 (0x400) of
  the request word, filtered into 0x203809b0. A CI-V request uses 0x8000 (BI1BIF).
- P4_13 EKEY was first identified here as the KEY jack. It is the external antenna tuner's
  Key line: the service manual's [TUNER] jack table ("Start / Key: External antenna tuner
  control signal"), buffered through IC161 (SN74LVC3G04) to EKEY and TCON. The [KEY] jack is
  ADC E/F (see "CW from the KEY jack").
  0x2010ba2c tracks it in 0x203809c4 bit 0 (BI1BIF's "raw PTT" bit, J140 0x2010b948).
  With TCON (P1_6) low for 150 ticks, the state machine at 0x203809c8 starts the external
  tuner keying sequence. That explains why the old "ptt" (both pins low) keyed once.

**State machine 0x20109f58.** State 0x203809a0, status 0x203809a1 from the table at 0x2030bb2c
(0 = 0x40, 1 = 0x80, 2 = 0xb0, 3 = 0xbe, 4 = 0xbc, 5/6 = 0xb0, 7 = 0x00). Handler pairs (no
request, request) at 0x2030bb34. A press goes 0 -> 1 -> 2 -> 3 (transmitting). A release goes
3 -> 4, 5 or 6, chosen by 0x203e1e6d, then 7 -> 0. 0x203e1e6d is the DSP's class-0 bit 15
feedback, used only in CW (0x20118c68 checks the mode). In SSB it is 0, so the path is 6 -> 7
-> 0.
- 1 -> 2 waits for 0x2002eae8() == 0, the TX-inhibit check also behind the grey icon, and for
  0x203e1eaf == 0.
- 0x2002eae8 returned 1 from 0x2000d548. On battery power (0x20380059 = 2) it needs battery
  grade 2 at 0x2038715c+0x34.
- 0x2000b770 grades the smoothed ADC H value (0x2011dfe4 -> u16 0x203e1e84): below 534 is 0,
  below 651 is 1, otherwise 2. 0x2000e300 flags anything below 683 as low.
- At the ADC's mid-scale default the grade was 0: the PTT stopped in state 1 (status 0x80), and
  no battery icon was drawn.
- ch7 = 0x380. The icon shows one red bar at 736, one green at 800 and all three from 880.

**Power source.** 0x2000d320 reads the sub CPU's ninth reading (bytes 47/48, 0x203e1dd2;
corrected from bytes 45/46 by tracing 0x20121644-0x20121660 on 24 Nov). At
528 or more it says external DC (state 3), at 484 or less battery (state 2). The model reports
0 without `dc-power`, so the radio runs on its battery: 5 W full scale. With `dc-power`
it reports 700 (about 13.8 V). The sixth reading (bytes 41/42,
0x203e1dce) is Vd: 512 read 10 V on the Vd meter. The machine sets 379, 7.4 V.
There are **ten**, not nine, packed readings: 0x201215b4 files reading 8 at S2+0x2a6,
9 at +0x2a2, and 10 at +0x2a4 (0x203e1dd4). The tenth is the pack thermistor (see
"Charging while switched off"). 0x2000e428 sets 0x2038003d when (raw >> 2) < 87 on
battery power, and 0x200626f4 then caps APC at the 0.5 W adjustment (0x20062864). It used
to read zero, which is why no RF POWER setting above 0.5 W ever showed on the PA. The RF
POWER work first took it for a second battery voltage and reported 379; 0x2000bbcc's
two-sided window (fault outside 88..231, no charging outside 105..222, on raw >> 2) says
temperature, and 379 (94) would have stopped charging, so every supply now reports 512.

**What the CPU sends at key-up (RSPI3).** Receive -> transmit, USB, RF POWER 50%:
`020011a4 01845650 00000100 45800000 58640080 01841650 00800100 00800510`. Release:
`00800100 020001a4 01845650 00000106 45800000 58000000 01845651 01845e51 00400106 01845e50`.
- `00` bit 23 is "transmitting", as on the IC-7300's DSP.
- **Correction (24 Nov 2026):** `58` bits 7:0 are microphone gain, not RF POWER.
  0x20380268 is the microphone-gain working byte; 0x20060fdc copies it to S2+0x324,
  and 0x2011a8c8 builds `58` from there. Poking that byte tested drive, not power selection.
- RF POWER's requested value is at S2+0x325 (0x203e1e55), exported by CI-V `14 0A`.
  The supply-limited working value is 0x20380709: battery limits it to 128, about 5 W
  on the 10 W scale. The MULTI menu shows at most 50% on battery even if the requested
  value is still 255. Several clockwise counts, or a few counterclockwise counts from
  that default, can therefore leave the displayed value at 50%.
- RF POWER reaches the PA through the **first serial DAC, channel 1**, not RSPI3:
  0x200626f4 computes APC at S2+0x4e; 0x2011b974 queues it via 0x2011b348;
  0x2011ed38/0x2011ec88 build DMAC ch10's PSR6 stream. P6_0 = data, P6_1 = clock,
  P6_3 = active-low select. Twelve rising clock edges: channel 1..8, four bits LSB first,
  then the eight-bit value MSB first; select rising latches it. The other DAC uses P6_6.
- In CW, a PTT sets bit 23 but sends no `58` word, and `11000258` (the 600 Hz CW pitch)
  becomes `11000000`. Break-in is off by default, so nothing goes out until the key is down.
- Sub CPU frames: `FC 02 06 00 00 00 00 14 10 00 00 01 ..` at key-up, with the last data byte
  0 at key-down. It also sends command 2 with power states (see power-off).

**Meters.** The meter table at 0x20302e98 holds 0x200b59ac (S), 0x200b5a44 (Po, from FORL
0x203e1e76), 0x200b5aa4 (ALC, from the sub CPU's fifth reading 0x203e1dcc, bytes 39/40, with
a two-point per-band calibration), 0x200b5b5c (from DSP class 2 via 0x203e1e7c; COMP, filed
only in SSB with a 0x40 word bit 23:20 set), 0x200b4d4c (Vd, from 0x203e1dce) and 0x200b5b78
(SWR, from peak-held REFL).
- Id is ADC AN1 (IDL, 0x203e1e7a). At 512 the Id meter read 2.35 A.
- FORL and REFL (AN2/AN3) are sampled only while 0x20380bd2 bit 5 is set.
- With the default calibration, FORL 100/200/250/300/400/442 read Po 7/20/30/46/75/88%. The
  curve is not a square law; dspfpga.c inverts it.

**The model (hw/dspfpga.c, the PA).** `00` bit 23 keys the PA; nonzero `58` enables
steady SSB drive. The serial DAC's channel 1 controls output through an approximate HF
APC transfer curve (DAC 30/63/102/147/215 = 0.5/1/2.5/5/10 W, from the default adjustment).
FORL, REFL, IDL and ALC still come from the PA model. Both the firmware's supply limit and
its low-voltage protection act before the DAC; no guest RAM is read or written by the model.
- No microphone or modulation is modelled. In SSB the output is a steady full-drive tone.
- The detector curve remains approximate; the automated check verifies that Po increases,
  rather than treating its displayed percentage as a calibrated wattmeter.

**Tools that found it.**
- probe_boot.py `--at-vms MS:CMD` (and `shot NAME`) acts on the guest clock. `--out` puts the
  run under `$RUNNER_OUT` on the build host.
- trace_breaks.py `--from-vms`, `--at-vms` and `poke ADDR HEX`.
- The machine's `pin PORT_BIT=LEVEL` drives any GPIO input.
- dspfpga `repeat` resends reply words with every S-meter report. It showed classes 2, 7 and
  8 do not drive the ALC meter.

**Not done.**
- The 10 W external-DC supply.

### CW from the KEY jack (24 Nov 2026)

**Correction to “Transmit” above: P4_13 EKEY is not the CW key input.** It is the
external antenna tuner's Key line ([TUNER] jack, through IC161), and TCON (P1_6) the
tuner's control/start; the service manual's CONNECT UNIT J1 carries START, KEY, DASH and
DOT as separate nets. E140's EKEY/TCON path
(0x2010b3dc, 0x2010ba2c -> 0x2010cdc8) starts an external-tuner sequence. Pulling
EKEY low in CW with BK-IN enabled sends no keying words and does not transmit.
Leave TCON and EKEY pulled up; `pin 4_13=0` is still available for bring-up.

The firmware reads the key contacts through **ADC E/AN4 (tip/dot)** and
**ADC F/AN5 (ring/dash)**, not a digital GPIO. 0x2011dffc/0x2011e008 samples them
into 0x203e1e80/82; 0x2008de40 treats <=372 as a grounded contact and >=920 as
released. 0x2008dd18 supplies the two contact flags to the CW keyer through
0x2005fd28. 0x2005fc30 applies KEY TYPE: Straight (0), Bug (1), Paddle (2).
The boot default is Paddle, so grounding one contact there produces repeated
internal-keyer elements. These mappings are verified from the firmware and live
ADC experiments; the service-manual PDF is not present in this offline checkout.

`qom-set /machine key true|false` grounds/releases the tip (AN4 = 0/960).
A system reset releases it. The fpctl manifest advertises `KEY`: use
`key KEY 1`, `key KEY 0`, or `press KEY MS`. The webpanel has a holdable **CW KEY**
button and `POST /key {"on": true|false, "lease": seconds}`. The browser renews a
two-second lease while held; pointer release/cancel and lease expiry release the
contact. The API adds no minimum hold, so it does not stretch CW elements.

Select **CW**, then **MENU > KEYER > EDIT/SET > CW-KEY SET > Key Type > Straight**.
VOX/BK-IN cycles off -> BKIN (semi) -> F-BKIN (full). With break-in off a key makes
no RF unless PTT is held. PTT alone in CW produces TX with no carrier. With semi
break-in the firmware holds TX briefly between elements; Po returns to zero when
the RF gate closes. Full break-in returns to RX after the keying tail.

**RSPI3, captured on E140 with Straight and semi break-in:**

- CW receive mode: `22020213` (CW-R has mode byte 3; TX mode is bits 15:8).
- Down: `01841650 00200106 11000000 45800000 00a00106 00a10516`.
- Up: `00810516 00800516`, then after the semi hang
  `00800106 00000106 11000258 45800000 01841651 01841e51 00400106 01841e50`.
- `00` bit 23 is TX, bit 21 is the element (also asserted with BK-IN off), and
  bit 16 gates RF. The bit-16 tail after bit 21 clears is firmware timed, about
  2 ms for the tested 4 ms rise-time setting. The model follows these edges;
  it does not run its own break-in or keyer timer.
- DSP class-0 feedback bits 4/5 follow the element, bit 15 the active TX RF gate.
  0x2011e194 unpacks them to 0x203e1e68/69/6d. Feedback goes through RSPI3's
  reply queue while CW is selected, in the idle-poll telemetry burst **before**
  class 1 (S-meter), which terminates the firmware's read burst. No immediate
  feedback reply is queued by a `00` or `22` command. Sending an unsolicited
  class-0 word during boot disturbed the polled identity exchange, so the
  default USB boot keeps its original reply stream.

**PA level.** CW sends no `58` word. The CW work, written before the RF POWER work
decoded the APC DAC, supplied the level from a `cw-rf-power` stand-in (default 128). On
merging, CW takes its level from APC like SSB, so MULTI > RF POWER sets it, and the
stand-in was dropped. CW RF output requires both TX and bit 16; it never reuses SSB's
`58` drive. FORL/REFL, IDL and ALC use the existing PA model, zero while the CW RF gate
is up. No paddle controls or CW audio/sidetone synthesis were added.

`python3 machines/ic705/tools/cw_key_check.py`
boots stock E140, selects Straight through the panel, then keys E T E through
fpctl. It checks TX, the PA ADC and firmware's FORL sample during elements and
semi gaps, final RX, full break-in, BK-IN off, manual PTT with/without a key,
and SSB after leaving CW. QOM `key` is also exercised. It saves PNGs, guest-clock
state records and the RSPI3 trace under `private/ic705/runs/cw-key/` (or `--out`).
QMP uses stdio and fpctl local FIFOs, so the check needs no network/socket bind.

**Missed key-up fixed (24 Nov 2026, emu-emu705cwkeyfix).** The contact was
released correctly. A failing manual-PTT release had AN4 = 960, the firmware's
sample at 0x203e1e80 = 960, the debounced flag at 0x20380490 = 0, and Straight
selected at 0x203eb0fe = 0. The keyer's raw/straight bits at 0x20380241/42 were
also clear, but FORL stayed 480 for another 1.5 guest seconds. The prepared
command at 0x204987c0 was already `00800516`; the DSP model still held
`00a10516`. Thus neither ADC sampling, the two-pass contact debounce
(0x2008df34/58), KEY TYPE, nor wall-clock holds explained it. AN4 is read
unconditionally at 0x2011dffc on each board-update pass (0x2011e298); the ADC
model reads the current QOM channel directly, with no conversion buffer or
other writer to AN4. The check's holds and transition deadlines use vclock-ms.

The missing write was on **RSPI3**. 0x20119748 advances the last-sent shadow
(0x2049882c) before enqueueing. 0x2011ef48 dequeues a command into
0x20380b34/state 1. If DSP attention P7_6 is high when 0x20118edc starts it,
the firmware clears state 1 and advances to the next queue item without
sending that word. The old model raised P7_6 immediately on CW commands,
and put periodic class-0 feedback **after** class 1. The parser at 0x2011908c
ends a read burst on class 1, so another queued report left P7_6 high just
as a waiting write started. Either key edge or the RF gate could be lost.

The model now offers current CW feedback only in the `80000000` idle-poll
window, before the terminating S-meter word. RF still follows the firmware's
`00` commands and its own keying tail; no ADC, debounce, break-in timer or
transition timeout was changed. The check additionally records the sampled
and debounced contact and the prepared/last-sent DSP words. It requires the
firmware's FORL sample to be zero in gaps as well as the PA ADC, so stale RF
cannot be hidden by a model-only power reading.

Validation in a shared dev container (24 Nov): **10/10 fresh
CW boots**, 170 state checks, including semi and full break-in. All 30 semi
gaps reached zero FORL and zero firmware Po within 7–20 guest ms of polling;
manual-PTT key releases took 6–19 ms. CI-V **21/21**, fpctl **0 failures**,
TX **3/3** (battery, USB cable, USB CI-V), RF POWER **0 failures**, and the
IC-705 boot regression passed with the existing EXPECTED hash. No shared
hw/rza1 or hw/parts changes. UNIX sockets and systemd-run are unavailable in
this container; temporary launch shims used FIFOs and direct QEMU execution
for the older checks, preserving their test bodies and assertions. A build host
execution remains for the coordinator: this task permits no network.

### USB-connected transmit (24 Nov 2026)

The state-1 stall reported in `forum-claims.md` was **not reproduced on main 5cc5837** with
stock 705E140 and the documented headless timing. Before the changes below, a CI-V backend
alone, and a backend plus `usb-cable=on`, both transmitted at 35 s guest time: request
`0x400`, state/status `3/BE`, battery ADC 894, grade 2, FORL 314 (Po 50%). Release returned
to `0/40`, request 0, FORL 0. USB enumeration alone is therefore not an established cause
of the earlier failure. (These were run with FIFO chardevs; tx_check.py, which uses a
socket backend, passes on the build host.)

The permission path is the microphone debounce at **0x201095f8**, then request bit `0x400`
at **0x203809b0**, dispatched by **0x20109f58**. **0x2010ba2c is the external tuner's TCON/EKEY path**,
not the microphone PTT. State 1's handler **0x2010a5ac** calls **0x2002eae8** at 0x2010a5e0.
Besides mode/band and the published inhibit flags, that routine tests:

- **0x2000d548**: on battery (`0x20380059 = 2`), grade `0x20387190` must be 2;
- **0x2000ca30**: charge/power inhibit byte `0x20387176` must be 0;
- **0x2010cf60**: the keying/control state at `0x203809d6` must not be 1, 2 or 3.

The battery and charge checks return 0 with and without CI-V on this base. State 1 also
waits for `0x203e1eaf = 0` and its settling timer; state 2 rechecks permission before state 3.
A low battery reproduces the reported signature independently of USB: ADC H = 600 gives
smoothed 602, grade 1, request `0x400`, state/status `1/80`, Po 0. **The published TX bit
(`0x203806f4.7`) is already set in state 1**, so it alone cannot prove transmission.

There were nevertheless inconsistent board inputs, now corrected in `ic705.c` and
`ic705_i2c.c`: a `civ` backend implies `usb-cable`, so **both USB0.VBSTS and active-low P3_9
see VBUS**. The same cable setting supplies the charger/detector, which used to claim
13.8 V DC whatever was connected. Their model is now the one in "Charging while switched
off" below: AC_STAT and ADCVBUS follow the supplies (0 V on battery, 4.992 V on USB, 13.8 V
with `dc-power`) and the MAX14656 reports a charger only with a cable. (The first
version of this fix reported a PC as an SDP, CHGTYP 1, which 0x202da1d8 maps to class 1
and which also transmitted; the merged model defaulted to DCP, class 3, because that was
what the off-state charge monitor had been verified with. `usb-port` now selects the
classification; see "USB port type" below.) USB leaves DCIN
deasserted and does not turn the board into a USB-only supply. These are static start-up
inputs, not a dynamic charging/discharging or hot-plug model. With a cable the pack also
reads partly charged (ADC H 800, see "Charging while switched off"), still battery grade 2.

`tools/tx_check.py` checks battery alone, `usb-cable` without a backend, and USB CI-V. It
asserts the cable/power indications, state `3/BE`, a solid red TX icon and nonzero forward
power while PTT stays held, then RX and the original TX-icon pixels after release. It also
lowers ADC H to check that the battery inhibit still works, and restores the charged pack.
No firmware flags or settings are patched to permit TX. Validation: all three TX cases
passed, `civ_check.py` 21/21, and `regress_boot.sh` passed with its existing screen hash
(a build host, before and after the charging model was merged). The historical stall still needs its exact failing
launch/settings to establish its cause.

### Low pack on USB: the shutdown latch (24 Nov 2026)

**705E140 intentionally latches `0x20387176`; raising the voltage does not cancel
the pending shutdown.** The old two-second recovery observation in `tx_check.py`
ended before the shutdown. In a longer run the firmware switches off, clears the
inhibit during power-state reinitialisation, and accepts POWER again with a
recovered pack. This is firmware analysis and emulated observation; no physical
radio was available. There is no model change or firmware-memory workaround.

The relevant state is based at **P = `0x2038715c`**:

- **Set while running: `0x2000ca3c`.** With P+0x1a clear it calls
  `0x2000c9b4(adc, 0)`: for grade 2, ADC H below **683** is low. The alternative
  source class 5 uses the scaled external-DC reading (`0x2000c940`). A first low
  sample arms P+0x1b and zeroes `0x203808e6`; a continuing low condition with that
  counter >=300 stores 1 at **`0x2000cb80`**, and zeroes the shutdown timer
  `0x20380036`. `0x20005e0c` increments the debounce counter by 100 per 100-ms tick.
- **Latched branch: `0x2000ca60-0x2000cad4`.** It does not recheck voltage in the
  ordinary P+0x1c=0 case. With a charger present, timer `0x20380036` reaching 100
  causes return 1: about **10 seconds from the latch**, not a recovery timeout.
  `0x2000b6b0` advances this timer at 100 ms. The running UI calls the manager at
  **`0x200d5224`** and turns that return into `0x2007cb7c(1)` at `0x200d5234`,
  the normal switch-off path. `0x2000ca30`, used by TX permission, reads the same
  byte; hence PTT stalls in state/status 1/80 during this interval.
- **Clear and initialise:** `0x2000d140(0)` clears the power structure, including
  P+0x1a (`0x2000d270`); argument 1 deliberately preserves the old latch
  (`0x2000d14c`, `0x2000d16c`). `0x2000d4c8` selects these initialisation modes
  and calls `0x2000d448`, whose initial-voltage hysteresis sets below 683,
  leaves the value alone at 683..778, and clears at **779 or above**
  (`0x2000d4b8`). Merely resetting is therefore not a promise of clearing it:
  `0x20078554` saves the latch at retained `0x20004fcf`, and `0x2007ba90`
  restores it through the setter `0x2000decc`.
  A live write-watchpoint confirmed the running USB case: `0x2000cb80` set it
  at 20.384 s, the pack recovered at 24.137 s, POWER LED went out at 30.623 s,
  and reinitialisation preserved it at `0x2000d16c` before **`0x2000d4b8` cleared
  it at 30.937 s with ADC 798**. No reset or charge-complete event occurred.
- **Other explicit clears:** `0x2000c3bc` writes zero at `0x2000c3d4`.
  `0x2000c3ec(1)` calls it on power-source/battery-grade transitions handled by
  `0x2000d5b0`. Argument 2 instead arms P+0x1c; `0x2000ca78-0x2000ca9c` waits
  for `0x2038003a > 30`, rechecks voltage, then clears if healthy. These are
  event-driven paths, not a continuous “voltage high for N seconds” rule.

**The other measurements do not explain this latch.** `0x2000c8f0` treats the
sub-CPU pack cross-check >=308 as pack present (P+0x0c), making `0x2000b770` keep
grade 2 even at ADC H 600. That is why the separate shutdown/TX latch matters.
Move ADC H and sub-CPU bytes 45/46 together (600/624, then 800/832); bytes 49/50
stay at thermistor 512. The recovery check requires mismatch P+0x14=0 and
battery-test P+0x32=0. MAX14656 continues to report the same USB class 3.
BQ25703A's fixed VBAT/current do not enter `0x2000c9b4` or cancel the latched
branch. Firmware charge completion is separate: `0x2000c1d8` tests BQ VBAT
>=0x2080 mV and ICHG <=64 mA in charge state 3, then changes P+0x39 to 4;
it does not clear P+0x1a. Inventing a charger “done” event would not fix this path.

`emu/.venv/bin/python3 machines/ic705/tools/lowpack_check.py --out /tmp/lowpack`
boots on USB, starts the recovery scenario at ADC H 600, checks inhibited PTT,
raises the pack to 800, observes the still-latched state, then automatic off
(black LCD, inhibit 0), POWER and TX/RX with Po >0. `--cold-start` starts low
before the first instruction: startup refuses to switch on; after voltage
recovery, POWER wakes through one reset and TX works. The running case needs
no CPU reset. Screens and state JSON are private run artifacts. `tx_check.py`
now asserts the expected short-term latch instead of allowing any inhibit value.

### Save Setting hang: the WLAN manager (fixed 22 Nov 2026, see "WLAN module")

Not the RSPI3 link. The queue at 0x20498711/0x2049871d and the busy byte 0x20380afa (0x15)
belong to the WLAN manager, and it was stuck from every boot, not just after Save Setting.

## Touch (hw/tsc2046.c)

- The firmware polls P3_12 (PENIRQ, open-drain, idle high) in 0x2008d830, then reads X
  (command 0xD0, channel 5) and Y (0x90, channel 1), 12-bit.
- With no calibration in EEPROM it uses its fallback (0x2008d084). The computed position is at
  0x20380460 as u16 x, y, with 9999 meaning untouched.
- The model inverts that fallback: raw X runs from 0xE77 at x=25 to 0x1A0 at x=454, and raw
  Y from 0xD10 at y=25 to 0x28D at y=246 (QOM "cal").
- A tap is `qom-set /machine/touch x N`, `... y N`, `pressed true`, then `pressed false`. A
  tap on the mode icon (40, 38) opens the MODE menu.
- The touch device sits on no bus, so the machine registers it for reset. Without that it
  started with its pen interrupt disabled.

## microSD card

SDHI0, with card detect on the controller's own SD_CD pin. `-drive if=sd` works through
the SoC once sdhi.c's DMA request drops after each block. The card mounts, and SD Card
Info and Save Setting work. ICAP apps load on SQ6EMM's patched image. See
notes/sdcard.md.

## Rotary encoders (PBT, AF/RF-SQL, MULTI)

- Two-contact quadrature encoders on port 8, read together from PPR8 (0xFCFE3220) by
  0x2008e2f0. That runs from the MTU2 ch4 tick ISR (0x20005c48, TGI4A) on every other tick.
  Counts land in bytes 0x2038046c (PBT), 0x2038046d (AF/RF-SQL), 0x2038046e (MULTI), and
  0x2008d43c copies them to K[16..18] (K = 0x203e1f1b).
- PBT is P8_0 (A) / P8_1 (B), AF/RF-SQL P8_8 / P8_9. Their decoder, 0x2008e200, works from
  a state with A == B: the pin that moves first sets a direction, and the other pin's move
  counts. A first means up. That is one count per two edges. Two pins moving between samples
  clear the direction, so the count is lost.
- MULTI is P8_10 / P8_11, active low. Its decoder, 0x2008e13c, latches which pin went low
  first, waits for both low, then counts when that pin rises. That is one count per full
  cycle. It counts only from rest with both pins high, so all six pins are idle-high pull-ups.
  With them low, MULTI never moved.
- Model: `qom-set /machine knob-pbt|knob-af|knob-multi N`, signed counts. A timer walks the
  Gray code 11 -> 01 -> 00 -> 10 (A leading = up), one edge every 5 ms of virtual time.
- What each does, from 705E140 at the main screen:
  - PBT: 25 Hz per count of passband shift. +10 gives SFT +250 and FIL2*.
  - AF/RF-SQL: AF GAIN, with its popup. +20 from start-up gives 100%; -5 gives 9%.
  - MULTI with no menu open retunes in kHz steps: +3 counts took 14.100.00 to 14.105.00.
  - RF POWER: press MULTI, **tap** RF POWER (420,25), then turn MULTI. A hold assigns a
    shortcut and is unnecessary. RF POWER starts selected on a fresh boot, so the tap is
    optional in that case. Press MULTI again to close the menu; PTT does not close it.
    The earlier apparent failure was the battery's 50% display ceiling plus watching the
    microphone-gain byte instead of RF POWER (see Transmit above). Phase order and the
    5 ms edge timing need no change. The sampler period is **0.5 ms**, correcting the
    old 2 ms estimate: TCR4 reads 0 (32 MHz, no prescale), the ISR adds 8000 to TGRA4
    each interrupt (0.25 ms), and calls 0x20104b0c/0x2008e2f0 every other interrupt.
  - `tools/rf_power_check.py` boots with fpctl and CI-V pipe chardevs (no sockets needed),
    presses MULTI, taps RF POWER, uses `enc MULTI N`, reads CI-V `14 0A`, reverses direction,
    then checks that CI-V `15 11` Po rises on PTT at the higher setting. It saves the menu,
    both TX screens and receive screen under `--out DIR`. All controls go through hardware;
    it uses no CI-V setting commands or firmware RAM writes.
  - No manual PDF was supplied under private/refs or the offline firmware cache for this
    run, and network use was forbidden. The short-touch sequence above was verified against
    705E140; a direct check of the basic manual's multi-function-menu section remains open.
- The first MULTI count after boot was once lost and never again: 5 gave 4, then -3 gave -3.

## POWER key and power-off (P8_7 PWRK)

- Runtime handler 0x2008b064, state byte F = 0x2038043b, hold counter C = 0x2040201b.
  The tick code at 0x20005e88 adds 10 to C on each call.
  - The key must first be seen released while C reaches 3; that sets F.7 (armed).
  - A press then sets F.6.
  - A release before C reaches 50 is a short press (0x200d5ef0, 0x2007d618). Each short
    press toggles the display between blank and on.
  - Still held at C >= 50 is a long press (0x2008ae98 -> 0x2008af30), which shows
    "POWER OFF...".
- Before 22 Nov the key stayed held from power-on for the whole run, so F.7 never armed and
  POWER did nothing. Now:
  - The machine releases the power-on press after "pwrk-hold-ms" of virtual time (default
    1000; it boots).
  - "power-press" N presses the key for N ms of virtual time.
  - gpio's reset re-applies P8_7 low after the board's reset handler, so the board re-applies
    the key from a timer at the reset instant.
- Power-off sequence. 0x2007cb7c(1) -> 0x2007cad8 -> 0x2007cac8 -> 0x20078b34, the
  off-state loop: wait at 0x20078d68, shut subsystems down, sleep, and re-check about a
  dozen conditions (0x20078e84-0x20078f4c). When all of them pass, 0x20078f50 goes on to
  0x20078644, the final sequence: it drives PWRDS (P10_3) low and then resets by watchdog
  (0x200780b4 / 0x2007805c, WRCSR 0x5A5F). The deep-standby entry 0x20078278 (DSSSR wake pins
  13, 10, 4, 3; STBCR1 = 0xC0; WFI) is not reached on this path.
- What held it up, and what fixed it (22 Nov 2026):
  1. The GPS module on SCIF2: GSTP, then BUP, each waiting 5 s for a reply. hw/gnss.c answers
     (see "GPS module on SCIF2").
  2. 0x2011604c needs the WLAN manager idle (0x20380afa = 0, queues at 0x20498711 and
     0x2049871d empty). It had been stuck on command 21 (WLAN start) since boot; hw/cc3120.c
     lets it finish (see "WLAN module").
  3. The sub CPU was a wrong lead. "FC 02 xx FE" is the main CPU reporting its power state
     (04 early in boot, 05, then 15 once up, 04 again when switching off). Nothing waits for
     an answer: power-off completes with hw/subcpu.c still answering none of its commands.
  4. The power itself. Nothing removed it, so the watchdog reset ran, and the reset handler
     seeded DSFR with "woken by PWRK" every time, so the radio came straight back. With DSFR
     left alone the loader found no wake source, did not latch PWRDS, and the main image
     dropped PWRDS and reset again every 4.1 s.
- **Correction (23 Nov 2026): PWRDS is the POWER LED, not a power hold, and nothing cuts the
  power.** The service manual's block diagram (FRONT UNIT) draws PWRDS into Q81 "POWER LED",
  next to STBYDS -> Q82 "Standby LED", TDS/RDS (TX/RX LEDs) and BATTDS -> Q111 "CHARGE LED".
  MAIN UNIT (1/8) has no switch on the CPU's supplies: IC1 (TPS62110, H5R5V) has EN tied to VCC
  and IC2/IC3 (ADP2370, H3R3V and H1R18V) to their inputs, so the main CPU and sub CPU run
  whenever a battery or DC is there. The firmware switches PWRS (the 5 V and 3.3 V radio rails,
  IC31 and IC351). The loader lighting the LED once the key has stayed down is what made
  PWRDS look like a latch. The power-hold model (22 Nov, 819be86) cut the CPU when the LED went
  out, and that is why a firmware update never restarted.
- **What switching off really does** (705E140, end of 0x20078644):
  1. 0x20078198 notes which wake sources are already asserted, each active low: DCIN (P7_8),
     VBUS (P3_9, latched at boot into 0x20380b4c), BTDET (P5_9; first labelled USB_INT here). A pin already low can never
     give the falling edge that ends deep standby.
  2. 0x20078490 copies them to 0x20004ff0, which survives a reset, and cleans the cache line.
  3. The LED goes out, the subsystems are shut down.
  4. At 0x20078848: if 0x20380736 is set or a wake source is pending, SCRES (P10_7, the sub
     CPU's reset) is pulsed low (PSR10/PMSR10, 10 ms) and the watchdog resets the chip
     (0x2007805c, WRCSR 0x5A5F). Otherwise 0x2007824c and 0x20078278: deep standby, woken by
     PWRK.
  5. On the next boot 0x2007bb10 reads WRCSR (bit 7, WOVF: "the watchdog reset me"), and if so
     takes the wake reasons from 0x20004ff0 as if they were DSFR bits. With reasons, it services
     them and stays off (a charger to look after). With none, it boots up.
- **The update's restart.** The updater sets 0x20380736 = 1 at 0x2006e098, right after it
  writes the slot marker (0x20069a54), then switches off through the same sequence. So it takes
  step 4's watchdog branch with no wake reasons and boots the new slot. Nothing special
  happens on the board: the restart is the firmware's, and the real radio stays powered
  through it because its CPU is never unpowered. In the trace (E1.32 -> E1.40): LED off at
  83.19 s, watchdog reset at 83.20 s, E1.40's main screen with no key pressed.
- **The emulated board's idle levels were "charger plugged in".** gpio's default is low, so
  DCIN, VBUS and BTDET (P5_9) all read asserted. Switched off, the radio then took the watchdog
  branch every time and cycled every 4.1 s (boot, service, off again) for ever, and a POWER
  press during that cycle did nothing (tried: 1500 ms across a boot, 2500 ms and 1000 ms
  between boots). The machine now holds DCIN and BTDET (P5_9) high (pulled up, nothing plugged in)
  and VBUS high too: P3_9 is the drain of Q1251, pulled up to H3R3V by R1251 and pulled low only
  when USB_VBUS turns the FET on (MAIN UNIT, beside the MAX14656). "usb-cable" (machine
  property, start-up only) puts VBUS low again, for USB work.
- **Model (ic705.c, "PWRDS").** No power cut. PWRDS is logged as the LED (RZA1H_DEBUG=power)
  and readable as "power-led". "power-hold" is gone. Off is deep standby, and a PWRK press
  there is a wake with DSFR = 0x8400 ("Power key and deep standby"). SCRES is not wired to
  hw/subcpu.c, which has no state worth resetting yet.
- Verified on the build host (23 Nov 2026):
  - sd_update.sh 705E132 705E140 with no POWER press: E1.40 is running from slot B afterwards
    and its main screen is up.
  - power-press 3000 at 32 s: LED off at 33.46 s, no reset after it, screen black at 40 s and
    58 s; power-press 1500 at 60 s: "PWRK wake", main screen at 80 s.
  - regress_boot.sh: main screen identical.
- Before 24 Nov the charger-attached off state was missing. With "usb-cable" on (VBUS low,
  DCIN and BTDET (P5_9) high), switching off still cycles every 4.1 s and a POWER press (1500 ms at
  60 s) did not switch it on. A real radio on USB charges while off and switches on from there,
  because both charger detection and the power key's interrupt wiring were missing (below).
- Also checked: 705E140 -> 705E140 with exec tracing on the branch targets: 0x20078864 (the
  restart branch) ran once; 0x200788bc and 0x20078278 (deep standby) never.

### Charging while switched off (24 Nov 2026)

Two independent omissions caused the USB reset loop and the ignored POWER key:

- **MAX14656 detection.** 0x2001a344 reads interrupt register 0x01 twice (checking mask
  0x61), then status 0x03. Its low nibble indexes the charger-class table at 0x202da1d8.
  Zero means no charger. A settled DCP result (`0x13`: VBUS_VALID and CHGTYP 3) maps to
  firmware class 3 and keeps the firmware in its off-state charge monitor, instead of
  abandoning it and taking the watchdog branch again. `usb-cable` now feeds this model
  as well as the active-low VBUS pin, and a `civ`/`usbb` chardev implies `usb-cable` (see
  "USB-connected transmit"). DCP remains the compatibility default; use `usb-port=sdp`
  for a PC on the CI-V port (see "USB port type" below).
- **PWRK is also IRQ5.** The off-state code at 0x20079674 configures P8_7 for IRQ5, falling
  edge, and installs 0x200795f4 on GIC 37. That handler polls the key for a held press,
  then leaves the charger-only state. Previously the machine drove only the GPIO input;
  it now drives the existing GPIO external-IRQ input too, including after resets and on
  timed releases. The running UI still polls P8_7, and deep standby still wakes by reset.

The BQ25703A is no longer a register file claiming 13.8 V DC with every supply absent.
`usb-cable` and `dc-power` feed it: AC_STAT follows either input, ADCVBUS is 4.992 V for
USB and 13.824 V for DC (DC takes priority), VBAT/VSYS stay at 7.616 V. Charge current
and fast-charge status follow ChargeCurrent and CHG_INHIBIT; no faults are asserted.
0x2001a194 reads ADCIBAT at 0x28/29 (ICHG is the **high** byte, 64 mA/LSB) and VBAT/VSYS
at 0x2c/2d. The firmware starts one-shot ADC conversions through ADCOption bit 14
(0x3b bit 6); the model completes them immediately and clears ADC_START. Status, ADC
and ID bytes are read-only. There is no battery depletion, charge accumulation or
eventual termination in this fixed-input model.

For DC, holding DCIN low alone is insufficient: the firmware also measures the supply
through sub-CPU bytes 47/48 -> 0x203e1dd2. `dc-power` now reports 700 there and 706 on the
PA's Vd input (bytes 41/42); without DC it keeps the old battery readings. Bytes 45/46
actually land at 0x203e1dd6, which explained why the first DC experiment still said battery.

Two other sub-CPU measurements matter to charging. Bytes 45/46 are the pack-voltage
cross-check: 0x2000bf5c scales them by approximately 25/26 and compares with ADC H. Leaving
them zero sets the voltage-mismatch fault (0x2038715c+0x14), inhibits charging and keeps
the CHARGE LED dark even with a charger recognized. Bytes 49/50 -> 0x203e1dd4 are the
pack thermistor, checked by 0x2000bbcc; zero is outside the charging temperature window.
With either supply connected the model uses a partly charged pack, ADC H = 800, pack
cross-check = 832 and thermistor = 512. With neither supply it keeps the full pack
(ADC H 0x380) and the previous main screen; the thermistor reads 512 there too since the
RF POWER work (see "Power source"). These are fixed analog samples, not guest-memory patches.

The charging indication is the **CHARGE LED, BATTDS P10_5**, driven by the firmware's
0x200613c0 (PSR10 bit 5); `qom-get /machine charge-led` reads the actual GPIO output and
direction, like `power-led`. The LCD stays black while charging.

`tools/standby_check.py` boots, holds POWER for 3 s, observes the off state twice 18 guest
seconds apart (several of the old reset periods), then holds POWER for 1.5 s and compares
the returned main screen with its boot screen, excluding the clock and supply icons.
It checks QMP reset events, POWER/CHARGE LEDs, a black LCD, BQ charge current/inhibit,
the LCD charging glyph, and the standby control: deep standby without external power, charge monitoring with USB or DC. Defaults to all
three supplies; `--source both` also checks simultaneous USB and DC. QMP uses stdio so
the check needs no socket permissions. Screens and I2C/power traces remain in the private
run directory; `--out` selects another private destination. `--usb-port` selects none,
SDP, CDP or DCP and is repeatable (default DCP), as in `tx_check.py`; TX also accepts
`--pipe` for hosts that prohibit socket binding. Standby's `--civ` attaches an enumerated
CI-V host through FIFOs (default source USB), checking ID before switching off and after
POWER wake; use `--usb-port sdp --civ` for the PC case.

Verified with stock 705E140: USB and DC stay off with a black LCD and CHARGE LED on,
no resets between 30 s and 48 s, then POWER returns to the same main-screen controls
by 70 s without a reset. ADCICHG reports 704 mA on USB and 960 mA on DC, following the
firmware's selected charge current. Battery-only uses STBCR1 = 0xc0, CHARGE LED off,
and one PWRK wake reset. `regress_boot.sh` passes with its existing main-screen hash.
The simultaneous USB/DC case passes the same standby/wake check with DC selected.

### USB port type (24 Nov 2026)

`-M icom-ic705,usb-cable=on,usb-port=sdp` models a PC standard downstream port.
For PC CI-V use `-M icom-ic705,usb-port=sdp -chardev ...,id=civ,...`: either USB
serial backend (`civ` or `usbb`) already supplies the cable. The new start-up-only
`usb-port=none|sdp|cdp|dcp` controls MAX14656 STATUS1's CHGTYP: 0, 1, 2 or 3.
With VBUS present, SDP/CDP/DCP return 0x11/0x12/0x13; firmware table 0x202da1d8
maps these to charger classes **1/3/3** (its first four entries are 00 01 03 03).
Interrupt status still describes settled detection.
BQ charging policy is selected by the firmware, without guest-memory patches.

DCP remains the default for compatibility with existing cable/chardev launches.
A type alone does not attach a cable: `usb-cable` or a serial backend supplies it.
`usb-port=none` overrides both, clearing USB0 VBUS, active-low P3_9 cable detect,
and USB input power to the BQ/MAX parts; an attached serial backend stays unenumerated.
DC power remains independently available. `usb-port` rejects unknown values and writes
after machine initialization. These remain static inputs, without hot-plug or BC1.2
negotiation timing. The BQ's read-only QOM `charge-current-ma` exposes programmed
ChargeCurrent (0x02/03, 64 mA steps), and `charge-inhibited` exposes CHG_INHIBIT;
a nonzero programmed current alone does not mean charging is enabled.

Observed with stock 705E140 and the fixed pack samples (all currents are programmed
**battery charge** current, not USB input current):

| Connected port/supply | Firmware class | On / off ChargeCurrent | Charging indication | Off state / POWER wake |
|---|---:|---:|---|---|
| None, battery only | 0 | 64 / 64 mA, inhibited | Three green bars; CHARGE LED off | Deep standby; one wake reset |
| SDP, cable without data backend | 1 | 64 / 192 mA | Yellow lightning bolt while on; CHARGE LED on while off | Charge monitor; wakes without reset |
| SDP, enumerated CI-V host | 1 | 64 / 128 mA | Same as SDP | Same as SDP |
| CDP | 3 | 192 / 704 mA (640 mA off with host) | Same as SDP | Same as SDP |
| DCP (default cable type) | 3 | 192 / 704 mA (640 mA off with host) | Same as SDP | Same as SDP |
| DC, including DC + any USB type | DC class 5 | 192 / 960 mA | Same charging glyph and LED | Charge monitor; wakes without reset |

The main-screen CHARGE LED is off even while the LCD shows charging. In the off
monitor the LCD is black, CHARGE LED is on, and samples at 30 and 48 guest seconds
show stable current with no intervening reset. The 1.5 s POWER hold returns to the
same main-screen controls by 70 s. An enumerated CI-V host changes SDP's off-state
selection from 192 to 128 mA (register 0x02 changes to 0x80; CHG_INHIBIT remains clear).
CDP/DCP similarly select 640 mA off with a host, instead of 704 mA without one.
With simultaneous DC and an enumerated SDP host, DC still selects 960 mA off.
SDP remains below CDP/DCP. This is observed firmware policy, without a model-side clamp.
`none` suppresses USB even with a CI-V backend, but still allows independent DC charging.
The fixed pack never fills, so termination and charge accumulation remain outside the model.

Validation (offline container, stock 705E140): `standby_check.py` passed all 16
battery/USB/DC/both × none/SDP/CDP/DCP cases, plus all four USB types with `--civ`
and SDP with simultaneous DC + CI-V. Exact current/inhibit/LED/glyph assertions were
also checked against all 84 captured states. `tx_check.py --pipe` passed all 12
port-type × battery/USB/CI-V cases, including the low-pack inhibit. `civ_check.py
--pipe --extra '-M icom-ic705,usb-port=sdp'` passed 21/21. The IC-705 boot regression
passed with the existing EXPECTED hash. Default-DCP/cable-presence/none-override
properties and rejection of unknown values and run-time writes were also checked.
No shared `hw/rza1` or `hw/parts` changes.

## WLAN module (hw/cc3120.c)

- The WLAN manager (0x20115e00-0x20117100) keeps a busy byte (0x20380afa, the command being
  run) and two 10-entry command queues (0x20498711 and 0x2049871d: head, tail, entries). Its
  task hands one command at a time to TI's SimpleLink host driver (0x2024e000-0x2025a000)
  through a mailbox at 0x206ba8e4 and waits for it to clear. Commands seen at boot: 21
  (start: 0x2024f20c loops on sl_Start/sl_Stop until sl_Start reports the station role, then
  configures the module), 5 (read the version), 22 (stop), 4 (power off, 0x2024eec8). With
  nothing on the bus, sl_Start timed out for ever and the manager stayed busy on 21.
- Wiring, from the firmware: RSPI1 (spi_Open 0x20251824; 8-bit frames, up to 8 bytes by PIO,
  more by DMA, 0xFF clocked out while reading); host IRQ GIC 445, edge (0x20251bc8); nHIB
  P2_1 (sl_DeviceEnable 0x20251e84); P2_0 and P2_4 are the module's reset and supply
  (0x2024ee5c, 0x2024eec8). The pin behind GIC 445 is not known, so the machine wires the
  model's IRQ straight to the GIC. The schematic's nets are WI_MOSI, WI_MISO, WI_SCK, WI_SS,
  WI_IRQ, WI_NHIB, WI_NRESET, WI_PWS.
- The model speaks SimpleLink's SPI framing: sync 21 43 34 12 and CNYS 65 87 78 56 from the
  host; BA DC CD AB and an 8-byte response header to it. INITCOMPLETE (status 1, station)
  50 ms after nHIB rises; every command answered with its opcode less bit 15 and status 0;
  STOP's async event after STOP. sl_DeviceGet(version) returns what the manager's command 5
  compares against at 0x20116b58: FW 2.0.0.0, PHY 2.2.0.7, NWP 3.17.0.4. With zeros the radio
  said "WLAN firmware is wrong version. Retry updating the firmware."
- At boot now (RZA1H_DEBUG=cc3120): power on at 8.6 s, start, configuration (0x8cb5, 0x8433,
  0x8432, 0x9c27, 0x9c0b, 0x9c0a, 0x8c86), restart, version, stop, all by 10.2 s; the manager
  is idle with its queues empty.
- Since 24 Nov 2026 the model also stands in for a network and the 705's access point:
  connect, IP, RSSI, a wrong passphrase, AP mode and a joining phone. Events only, no
  packets. **notes/wlan-trace.md** has the SimpleLink traffic the WLAN menu produces, with
  a facts table, and `tools/wlan_trace.py` takes it again
  (`-global ic705-cc3120.trace=on` dumps every payload). Two hangs were found that way.
  Once the radio had been on a network, POWER stuck on "POWER OFF..." until select
  timeouts and a failing disconnect were answered.
- Save Setting now completes: SAVING runs to the end, the SD CARD list comes back, and keys
  and touch work afterwards (a build host, 22 Nov 2026: MENU > SET > page 3 > SD Card > Save Setting >
  New File > ENT > YES, then back, MENU, and a tap on the mode icon opening MODE).

## Bluetooth module (hw/btmodule.c, 24 Nov 2026)

IC1131, the Hosiden HRM1016 (CSR8670), is a SCIF4 peer, separate from the GPS on
SCIF2. The firmware configures SCIF4 at 38400 baud, 8N1 (base 0xE8009000,
initialisation 0x2001454c). BTPWS is P4_10, BTRST P4_11; both must be high to run.
The model clears its UART queue, partial frames and link state on either going low,
and announces reset complete 50 ms after release. P5_8 must read high before the
firmware sends CI-V (0x20016098). The model drives it high when ready, low when
reset/unpowered, as its `cts` output. The pin's net name is not confirmed here;
the send-ready behaviour comes from the firmware, not a claim about RS-232 polarity.

The following is reconstructed from 705E140's transmitter (0x200143e4,
0x20016098-0x200170f0), receive parser (0x20015a74, dispatch 0x200158a0), and
emulator traces. Names describe how this firmware uses each message; opaque fields
are not a complete HRM1016 specification. Control messages are
`FE F1 <command> <arguments...> FD`, with no checksum or CI-V address pair.
Binary fields escape FA..FF as `FF 0A`..`FF 0F` (0x20014b98 / 0x20016278).
Names are ASCII, at most 16 bytes, space padded in replies.

| Command/event | Radio request or trigger | Module reply/event arguments (between command and FD) |
|---|---|---|
| 00 | Idle/status poll | `00` (not busy). 0x2000f4cc waits for this before shutdown. |
| 01 | `01` enables Bluetooth | `00`; the firmware records the requested enable value. |
| 0C | Read paired devices | Empty: `00 00`. A record: index, total, kind, address[6], class[3], opaque[5], name[16]. The synthetic data client uses index=total=kind=1. |
| 0E | Read remembered peer, slot `00` or `01` | `01 <slot>` means none. The success form is `00 <slot> <address[6]>`. The model reports none. |
| 0F | Read local name | name[16]. Default `ICOM BT(IC-705)`. |
| 12 | Read local identity | address[6], class[3], opaque[2], name[16]. The model's local address bytes are `02 00 00 07 05 01`; class and opaque fields are zero. |
| 13 | Set local name | `00 00`. The firmware initially sends `ICOM BT(IC-705)`. |
| 18 | Four profile configuration bytes | No arguments: `FE F1 18 FD`. |
| 15 event | Power/reset released | `00`; accepted as reset completion. |
| 16 event | Incoming synthetic client connection | Peer address[6], `00`. The Bluetooth manager files the connected peer from this event. |
| 1F event | Serial channel opens, after 16 | Peer address[6]. Sets 0x20387448 bit 0. |
| 20 event | Serial channel closes | Peer address[6]. Clears that bit. |

Other minimal control replies implemented: 03 and 14 return `00`, 0D returns
`00 00`; their complete semantics are not established. ON also sends `09 00`,
`0A 00`, `24 00`, `80 01`, `85 00`. They have no receive handler in the E140
dispatch table and the model consumes them without replying. Unknown commands are
logged and left unanswered. `RZA1H_DEBUG=btmodule` logs power, commands and events;
`scif4` adds every transmitted byte.

`-chardev socket,id=btciv,path=SOCK,server=on,wait=off` (or `pty,id=btciv`) supplies
one already-paired **Emulated CI-V** data device. It uses synthetic address bytes
`02 00 00 07 05 02`, independent of host hardware. A connected backend plus Bluetooth
ON causes event 16, then 1F after 100 ms; a backend close emits 20. No btciv means
an empty pairing list and no connection events. The radio's default setting stays
OFF; turn it on through MENU > SET > page 3 > Bluetooth Set > Bluetooth > ON.
The QOM device is `/machine/btmodule` (the older `/machine/bt` is still the GPS).
Read-only `ready`, `enabled`, `connected`, `commands`, `civ-rx`, `civ-tx` expose the
module state and counts for checks.

CI-V on the client side is ordinary `FE FE A4 E0 03 FD`, answered as
`FE FE E0 A4 03 00 00 10 14 00 FD` at the default 14.100 MHz. These frames share
the UART with control frames, without an F1 envelope. A client cannot inject module
control events. Whole client frames are queued, then delivered one byte per 10-bit
38400-baud interval, waiting for FRDR to be consumed; fragmented host writes work.
Radio CI-V frames go back to the client; module control traffic stays internal.
Radio-to-client output has a separate 4096-byte queue. Writes are nonblocking,
retain short writes, and arm a QEMU writable watch on EAGAIN (the UART timer
retries backends without watches). P5_8 goes low when fewer than 256 bytes are
free, reserving a whole maximum-size frame before the firmware starts sending.
A stalled reader therefore back-pressures SCIF4 without stopping the vCPU or
main loop. Accepted bytes retain their order and are not lost while the sender
obeys P5_8. A sender ignoring it loses whole frames only, at most 256 bytes per
rejected frame, counted by read-only `civ-dropped`; `output-blocked` exposes the
queue's back-pressure state. Host output storage is bounded at 4096 bytes plus
the 256-byte frame assembler, independently of the backend's OS buffer. Client
disconnect retains accepted output for reconnect; module power/reset deliberately
discards up to those 4352 bytes, along with the existing UART/input queues.
The firmware strips the radio address and delivers the remaining frame into mailbox
0x20388b62 (0x20014934), dispatches it through its normal CI-V code, and places the
reply at mailbox+0x82. **Both connection events matter:** without 16 the data peer
address at 0x20387434 stays zero, so 0x200107b8(1) prevents replies being queued;
without 1F the serial-open flag is clear. Nothing in the model reads/writes guest RAM
or answers CI-V itself.

`tools/btciv_check.py [--out DIR] [--pipe]` drives the menu, checks module readiness
and the firmware's connected peer, reads 03, checks a 122-byte call-channel reply,
rejects client control/overlong frames, checks fragmented input and an OFF/ON cycle.
Screens include Bluetooth ON and Pairing/Connect. `--pipe` uses QEMU FIFO chardevs
for containers that prohibit socket binding; USB's `civ_check.py` has the same option,
and `ICOM_QMP_PIPE=1` selects FIFO QMP in probe_boot/regress_boot.
`btciv_check.py --stress [--pipe]` additionally fills output through SCIF4 FTDR
using qtest, checks P5_8 and a real firmware reply held behind it, leaves both
Bluetooth and fpctl unread, verifies USB CI-V and the main frequency display
still update, then compares all accepted Bluetooth bytes and fpctl replies in
order after draining. The synthetic FTDR frames test transport; the ordinary
checks and the held reply exercise the firmware's own Bluetooth dispatcher.
Validation (24 Nov 2026, FIFO backends): Bluetooth with stress 21/21, 69,632 bytes
accepted and drained with zero loss, plus all 1024 fpctl replies in order; USB A
21/21, A/B 30/30 (70,144 B bytes retained), and fpctl_check passes. The 705 and
7300 regression hashes are unchanged. The 9700 boot/front-panel/main-screen
check passes, creating its absent private reference; no prior reference was
available for a pixel comparison in this checkout.
Verified: Bluetooth CI-V check 10/10, USB CI-V still 21/21, IC-705 boot regression
unchanged (no EXPECTED hash update). The module itself needed no shared hw/rza1 or
hw/parts change; the back-pressure work above changes hw/rza1/usb.c and hw/parts/fpctl.c.

This models a pre-paired local serial link. Real discovery, PIN/authentication,
headset/audio profiles and Bluetooth RF are not implemented. Socket/PTY lifecycle
uses QEMU's chardev events. btciv_check.py 10/10 on the build host (socket backend).

## GPS module on SCIF2 (hw/gnss.c)

First modelled as a Bluetooth module (btmodule.c, ic705-bt). The command set is Sony's GNSS
one (GSTP stop, BUP backup, GNS constellations, BSSL NMEA mask). NMEA fed on SCIF2
(tools/app_run.py --gps) gives the radio a position fix. So this is the GPS receiver, and the
Bluetooth module is on SCIF4 (service manual p45; internal research notes #1). Renamed 22 Nov 2026.

- SCIF2 (0xE8008000), ASCII lines. At boot: "@GSTP", "@GVI", "@GSOP 1 1000 0", "@GSBA 1",
  "@BSSL 0x000040EF", "@ABPT 60", "@ABUP 1", "@AEPS 1", "@PSPM 0x1", "@GNS 0x09", "@GSP".
  Switching off: "@GSTP", "@BUP". The state machine (0x20123714) waits up to 5000 counts of
  0x20380bbc (5 s) for each reply, "[GSTP] Done\r\n" and so on (table at 0x2030c0f4; one entry
  is a bare "Done").
- The model answers every line with "[<command>] Done\r\n". Before it, the boot resent GSTP
  every 5 s for as long as the radio ran.


### Native position (24 Nov 2026)

The C receiver can supply a synthetic fixed position without app_run.py. It sends
GPGGA, GPGSA, GPRMC and GPZDA with NMEA XOR checksums once per guest second after
`GSP` (also `GCD`, `GWR`, `GSR`, `GS`). `GSTP` and `BUP` stop new reports; bytes
already on the UART finish. Every command retains its `[CMD] Done` acknowledgement.
A bounded byte queue waits for FRDR to be consumed and skips an epoch if the previous
one is still pending, rather than accumulating old positions. Both timers use
QEMU_CLOCK_VIRTUAL, so pausing the VM pauses the receiver. UTC uses
`qemu_get_timedate()`, the same source as RX8130; use `-rtc base=...,clock=vm`
with a UTC base for repeatable runs.

QOM `/machine/gnss` (an alias for the historical `/machine/bt`) exposes writable
`lat`, `lon`, `alt` numbers and `fix` boolean. Latitude/longitude are degrees
(-90..90 and -180..180); altitude is metres above mean sea level (-10000..100000).
Nonfinite and out-of-range input is rejected. Defaults are 0,0,0 with fix off,
which preserves the old command-only receiver and main screen. Once enabled,
turning fix off sends invalid GGA/RMC and a no-fix GSA, so the firmware sees loss of fix.
The source is a synthetic eight-satellite 3D solution, with no motion or acquisition model.

Plain QEMU startup options (append to the launch below):

```
-global ic705-gnss.lat=56 -global ic705-gnss.lon=-3.2 \
-global ic705-gnss.alt=50 -global ic705-gnss.fix=on
```

Runtime QMP uses `qom-set`, for example
`{"execute":"qom-set","arguments":{"path":"/machine/gnss","property":"lat","value":56.0}}`.
Set `lon`, `alt`, then `fix` in the same way (`fix` takes JSON true/false).
The fpctl socket accepts `gps 56 -3.2 50`, which validates all three coordinates
before setting them and enabling the fix, and `gps off` / `gps on`, which keep
the stored position. Replies are `ok` or `err REASON`.

`webpanel.py --gps 56,-3.2,50` sets the startup position and enables the fix;
`--no-gps-fix` starts with it off. The page has latitude/longitude/altitude fields
and a GPS fix checkbox. `POST /gps` accepts
`{"lat":56,"lon":-3.2,"alt":50,"fix":true}` or `{"fix":false}`;
`GET /controls` includes current GPS properties.

An external SCIF2 chardev (`-serial none -serial none -chardev ...,id=gps
-serial chardev:gps`) owns the receiver completely: the built-in peer sends neither
acknowledgements nor NMEA, even if its fix property is on. This retains
`app_run.py --gps` and the existing app demos without duplicate/interleaved replies.
No shared hw/rza1 or hw/parts changes are needed.

`tools/gnss_check.py [--out DIR] [--mode native|external|both]` boots stock 705E140
with the native position, exercises QMP/fpctl position and fix changes, opens GPS
Position and saves screenshots. Its external mode runs app_run.Gps's original
command and sentence loops over FIFO chardevs. QMP uses stdio; no sockets, network,
CI-V setting commands or guest RAM writes are needed. The check reads CI-V `23 00`
and crosses RTC midnight, exercising the NMEA time/date rollover.

Validation with stock 705E140: native and external checks pass. GPS POSITION
shows 56°00.00'N, 3°12.00'W, IO86JA, ALT 50 m; CI-V `23 00` is supported and
returns those coordinates, altitude and UTC. Fix off hides the altitude; moving
to 33.9°S, 151.2°E, -5.5 m shows QF56OC, then QMP restores IO86JA. Native epochs
are exactly one guest second apart and cross midnight with the RTC date.
`regress_boot.sh` passes with the existing EXPECTED hash. Webpanel startup and
runtime GPS settings also pass against live QMP without running an HTTP server.

`tools/webpanel_gps_check.py [--out DIR]` now checks the real `webpanel.py --gps`
entry point and loopback HTTP server (25 Nov 2026). It opens GPS POSITION using
HTTP key/touch controls, checks the initial IO86JA screen, posts a move to
33.9°S, 151.2°E, -5.5 m, and checks the QF56OC screen. Reviewed coordinate,
locator and altitude pixel hashes exclude the clock; CI-V `23 00` independently
checks the firmware's fix. Invalid requests leave the fix unchanged, and HTTP
fix off/on reaches the firmware. This caught a startup `TypeError`: positional
GPS arguments occupied `Radio`'s audio parameter, which was also passed by keyword.
GPS and audio now use explicit keywords. Both app and panel launchers, and the
boot probe, run QEMU directly when there is no systemd user bus (containers);
desktop sessions keep their memory-limited systemd scope.

The SAT app's external SCIF2 path also passes with the supplied v8/card inputs;
see [the SAT GNSS check](apps.md#external-gnss-check-25-nov-2026) for the position,
elements, independent orbit comparison and local reproduction commands.


## CI-V over USB (hw/rza1/usb.c host stand-in, 22 Nov 2026)

`-chardev socket,id=civ,...` (or `pty`) is the radio's "IC-705 Serial Port A (CI-V)". The bytes
go through the firmware's own USB device stack: hw/rza1/usb.c models the RZ/A1H USB function
controller (DCP control transfers, pipes, FIFO ports, BRDY/BEMP, transaction counters) and a
built-in host enumerates it as a PC would, then moves bulk data to and from the chardev once
per 1 ms frame. `tools/civ_check.py` checks it (a build host, 22 Nov 2026: 21/21; ID A4, 03/04/05,
1A Dx reads, a 122-byte reply, claim #6 of the research results).

- Why USB and not Bluetooth: USB is how a PC reaches the 705's CI-V, so hamlib, flrig and
  WSJT-X expect exactly this; the firmware drives USB0 entirely by programmed I/O (no DMA),
  so the controller model stays small; and the Bluetooth path needs the module brought up
  first (now modelled in hw/btmodule.c, see "Bluetooth module") and carries CI-V for a phone
  app, not a PC. WLAN (RS-BA1 over UDP on the CC3120) needs networking the emulator lacks.
- Enumeration (`RZA1H_DEBUG=usb`): the firmware raises D+ at vt 6.2 s (VBUS is on from power-up)
  and is configured at 6.35 s. Device descriptor: USB 2.0, class EF/02/01 (IAD), VID 0C26 PID 0036,
  full speed, EP0 64 bytes. The image holds placeholder descriptors (VID 0F68) at
  0x20369b68 that are patched at run time. Configuration 1: two CDC-ACM functions, each
  IAD + comm interface (notify EP 83 / 86, 16 bytes) + data interface. Function 0 (Serial
  Port A, CI-V) is bulk OUT 1 / IN 2; function 1 (Serial Port B: RTTY decode, DV data, GPS out)
  follows. The driver puts EP1 OUT on PIPE1 (bulk, CNTMD, SHTNAK, two 1 KiB planes) and
  EP2 IN on PIPE2 (512 B planes); notifications on PIPE6/7 (interrupt). Function 1 has
  comm interface 2, bulk OUT EP4 on PIPE3 and IN EP5 on PIPE4.
- How a request reaches the dispatcher: the driver arms PIPE1 for one transaction (TRN=1,
  TRENB), reads the packet from D0FIFO 32 bits at a time and reads PIPE1TRN back (0 = transfer
  ended; it waited forever until the counter was modelled). The CDC layer keeps one packet per
  function at 0x20403424 + 0x50 * n (+12 data, +0x4c count; 0x2010f6c8 hands it over and clears
  it). 0x2002a050 copies it into a 256-byte ring at 0x203899ec and feeds each byte to
  0x20029ea0, the per-port frame assembler (state 0x20389660 + 0x38c * port), and from there the
  shared dispatcher 0x2001b688. Bluetooth (SCIF4) frames instead land whole in the mailbox
  0x20388b62 (0x20014934).
- Visible effect: a "USB COM" icon above the battery on the main screen. A `civ` or `usbb`
  chardev implies `usb-cable`: USB0 VBUS, P3_9 and the charger/detector agree (see
  "USB-connected transmit"). Without either chardev USB stays registers-only; `usb-cable` can
  still assert VBUS without enumerating. The no-cable regression screen is unchanged.
- The host sends SET_CONTROL_LINE_STATE with DTR on and RTS off, because USB SEND/USB KEYING can
  map RTS or DTR to PTT or the key (off by default). It does not read string descriptors.
- Not modelled: the TUSB2046 hub and the PCM2901E USB audio codec (USB audio is a separate
  device on the hub, not the CPU's).
- hamlib wants a tty: use `-chardev pty,id=civ` (QEMU prints the /dev/pts path) or socat
  between the socket and a pty, then `rigctl -m 3085 -r PATH`. The radio's address is A4.

### USB Serial Port B (24 Nov 2026)

`-chardev socket,id=usbb,path=BSOCK,server=on,wait=off` (or `pty,id=usbb`) bridges
the second CDC-ACM function independently of `civ`. Either chardev alone enables the
host stand-in. With both, it enumerates once, then sends SET_LINE_CODING and
SET_CONTROL_LINE_STATE separately to comm interfaces 0 and 2. The bytes are raw serial
data; B's application is selected by the firmware's CONNECTORS menu (decoded RTTY,
DV data or GPS output). Attaching the chardev does not select a menu item or invent a fix.

Each function has its own 4096-byte RX and TX queues. Host-to-radio input stops when
that function's RX queue is full or its OUT pipe NAKs. Radio-to-host writes use QEMU's
nonblocking chardev API, retain short writes and arm a writable watch on EAGAIN
(USB frames retry backends that cannot supply a watch). If its TX queue
cannot hold a pending packet, the host leaves that IN packet in the USB plane until
space returns; the other function is still serviced. A disconnected backend retains
its queued bytes for a later reader. Unbridged IN endpoints retain the old drain-and-drop
behaviour. No chardev means the original registers-only model on all three machines.

At the shared controller level, `chardev` / `cdc-function` retain their old defaults
(function 0); `chardev-b` / `cdc-function-b` add the second bridge (function 1). Selecting
the same function for both connected bridges is rejected.

`emu/.venv/bin/python3 machines/ic705/tools/usbb_check.py --out /tmp/usbb-check`
boots both ports and runs all of `civ_check.py`'s CI-V checks on A. It then verifies both
CDC descriptors and exact binary bytes in both directions on B, fills B's output until
its USB packet stays pending, queries ID/mode/frequency on A while B is blocked, and
checks every queued B byte arrives in order when reading resumes. This is a transport
check: it temporarily masks B's pipe interrupts and supplies/reads test packets through
D1FIFO over QEMU's qtest MMIO interface while the firmware continues handling A.
It does not verify firmware-generated GPS, DV or RTTY content. Logs and screenshots
belong under private/ or an external `--out`, since they include firmware-derived data.
`--pipe` selects FIFO chardevs, QMP and qtest on hosts without Unix sockets.

The shared fpctl reply path is also nonblocking whenever its chardev is attached:
an 8192-byte reply queue reserves 4096 bytes before accepting a command, including
one whose reply is deferred. Replies exceeding 4095 characters become
`err reply too long`; current radio replies fit this limit. Command input stops
while reply space is low or a deferred command is pending, leaving later bytes
in the chardev rather than an unbounded pending array. EAGAIN arms a writable
watch, with a 10 ms virtual timer fallback for backends without watches. Closing
the client discards its queued replies and partial command; timed key/touch
releases still run and their old reply cannot leak to a new client.
`fpctl_check.py --pipe` exercises the same protocol using FIFOs.

Validation (a build host, 24 Nov 2026): `usbb_check.py` 30/30; `civ_check.py` 21/21; the 705,
7300 and 9700 `regress_boot.sh` screens unchanged. An isolated sandbox run (no local sockets, FIFO
chardevs instead) also filled 70,144 bytes of B's backend and queues with B unread, and A
answered throughout.

## Firmware builds and launching (for apps)

`machines/ic705/tools/build_flash.py --dat FILE --out flash.bin --fpga-out fpga-flash.bin
[--json]` is the stable interface, the same shape as the IC-7300's (--fpga-out takes the
place of its --eeprom-out). `--out-dir DIR` is a shorthand for DIR/flash.bin,
DIR/fpga-flash.bin and DIR/info.json.
- FILE: an Icom .dat, Icom's .zip, or a patched .dat (SQ6EMM).
- Output: "IC-705 firmware 1.40 E (705E140) -> OUT", or one JSON object with --json.
- Exit 2 (`{"ok": false, "error": ...}`) for anything that isn't IC-705 firmware.
- The decoder is SQ6EMM's (MIT), vendored in tools/byof/.

Launch on any firmware build: `webpanel.py --firmware DIR`, or plain QEMU:

    qemu-system-arm -M icom-ic705 -display none -kernel DIR/flash.bin \
        -drive if=mtd,format=raw,readonly=on,file=DIR/fpga-flash.bin \
        -icount shift=1 -rtc base=2026-11-21T12:00:00,clock=vm \
        -chardev socket,id=fpctl,path=SOCK,server=on,wait=off \
        [-chardev socket,id=civ,path=CIVSOCK,server=on,wait=off] \
        [-chardev socket,id=usbb,path=BSOCK,server=on,wait=off] \
        [-drive if=sd,format=raw,file=CARD.img] [-vnc unix:VNCSOCK]

`civ` is optional: the USB "Serial Port A (CI-V)", radio address A4 (see "CI-V over USB";
`webpanel.py --civ CIVSOCK` adds it).
`usbb` is independently optional: USB "Serial Port B" (see above).
`btciv` is also optional: a pre-paired Bluetooth data client, with Bluetooth enabled
through the radio's menu (see "Bluetooth module"). Any of the three may be attached together.

Use shift=1 for interactive use, close to real time. Headless checks use shift=3,sleep=off
(faster; guest time runs ahead while the radio idles).
