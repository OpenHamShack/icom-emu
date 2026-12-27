#!/usr/bin/env python3
"""Record what the emulated IC-7300 sounds like as its DSP controls change, on a live receiver.

    rf_dsp_live.py --panel http://127.0.0.1:PORT --civ 127.0.0.1:PORT --out DIR
                   [--freq HZ] [--mode USB|LSB|CW|AM] [--secs S] [--only REGEX]

Needs a running webpanel.py with --audio, --civ-tcp and --rf (SDRconnect or a Kiwi), so the
bridge is demodulating the receiver's I/Q with rf_dsp.py. For each step it sends one CI-V
command (receive settings only: frequency, mode, filter, PBT, AGC, NB, NR, notch; nothing
here keys the radio), waits for the DSP line to arrive, records --secs of the speaker
(GET /audio.pcm) to DIR/NN-label.wav, and prints the audio's power in three bands
(below 300 Hz, 300-2700 Hz, above 2700 Hz) plus the bridge's "dsp" line, so each control's
effect is a number as well as a sound. DIR/summary.json has it all.

Takes the radio's CI-V bus only for the commands it sends, one at a time, with retries if
another program's frame collides with one (the radio answers NG or nothing).
"""

from __future__ import annotations

import argparse
import json
import re
import socket
import sys
import time
import urllib.request
import wave
from pathlib import Path

import numpy as np

RADIO, CTRL = 0x94, 0xE0


def bcd(v: int, n: int) -> tuple[int, ...]:
    s = f"{v:0{2 * n}d}"
    return tuple(int(s[i:i + 2], 16) for i in range(0, 2 * n, 2))


def freq_bytes(hz: int) -> tuple[int, ...]:
    s = f"{hz:010d}"
    return tuple(int(s[i:i + 2], 16) for i in range(8, -1, -2))


def steps(freq: int, mode: str) -> list[tuple[str, tuple[int, ...]]]:
    code = {"LSB": 0, "USB": 1, "AM": 2, "CW": 3}[mode]
    s = [("tune", (0x05,) + freq_bytes(freq)), (f"{mode} FIL1", (0x06, code, 1)),
         ("AGC mid", (0x16, 0x12, 2)), ("PBT centre in", (0x14, 0x07, 0x01, 0x28)),
         ("PBT centre out", (0x14, 0x08, 0x01, 0x28)), ("NB off", (0x16, 0x22, 0)),
         ("NR off", (0x16, 0x40, 0)), ("notch off", (0x16, 0x48, 0)),
         ("ANF off", (0x16, 0x41, 0)), ("shape sharp", (0x16, 0x56, 0))]
    rec = [("REC baseline FIL1", None),
           ("FIL2", (0x06, code, 2)), ("REC FIL2", None),
           ("FIL3", (0x06, code, 3)), ("REC FIL3", None),
           ("FIL1", (0x06, code, 1)), ("width 1.2k", (0x1a, 0x03) + bcd(16, 1)),
           ("REC width 1.2k", None), ("width back", (0x1a, 0x03) + bcd(31 if mode != "CW" else 16, 1)),
           ("PBT in 64", (0x14, 0x07) + bcd(64, 2)), ("PBT out 192", (0x14, 0x08) + bcd(192, 2)),
           ("REC PBT narrowed", None),
           ("PBT in 128", (0x14, 0x07, 0x01, 0x28)), ("PBT out 128", (0x14, 0x08, 0x01, 0x28)),
           ("shape soft", (0x16, 0x56, 1)), ("REC soft", None), ("shape sharp", (0x16, 0x56, 0)),
           ("NB on", (0x16, 0x22, 1)), ("NB level 200", (0x14, 0x12) + bcd(200, 2)),
           ("REC NB on", None), ("NB off", (0x16, 0x22, 0)),
           ("NR on", (0x16, 0x40, 1)), ("NR level 12", (0x14, 0x06) + bcd(204, 2)),
           ("REC NR on", None), ("NR off", (0x16, 0x40, 0)),
           ("notch on", (0x16, 0x48, 1)), ("notch 1 kHz", (0x14, 0x0d) + bcd(103, 2)),
           ("notch wide", (0x16, 0x57, 0)), ("REC notch 1 kHz wide", None),
           ("notch off", (0x16, 0x48, 0)),
           ("ANF on", (0x16, 0x41, 1)), ("REC ANF", None), ("ANF off", (0x16, 0x41, 0)),
           ("AGC fast", (0x16, 0x12, 1)), ("REC AGC fast", None),
           ("AGC slow", (0x16, 0x12, 3)), ("REC AGC slow", None), ("AGC mid", (0x16, 0x12, 2)),
           ("REC baseline again", None)]
    return s + rec


class CivTcp:
    def __init__(self, hostport: str):
        h, p = hostport.rsplit(":", 1)
        self.s = socket.create_connection((h, int(p)), timeout=5)
        self.s.settimeout(0.2)

    def cmd(self, payload: tuple[int, ...], tries: int = 5) -> bool:
        assert payload[0] != 0x1C, "this tool never keys the radio"
        frame = bytes((0xFE, 0xFE, RADIO, CTRL) + payload + (0xFD,))
        for _ in range(tries):
            self.s.sendall(frame)
            buf, end = b"", time.monotonic() + 1.0
            while time.monotonic() < end:
                try:
                    buf += self.s.recv(4096)
                except socket.timeout:
                    pass
                if bytes((0xFE, 0xFE, CTRL, RADIO, 0xFB, 0xFD)) in buf:
                    return True
                if bytes((0xFE, 0xFE, CTRL, RADIO, 0xFA, 0xFD)) in buf:
                    break
            time.sleep(0.3)
        return False


def record(panel: str, secs: float) -> np.ndarray:
    n = int(48000 * secs) * 2
    with urllib.request.urlopen(panel + "/audio.pcm", timeout=10) as r:
        r.read(48000)            # skip the first half second: the stream's own start-up
        data = b""
        while len(data) < n:
            d = r.read(min(65536, n - len(data)))
            if not d:
                break
            data += d
    return np.frombuffer(data[:len(data) // 2 * 2], "<i2").astype(np.float32) / 32768


def bands(a: np.ndarray) -> dict:
    if len(a) < 4096:
        return {}
    sp = np.abs(np.fft.rfft(a * np.hanning(len(a)))) ** 2
    fr = np.fft.rfftfreq(len(a), 1 / 48000)
    db = lambda m: round(10 * float(np.log10(sp[m].sum() / len(a) + 1e-20)), 1)  # noqa: E731
    return {"rms_dbfs": round(20 * float(np.log10(np.sqrt(np.mean(a ** 2)) + 1e-9)), 1),
            "lt300": db(fr < 300), "mid": db((fr >= 300) & (fr <= 2700)), "gt2700": db(fr > 2700),
            "at1k": db((fr > 950) & (fr < 1050))}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--panel", required=True)
    ap.add_argument("--civ", required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--freq", type=int, default=7_074_000)
    ap.add_argument("--mode", default="USB")
    ap.add_argument("--secs", type=float, default=6)
    ap.add_argument("--only", help="regex: record only REC steps matching")
    args = ap.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    civ = CivTcp(args.civ)
    out, n = [], 0
    # the receiver first: a recording before it is live is silence, not a measurement
    end = time.monotonic() + 60
    while time.monotonic() < end:
        try:
            if json.load(urllib.request.urlopen(args.panel + "/rf", timeout=5)).get("level_dbm") is not None:
                break
        except Exception:
            pass
        time.sleep(1)
    for label, cmd in steps(args.freq, args.mode):
        if cmd is not None:
            ok = civ.cmd(cmd)
            print(f"   {label}: {'ok' if ok else 'NO ANSWER'}", flush=True)
            continue
        if args.only and not re.search(args.only, label):
            continue
        # the dsp line goes out within 100 ms of the firmware acting, but on a loaded host
        # the firmware can take a second or two to act on a CI-V command; then the AGC settles
        time.sleep(2.5)
        a = record(args.panel, args.secs)
        try:
            rf = json.load(urllib.request.urlopen(args.panel + "/rf", timeout=5))
        except Exception:
            rf = {}
        n += 1
        name = f"{n:02d}-{label[4:].replace(' ', '-')}.wav"
        with wave.open(str(args.out / name), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(48000)
            w.writeframes((np.clip(a, -1, 1) * 32767).astype("<i2").tobytes())
        b = bands(a)
        dsp = (rf.get("dsp") or {})
        out.append({"step": label[4:], "wav": name, **b, "dsp": dsp.get("line", ""),
                    "cpu_pct": dsp.get("cpu_pct"), "level_dbm": rf.get("level_dbm")})
        print(f"{label[4:]:22s} rms {b.get('rms_dbfs')} dBFS  <300 {b.get('lt300')}  "
              f"300-2700 {b.get('mid')}  >2700 {b.get('gt2700')}  1k {b.get('at1k')}  "
              f"S {rf.get('level_dbm')} dBm  cpu {dsp.get('cpu_pct')}%", flush=True)
    (args.out / "summary.json").write_text(json.dumps(out, indent=1))


if __name__ == "__main__":
    sys.exit(main())
