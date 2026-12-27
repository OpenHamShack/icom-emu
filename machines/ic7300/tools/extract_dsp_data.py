#!/usr/bin/env python3
"""Extract the IF-DSP's "DSP Data" image from an IC-7300 firmware file, for the emulator's
voice announcer.

The DSP speaks the SPEECH key's announcements from clips stored in its own flash (the DSP Data
component of the firmware update, 0xAFF08 bytes in v1.42): a 776-entry directory of (offset,
length) pairs, then IMA ADPCM. The emulator's fake DSP plays them when given this image (see
hw/dsp.c, "The voice announcer"). The clips are Icom's, so the image is made from your own
firmware file and stays out of the repository; the default output is under private/.

    extract_dsp_data.py [FIRMWARE.dat] [-o OUT]
        FIRMWARE.dat  default private/ic7300/7300_142.dat
        OUT           default private/ic7300/dsp_data_v142.bin

Then run the emulator with RZA1H_SPEECH_FILE=OUT, `-global ic7300-dsp.speech-file=OUT`,
or webpanel.py --speech-file OUT.
"""

from __future__ import annotations

import argparse
import struct
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / "tools"))
from icom_fw.dsp_chunks import extract  # noqa: E402

DIR_ENTRIES = 776


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("firmware", nargs="?", default=str(REPO / "private/ic7300/7300_142.dat"))
    ap.add_argument("-o", "--out", default=str(REPO / "private/ic7300/dsp_data_v142.bin"))
    args = ap.parse_args()

    components = extract(Path(args.firmware).read_bytes())
    # component 1 is the DSP Data (notes/dsp-protocol.md, "DSP flash map"); check its shape
    # rather than trust the order: the directory's first offset is the directory's own size
    data = components[1].decompressed
    if struct.unpack_from("<I", data, 0)[0] != 8 * DIR_ENTRIES:
        print(f"{args.firmware}: component 1 doesn't start with a {DIR_ENTRIES}-entry directory",
              file=sys.stderr)
        return 1
    clips = sum(1 for i in range(DIR_ENTRIES) if struct.unpack_from("<I", data, 8 * i + 4)[0])
    Path(args.out).write_bytes(data)
    print(f"wrote {args.out}: {len(data):#x} bytes, {clips} clips")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
