# IC-9700 front panel: what the main CPU reads from the front unit

The front unit talks to main over SCIF4 in FE <reg> <data> FD frames (front_cpu.py, the
reference; the machine's own front unit is hw/ic9700_front.c, worked by its fpctl socket).
Main's receive parser (@0x2007b5d4) copies any frame of type < 0x20 into its live
register file at 0x2047a03c, starting at offset <reg>, and sets bit 2 of 0x204105f6.
0x2047a01c is main's snapshot copy, which the key and dial code compares against.
Everything here was found in 9700E150 and checked on the emulator with tools/panel.py.

## Register map

| Offset | Meaning | Idle (main @0x2007bff4) |
| --- | --- | --- |
| 0x00 | ? | 0 |
| 0x01-0x0c | version text; 0x07-0x0c must read "200000" ("2.00-000") | spaces |
| 0x0d-0x11 | key bits, 1 = held (the scanner reads these five) | 0 |
| 0x12-0x13 | ? (not read by the key scanner) | 0 |
| 0x14-0x15 | touch X, big-endian pixels; 9999 = not touching | 0x270f |
| 0x16-0x17 | touch Y, big-endian pixels; 9999 = not touching | 0x270f |
| 0x18-0x19 | MAIN DIAL counter, big-endian 16-bit | 0 |
| 0x1a | copied by main beside the dial count; left 0 | 0 |
| 0x1b | MULTI counter, 8-bit, 1 count per detent | 0 |
| 0x1c | AF, MAIN knob (0 = minimum; 0xFF treated specially) | 0x01 |
| 0x1d | RF/SQL, MAIN knob: below 0x80 RF gain (RFG), above it squelch | 0x80 |
| 0x1e | AF, SUB knob | 0x01 |
| 0x1f | RF/SQL, SUB knob (0x30 shows RFG on the SUB band) | 0x80 |

Touch: a tap on FM (30,38) opens the MODE menu.
MAIN DIAL: 12 counts per detent (one 20 kHz FM step). Leftover counts carry to the next
move but are added to it in a byte, so a single frame must stay under about 240 counts
(panel.py sends at most 20 detents per frame). An earlier note said 6 per step; that
came from two 50-count moves and their carry. MULTI: with the MULTI menu open, -5 counts took RF POWER from 100% to 95%. On the
main screen MULTI tunes in kHz steps (the "kHz" tag, top right).

## Keys

The scanner (@0x2006e27c) visits one byte of 0x0d-0x11 per main-loop pass (~8 ms of
guest time, 0.02-0.2 s of wall time here), not per frame. A press is a bit that changed and now differs from the polarity
table at 0x202eff5c (all zero, so 1 = held). The lowest such bit is looked up in the
key-code table at 0x202f0028:

    0x0d: 03 04 05 0a 0b 0c 0d 0f
    0x0e: 06 07 08 09 0e 11 10 1a
    0x0f: 18 19 16 17 15 12 13 14
    0x10: -- -- 1b 1e 1f -- -- --
    0x11: -- -- 23 22 21 20 02 01

At times main sets its snapshot of all five bytes to 0xff (@0x2006ca74). The first
press after that changes no bit from 0 to 1 against the snapshot, so it is lost. Sending
each byte once as 00 brings the snapshot back to idle.

Bit numbers below are (reg - 0x0d) * 8 + n. Names are the IC-9700 manual's legends,
matched to what each bit did on screen (tools/keymap_sweep.py, 0.8 s holds):

| Bit | Code | Key | Seen |
| --- | --- | --- | --- |
| 0 | 03 | TRANSMIT | TX badge turns solid (transmitting); press again to stop |
| 1 | 04 | CALL/DR | call channel C1 |
| 2 | 05 | VOX/BK-IN | VOX shown |
| 3 | 0a | MENU | MENU screen |
| 4 | 0b | FUNCTION | FUNCTION screen |
| 5 | 0c | M.SCOPE | push: mini scope (blocked while both bands show); hold: full spectrum scope |
| 6 | 0d | QUICK | QUICK MENU |
| 7 | 0f | XFC | while held: shows the TX frequency (SPLIT on) |
| 8 | 06 | P.AMP/ATT | P.AMP off |
| 9 | 07 | NOTCH | AN (auto notch) |
| 10 | 08 | NB | NB (in USB; greyed out in FM) |
| 11 | 09 | NR | NR |
| 12 | 0e | EXIT | closes MENU and sub-screens; nothing on the main screen |
| 13 | 11 | SPEECH/LOCK | hold: "dial lock" popup, MAIN DIAL stops tuning |
| 14 | 10 | AFC/AUTO TUNE | AFC |
| 15 | 1a | MEMO PAD | hold saves the frequency; push brings it back |
| 16 | 18 | SCAN | scan select window |
| 17 | 19 | TONE | tone set window |
| 18 | 16 | A/B | VFO A to VFO B |
| 19 | 17 | VFO/MEMORY | memory mode (MEMO 1) |
| 20 | 15 | SPLIT | SPLIT |
| 21 | 12 | RIT | RIT 0.00 |
| 22 | 13 | kHz/M-CH | hold: tag kHz to M-CH, then MULTI steps memory channels |
| 23 | 14 | PBT | BW/SFT window, PBT1 tag |
| 26 | 1b | MULTI push | RF POWER / MIC GAIN / MONITOR menu |
| 27 | 1e | MAIN knob push | the upper band becomes the operating band |
| 28 | 1f | SUB knob push | push: lower band becomes the operating band; hold: SUB on/off |
| 38 | 02 | MIC DOWN | frequency down one step |
| 39 | 01 | MIC UP | frequency up one step |

Bits 34-37 (codes 23-20) are the external keypad M1-M4: they map to function 0 unless
one of 0x20481243/44/45 (keypad VOICE / KEYER / RTTY settings, presumably) is set
(main @0x2006ce70).

### SUB off (23 Nov hardware observation)

Brian's radio refuses CI-V `07 D1` with `FA` while SUB is off; with SUB on it returns
`FB`. Holding the lower-left AF/RF knob toggles SUB (`hold SUB_PUSH` on fpctl).
SUB on/off already belongs to main firmware: Dualwatch, bit 2 of `0x2047f032`, read/set
by CI-V `16 59`. Bit 3 is the selected band, a separate state (`07 D2`).

`hw/ic9700.c` wires SCIF0/SCIF2 and their busy/echo signals; it does not decode CI-V.
`hw/ic9700_front.c` sends bit 28 and waits for the firmware's long-press callback.
There is no host-side SUB flag to initialise or toggle, and `subcpu-*` configures the
DV DSP, not the SUB receiver. Keep the existing power-up state and EEPROM defaults.

`python3 machines/ic9700/tools/regress_suboff.py` boots with blank EEPROMs and checks
default SUB on, a knob hold off/on, and CI-V `16 59` off/on, with `07 D1` replies on
both USB and [REMOTE]. It also checks that refusal does not change the selected band.
The regression needs the built QEMU and a private `flash.bin` (`ICOM_FW_DIR` or
`--flash`). Validated on 24 Nov 2026 against both `9700E150.dat` (stock 1.50) and
`9700_v14.dat` (ICAP v14): the existing firmware refuses `07 D1` with SUB off
and accepts it with SUB on. The reported unconditional acceptance was not reproduced.
The shared select handler at `0x20012c94` checks Dualwatch before selecting SUB;
`0x200eb608` changes Dualwatch, while selection itself uses `0x200eb514`.
No additional machine flag or firmware patch is needed for these images.

The regression runs QEMU headless over local pipe chardevs, waits for standby and
both CI-V drivers, and leaves [REMOTE] idle between requests. It disables CI-V
Transceive (`1A 05 0127 00`) only in its disposable settings so unsolicited
frequency/mode broadcasts cannot collide with the test controller on that single wire.
SUB's power-up state is checked before any SUB setter runs.

Corrections (22 Nov): the first table had EXIT at bit 5 and M.SCOPE at bit 38. Bit 5
"closed MENU" only because M.SCOPE does that; bit 38 had the scope already open from an
earlier un-restored key, and its own effect (one step down) looked like part of it.
Main's key-to-function table settled it.

## How a key is acted on

- 0x2006cccc turns the key code into a function code: codes 01-1b go through the table
  at 0x202f0050; 1e/1f (knob pushes) give 0x3a; 1c/1d are the touch soft keys; 24/25
  are mic UP/DOWN auto-repeat. Per-screen {from, to} lists then remap it (0x2006c994),
  and 0x2006c954 finds the handler in {u16 function, u32 handler} pairs at 0x202f009c.
- Short press vs hold: a handler can register a short and a long callback with a hold
  time (0x2006cbd4: 0x7d = 125 ticks for the usual 1 s hold, 0x25 for 0.3 s). Bit 7 of
  0x204103ae is "hold pending"; 0x2006cb44 runs the long callback when the counter at
  0x20410822 reaches the hold time with the key still down, and the short callback when
  the key is released first. So short actions happen on release.
- The tick is every second MTU2 ch3 compare (0x20005c74). On the workstation the counter runs at
  ~50 per wall second, so a 1 s hold takes ~2.5 s of wall time. panel.py `hold ID` waits
  on the pending bit instead of a clock.
- While a hold is pending the scanner is skipped, so other keys are ignored.
(Research agent, static; the hold and M.SCOPE behaviour then checked live.)

The last six were placed by behaviour, not by the screen alone: USB with SPLIT on, each
candidate held 2.5 s, then MAIN DIAL +5, then MULTI +2, then a short push. LOCK showed
as the dial not moving, MEMO PAD as the push recalling the held frequency, and kHz/M-CH
as MULTI stepping memory channels. An earlier version of this table had bit 28 as the
MAIN knob push; pressing 28 then 27 showed it is the SUB knob.

## Touch, knobs and lost input (22 Nov, research agent, checked live)

- Touch is read from the live copy (0x2047a03c+0x14) every main-loop pass by 0x200eff50,
  and acts on the press, not the release (code 0x1c on the first pass that sees the
  finger on a button). No debounce or minimum down time.
- For about 0.7 s of wall time after an accepted press, main ignores touch, keys and
  MULTI moves (busy byte 0 of 0x204169f8 / 0x20416a04; maybe the confirmation beep).
  panel.py waits for it to clear before sending input.
- About 1 in 15 front frames used to arrive mangled. Main's SCIF4 ISR reads FRDR until
  empty and keeps only the last byte, and the SCIF model paced the next chardev byte
  from the last one's arrival rather than from the read. Fixed in hw/rza1/scif.c; panel.py
  also reads each write back and resends it.
- front_cpu.py escaped bytes FD-FF as FF, b-0x10, but main expects FF 0D/0E/0F, so those
  values never arrived (MULTI or the dial counting back below 0, for example). Fixed.
- MULTI: lists move one row per move whatever its size; value screens multiply the size
  by main's acceleration for moves less than about 1 s apart. panel.py's encoder() turns
  like a hand by default; `enc ID N` on the socket waits out the acceleration so N
  detents give exactly N steps.
- Result: 40/40 short taps register (10/10 again after the SCIF fix), against 16/20.

## The front unit in QEMU (22 Nov)

hw/ic9700_front.c is the front unit inside the machine, so the radio boots and takes input
with nothing outside QEMU. It answers the identify, keeps the register mirror, and takes
the cross-radio control verbs on `-chardev socket,id=fpctl,...` (key, hold, press, enc, pot,
touch/release/tap, power, ptt, list; see the comment above front_begin()). The socket and
its parser are the shared hw/parts/fpctl.c, the same as the IC-705's; the 9700 supplies its
tables and callbacks, defers each reply with fpctl_defer() and answers with fpctl_complete()
once its steps are done. Every wait panel.py did is now a
step on a virtual-clock timer, reading main's RAM at the addresses above. Those are
9700E150's: before each command the device checks that main's code still holds each one
as a literal where E150 does, and falls back to fixed guest-time delays if not (`status`
says waits=ram or waits=timed). `ptt` is provisional: it toggles TRANSMIT.
`-M icom-ic9700,front-cpu=external` gives SCIF4 back to the fifth -serial.

## The TX badge

The red-outlined "TX" at top left is the normal "can transmit here" indicator. TRANSMIT
fills it in (transmitting), and an out-of-band frequency shows it dotted (C1 at 0.000.00).
The manual (p. 13) lists the three states. It is not a fault.
