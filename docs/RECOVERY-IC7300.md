# Recovering an IC-7300 with a bad flash write, over JTAG

This is for when a firmware update was interrupted, or a flash write went wrong, and the radio
no longer starts. The radio's boot flash (IC391, an 8 MiB EN25Q64) holds:

| Flash range | What | If it is damaged |
|---|---|---|
| `0x000000`-`0x00FFFF` | base loader (`base.dat`), **one copy**; an update rewrites it only when it differs (never between 1.12 and 1.42, see machines/ic7300/notes/firmware-versions-diff.md §2) | nothing runs at all: dark screen |
| `0x010000`- | slot A: compressed firmware | dark screen if slot A is active |
| `0x400000`- | slot B | dark screen if slot B is active |
| `0x7F0000` | 16-byte slot marker (`SX3765 V1.00-003` = slot B, anything else = A) | wrong slot boots |

There is no automatic fallback between slots, and no SD-card route once the base loader is
gone (notes/base-loader.md, notes/firmware-update.md). What still works on a bricked radio is
the main CPU's JTAG port, J491. Through it, `tools/recovery/jtag_flash.py` loads a small
flasher into the CPU's RAM and reads or rewrites the flash. OpenOCD alone can halt the CPU and
read RAM, but it cannot program a flash behind the RZ/A1H's SPI controller. The flasher
supplies that missing piece.

**Risks, plainly.**
- You open the radio and connect to a 0.5 mm connector next to the CPU.
- A wrong wire on a 3.3 V JTAG line usually just doesn't work. A probe that drives 5 V, or
  that powers the radio through its VREF pin, can damage the CPU.
- Writing the wrong image to `0x0` leaves the radio no worse than bricked, because you can
  write again. But you must never power off between "erasing" and "verify ok" if you can
  avoid it.
- None of this touches the EEPROM (IC351), which holds the per-radio calibration. Back it up
  anyway if you can (see the end of this document).

## What to buy

1. **A 3.3 V JTAG probe that OpenOCD supports.** Either works:
   - **Olimex ARM-USB-TINY-H** (FT2232H based, about £45). OpenOCD has a ready config
     (`interface/ftdi/olimex-arm-usb-tiny-h.cfg`). It reads the target voltage from VREF and
     drives at that level, so a 3.3 V radio gets 3.3 V signals. It has nTRST and nSRST on a
     standard 20-pin 2.54 mm header that is easy to wire to a breakout. **First choice.**
   - **SEGGER J-Link EDU Mini** (about £60, non-commercial use). It is robust, level-sensing
     and well supported (`interface/jlink.cfg`). It has a 10-pin 1.27 mm header, so it needs
     a 1.27-to-2.54 mm adapter or fly leads.
   - A bare FT2232H board (CJMCU-2232HL and similar) also works and is cheapest. It has no
     level sensing, so check its I/O is 3.3 V (VCCIO jumpered to 3.3 V) before connecting.
     A config for it is below.
2. **A 10-way, 0.5 mm pitch FFC and a breakout for it.** J491 is a JST `10FLT-SM2-TB`
   (10 positions, 0.5 mm, ZIF). Use a short same-side-contact FFC (5-10 cm) and a
   "10P 0.5 mm FPC to 2.54 mm DIP" breakout board.
3. A multimeter, and some Dupont leads from the breakout to the probe.

## J491 pinout

From the IC-7300's own service manual (IC-7300 Service Manual S-15218XZ-C1): the MAIN-2
schematic, p. 64, the main-unit parts list, p. 23, and the main-unit top layout, p. 53. Checked
against the manual by the Icom Docs session, 23 Nov 2026. **Pin 1 is the end of J491 marked
with a triangle on the layout, the end towards the EEPROM, IC351** (p. 53).

| J491 pin | Net | Pull on the board | Probe |
|---|---|---|---|
| 1 | H3R3V (3.3 V) | supply | VREF / VTref (sense only, never power the radio from the probe) |
| 2 | RESET | none at the socket; held up by R371 (10k) at the reset generator IC371 | nSRST |
| 3 | TDO | 10k up (R491, a 4 x 10k array) | TDO |
| 4 | (no net) | 10k down (the fourth resistor of R491) | not connected |
| 5 | TCK | 10k down (R493) | TCK |
| 6 | TMS | 10k up (R491) | TMS |
| 7 | TDI | 10k up (R491) | TDI |
| 8 | TRST | 100k down (R492) | nTRST |
| 9 | NC | | not connected |
| 10 | GND | | GND |

RESET is the CPU's RES input. IC371 (an NJU7704 voltage detector) holds it low at power-up,
and the reset switch S371 shorts it to ground, so it is an open-drain net: the probe's nSRST
must only ever pull it low, never drive it high (see the bare FT2232H config below). JTAG is
enabled from power-on with no strap or unlock: BSCANP is held low by R311 (10k, p. 64) and the
firmware never touches the debug registers (notes/hardware-debug-access.md).

**Before connecting the probe**, with the FFC and breakout fitted, meter it. A reversed FFC or
a breakout that numbers from the other end is the usual mistake, and these checks catch it:
- Radio powered: breakout pin 1 to pin 10 reads about 3.3 V. If you read 3.3 V on pin 10
  instead, the cable has reversed the numbering, so swap your labels end for end.
- Radio unplugged, resistance to pin 10 (GND): pins 4 and 5 read about 10k, and pin 8 about
  100k. Pins 3, 6 and 7 read 10k to pin 1 instead (they are pulled up). Pin 2 reads about 10k
  to pin 1 through R371. The meter also sees whatever else hangs on each net, so expect values
  near these rather than exact. If they don't match, stop and find out why before going on.

## OpenOCD

Install OpenOCD 0.12 or later; `tcl/target/renesas_r7s72100.cfg` ships with it. Save this as
`ic7300-jtag.cfg` (shown for the Olimex probe):

```
source [find interface/ftdi/olimex-arm-usb-tiny-h.cfg]
transport select jtag
adapter speed 1000                  ;# kHz: start slow over the FFC, try 4000 once it works
reset_config trst_and_srst
source [find target/renesas_r7s72100.cfg]
```

For a bare FT2232H board, replace the first line with:

```
adapter driver ftdi
ftdi vid_pid 0x0403 0x6010
ftdi channel 0
# ADBUS0 TCK, ADBUS1 TDI, ADBUS2 TDO, ADBUS3 TMS, ADBUS4 nTRST, ADBUS5 nSRST
# nSRST is open drain: its data bit stays 0 and the pin is switched between input
# (released) and output-low (reset). RESET is pulled up at IC371 and shorted to ground by
# S371, so a push-pull high would fight both.
ftdi layout_init 0x0018 0x001b
ftdi layout_signal nTRST -data 0x0010
ftdi layout_signal nSRST -oe 0x0020
```

For a J-Link, use `source [find interface/jlink.cfg]`.

Power the radio on first, then run `openocd -f ic7300-jtag.cfg` and leave it running in its
own terminal. A good start looks like
`JTAG tap: r7s72100.cpu tap/device found: 0x4ba00477` and then
`r7s72100.ca9: hardware has 6 breakpoints`. If the IDCODE is all zeros or all ones, recheck
the wiring and the pin 1 orientation. OpenOCD now listens for GDB on port 3333, which is where
`jtag_flash.py` connects by default.

## The procedure

`jtag_flash.py` needs only Python 3, with no packages, and the repository checked out. Each
command resets and halts the CPU (`reset halt`), loads the flasher into RAM at `0x20020000`,
checks the flash answers with the EN25Q64's ID (`1C 70 17`), does its job, and leaves the CPU
halted.

```
cd icom-emu
python3 tools/recovery/jtag_flash.py id
```

### 1. Dump first, always

```
python3 tools/recovery/jtag_flash.py dump ic7300-$(date +%F)-a.bin
python3 tools/recovery/jtag_flash.py dump ic7300-$(date +%F)-b.bin
cmp ic7300-*-a.bin ic7300-*-b.bin && echo SAME
```

Each dump also writes a `.sha256` file alongside it. Keep both dumps and their hashes, and
copy one to a second disk. The dump is checked twice as it is made: the reads are compared
with the CPU's own view of the flash, and the file with a CRC computed on the chip. `write`
refuses to run unless `--backup` names one of these dumps and its hash still matches.

A dump of a bricked radio is still worth keeping. It holds the slot that was not being
written, and it shows what is broken.

### 2. Work out what to write

- **You have a dump from before the radio broke** (the best case): write that dump back.
- **The radio is already bricked and you have no earlier dump:** repair only the damaged
  part, taken from Icom's own update file for the same version, and keep the rest of this
  radio's dump. Build a flash image from the release with
  `python3 machines/ic7300/tools/build_flash.py 7300_142.dat stock.bin`, then splice:
  ```
  python3 - <<'EOF'
  d = bytearray(open('ic7300-YYYY-MM-DD-a.bin', 'rb').read())   # this radio's dump
  s = open('stock.bin', 'rb').read()
  d[0:0x10000] = s[0:0x10000]                                   # the base loader only
  open('repaired.bin', 'wb').write(d)
  EOF
  ```
  If the active slot is damaged too, it is safer to restore slot A from the release (range
  `0x10000`-`0x400000`) and set the marker to anything but `SX3765 V1.00-003`, so A boots.
  Writing a whole `stock.bin` also works, but it replaces the slot marker and both slots.
  That has not been tried on a radio.

`write` refuses an image whose first 64 KiB doesn't look like a base loader (an ARM vector
table and the two slot addresses). Don't override that with `--force-image` unless you know
exactly why.

### 3. Write, verify, power-cycle

```
python3 tools/recovery/jtag_flash.py write --dry-run repaired.bin --backup ic7300-YYYY-MM-DD-a.bin
python3 tools/recovery/jtag_flash.py write repaired.bin --backup ic7300-YYYY-MM-DD-a.bin
python3 tools/recovery/jtag_flash.py verify repaired.bin
```

`--dry-run` connects, compares and prints the plan (which 4 KiB sectors differ, and how they
would be erased) without changing anything. `write` rewrites only the sectors that differ,
verifies each block as it goes, and ends with a full verify. A typical bricked base loader is
two sectors and takes seconds. If anything fails part-way, **leave the power on** and run
`write` again: it picks up whatever still differs.

Then quit OpenOCD, unplug the probe, and power-cycle the radio.

## What was rehearsed, and what was not

`tools/recovery/rehearse.sh` runs the whole procedure on the emulator (`qemu-system-arm -M
icom-ic7300`, stock v1.42). It uses the same script and commands as above, pointed at QEMU's
gdbstub instead of OpenOCD.
- It boots to the main screen, matching regress_boot.sh's hash.
- It dumps the 8 MiB, identical to the booted image.
- It erases the base loader, and the LCD stays dark.
- It writes back and verifies, and the main screen returns, also after a power cycle.
- It repeats the brick and recovery with a corrupted slot A.

On the emulator, a dump runs at about 1.2 MiB/s and a write at about 330 KiB/s.

**Rehearsed (on the emulator):**
- the stub's command sequences;
- the host's whole flow and its safety checks;
- the recovery itself.

The stub's SPI sequences are copied from code that already runs on this radio: the pin set-up
from base.dat, and enter-SPI-mode, erase and program from the firmware's own updater. The
emulator also flags any transfer the real controller would ignore.

**Untested on a real radio:**
- **OpenOCD's reset halt on the RZ/A1H.** If it stops a few instructions in rather than at
  `0x18000000`, that is fine, because the flasher sets everything up itself.
- **The byte order of a 32-bit read from the SPI controller.** The firmware proves writes, not
  reads. `jtag_flash.py` compares stub reads against the XIP window before any write, and
  falls back to 8-bit transfers if needed. Watch for `read path: ... match` in the output.
- **The SPIBSC module clock bit (STBCR9 bit 3).** It comes from the manual, and agrees with
  the firmware's use of bits 5 and 6 for the I2C channels.
- **The RAM at 0x20020000 being writable straight out of reset.** The script checks this by
  reading the stub back after loading it.
- **J491 on a real IC-7300.** The pinout and pin 1's position come from the IC-7300 service
  manual (above), but no probe has been connected to one yet.
- **Speeds over real JTAG.** OpenOCD on a Cortex-A9 typically moves roughly 50-300 KiB/s over
  an FT2232H. Expect a full 8 MiB dump to take 30 seconds to 3 minutes, and a full write a few
  minutes, most of it the flash's own erase and program time. CRC comparisons run on the
  chip, so `verify` and the sector skipping cost seconds rather than another dump.

## Fallback: take the flash chip off

If JTAG cannot be made to work, read and write IC391 directly with a CH341A programmer and
flashrom. The file format is the same as `jtag_flash.py`'s dumps: byte 0 of the file is flash
address 0.

- **3.3 V only.** The common black CH341A board drives 5 V on the SPI lines unless modified.
  Use a 3.3 V-modified board or a 1.8/3.3 V adapter, and check with a meter.
- **Desolder the chip (hot air) and read it in a SOIC-8 socket.** That is reliable. An
  in-circuit clip with the radio unplugged usually fails or misreads, because the clip powers
  the whole 3.3 V rail and the CPU's pins load the bus. The chip's package and footprint have
  not been confirmed against a real board.
- Then:
  ```
  flashrom -p ch341a_spi -r ic391-a.bin
  flashrom -p ch341a_spi -r ic391-b.bin
  cmp ic391-a.bin ic391-b.bin
  flashrom -p ch341a_spi -w repaired.bin
  ```
  flashrom knows the part as Eon EN25Q64, and verifies after writing. Resolder the chip and
  check for bridges before powering up.

## The EEPROM (IC351): back it up too

IC351 is a GT24C128B, a 16 KiB I2C EEPROM on the CPU's RIIC2 bus (P1_4/P1_5). It holds this
radio's settings and per-radio calibration. Neither the flash recovery nor the base loader
ever touches it (notes/base-loader.md). It is not needed to unbrick the radio, but it cannot
be rebuilt from anything Icom ships, so a copy is cheap insurance. Options, best first:

1. **While the radio still works:** use the radio's own settings save to SD card
   (SET > SD Card > Save Setting). It is not known whether this file includes calibration;
   treat it as a settings backup only.
2. **An I2C read through JTAG:** a RIIC2 read command in the flasher stub, like the flash
   commands. **Not built yet.** It is the natural next step, because it works on a bricked
   radio without desoldering.
3. **Desolder and read it** with the CH341A in 24C mode (`ch341prog` or the CH341A's
   Windows tool; flashrom does not do I2C EEPROMs), at 3.3 V. Same cautions as the flash.

Do not write the EEPROM unless something is wrong with it.
