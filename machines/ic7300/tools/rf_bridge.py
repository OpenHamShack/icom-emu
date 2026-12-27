#!/usr/bin/env python3
"""Feed the emulated IC-7300 a real receiver, tuned wherever the radio is tuned.

    rf_bridge.py --rf-socket SOCK --civ HOST:PORT [--source kiwi:HOST[:PORT] | file:IQ.wav |
                 sdrconnect | off] [--civ-addr 0x94] [--status-file F] [--activity-file F]

The machine side is rf.c (QEMU `-chardev socket,id=rf,path=SOCK,server=on -M
rf-chardev=rf`); webpanel.py's --rf starts both ends. This process:

  - follows the radio over CI-V through civ_hub.py's TCP port: the dial (03, and the 00
    broadcasts the radio sends when CI-V transceive is on, the factory default) and the
    mode and filter (04 / 01). Transceive makes a dial turn arrive within a frame; the slow
    poll (20 s) is there for a radio with transceive off. It never sends anything but those
    two queries: this is a listener on a bus other programs share, and on the emulated
    single-wire bus a query that meets another program's command jams both.
  - follows the band scope through rf.c's own reports (the span and centre offset the
    firmware sends the FPGA), so it asks the receiver for exactly the window shown;
  - tunes the source (rf_sources.py) and streams its audio, signal level and spectrum into
    QEMU in rf.c's framing. With --dsp on (the default) and a source that can give I/Q
    (SDRconnect, a KiwiSDR in IQ mode, an I/Q file), the audio is not the receiver's: the
    bridge demodulates the I/Q itself with rf_dsp.py, at the filter, PBT, AGC, NB, NR and
    notch settings the firmware has sent the DSP (rf.c's "dsp" lines), so the radio's DSP
    controls change what is heard as they do on the radio. The VFO goes over on every change, so the scope re-maps the
    spectrum it already has at once and only the newly exposed edge waits for the source.

Leaving a shared receiver alone: when nothing is using the emulator for --idle-minutes
(nobody on the speaker stream, scope off, and the activity file, which webpanel.py touches
on every page request, untouched), the source is stopped and the emulator falls back to its
synthetic signals. Any use brings it back.

Receive only: nothing here can transmit, and the sources are receivers.
"""

from __future__ import annotations

import argparse
import json
import os
import signal
import socket
import struct
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from civ_hub import parse_hostport  # noqa: E402
from rf_sources import CIV_MODES, FILTER_HZ, Plan, make_source, plan_for  # noqa: E402

try:
    import numpy as np
    from rf_dsp import FS as DSP_FS, DspSettings, IfDsp, latency  # noqa: E402
except ImportError:      # no numpy/scipy: receiver audio only, as before rf_dsp.py
    IfDsp = None

CTRL = 0xE0   # our CI-V address (the usual controller address)


def frame(kind: bytes, payload: bytes) -> bytes:
    """One rf.c frame: "RF", type, 0, u32 length, payload."""
    return b"RF" + kind + b"\0" + struct.pack("<I", len(payload)) + payload


def bcd_freq(b: bytes) -> int:
    """CI-V frequency: 5 bytes BCD, least significant pair first."""
    f = 0
    for x in reversed(b):
        f = f * 100 + (x >> 4) * 10 + (x & 15)
    return f


class QemuLink:
    """rf.c's socket: frames out, "scope"/"status" lines in."""

    def __init__(self, path: str, on_line):
        self.path, self.on_line = path, on_line
        self.sock: socket.socket | None = None
        self.wlock = threading.Lock()
        threading.Thread(target=self._run, daemon=True, name="qemu-rf").start()

    def send(self, data: bytes) -> None:
        s = self.sock
        if not s:
            return
        try:
            with self.wlock:
                s.sendall(data)
        except OSError:
            self.sock = None

    def _run(self) -> None:
        while True:
            try:
                s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                s.connect(self.path)
            except OSError:
                time.sleep(0.5)
                continue
            self.sock = s
            buf = b""
            try:
                while True:
                    d = s.recv(4096)
                    if not d:
                        break
                    buf += d
                    while b"\n" in buf:
                        line, buf = buf.split(b"\n", 1)
                        self.on_line(line.decode(errors="replace"))
            except OSError:
                pass
            self.sock = None
            self.on_line("disconnected")
            time.sleep(0.5)


class Bridge:
    def __init__(self, args):
        self.args = args
        self.civ_addr = args.civ_addr
        self.dial = 0
        self.mode = "USB"
        self.fil = 1
        self.offset = 0          # FPGA reg1-3: scope centre relative to the VFO
        self.half = 0            # FPGA reg4-5: half span
        self.listening = False
        self.scope_sweeps = 0
        self.lock = threading.RLock()
        self.source = None
        self.spec = args.source
        self.state = "starting"
        self.receiver_status = ""
        self.level_dbm = None
        self.last_level_t = 0.0
        self.stats = {"audio_bytes": 0, "spectra": 0}
        self.floor_dbm = None    # smoothed noise floor, dBm per bin (see _track_floor)
        self.floor_bin = 0.0
        self.ref_sent = None
        self.idle_since = time.monotonic()
        self.parked = False
        self.tune_t = None       # monotonic time of the last retune, for the latency figure
        self.latency_ms = None
        # The IF DSP (rf_dsp.py): sources look at wants_iq and send I/Q instead of audio.
        self.wants_iq = bool(IfDsp) and args.dsp == "on"
        self.dsp = IfDsp() if self.wants_iq else None
        self.dsp_from_radio = False      # True once rf.c has sent a "dsp" line
        self.dsp_line = ""
        self.iq_pending: list = []
        self.iq_pending_n = 0
        self.dsp_cpu = 0.0               # seconds of CPU per second of I/Q, smoothed
        self.qemu = QemuLink(args.rf_socket, self._qemu_line)

    # --- the sink the source pushes into ---------------------------------------------
    def audio(self, pcm: bytes, rate: int) -> None:
        self.stats["audio_bytes"] += len(pcm)
        self.qemu.send(frame(b"A", struct.pack("<I", rate) + pcm))

    def iq(self, x, fs: float, centre_hz: float, level_cal_db: float | None = None) -> None:
        """I/Q from the source (complex64, any block size) -> the radio's audio.

        Gathered to at least 20 ms before each pass, so a source that delivers many small
        frames (SDRconnect sends a few ms at a time) doesn't pay numpy's per-call cost each
        time. level_cal_db: dBm of a full-scale carrier, for sources whose level comes from
        the I/Q (a file); None leaves the S-meter to the source."""
        self.iq_pending.append(x)
        self.iq_pending_n += len(x)
        if self.iq_pending_n < 0.02 * fs:
            return
        block = np.concatenate(self.iq_pending) if len(self.iq_pending) > 1 else self.iq_pending[0]
        self.iq_pending, self.iq_pending_n = [], 0
        if not self.dial:
            return
        t0 = time.process_time()
        a = self.dsp.process(block, fs, centre_hz, self.dial)
        self.dsp_cpu += 0.05 * ((time.process_time() - t0) / (len(block) / fs) - self.dsp_cpu)
        if len(a):
            pcm = (np.clip(a, -1, 1) * 32767).astype("<i2").tobytes()
            self.audio(pcm, DSP_FS)
        if level_cal_db is not None:
            self.level(self.dsp.level_dbfs + level_cal_db)

    def _dsp_defaults(self) -> None:
        """Until the firmware's own settings arrive (an older emulator binary sends none),
        the DSP follows CI-V's mode and filter number at the radio's default widths."""
        if not self.dsp or self.dsp_from_radio:
            return
        width = FILTER_HZ.get(self.mode, FILTER_HZ["USB"])[max(0, min(2, self.fil - 1))]
        p = plan_for(self.dial or 14_000_000, self.mode, width)
        lo, hi = sorted((abs(p.lo), abs(p.hi)))
        if self.mode in ("AM", "FM"):
            lo, hi = -width / 2, width / 2
        self.dsp.settings = DspSettings(mode=self.mode, lo=lo, hi=hi)

    def level(self, dbm: float) -> None:
        self.level_dbm = dbm
        self.qemu.send(frame(b"L", struct.pack("<i", round(dbm * 10))))

    def spectrum(self, start_hz: float, bin_hz: float, dbm: list) -> None:
        self.stats["spectra"] += 1
        if dbm:
            self._track_floor(bin_hz, sorted(dbm)[len(dbm) // 5])
        if self.stats["spectra"] % 1000 == 1 and dbm:
            self.log(f"spectrum: {len(dbm)} bins of {bin_hz:.1f} Hz from "
                     f"{start_hz / 1e6:.6f} MHz; floor {self.floor_dbm:.1f}, "
                     f"peak {max(dbm):.1f} dBm/bin")
        if self.tune_t is not None and self.half:
            centre = self.dial + self.offset
            end_hz = start_hz + bin_hz * len(dbm)
            if start_hz <= centre - self.half and end_hz >= centre + self.half:
                self.latency_ms = round((time.monotonic() - self.tune_t) * 1000)
                self.tune_t = None
                self.log(f"scope covered {self.latency_ms} ms after the retune")
        vals = [max(-32768, min(32767, round(v * 10))) for v in dbm]
        self.qemu.send(frame(b"S", struct.pack(f"<ddI{len(vals)}h", start_hz, bin_hz,
                                               len(vals), *vals)))

    def _track_floor(self, bin_hz: float, floor: float) -> None:
        """Keep the band's noise floor 10 dB above the bottom of the scope.

        A source gives absolute dBm per bin, and per-bin noise falls 3 dB each time the
        bins halve (a KiwiSDR zooms in powers of two), while a carrier's stays put. A fixed
        reference would push the floor off the bottom at narrow spans and up the screen at
        wide ones; the radio's own scope keeps it near the bottom at every span, so the
        reference follows the floor (20th percentile of each spectrum, smoothed over about
        2 s, and reset when the bin width changes). Signals keep their real height above
        the noise: 0.5 dB per count, so a carrier 60 dB up reaches the top at ref 0 dB.
        --ref-dbm fixes it instead."""
        if self.args.ref_dbm is not None:
            return
        if self.floor_dbm is None or abs(bin_hz - self.floor_bin) > 0.01 * bin_hz:
            self.floor_dbm, self.floor_bin = floor, bin_hz
        else:
            self.floor_dbm += 0.05 * (floor - self.floor_dbm)
        ref = round(self.floor_dbm - 10, 1)
        if self.ref_sent is None or abs(ref - self.ref_sent) >= 0.5:
            self.ref_sent = ref
            self.qemu.send(frame(b"R", struct.pack("<d", ref)))

    def status(self, text: str) -> None:
        self.receiver_status = text
        self.log(text)

    # ---------------------------------------------------------------------------------
    def log(self, msg: str) -> None:
        print(f"{time.strftime('%H:%M:%S')} rf: {msg}", flush=True)

    def write_status(self) -> None:
        if not self.args.status_file:
            return
        st = {"source": self.spec, "state": self.state, "receiver": self.receiver_status,
              "dial_hz": self.dial, "mode": self.mode, "filter": self.fil,
              "level_dbm": None if self.level_dbm is None else round(self.level_dbm, 1),
              "scope_offset_hz": self.offset, "scope_half_span_hz": self.half,
              "tune_to_scope_ms": self.latency_ms, "parked": self.parked}
        if self.dsp:
            st["dsp"] = {"from_radio": self.dsp_from_radio, "line": self.dsp_line,
                         "cpu_pct": round(100 * self.dsp_cpu, 1),
                         "latency_ms": round(latency(self.dsp).total_ms, 1)}
        tmp = self.args.status_file + ".tmp"
        with open(tmp, "w") as f:
            json.dump(st, f)
        os.replace(tmp, self.args.status_file)

    def start_source(self) -> None:
        with self.lock:
            self.source = make_source(self.spec, self)
            self.source.start()
            self.state = "running" if self.source.kind != "off" else "off"
            self._retune(force=True)

    def stop_source(self) -> None:
        with self.lock:
            if self.source:
                self.source.stop()
                self.source = None
            self.qemu.send(frame(b"O", b""))

    def _retune(self, force: bool = False) -> None:
        src = self.source
        if not src or not self.dial:
            return
        width = FILTER_HZ.get(self.mode, FILTER_HZ["USB"])[max(0, min(2, self.fil - 1))]
        plan = plan_for(self.dial, self.mode, width)
        if force or plan != src.plan:
            src.tune(plan)
        half = self.half or 25000
        src.spectrum(self.dial + self.offset, 2 * half)

    def _set_radio(self, dial: int | None = None, mode: str | None = None,
                   fil: int | None = None) -> None:
        with self.lock:
            changed = False
            if dial is not None and dial != self.dial:
                self.dial, changed = dial, True
                self.tune_t, self.latency_ms = time.monotonic(), None
                self.qemu.send(frame(b"V", struct.pack("<d", float(dial))))
            if mode is not None and mode != self.mode:
                self.mode, changed = mode, True
            if fil is not None and fil != self.fil:
                self.fil, changed = fil, True
            if changed:
                self.log(f"radio: {self.dial / 1e6:.6f} MHz {self.mode} FIL{self.fil}")
                self._dsp_defaults()
                self._retune()

    def _qemu_line(self, line: str) -> None:
        kw = dict(p.split("=", 1) for p in line.split()[1:] if "=" in p)
        if line.startswith("scope"):
            with self.lock:
                off, half = int(kw.get("offset", 0)), int(kw.get("half", 0))
                if (off, half) != (self.offset, self.half):
                    self.offset, self.half = off, half
                    self.log(f"scope: centre VFO{off:+d} Hz, span +/-{half} Hz")
                    self.tune_t = time.monotonic()
                    self._retune()
        elif line.startswith("dsp ") and self.dsp:
            with self.lock:
                if line != self.dsp_line:
                    self.dsp.settings = DspSettings.from_kv(kw, self.dsp.settings)
                    self.dsp_from_radio = True
                    self.dsp_line = line
                    self.log(f"radio DSP: {line[4:]}")
        elif line.startswith("status"):
            self.listening = kw.get("listening") == "1"
            self.scope_sweeps = int(kw.get("scope", 0))
        elif line == "disconnected":
            self.log("emulator socket closed")
        if line.startswith("scope") and self.dial:
            # the first line after a (re)connect: rf.c may have missed what was sent
            # before the socket was up, so say it again
            self.qemu.send(frame(b"V", struct.pack("<d", float(self.dial))))
            self.ref_sent = None
        if line.startswith("scope") and self.args.ref_dbm is not None:
            self.qemu.send(frame(b"R", struct.pack("<d", self.args.ref_dbm)))

    # --- CI-V ----------------------------------------------------------------------------
    def civ_loop(self) -> None:
        host, port = parse_hostport(self.args.civ)
        while True:
            try:
                s = socket.create_connection((host, port), timeout=5)
            except OSError:
                time.sleep(1)
                continue
            self.log(f"CI-V: connected to {host}:{port}")
            s.settimeout(0.1)
            buf, last_poll, n = b"", 0.0, 0
            try:
                while True:
                    # One query at a time, alternating, three rounds at connect and then once per
                    # --poll: the radio's transceive broadcasts carry every change at once,
                    # and anything sent here can collide with another program's command on
                    # the single-wire bus (the radio jams both with FC, or answers NG), so
                    # the poll is only a slow fallback for a radio with transceive off.
                    now = time.monotonic()
                    if now - last_poll >= (0.5 if n < 6 else self.args.poll / 2):
                        last_poll, n = now, n + 1
                        s.sendall(bytes([0xFE, 0xFE, self.civ_addr, CTRL, (0x03, 0x04)[n & 1],
                                         0xFD]))
                    try:
                        d = s.recv(4096)
                        if not d:
                            break
                        buf += d
                    except socket.timeout:
                        pass
                    while True:
                        a = buf.find(b"\xfe\xfe")
                        if a < 0:
                            # the bus echo arrives a byte at a time: keep a lone trailing
                            # FE, it may be half of the next preamble
                            buf = buf[-1:] if buf.endswith(b"\xfe") else b""
                            break
                        e = buf.find(b"\xfd", a)
                        if e < 0:
                            buf = buf[a:]
                            break
                        self._civ_frame(buf[a + 2:e])
                        buf = buf[e + 1:]
            except OSError:
                pass
            s.close()
            self.log("CI-V: disconnected")
            time.sleep(1)

    def _civ_frame(self, f: bytes) -> None:
        # [to][from][cmd][data]: answers to us, or the radio's own broadcasts (to 00)
        if len(f) < 3 or f[1] != self.civ_addr or f[0] not in (CTRL, 0x00):
            return
        cmd, data = f[2], f[3:]
        if cmd in (0x00, 0x03) and len(data) >= 5:
            self._set_radio(dial=bcd_freq(data[:5]))
        elif cmd in (0x01, 0x04) and len(data) >= 1:
            self._set_radio(mode=CIV_MODES.get(data[0], self.mode),
                            fil=data[1] if len(data) > 1 else None)

    # --- the idle rule ---------------------------------------------------------------------
    def in_use(self) -> bool:
        if self.listening or self.scope_sweeps:
            return True
        af = self.args.activity_file
        if af:
            try:
                return time.time() - os.stat(af).st_mtime < 60
            except OSError:
                return False
        return False

    def housekeeping(self) -> None:
        while True:
            time.sleep(1)
            now = time.monotonic()
            if self.in_use():
                self.idle_since = now
                if self.parked:
                    self.parked = False
                    self.log("in use again: restarting the source")
                    self.start_source()
            elif not self.parked and self.args.idle_minutes > 0 and \
                    now - self.idle_since > 60 * self.args.idle_minutes:
                self.parked = True
                self.log(f"nothing has used the emulator for {self.args.idle_minutes} min: "
                         "letting go of the receiver")
                self.stop_source()
                self.state = "parked (idle)"
            self.write_status()


class BridgeProcess:
    """rf_bridge.py as a child of another tool (webpanel.py): start, switch source, stop.

    A process rather than a thread so a stuck network read can always be killed, and so a
    source switch is a clean restart that can't leak a socket to a public receiver."""

    def __init__(self, rf_socket: str, civ: str, workdir: Path):
        self.rf_socket, self.civ = rf_socket, civ
        self.status_file = str(workdir / "rf-status.json")
        self.activity_file = str(workdir / "rf-activity")
        self.log_path = workdir / "rf-bridge.log"
        self.proc = None
        self.spec = "off"
        Path(self.activity_file).touch()

    def start(self, spec: str) -> None:
        self.stop()
        self.spec = spec or "off"
        if self.spec == "off":
            return
        import subprocess
        self.proc = subprocess.Popen(
            [sys.executable, str(Path(__file__).resolve()), "--rf-socket", self.rf_socket,
             "--civ", self.civ, "--source", self.spec, "--status-file", self.status_file,
             "--activity-file", self.activity_file],
            stdin=subprocess.DEVNULL, stdout=open(self.log_path, "a"), stderr=subprocess.STDOUT)

    def stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(5)
            except Exception:
                self.proc.kill()
        self.proc = None
        Path(self.status_file).unlink(missing_ok=True)

    def touch(self) -> None:
        try:
            os.utime(self.activity_file)
        except OSError:
            pass

    def status(self) -> dict:
        try:
            with open(self.status_file) as f:
                st = json.load(f)
        except (OSError, ValueError):
            st = {"source": self.spec, "state": "off" if self.spec == "off" else "starting"}
        st["presets"] = PRESETS
        return st


# What a source picker offers (webpanel.py's GET /rf).
PRESETS = [
    {"label": "Off", "source": "off"},
    {"label": "KiwiSDR SIDX (North Uist)", "source": "kiwi:22791.proxy.kiwisdr.com:8073"},
    {"label": "KiwiSDR M9PSY (Dalgety Bay; time limits)", "source": "kiwi:44.31.241.13:8073"},
    {"label": "KiwiSDR GM8XBZ (Argyll)", "source": "kiwi:argyllsdr.ddns.net:8073"},
    {"label": "SDRplay on the workstation (SDRconnect)", "source": "sdrconnect"},
]


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--rf-socket", required=True, help="rf.c's chardev socket (QEMU listens)")
    ap.add_argument("--civ", required=True, help="civ_hub.py's TCP port, HOST:PORT")
    ap.add_argument("--source", default="kiwi:", help="kiwi:HOST[:PORT] (default: SIDX, North Uist), "
                    "file:IQ.wav[,centre=HZ], sdrconnect[:HOST:PORT], off")
    ap.add_argument("--civ-addr", type=lambda v: int(v, 0), default=0x94)
    ap.add_argument("--poll", type=float, default=20.0,
                    help="CI-V fallback poll interval, s (transceive does the real work)")
    ap.add_argument("--ref-dbm", type=float, help="dBm at the bottom of the scope (default -120)")
    ap.add_argument("--idle-minutes", type=float, default=10)
    ap.add_argument("--dsp", choices=("on", "off"), default="on",
                    help="on: demodulate the source's I/Q here at the radio's DSP settings "
                         "(rf_dsp.py); off: play the receiver's own audio")
    ap.add_argument("--status-file", help="write a JSON status here once a second")
    ap.add_argument("--activity-file", help="a file whose mtime says someone is using the "
                    "emulator (webpanel.py touches it on page requests)")
    args = ap.parse_args()

    br = Bridge(args)

    def bye(*_):
        br.stop_source()
        br.state = "stopped"
        br.write_status()
        time.sleep(0.2)
        os._exit(0)

    signal.signal(signal.SIGTERM, bye)
    signal.signal(signal.SIGINT, bye)
    threading.Thread(target=br.civ_loop, daemon=True, name="civ").start()
    br.start_source()
    br.housekeeping()


if __name__ == "__main__":
    main()
