#!/usr/bin/env python3
"""rf_dsp.py's IF DSP against synthetic I/Q: does each control do to the audio what the
radio's does?

    rf_dsp_test.py [--wav DIR]

No emulator, no receiver, no network: every input is generated here (complex tones, noise,
impulses) and pushed through IfDsp.process() in 50 ms blocks, as the bridge does, at the
I/Q rates the real sources deliver (SDRconnect's 2 MHz, a KiwiSDR's 12 kHz, a 48 kHz
recording). Each check prints the number it measured:
  1. the IF filter: a tone 300 Hz outside the passband (either edge, and the other
     sideband's image) is >= 40 dB down on one inside it, SHARP and SOFT, SSB and CW;
  1b. RTTY: mark and space come out at 2125/2295 Hz on the firmware's LSB setting, and the
     twin peak filter lifts them;
  2. twin PBT: narrowing it (PBT1 and PBT2 apart) removes the energy at the edges and
     keeps the middle;
  3. the manual notch: a 1 kHz carrier drops >= 30 dB with it on, a 2 kHz one doesn't move;
     and the auto notch removes a steady carrier on its own;
  4. NR: on a tone in noise, the noise between falls and the tone stays;
  5. AGC: after a strong signal stops, the gain recovers in about the radio's time
     constant (FAST < MID < SLOW, each within a factor of the nominal), and a sudden strong
     signal doesn't overshoot;
  6. NB: impulses on a weak tone are blanked, the tone survives;
  7. the plumbing: output is the same however the input is cut into blocks (the
     resamplers and filters keep their state), latency under 100 ms, CPU for 2 MHz input;
  8. DspSettings.from_kv reads rf.c's "dsp" line.
--wav DIR writes the before/after audio of the notch, NR and NB checks there, to listen to.
Exits 0 when all pass. Takes about 20 s.
"""

from __future__ import annotations

import argparse
import sys
import time
import wave
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from rf_dsp import FS, DspSettings, IfDsp, latency  # noqa: E402

failures: list[str] = []
WAV: Path | None = None


def check(cond, what):
    print(("ok   " if cond else "FAIL ") + what, flush=True)
    if not cond:
        failures.append(what)


def tones(fs, dur, parts, noise=0.0, seed=1):
    """Complex I/Q: sum of (freq Hz, amplitude) tones plus complex white noise (rms)."""
    n = int(fs * dur)
    t = np.arange(n) / fs
    x = np.zeros(n, np.complex128)
    for f, a in parts:
        x += a * np.exp(2j * np.pi * f * t)
    if noise:
        rng = np.random.default_rng(seed)
        x += noise / np.sqrt(2) * (rng.standard_normal(n) + 1j * rng.standard_normal(n))
    return x.astype(np.complex64)


def run(x, fs, s: DspSettings, block_s=0.05, dsp=None, centre=0.0, dial=0.0):
    d = dsp or IfDsp()
    d.settings = s
    b = max(1, int(fs * block_s))
    out = [d.process(x[i:i + b], fs, centre, dial) for i in range(0, len(x), b)]
    return np.concatenate(out), d


def band_db(a, f, half=30.0, skip=0.5):
    """Power within +/-half Hz of f in the audio after `skip` s (filters settled), dB."""
    a = a[int(skip * FS):]
    w = np.hanning(len(a))
    sp = np.abs(np.fft.rfft(a * w)) ** 2
    fr = np.fft.rfftfreq(len(a), 1 / FS)
    sel = (fr >= f - half) & (fr <= f + half)
    return 10 * np.log10(sp[sel].sum() + 1e-30)


def save(name, a):
    if not WAV:
        return
    WAV.mkdir(parents=True, exist_ok=True)
    pk = max(1e-9, float(np.max(np.abs(a))))
    with wave.open(str(WAV / f"{name}.wav"), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(FS)
        w.writeframes((a / pk * 0.7 * 32767).astype("<i2").tobytes())


def ssb(**kw):
    """USB 2.4 kHz SHARP, AGC off: fixed gain, so dB in = dB out."""
    base = dict(mode="USB", lo=300, hi=2700, agc=0.0)
    base.update(kw)
    return DspSettings(**base)


def test_filter():
    print("-- IF filter")
    for shape in (True, False):
        name = "SHARP" if shape else "SOFT"
        for fs in (2_000_000, 12000):
            x = tones(fs, 1.5, [(1000, 1e-3), (3000, 1e-3), (-1000, 1e-3), (0, 0)], 1e-6)
            a, _ = run(x, fs, ssb(sharp=shape))
            ref = band_db(a, 1000)
            hi = ref - band_db(a, 3000)
            img = ref - band_db(a, 1000.0 + 0) if False else None
            check(hi >= 40, f"USB 300-2700 {name} at {fs // 1000} kHz I/Q: 3000 Hz (300 Hz "
                            f"above the edge) {hi:.1f} dB down")
            # the image: -1000 Hz in RF is LSB, heard at 1000 Hz too in a broken detector;
            # measure it alone
            xi = tones(fs, 1.5, [(-1000, 1e-3)], 1e-6)
            ai, _ = run(xi, fs, ssb(sharp=shape))
            img = ref - band_db(ai, 1000)
            check(img >= 40, f"USB {name} at {fs // 1000} kHz: the LSB image {img:.1f} dB down")
        xl = tones(48000, 1.5, [(400, 1e-3), (0, 0)], 1e-6)
        xp = tones(48000, 1.5, [(1000, 1e-3)], 1e-6)
        lo = band_db(run(xp, 48000, ssb(sharp=shape, lo=700, hi=2700))[0], 1000) - \
            band_db(run(xl, 48000, ssb(sharp=shape, lo=700, hi=2700))[0], 400)
        check(lo >= 40, f"USB 700-2700 {name}: 400 Hz (300 Hz below the edge) {lo:.1f} dB down")
    # CW 500 Hz at a 600 Hz pitch: the dial is the carrier; heard at the pitch
    s = DspSettings(mode="CW", side=1, lo=350, hi=850, pitch=600, agc=0.0)
    x = tones(48000, 1.5, [(0, 1e-3)], 1e-6)
    y = tones(48000, 1.5, [(550, 1e-3)], 1e-6)
    a, _ = run(x, 48000, s)
    b, _ = run(y, 48000, s)
    pk = np.fft.rfftfreq(len(a) // 2, 1 / FS)[np.argmax(np.abs(np.fft.rfft(a[len(a) // 2:])))]
    check(abs(pk - 600) < 5, f"CW: a carrier on the dial is heard at {pk:.0f} Hz (pitch 600)")
    rej = band_db(a, 600) - band_db(b, 1150)
    check(rej >= 40, f"CW 500 Hz SHARP: a signal 550 Hz off the dial (300 Hz outside) "
                     f"{rej:.1f} dB down")


def test_rtty():
    """RTTY as the firmware sets it up (decoded words: LSB side, FIL1 2.4k = 1000-3400 Hz):
    the dial is mark; mark must come out at 2125 Hz and space (170 Hz lower in RF) at 2295,
    the pair dsp.c's FSK detector listens for. The twin peak filter lifts both."""
    s = DspSettings(mode="RTTY", side=-1, lo=1000, hi=3400, agc=0.0)
    for rf, want in ((0, 2125), (-170, 2295)):
        a, _ = run(tones(48000, 1.0, [(rf, 1e-3)], 1e-6), 48000, s)
        pk = np.fft.rfftfreq(len(a) // 2, 1 / FS)[np.argmax(np.abs(np.fft.rfft(a[len(a) // 2:])))]
        check(abs(pk - want) < 3, f"RTTY: RF {rf:+d} Hz from the dial is heard at {pk:.0f} Hz "
                                  f"(want {want})")
    x = tones(48000, 2.0, [(0, 1e-4)], 1e-4, seed=11)
    off, _ = run(x, 48000, s)
    on, _ = run(x, 48000, DspSettings(mode="RTTY", side=-1, lo=1000, hi=3400, agc=0.0, tpf=True))
    lift = (band_db(on, 2125, 20) - band_db(on, 1500, 100)) - \
        (band_db(off, 2125, 20) - band_db(off, 1500, 100))
    check(lift >= 6, f"twin peak filter: mark stands {lift:.1f} dB further above the noise")


def test_pbt():
    print("-- twin PBT")
    x = tones(48000, 2.0, [], 1e-4)
    wide, _ = run(x, 48000, ssb())
    # PBT1 and PBT2 apart by 500 Hz each way: the passband narrows from both edges
    narrow, _ = run(x, 48000, ssb(lo=800, hi=2200))
    for f, want in ((500, "edge"), (1500, "middle"), (2500, "edge")):
        drop = band_db(wide, f, 150) - band_db(narrow, f, 150)
        if want == "edge":
            check(drop >= 30, f"PBT narrowed to 800-2200: noise at {f} Hz down {drop:.1f} dB")
        else:
            check(abs(drop) < 1.0, f"PBT narrowed: noise at {f} Hz changed {drop:+.2f} dB")
    shifted, _ = run(x, 48000, ssb(lo=600, hi=3000))
    up = band_db(shifted, 2850, 100) - band_db(wide, 2850, 100)
    down = band_db(wide, 450, 100) - band_db(shifted, 450, 100)
    check(up >= 20 and down >= 20, f"IF shift +300 Hz: 2850 Hz up {up:.1f} dB, "
                                   f"450 Hz down {down:.1f} dB")


def test_notch():
    print("-- notch")
    x = tones(48000, 3.0, [(1000, 1e-3), (2000, 1e-3)], 1e-6)
    off, _ = run(x, 48000, ssb())
    on, _ = run(x, 48000, ssb(notch=True, notch_hz=1000, notch_width=1))
    d1 = band_db(off, 1000) - band_db(on, 1000)
    d2 = band_db(off, 2000) - band_db(on, 2000)
    check(d1 >= 30, f"manual notch at 1000 Hz (MID): the 1 kHz carrier down {d1:.1f} dB")
    check(abs(d2) < 1, f"manual notch: the 2 kHz carrier changed {d2:+.2f} dB")
    save("notch-off", off)
    save("notch-on", on)
    # auto notch: a steady carrier in noise; it needs a moment to find it
    x = tones(48000, 4.0, [(1300, 3e-4)], 3e-5, seed=3)
    off, _ = run(x, 48000, ssb())
    on, _ = run(x, 48000, ssb(anf=True))
    d = band_db(off, 1300, skip=1.5) - band_db(on, 1300, skip=1.5)
    noise = band_db(off, 2200, 200, skip=1.5) - band_db(on, 2200, 200, skip=1.5)
    check(d >= 30, f"auto notch: a steady 1300 Hz carrier down {d:.1f} dB")
    check(abs(noise) < 1.5, f"auto notch: the noise elsewhere changed {noise:+.2f} dB")
    save("anf-off", off)
    save("anf-on", on)


def test_nr():
    print("-- NR")
    # a CW-like keyed tone at 1 kHz in strong noise, AGC off so levels compare directly
    fs, dur = 48000, 4.0
    t = np.arange(int(fs * dur)) / fs
    key = (np.floor(t * 4) % 2 == 0).astype(np.float32)
    x = tones(fs, dur, [], 2e-4, seed=5) + (1e-3 * key * np.exp(2j * np.pi * 1000 * t)).astype(np.complex64)
    off, _ = run(x, fs, ssb())
    for lvl in (0.3, 1.0):
        on, _ = run(x, fs, ssb(nr=True, nr_level=lvl))
        nd = band_db(off, 2200, 400, skip=2) - band_db(on, 2200, 400, skip=2)
        td = band_db(off, 1000, 20, skip=2) - band_db(on, 1000, 20, skip=2)
        check(nd >= 6, f"NR level {round(lvl * 15)}: noise (1.8-2.6 kHz) down {nd:.1f} dB")
        check(td < 3, f"NR level {round(lvl * 15)}: the tone down only {td:.1f} dB")
        if lvl == 1.0:
            save("nr-off", off)
            save("nr-on", on)


def env_db(a, seg=480):
    n = len(a) // seg
    return 20 * np.log10(np.abs(a[:n * seg]).reshape(n, seg).max(axis=1) + 1e-12)


def test_agc():
    print("-- AGC")
    fs = 48000
    rec = {}
    for name, tc in (("FAST", 0.3), ("MID", 2.0), ("SLOW", 6.0)):
        dur = 1.0 + 3 * tc + 1.0
        t = np.arange(int(fs * dur)) / fs
        amp = np.where(t < 1.0, 1e-2, 1e-4)        # 40 dB step down at 1 s
        x = (amp * np.exp(2j * np.pi * 1000 * t)).astype(np.complex64)
        a, _ = run(x, fs, ssb(agc=tc))
        e = env_db(a)                               # 10 ms steps
        final = np.median(e[-50:])
        # the drop as heard: the first 10 ms step after 1 s that is 20 dB below the
        # strong signal's level (the chain's own delay is not the AGC's)
        strong = np.median(e[50:95])
        drop = 100 + int(np.argmax(e[100:] < strong - 20))
        idx = int(np.argmax(e[drop:] > final - 6))
        rec[name] = (idx * 0.01, tc)
    for name, (r, tc) in rec.items():
        check(0.6 * tc <= r <= 1.5 * tc, f"AGC {name} ({tc} s): back within 6 dB of the "
                                         f"settled level {r:.2f} s after a 40 dB drop")
    check(rec["FAST"][0] < rec["MID"][0] < rec["SLOW"][0], "AGC: FAST < MID < SLOW")
    # attack: a 40 dB step up must not blast through
    t = np.arange(int(fs * 2.0)) / fs
    amp = np.where(t < 1.0, 1e-4, 1e-2)
    x = (amp * np.exp(2j * np.pi * 1000 * t)).astype(np.complex64)
    a, d = run(x, fs, ssb(agc=2.0))
    e = env_db(a)
    over = e[100:].max() - np.median(e[-20:])
    check(over < 3, f"AGC attack: a 40 dB step up overshoots by {over:.1f} dB")
    off, _ = run(x, fs, ssb(agc=0.0))
    eo = env_db(off)
    check(np.median(eo[-20:]) - np.median(eo[50:90]) > 35,
          f"AGC OFF: the 40 dB step comes through as "
          f"{np.median(eo[-20:]) - np.median(eo[50:90]):.1f} dB")


def test_nb():
    print("-- NB")
    fs = 192000
    dur = 3.0
    n = int(fs * dur)
    x = tones(fs, dur, [(1000, 1e-4)], 1e-6, seed=7)
    # impulses 60 dB above the tone, 100 a second, each a few microseconds wide
    rng = np.random.default_rng(9)
    for p in range(0, n, fs // 100):
        k = p + int(rng.integers(0, fs // 200))
        x[k:k + 3] += 0.1 * np.exp(1j * rng.uniform(0, 6.28))
    off, _ = run(x, fs, ssb(agc=0.0))
    on, _ = run(x, fs, ssb(agc=0.0, nb=True, nb_level=0.5, nb_depth=8, nb_width=30))
    imp = band_db(off, 2200, 400) - band_db(on, 2200, 400)
    tone = band_db(off, 1000, 10) - band_db(on, 1000, 10)
    check(imp >= 20, f"NB: the impulses' energy (1.8-2.6 kHz) down {imp:.1f} dB")
    check(tone < 3, f"NB: the tone down only {tone:.1f} dB")
    save("nb-off", off)
    save("nb-on", on)
    clean = tones(fs, 1.5, [(1000, 1e-4)], 1e-6, seed=7)
    a0, _ = run(clean, fs, ssb(agc=0.0))
    a1, _ = run(clean, fs, ssb(agc=0.0, nb=True, nb_level=0.5, nb_depth=8, nb_width=30))
    d = band_db(a0, 1000) - band_db(a1, 1000)
    check(abs(d) < 0.5, f"NB on a clean signal: changes it {d:+.2f} dB")


def test_plumbing():
    print("-- plumbing")
    fs = 2_000_000
    x = tones(fs, 1.0, [(1000, 1e-3), (-7000, 1e-3), (15000, 1e-3)], 1e-5)
    s = ssb(nr=True)
    a, _ = run(x, fs, s, block_s=0.05)
    b, _ = run(x, fs, s, block_s=0.0137)
    n = min(len(a), len(b))
    err = float(np.max(np.abs(a[:n] - b[:n]))) / float(np.max(np.abs(a)))
    check(err < 1e-3 and abs(len(a) - len(b)) < 2 * 1024,
          f"block size doesn't matter: 50 ms vs 13.7 ms blocks differ by {err:.1e} of peak")
    # the carrier follows the dial: a signal 1 kHz above a dial 20 kHz off the I/Q centre
    y = tones(fs, 1.0, [(21000, 1e-3)], 1e-6)
    c, _ = run(y, fs, ssb(), centre=7_000_000, dial=7_020_000)
    pk = np.fft.rfftfreq(len(c) // 2, 1 / FS)[np.argmax(np.abs(np.fft.rfft(c[len(c) // 2:])))]
    check(abs(pk - 1000) < 5, f"tuning: dial 20 kHz off the I/Q centre, signal heard at {pk:.0f} Hz")
    # latency: a tone switched on at 0.5 s; when does it reach half its level?
    t = np.arange(int(48000 * 1.0)) / 48000
    z = (np.where(t >= 0.5, 1e-3, 0) * np.exp(2j * np.pi * 1000 * t)).astype(np.complex64)
    out, d = run(z, 48000, ssb(agc=0.0))
    e = np.abs(out)
    on = np.argmax(e > 0.5 * e[-4800:].max()) / FS - 0.5
    lat = latency(d)
    check(on < 0.1, f"latency: the tone appears {on * 1000:.0f} ms after it starts "
                    f"(filter {lat.filter_ms:.0f}, NR/ANF frame {lat.stft_ms:.0f}, "
                    f"AGC {lat.agc_ms:.0f} ms; plus the source's block)")
    cw = IfDsp()
    cw.settings = DspSettings(mode="CW", lo=575, hi=625, pitch=600)
    check(latency(cw).total_ms < 100, f"latency with the narrowest CW filter (50 Hz): "
                                      f"{latency(cw).total_ms:.0f} ms")
    # CPU: SDRconnect's 2 MHz I/Q, every stage on
    x = tones(fs, 2.0, [(1000, 1e-3)], 1e-5)
    t0 = time.process_time()
    run(x, fs, ssb(nr=True, anf=True, notch=True, nb=True, agc=2.0))
    cpu = (time.process_time() - t0) / 2.0
    check(cpu < 0.5, f"CPU: {cpu * 100:.0f}% of one core for 2 MHz I/Q, all stages on")


def test_settings_line():
    print("-- the dsp line")
    kv = dict(p.split("=", 1) for p in "mode=CW side=-1 lo=350 hi=850 sharp=0 agc=0.5 rfg=0.8 nb=1 "
              "nbl=0.3 nbd=5 nbw=40 nr=1 nrl=0.6 anf=0 mn=1 mnf=750 mnw=2 pitch=600 tpf=0"
              .split())
    s = DspSettings.from_kv(kv)
    check((s.mode, s.lo, s.hi, s.sharp, s.agc, s.rf_gain, s.nb, s.nb_depth, s.notch,
           s.notch_hz, s.notch_width) == ("CW", 350, 850, False, 0.5, 0.8, True, 5, True, 750, 2),
          f"from_kv: {s}")
    check(s.carrier(14_000_000) == 14_000_000 + 600,
          "CW on the LSB side (the radio's default): the BFO sits a pitch above the dial")
    s.side = 1
    check(s.carrier(14_000_000) == 14_000_000 - 600, "CW on USB: a pitch below")
    s2 = DspSettings.from_kv({"mode": "RTTY", "lo": "bad"}, s)
    check(s2.lo == 350 and s2.mode == "RTTY", "from_kv keeps the old value for a bad field")


def main():
    global WAV
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--wav", type=Path, help="write before/after audio here")
    args = ap.parse_args()
    WAV = args.wav
    t0 = time.monotonic()
    for t in (test_filter, test_rtty, test_pbt, test_notch, test_nr, test_agc, test_nb, test_plumbing,
              test_settings_line):
        t()
    print(f"{len(failures)} failure(s), {time.monotonic() - t0:.0f} s")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
