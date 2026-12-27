#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Record known receive audio through stock 705E140's QSO recorder and inspect its SD WAVs.

Uses QMP on stdio (no sockets), a fresh private FAT32 card, MENU > RECORD and
Recorder Set. No PTT or guest-memory writes. Both the AF tone and a generated
48 kHz/16-bit WAV are checked by default. Requires numpy, Pillow,
dosfstools and mtools; use emu/.venv/bin/python3. Firmware, card, screenshots,
extracted recordings and analysis.json stay in --out (default private/ic705/runs).
"""
from __future__ import annotations

import argparse
import json
import math
import os
import shlex
import subprocess
import time
import wave
from pathlib import Path

import numpy as np
from PIL import Image

import build_sdcard
import probe_boot
from standby_check import Qmp  # bounded stdio transport, also works without Unix sockets


def analyse(path: Path, hz: float, level: float, seconds: float) -> dict:
    """Check format, duration, spectral frequency and RMS level; report phase jumps."""
    with wave.open(str(path), "rb") as wav:
        rate, bits, channels = wav.getframerate(), wav.getsampwidth() * 8, wav.getnchannels()
        if (rate, bits, channels, wav.getcomptype()) != (8000, 16, 1, "NONE"):
            raise ValueError(f"{path.name}: expected PCM mono 8000 Hz/16 bit, "
                             f"got {rate} Hz/{bits} bit/{channels} channels/{wav.getcomptype()}")
        frames = wav.getnframes()
        pcm = np.frombuffer(wav.readframes(frames), dtype="<i2").astype(float) / 32768
    if len(pcm) != frames or abs(frames / rate - seconds) > 1:
        raise ValueError(f"{path.name}: short/truncated recording: {frames / rate:.3f} s, "
                         f"expected about {seconds:.3f} s")
    # Skip start/stop transients, but check every full half-second in the interior.
    # Independent windows catch intermittent silence without hiding it in a whole-file RMS.
    interior = pcm[rate // 2:-rate // 2]
    size = rate // 2
    windows = []
    for start in range(0, len(interior) - size + 1, size):
        data = interior[start:start + size]
        centred = data - data.mean()
        power = np.abs(np.fft.rfft(centred * np.hanning(size))) ** 2
        freqs = np.fft.rfftfreq(size, 1 / rate)
        total = float(power.sum())
        if total == 0:
            raise ValueError(f"{path.name}: silence at {start / rate + 0.5:g} s")
        frequency = float(freqs @ power / total)
        amplitude = float(np.std(data) * math.sqrt(2))
        gain_db = 20 * math.log10(max(amplitude, 1e-12) / level)
        band_power = float(power[np.abs(freqs - hz) <= 20].sum() / total)
        # A sine obeys x[n+2] = 2*cos(w)*x[n+1] - x[n]. Count local
        # discontinuities separately: a long coherent fit confuses a phase jump
        # with lost level, even when the RMS and frequency remain correct.
        recurrence = data[2:] - 2 * math.cos(2 * math.pi * hz / rate) * data[1:-1] + data[:-2]
        discontinuities = int(np.count_nonzero(np.abs(recurrence) > level * 0.01))
        values = dict(start_s=(start + rate // 2) / rate, frequency_hz=frequency,
                      sine_equivalent_peak_fs=amplitude, gain_error_db=gain_db,
                      dc_fs=float(data.mean()), tone_band_power=band_power,
                      discontinuity_samples=discontinuities)
        windows.append(values)
        if (abs(frequency - hz) > max(2, hz * 0.005) or abs(gain_db) > 0.5 or
                band_power < 0.85 or abs(data.mean()) > 0.005 or
                discontinuities / size > 0.005):
            raise ValueError(f"{path.name}: audio differs from {hz:g} Hz, {level:g} FS: {values}")
    if len(windows) < 4:
        raise ValueError(f"{path.name}: need at least two seconds of steady audio")
    return dict(file=path.name, rate_hz=rate, bits=bits, channels=channels, frames=frames,
                duration_s=frames / rate, source_hz=hz, source_peak_fs=level,
                frequency_hz=float(np.mean([w["frequency_hz"] for w in windows])),
                sine_equivalent_peak_fs=float(np.mean([w["sine_equivalent_peak_fs"] for w in windows])),
                discontinuity_samples=sum(w["discontinuity_samples"] for w in windows),
                windows=windows)


def source_wav(path: Path, hz: float, level: float) -> None:
    # One second, with an integer number of cycles, makes the loop continuous.
    t = np.arange(48000) / 48000
    pcm = np.rint(level * 32767 * np.sin(2 * np.pi * hz * t)).astype("<i2")
    with wave.open(str(path), "wb") as wav:
        wav.setparams((1, 2, 48000, len(pcm), "NONE", "not compressed"))
        wav.writeframes(pcm.tobytes())


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", type=Path, help="new private run directory (must not exist)")
    ap.add_argument("--source", choices=("tone", "wav", "both"), default="both")
    ap.add_argument("--hz", type=int, default=1000, help="integer tone frequency, 100..3000 Hz")
    ap.add_argument("--level", type=float, default=0.25, help="source peak, 0.05..0.8 full scale")
    ap.add_argument("--duration", type=float, default=5, help="guest seconds per recording, >=4")
    ap.add_argument("--secs", type=int, default=900, help="total wall-clock cap for QEMU")
    ap.add_argument("--analyse", type=Path, help="only analyse an already extracted WAV")
    a = ap.parse_args()
    if not 100 <= a.hz <= 3000 or not 0.05 <= a.level <= 0.8 or not 4 <= a.duration <= 60:
        ap.error("want 100..3000 Hz, level 0.05..0.8 and duration 4..60 s")
    if a.analyse:
        print(json.dumps(analyse(a.analyse, a.hz, a.level, a.duration), indent=2))
        return 0
    root = (a.out or probe_boot.PRIVATE / "runs" /
            time.strftime("voice-%Y%m%d-%H%M%S")).resolve()
    root.mkdir(parents=True, exist_ok=False)
    print(f"run dir: {root}", flush=True)
    card = root / "card.img"
    build_sdcard.build(card, 4096, False, None, None, [])
    source = root / "source.wav"
    source_wav(source, a.hz, a.level)
    qemu = next(p for p in probe_boot.QEMU_CANDIDATES if p.exists())
    flash = probe_boot.PRIVATE / "flash.bin"
    cmd = [str(qemu), "-M", "icom-ic705", "-display", "none", "-kernel", str(flash),
           "-serial", "none", "-monitor", "none", "-qmp", "stdio",
           "-drive", f"if=sd,format=raw,file={card}", *probe_boot.board_args(flash=flash)]
    (root / "cmd").write_text(shlex.join(cmd) + "\n")
    cases = ["tone", "wav"] if a.source == "both" else [a.source]
    with (root / "qemu.log").open("w") as log:
        # Ignore an inherited IC705_AF: the check selects each source explicitly.
        env = dict(os.environ, IC705_AF="off")
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=log, env=env)
        q = None
        try:
            q = Qmp(proc, a.secs)

            def wait(ms):
                q.until(q.get("vclock-ms") + ms)

            def prop(path, name, value):
                q.cmd("qom-set", path=path, property=name, value=value)

            def tap(x, y):
                prop("/machine/touch", "x", x)
                prop("/machine/touch", "y", y)
                prop("/machine/touch", "pressed", True)
                wait(180)
                prop("/machine/touch", "pressed", False)
                wait(350)

            def key(off, bit):
                prop("/machine/subcpu", "status", f"{off:02x}:{1 << bit:02x}")
                wait(180)
                prop("/machine/subcpu", "status", f"{off:02x}:00")
                wait(350)

            def shot(name):
                ppm = root / f"{name}.ppm"
                q.cmd("screendump", filename=str(ppm))
                with Image.open(ppm) as im:
                    im.save(ppm.with_suffix(".png"))
                ppm.unlink()

            q.until(15000)
            # Menu coordinates below are for stock E1.40 with blank EEPROMs.
            key(0x33, 3)                 # MENU
            shot("menu")
            tap(335, 180)                # RECORD
            tap(180, 180)                # Recorder Set
            tap(180, 115)                # RX REC Condition
            tap(180, 55)                 # Always
            tap(180, 180)                # File Split
            tap(180, 55)                 # OFF
            tap(180, 235)                # PTT Auto REC
            tap(180, 55)                 # OFF
            shot("recorder-settings")
            tap(450, 245)                # back to QSO RECORDER

            def byte(addr):
                return int(q.hmp(f"xp /1bx {addr:#x}").rsplit(":", 1)[1].strip(), 16)

            # Read-only E1.40 recorder flags documented by the red-dot task.
            if byte(0x203eb0f2) != 0 or byte(0x20380610) != 0:
                raise RuntimeError("PTT Auto REC was not disabled, or recorder already active")
            for kind in cases:
                spec = f"tone:{a.hz}:{a.level}" if kind == "tone" else f"file:{source}"
                prop("/machine/audio", "af", spec)
                wait(500)
                tap(180, 55)             # <<REC Start>>
                if byte(0x20380610) != 1 or byte(0x20380638) != 1:
                    raise RuntimeError("MENU > RECORD did not start recording")
                shot(f"{kind}-recording")
                wait(round(a.duration * 1000))
                tap(180, 55)             # <<REC Stop>>
                wait(1500)              # close the WAV, update the FAT and flush
                if byte(0x20380610) != 0 or byte(0x20380638) != 0:
                    raise RuntimeError("MENU > RECORD did not stop recording")
                shot(f"{kind}-stopped")
                print(f"recorded {kind}: {spec}", flush=True)
            q.cmd("quit")
            proc.wait(timeout=10)
        except Exception:
            if q and proc.poll() is None and time.monotonic() < q.deadline:
                shot("failure")
            raise
        finally:
            if proc.poll() is None:
                proc.terminate()
            proc.wait(timeout=10)
    # Only inspect the card after QEMU has exited and released the block backend.
    env = dict(os.environ, MTOOLS_SKIP_CHECK="1")
    image = f"{card}@@{build_sdcard.PART_START * build_sdcard.SECTOR}"
    listing = subprocess.check_output([build_sdcard.tool("mdir"), "-i", image, "-/", "-b",
                                       "::IC-705/Voice"], text=True, env=env)
    (root / "voice-files.txt").write_text(listing)
    files = sorted(line.strip() for line in listing.splitlines()
                   if line.lower().endswith(".wav"))
    if len(files) != len(cases):
        raise RuntimeError(f"expected one WAV per source, got {files}")
    results = []
    for kind, name in zip(cases, files):
        dest = root / f"{kind}.wav"
        subprocess.run([build_sdcard.tool("mcopy"), "-i", image, name, str(dest)],
                       check=True, env=env, capture_output=True)
        result = analyse(dest, a.hz, a.level, a.duration)
        result.update(source=kind, card_file=name)
        results.append(result)
        print(f"PASS {kind}: {name}, PCM mono {result['rate_hz']} Hz/{result['bits']} bit, "
              f"{result['duration_s']:.3f} s, {result['frequency_hz']:.3f} Hz, "
              f"{result['sine_equivalent_peak_fs']:.6f} FS", flush=True)
    (root / "analysis.json").write_text(json.dumps(results, indent=2) + "\n")
    print(f"PASS: voice recorder ({len(results)} sources); evidence in {root}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
