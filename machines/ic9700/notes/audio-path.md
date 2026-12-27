# IC-9700 audio path as the main CPU sees it (draft, 2026-11-22)

Static reading of main.bin (stock image at 0x20005000) plus two probe runs
(`scratch/agents/audio/run1`, `run3`: `boot_probe.py 75/85 --power-on --front-cpu
--env RZA1H_DEBUG=ssif,dmac`). Tags: [confirmed: where] or [inferred].
Prior research used: internal reverse-engineering notes (SQ6EMM ICAP
runtime) and g7lwt-aprs/SDK/icap.h.

## 1. Bring-up order

`0x200e65f4` (runs once, flag byte 0x2041080b) calls, in order:
1. `0x200e647c` - stop DMA ch3/4/5/8/9/11/12 (CHCTRL CLREN), then SSICR = 0x022b0030 and
   SSIFCR = 0xc0 on SSIF0/1/3/4/5 and wait for SSISR.IIRQ (bit 25) on all five.
2. `0x200e5a3c` - pin functions (PMC/PFC/PFCE/PFCAE/PIPC/PBDC). PMC2 mask 0x0f40
   (P2_6, P2_8-11: SSIF0 SCK/WS/RXD/TXD), PMC4 0xc000, PMC8/PMC10 0x4000, PMC16/20 0x4000,
   then per SSIF `0x200e5a20`: SSICR = 0x002b0030, SSIFCR = 0xc3 (FIFO resets), SSISR = 0.
3. `0x200e5d0c` - DMA channels and DMARS (table below).
4. `0x200e6158` - per SSIF `0x200e5c94`: SSICR |= enables, SSIFCR = interrupt enables, SSIFTDR
   primed with 0 on TX channels; then the **word-select edge wait** (section 4); then sets
   the run flag byte **0x204107c0 = 1**.

SSICR 0x002b0030 [confirmed: literal at 0x200e5a20, live SSICR log]: SCKD=0/SWSD=0 (CPU is
**slave**, the FPGA supplies BCLK and WS), SWL=32-bit system word, DWL=24-bit, CHNL=0 (plain
2-word I2S frame), DEL=0, PDTA=0 (data left-justified; every handler takes `word >> 16`).
No SSITDMR write anywhere, so no TDM mode [confirmed: no SSIF +0x20 writes in the region].
Enables (table at 0x2030e868+0x1ec): TX+RX channels SSICR |= 0x3c000003, RX-only |= 0x0c000001
[confirmed: live `SSIF0/3 SSICR=3c2b0033`, `SSIF1/4/5 SSICR=0c2b0031`]. SSIF2 is not used.

## 2. Channels

All seven DMA channels: continuous (REN), register-set swap (RSW), DEM=1 (no DMA-end IRQ),
32-bit both sides, N0/N1 each 0x240 bytes = 144 words [confirmed: 0x200e5d0c, live
`chN stream start ... count=576`]. 144 words = 36 groups of 4 words = **36 samples at 48 kHz
per 0.75 ms block**; the I2S frame clock is therefore 96 kHz and each 48 kHz sample spans
two L/R frames (same arrangement as the IC-7300) [inferred from the handlers + SQ6EMM's
48 kHz/6 = 8000 Hz decimation that works on real radios].

| SSIF | dir | DMA ch | DMARS | CHCFG | buffers N0 / N1 | handler | what the firmware does with it |
|---|---|---|---|---|---|---|---|
| 0 | RX | 3 | 0xe2 | 0x61122263 | 0x204ab8c0 / 0x204abb00 | 0x200e6d60 | words 0,1 of each group, gain-scaled (0x200e6c0c), L/R order from 0x200e6ce8, stereo int16 to 0x204ae9c4 -> `0x201fde0c` (LAN/remote RX audio send). Only when byte 0x204811ab+0x8a == 0 |
| 0 | TX | 4 | 0xe1 | 0x6122226c | 0x204abd40 / 0x204abf80 | 0x200e6f10 | mono sample x gain into words 0 and 2 (words 1,3 never written). Source by byte 0x204107c1: 0 silence, 1 = 12 samples (16 kHz, zero-stuffed x3) from queue 0x204adcf4 (filled by task 0x200f56c8: voice/recorder playback or tone), 2 = 36 samples from queue 0x204adab2 (filled by `0x200e7698` -> `0x201fde48`: LAN remote TX audio). **This is TX modulation audio (DR_MOD)**; ICAPTX hooks 0x200e76d0 here |
| 1 | RX | 5 | 0xe6 | 0x61122265 | 0x204ac1c0 / 0x204ac400 | 0x200e7110 | words 0,1 -> stereo int16 (slot 0 low half, slot 1 high half) 0x204aeb44 -> queue 0x204ade76 (8 x 0x90, "recorder") -> task 0x200f5284 -> 0x200f515c. **ICAP audio_read taps here** (patch at 0x200f5328) |
| 3 | RX | 8 | 0xee | 0x61122260 | 0x204ac640 / 0x204ac880 | 0x200e721c | same as SSIF0 RX (gain, order, -> 0x201fde0c), used when byte 0x204811ab+0x8a == 1 (alternate LAN-audio source; mode not yet identified) |
| 3 | TX | 9 | 0xed | 0x61222269 | 0x204acac0 / 0x204acd00 | 0x200e73d4 | 12 stereo samples (16 kHz) from queue 0x204ad840 (13 x 0x30, filled by task 0x200f56f0) written as L,R,L,R in the first 4 words of every 12; the other 8 words stay zero. Playback-type stream (DR_PLY?) [inferred] |
| 4 | RX | 11 | 0xf3 | 0x61122263 | 0x204acf40 / 0x204ad180 | 0x200e74bc | **word 1 only** (R of the first frame), 36 mono int16 -> 0x204aec94 -> queue 0x204ae780; consumers 0x2009ae90 and 0x200f4e60 |
| 5 | RX | 12 | 0xf6 | 0x61122264 | 0x204ad3c0 / 0x204ad600 | 0x200e7584 | word 0 -> 0x204aecdc, word 1 -> 0x204aed24, two mono streams -> queue 0x204ae2f8 (ch 0/1); consumers 0x20055e78 and 0x200ed8f8 |

All handlers are **polled**, not interrupt-driven: the tick ISR 0x20005c74 (GIC 154,
registered at 0x20005dd8) calls 0x200e6d60, 6f10, 7110, 721c, 73d4, 74bc, 7584 and then
0x200e7698, but only while byte 0x204107c0 != 0 [confirmed: 0x20005cd4]. Each handler reads
CHSTAT: EN clear -> full re-init (0x200e65f4); TC (bit 6) set -> take the half selected by
SR (bit 7), clear with CHCTRL |= 0x60 (CLREND|CLRTC) and CHCFG |= 0x41000000.

Slot-order selector 0x200e6ce8: bytes from table 0x2030e868 = {00 00 00}{00 03 00}{00 03 00},
chosen by byte 0x2047f032 bit 1 and 0x204105fa bit 7. Only SSIF0/3 RX ever swap (value 3);
SSIF1/5 always use slot 0 then slot 1. Likely MAIN/SUB swap [inferred].

Role mapping against the service-manual nets (DX_AF, DX_REC, DX_FMT, DX_MIC, DX_IF ->
CPU; DR_MOD, DR_PLY <- CPU; CUSTOM-FW.md §1.3): SSIF1 RX = DX_REC (recorder, both
receivers), SSIF0 TX = DR_MOD, SSIF3 TX = DR_PLY are well supported; SSIF0/3 RX
(LAN audio) and SSIF4/5 RX (DX_FMT / DX_MIC / DX_IF candidates; one mono, one two-channel) are
[inferred / open]. The consumers 0x20055e78, 0x200ed8f8 (SSIF5) and 0x2009ae90, 0x200f4e60
(SSIF4) are the places to read next.

## 3. Not audio: the CS1 units and DMA ch1

`0x20103134` checks unit n's status at 0x04000800 + n*0x400 + 0x10, then DMA ch1 (CHCFG
0x00422401: auto-request, block mode, source incrementing, 32-bit) copies **0x1dc bytes** from
unit+0x40 to 0x204b7c00; DMAINT1 (GIC 42, ISR 0x20103098) completes it. 0x20103eec then
copies **0x1db = 475 bytes**, adds a reference-level offset and clamps each to **0..0xa0**
into 0x204b7de0 [confirmed: 0x20103f20-0x20103f5c]. 475 points, 0-160 is exactly the CI-V
scope waveform format: these units are the **spectrum scope** FIFOs (n = MAIN/SUB scope),
not audio [inferred, strong]. No SPI/RSPI audio path was found; RSPI is the sub-CPU link.

## 4. Live state: the audio pumps never run in the emulator today

- All seven streams start and run [confirmed: run1/stdout.log `ch3..ch12 stream start`].
- Every block is an overrun: `block 9001 ... 9000 overruns` on all seven [confirmed: run1].
- Run flag 0x204107c0 reads 0 [confirmed: run3 report.txt xp].

Cause: 0x200e6158, after enabling the SSIFs, starts a 2000-tick MTU2 ch0 timeout
(0x20005ed4: TGRA_0 = TCNT_0 + 0x7d0) and waits for ~10 level changes of **PPR2 bit 9 =
P2_9 = SSIWS0**; only if they arrive before TSR_0.TGFA does it set 0x204107c0 = 1
[confirmed: 0x200e61a4-0x200e6448]. The IC-9700 machine does not give gpio.c a clock on
P2_9 (ic7300.c does: `ic7300_ssif_ws_pins`, 96 kHz), so the wait times out and the tick
never pumps any audio. **Fix:** set the gpio clock-pin property for P2_9 (only SSIWS0 is
checked; the 7300 also clocks P3_5, not needed here) at 96 kHz in machines/ic9700/hw/ic9700.c.

## 5. What an emulator peer must do

The SSIF peer (`TYPE_RZA1H_SSIF_PEER`, rx_word/tx_word per channel and slot) is enough; the
DMAC streaming in hw/rza1/dmac.c already covers ch8-12.

(a) RX audio for apps/decoders: feed **SSIF1 RX**. Per 4-word group (= one 48 kHz sample):
word 0 = MAIN AF, word 1 = SUB AF (or swapped), words 2-3 ignored; 24-bit left-justified in
32 (top 16 bits used). Simplest: deliver the same 48 kHz sample pair in both 96 kHz frames
(L = MAIN, R = SUB). ICAP decimates 6:1 to 8 kHz (96-tap FIR) and picks MAIN or SUB.
Feed SSIF0 RX (and SSIF3 RX) with the same AF if LAN/remote audio should hear it; SSIF4/5
can stay silent until their roles are known. (RTTY, per icom-docs d74970b: the decoded
*characters* come from two CPLD CS2 +4 bits -- bit 2 MAIN, bit 3 SUB -- read by a software
UART at 45.45 Bd, gated on processing case 4/5; the demod is in the CPLD, not from audio.
DX_FMT feeds the RTTY *tuning display*. The stock RTTY task near 0x20055d00 that reads
recorder-queue samples (0x20055e94, firmware/13-v14-icap.md) is that tuning-display path, not
the character source. So RTTY needs neither SSIF5 nor an audio FSK decoder.)
Prerequisite: section 4's P2_9 clock.

(b) TX audio: take **SSIF0 TX L** (slot 0) of the even frame of each pair (words 0 and 2 carry
the same mono 48 kHz sample; R is unused). ICAP apps' tx_audio_write lands here via the LAN
TX source (8 kHz x6 interpolated). Optionally log SSIF3 TX (16 kHz stereo, one in every three
96 kHz-frame pairs non-zero) as the playback stream. TX also needs the PTT/key path and the
LAN-MOD source selected (byte 0x204107c1 == 2); not covered here.

## 6. Where ICAP hooks (from CUSTOM-FW.md §2.2-2.3, consistent with the above)

- RX: patched `bl` at 0x200f5328 in recorder task 0x200f5284 -> ICAPRT hook 8: one channel of
  the SSIF1 stereo block, FIR + decimate 6 -> 8 kHz ring 0x209eb000; `audio_rate()` = 8000.
- TX: ICAPTX re-points 0x200e76d0 (`bl 0x201fde48`, LAN TX source inside 0x200e7698) to
  0x202f75ec: 8 kHz ring x6 -> 36 mono samples -> queue 0x204adab2 -> SSIF0 TX.
- So both directions need only SSIF1 RX and SSIF0 TX to be correct at 48 kHz in a 96 kHz-frame
  I2S stream; a 48 kHz app path (future milestone) sits on exactly the same two streams.
