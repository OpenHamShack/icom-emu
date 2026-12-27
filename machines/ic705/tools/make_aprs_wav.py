#!/usr/bin/env python3
"""Make a looping APRS (1200 Bd AFSK) test recording for the IC-705 audio model.

Why: SQ6EMM's firmware decodes APRS with its bundled APRS.APP (GPS TX Mode = APRS) and
puts heard stations in RX History (notes/apps.md). The packets are made by Dire Wolf's
`gen_packets`, found on PATH (Debian package direwolf, GPL; run as a program, nothing
copied). This script spaces them out with silence, so each is a separate burst as off the
air, at the model's 48 kHz, and can check the result with Dire Wolf's `atest`. Generated
audio is private; -o goes outside the repo.

    make_aprs_wav.py -o private/ic705/audio/aprs-test.wav --check \\
        "GM4BRI-9>APRS,WIDE1-1:!5557.00N/00311.40W>IC-705 emulator test" \\
        "MM0ABC>APRS:=5600.50N/00320.10W-Edinburgh"

Each packet starts --gap seconds after the previous one ends; the file ends with one more
gap, so when the model loops it the bursts stay evenly spaced.
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import tempfile
import wave
from pathlib import Path

import numpy as np

FS = 48000


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("packets", nargs="+", help="TNC2 monitor format, SRC>DST,PATH:INFO")
    ap.add_argument("-o", "--output", type=Path, required=True)
    ap.add_argument("--gap", type=float, default=3.0, help="silence between packets, s")
    ap.add_argument("--level", type=float, default=0.3, help="peak, fraction of full scale")
    ap.add_argument("--check", action="store_true", help="decode the result with atest")
    a = ap.parse_args()
    if not shutil.which("gen_packets"):
        raise SystemExit("gen_packets not found on PATH (Debian/Ubuntu: apt install direwolf)")

    gap = np.zeros(int(a.gap * FS))
    parts = [gap]
    with tempfile.TemporaryDirectory() as tmp:
        for i, pkt in enumerate(a.packets):
            src, out = Path(tmp) / f"{i}.txt", Path(tmp) / f"{i}.wav"
            src.write_text(pkt)          # a trailing newline would end up in the info field
            subprocess.run(["gen_packets", "-r", str(FS), "-o", str(out), str(src)],
                           check=True, capture_output=True)
            with wave.open(str(out)) as w:
                x = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2").astype(float)
            parts += [x / max(1.0, np.abs(x).max()), gap]
        y = np.concatenate(parts) * a.level
        a.output.parent.mkdir(parents=True, exist_ok=True)
        with wave.open(str(a.output), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(FS)
            w.writeframes(np.round(y * 32767).astype("<i2").tobytes())
        print(f"wrote {a.output}: {len(a.packets)} packets, {len(y) / FS:.1f} s at {FS} Hz")
        if a.check:
            r = subprocess.run(["atest", str(a.output)], capture_output=True, text=True)
            print("\n".join(l for l in r.stdout.splitlines()
                            if ">" in l or "decoded" in l.lower()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
