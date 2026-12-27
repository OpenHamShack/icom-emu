#!/usr/bin/env python3
"""Show the live receiver working on a running webpanel.py, one frequency at a time.

    rf_check.py --panel http://127.0.0.1:8799 --civ 127.0.0.1:50073 --out shots/rf \\
                14074000:USB 7074000:USB 9410000:AM [--audio-s 8]

For each FREQ:MODE it tunes the radio over CI-V (05/06, as any controller would), waits for
the bridge to report the scope covered, then saves the screen (PNG), the speaker
(GET /audio.pcm, as a WAV) and a line of numbers: the tune-to-scope latency the bridge
measured, the passband level, and the S-meter value the firmware computed (the u16 at
0x2039023a, read over the panel's second QMP socket, qmp-tools.sock). Written to be re-run
whenever the RF path changes, rather than redoing the steps by hand.
"""

from __future__ import annotations

import argparse
import json
import socket
import time
import urllib.request
import wave
from pathlib import Path

MODES = {"LSB": 0, "USB": 1, "AM": 2, "CW": 3, "RTTY": 4, "FM": 5}
SMETER = 0x2039023a   # the firmware's S-meter value (fake_dsp.c, fake_dsp_set_s_level)


def civ(hostport: str, payload: bytes) -> None:
    host, _, port = hostport.rpartition(":")
    with socket.create_connection((host, int(port)), timeout=3) as s:
        # paced like a 9600-baud line: sent in one go, the emulated SCIF sometimes drops a
        # byte under host load (14.074 MHz arriving as 140.74 kHz)
        for b in b"\xfe\xfe\x94\xe0" + payload + b"\xfd":
            s.sendall(bytes([b]))
            time.sleep(0.002)
        time.sleep(0.4)


def bcd5(f: int) -> bytes:
    d = f"{f:010d}"
    return bytes(int(d[i:i + 2], 16) for i in range(8, -1, -2))


def smeter(qmp_path: str) -> int | None:
    try:
        s = socket.socket(socket.AF_UNIX)
        s.settimeout(3)
        s.connect(qmp_path)
        f = s.makefile("rwb")
        f.readline()
        for cmd in ({"execute": "qmp_capabilities"},
                    {"execute": "human-monitor-command",
                     "arguments": {"command-line": f"xp /1hx {SMETER:#x}"}}):
            f.write(json.dumps(cmd).encode() + b"\n")
            f.flush()
            while True:
                m = json.loads(f.readline())
                if "return" in m or "error" in m:
                    break
        s.close()
        return int(m["return"].split(":")[1], 16)
    except (OSError, ValueError, KeyError, IndexError):
        return None


def record(panel: str, seconds: float, path: Path) -> float:
    """Save `seconds` of the speaker; returns its RMS (0..1)."""
    r = urllib.request.urlopen(panel + "/audio.pcm", timeout=10)
    want, data = int(48000 * 2 * seconds), b""
    while len(data) < want:
        chunk = r.read(min(65536, want - len(data)))
        if not chunk:
            break
        data += chunk
    r.close()
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(48000)
        w.writeframes(data)
    import array
    a = array.array("h", data[:len(data) // 2 * 2])
    return (sum(x * x for x in a) / max(len(a), 1)) ** 0.5 / 32768


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--panel", required=True)
    ap.add_argument("--civ", required=True)
    ap.add_argument("--qmp", help="the panel's qmp-tools.sock (for the S-meter value)")
    ap.add_argument("--out", required=True)
    ap.add_argument("--audio-s", type=float, default=8)
    ap.add_argument("points", nargs="+", help="FREQ:MODE, e.g. 14074000:USB")
    args = ap.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    panel = args.panel.rstrip("/")
    civ(args.civ, b"\x27\x10\x01")                              # scope on
    for pt in args.points:
        f, _, mode = pt.partition(":")
        civ(args.civ, b"\x06" + bytes([MODES[mode or "USB"]]))
        time.sleep(1)
        # The emulated CI-V line sometimes loses a byte of a frame that follows another
        # closely (14.074 MHz arriving as 140.74 kHz), so check the dial the bridge saw
        # and send again if it is wrong.
        for _ in range(3):
            civ(args.civ, b"\x05" + bcd5(int(f)))
            t0 = time.time()
            while time.time() - t0 < 3:
                st = json.loads(urllib.request.urlopen(panel + "/rf", timeout=5).read())
                if st.get("dial_hz") == int(f):
                    break
                time.sleep(0.3)
            if st.get("dial_hz") == int(f):
                break
        # The scope span is kept per band, and the emulator's EEPROM has none for most
        # bands: the firmware then programs a span of 0 and the scope shows nothing. A tap
        # on SPAN (as a user would) picks the next span, which sticks for that band.
        for _ in range(8):
            time.sleep(1.5)
            st = json.loads(urllib.request.urlopen(panel + "/rf", timeout=5).read())
            if st.get("scope_half_span_hz"):
                break
            for path, body in (("/touch", {"x": 145, "y": 255}), ("/release", {})):
                urllib.request.urlopen(urllib.request.Request(
                    panel + path, json.dumps(body).encode(),
                    {"Content-Type": "application/json"}), timeout=10).read()
        t0 = time.time()
        st = {}
        while time.time() - t0 < 20:
            st = json.loads(urllib.request.urlopen(panel + "/rf", timeout=5).read())
            if st.get("dial_hz") == int(f) and st.get("tune_to_scope_ms") is not None \
                    and st.get("level_dbm") is not None:
                break
            time.sleep(0.5)
        time.sleep(3)                         # a few waterfall lines
        name = f"{int(f) / 1e3:.0f}kHz-{mode or 'USB'}"
        (out / f"{name}.png").write_bytes(urllib.request.urlopen(panel + "/screen.png").read())
        rms = record(panel, args.audio_s, out / f"{name}.wav")
        st = json.loads(urllib.request.urlopen(panel + "/rf", timeout=5).read())
        sm = smeter(args.qmp) if args.qmp else None
        print(f"{name}: tune->scope {st.get('tune_to_scope_ms')} ms, level "
              f"{st.get('level_dbm')} dBm, S-meter value {sm}, audio RMS {rms:.3f}, "
              f"receiver: {st.get('receiver')}", flush=True)


if __name__ == "__main__":
    main()
