# The mikrofale.cafe thread on SQ6EMM's firmware, tested (IC-705)

Work of 22 Nov 2026 on branch feature/705-forum. The thread (mikrofale.cafe tid 1296, posts
11-22 Nov) is user reports, untrusted; the claims were collected by the Icom Docs session in
internal research notes, and the verdicts, with run IDs and
screenshot paths, are in `results-705.md` beside it. This file keeps what the emulator work
found that outlasts the thread: how SQ6EMM's loader and his transverter store behave, and
which tools answer which question. Addresses are 705E140 main-image addresses unless a build
is named; his builds keep every stock address (notes/sq6emm.md). No Icom or SQ6EMM bytes here.

## SQ6EMM's builds held

All made locally with his MIT patcher from Icom's `.dat` (each reports "byte-identical to the
tested build"), in `private/ic705/patched/`, flash images in `patched/<name>/`, decoded images
in `private/ic705/sq6emm/decoded/`:

| Build | Date | From |
|---|---|---|
| 705E `trv14d` ("1.4D"), 705J `trv14d_wb` | 13 Nov | his repo history, be35f82 |
| 705E/J `20261113v1` | 13 Nov | patches/ |
| 705E `20261118v4`, `20261119v8`, `20261119v13`, `20261119v14`; 705J `20261119v14` | 18-20 Nov | patches/ |

## The A/B loader's POWER check (705E v14, loader at 0x20004000)

His check is 0x20004b1c, called from the slot selector 0x200049bc before either slot is
chosen. In order:
1. **WRCSR.WOVF set (the watchdog reset the chip): return "no switch" at once.**
2. DSFR bit 10 (woken by PWRK): go on only if the stock loader has already lit the POWER LED
   (PWRDS P10_3 driven high), i.e. the key stayed down through the stock wake check.
   Otherwise (no wake bit): go on only on a true cold start (no other DSFR bit, IOKEEP
   clear), enabling P8_7's input buffer first.
3. Poll PPR8 bit 7 (PWRK) 300 times, 3.84 M PMCCNTR cycles apart: 2.9 s at the CPU's 400 MHz.
   A release in that time boots the current slot as if nothing happened.
4. Still held: toggle the POWER LED every 38.4 M cycles (96 ms, about five flashes a second),
   up to 100 toggles (9.6 s), stopping early on release. Either way the answer is "switch":
   0x20004ea0/0x20004eb4 rewrite the slot marker sector (0xBF0000) and the other slot boots.

So the gesture is "hold POWER until the LED starts flashing"; releasing at the first flash,
after three, or never all switch (forum claim 2). QEMU's PMCCNTR counts 1 GHz of guest time,
not 400 MHz, so in the emulator the poll lasts 1.15 s and a toggle 38 ms.

Step 1 decides forum claim 1. Measured with `tools/slot_switch_trace.sh` (a build host runs
1122-193330-867125, 1122-193945-95811e, 1122-194537-4d902a):

| Power at switch-off | Off path (0x20078848) | Next loader pass | POWER held 8 s |
|---|---|---|---|
| battery | deep standby (0x20078278) | PWRK wake, WRCSR 0x1F: poll, blink, switch, marker rewritten | other slot boots |
| USB cable (VBUS low) | watchdog restart (0x20078864), then again every 4.27 s for ever | WOVF set (0xDF): returns at step 1 every time | nothing; the radio keeps cycling |
| DC (DCIN low), sub CPU still reporting battery | one watchdog restart, a service boot, then deep standby | WOVF set once; after the PWRK wake WRCSR is 0x5F (the firmware cleared WOVF) and the poll runs | other slot boots |
| DC, sub CPU reporting external DC (IC705_SUBCPU_STATUS=2d:04,2e:58, reading 600) | the same as the row above | the same | other slot boots |
| DC and USB, external DC reported | watchdog restart every 4.27 s, as USB alone | WOVF set every time | nothing |

So in the emulator it is the USB cable, not DC, that takes the slot switch away: with VBUS
low the radio never reaches deep standby, every boot is a watchdog boot, and the check
returns before polling. What the emulator cannot say is what a real radio does when POWER is
pressed in that USB-charging state (here the press does nothing at all; the charger-attached
off state is not modelled, notes/bring-up.md "Power"), nor whether a battery being charged
from DC keeps a real radio in the same restart loop (the BQ25703A model reports no charge in
progress). Either way the loader would see WOVF and skip the poll.

The choice between the two off paths (0x20078198) samples DCIN, VBUS and BTDET, but only when
the wake check is armed (0x20380420, set by 0x20078100) and each source has its own "already
seen" flag (0x20380421-23). The service boot after a USB restart re-arms the check
(0x200798b4 -> 0x200780f4), so USB cycles; after the DC restart the service boot went to deep
standby without re-arming it.

## Transverter settings: where they live, and whether they survive

Every 705 build from `trv14d` to v14 keeps TRV1-8 in one 0x70-byte record at EEPROM
**0x3E000**: magic "TRV7", version 0x00700002 (v14), a 16-bit checksum of bytes 12-0x6F at +8,
then 12 bytes per slot from +16 (RF kHz, IF kHz, and the power and delay settings). That is
clear of Icom's five settings blocks (the highest ends at 0x3C7FF), the signature (0x3FCC0) and
the S-meter record (0x3FD00), and no stock code uses 0x3E000. In RAM: the record 0x202f716c,
the copy last written 0x2037554c, the live RF/IF pairs 0x2037abe0 + 8 * slot, the active slot
0x202f6304.

- **Load** 0x202f7000 replaces all three calls of the stock settings load (0x2004e64c, at
  0x2007a2c8, 0x2007a3c0 and 0x2007b43c: normal boot and the two reset paths). A bad magic,
  version or checksum leaves the slots at zero and clears the last-written copy, so the next
  save writes.
- **Save** 0x202f6e68 replaces both calls of the stock incremental settings writer
  (0x2004e730: the periodic one at 0x200d5210 and the flush loop 0x2004e848 used at
  power-off). It rebuilds the record, and writes it when it differs from the last one written
  and its checksum has stayed the same for 20 calls.
- From v1 on (not in `trv14d`) the save also fills bytes 12-15 (0x20375454), and v13 adds
  per-slot ATT/P.AMP (0x202f5db4, 0x202f5e00).

**Persistence, measured** (`tools/trv_persist.sh`, file-backed EEPROM, a build host runs
1122-194127-cbd18e and 1122-194613-ddc5cc): TRV1 set to RF 2400000 / IF 432000 kHz in RAM on a
radio that had just done its first-boot reset, then (a) switched off after 5 s, (b) left on
and the emulator killed after 5 s, (c) killed after 300 ms; and (a) again on `trv14d`, the very
first 705 build. In every case the cold start that followed loaded the record and restored
TRV1 exactly. Between the change and the kill the record had already been written: the save
runs often enough that 20 calls take well under 300 ms of guest time.

Where it lands: in the emulated EEPROM image (four 64 KiB halves in device order 0x50-0x53)
the record is at **0x1F000**, not 0x3E000, so the firmware's EEPROM driver does not map its
logical addresses linearly onto the two GT24C1024s (Icom's settings blocks also land at about
half their logical address, with related data in the second chip). The driver's mapping was
not decoded. What matters for overlap: no stock write on a first boot touched the record's
bytes, and logically 0x3E000-0x3E06F is clear of every Icom block.

## Transverter mode over CI-V and on the screen (v14 E)

Measured with app_run.py's `civ` step on the emulated USB port, with TRV1 set by touch (RF
2400000, IF 432000 kHz) and made active. The runs were 1122-194414-da2451 and
1122-194915-f6c7a8.

- **`03` replies in RF terms, always 6 BCD bytes (IC-905 style), even at 1296 MHz, and with
  100 Hz resolution.** The 1 Hz/10 Hz byte is always 00. It was right at 1296, 10368, 24048
  and 122250 MHz (12 digits).
- **`05` is taken only in IF terms (5 bytes).** RF terms are refused with FA in both 5- and
  6-byte form.
- **The radio's unsolicited frequency broadcasts (to 00) stay in IF terms, 5 bytes.**
- **The main-screen RF readout leaves stale digit cells.**
  - A 100 Hz jump from 2400.040.90 to 2400.041.00 shows "2400.041.90". 10 Hz dial steps across
    the same boundary draw correctly.
  - After RAM changes of TRV1's RF, 10368 MHz showed "10268" and 24048 MHz "20048".
  - From RF−IF > 42 GHz (0x20369e00: (RF−IF) kHz × 10 > 420,000,000) the readout drops to
    9 digits at 100 Hz, so 122250 MHz shows "22250.040.7".
- **The TRV1 menu's RF and IF rows always show "10" and "144" in their value column.** The
  real values are in the row titles ("RF 2400.000 MHz"); on a fresh radio RAM holds 0.
- **The per-transverter TX delay uses Icom's own per-band TX-delay lookup.** Stock 0x20104274
  is hooked to 0x202f7280, which returns the active slot's index 0-13 instead of the band's.
  Its timing behaviour is therefore Icom's.

## Band tables (static)

E1.40's transmit-edge tables already include 4 m sections for some destinations:
- 70-70.5 MHz at 0x20301124;
- 70.15-70.25 MHz at 0x20301198;
- 68-74.8 MHz in four tables.

J1.40 has none. SQ6EMM's E v8/v14 instead widen 50-54 to 50-70.5 in two tables (0x20301104,
0x20301258). His J builds (from `trv14d_wb`) point one destination's TX table at his own
(0x202f5000): 1.6-30, 30-54, 68-74.8, 118-174, 400-470 MHz.

The RX tables are 0.03-200 and 400-470 MHz in every release; no build changes them.

## Emulator note: no transmit after USB enumeration

Once the USB CI-V port has enumerated (`-chardev socket,id=civ`), a PTT press leaves the TX
state machine (0x203809a0) in state 1, status 0x80. Dropping VBUS on `/machine/soc/usb[0]`
afterwards does not help. Without the chardev the same build keys at once (state 3, 0xBE).
Seen 22 Nov on stock E/J 1.40 and v14 (runs 1122-194701-d5f287, 1122-195138-e6ed70). The cause
was not looked for: a real radio on USB power alone also refuses to transmit, so the firmware
may be taking USB as its power source.

24 Nov follow-up: not reproduced on main 5cc5837 with stock E1.40, either with CI-V alone
or with `usb-cable` as well. The board's USB/charger inputs have since been made consistent,
and `tools/tx_check.py` covers TX/RX with and without CI-V plus the low-battery inhibit.
The exact historical failing launch/settings are still needed to attribute that stall;
see `bring-up.md`, "USB-connected transmit", for the permission path and transport limits.

## Tools added for this

- `tools/slot_switch_trace.sh FLASHDIR battery|dc|usb|dc+usb [PRESS_MS]`: the loader trace
  above (WATCH=ADDR:LEN adds a watchpoint; IC705_SUBCPU_STATUS seeds the sub CPU report).
- `tools/trv_persist.sh FLASHDIR [OFF_MS] [SETTLE_MS]`: TRV1 changed in RAM, switch-off or
  not, cold start on the same EEPROM file, and which EEPROM ranges changed.
- `tools/app_scripts/trv_civ.txt`: the Transverter menu by touch, then the dial, 05/03/00 in
  TRV mode, and RF values up to 122 GHz (app_run.py `civ` and `poke` steps).
- `tools/app_scripts/ft8long.txt` (app_demo.sh ft8long): FT8 decoding for hours of guest time.
- Machine properties `dc-power` and `eeprom` (ic705.c).
