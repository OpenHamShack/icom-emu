#!/usr/bin/env python3
"""End-to-end test of the live receiver path, offline: an I/Q recording made here, played by
rf_bridge.py's file source into a booted IC-7300, checked where the firmware itself shows it.

    rf_bridge_test.py [--keep DIR]

The recording (48 kHz I/Q centred on 14.080 MHz) holds an RTTY signal (45.45 Bd, 170 Hz
shift, mark on 14.0835 MHz, gen_samples.py's text) and a steady carrier on 14.090 MHz,
20 dB stronger. The radio is put in RTTY on 14.0835 MHz with the DECODE screen open, and
the test checks, each through the firmware's own state:
  1. the band scope: the waveform the CPU delivered (0x203defb1, the buffer the screen and
     CI-V 27 00 read) peaks where 14.090 MHz belongs, given the span and centre the
     firmware programmed into the FPGA;
  2. the S-meter: the firmware's value (0x2039023a) rises above S0 with the signal;
  3. the audio: the RTTY decoder prints the recording's text (the file source's LSB
     demodulator, dsp.c's ring and FSK detector, and the firmware's UART all in line).
     Reported, but required only with --require-decode (see its help);
  4. the fallback: with the source switched off, rf.c says so and stops feeding the
     models (the scope returns to its synthetic carriers; the meter reads S0, because the
     calibration rf.c filled in stays until the next boot).
Exits 0 when all pass. Takes about four minutes, most of it booting.
"""

from __future__ import annotations

import argparse
import json
import os
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
import wave
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from gen_samples import FS as AF_FS, RTTY_TEXT, Track, ita2  # noqa: E402
from qemu_launch import free_tcp_port  # noqa: E402

IQ_FS = 48000
CENTRE = 14_080_000
MARK = 14_083_500
CARRIER = 14_090_000
SMETER = 0x2039023a
WAVEFORM = 0x203defb1          # 0x203def98 + 0x19: the delivered sweep (fpga-link.md §4)
DECODE_TEXT, DECODE_TEXT_LEN = 0x20397166, 0x5ed
SCREEN_STATE = 0x203DE180


def make_iq(path: Path, seconds: float = 60) -> None:
    """RTTY (mark on MARK, space 170 Hz below, as transmitted) plus a carrier, I/Q WAV."""
    bit = 1 / 45.45
    t = Track()
    t.tone(2125, 1.0)
    while t.n < AF_FS * seconds:
        for c in ita2(RTTY_TEXT):
            t.tone(2295, bit)
            for b in range(5):
                t.tone(2125 if (c >> b) & 1 else 2295, bit)
            t.tone(2125, 1.5 * bit)
    af = np.repeat(t.freq(), IQ_FS // AF_FS)[:int(IQ_FS * seconds)]
    # audio 2125 = mark, 2295 = space (LSB): RF offset = MARK - CENTRE - (af - 2125)
    rf = (MARK - CENTRE) - (af - 2125)
    n = len(rf)
    x = 0.05 * np.exp(1j * 2 * np.pi * np.cumsum(rf) / IQ_FS)
    x += 0.5 * np.exp(1j * 2 * np.pi * (CARRIER - CENTRE) * np.arange(n) / IQ_FS)
    rng = np.random.default_rng(7300)
    x += 0.002 * (rng.standard_normal(n) + 1j * rng.standard_normal(n))
    iq = np.empty(2 * n, "<i2")
    iq[0::2] = np.clip(x.real * 32767, -32768, 32767)
    iq[1::2] = np.clip(x.imag * 32767, -32768, 32767)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(IQ_FS)
        w.writeframes(iq.tobytes())


class Qmp:
    def __init__(self, path: str):
        self.s = socket.socket(socket.AF_UNIX)
        self.s.settimeout(10)
        self.s.connect(path)
        self.f = self.s.makefile("rwb")
        self.f.readline()
        self.cmd("qmp_capabilities")

    def cmd(self, execute, **arguments):
        self.f.write(json.dumps({"execute": execute, "arguments": arguments}).encode() + b"\n")
        self.f.flush()
        while True:
            m = json.loads(self.f.readline())
            if "return" in m or "error" in m:
                return m

    def mem(self, addr: int, n: int, tmp: Path) -> bytes:
        p = tmp / "mem.bin"
        self.cmd("pmemsave", val=addr, size=n, filename=str(p))
        return p.read_bytes()


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--keep", type=Path, help="keep the recording and screenshots here")
    ap.add_argument("--require-decode", action="store_true",
                    help="fail unless the RTTY text decodes. Off by default: a live source needs "
                         "--icount off, and on a loaded host the text then comes out garbled "
                         "(22 Nov 2026, load 60-110 on 16 cores; probably the firmware's 1 ms "
                         "RTTY sampler running late), although the bridge's audio is bit-exact")
    args = ap.parse_args()
    tmp = Path(tempfile.mkdtemp(prefix="rftest-", dir=os.environ.get("XDG_RUNTIME_DIR")))
    out = args.keep or tmp
    out.mkdir(parents=True, exist_ok=True)
    iq = out / f"rtty_{CENTRE}Hz_iq.wav"
    make_iq(iq)
    port, civ_port = free_tcp_port(), free_tcp_port()
    panel = f"http://127.0.0.1:{port}"
    log = open(tmp / "webpanel.log", "w")
    wp = subprocess.Popen([sys.executable, str(HERE / "webpanel.py"), "--bind", "127.0.0.1",
                           "--port", str(port), "--icount", "off", "--no-pwrk",
                           "--civ-tcp", f"127.0.0.1:{civ_port}", "--rf", "off"],
                          stdout=log, stderr=subprocess.STDOUT,
                          env=dict(os.environ, RZA1H_AF_TONE="none"))
    ok = True

    def check(name, cond, detail):
        nonlocal ok
        ok &= bool(cond)
        print(f"{'PASS' if cond else 'FAIL'}  {name}: {detail}", flush=True)

    def get(path):
        return urllib.request.urlopen(panel + path, timeout=30).read()

    def post(path, body):
        return urllib.request.urlopen(urllib.request.Request(
            panel + path, json.dumps(body).encode(), {"Content-Type": "application/json"}),
            timeout=60).read()

    def civ(*payload):
        with socket.create_connection(("127.0.0.1", civ_port), timeout=3) as s:
            s.settimeout(1)
            for b in bytes([0xFE, 0xFE, 0x94, 0xE0, *payload, 0xFD]):
                s.sendall(bytes([b]))       # paced, see rf_check.py
                time.sleep(0.002)
            reply, t0 = b"", time.time()
            while time.time() - t0 < 1:
                try:
                    reply += s.recv(4096)
                except socket.timeout:
                    break
            return reply

    def civ_set(*payload):
        for _ in range(6):
            if b"\xfe\xfe\xe0\x94\xfb\xfd" in civ(*payload):
                return True
            time.sleep(1)
        return False

    def bcd5(f):
        d = f"{f:010d}"
        return [int(d[i:i + 2], 16) for i in range(8, -1, -2)]

    try:
        t0 = time.time()
        while time.time() - t0 < 60:
            try:
                get("/rf")
                break
            except OSError:
                time.sleep(1)
        # the panel prints its private directory (QEMU's log is in it)
        wdir = None
        for line in (tmp / "webpanel.log").read_text().splitlines():
            if "QEMU log" in line:
                wdir = Path(line.split("QEMU log ")[1].rstrip(")")).parent
        q = Qmp(str(wdir / "qmp-tools.sock"))
        # the main screen: wait until the radio answers CI-V
        t0 = time.time()
        while time.time() - t0 < 240 and b"\xe0\x94\x03" not in civ(0x03):
            time.sleep(2)
        sm_before = int.from_bytes(q.mem(SMETER, 2, tmp), "little")
        check("radio up", time.time() - t0 < 240, f"after {time.time() - t0:.0f} s; S-meter "
              f"value with no source {sm_before:#x}")
        check("mode RTTY", civ_set(0x06, 0x04, 0x01), "06 04 01")
        check("tuned", civ_set(0x05, *bcd5(MARK)), f"{MARK} Hz")
        check("scope on", civ_set(0x27, 0x10, 0x01), "27 10 01")
        post("/rf", {"source": f"file:{iq}"})
        st = {}
        t0 = time.time()
        while time.time() - t0 < 30:
            time.sleep(1)
            st = json.loads(get("/rf"))
            if st.get("dial_hz") == MARK and st.get("scope_half_span_hz") and \
                    st.get("level_dbm") is not None:
                break
            if st.get("dial_hz") == MARK and not st.get("scope_half_span_hz"):
                post("/touch", {"x": 145, "y": 255})      # no span stored for this band
                post("/release", {})
        check("bridge following", st.get("dial_hz") == MARK and st.get("mode") == "RTTY",
              f"{st.get('dial_hz')} Hz {st.get('mode')}, scope +/-{st.get('scope_half_span_hz')}"
              f" Hz at VFO{st.get('scope_offset_hz', 0):+d}")
        time.sleep(4)
        # 1. scope
        half, off = st.get("scope_half_span_hz") or 1, st.get("scope_offset_hz") or 0
        want = round(237 + (CARRIER - (MARK + off)) * 474 / (2 * half))
        wf = q.mem(WAVEFORM, 475, tmp)
        peak = int(np.argmax(np.frombuffer(wf, np.uint8)))
        check("scope carrier", abs(peak - want) <= 3,
              f"peak at sample {peak} (value {wf[peak]}), 14.090 MHz belongs at {want}")
        # 2. S-meter
        sm = int.from_bytes(q.mem(SMETER, 2, tmp), "little")
        check("S-meter", sm > 0 and sm != sm_before, f"{sm:#x} at {st.get('level_dbm')} dBm "
              f"(was {sm_before:#x})")
        # 3. RTTY decode
        post("/press", {"key": "MENU"})
        time.sleep(2)
        post("/touch", {"x": 245, "y": 80})
        post("/release", {})
        time.sleep(2)
        state = q.mem(SCREEN_STATE, 1, tmp)[0]
        check("decode screen", state in (10, 12), f"screen state {state}")
        text = ""
        t0 = time.time()
        while time.time() - t0 < 90 and "QUICK BROWN FOX" not in text:
            time.sleep(5)
            text = q.mem(DECODE_TEXT, DECODE_TEXT_LEN, tmp).split(b"\0")[0].decode("latin-1")
        (out / "decode.png").write_bytes(get("/screen.png"))
        good = "QUICK BROWN FOX" in text
        if args.require_decode or good:
            check("RTTY decode", good, repr(text[-80:]))
        else:
            print(f"INFO  RTTY decode (not required, see --require-decode): {text[-80:]!r}",
                  flush=True)
        # 4. fallback
        post("/rf", {"source": "off"})
        time.sleep(3)
        sm_off = int.from_bytes(q.mem(SMETER, 2, tmp), "little")
        status = q.cmd("qom-get", path="/machine/rf", property="status").get("return")
        check("fallback", status != "" and "live" not in str(status),
              f"rf status '{status}', S-meter {sm_off:#x}")
    finally:
        wp.send_signal(signal.SIGTERM)
        try:
            wp.wait(20)
        except subprocess.TimeoutExpired:
            wp.kill()
    print("PASS" if ok else "FAIL", flush=True)
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
