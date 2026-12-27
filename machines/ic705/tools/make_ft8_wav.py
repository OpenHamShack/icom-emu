#!/usr/bin/env python3
"""Make a 15 s FT8 test recording for the IC-705 audio model (/machine/audio af=file:...).

Why: the FT8 decoder app on SQ6EMM's patched firmware needs real FT8 audio to show it
decodes (notes/apps.md). Nothing here encodes FT8: the tones come from WSJT-X's own
simulator, `ft8sim`, found on PATH (Debian package wsjtx, GPL; run as a program, not
linked or copied). This script only mixes its clean single-signal files, resamples them
to the model's 48 kHz, adds noise and writes one WAV. Output goes where -o says; generated
audio is private by the house rules and is never committed.

The file is exactly one FT8 period, 15.000 s (720000 samples at 48 kHz). The audio model
loops a file, so set at a period boundary (app_run.py's af-on-period) it stays aligned to
the radio's clock period after period. ft8sim puts a DT = 0 signal 0.5 s into its 15 s
file, which is where WSJT-X and the radio expect it.

    make_ft8_wav.py -o private/ic705/audio/ft8-test.wav \\
        --sig "CQ GM4BRI IO86:600:-5" --sig "GM4BRI SQ6EMM JO81:1200:-10" \\
        --sig "CQ DX K1ABC FN42:1800:-15" --check

Each --sig is MESSAGE:AUDIO_HZ:SNR_DB[:DT_S]. SNR is WSJT-X's: signal power over noise power
in 2500 Hz. --check decodes a 12 kHz copy with WSJT-X's `jt9 -8`, so a decode failure on
the radio can be told apart from a bad file.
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

FS_SIM = 12000          # ft8sim's rate
FS_OUT = 48000          # the audio model's (hw/audio.c FRAME_HZ)
PERIOD_S = 15


def read_wav(path: Path) -> np.ndarray:
    with wave.open(str(path)) as w:
        if w.getframerate() != FS_SIM or w.getsampwidth() != 2 or w.getnchannels() != 1:
            raise SystemExit(f"{path}: expected 12 kHz 16-bit mono from ft8sim")
        return np.frombuffer(w.readframes(w.getnframes()), dtype="<i2").astype(np.float64)


def write_wav(path: Path, x: np.ndarray, fs: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(fs)
        w.writeframes(np.clip(np.round(x * 32767), -32767, 32767).astype("<i2").tobytes())


def simulate(msg: str, hz: float, dt_s: float, work: Path) -> np.ndarray:
    """One clean signal, scaled to unit RMS while keyed: 15 s at 12 kHz, as ft8sim makes it.

    snr 99 is ft8sim's "no noise" switch, so the noise added below is the only noise and
    each signal's SNR can be set exactly.
    """
    d = Path(tempfile.mkdtemp(dir=work))
    r = subprocess.run(["ft8sim", msg, f"{hz:.1f}", f"{dt_s:.2f}", "0", "0", "1", "99"],
                       cwd=d, capture_output=True, text=True)
    files = sorted(d.glob("*.wav"))
    if r.returncode or not files:
        raise SystemExit(f"ft8sim failed for {msg!r}:\n{r.stdout}{r.stderr}")
    x = read_wav(files[0])
    on = np.abs(x) > 0.01 * np.abs(x).max()
    return x / np.sqrt(np.mean(x[on] ** 2))      # unit RMS while keyed


def resample_periodic(x: np.ndarray, factor: int) -> np.ndarray:
    """Band-limited upsampling by zero-padding the spectrum.

    Circular on purpose: the file is played as a loop, and an FFT resampler joins the end
    to the start without a click, where a polyphase filter would leave an edge.
    """
    n = len(x)
    spec = np.fft.rfft(x)
    out = np.zeros(n * factor // 2 + 1, dtype=complex)
    out[: len(spec)] = spec
    return np.fft.irfft(out, n * factor) * factor


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("-o", "--output", type=Path, required=True)
    ap.add_argument("--sig", action="append", required=True,
                    metavar="MSG:HZ:SNR[:DT]")
    ap.add_argument("--peak", type=float, default=0.3,
                    help="peak level of the mix, fraction of full scale (default 0.3)")
    ap.add_argument("--seed", type=int, default=705)
    ap.add_argument("--check", action="store_true", help="decode a 12 kHz copy with jt9 -8")
    a = ap.parse_args()
    if not shutil.which("ft8sim"):
        raise SystemExit("ft8sim not found on PATH (Debian/Ubuntu: apt install wsjtx)")

    rng = np.random.default_rng(a.seed)
    n = FS_SIM * PERIOD_S
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        mix = np.zeros(n)
        for spec in a.sig:
            f = spec.split(":")
            num = lambda v: v.replace(".", "", 1).lstrip("+-").isdigit()
            k = 3 if len(f) >= 4 and all(map(num, f[-3:])) else 2
            msg, vals = ":".join(f[:-k]), [float(v) for v in f[-k:]]
            hz, snr, dt_s = vals[0], vals[1], (vals[2] if k == 3 else 0.0)
            # Noise below is unit variance per sample at 12 kHz: its power in 2500 Hz is
            # 2500 / 6000 of it. A signal of RMS s has power s^2, so s^2 / (2500/6000)
            # = 10^(snr/10).
            s = np.sqrt(10 ** (snr / 10) * 2500 / (FS_SIM / 2))
            mix += s * simulate(msg, hz, dt_s, work)
            print(f"  {msg:28s} {hz:6.0f} Hz  {snr:+5.1f} dB  DT {dt_s:+.2f} s")
        mix += rng.standard_normal(n)
        out = resample_periodic(mix, FS_OUT // FS_SIM)
        scale = a.peak / np.abs(out).max()
        write_wav(a.output, out * scale, FS_OUT)
        print(f"wrote {a.output}: {len(out)} samples, {len(out) / FS_OUT:.3f} s at {FS_OUT} Hz, "
              f"peak {a.peak}")
        if a.check:
            if not shutil.which("jt9"):
                raise SystemExit("--check: jt9 not found on PATH")
            chk = work / "check.wav"
            write_wav(chk, mix * (a.peak / np.abs(mix).max()), FS_SIM)
            r = subprocess.run(["jt9", "-8", "-d", "3", str(chk)], cwd=work,
                               capture_output=True, text=True)
            lines = [l for l in r.stdout.splitlines() if l.strip() and "<DecodeFinished>" not in l]
            print("jt9 -8 on a 12 kHz copy:")
            for l in lines:
                print("  " + l)
    return 0


if __name__ == "__main__":
    sys.exit(main())
