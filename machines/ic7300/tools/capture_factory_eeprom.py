#!/usr/bin/env python3
"""Capture the IC-7300 firmware's own factory-default EEPROM image (SET > Others > Reset > All).

Built 2026-09-24. Boots a copy of the current riic2_eeprom.img as a *persistent* EEPROM
(-drive + -M eeprom-drive, ic7300.c), waits for the main screen, then writes
request value 3 into the system-mode request byte 0x20390310 -- exactly what the All Reset
confirm dialog does -- so system_mode_request_dispatch runs factory_reset_apply_defaults(0)
(reset_type 0 = All), the writeback flush and the format signature in its own task context.
When the request byte reads 0 again the reset is done; the backing file then holds the
firmware-written defaults. Needs riic.c's dummy-read and NACK/repeated-start fixes
(2026-09-24): before them only the first EEPROM write of the reset ever completed.

2026-12-27: the request values were swapped here until now. All Reset is request 3
(reset_type 0) and Partial Reset is request 5 (reset_type 1): read in 0x2003dcc0, which
skips MY CALL (item 0x71) and items 0x8f-0xf6 only when reset_type != 0, and confirmed by
running both resets from the touch screen over planted values (Partial keeps MY CALL, the
user band edges, memories and the keyer text; All clears them; notes/diode-matrix.md).
So the 2026-09-24 capture, labelled All Reset, was really a Partial Reset, and that is why
MY CALL stayed 0x00. The 2026-11-22 fix ran a "Partial Reset" (request 3) after it, which
was in fact the All Reset this tool always meant to run; the image it produced therefore
ends in a real All Reset. One All Reset is all the capture needs: rerun on 2026-12-27 from the
same starting image, the old order (5 then 3) and All Reset alone gave byte-identical files.

The image committed on 2026-11-22 was captured the day before the diode matrix was modelled,
so the firmware saw region code 0 (every diode absent) and wrote Japan's user band edges and
region-0 item defaults (0x22 = 3, 0x32 = 1, 0x79 = 0x6c). Today's default board is EUR.
2026-12-27, approved by Brian: eeprom_factory_defaults.bin was replaced by a recapture with this
tool on the default EUR board. It differs from the old image in 153 bytes and nowhere else: the
EUR user band edges (EE 0x1798: 1.81-1.999999, 3.5-3.8, 7.0-7.3 (D402's clamp), ... 50-52,
70-70.5 MHz), EE 0x1a42 (Band Edge Beep, 3 -> 1), 0x1a54 (1 -> 0) and 0x1a9c (0x6c -> 0), the
diode scan at 0x3e44-0x3e46, "Normal" at 0x3e, and the TX adjust block. That block (0x3ec0,
0xb4 bytes) is never written by the reset; it is whatever the starting riic2_eeprom.img held,
i.e. the builder's tx_adjust() at capture time (the new image's block equals it byte for byte). The old image held a stale copy from before 2026-11-23
(RF POWER bytes as POCV, IREFV zero); build_riic_eeprom_image.py writes the whole block over the
base anyway, so the derived images were unaffected either way. Capture on the board you want the
defaults of: on region 0 the Japan defaults come back.

Usage: capture_factory_eeprom.py [OUT]   (default tools/eeprom_factory_defaults.bin)
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from gdbrsp import GdbRsp  # noqa: E402
from qemu_launch import QEMU, FLASH, HERE, gdb_args  # noqa: E402

SYSTEM_MODE_REQUEST = 0x20390310
REQ_ALL_RESET = 3      # reset_type 0; the confirm dialog's FUN_2002b818(3)
REQ_PARTIAL_RESET = 5  # reset_type 1; not used by the capture, kept so it is not re-derived


def run_reset(g: GdbRsp, request: int, name: str) -> None:
    """Request a reset and wait until system_mode_request_dispatch has finished it."""
    g.write_memory(SYSTEM_MODE_REQUEST, bytes([request]))
    g.cont()
    for _ in range(24):
        time.sleep(5)
        g.interrupt()
        g.wait_stop(5)
        done = g.read_memory(SYSTEM_MODE_REQUEST, 1) == b"\x00"
        if done:
            return
        g.cont()
    sys.exit(f"{name} did not complete")


def main():
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).parent / "eeprom_factory_defaults.bin"
    tmp = Path(tempfile.mkdtemp(prefix="eecap"))
    img = tmp / "ee.img"
    shutil.copy(HERE / "riic2_eeprom.img", img)
    proc = subprocess.Popen(
        [str(QEMU), "-M", "icom-ic7300", "-nographic", "-kernel", str(FLASH), "-serial", "none",
         "-monitor", "none", "-drive", f"if=none,id=ee,format=raw,file={img}",
         "-M", "eeprom-drive=ee", "-icount", "shift=1,sleep=off",
         *gdb_args()], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL)
    try:
        time.sleep(15)  # main screen is up after ~8 s at sleep=off
        g = GdbRsp()
        g.status()
        run_reset(g, REQ_ALL_RESET, "All Reset")
        g.cont()
        time.sleep(10)  # let the writeback finish
    finally:
        proc.terminate()
        proc.wait(timeout=10)
    data = img.read_bytes()
    out.write_bytes(data)
    print(f"wrote {out}: {sum(1 for b in data if b)} nonzero bytes, "
          f"CI-V address {data[0x1a79]:#04x}, signature {data[0x3e80:0x3e90]!r}, "
          f"MY CALL {data[0x1a20 + 0x70:0x1a20 + 0x7a]!r}")


if __name__ == "__main__":
    main()
