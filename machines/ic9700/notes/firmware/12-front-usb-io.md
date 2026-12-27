# 12. Front unit, keys, power, USB and external I/O (main CPU, E1.50)

Scope: the SCIF4 link to the front-unit CPU (both directions), keys, encoders, pots, touch,
LEDs and LCD backlight, the power key and power states, power-on key combinations, the
screen saver, the RTC (RX-8803), the USB side (VBUS, USB power switch, DTR/RTS keying,
inhibit timer), the CW keyer inputs, the [DATA] jack routing, and the ADC channels that
monitor the supply.

Image: `9700E150` main (`AVSX3913 V5.43-E00`), loaded at 0x20005000, ARM code throughout
this area. Every address below is an E1.50 main-image address unless marked v14. The
machine-readable list (208 functions, 84 data items) is
`private/ic9700/re/12-front-usb-io.json`.

Tags: **[C]** confirmed from code (and/or emulator, or an earlier note that confirmed it);
**[I]** inferred, with the reason given; **[U]** unknown or only guessed.

Builds on `../front-panel.md` (register map, key table, hold timing) and bring-up gates
3-5, 11 and 19-28 in `../bring-up.md`. Where this note corrects or extends those, it says so.

---

## 1. Overview

```
 front unit CPU  --SCIF4 (BRR 0x33, async 8N1)-->  main RZ/A1H
   FE <type> <data..> FD, FF-escape                 live regs   0x2047a03c [0x20]
                                                    snapshot    0x2047a01c [0x20]
 main  --SCIF4-->  front unit                       out regs    0x20479ffc [16]  (desired)
                                                    out shadow  0x2047a00c [16]  (last sent)
 POWER key  -- PWRK -> P1_5 / IRQ5 (direct, not through the front CPU)
 FRES (front reset) <- P5_6 (main drives it)        [I]
```

- The front CPU only reports raw state (key bits, encoder counters, ADC values of the four
  pots, touch coordinates) and drives LEDs and the LCD backlight on main's command. All
  key semantics, holds, beeps, auto-repeat, acceleration and pot "pick-up" are in main. [C]
- The POWER key is not on the serial link: PWRK goes straight to main's P1_5 (IRQ5 in
  standby, polled when running). [C]
- The main CPU never touches its own USB controllers (no reference to USB0 0xE8010000 or
  USB1 0xE8207000 anywhere in the image). The radio's USB socket is a hub with a CP2102N
  and a PCM2901; main only sees VBUS (P1_6), switches the USB block's power (P8_12 UPWS),
  and reads the CP2102N's DTR/RTS and port-open state through the CPLD (CS2+6). The
  "USB Flash Drive" strings in the image are unused shared-UI text. [C]

### Main paths (call graph)

```
main_task 0x200843f4 (loop forever)
 └ power_cycle 0x2006b70c
    ├ standby_wait_power_key 0x20068aac      P1_5 debounce, IRQ0/2/5/6 armed, wfi
    │   └ (IRQ5) irq5_power_key_isr 0x20068920   >= 90 ms press + P4_11 high -> on
    ├ power_session 0x2006b538
    │   ├ power_on_init 0x2006b068
    │   │   ├ front_reset_release_and_start 0x2006b034 -> front_link_start 0x2007c0a4
    │   │   │     front_live_regs_init / front_out_regs_init / front_scif4_init / front_link_handshake
    │   │   ├ rtc ..., settings checks, power-on combos 0x2006ac44..0x2006af8c
    │   │   └ front_version_check 0x2005c900  (-> front_fw_update_run 0x2005d658 if wrong)
    │   └ mode loop by 0x2041061b: 0 mode_normal_loop 0x200b8c74, 1 adjust, 4 ?, 5 touch-cal
    │        each tick: rtc_init/rtc_poll_1hz, front_tx_pump 0x2007be24, input_poll 0x2006e348,
    │        pots_tick 0x200fb79c, saver_tick 0x2007cd24 (via 0x2007ced0 path), power_key_poll 0x20079de8,
    │        front_led_update 0x2005478c ...
    └ power_off_sequence 0x20068dbc  -> standby_wait_power_key again

input_poll 0x2006e348
 ├ touch_poll 0x200eff50 ─ touch_read 0x200efea4 (regs 0x13..0x17)
 ├ key_scan_row 0x2006e27c   (one of regs 0x0d..0x11 per pass)
 ├ key_mic_autorepeat 0x2006e1a0
 ├ key_dispatch 0x2006cccc ─ key_function_remap 0x2006c994 ─ key_function_handler_lookup 0x2006c954
 │      handler ─ key_hold_register 0x2006cbd4 (short/long callbacks)
 └ key_hold_service 0x2006cb44 ─ key_beep_for_result 0x2006cac8 ─ beep_play 0x2000bb58

SCIF4 ISRs: front_scif4_rxi_isr 0x2007b684 (IDs 0xed,0xee,0xef) ─ front_rx_frame_dispatch 0x2007b5d4
            front_scif4_txi_isr 0x2007b84c (ID 0xf0)
```

---

## 2. SCIF4 front link protocol

### 2.1 Framing [C]

- Frame: `FE <type> <payload...> FD`. Any payload or type byte >= 0xFD is sent as
  `FF, (b & 0x0F)`: FD -> FF 0D, FE -> FF 0E, FF -> FF 0F. The receiver (0x2007b684)
  accepts only 0x0D..0x0F after FF and stores `b + 0xF0`.
- RX: FE resets the count; bytes before an FE are dropped; a frame longer than 0x21 bytes
  is discarded; FD with count >= 2 and no pending escape completes the frame.
- The RX ISR reads FRDR until the FIFO count is 0 and keeps only the last byte (the cause
  of the lost-byte problem fixed in hw/rza1/scif.c, see front-panel.md).
- TX is interrupt driven: `front_tx_kick` writes FE and enables TIE; the TXI ISR sends
  the type/payload (escaping), then FD, then disables TIE, clears the busy bit and
  disables its own IRQ.
- Init (`front_scif4_init` 0x2007b8fc): module stop off, SCSCR=0, FIFO reset, SCSMR=0 (async
  8N1), BRR from the baud helper 0x200fba90 (gate 11 saw BRR 0x33), SCFCR=0x30, RIE+REIE.
  ISRs: 0xef/0xed/0xee -> RX ISR, 0xf0 -> TXI ISR.

### 2.2 Front -> main frame types [C]

| Type | Effect in `front_rx_frame_dispatch` |
| --- | --- |
| 0xF0 | Front's answer to identify: clear "identify pending" (b7), set "send F1" (b6) and "send all registers" (b5) |
| 0xF1 | Clear "identify pending" (b7) |
| 0x00..0x1F | Register write: payload copied to live regs `0x2047a03c + type` (bounds checked to 0x20), sets "new data" (b2) |
| other | ignored |

### 2.3 Main -> front frame types [C]

| Type | Payload | When |
| --- | --- | --- |
| 0xF0 | none | identify; at link start, resent every 5 ticks until answered (`front_tx_identify_retry`), at most ~75 ticks |
| 0xF1 | none | only as the answer to the front's F0 |
| 0x00..0x0F | out regs from that offset | register update: `front_tx_regs_diff` sends one span running from the first to the last byte that differs from the shadow (0x20108880 trims equal bytes at both ends; unchanged bytes inside the span are resent); `front_tx_regs_all` sends all 16 as type 0 |
| 0x10 | 17 chars + CR LF | `ICOM INC. (C)2016` (stored XOR 0x55). Flag b3 has no setter in E1.50, so never sent [I] |

`front_tx_pump` (0x2007be24, 15 callers, run every main-loop pass) sends one frame when
the line is idle, priority F1 > F0 > all > diff > copyright.

Power-up capture (gate 11) matches this exactly: repeated `FE F0 FD`, then
`FE 00 <16 default bytes> FD`, then `FE 01 01 FD` (POWER lamp on).

### 2.4 Link flags `0x204105f6` [C]

b0 RX escape pending, b1 TX busy, b2 new register data, b3 send copyright, b4 send
diff, b5 send all, b6 send F1, b7 identify pending.
Link state `0x204103c4`: +0 RX count, +1 TX length, +2 TX index, +3 last byte sent. RX
buffer 0x20470e30, TX buffer 0x20470e51.

### 2.5 Front -> main register file (live 0x2047a03c, snapshot 0x2047a01c)

| Reg | Meaning | Reader | Tag |
| --- | --- | --- | --- |
| 0x00 | Front mode echo; reads 1 while the front is in its self-test mode | 0x200f097c | I |
| 0x01-0x0c | Version text; 7..12 must form `2.00-000` | 0x2005c900, 0x2005e8c0; 0x20093d50 reads 1..3 | C |
| 0x0d-0x11 | Key bits (1 = held), see section 3 | 0x2006e27c, power-on combos | C |
| 0x10 b5-b7 | Used only in the front self-test (2-bit value + done bit) | 0x200f097c | U |
| 0x12 | Never read | - | C |
| 0x13 | Touch status: coordinates are accepted only when it equals the expected value (0) | 0x200efea4 | C |
| 0x14-0x17 | Touch X, Y, big-endian; 9999 = no touch | 0x200efea4 | C |
| 0x18-0x19 | MAIN DIAL counter, big-endian u16 | 0x200386fc | C |
| 0x1a | Copied to 0x2041013b with each dial move, and min(v,1) to 0x2041013a: a dial speed/acceleration hint from the front | 0x200386fc | I |
| 0x1b | MULTI counter (u8) | 0x2003b9a4, 0x20038534 | C |
| 0x1c / 0x1e | AF MAIN / AF SUB pot | 0x200fb4d0.. | C |
| 0x1d / 0x1f | RF/SQL MAIN / SUB pot | 0x200fb4d0.. | C |

### 2.6 Main -> front register file (desired 0x20479ffc, shadow 0x2047a00c)

Defaults (0x202f2408, identical in all 31 releases): `00 00 00 00 67 80 90 a7 af c3 ca dc 86 aa 20 08`.

| Reg | Meaning | Writers | Tag |
| --- | --- | --- | --- |
| 0x00 | Front mode: 0 run, 1 front self-test (adjust mode), 2 enter firmware-update boot (sent polled as `FE 00 02 FD` by the update) | 0x200f0a28/0x200f0918, 0x2005cc58 | C (values), I (names) |
| 0x01 | LEDs: b0 POWER lamp (1, or the blink bit 0x20410084 b6 while the saver is on or on screen 0x5c), b1 TX/RX green (squelch open on MAIN or SUB; or RX during TX in some band states), b2 TX/RX red (set only while 0x204105fa b7 (TX) and 0x20410875 b4 are both set) | `front_led_update` 0x2005478c, `front_set_power_state` | I (strong: power-up sends 01; manual: saver makes the POWER lamp blink; TX/RX indicator red/green) |
| 0x02 | b1 = MAIN busy (squelch open) | 0x2005478c | U (purpose) |
| 0x03 | LCD backlight: LCD Backlight setting (0x20481598, 0..255) + 1 (255 stays 255); 0 while the screen saver is on or the radio is off. Adjust mode uses 1 (min) and 0xff (max) | `front_backlight_update` 0x200549d4, 0x2000e140 | C |
| 0x04-0x0f | Constants from the default block; never written | - | U (likely front calibration/config) |

So the LCD backlight PWM is generated by the front unit, not by main. [I strong]

### 2.7 Link start, stop, update

- `front_link_start` 0x2007c0a4: idle live regs, default out regs, SCIF4 init, handshake
  (identify until F0, then up to 12 ticks for the first data), copy version bytes 1-12
  to the snapshot. Called from `front_reset_release_and_start` 0x2006b034, which first
  waits 10 ms, drives P5_6 high (0x20100d7c, FRES release [I]), waits 30 ms.
- `front_set_power_state(mode)` 0x2007c0e4: mode 1/2 -> reg0=0, LEDs off, backlight 0;
  else reg0=0, reg1=1 (POWER lamp on), backlight kept. Then blocking flush.
- `front_scif4_stop` 0x2007bbb4 at power-off: IRQs off, SCSCR=0, module stop.
- Version check (0x2005c900): regs 7..12 formatted `R7.R8R9-R10R11R12` against
  `2.00-000`; mismatch sets 0x2041026c. All 31 releases check the same string. [C]
- `front_fw_update_run` 0x2005d658: sends `FE 01 01 FD` and `FE 03 <backlight> FD`
  polled, then `front_fw_update_session` 0x2005cc58 with the image at flash offset
  0x3f0000 or 0xbe0000 (by boot slot 0x204107f1), then P5_6 low, then 0x2006b034 to reset
  and restart the link. Session protocol as far as read: `FE 00 02 FD` (reg0 = 2,
  enter boot), wait for 0x55, a 9-byte header, single-byte 0x55 / 0xAA handshakes, blocks
  of 8, 13 and 2 bytes, 0xAA acks. [I] (sequence only skimmed)
  Data frames (0x2005cb7c) are `FE FE <cmd> <addr 24-bit BE> <256 image bytes> FD`, with
  the address and data FF-escaped for bytes >= 0xFA (0x2005ca04); the image bytes come from
  a RAM buffer whose pointer (0x20410354) is set to 0x206a0740 before the session. The
  whole finished frame, FE FE and FD included, is then passed through the rolling XOR
  0x2005c97c (out = in XOR (s + n), then s = in, n += 1; state 0x20410273/0x20410274) before
  it goes on the wire. So the XOR is a link scrambler applied by main to what it sends,
  not a decode of the stored image (corrected by verification; whether the flash copy is
  itself encrypted was not checked). 0x2005c9c4 scrambles a 5-byte command frame
  `FE FE 0F 00 FD` the same way. [C]
- `front_fw_update_from_file` 0x2005dca4 uses the same block helpers (SD-card update path). [I]

---

## 3. Keys

### 3.1 Scan [C]

`key_scan_row` 0x2006e27c visits one byte of 0x0d..0x11 per call (row index
0x204103af, wraps after 4). A press is a bit that changed and differs from the polarity
mask (0x202eff5c, all zero). The lowest such bit indexes the key-code table 0x202f0028.
Code 0x1b (MULTI push) is dropped when 0x2003c0cc says so. Bit and code are stored at
0x204103b0/0x204103b1. Bit/key layout (front-panel.md has the per-key table):

```
reg 0x0d: b0 TRANSMIT b1 CALL/DR b2 VOX/BK-IN b3 MENU b4 FUNCTION b5 M.SCOPE b6 QUICK b7 XFC
reg 0x0e: b0 P.AMP/ATT b1 NOTCH b2 NB b3 NR b4 EXIT b5 SPEECH/LOCK b6 AFC/AUTO TUNE b7 MEMO PAD
reg 0x0f: b0 SCAN b1 TONE b2 A/B b3 V/M b4 SPLIT b5 RIT b6 kHz/M-CH b7 PBT
reg 0x10: b2 MULTI push  b3 MAIN knob push  b4 SUB knob push
reg 0x11: b2..b5 external keypad (b2 -> code 0x23, b3 -> 0x22, b4 -> 0x21, b5 -> 0x20; keypad index = code - 0x20, which index is M1 is [I])  b6 MIC DN  b7 MIC UP
```

`key_reset_state` 0x2006ca58 sets the snapshot of all five rows to 0xff (hence the lost
first press noted in front-panel.md) and clears hold state.

### 3.2 Key code -> function code [C]

Table 0x202f0050 (u16, index code-1):

| Code | Key | Func | Code | Key | Func |
| --- | --- | --- | --- | --- | --- |
| 01 | MIC UP | 05 | 0f | XFC | 00 (handled specially: 0x3e in some states) |
| 02 | MIC DN | 06 | 10 | AFC/AUTO TUNE | 40, reassigned by [AUTOTUNE/AFC] Key (0x2048121e) via 0x202f20ca |
| 03 | TRANSMIT | 07 | 11 | SPEECH/LOCK | 3d |
| 04 | CALL/DR | 1c | 12 | RIT | 0c |
| 05 | VOX/BK-IN | 08, reassigned by [VOX/BK-IN] Key (0x2048121d) via 0x202f20b8 | 13 | kHz/M-CH | 0d |
| 06 | P.AMP/ATT | 1d | 14 | PBT | 0e |
| 07 | NOTCH | 44 | 15 | SPLIT | 17 |
| 08 | NB | 3b | 16 | A/B | 14 |
| 09 | NR | 3c | 17 | V/M | 15 |
| 0a | MENU | 36 | 18 | SCAN | 26 |
| 0b | FUNCTION | 22 | 19 | TONE | 27, reassigned by [TONE/RX>CS] Key (0x2048121f) via 0x202f20e8 |
| 0c | M.SCOPE | 35 | 1a | MEMO PAD | 25 |
| 0d | QUICK | 39 | 1b | MULTI push | 49 |
| 0e | EXIT | 32 | | | |

Other codes (in `key_dispatch` 0x2006cccc):
- 1c/1d: touch soft keys, resolved by `touch_key_to_function` 0x200f023c.
- 1e/1f: MAIN / SUB knob push -> function 0x3a, with 0x204103ac[0] = 0/1 (which knob).
- 20..23: external keypad M1..M4 (keypad index in 0x204103ac[0]). Function 0x108 unless the
  mode and the External Keypad settings allow: CW + KEYER (0x20481244) -> 0xb8 (keyer memory),
  SSB/AM/FM/DV + VOICE (0x20481243) -> 0xa3 (voice memory), RTTY + RTTY (0x20481245) -> 0xc5.
  If none of the three settings is on, the keypad does nothing.
- 24/25: MIC UP/DN auto-repeat (from `key_mic_autorepeat`) -> 0x10b / 0x10c.
- MIC Up/Down Keyer (0x2048168d) on: the mic keys stop acting as UP/DN (they become a
  paddle, section 8). Mechanism (corrected by verification): at 0x2006cd14 codes 01, 02,
  24, 25 only skip the saver-wake / first-press-consume block; the actual swallowing is at
  0x2006d11c, where the per-screen remap list 0x202f162c maps functions 05, 06, 0x10b,
  0x10c to 0 (no handler). That remap sits on the main-screen path (0x2006d0f0), not on the
  0x2006d098 / 0x2006d0a4 alternative paths. [C]

Then per-screen `{from,to}` lists (0x2006c994; 0xfffe wildcard, 0xffff end) remap the
function, and `key_function_handler_lookup` 0x2006c954 finds the handler in the
434-entry `{u16 func, u32 handler}` table 0x202f009c (default 0x2006c94c). The handler
returns a beep code: b0-5 beep id, b6 force MAIN, b7 force SUB, else the operating band
(`key_beep_for_result` 0x2006cac8 -> `beep_play` 0x2000bb58).

Across releases: the key bit table, polarity table and front defaults are byte-identical
in all 31. The function numbering moved twice: at 1.20 every function >= 0x20 moved up by 2,
and at 1.40 the mic-repeat functions moved from 0x10a/0x10b to 0x10b/0x10c; the key ->
key-function assignment itself did not change. [C] (Verification re-ran the byte search:
the 1.50 code->function table occurs in 1.20-1.50 and the same table with functions >= 0x22
lowered by 2 in 1.02-1.13; the 1.50 mic/knob words occur in 1.40-1.50 and the 0x10a/0x10b
form in 1.30-1.32. The form used in 1.02-1.24 was not matched by either pattern, so the
mic-repeat numbering before 1.30 is [U].)

### 3.3 Short press, hold, repeat [C]

- `key_hold_register(short, long, ticks, beep)` 0x2006cbd4 (403 callers) fills the hold
  record 0x20470e20 {key bit, u16 ticks, short cb, long cb, active, beep} and sets
  0x204103ae b7. `key_hold_service` 0x2006cb44 calls the long callback when the hold
  counter 0x20410822 reaches `ticks` with the key still down (`key_still_held`
  0x2006cb1c), or the short callback on release. Usual values 0x7d (1 s) and 0x25. While a
  hold is pending the scanner is skipped (front-panel.md).
- MIC UP/DN repeat (0x2006e1a0): exactly one of reg 0x11 b6/b7 held; first repeat after
  125 ticks, then every 0x204103b2 ticks; emits 0x24 (UP) or 0x25 (DOWN).

### 3.4 A hidden key sequence [C mechanism, U where]

Function codes 0x1c3, 0x1c4, 0x1c5, 0x1c6 step a counter (0x204103b7) only in that order
(`key_secret_seq_step` 0x2007b4c0); 0x1c7 then registers a 1000-tick hold whose long
callback 0x2007b538 sets 0x2041143c b3 and posts code 0x0c to 0x20410669 (which the
mode loops act on). These five functions are produced only by one screen's soft-key table
(0x2030b784, used at 0x200ad908); which screen, and what code 0x0c does, is not
established.

---

## 4. Encoders, pots and touch

- MAIN DIAL (`main_dial_read` 0x200386fc): live vs snapshot BE16 at reg 0x18; the
  snapshot is updated, |delta| clamped to 255 goes to 0x20410139, direction to
  0x2041013e b7, reg 0x1a to 0x2041013b. [C] Counts per detent and the carry behaviour are
  in front-panel.md.
- MULTI: reg 0x1b vs snapshot (0x2003b9a4, 0x20038534). [I]
- Pots: `pots_change_detect` 0x200fb4d0 / `pots_tick` 0x200fb79c compare regs 0x1c-0x1f
  with the snapshot. Each pot has a "held off" flag (0x20410611.. MAIN/SUB AF,
  0x20410613.. RF/SQL) so that after a remote or menu change the knob only takes over once it
  is moved. Apply functions: AF MAIN 0x200fb3f4, AF SUB 0x200fb3fc, RF/SQL MAIN 0x200fb2a4,
  RF/SQL SUB 0x200fb2ac, interpreted by RF/SQL Control (0x204811f2: 0..2, default 2). Any
  movement wakes the saver. [I]
- Touch (`touch_read` 0x200efea4) takes reg 0x13 and the 4 coordinate bytes with
  interrupts off; anything but status 0 reads as 9999/9999. `touch_poll` 0x200eff50 acts on
  the press (code 0x1c), state in 0x204af1ae (b5 = wait for release, +6/+8 x/y), hold
  counter 0x20410860. [C]
- Touch calibration is a power-on mode (MENU+EXIT, section 6). The front self-test
  (`front_selftest_*` 0x200f0918-0x200f0a64) sets out-reg0 = 1 and reads reg 0x10 b5-b7 back.
  The raw-to-screen clamp 0x200f0a94 limits to 0..319 x 0..239. [U]

---

## 5. Power

### 5.1 Lines [C unless marked]

| Pin | Net (service manual) | Use |
| --- | --- | --- |
| P1_5 | PWRK | POWER key, active low; IRQ5 in standby, polled when on |
| P4_11 | PDV | Must be high to accept power-on; its IRQ3 function is armed as "supply lost" [I]; a run loop that sees it low calls `power_fail_shutdown` 0x2006bdf0 [I] |
| P1_6 | VBUS | USB cable present (low = present, read inverted); IRQ6 |
| P8_12 | UPWS | USB block power switch, driven = VBUS present |
| P8_10 | CPLD_SLP | Driven low entering standby, high at power-on (0x20100614) [I] |
| P5_6 | (FRES) | Front-unit reset: low after a front update, high before the link starts [I; matches SM: P5_6 ball A9 = FRES] |
| P5_10 | (SCRES) | Sub-CPU reset (SM: ball B7); released by driving P5_10 to input [I per SM/icom-docs; not yet traced in E1.50] |
| P3_2 | CRXD ([REMOTE] data) | Read at power-on: low = shunt plug in [REMOTE] (adjust-mode entry) |
| P3_0 / P4_8 | CBSY / UDBSY | CI-V bus activity; IRQ2 / IRQ0 wake the radio for CI-V power-on (bring-up 26) |

The net names come from the main-unit CPU pin table in the service manual text (pin and net
columns paired). P5_6 = FRES is confirmed(static): the release helper at 0x20100d7c writes
0x00400040 to PSR5 (GPIO 0xFCFE3114 = base 0xFCFE3000 + 0x114) -- PSR5 [mask|data], so this
sets P5_6 (bit 6) high -- called from front_reset_release_and_start 0x2006b034. The sub CPU's
own reset is a separate net, SCRES on P5_10 (SM ball B7), not the front FRES. The firmware
does drive P5_10 via PSR5 (its set value 0x04000400 appears 17x in the image), so P5_10 is a
used output; but the exact sub-reset assert/release (and whether release is a PM5 set-to-input
at 0xFCFE330A) is not isolated yet, so SCRES/P5_10 stays [per SM].

### 5.2 States: `0x2041039a` [C values, I names]

3 = off (standby), 1 = woken by CI-V (drivers serviced in standby, 200-tick window), 2 = on,
4 = "standby with remote" (Power OFF Setting (for Remote Control)). Other fields: +1
reset combo, +5 M.SCOPE+MENU combo, +0xb, +0xc MAIN-push combo, +0xd.

### 5.3 Standby (`standby_wait_power_key` 0x20068aac) [C]

P8_10 low; wait for P1_5 high for 10 ms; arm IRQ5 (power key), IRQ6 (VBUS -> UPWS), IRQ2
([REMOTE] CI-V), and IRQ0 (USB CI-V) only when CI-V USB Port (0x2048124a) is "Unlink"; P4_11
handling; software standby (STBCR1 = 0x80) and `wfi`. IRQ5 handler 0x20068920: P4_11 must be
high, P1_5 held >= 90 ms. In the CI-V wake state (1) the CI-V drivers run in a loop
until a power-on command or a timeout of 200 ticks (0x204aeea8). [I]

While off, IRQ6 still mirrors VBUS to UPWS (`irq6_vbus_isr` 0x200687c4), so plugging in
USB powers the hub/codec even with the radio off, unless 0x2041065e is set. [C]

### 5.4 Running: `power_key_poll` 0x20079de8 [C]

(Corrected by verification.) 0x204103bc b7 means "armed": it is set once P1_5 has read
high (released) for 3 ticks of counter 0x204aef09, so the press that powered the radio on
is ignored. A low P1_5 while armed calls `power_key_press` 0x20079d7c (beep, or a
saver-wake swallow), then sets b6 = press in progress and clears the counter. Held (low
with b6) >= 50 ticks and 0x2041065a b7 set: power off,
or, if Power OFF Setting (for Remote Control) 0x20481276 is set and nothing else forbids
it, the Standby/Shutdown choice (0x2003d8ac); in remote-standby state 4 the threshold is 10.
A short press acts on release (high again with b6 set, and only when the caller passes a nonzero argument): screen capture when Screen Capture [POWER] Switch
(0x20481216) is ON in normal mode (0x200799cc), or adjust-mode action in mode 4. The tick
period of the 0x204aef06 counters is not pinned down (the manual says "hold 1 s"). [U]

### 5.5 Power-off (`power_off_sequence` 0x20068dbc) [C]

Front: `front_set_power_state(1)` (LEDs and backlight off); settings saved; LAN, audio and
the other blocks stopped; ADC stopped (0x200fba34); front link stopped (0x2007bbb4); RTC UIE
off and RIIC1 stopped; 200 ms delay; out regs reset to defaults (keeping the backlight
byte); then back to standby. The watchdog-reset helpers 0x20068478 / 0x20068420 are used for
restarts and for the supply-lost IRQ3 path.

---

## 6. Power-on key combinations [C unless marked]

Read from the live front regs right after the link comes up, in `power_on_init`
(0x2006b068). "Shunt" = P3_2 low (a shorted 3.5 mm plug in [REMOTE], service manual 4-1).

| Keys held at power-on | Extra | Result |
| --- | --- | --- |
| MENU + FUNCTION | shunt | 0x2041061b = 1: **adjust mode** (service manual: MENU+FUNCTION + POWER with the shunt plug) |
| MENU + EXIT | - | 0x2041061b = 5: **touch screen calibration** (manual 10-5: hold MENU and EXIT, push POWER) |
| PBT + V/M | - | 0x2041039b = 1 -> `settings_all_reset` 0x2006a090 (all reset) [I that it is the user-facing all reset; the code path is the same one a signature mismatch takes] |
| M.SCOPE + MENU | shunt | 0x2041039f = 1, then tail-calls 0x20069ba4(0); also blocks the [DATA] jack set-up (0x200309c0 returns early) [U purpose: factory test] |
| QUICK + MENU | shunt | DHCP setting (0x20481254) := OFF, so the static 192.168.0.10 default applies [I purpose: factory LAN test] |
| QUICK + EXIT | - | 0x204105fe b3 [U] |
| MAIN knob push | - | 0x204103a6 = 1 [U] |
| SPEECH/LOCK + P.AMP | 0x204103f1 b0 | 0x2000ae20(0), 0x2000ac78 [U] |

The run-mode values of 0x2041061b: 0 normal (`mode_normal_loop` 0x200b8c74), 1 adjust
(0x200b90f4), 4 unknown (0x200b9214), 5 touch calibration (0x200b92fc). The front unit's
LED/LCD/key/volume/touch checks in adjust mode are 0x2000e0dc..0x2000e5xx: LED items light
out-reg1 bits one at a time; backlight items send 1 and 0xff.

---

## 7. Screen saver, LCD backlight, LEDs [C]

- LCD Backlight (0x20481598, 0..255, default 128) -> out-reg3 = value+1.
- Screen Saver (0x204815a7): 0 OFF, 1 15 min, 2 30 min, 3 60 min (default). Timeouts in
  0x20305ec8: 0, 9000, 18000, 36000 at 100 ms per tick (idle counter 0x204aef58).
  `saver_tick` 0x2007cd24 does not run the counter while transmitting, scanning, during a
  few screens (0x5f-0x62), etc. On timeout: 0x20410650 = 1, backlight 0, the POWER lamp
  blinks (0x2005478c), and the pot snapshot is refreshed so pot noise does not wake it.
- `saver_wake` 0x2007ccb4: any key, touch, knob, dial, pot or keyer input clears the
  saver and the idle counter.
- There is no "auto power off" in this firmware (no setting, string or timer). The
  only timer-driven off is the Time-Out Timer for TX (0x204811f7, radio core). [C]

---

## 8. CW keyer inputs [I]

- **Emulator (hw/ic9700_scif3unit.c):** the key-jack contacts are SUB-CPU reply byte 0x33 bits
  0/1, active-low (1 = open/idle). They idle open at realize (commit 6835eaf; before that they
  defaulted to 0 = closed, so the radio idled as a held key). A test hook `/machine/scif3-unit
  key-down` (bool, qom-set runtime, commit 491cd9e) closes them on demand to drive a keyed state
  (0x204101d1/d2, 0x204105fa active) for transmit-safety refuse proofs. **Fidelity note:** key-up
  -> all-0 takes ~1-1.7 s in the emulator vs ~0.25 s on the real radio. The model exposes the key
  only via the 500 ms-polled SUB-CPU register block, so de-key is floored at ~1 poll + keyer
  element completion; the real radio has a faster sub-500 ms de-key path the model does not
  reproduce. Not fixed (OHS workstation proofs tolerate ~1.7 s; the Pi real-keyer run covers full-
  fidelity timing) — revisit only if it bites.
- `keyer_read_inputs` 0x20053480 builds the key byte (0x204101d1): b7 from 0x20479e70 and,
  only when Key Type (0x2048168c) is not 0 (straight), b6 from 0x20479e6f (paddle dot/dash
  or straight key, from the radio-status block; the source of those two bytes was not
  traced), MIC Up/Down Keyer (0x2048168d) adds MIC UP/DN (live reg
  0x11 b7/b6) as paddles, b5 = USB keying (0x20479f27, from `usb_keying_line`). Any input
  wakes the saver.
- `keyer_apply_type` 0x20053388: Paddle Polarity (0x2048168b) swaps b6/b7; Key Type
  (0x2048168c: 0 straight, 1 bug, 2 paddle, default paddle) shapes the element requests.
- `keyer_tick` 0x20053538: element timing from table 0x202ed88a by speed index; Dot/Dash
  Ratio 0x20481689 (28..45, default 30 = 3.0), Rise Time 0x2048168a, Keyer Repeat Time
  0x20481688 (1..60 s, x10 ticks in 0x20053328), Side Tone Level 0x204815f7.
- Keyer memories load and save: 0x20053b38 / 0x20053c34 (EEPROM 0x3fc80 / 0x38ec0). [U]
- CW decoder: none found in main (no strings or settings). RTTY decode exists (settings
  0x2048168e-0x204816a0, output on USB (B) or [DATA]); the decoder is another subsystem.

---

## 9. USB (as main sees it) [C unless marked]

- VBUS: `usb_lines_poll` 0x20105a9c reads !P1_6 -> `usb_vbus_manage` 0x20105920: on
  connect, P8_12 (UPWS) = 1, then after 50 ticks USB-ready (0x20410a33) and four "resend"
  flags 0x204109dd-0x204109e0 [I: codec/port settings re-applied]; on disconnect UPWS = 0,
  ready = 0, and the same four flags are set.
- CP2102N status via the CPLD, byte CS2+6 (0x08000006): b0..b3 = the modem lines of the
  two virtual COM ports, b4/b5 = port A/B not open. `usb_keying_line(src)` 0x20105ae0:
  src 1 -> b1, 2 -> b0 (port A), 3 -> b3, 4 -> b2 (port B), forced 0 while that port is
  inhibited. Which of each pair is DTR and which RTS is [I].
- Inhibit Timer at USB Connection (0x20481242, default ON): when a port goes from "not open"
  to open, the 5000-tick timer 0x20410a1a[port] is loaded [C]; while it runs, and while the
  port is not open, keying from that port is ignored. The enable that
  `usb_port_inhibit_update` actually reads is 0x20479e31 (radio-status block +0x455), not
  the setting byte itself; that it is a copy of 0x20481242 is [I]. Matches the manual's
  description of the setting.
- Settings that pick the source: USB SEND 0x2048123f, USB Keying (CW) 0x20481240, USB
  Keying (RTTY) 0x20481241 (each 0..4: OFF, then the four lines; the menu forbids sharing).
- USB (A) = CI-V on SCIF0 (bring-up 26). USB (B) = SCIF1 (0xE8007800), function setting
  0x2048124f (0 OFF, 1 RTTY decode, 2 DV data). [I]
- USB audio is the PCM2901 on the FPGA side (usb.md); main only sets levels through the
  FPGA/DSP. No USB descriptors exist in main (the CP2102N and PCM2901 have their own). [C]

## 10. [DATA] jack and GPS [I]

- SCIF5 (0xE8009800) is the [DATA] jack: `data_jack_scif5_init` 0x200309c0 sets its baud
  from the active function (`data_jack_function` 0x2003081c, setting 0x20481250: 0 OFF, 1
  RTTY decode, 2 DV data, 3 GPS/Weather (default), 4 CI-V; forced to 5 in some DV states [U]),
  using DV Data/GPS Out Baud Rate 0x20481252, RTTY Decode Baud Rate 0x20481253, GPS Receiver
  Baud Rate 0x20481718 or CI-V DATA Baud Rate 0x2048124d. IRQs 0xf1-0xf4.
- GPS Out (0x20481251) is valid only with USB (B) = OFF or DV Data and DATA = GPS/Weather
  (manual). GPS sentence selections 0x2048171b-0x20481720. GPS parsing belongs to the D-STAR
  and GPS subsystem.

## 11. RTC (RX-8803 on RIIC1, address 0x32) [C]

- Driver state 0x204106c4 (+0 OK, +1 got IRQ, +2 initialised, +3 RAM byte, +4 busy); time
  image 0x204106c9: year, month, day, weekday (one-hot), hour, min, sec (BCD).
- `rtc_init` 0x200cb0d4 (once per power-on from the main loop): RIIC1 init, read the flag
  register (0x0E) up to 10 times; if VLF/VDET (b1/b0) is set or any field is out of BCD
  range, `rtc_set_default_time` 0x200caa08: clear flags, write 2000-01-01 00:00:00 Sunday,
  control 0xC1; RAM reg 7 = 0. Then control 0x0F = 0xE0 (UIE on: 1 Hz /INT), ext 0x0D = 0.
- `rtc_poll_1hz` 0x200cb2b4: the RTC /INT is IRQ4 (RTC_IRQ net), polled as IRQRR b4; on
  each edge the time is re-read and a 125-tick watchdog re-armed; if no edge arrives in time
  the display is refreshed anyway (0x200ca860).
- `rtc_get_time` 0x200cb348 gives the BCD time to the UI (34 callers). At power-off the
  control register gets 0xC0 (UIE off).
- Time zone: UTC Offset 0x204815f5 (s16, -168..+168 in 5-minute steps, +-14:00). The RTC
  holds local time [I]; GPS Time Correct (0x204815f4) and NTP Function (0x204815b3, server
  0x204815b4) set it. The NTP client belongs to the network subsystem.

## 12. ADC (supply and meters) [I]

`adc_start_scan` 0x200fb994: ADCSR = 0x20bf, continuous scan of AN0-AN7.
`adc_meters_sample` 0x201018bc copies, into the status block at 0x20479f36:
AN1 >> 6 (+0x562) and AN2 >> 4 (+0x560) always, AN3, AN4, AN6 >> 6 (+0x55a..+0x55e) only
while 0x20410a2a b5 (TX). Service-manual pin nets: P1_9 = VDL_ (supply voltage), P1_10 =
IDL_ (drain current), P1_11 = FORL_, then REFL_, ALCL_. So AN1 = Vd meter and AN2 = Id
meter, with FOR/REF/ALC sampled during TX. Supporting evidence (verification): the same
init puts P1_9, P1_10, P1_11, P1_12 and P1_14 (PMC1 mask 0x5e00) into their peripheral
function, i.e. exactly AN1, AN2, AN3, AN4 and AN6, the five channels that are read; the ADC
block is 0xE8005800 with ADCSR at +0x60. No battery or under-voltage alarm logic was
found in main beyond the P4_11 supply-sense line. The cooling-fan-like 10-bit PWM at
0xFCFF50E8 (0x200558dc) belongs to the protection/power subsystem.

## 13. Speaker and phones

No phones or external-speaker plug-detect input was found on main's GPIO in this study
(not searched exhaustively). [U] Speaker/Phones-related settings (External Speaker Separate 0x20481224, Phones Level
0x20481225, Phones L/R Mix 0x20481226, Speaker/Phones beep 0x20481227) are passed to the
audio path. [I] (An earlier guess in this study that P1_6/IRQ6 is a phones detect was
wrong: the service manual names it VBUS.)

---

## 14. Tables and globals (summary)

| Address | Name | Layout / meaning | Tag |
| --- | --- | --- | --- |
| 0x2047a03c | front_live_regs | u8[0x20], section 2.5 | C |
| 0x2047a01c | front_snapshot_regs | u8[0x20] | C |
| 0x20479ffc | front_out_regs | u8[16], section 2.6 | C |
| 0x2047a00c | front_out_shadow | u8[16] | C |
| 0x202f2408 | front_out_defaults | u8[16] | C |
| 0x202f2418 | front_copyright_xor | 17 bytes XOR 0x55 | C |
| 0x204105f6 | front_link_flags | section 2.4 | C |
| 0x204103c4 | front_link_state | rx count, tx len, tx idx, last tx | C |
| 0x20470e30 / 0x20470e51 | front RX / TX buffers | | C |
| 0x204103ac | key_state | +0 keypad/knob index, +3 row, +4 bit, +5 code, +6 repeat interval, +7 beep override, +0xb secret seq, +0x12 current function; +2 (0x204103ae) b7 hold pending, b6 repeat-class, b3 repeating | C |
| 0x20470e20 | key_hold_record | key, u16 ticks, short cb, long cb, active, beep | C |
| 0x20410822 | key_hold_counter | u16 | C |
| 0x202eff5c | key_polarity | u8[5] = 0 | C |
| 0x202f0028 | key_code_table | u8[40] | C |
| 0x202f0050 | key_code_to_function | u16[27] | C |
| 0x202eff4c | key_special_functions | u16[2] for codes 0x24/0x25 (mic repeat) = 0x10b, 0x10c; then 0x202eff50 u16[2] for codes 0x1e/0x1f (knob push) = 0x3a, 0x3a (corrected: not a {from,to} list) | C |
| 0x202f009c | key_function_handlers | {u16 func, u16 0, u32 handler}[434], count hard-coded in 0x2006c954 | C |
| 0x202f20b8 / 0x202f20ca / 0x202f20e8 | assignable-key tables | per setting value -> function | C |
| 0x2041061b | poweron_special_mode | 0/1/4/5 | C |
| 0x2041039a | power_state | +0 state, combo flags | C |
| 0x204103bc | power_key_state | b7 armed (released >= 3 ticks since power-on), b6 press in progress (corrected) | C |
| 0x20410650 | screen_saver_active | | C |
| 0x20305ec8 | screen_saver_timeouts | u16[4] | C |
| 0x204106c4 / 0x204106c9 | RTC driver / BCD time | | C |
| 0x20410a30 | usb_state | +0 first-call flag, +1 VBUS, +2 ready countdown, +3 ready, +4/+5 port inhibited, +6/+7 last port-not-open state | C |
| 0x20410a1a | usb_inhibit_timers | u16[2] | C |
| 0x204101c4 | keyer_state | +0xb speed index, +0xd inputs, +0xe requests | I |
| 0x202f967c | menu_item_records | 60-byte records: +0 RAM address, +8 default, +0xc min, +0x10 max, +0x14 format fn, +0x24 label pointer (473 records) | C |
| 0x202e8872 | civ_1a05_item_map | {u8 kind, u8 page, u16 record} per CI-V `1A 05` item | C |
| 0x202f162c | key_remap_mic_keyer | {from,to} remap list used when MIC Up/Down Keyer is on: 05, 06, 0x10b, 0x10c -> 0 | C |

Settings used in this area (RAM address, from the menu records; all [C]): LCD Backlight
0x20481598; Screen Saver 0x204815a7; Opening Message 0x204815a8; Power ON Check
0x204815a9; Screen Capture [POWER] Switch 0x20481216; Power OFF Setting (for Remote
Control) 0x20481276; Keyer Repeat Time 0x20481688; Dot/Dash Ratio 0x20481689; Rise Time
0x2048168a; Paddle Polarity 0x2048168b; Key Type 0x2048168c; MIC Up/Down Keyer 0x2048168d;
Side Tone Level 0x204815f7; USB SEND 0x2048123f; USB Keying (CW) 0x20481240; USB Keying
(RTTY) 0x20481241; Inhibit Timer at USB Connection 0x20481242; External Keypad VOICE /
KEYER / RTTY 0x20481243-45; CI-V USB Port 0x2048124a; USB (B) Function 0x2048124f; DATA
Function 0x20481250; GPS Out 0x20481251; DV Data/GPS Out Baud Rate 0x20481252; [VOX/BK-IN]
/ [AUTOTUNE/AFC] / [TONE/RX>CS] / [UP] / [DN] Key 0x2048121d-0x20481221; Beep Level
0x204811d7; Beep (Confirmation) 0x204811d9; RF/SQL Control 0x204811f2; UTC Offset 0x204815f5;
GPS Time Correct 0x204815f4; NTP Function 0x204815b3; GPS Receiver Baud Rate 0x20481718.

## 15. Constants and limits

- Front version required: `2.00-000` (all releases). [C]
- Identify retry every 5 ticks, give up after 75; first data wait 12 ticks. [C]
- RX frame maximum 0x21 bytes; register offsets < 0x20. [C]
- Hold 0x7d ticks (1 s); short hold 0x25; mic repeat first delay 125 ticks. [C]
- POWER: standby press >= 90 ms; release debounce 10 ms; running hold 50 ticks (10 in state 4). [C]
- Screen saver 15/30/60 min. [C]
- USB keying inhibit 5000 ticks after port open; USB ready 50 ticks after VBUS. [C]
- Front reset: 10 ms low, 30 ms settle (power-up). Power-off delay 200 ms. [C]
- RTC default date 2000-01-01. [C]

## 16. v14 (SQ6EMM) differences in this area [C sites, I purpose]

The v14 image has the same layout up to the end of E1.50, plus appended code. Patched sites
touching this subsystem:

| Site | E1.50 | v14 |
| --- | --- | --- |
| 0x200f023c `touch_key_to_function` | function entry | branch to 0x202f7484: calls an ICAP hook pointer at 0x202f73cc first; a nonzero return overrides the soft key |
| 0x200535a4 in `keyer_tick` | speed-table lookup | branch to 0x2040eab8: speed index overridable from 0x2040d040 (0xff = no override), and indexes above 12 use a new element buffer at 0x2040d074 |
| 0x2006a198, 0x2006a228, 0x2006b254 | `bl 0x20053b38` (keyer memory load) | `bl 0x2040d96c` |
| 0x200b8f5c | `bl 0x20053c34` (keyer memory save) | `bl 0x2040d97c` |
| 0x2006a0ac in `settings_all_reset` | `bl 0x20067f70` | `bl 0x2040d9a4` |
| 0x200eb90c | function entry (reads the pots) | branch to 0x2040f3b0 |
| 0x200f15f8, 0x200f1b38 | touch/screen code | branches to 0x2040ea3c / 0x2040ea5c |
| 0x200824c0 | function entry, called from run loops | branch to 0x202f7400 |
| 0x200b8e70 in `mode_normal_loop` | `bl 0x20031610` | `bl 0x202f750c` (ICAP hook slot 0x202f73d8) |

The SCIF4 driver, key tables, power and RTC code are unpatched. Details of the hooks belong
to 13-v14-icap.

## 17. Cross-references (other subsystems)

- 0x20069cd4 settings reset, EEPROM signatures `Partial`/`VFO Rst`/`SX3913 V5.41-E00` at
  0x3fcc0 (storage/settings).
- CI-V wake in standby (0x2001da3c, 0x2001fbb4 ..), USB (A) SCIF0, [REMOTE] SCIF2 (CI-V).
- SCIF1/SCIF5 data functions, RTTY decoder, GPS sentences, DV slow data (D-STAR/GPS, RTTY).
- ADC FOR/REF/ALC/Vd/Id scaling and meters; fan PWM 0xFCFF50E8 (radio core/protection).
- NTP client (network). Beep generation 0x2000bb58 (audio).
- Interrupt and register helpers 0x20106e40, 0x20105ccc/cec, 0x20408910/0x204088f8/0x20408950,
  OSTM1 delays 0x20005b40/0x20005b90 (interrupts/drivers).
- Front firmware image in SPI flash at 0x3f0000 / 0xbe0000 (storage/update).

## 18. Open questions

1. Out-regs 0x04-0x0f (`67 80 90 a7 af c3 ca dc 86 aa 20 08`): constant in all releases;
   what does the front do with them (LED brightness, touch calibration, ADC scaling)?
2. Out-reg 2 bit 1 (MAIN busy): what the front uses it for.
3. In-reg 0x1a: is it the front's dial-speed hint (acceleration), and how does main use
   0x2041013a/0x2041013b?
4. In-reg 0x13 values other than 0, and reg 0x10 b5-b7 in the front self-test.
5. The front update session protocol in full (header layout, block sizes, checksum);
   needs a step-through of 0x2005cc58 with the emulator answering.
6. Which screen produces functions 0x1c3-0x1c7 (hidden sequence), and what code 0x0c
   in 0x20410669 does.
7. Power-on combos with unknown effect: QUICK+EXIT, MAIN knob push, SPEECH/LOCK+P.AMP, and
   M.SCOPE+MENU with the shunt plug; run mode 4.
8. Tick period of the 0x204aef06 counters (power-key hold 50 ticks against the manual's 1 s).
9. Source of the paddle bytes 0x20479e6f/0x20479e70 (FPGA, sub CPU or CPLD register?).
10. Which bit of each CS2+6 pair is DTR and which RTS; the CPLD side of the CP2102N lines.
11. The 0x0c-code, P5_6 = FRES and P8_10 = CPLD_SLP identifications want a schematic check.
12. The DATA function value 5 (forced in some DV states) is not a menu value: what is it?

## Verification (skeptic pass)

A second agent re-disassembled the cited addresses in the E1.50 and v14 images (objdump on
the raw images at 0x20005000 plus small literal-pool and xref scripts). No emulator runs.

**Key claims checked:**

| # | Claim | Result |
| --- | --- | --- |
| 1 | F0/F1 handshake, F1 + full dump, diff-only updates, type 0x10 has no setter | Confirmed. Priority F1 > F0 > all > diff > copyright read at 0x2007be24. No `orr #8` on 0x204105f6 anywhere among its 21 literal-pool users. Wording fixed: the diff sends the first-to-last changed envelope, not "the first changed span" |
| 2 | Out-reg3 = LCD Backlight + 1, 0 under the saver | Confirmed (0x200549d4: 0x20410650 -> 0, else 0x20481598 + 1 with 255 kept). "PWM made by the front" stays [I] |
| 3 | Out-reg1 LED bits | Bit logic confirmed; meanings stay [I]. Added that b2 also needs 0x20410875 b4 |
| 4 | 27-code table, 3 assignable keys, 434-entry handler table | Confirmed (0x2006d030/48/60 index 0x202f20b8/ca/e8 by 0x2048121d/1e/1f when the function is 0x08/0x40/0x27; 434 is hard-coded at 0x2006c958) |
| 5 | MIC Up/Down Keyer swallows mic keys; keyer reads reg 0x11 b6/b7 | Effect confirmed, mechanism corrected (remap list 0x202f162c at 0x2006d11c, not 0x2006cd14). Keyer read confirmed |
| 6 | Adjust / touch-cal / all-reset combos | Confirmed: MENU+FUNCTION + PPR3 b2 low -> mode 1 (0x2006ae0c); MENU+EXIT -> 5 (0x2006acfc); PBT+V/M (reg 0x0f b7+b3) at 0x2006af8c. QUICK+MENU -> 0x20481254 := 0 also confirmed |
| 7 | POWER key polled: 50-tick hold, Standby/Shutdown option, short-press capture | Thresholds and actions confirmed; bit meanings wrong and fixed (b7 = armed after release, b6 = press). Hold also needs 0x2041065a b7 |
| 8 | IRQ6 drives UPWS; USB ready after 50 ticks | Confirmed (PSR8 write of !P1_6 unless 0x2041065e; 0x20105920) |
| 9 | Main never touches USB0/USB1; CS2+6; 5000-tick inhibit | Confirmed for both images (no literal in 0xE8010000-0xE8010FFF or 0xE8207000-0xE8207FFF, no movt 0xE801/0xE820). The inhibit enable read is 0x20479e31, so the tie to setting 0x20481242 is now [I] |
| 10 | P4_11 IRQ3 -> watchdog reset | Mechanism confirmed (0x200684e8 clears IRQRR b3 then 0x20068478 arms WDT reset and spins; 0x20068508 muxes P4_11; three run loops call 0x2006bdf0 when PPR4 b11 is low). "Supply lost" meaning stays [I] |
| 11 | Saver 0/9000/18000/36000; no auto power-off | Table and setting index confirmed; no "Auto Power" / "APO" text in the image or manuals. 100 ms tick is inferred from the 60-minute match |
| 12 | RTC defaults and 0x0F = 0xE0 | Confirmed (0x200caa08 writes 2000-01-01 Sunday and 0xC1; 0x200ca840 writes 0xE0 to reg 0x0F; flag check `tst #3`; BCD range checks). IRQ4 polling not re-read |
| 13 | Front firmware update | Lamp/backlight frames, FE 00 02 FD, flash offset by 0x204107f1, P5_6 low then high: confirmed. **Wrong:** the rolling XOR is applied by main to whole outgoing frames, not used to decode the image. Fixed in 2.7 and the JSON (function renamed) |
| 14 | Tables identical in all 31 releases; function renumbering | Confirmed by byte search (key-bit table, defaults, saver table, `2.00-000` occur once in every release; +2 shift at 1.20). Mic-repeat numbering before 1.30 unmatched, marked [U] |
| 15 | 473 menu records of 60 bytes; CI-V map | Confirmed: labels at +0x24 match, LCD Backlight 128/0/255, Screen Saver 3/0/3; records 152 and 167 map from CI-V 1A 05 0152 / 0167, as the CI-V manual lists |
| 16 | v14 patch sites | All 12 sites confirmed byte-for-byte as described; 0x202f7484 calls the slot 0x202f73cc (zero in the file). The 0x2040eab8 hook also rewrites the literal-pool word 0x2005394c to switch the element buffer |
| 17 | [DATA] = SCIF5, baud by function | SCIF5 base 0xE8009800 and the four baud settings confirmed; the jack identification stays [I] |
| 18 | ADC AN1/AN2 always, AN3/4/6 in TX | Confirmed in code (0x201019ac tests 0x20410a2a b5); pin mux supports the AN mapping. Net names stay [I] |

**JSON names sampled (22):** irq6_register, key_secret_seq_2, rtc_get_time, irq3_disable,
multi_dial_read, pot_rfsql_sub_apply, pot_af_sub_apply, front_scif4_txi_isr,
irq0_civ_usb_arm (gated by 0x2048124a != 0 at 0x20068b3c), key_secret_seq_final (1000-tick
hold), rtc_inited, standby_wait_power_key, radio_status_clear, rtc_read_regs,
key_set_beep_flag8 (writes 0x204103b4), screen_capture_request (reads 0x20481216),
front_rx_frame_dispatch, rtc_set_default_time, front_tx_regs_diff, power_key_poll,
usb_keying_line, wdt_force_reset. All consistent with the code except the
power_key_poll role (fixed). Not re-read: riic1_isr_rxi/txi, front_fw_update_from_file,
front_version_text (left as tagged).

**Table layouts checked:** 0x204105f6 flags (ok), 0x202f0028 key-bit table (ok; keypad bit
order clarified), 0x202f0050 (ok), 0x202f009c (ok, 8-byte records with a zero half-word),
0x202eff4c (wrong, fixed), 0x204103bc (wrong, fixed), 0x20410a30 (ok, extended),
0x20305ec8 (ok), 0x202f967c (ok), 0x202e8872 (ok).

**Changed:** sections 2.3, 2.6 (reg 1), 2.7 (XOR scrambler), 3.1 (reg 0x11), 3.2 (mic-keyer
mechanism, release history), 5.4 (power-key bits), 6 (M.SCOPE+MENU), 8 (Key Type gate), 9
(inhibit gate, disconnect flags), 12 (pin mux), 14 (four rows, one added).

<!-- synthesis-notes:start -->
## Synthesis notes (15, cross-study)

Added by the synthesis pass. See README.md for the whole-firmware view.

**Incoming cross-references**
- 01-boot-rtos: SCIF4 handlers on GIC 237-240 (0x2007b684/0x2007b84c).
- 02-interrupts-drivers: CPLD key writes spaced by MTU2 TGRF; VBUS IRQ6 on P1_6 -> P8_12; SCIF1 = USB(B) on P4_12/13.
- 03-ui-screens-strings: key-code -> function table 0x202f0050, function handlers 0x202f009c (434 entries), touch read from 0x2047a03c+0x14.
- 05-settings-eeprom-cal: power-on combination bits at 0x2047a03c+0xf (0x80, 0x08) trigger All Reset.
- 06-radio-core: MAIN DIAL counter live 0x2047a054 / snapshot 0x2047a034; pot handling 0x200fb4d0.
- 08-hw-links-fpga-subcpu: PTT bits from front register 0x2047a03c+0x11; the keyer/KEY jack was not found in 08's area.
- 11-storage-update: front power-up version check 0x2005c900 and boot update 0x2005d658; the front MCU is probably an RL78 (16-bit vectors) [I].

**Open questions answered elsewhere**
- Front-update protocol (2.7): 11-storage-update §6 decodes the unit bootloader protocol (sync 0x55 with the ICOM3913F magic, 256-byte escaped scrambled frames acked with FB, sum16 and run frames).
- Paddle bytes 0x20479e6f/70: see 08 (sub-CPU reply 0x33 inputs, an unproven link).

**Conflicts resolved**
- The MTU2 tick is 250 us (01, 02). The 50-tick POWER hold belongs to the separate 0x204aef06 counter block, whose period is still open.
<!-- synthesis-notes:end -->
