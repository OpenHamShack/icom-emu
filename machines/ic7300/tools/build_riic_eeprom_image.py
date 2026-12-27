#!/usr/bin/env python3
"""Build a real, ROM-sourced virtual RIIC2 EEPROM image -- the one that
lets a natural boot clear body.bin's entire cold-boot-vs-power-state
branch decision (see machines/ic7300/README.md's "The 0x2002b540 mystery
resolved..." section for the full derivation). Without this image (or an
equivalent), a fresh boot's virtual EEPROM answers every read with 0x00,
FUN_2002b29c takes the power-state/watchdog branch instead, and none of
this project's feature tasks (including sdcard_file_rpc_dispatch_task)
ever get created -- the single biggest lever on how far this emulator's
boot progresses.

Every byte here is either a literal ROM-embedded reference string pulled
directly out of body.bin via Ghidra (not guessed, not a real captured
EEPROM dump -- see below) or a value confirmed by testing.

Real, confirmed offsets (all EEPROM-parameter-ID-relative, i.e. literal
byte offsets into this flat image, matching FUN_2001e510's own
`(param_id, dest, length)` getter convention -- see
notes/eeprom-catalogue.md):

  0x3e00  (1 byte)   read by FUN_2002b274; its top bit feeds directly
                     into FUN_2002b29c's own bVar8 -- not otherwise
                     identified, 0xff (bit 7 set) is what this project
                     tested with, not confirmed to be the *real* stored
                     value on real hardware.
  0x3e80  (16 bytes) compared by FUN_20029224 against the real ROM
                     reference "SX3765 V4.81-000" (DAT_2002a08c ->
                     0x2018d796) -- the *current native* EEPROM format
                     signature, distinct from FUN_20024738's own
                     4-entry legacy-compat table (V3.41/V4.41/V4.61/
                     V4.71, see notes/eeprom-catalogue.md).
  0x3fc0  (16 bytes) compared by FUN_200291d8 against the real ROM
                     reference "SX3765 V0.30-000" (DAT_2002a088 ->
                     0x2018d786).

**Offsets are nominal (2026-09-24).** Until then the image stored everything
at +1: riic.c served real EEPROM data on the RIIC's post-address dummy read
(FUN_2001dbcc discards it), so reads came back one address late and the image
compensated. The firmware's own writes land at nominal offsets, though, so
nothing it saved ever read back correctly. riic.c now models the dummy read
(it returns the address byte, no EEPROM data consumed) and the image uses the
firmware's real offsets.
"""

from __future__ import annotations

import sys
from pathlib import Path

DEFAULT_SIZE = 0x4000  # comfortably covers every offset below


def tx_adjust() -> bytes:
    """The 0xb4-byte TX adjustment block the firmware loads from EEPROM 0x3ec0 into 0x203dee04.

    Every radio leaves the factory with its own; the captured factory-defaults image has it
    all zero, and then every TX meter (Po, SWR, ALC, Id) reads 0 whatever the PA's sense lines
    say, because the firmware maps the ADC through these curves. Layout, as far as v1.42's
    meter code reads it (2026-11-22; band group g = 0 HF, 1 50 MHz, 2 70 MHz, 0x20062ad4):
      +0x00        3 x u16  S-meter readings for S0, S9 and S9+60 dB
      +0x06 + 10g  5 x u16  FORL readings at the Po calibration points; the meter maps them to
                            0, 336, 3367, 9738 and 14471 of 16383 (the last scaled by 19/20
                            first). The adjustment routine (0x20007c20) stores a FORL reading
                            here.
      +0x24 + 5g   5 x u8   POCV, the DAC code that sets the power (sr595.c), for RF POWER
                            0, 3, 26, 128 and 255 of 255: the firmware interpolates RF POWER
                            through these to get POCV (0x20020450, x points at 0x2018c59a).
      +0xa3 + b    u8       the tuner's IREFV reference, per tuner band b = 0..11 (0x2002c82c;
                            the service manual's "Tune IREFV HF 50M" adjustment, p. 21), so
                            +0xa3..+0xae.
      +0xaf..+0xb3          read by nothing in v1.42 but the block copies (see
                            notes/eeprom-catalogue.md, 2026-12-27): spare.
      +0x38 + 4g   2 x u16  ALCL readings for an empty and a full ALC meter
      +0x4a + 8g   4 x u16  SWR: FORL a with REFL b into a matched load, FORL c with REFL d
                            into a 2:1 load; the firmware turns REFL into 1023*|Gamma|
    The numbers are made up to match the emulator's PA model (dsp.c, "The transmitter"):
    FORL proportional to the detector voltage, 800 at 100 W; ALC 100..600; power as the
    square of POCV, so POCV = 255 sqrt(P / Pmax) at each point; and the tuner's IREFV at
    128, the code tuner.c's impedance comparator flips at for 50 ohms. Nothing else in the
    block is known; it stays zero.
    """
    import struct

    blk = bytearray(0xB4)
    # +0x00 3 x u16: S-meter calibration (set by the RF agent, 2026-11-22): the DSP's
    # signal-level readings (C1 bits 25..16, raw = 8 * (dBm + 140)) for S0 = -127 dBm,
    # S9 = -73 dBm and S9+60 = -13 dBm. With them zero the bar sat at S9 whatever came in.
    struct.pack_into("<3H", blk, 0x00, 104, 536, 1016)
    # The meter's five points as watts on a 100 W radio. CI-V 15 11 reports the 16383 scale
    # as y * 241 / 16383 (checked against Vd and Po), and the manual's references are
    # 143 = 50 % and 213 = 100 %: the points (4.9, 49.5, 143.2, 212.9) are exactly 50 % and
    # 100 % at the top, and about 1.7 and 17.3 W below, interpolating linearly from 0.
    po_watts = [0, 1.7, 17.3, 50, 100]
    forl = [round(800 * (w / 100) ** 0.5) for w in po_watts]
    forl[-1] = round(forl[-1] * 20 / 19)
    for g in range(3):
        struct.pack_into("<5H", blk, 0x06 + 10 * g, *forl)
        # Until 2026-11-23 these were the RF POWER bytes of po_watts (0, 4, 44, 128, 255),
        # read as if they were meter points; with them the firmware asked for 8 W at 5 %.
        blk[0x24 + 5 * g:0x29 + 5 * g] = bytes(round(255 * (x / 255) ** 0.5)
                                               for x in (0, 3, 26, 128, 255))
        struct.pack_into("<2H", blk, 0x38 + 4 * g, 100, 600)
        # 2:1 is |Gamma| = 1/3: REFL 266 at FORL 800 (the firmware's k = 85c/d = 255)
        struct.pack_into("<4H", blk, 0x4A + 8 * g, 800, 0, 800, 266)
    # every tuner band (the band table's byte 0x14 runs 0..11 on HF and 50 MHz, 0x2019b9e8).
    # This also fills the five spare bytes +0xaf..+0xb3. Nothing reads them, and stopping
    # would change every derived image for no gain, so the fill stays as it was.
    blk[0xA3:0xB4] = bytes([128]) * (0xB4 - 0xA3)
    return bytes(blk)


# (nominal EEPROM parameter-ID offset, bytes to write) -- the +1 dummy-
# read shift is applied automatically, see module docstring.
ENTRIES: list[tuple[int, bytes]] = [
    (0x3e00, bytes([0xFF])),
    (0x3e80, b"SX3765 V4.81-000"),
    (0x3fc0, b"SX3765 V0.30-000"),
    # SET > DISPLAY > "Opening Message" (factory-reset item 0x70, record 0x20192acc: live
    # value 0x203de53b = NVRAM region 2 base 0x203de4cc + 0x6f -> EEPROM 0x1a20+0x6f; type
    # byte 1, default +0x08 = 1 = "ON"). With the blank image's 0 ("OFF"),
    # system_mode_request_dispatch skips the boot splash (FUN_2002a2a4) entirely -- and that
    # splash is the only thing a real radio draws at power-on without user input.
    (0x1a8f, bytes([0x01])),
    # SET > Function > "Band Edge Beep" (live 0x203de4ee = region 2 + 0x22; found 2026-11-22
    # by setting it over CI-V 1A 05 00 24 against an eeprom-drive and diffing the file). The
    # captured factory image has 3, "ON (User) & TX Limit", with the 30-entry user band-edge
    # table (0x203de24c) all zero, so every frequency counts as outside the user's bands and
    # the firmware inhibits every PTT (the TX box shows dotted; 0x2001344c). On the radio an
    # All Reset fills that table ("Initially, all band edges are entered", manual 3-7); the
    # capture didn't. 1 is "ON (Default)", the manual's default (12-2): beep at the ham band
    # edges, TX limited only by the radio's own band plan.
    # 2026-12-27: why, as far as it is now known. The 2026-09-24 capture was really a Partial
    # Reset (capture_factory_eeprom.py had the request values swapped), which keeps the user
    # band edges, so the table stayed zero. The 2026-11-22 image ends in a real All Reset and
    # does fill it, but with Japan's band plan, and has 3 here, because it was captured before
    # the diode matrix was modelled (2026-11-23): every diode read absent, region code 0, and
    # item 0x22's region-0 default is 3 (notes/diode-matrix.md). A recapture on today's
    # default (EUR) board gives 1 here and the EUR band edges.
    # 2026-12-27, approved by Brian: the factory image was recaptured on the EUR board, so it
    # now has 1 here and this entry no longer changes anything. It is kept, like the other
    # entries the factory image already agrees with, because the value is what lets the radio
    # transmit at all: a future capture on a region-0 board (diodes=0, or a JAP board) would
    # bring back 3 with Japan's edges, and with it the PTT inhibit outside them, silently.
    (0x1a42, bytes([0x01])),
    # The TX adjustment block (factory calibration), see tx_adjust().
    (0x3ec0, tx_adjust()),
    # (VFO state at 0x2000.. and its slot index 0x3e40 used to be hand-written here; the
    # factory base image now carries the firmware's own values, which also fill a slot
    # field the hand-written copy zeroed.)
]

DUMMY_READ_SHIFT = 0  # see module docstring (was 1 before riic.c modelled the dummy read)


FACTORY_BASE = Path(__file__).resolve().parent / "eeprom_factory_defaults.bin"


def build(output_path: Path, size: int = DEFAULT_SIZE, pwrk_hold: bool = False) -> None:
    # 2026-09-24: start from the firmware's own factory defaults (captured by
    # tools/capture_factory_eeprom.py; recaptured 2026-12-27 on the default EUR board with
    # one real All Reset, see its docstring), so every setting -- CI-V address
    # 0x94, etc. -- has its real default instead of 0. ENTRIES then only pin what the boot
    # path needs (they already agree with the factory image; kept for documentation).
    data = bytearray(FACTORY_BASE.read_bytes()[:size]) if FACTORY_BASE.exists() else bytearray(size)
    data += bytes(size - len(data))
    entries = list(ENTRIES)
    if pwrk_hold:
        # riic2_eeprom_pwrk_test.img: bit 7 of 0x3e00 clear takes the PWRK-hold power-on
        # branch (FUN_2002b29c), see README.md
        entries.append((0x3e00, bytes([0x7F])))
    for nominal_offset, content in entries:
        real_offset = nominal_offset + DUMMY_READ_SHIFT
        end = real_offset + len(content)
        if end > size:
            raise ValueError(
                f"entry at {nominal_offset:#x} (len {len(content)}) needs "
                f"size >= {end:#x}, got {size:#x}"
            )
        data[real_offset:end] = content
    output_path.write_bytes(bytes(data))
    print(f"wrote {output_path} ({size:#x} bytes)")
    for nominal_offset, content in entries:
        print(f"  {nominal_offset + DUMMY_READ_SHIFT:#06x}: {content!r}")


def main(argv: list[str]) -> int:
    pwrk = "--pwrk-hold" in argv
    argv = [a for a in argv if a != "--pwrk-hold"]
    output_path = Path(argv[0]) if argv else (
        Path(__file__).resolve().parent.parent /
        ("riic2_eeprom_pwrk_test.img" if pwrk else "riic2_eeprom.img")
    )
    build(output_path, pwrk_hold=pwrk)
    print(f"\nUsage: pass this as RIIC2's backing image, e.g.\n"
         f"  qemu-src/build/qemu-system-arm -M icom-ic7300 ... \\\n"
         f"    -M eeprom-image={output_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
