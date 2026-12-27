"""The IC-7300's IF DSP, in numpy: I/Q from a real receiver in, the radio's audio out.

On the real radio a TI C6745 does everything between the 36 kHz IF and the audio: the IF
filter (FIL1/2/3, SHARP/SOFT), twin PBT, demodulation, AGC, NB, NR, the notches and the
twin peak filter. The emulator used to take audio already demodulated by a KiwiSDR or
SDRconnect, so those controls only changed the screen. With I/Q from the receiver, this
module does the DSP's job with the settings the firmware sends it over SCIF5 (fake_dsp.c
decodes them; rf.c sends them to rf_bridge.py as a "dsp ..." line, see DspSettings.from_kv).

    dsp = IfDsp()
    dsp.settings = DspSettings(mode="USB", lo=300, hi=2700, ...)
    audio, level_dbfs = dsp.process(iq_complex64, fs, centre_hz, dial_hz)

The chain, in the order the radio applies it:

    I/Q at fs, centred on centre_hz
      -> mix to the carrier (the BFO: the dial, or the dial +/- the CW pitch or RTTY mark)
      -> resample to 48 kHz complex (stateful polyphase, any rational ratio)
      -> NB: impulses blanked on the wide IF, before the narrow filter, as the radio does
      -> IF filter: complex FIR at the passband the radio shows (PBT already applied to the
         edges), SHARP or SOFT; the S-meter level is measured here
      -> AGC on the filtered IF envelope (FAST/MID/SLOW/OFF time constants, RF gain caps it)
      -> demodulate (product detector / envelope / FM discriminator)
      -> manual notch (an IIR notch at the radio's notch frequency and width)
      -> NR and auto notch (one STFT: spectral subtraction against a minimum-statistics noise
         estimate, and suppression of bins that hold a steady tone)
      -> twin peak filter (RTTY)
    -> 48 kHz mono float audio, which the bridge sends to rf.c as before, so the radio's own
       AF gain, squelch and speaker path behave as they did.

Why numpy and not C in QEMU: the I/Q is in the bridge process already (it computes the
scope from it), the DSP needs FFTs and filter design that scipy has, and a bug here can't
take the emulator down. The C side only decodes the opcodes.

What is approximate (the real DSP's algorithms aren't known, only its controls):
NB detection and blanking, NR's algorithm and how its level maps to strength, the auto
notch, the twin peak filter's peak width, SOFT's exact shape, and AGC's attack and hang.
The filter edges, PBT, notch frequency and AGC time constants follow the radio's numbers.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field, replace
from fractions import Fraction

import numpy as np
from scipy import signal as sg

FS = 48000          # the IF and audio rate: the real DSP runs its audio at 48 kHz too

# CI-V mode name -> (side, how the carrier sits relative to the dial). side is +1 when the
# audio frequency rises with RF (USB-like) and -1 when it falls (LSB-like).
SIDE = {"USB": 1, "LSB": -1, "CW": 1, "CW-R": -1, "RTTY": -1, "RTTY-R": 1, "AM": 1, "FM": 1}


@dataclass
class DspSettings:
    """What the firmware has told the DSP, in the units the radio shows.

    lo/hi: the IF passband as audio frequencies (Hz, as heard: positive in every mode), with
    PBT and IF shift already applied. For AM and FM they are -w/2..+w/2 around the carrier.
    agc: decay time constant in seconds, 0 = AGC off. rf_gain: 0..1 (the RF/SQL pot).
    nb_level/nr_level: 0..1. nb_depth: 1..10. nb_width: 1..100 (the radio's units).
    notch_hz: the manual notch's audio frequency; notch_width 0 WIDE, 1 MID, 2 NAR.
    """
    mode: str = "USB"
    side: int = 0          # +1 USB-like, -1 LSB-like (the DSP's own flag); 0 = by mode
    lo: float = 300.0
    hi: float = 2700.0
    sharp: bool = True
    agc: float = 2.0
    rf_gain: float = 1.0
    nb: bool = False
    nb_level: float = 0.5
    nb_depth: int = 8
    nb_width: int = 50
    nr: bool = False
    nr_level: float = 0.5
    anf: bool = False
    notch: bool = False
    notch_hz: float = 1000.0
    notch_width: int = 1
    pitch: float = 600.0
    tpf: bool = False
    mark: float = 2125.0
    shift: float = 170.0

    @staticmethod
    def from_kv(kv: dict, base: "DspSettings | None" = None) -> "DspSettings":
        """From rf.c's "dsp key=value ..." line (fake_dsp.c's fake_dsp_describe)."""
        s = replace(base) if base else DspSettings()
        conv = {"mode": str, "side": int, "lo": float, "hi": float, "sharp": _flag, "agc": float,
                "rfg": float, "nb": _flag, "nbl": float, "nbd": int, "nbw": int, "nr": _flag,
                "nrl": float, "anf": _flag, "mn": _flag, "mnf": float, "mnw": int,
                "pitch": float, "tpf": _flag, "mark": float, "shift": float}
        names = {"rfg": "rf_gain", "nbl": "nb_level", "nbd": "nb_depth", "nbw": "nb_width",
                 "nrl": "nr_level", "mn": "notch", "mnf": "notch_hz", "mnw": "notch_width"}
        for k, f in conv.items():
            if k in kv:
                try:
                    setattr(s, names.get(k, k), f(kv[k]))
                except ValueError:
                    pass
        return s

    def sideband(self) -> int:
        """+1 when audio pitch rises with RF. The firmware says which (0x20 bit 22): the
        IC-7300 receives CW on LSB unless "CW Normal Side" is USB, and RTTY on LSB."""
        return self.side or SIDE.get(self.mode, 1)

    def carrier(self, dial: float) -> float:
        """The BFO: where a product detector's zero beat sits in RF for this mode. The dial
        is the CW carrier, heard at the pitch, and the RTTY mark, heard at the mark tone."""
        off = {"CW": self.pitch, "CW-R": self.pitch, "RTTY": self.mark,
               "RTTY-R": self.mark}.get(self.mode, 0.0)
        return dial - self.sideband() * off


def _flag(v: str) -> bool:
    return v not in ("0", "off", "false", "")


# --- resampling --------------------------------------------------------------------------

class Resampler:
    """A stateful rational resampler (up/down polyphase FIR), for blocks of any size.

    scipy's resample_poly and upfirdn work on whole signals; run per block they restart
    the filter every time, and the edge transients every 50 ms are audible (and garbled
    RTTY in FileSource before it learnt to avoid them). This keeps the input history the
    filter still needs and emits exactly the outputs whose inputs have all arrived."""

    def __init__(self, up: int, down: int, cutoff: float | None = None, taps_per_phase: int = 24):
        self.up, self.down = up, down
        n = taps_per_phase * max(up, down) | 1
        # cutoff as a fraction of the lower Nyquist; 0.42 keeps a 48 kHz IF clean to +/-20 kHz
        fc = (cutoff or 0.42) / max(up, down)
        self.h = (sg.firwin(n, fc * 2, window=("kaiser", 9.0)) * up).astype(np.float32)
        self.q = down // math.gcd(up, down)   # history must start on a multiple of this
        self.buf = np.zeros(0, np.complex64)
        self.a = 0          # absolute input index of buf[0]
        self.k = 0          # absolute index of the next output
        self.hist = (n + up - 1) // up + self.q

    def process(self, x: np.ndarray) -> np.ndarray:
        if self.up == 1 and self.down == 1:
            return x
        self.buf = np.concatenate((self.buf, x))
        up, down = self.up, self.down
        first = self.k - self.a * up // down
        last = (len(self.buf) - 1) * up // down
        if last < first:
            return np.zeros(0, np.complex64)
        y = sg.upfirdn(self.h, self.buf, up, down)[first:last + 1]
        self.k += len(y)
        # keep enough history for the filter, starting on a multiple of q so the next
        # call's output grid lines up with this one's
        keep_from = max(self.a, self.k * down // up - self.hist)
        keep_from -= keep_from % self.q
        self.buf = self.buf[keep_from - self.a:]
        self.a = keep_from
        return y.astype(np.complex64)


def resampler_chain(fs_in: float, fs_out: int = FS) -> list[Resampler]:
    """Resamplers from fs_in to fs_out: an integer decimation first when the input is much
    faster (SDRconnect's 2 MHz: /25 to 80 kHz, then 3/5), so no stage needs thousands of
    taps."""
    fs_in = int(round(fs_in))
    stages = []
    if fs_in > 4 * fs_out:
        for d in range(fs_in // 60000, 1, -1):
            if fs_in % d == 0 and Fraction(fs_out, fs_in // d).denominator <= 16:
                # passband +/-20 kHz survives; everything that would fold into it is gone
                stages.append(Resampler(1, d, cutoff=min(0.9, 2 * 22000 / (fs_in / d)) * 1.0,
                                        taps_per_phase=12))
                fs_in //= d
                break
    r = Fraction(fs_out, fs_in)
    if r != 1:
        stages.append(Resampler(r.numerator, r.denominator))
    return stages


# --- the chain --------------------------------------------------------------------------

class IfDsp:
    AGC_SEG = 48            # AGC gain update every 1 ms
    AGC_REF = 0.25          # output envelope the AGC aims for (full scale 1.0)
    AGC_MAX_DB = 100.0      # most gain the AGC (and RF gain at max) may apply
    STFT_N = 1024           # NR/ANF frame: 21 ms, 47 Hz bins
    STFT_HOP = 256

    def __init__(self):
        self.settings = DspSettings()
        self._fs_in = None
        self._chain: list[Resampler] = []
        self._phase = 0.0
        self._design_key = None
        self._h = None
        self._tail = np.zeros(0, np.complex64)
        # NB
        self._nb_ref = 0.0
        self._nb_hold = 0
        # AGC
        self._gain = 1.0
        self._agc_delay = np.zeros(self.AGC_SEG, np.complex64)
        self._glast = None
        # demodulators
        self._fm_prev = 1 + 0j
        self._am_dc = 0.0
        self._fm_zi = None
        # notch
        self._notch_key = None
        self._notch_ba = None
        self._notch_zi = None
        self._tpf_key = None
        self._tpf_ba = None
        self._tpf_zi = None
        # STFT (NR + auto notch)
        n = self.STFT_N
        self._win = np.hanning(n + 1)[:n].astype(np.float32)
        # Hann analysis and synthesis at 75% overlap sum to a constant 1.5
        self._wola = 1.0 / 1.5
        self._in = np.zeros(n - self.STFT_HOP, np.float32)
        self._ola = np.zeros(n, np.float32)
        self._pending = np.zeros(0, np.float32)
        self._psmooth = None
        self._mins: list[np.ndarray] = []
        self._cur_min = None
        self._frames = 0
        self._noise = None
        self._gprev = None
        self._tone_mean = None
        self._tone_var = None
        self.level_dbfs = -150.0

    # -- set-up --------------------------------------------------------------------------
    def _front_end(self, fs: float) -> None:
        if fs != self._fs_in:
            self._fs_in = fs
            self._chain = resampler_chain(fs)

    def _filter(self, s: DspSettings) -> np.ndarray:
        """The IF filter as a complex FIR at 48 kHz, cached per (passband, shape)."""
        side = s.sideband()
        if s.mode in ("AM", "FM"):
            a, b = -abs(s.hi - s.lo) / 2, abs(s.hi - s.lo) / 2
        else:
            a, b = sorted((side * s.lo, side * s.hi))
        key = (round(a), round(b), s.sharp)
        if key != self._design_key:
            bw = max(b - a, 50.0)
            # SHARP: a transition about 6% of the width (60..200 Hz), 70 dB stopband;
            # SOFT: rounded shoulders, a quarter of the width (150..600 Hz) at 50 dB. The
            # edges are the -6 dB points, which is how Icom quotes a filter width. Delay is
            # half the length: 2.2 / transition s, so 36 ms for the sharpest CW filter.
            if s.sharp:
                tw, atten = min(max(0.06 * bw, 60.0), 200.0), 70.0
            else:
                tw, atten = min(max(0.25 * bw, 150.0), 600.0), 50.0
            n, beta = sg.kaiserord(atten, tw / (FS / 2))
            n |= 1
            proto = sg.firwin(n, bw / 2, window=("kaiser", beta), fs=FS)
            mid = (a + b) / 2
            self._h = (proto * np.exp(2j * np.pi * mid * (np.arange(n) - n // 2) / FS)
                       ).astype(np.complex64)
            self._design_key = key
            if len(self._tail) != n - 1:
                self._tail = np.zeros(n - 1, np.complex64)
        return self._h

    # -- stages --------------------------------------------------------------------------
    def _mix(self, x: np.ndarray, fs: float, offset_hz: float) -> np.ndarray:
        """Shift the carrier to 0 Hz, phase-continuous across blocks and retunes."""
        w = -2 * np.pi * offset_hz / fs
        ph = self._phase + w * np.arange(len(x))
        self._phase = float((self._phase + w * len(x)) % (2 * np.pi))
        return x * np.exp(1j * ph).astype(np.complex64)

    def _nb(self, x: np.ndarray, s: DspSettings) -> np.ndarray:
        """Impulse blanking on the wide (48 kHz) IF, before the narrow filter rings.

        A sample is an impulse when its magnitude exceeds the slowly-tracked average by a
        factor set by LEVEL (0 -> 20x, 100% -> 2x); WIDTH (1..100) holds the blanking for
        0.02..1 ms after it, and DEPTH (1..10) is how far it is attenuated (6 dB a step).
        The average follows a 20 ms time constant and ignores blanked samples, so the
        impulses themselves don't raise it."""
        mag = np.abs(x)
        if self._nb_ref <= 0:
            self._nb_ref = float(np.median(mag)) + 1e-9
        thresh_k = 20.0 * (0.1 ** s.nb_level)
        hold = max(1, int(FS * (0.02e-3 + 0.98e-3 * (s.nb_width - 1) / 99)))
        # running average from the block's median (robust against the impulses), smoothed
        a = math.exp(-len(x) / (0.02 * FS))
        self._nb_ref = a * self._nb_ref + (1 - a) * (float(np.median(mag)) * 1.2 + 1e-9)
        hit = mag > thresh_k * self._nb_ref
        if not hit.any() and self._nb_hold == 0:
            return x
        mask = np.convolve(hit.astype(np.float32), np.ones(hold, np.float32))[:len(x)] > 0
        if self._nb_hold:
            mask[:self._nb_hold] = True
        # carry a blank that runs past the block's end into the next block
        idx = np.flatnonzero(hit)
        self._nb_hold = max(0, int(idx[-1]) + hold - len(x)) if len(idx) else max(
            0, self._nb_hold - len(x))
        g = np.float32(10 ** (-6 * max(1, min(10, s.nb_depth)) / 20))
        y = x.copy()
        y[mask] *= g
        return y

    def _channel(self, x: np.ndarray, s: DspSettings) -> np.ndarray:
        h = self._filter(s)
        buf = np.concatenate((self._tail, x))
        y = sg.fftconvolve(buf, h, mode="valid").astype(np.complex64)
        self._tail = buf[len(buf) - (len(h) - 1):]
        return y

    def _agc(self, y: np.ndarray, s: DspSettings) -> np.ndarray:
        """Gain from the filtered IF's envelope, per 1 ms segment, with 1 ms look-ahead.

        Attack is immediate (the segment's peak can't exceed AGC_REF); recovery follows the
        radio's time constant, as the DSP's decay. RF gain lowers the most gain the AGC may
        apply (pot at max: AGC_MAX_DB), as turning RF gain down does on the radio. AGC OFF
        holds the gain at that maximum, so strong signals clip there as on the radio."""
        seg = self.AGC_SEG
        buf = np.concatenate((self._agc_delay, y))
        nseg = (len(buf) - seg) // seg     # one segment always stays back: the look-ahead
        out_n = nseg * seg
        gmax = 10 ** (self.AGC_MAX_DB * (0.25 + 0.75 * s.rf_gain) / 20)
        self._agc_delay = buf[out_n:]
        if s.agc <= 0:
            # AGC OFF: a fixed gain 40 dB below the most the AGC would give
            self._gain = self._glast = gmax * 0.01
            return buf[:out_n] * np.float32(self._gain)
        if not nseg:
            return np.zeros(0, np.complex64)
        # each output segment's envelope, including the next segment's (the look-ahead)
        pk = np.abs(buf[:(nseg + 1) * seg]).reshape(nseg + 1, seg).max(axis=1)
        env = np.maximum(pk[:-1], pk[1:])
        # Recovery is exponential in dB, at half the radio's time constant, so the time
        # to come back from a large drop (40 dB, to within 6 dB) is about the time constant
        # itself: that is how the manual describes FAST/MID/SLOW, as how quickly the gain
        # returns after a strong signal goes.
        decay = math.exp(-seg / FS / (s.agc / 2))
        lg = math.log(max(self._gain, 1e-12))
        gains = np.empty(nseg, np.float32)
        for i, p in enumerate(env.tolist()):
            lt = math.log(min(gmax, self.AGC_REF / max(p, 1e-12)))
            lg = lt if lt < lg else lt + (lg - lt) * decay
            gains[i] = math.exp(lg)
        self._gain = math.exp(lg)
        # per sample: ramp from the previous segment's gain to this one's, except that a
        # falling gain (attack) applies from the segment's start
        g0 = gains[0] if self._glast is None else self._glast
        prev = np.concatenate(([g0], gains[:-1])).astype(np.float32)
        ramp = np.linspace(0, 1, seg, endpoint=False, dtype=np.float32)
        gs = prev[:, None] + (gains - prev)[:, None] * ramp
        att = gains < prev
        gs[att] = gains[att][:, None]
        self._glast = float(gains[-1])
        return buf[:out_n] * gs.reshape(-1)

    def _demod(self, y: np.ndarray, s: DspSettings) -> np.ndarray:
        if s.mode == "AM":
            env = np.abs(y)
            # remove the carrier's DC with a 1-pole high-pass (20 Hz)
            a = math.exp(-2 * np.pi * 20 / FS)
            out, zf = sg.lfilter([1, -1], [1, -a], env,
                                 zi=[self._am_dc] if isinstance(self._am_dc, float) else self._am_dc)
            self._am_dc = zf
            return out.astype(np.float32)
        if s.mode == "FM":
            prev = np.concatenate(([self._fm_prev], y[:-1]))
            self._fm_prev = y[-1] if len(y) else self._fm_prev
            d = np.angle(y * np.conj(prev)) * (FS / (2 * np.pi * 5000)) * 0.5
            # de-emphasis and audio low-pass: 2nd-order 3 kHz
            b, a = sg.butter(2, 3000, fs=FS)
            if self._fm_zi is None:
                self._fm_zi = np.zeros(2)
            out, self._fm_zi = sg.lfilter(b, a, d, zi=self._fm_zi)
            return out.astype(np.float32)
        return y.real.astype(np.float32)

    def _manual_notch(self, a: np.ndarray, s: DspSettings) -> np.ndarray:
        """An IIR notch at the radio's notch frequency. WIDE/MID/NAR as -3 dB widths of
        240/120/60 Hz (the radio's are not documented); the depth at the centre is
        unlimited, more than the radio's ~70 dB."""
        if not s.notch or s.mode == "FM":
            self._notch_key = None
            return a
        key = (round(s.notch_hz), s.notch_width)
        if key != self._notch_key:
            bw = (240.0, 120.0, 60.0)[max(0, min(2, s.notch_width))]
            f0 = min(max(s.notch_hz, 20.0), FS / 2 - 100)
            b, aa = sg.iirnotch(f0, f0 / bw, fs=FS)
            zi = sg.lfilter_zi(b, aa) * 0
            self._notch_ba, self._notch_zi, self._notch_key = (b, aa), zi, key
        b, aa = self._notch_ba
        out, self._notch_zi = sg.lfilter(b, aa, a, zi=self._notch_zi)
        return out.astype(np.float32)

    def _tpf(self, a: np.ndarray, s: DspSettings) -> np.ndarray:
        """Twin peak filter (RTTY): mark and space lifted by about 10 dB, 60 Hz wide."""
        if not s.tpf or s.mode not in ("RTTY", "RTTY-R"):
            self._tpf_key = None
            return a
        key = (s.mark, s.shift)
        if key != self._tpf_key:
            # two resonators in parallel (in cascade each would cancel the other's peak)
            self._tpf_ba = [sg.iirpeak(f, f / 60, fs=FS) for f in (s.mark, s.mark + s.shift)]
            self._tpf_zi, self._tpf_key = [np.zeros(2), np.zeros(2)], key
        out = a.copy()
        for i, (b, aa) in enumerate(self._tpf_ba):
            y, self._tpf_zi[i] = sg.lfilter(b, aa, a, zi=self._tpf_zi[i])
            out += 2.0 * y.astype(np.float32)
        return out

    def _stft(self, a: np.ndarray, s: DspSettings) -> np.ndarray:
        """NR and the auto notch, in one weighted overlap-add STFT (adds 21 ms of delay,
        always, so switching them doesn't jump the audio).

        NR: the noise floor per bin is the minimum of the smoothed power over the last
        ~1.5 s (minimum statistics), and the gain is a smoothed Wiener-style subtraction,
        stronger and with a deeper floor as the NR level rises (level 0: 6 dB at most,
        15: 20 dB). The auto notch: a bin whose power has stayed steady (low variance over
        ~0.3 s) and stands 15 dB above the spectrum's median is a carrier, and it and its
        neighbours are cut by 40 dB."""
        n, hop = self.STFT_N, self.STFT_HOP
        x = np.concatenate((self._pending, a))
        nfr = (len(x)) // hop
        if nfr == 0:
            self._pending = x
            return np.zeros(0, np.float32)
        self._pending = x[nfr * hop:]
        frames_in = np.concatenate((self._in, x[:nfr * hop]))
        idx = np.arange(n)[None, :] + hop * np.arange(nfr)[:, None]
        fr = frames_in[idx] * self._win
        self._in = frames_in[nfr * hop:]
        spec = np.fft.rfft(fr, axis=1)
        p = (spec.real ** 2 + spec.imag ** 2).astype(np.float32)
        nb = p.shape[1]
        if self._psmooth is None:
            self._psmooth = p[0].copy()
            self._cur_min = p[0].copy()
            self._noise = p[0].copy()
            self._gprev = np.ones(nb, np.float32)
            self._tone_mean = np.log10(p[0] + 1e-20)
            self._tone_var = np.ones(nb, np.float32)
        gains = np.ones_like(p)
        lvl = min(max(s.nr_level, 0.0), 1.0)
        over = 1.0 + 2.0 * lvl
        floor = 10 ** (-(6 + 14 * lvl) / 20)
        for i in range(nfr):
            pi = p[i]
            self._psmooth = 0.85 * self._psmooth + 0.15 * pi
            self._cur_min = np.minimum(self._cur_min, self._psmooth)
            self._frames += 1
            if self._frames % 47 == 0:      # sub-window of 0.25 s; 6 of them = 1.5 s
                self._mins.append(self._cur_min)
                self._mins = self._mins[-6:]
                self._cur_min = self._psmooth.copy()
            nmin = np.minimum.reduce(self._mins + [self._cur_min])
            self._noise = 1.5 * nmin
            g = np.ones(nb, np.float32)
            if s.nr:
                snr = np.maximum(pi / (self._noise + 1e-20) - over, 0.0)
                g = np.maximum(snr / (snr + over), floor).astype(np.float32)
                g = 0.6 * self._gprev + 0.4 * g
            self._gprev = g
            lp = np.log10(pi + 1e-20)
            d = lp - self._tone_mean
            self._tone_mean += 0.1 * d
            self._tone_var = 0.9 * self._tone_var + 0.1 * d * d
            if s.anf and s.mode in ("USB", "LSB", "AM", "FM"):
                med = np.median(self._tone_mean)
                tone = (self._tone_var < 0.02) & (self._tone_mean > med + 1.5)
                if tone.any():
                    t = tone | np.roll(tone, 1) | np.roll(tone, -1) | np.roll(tone, 2) | \
                        np.roll(tone, -2)
                    g = np.where(t, np.float32(0.01), g)
            gains[i] = g
        out_fr = np.fft.irfft(spec * gains, n, axis=1).astype(np.float32) * self._win
        out = np.empty(nfr * hop, np.float32)
        for i in range(nfr):
            self._ola += out_fr[i]
            out[i * hop:(i + 1) * hop] = self._ola[:hop] * self._wola
            self._ola = np.concatenate((self._ola[hop:], np.zeros(hop, np.float32)))
        return out

    # -- the whole chain -----------------------------------------------------------------
    def process(self, iq: np.ndarray, fs: float, centre_hz: float, dial_hz: float
                ) -> np.ndarray:
        """One block of I/Q (complex64, any length) -> 48 kHz float32 audio.

        The output length follows the input's duration, but not block for block: the
        filters hold back what they still need. self.level_dbfs is the filtered IF power
        (before AGC) of this block, in dB relative to a full-scale input carrier."""
        s = self.settings
        self._front_end(fs)
        x = self._mix(iq.astype(np.complex64, copy=False), fs, s.carrier(dial_hz) - centre_hz)
        for r in self._chain:
            x = r.process(x)
        if not len(x):
            return np.zeros(0, np.float32)
        if s.nb:
            x = self._nb(x, s)
        y = self._channel(x, s)
        if len(y):
            self.level_dbfs = 10 * math.log10(float(np.mean(np.abs(y) ** 2)) + 1e-20)
        if s.mode != "FM":
            y = self._agc(y, s)
        a = self._demod(y, s)
        if s.mode == "FM":
            a = a * np.float32(0.5)
        a = self._manual_notch(a, s)
        a = self._stft(a, s)
        a = self._tpf(a, s)
        return a


@dataclass
class Latency:
    """What process() holds back, in ms (for the bridge's status and the report)."""
    filter_ms: float = 0.0
    stft_ms: float = 0.0
    agc_ms: float = 0.0
    resample_ms: float = 0.0
    total_ms: float = field(init=False, default=0.0)

    def __post_init__(self):
        self.total_ms = self.filter_ms + self.stft_ms + self.agc_ms + self.resample_ms


def latency(d: IfDsp) -> Latency:
    h = d._filter(d.settings)
    rs = sum((len(r.h) - 1) / 2 / r.up / (d._fs_in or FS) * 1000 for r in d._chain)
    return Latency(filter_ms=(len(h) - 1) / 2 / FS * 1000,
                   stft_ms=d.STFT_N / FS * 1000, agc_ms=d.AGC_SEG / FS * 1000,
                   resample_ms=rs)
