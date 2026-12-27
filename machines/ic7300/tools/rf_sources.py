"""Real receivers that stand in for the emulated IC-7300's front end (see rf_bridge.py).

Every source has the same small interface, so the bridge doesn't care what is behind it:

    src = make_source("kiwi:22791.proxy.kiwisdr.com:8073", sink)
    src.start()
    src.tune(plan)                    # a Plan: where and how to demodulate
    src.spectrum(centre_hz, span_hz)  # the window the band scope wants
    src.stop()

and it pushes what it receives into the sink as it arrives, rather than being polled,
because every real backend is a stream:

    sink.audio(pcm_s16le: bytes, rate: int)        # demodulated audio, mono
    sink.iq(x: complex64 array, rate, centre_hz[, level_cal_db])
                                                   # instead of audio when sink.wants_iq:
                                                   # raw I/Q for rf_dsp.py to demodulate
    sink.level(dbm: float)                         # signal level in the passband
    sink.spectrum(start_hz, bin_hz, dbm: list)     # power per bin, absolute frequencies
    sink.status(text: str)                         # one line for people ("connected to ...")

Backends:
    kiwi:HOST[:PORT]        a public KiwiSDR (default). The protocol subset is written here
                            from what the Kiwi's own web client sends; no kiwiclient code
                            is copied (kiwiclient is a separate project; nothing is vendored).
    file:PATH[,centre=HZ]   a 2-channel I/Q WAV recording, demodulated here (offline tests)
    sdrconnect[:HOST:PORT]  SDRplay's SDRconnect WebSocket API (see SdrConnectSource)
    off                     nothing

The radio's modes become a Plan in plan_for(): which side of a carrier to demodulate and
the audio passband, worked out from how the IC-7300 itself places CW and RTTY (so the
radio's own decoders get the tones they expect).
"""

from __future__ import annotations

import json
import math
import struct
import threading
import time
import wave
from dataclasses import dataclass

from rf_ws import OP_TEXT, WebSocket

IDENT = "icom-emu GM4BRI"
IDENT_Q = IDENT.replace(" ", "%20")   # the Kiwi splits its commands on spaces

# CI-V 04 mode codes (IC-7300 CI-V reference) and the radio's default filter widths per
# FIL1/FIL2/FIL3 (manual, "Selecting the IF filter"); the bridge reads the mode and filter
# number over CI-V and needs the width to set the receiver's passband.
CIV_MODES = {0x00: "LSB", 0x01: "USB", 0x02: "AM", 0x03: "CW", 0x04: "RTTY", 0x05: "FM",
             0x07: "CW-R", 0x08: "RTTY-R"}
FILTER_HZ = {"LSB": (3000, 2400, 1800), "USB": (3000, 2400, 1800), "AM": (9000, 6000, 3000),
             "CW": (1200, 500, 250), "CW-R": (1200, 500, 250), "RTTY": (2400, 500, 250),
             "RTTY-R": (2400, 500, 250), "FM": (15000, 10000, 7000)}
CW_PITCH = 600       # the radio's default CW pitch
RTTY_MARK = 2125     # RTTY mark tone (dsp.c's demodulator and the real DSP's default)
RTTY_SHIFT = 170


@dataclass(frozen=True)
class Plan:
    """How to demodulate: `demod` (usb/lsb/am/fm) around `carrier_hz`, keeping audio
    from `lo` to `hi` Hz (negative for LSB, as a KiwiSDR writes it)."""
    dial_hz: int
    mode: str
    demod: str
    carrier_hz: int
    lo: int
    hi: int


def plan_for(dial_hz: int, mode: str, width_hz: int) -> Plan:
    """The IC-7300's dial and mode as a receiver setting.

    CW: the dial is the carrier, heard at the CW pitch, so the receiver's USB carrier sits a
    pitch below it (CW-R: LSB, a pitch above). RTTY: the dial is the mark frequency and the
    radio demodulates on LSB with mark at 2125 Hz, so space (170 Hz lower in RF) lands at
    2295 Hz, the pair dsp.c's demodulator listens for; RTTY-R is the USB mirror.
    """
    w = width_hz
    if mode == "USB":
        return Plan(dial_hz, mode, "usb", dial_hz, 100, 100 + w)
    if mode == "LSB":
        return Plan(dial_hz, mode, "lsb", dial_hz, -(100 + w), -100)
    if mode == "CW":
        return Plan(dial_hz, mode, "usb", dial_hz - CW_PITCH, CW_PITCH - w // 2, CW_PITCH + w // 2)
    if mode == "CW-R":
        return Plan(dial_hz, mode, "lsb", dial_hz + CW_PITCH, -(CW_PITCH + w // 2),
                    -(CW_PITCH - w // 2))
    mid = RTTY_MARK + RTTY_SHIFT // 2
    if mode == "RTTY":
        return Plan(dial_hz, mode, "lsb", dial_hz + RTTY_MARK, -(mid + w // 2), -(mid - w // 2))
    if mode == "RTTY-R":
        return Plan(dial_hz, mode, "usb", dial_hz - RTTY_MARK, mid - w // 2, mid + w // 2)
    if mode == "AM":
        return Plan(dial_hz, mode, "am", dial_hz, -w // 2, w // 2)
    return Plan(dial_hz, "FM", "fm", dial_hz, -w // 2, w // 2)


class Source:
    """Base: the interface above, plus a stop flag and a status line."""
    kind = "off"

    def __init__(self, sink):
        self.sink = sink
        self.plan: Plan | None = None
        self.window: tuple[float, float] | None = None
        self.stopping = threading.Event()

    def start(self) -> None:
        pass

    def stop(self) -> None:
        self.stopping.set()

    def tune(self, plan: Plan) -> None:
        self.plan = plan

    def spectrum(self, centre_hz: float, span_hz: float) -> None:
        self.window = (centre_hz, span_hz)


class OffSource(Source):
    def start(self) -> None:
        self.sink.status("off")


# --- KiwiSDR ---------------------------------------------------------------------------

class KiwiSource(Source):
    """A public KiwiSDR: one audio channel (SND) plus its waterfall (W/F), as one user.

    Etiquette: both sockets share one timestamp, which the Kiwi uses to count them as a
    single user, as its web page does; it identifies itself as IDENT; it reconnects after
    5 s, doubling to 5 minutes, and backs off 10 minutes when the Kiwi is full; and the
    bridge stops it when nobody is using the emulator (rf_bridge.py's idle rule).
    """
    kind = "kiwi"
    BACKOFF_MAX = 300
    BUSY_WAIT = 600

    def __init__(self, sink, host: str, port: int = 8073):
        super().__init__(sink)
        self.host, self.port = host, port
        self.lock = threading.Lock()
        self.snd: WebSocket | None = None
        self.wf: WebSocket | None = None
        self.bandwidth = 30e6
        self.zoom_cap = 14
        self.wf_cal = 0
        self.name = host
        self.rate = 12000
        self.wf_sent: tuple[int, float] | None = None
        self.wants_iq = getattr(sink, "wants_iq", False)
        self.iq_centre = 0.0
        self.thread = threading.Thread(target=self._run, daemon=True, name="kiwi")

    def start(self) -> None:
        self.thread.start()

    def stop(self) -> None:
        super().stop()
        for ws in (self.snd, self.wf):
            if ws:
                ws.close()

    # The receiver's commands, sent whenever a socket is up (and again on reconnect).
    def _send_tune(self) -> None:
        p, ws = self.plan, self.snd
        if p and ws and self.wants_iq:
            # IQ mode, centred on the dial, as wide as the channel allows: the bridge
            # filters and demodulates (rf_dsp.py), so the Kiwi's passband only has to hold
            # the radio's widest filter around the dial (AM 9 kHz just fits at 12 kHz)
            half = int(self.rate / 2 * 0.98)
            ws.send(f"SET mod=iq low_cut={-half} high_cut={half} freq={p.dial_hz / 1e3:.3f}")
            self.iq_centre = float(p.dial_hz)
        elif p and ws:
            mod = {"usb": "usb", "lsb": "lsb", "am": "am", "fm": "nbfm"}[p.demod]
            ws.send(f"SET mod={mod} low_cut={p.lo} high_cut={p.hi} freq={p.carrier_hz / 1e3:.3f}")

    def zoom_for(self, span_hz: float) -> int:
        """The deepest zoom whose span still covers `span_hz` (span at zoom z = bandwidth/2^z)."""
        z = 0
        while z < self.zoom_cap and self.bandwidth / 2 ** (z + 1) >= span_hz:
            z += 1
        return z

    def _send_window(self) -> None:
        ws = self.wf
        if not ws or not self.window:
            return
        centre, span = self.window
        z = self.zoom_for(span * 1.05)
        # Re-centre only when the scope has moved a tenth of the Kiwi's span: a dial
        # spun at speed would otherwise send dozens of commands a second.
        if self.wf_sent and self.wf_sent[0] == z and \
                abs(self.wf_sent[1] - centre) < 0.1 * self.bandwidth / 2 ** z:
            return
        self.wf_sent = (z, centre)
        ws.send(f"SET zoom={z} cf={centre / 1e3:.3f}")

    def tune(self, plan: Plan) -> None:
        super().tune(plan)
        with self.lock:
            try:
                self._send_tune()
            except OSError:
                pass

    def spectrum(self, centre_hz: float, span_hz: float) -> None:
        super().spectrum(centre_hz, span_hz)
        with self.lock:
            try:
                self._send_window()
            except OSError:
                pass

    def _check_status(self) -> None:
        """Read the Kiwi's /status first, and stay away if it says no.

        ext_api is how many channels its owner lets non-browser clients use: 0 means the
        Kiwi drops them after 10 s, so connecting anyway would only churn its slots."""
        import urllib.request
        try:
            txt = urllib.request.urlopen(f"http://{self.host}:{self.port}/status",
                                         timeout=10).read().decode(errors="replace")
        except OSError:
            return          # some proxies don't serve it; the connection itself will tell
        st = dict(line.split("=", 1) for line in txt.splitlines() if "=" in line)
        self.name = st.get("name", self.host).strip() or self.host
        if st.get("offline") == "yes" or st.get("status") not in (None, "active"):
            raise _Busy("receiver offline")
        if st.get("ext_api") == "0":
            raise _Busy("its owner allows only the web page (ext_api=0); pick another Kiwi")
        if st.get("users_max") and int(st.get("users", 0)) >= int(st["users_max"]):
            raise _Busy("all channels in use")

    def _open(self, ts: int, what: str) -> WebSocket:
        ws = WebSocket(f"ws://{self.host}:{self.port}/kiwi/{ts}/{what}", timeout=15)
        ws.send("SET auth t=kiwi p=")
        return ws

    def _run(self) -> None:
        # Take a channel only once there is somewhere to tune it: the radio's dial arrives
        # over CI-V a moment after start, and an idle channel is somebody else's lost slot.
        while self.plan is None and not self.stopping.wait(0.2):
            pass
        backoff = 5
        while not self.stopping.is_set():
            ts = int(time.time() * 1000)
            try:
                self.sink.status(f"connecting to {self.host}:{self.port}")
                self._check_status()
                self.snd = self._open(ts, "SND")
                self.wf = self._open(ts, "W/F")
                self.wf_sent = None
                wf = threading.Thread(target=self._wf_loop, daemon=True, name="kiwi-wf")
                wf.start()
                self._snd_loop()
                backoff = 5
            except _Busy as e:
                self.sink.status(f"{self.host}: {e}; trying again in {self.BUSY_WAIT // 60} min")
                backoff = self.BUSY_WAIT
            except Exception as e:  # network errors of every kind end the same way
                if self.stopping.is_set():
                    break
                self.sink.status(f"{self.host}: {e}; reconnecting in {backoff} s")
            finally:
                for ws in (self.snd, self.wf):
                    if ws:
                        ws.close()
                self.snd = self.wf = None
            if self.stopping.wait(backoff):
                break
            backoff = min(backoff * 2, self.BACKOFF_MAX)
        self.sink.status("stopped")

    def _keepalive(self, ws: WebSocket, last: float) -> float:
        # once a second on each socket, as the Kiwi's own clients do: it drops a client
        # that goes quiet for a few seconds
        if time.monotonic() - last >= 1:
            ws.send("SET keepalive")
            return time.monotonic()
        return last

    def _snd_loop(self) -> None:
        ws, ka, started = self.snd, time.monotonic(), False
        ws.sock.settimeout(10)
        while not self.stopping.is_set():
            _, d = ws.recv()
            ka = self._keepalive(ws, ka)
            if d[:3] == b"MSG":
                msg = _kiwi_msg(d)
                if "too_busy" in msg and msg["too_busy"] != "0":
                    raise _Busy("all channels in use")
                if msg.get("badp", "0") != "0":
                    # 1 password or all free channels taken, 5 already connected from
                    # this address, 6 database update: all mean "not now"
                    raise _Busy(f"refused (badp={msg['badp']})")
                if "down" in msg or "inactivity_timeout" in msg:
                    raise _Busy("receiver unavailable")
                if "audio_rate" in msg:
                    self.rate = int(msg["audio_rate"])
                if "sample_rate" in msg and not started:
                    started = True
                    with self.lock:
                        for m in (f"SET AR OK in={self.rate} out=48000", "SET squelch=0 max=0",
                                  "SET genattn=0", "SET gen=0 mix=-1",
                                  f"SET ident_user={IDENT_Q}", "SET compression=0",
                                  "SET agc=1 hang=0 thresh=-100 slope=6 decay=1000 manGain=50"):
                            ws.send(m)
                        self._send_tune()
                    self.sink.status(f"connected to {self.name}")
            elif d[:3] == b"SND" and len(d) > 10 and d[3] & 0x08 and self.wants_iq:
                # IQ mode (flags bit 3, stereo): after the S-meter, 10 bytes of GPS time
                # (u8 last solution, u8 pad, u32 s, u32 ns), then I/Q as BE s16 pairs
                import numpy as np
                smeter = struct.unpack(">H", d[8:10])[0]
                # flags bit 7: the Kiwi sent its samples little-endian (newer firmware may)
                raw = np.frombuffer(d, "<i2" if d[3] & 0x80 else ">i2",
                                    offset=20).astype(np.float32) / 32768
                self.sink.iq((raw[0::2] + 1j * raw[1::2]).astype(np.complex64), self.rate,
                             self.iq_centre)
                self.sink.level(smeter * 0.1 - 127)
            elif d[:3] == b"SND" and len(d) > 10:
                # SND, flags, u32 seq, u16 BE S-meter (0.1 dB steps from -127 dBm), PCM BE
                smeter = struct.unpack(">H", d[8:10])[0]
                pcm = bytearray(d[10:])
                pcm[0::2], pcm[1::2] = d[11::2], d[10::2]       # BE -> LE
                self.sink.audio(bytes(pcm), self.rate)
                self.sink.level(smeter * 0.1 - 127)

    def _wf_loop(self) -> None:
        ws = self.wf
        try:
            ws.sock.settimeout(10)
            with self.lock:
                for m in ("SET maxdb=0 mindb=-100", "SET wf_speed=4", "SET wf_comp=0",
                          f"SET ident_user={IDENT_Q}"):
                    ws.send(m)
            ka = time.monotonic()
            while not self.stopping.is_set() and ws is self.wf:
                _, d = ws.recv()
                ka = self._keepalive(ws, ka)
                if d[:3] == b"MSG":
                    msg = _kiwi_msg(d)
                    if "bandwidth" in msg:
                        self.bandwidth = float(msg["bandwidth"])
                    if "zoom_cap" in msg:
                        self.zoom_cap = int(msg["zoom_cap"])
                    elif "zoom_max" in msg:
                        self.zoom_cap = int(msg["zoom_max"])
                    if "wf_cal" in msg:
                        self.wf_cal = int(msg["wf_cal"])
                    if "wf_setup" in msg or "zoom_cap" in msg:
                        with self.lock:
                            self.wf_sent = None
                            self._send_window()
                elif d[:3] == b"W/F" and len(d) > 16:
                    # W/F, a pad byte, u32 x_bin (start, in bins of the full-resolution
                    # FFT: 1024 * 2^14 across the band), u32 flags|zoom, u32 seq, then one
                    # byte per bin, dBm + 255 (wf_comp=0)
                    x_bin, flags_zoom, _ = struct.unpack("<3I", d[4:16])
                    zoom = flags_zoom & 0xffff
                    data = d[16:]
                    full = self.bandwidth / (1024 * 2 ** 14)
                    bin_hz = self.bandwidth / 2 ** zoom / len(data)
                    start = x_bin * full + bin_hz / 2
                    self.sink.spectrum(start, bin_hz, [b - 255 + self.wf_cal for b in data])
        except Exception as e:
            # the SND loop owns reconnecting; closing SND makes it notice
            if not self.stopping.is_set() and ws is self.wf:
                self.sink.status(f"{self.host}: waterfall: {e}")
                if self.snd:
                    self.snd.close()


class _Busy(Exception):
    pass


def _kiwi_msg(d: bytes) -> dict:
    out = {}
    for part in d[4:].decode(errors="replace").split(" "):
        k, _, v = part.partition("=")
        out[k] = v
    return out


# --- I/Q recording -----------------------------------------------------------------------

class FileSource(Source):
    """A 2-channel I/Q WAV, played in real time (looped) and demodulated here.

    For offline tests: the spectrum is an FFT of the recording, the audio a plain
    complex-filter demodulator. `centre` is the recording's centre frequency (also read
    from a name like ..._14074000Hz_... as SDR software writes them). A tuning outside the
    recording gives silence and no spectrum, as a real receiver tuned off its band would.
    """
    kind = "file"
    BLOCK_S = 0.05
    FFT = 2048

    def __init__(self, sink, path: str, centre: float | None = None, out_rate: int = 12000):
        super().__init__(sink)
        import numpy as np  # only this backend needs numpy/scipy
        from scipy import signal
        self.np, self.signal = np, signal
        with wave.open(path) as w:
            if w.getnchannels() != 2 or w.getsampwidth() != 2:
                raise ValueError(f"{path}: need 16-bit stereo I/Q")
            self.fs = w.getframerate()
            raw = np.frombuffer(w.readframes(w.getnframes()), "<i2").reshape(-1, 2)
        self.iq = (raw[:, 0] + 1j * raw[:, 1]).astype(np.complex64) / 32768
        if centre is None:
            import re
            m = re.search(r"(\d{4,})Hz", path)
            centre = float(m.group(1)) if m else 0.0
        self.centre = centre
        self.out_rate = out_rate
        self.pos = 0
        self.zi = None
        self.lpf = None
        self.thread = threading.Thread(target=self._run, daemon=True, name="iqfile")

    def start(self) -> None:
        self.sink.status(f"playing {self.fs / 1e3:.0f} kHz I/Q at {self.centre / 1e6:.6f} MHz")
        self.thread.start()

    def tune(self, plan: Plan) -> None:
        super().tune(plan)
        np, sg = self.np, self.signal
        lo, hi = sorted((plan.lo, plan.hi)) if plan.demod in ("usb", "lsb") else (plan.lo, plan.hi)
        mid, half = (lo + hi) / 2, max((hi - lo) / 2, 100)
        # complex band-pass: a low-pass of the half width, shifted to the passband's middle
        h = sg.firwin(255, half, fs=self.fs) * np.exp(2j * np.pi * mid * np.arange(255) / self.fs)
        self.lpf, self.zi = h.astype(np.complex64), np.zeros(254, np.complex64)
        self.fm_last = 0j

    def _block(self, n: int):
        np = self.np
        idx = (self.pos + np.arange(n)) % len(self.iq)
        t = (self.pos + np.arange(n)) / self.fs
        self.pos = (self.pos + n) % len(self.iq)
        return self.iq[idx], t

    def _run(self) -> None:
        np, sg = self.np, self.signal
        n = int(self.fs * self.BLOCK_S)
        nxt = time.monotonic()
        while not self.stopping.is_set():
            x, t = self._block(n)
            win = np.hanning(self.FFT)
            spec = np.fft.fftshift(np.fft.fft(x[:self.FFT] * win))
            dbm = 20 * np.log10(np.abs(spec) / win.sum() + 1e-12) - 10   # 0 dBFS -> -10 dBm
            bin_hz = self.fs / self.FFT
            self.sink.spectrum(self.centre - self.fs / 2 + bin_hz / 2, bin_hz, dbm.tolist())
            p = self.plan
            if getattr(self.sink, "wants_iq", False):
                # the bridge demodulates at the radio's DSP settings (rf_dsp.py); the
                # level is the I/Q's own, on the same 0 dBFS = -10 dBm scale as above
                self.sink.iq(x, self.fs, self.centre, level_cal_db=-10)
            elif p and self.lpf is not None and abs(p.carrier_hz - self.centre) < self.fs / 2:
                y = x * np.exp(-2j * np.pi * (p.carrier_hz - self.centre) * t)
                y, self.zi = sg.lfilter(self.lpf, 1, y, zi=self.zi)
                if p.demod == "am":
                    a = np.abs(y)
                    a = a - a.mean()
                elif p.demod == "fm":
                    prev = np.concatenate(([self.fm_last], y[:-1]))
                    self.fm_last = y[-1]
                    a = np.angle(y * np.conj(prev)) / np.pi
                else:
                    a = y.real
                level = 10 * math.log10(float(np.mean(np.abs(y) ** 2)) + 1e-15) - 10
                if self.fs % self.out_rate == 0:
                    # the passband filter above already band-limits it: keep every k-th
                    # sample. (resample_poly per block has no state, and its edge transients
                    # every 50 ms garbled RTTY bits.)
                    a = a[::self.fs // self.out_rate]
                else:
                    g = math.gcd(self.out_rate, self.fs)
                    a = sg.resample_poly(a, self.out_rate // g, self.fs // g)
                pcm = np.clip(a * 4, -1, 1)
                self.sink.audio((pcm * 32767).astype("<i2").tobytes(), self.out_rate)
                self.sink.level(level)
            nxt += self.BLOCK_S
            self.stopping.wait(max(0.0, nxt - time.monotonic()))


# --- SDRconnect ------------------------------------------------------------------------

class SdrConnectSource(Source):
    """SDRplay's SDRconnect (headless) through its WebSocket API (API 1.0.3, SDRplay's
    "SDRconnect WebSocket API" PDF): JSON text messages {event_type, property, value},
    binary frames led by a u16 type (1 = 48 kHz s16 stereo audio, 2 = s16 I/Q at the
    device sample rate). The level is its signal_power property (dBm), polled.

    SDRconnect_headless is the host's one holder of the RSP and other apps use it too, so
    this is a guest: it records every setting it is about to change (device, centre and
    VFO frequency, demodulator, bandwidth, streaming) and puts them back in stop(), which
    the bridge calls on its way out, SIGTERM included. Receive only: nothing here can key
    anything (the API has no transmit).

    The RSP's span is its sample rate (2 MHz here), far wider than the radio's scope, so
    the scope window only moves the device centre when it falls outside; the VFO moves
    within it. A tuning outside the 0-30 MHz the radio covers is the radio's problem, not
    this source's.
    """
    kind = "sdrconnect"
    DEMOD = {"usb": "USB", "lsb": "LSB", "am": "AM", "fm": "NFM"}
    SAVE = ("device_center_frequency", "device_vfo_frequency", "demodulator",
            "filter_bandwidth", "audio_volume_percent", "audio_mute")

    def __init__(self, sink, host: str = "127.0.0.1", port: int = 5454):
        super().__init__(sink)
        self.host, self.port = host, port
        self.ws: WebSocket | None = None
        self.props: dict[str, str] = {}
        self.saved: dict[str, str] | None = None
        self.started_by_us = False
        self.device_changed_from: str | None = None
        self.wlock = threading.Lock()
        self.got = threading.Condition()
        self.thread = threading.Thread(target=self._run, daemon=True, name="sdrconnect")
        import numpy as np
        self.np = np
        self.iqbuf, self.iqlen, self.iq_t, self.hann = [], 0, 0.0, {}
        # rf_dsp.py demodulates the I/Q in the bridge: SDRconnect's own audio isn't needed
        # (its VFO and demodulator are still set, for signal_power, the S-meter)
        self.wants_iq = getattr(sink, "wants_iq", False)

    def start(self) -> None:
        self.thread.start()
        threading.Thread(target=self._poll_level, daemon=True, name="sdrconnect-level").start()

    def _send(self, event: str, prop: str = "", value: str = "") -> None:
        ws = self.ws
        if ws:
            with self.wlock:
                ws.send(json.dumps({"event_type": event, "property": prop, "value": value}))

    def _set(self, prop: str, value) -> None:
        self._send("set_property", prop, str(value))

    def _get_all(self, names, timeout: float = 3.0) -> dict:
        for n in names:
            self._send("get_property", n)
        end = time.monotonic() + timeout
        with self.got:
            while not all(n in self.props for n in names) and time.monotonic() < end:
                self.got.wait(0.1)
        return {n: self.props.get(n) for n in names}

    def _reader(self) -> None:
        ws = self.ws
        while not self.stopping.is_set() and ws is self.ws:
            op, d = ws.recv()
            if op == OP_TEXT:
                m = json.loads(d)
                if m.get("event_type") in ("get_property_response", "property_changed"):
                    with self.got:
                        self.props[m.get("property", "")] = str(m.get("value", ""))
                        self.got.notify_all()
                continue
            if len(d) < 2:
                continue
            kind = d[0] | d[1] << 8
            if kind == 1:                                   # s16 stereo 48 kHz: keep L
                pcm = memoryview(d)[2:]
                frames = len(pcm) // 4
                left = bytearray(frames * 2)
                left[0::2], left[1::2] = pcm[0:frames * 4:4], pcm[1:frames * 4:4]
                self.sink.audio(bytes(left), 48000)
            elif kind == 2:
                self._iq(d[2:])
                if self.wants_iq:
                    try:
                        centre = float(self.props["device_center_frequency"])
                        rate = float(self.props["device_sample_rate"])
                    except (KeyError, ValueError):
                        continue
                    raw = self.np.frombuffer(d, "<i2", offset=2)
                    x = (raw[0::2] + 1j * raw[1::2]).astype(self.np.complex64) / 32768
                    self.sink.iq(x, rate, centre)

    def _iq(self, b: bytes) -> None:
        """The scope's spectrum, from the I/Q stream.

        SDRconnect's own spectrum stream is 512 bins across the whole 2 MHz (3.9 kHz each,
        so a +/-2.5 kHz scope would get one bin) and scaled to its display range, so the
        spectrum is computed here instead: a Hann-windowed FFT of the latest samples about
        25 times a second, sized for ~2 bins per scope sample, and only the bins around the
        scope window are sent. Calibration is nominal (0 dBFS = -10 dBm); the bridge keeps
        the floor at the scope's bottom anyway."""
        np = self.np
        self.iqbuf.append(np.frombuffer(b, "<i2"))
        self.iqlen += len(b) // 4
        now = time.monotonic()
        if now - self.iq_t < 0.04 or not self.window:
            if self.iqlen > 1 << 18:
                self.iqbuf, self.iqlen = self.iqbuf[-4:], sum(len(x) for x in self.iqbuf[-4:]) // 2
            return
        self.iq_t = now
        try:
            centre = float(self.props["device_center_frequency"])
            rate = float(self.props["device_sample_rate"])
        except (KeyError, ValueError):
            return
        wc, span = self.window
        n = 1 << max(10, min(16, math.ceil(math.log2(rate * 950 / max(span, 1000)))))
        raw = np.concatenate(self.iqbuf)
        self.iqbuf, self.iqlen = [raw[-2 * n:]], min(len(raw) // 2, n)
        if len(raw) < 2 * n:
            return
        x = (raw[-2 * n::2] + 1j * raw[-2 * n + 1::2]) / 32768
        win = self.hann.get(n)
        if win is None:
            win = self.hann[n] = np.hanning(n)
        spec = np.fft.fftshift(np.fft.fft(x * win))
        p = 20 * np.log10(np.abs(spec) / win.sum() + 1e-12) - 10
        bin_hz = rate / n
        f0 = centre - rate / 2
        k0 = max(0, int((wc - 0.6 * span - f0) / bin_hz))
        k1 = min(n, int((wc + 0.6 * span - f0) / bin_hz) + 1)
        step = max(1, (k1 - k0 + 4095) // 4096)
        seg = p[k0:k1]
        if step > 1:
            seg = seg[:len(seg) // step * step].reshape(-1, step).max(axis=1)
        self.sink.spectrum(f0 + (k0 + step / 2) * bin_hz, bin_hz * step, seg.tolist())

    def _poll_level(self) -> None:
        """signal_power: SDRconnect's own passband power, in dBm, read five times a second."""
        while not self.stopping.wait(0.2):
            if not self.ws or self.reader_done:
                continue
            v = self.props.pop("signal_power", None)
            if v is not None:
                try:
                    self.sink.level(float(v))
                except ValueError:
                    pass
            try:
                self._send("get_property", "signal_power")
            except OSError:
                pass

    def _apply(self) -> None:
        p = self.plan
        if not p or not self.ws:
            return
        try:
            centre = float(self.props.get("device_center_frequency") or 0)
            rate = float(self.props.get("device_sample_rate") or 2e6)
        except ValueError:
            centre, rate = 0.0, 2e6
        lo_edge, hi_edge = p.carrier_hz - 0.4 * rate, p.carrier_hz + 0.4 * rate
        want = [p.carrier_hz]
        if self.window:
            want += [self.window[0] - self.window[1] / 2, self.window[0] + self.window[1] / 2]
        if not all(centre - 0.45 * rate < f < centre + 0.45 * rate for f in want):
            # recentre a quarter of the span below the VFO: off the DC spike, and the
            # radio's usual upward tuning stays inside for longer
            centre = max(lo_edge, min(hi_edge, round(p.carrier_hz - rate / 4, -3)))
            self._set("device_center_frequency", int(centre))
        self._set("device_vfo_frequency", int(p.carrier_hz))
        self._set("demodulator", self.DEMOD[p.demod])
        # SDRconnect's SSB passband runs up from the carrier, so the bandwidth has to
        # reach the far edge of the plan's (a 500 Hz CW filter centred on a 600 Hz pitch)
        self._set("filter_bandwidth", int(max(abs(p.lo), abs(p.hi))
                                          if p.demod in ("usb", "lsb") else p.hi - p.lo))

    def tune(self, plan: Plan) -> None:
        super().tune(plan)
        try:
            self._apply()
        except OSError:
            pass

    def spectrum(self, centre_hz: float, span_hz: float) -> None:
        super().spectrum(centre_hz, span_hz)

    def _run(self) -> None:
        while self.plan is None and not self.stopping.wait(0.2):
            pass
        backoff = 5
        while not self.stopping.is_set():
            try:
                self.sink.status(f"connecting to SDRconnect at {self.host}:{self.port}")
                self.ws = WebSocket(f"ws://{self.host}:{self.port}/", timeout=10)
                self.ws.sock.settimeout(None)
                threading.Thread(target=self._guarded_reader, daemon=True).start()
                st = self._get_all(("api_version", "valid_devices", "active_device", "started",
                                    "device_sample_rate", "spectrum_base",
                                    "spectrum_ref_level") + self.SAVE)
                devices = [d for d in (st["valid_devices"] or "").split(",") if d]
                rsps = [d for d in devices if d != "IQ File"]
                if not rsps:
                    raise _Busy(f"SDRconnect sees no RSP (devices: {', '.join(devices) or 'none'})")
                if self.saved is None:
                    self.saved = {k: st[k] for k in self.SAVE if st[k] is not None}
                    self.saved["started"] = st["started"]
                if st["active_device"] not in rsps:
                    self.device_changed_from = st["active_device"]
                    self._send("selected_device_name", "", rsps[0])
                    self.props.pop("started", None)
                    self._get_all(("active_device", "started", "device_sample_rate"))
                if self.props.get("started") != "true":
                    self.started_by_us = True
                    self._send("device_stream_enable", "", "true")
                # the audio stream is taken after SDRconnect's volume control (it was at 25%,
                # leaving the radio's speaker barely audible at a normal AF setting)
                if not self.wants_iq:
                    self._set("audio_volume_percent", 100)
                    self._set("audio_mute", "false")
                    self._send("audio_stream_enable", "", "true")
                self._send("iq_stream_enable", "", "true")
                self._apply()
                self.sink.status(f"connected to SDRconnect: {self.props.get('active_device')}")
                backoff = 5
                while not self.stopping.is_set() and self.ws and not self.reader_done:
                    self.stopping.wait(0.5)
                if not self.stopping.is_set():
                    raise ConnectionError("SDRconnect closed the connection")
            except _Busy as e:
                self.sink.status(f"sdrconnect: {e}; trying again in 60 s")
                backoff = 60
            except Exception as e:
                if self.stopping.is_set():
                    break
                self.sink.status(f"sdrconnect: {e}; reconnecting in {backoff} s")
            if self.stopping.wait(backoff):
                break
            backoff = min(backoff * 2, 300)

    reader_done = False

    def _guarded_reader(self) -> None:
        self.reader_done = False
        try:
            self._reader()
        except Exception:
            pass
        self.reader_done = True

    def stop(self) -> None:
        """Put SDRconnect back exactly as it was found, then let go."""
        super().stop()
        if self.ws and self.saved is not None:
            try:
                self._send("audio_stream_enable", "", "false")
                self._send("iq_stream_enable", "", "false")
                for k in self.SAVE:
                    if k in self.saved:
                        self._set(k, self.saved[k])
                if self.started_by_us:
                    self._send("device_stream_enable", "", "false")
                if self.device_changed_from:
                    self._send("selected_device_name", "", self.device_changed_from)
                time.sleep(0.3)        # let the last messages leave before the close
                self.sink.status("SDRconnect restored to its previous settings")
            except OSError:
                pass
        if self.ws:
            self.ws.close()
            self.ws = None


def make_source(spec: str, sink) -> Source:
    """Build a source from "kind[:args]" (see the module docstring)."""
    kind, _, rest = spec.partition(":")
    if kind in ("", "off", "none"):
        return OffSource(sink)
    if kind == "kiwi":
        host, _, port = rest.partition(":")
        return KiwiSource(sink, host or DEFAULT_KIWI[0], int(port or DEFAULT_KIWI[1]))
    if kind == "file":
        path, *opts = rest.split(",")
        kw = dict(o.split("=", 1) for o in opts)
        return FileSource(sink, path, float(kw["centre"]) if "centre" in kw else None,
                          int(kw.get("rate", 12000)))
    if kind == "sdrconnect":
        host, _, port = rest.partition(":")
        return SdrConnectSource(sink, host or "127.0.0.1", int(port or 5454))
    raise ValueError(f"unknown source '{spec}' (kiwi:HOST[:PORT], file:PATH, sdrconnect, off)")


# The SIDX KiwiSDR on North Uist: 8 channels, usually idle, SNR 27 dB, no time limits, and
# it admits non-browser clients (ext_api=4). Chosen from rx.linkfanel.net on 22 Nov 2026
# among the Scottish Kiwis; GM4RDX, the first choice, sets ext_api=0 and so drops every
# client but its web page after 10 s. Any public Kiwi that allows API clients works.
DEFAULT_KIWI = ("22791.proxy.kiwisdr.com", 8073)
