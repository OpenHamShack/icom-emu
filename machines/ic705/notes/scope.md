# IC-705 scope windows (705E140, 24 Nov 2026)

Source: the supplied E140 firmware, its front panel under QEMU, and RSPI3 traces.
No radio or network. `tools/scope_check.py` drives fpctl; it never writes guest RAM.

## What reaches the DSP/FPGA

`0x2011fa44` derives the window and `0x2011fc24` builds the words. The UI, not the
DSP model, selects per-band edges and decides when to scroll. There is no separate
CENTER/FIX/SCROLL enum or absolute edge pair on this link:

| Word | Field | Meaning |
|---|---|---|
| `13xxxxxx` | 23:0 | receive frequency / 100 Hz, truncated |
| `12xxxxxx` | signed 23:0 | window midpoint minus receive frequency, Hz |
| `30xxxxxx` | 23:20 | configuration tag, echoed in the SSIF3 header |
| | 17:8 | **full** window width, kHz, all ten bits |
| | 4:3 | sweep SPEED: FAST=0, MID=1, SLOW=2 |
| `31xxxxxx` | 8:0, 15:9, 16 | span-dependent decimation, level compensation, decimation=1 flag |

Thus lower edge = RX + signed offset - width/2, upper edge = lower + width.
For FIX, tuning changes the offset in the opposite direction to RX. SCROLL-C and
SCROLL-F hold a window until the CPU moves it at an edge. A SPAN change in SCROLL-C
recentres the window on the receive carrier; CENTER defaults to USB's filter
centre, 1500 Hz above it. Long SPAN selects the smallest span. Short CENT/FIX
returns from a Scroll variant to its corresponding ordinary mode; long CENT/FIX
toggles the corresponding Scroll variant.

The 14 MHz band's default EDGE sets are 14.000–14.350, 14.000–14.100,
14.100–14.350 and 14.000–14.050 MHz. The test edits No.4 to 14.100–14.150 through
SCOPE SET > Fixed Edges > 11.00–15.00 > No.4, so every set has a known carrier to
check. In SCROLL-F, No.2 shifts to 14.100–14.200 with RX at 14.1025; crossing No.4's
lower edge shifts its 50 kHz window to 14.050–14.100. The model follows the words;
it must not implement a second set of band tables or scrolling rules.

All offered CENTER/SCROLL-C spans, with the span-dependent `31` word observed:

| UI span (± kHz) | Full width (kHz) | `31` word |
|---:|---:|---|
| 2.5 | 5 | `3100cb33` |
| 5 | 10 | `3100b699` |
| 10 | 20 | `3100a24c` |
| 25 | 50 | `3100881e` |
| 50 | 100 | `3100740f` |
| 100 | 200 | `31005e07` |
| 250 | 500 | `31004403` |
| 500 | 1000 | `31012401` |

The model directly synthesizes RF bins, so the DSP's decimation and compensation
are already accounted for by the chosen window and raw level scale. Applying the
`31` gain again would make a carrier's strength depend on span.

## Reference level, sweep speed and waterfall speed

REF is entirely in the CPU conversion at `0x201203b4`: displayed point =
clamp(raw + u16[0x203e1bb6]/5 - 80, 0, 160). Its default is 200 (0 dB). Turning
the main dial while REF is open changes that value, not `12/30/31`. Do not apply
REF in the model too. The dial can accelerate; use the accepted REF, not a count
of knob steps, to calculate the expected height change.

The soft SPEED key changes `30` bits 4:3. The model now uses its existing synthetic
FAST cadence (~30 Hz), half for MID and a quarter for SLOW. These are emulator
cadences, not measured real-radio sweep rates. A speed change starts a new complete
frame with the new tag. Previously all three settings generated at FAST speed.

SCOPE SET > Waterfall Speed (Slow/Mid/Fast, default Mid) changes CPU rendering;
no `12/30/31` setting changes. Likewise HOLD freezes the CPU display while the
spectrum stream continues. The test exercises both independently of sweep SPEED.
Taps also send `44640000`/`44000000` (key beep); those are not scope settings.

## Running the check

```
emu/.venv/bin/python3 machines/ic705/tools/scope_check.py --stdio --out /tmp/705-scope
machines/ic705/tools/regress_boot.sh
```

Omit `--stdio` to use the normal Unix QMP/fpctl sockets. With it, QMP uses stdio
and fpctl uses a QEMU pipe chardev, for sandboxes that reject socket binds. Both
run the same firmware, touch controller, key scanner and fpctl parser.

The check compares the expected RF window with the CPU's outgoing words, finds a
known carrier's maximum in the 475 published points, and independently finds its
column in the newest waterfall rows. The tolerance is three pixels. Points map to
LCD columns 3–477. The default -60 dBm carrier at 14.105 MHz is strongest except in
Fixed No.2 (14.088 MHz), and after scrolling down to 14.09 MHz (14.0935 MHz).

It covers all eight spans in CENTER and SCROLL-C; four EDGE sets in FIX and
SCROLL-F; edge editing; tuning within FIX and across Scroll edges; reference
level; all three sweep speeds and their conversion rates; Waterfall Speed; and
HOLD/release. Screens, a JSON result list and DSP traces stay outside tracked
source. The word decoder only knows RX to 100 Hz, so the tests tune on 100 Hz
boundaries; sub-100 Hz tuning accuracy remains outside this model's contract.

Validation on the supplied offline QEMU v11.1.1 build: **99/99 checks passed**,
including 56 carrier-column comparisons (largest error 1.29 pixels). The unchanged
IC-705 boot regression hash also passed. No shared `hw/rza1` or `hw/parts` changes.
