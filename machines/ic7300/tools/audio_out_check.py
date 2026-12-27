#!/usr/bin/env python3
"""Check the machine's speaker output (-M audio-chardev) against the stimulus file behind it.

Built 2026-11-21 with the speaker output (machines/ic7300/hw/dsp.c, "The speaker"). Boots the
emulator (PWRK-hold boot, like audio_stimulus_check.py) with FILE looped on the af source and
the audio chardev on a private socket, listens for --seconds, then checks the capture:

  - pitch and timing: every --window of the capture is cross-correlated with the file
    resampled to 48 kHz. Each window's best normalized correlation (ncc) should be near 1 (the
    fake DSP's 0.01 FS noise floor costs a little on quiet passages) and the offsets it lands
    at should advance by exactly the window length: a stream that ran at the wrong rate, or
    lost or repeated samples, shows as an offset slope other than 1.0 or a jump.
  - level: capture / file amplitude, which is the AF gain (AF pot 0x80 by default: 0.251).
  - drift: 48 kHz samples received against wall time, i.e. how fast virtual time runs.

--pcm CAPTURE analyses a capture made elsewhere instead (e.g. curl of webpanel's /audio.pcm),
with --wall S the wall time it took, for the drift figure.

--beep KEY checks the key beep instead: no RX audio at all (af tone none, no file), KEY pressed
once a second through the front panel, and each burst in the capture measured. The beep is the
DSP's own tone generator (opcode 0x43; it never crosses the CPU's audio link), so this checks
that the speaker models it: a burst per press, at the commanded 1000 Hz.

Usage: audio_out_check.py FILE [--seconds 10] [--wait 40] [--af HEX] [--icount off|SPEC]
       audio_out_check.py FILE --pcm CAPTURE [--wall S]
       audio_out_check.py --beep MENU [--seconds 10]
Exit status 0 when the worst window's ncc >= 0.9 and the offset slope is within 0.1% (with
--beep: a 1000 +/- 20 Hz burst for every press).
"""

from __future__ import annotations

import argparse
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from math import gcd
from pathlib import Path

import numpy as np
from scipy.signal import fftconvolve, resample_poly

sys.path.insert(0, str(Path(__file__).resolve().parent))
from audio_stimulus_check import load_pcm  # noqa: E402
from bench_boot import Qmp  # noqa: E402
from fp import KEYS, FrontPanel  # noqa: E402
from qemu_launch import QEMU, FLASH, HERE, DEFAULT_ICOUNT  # noqa: E402
from vdc5_framebuffer_peek import GPIO_PATH  # noqa: E402

RATE = 48000


def capture(args, env_extra: dict) -> tuple[np.ndarray, float, dict]:
    """Boot, wait, then read --seconds of speaker output (pressing --beep's key once a second).
    Returns (pcm, wall seconds, info)."""
    tmp = Path(tempfile.mkdtemp(prefix="audioout", dir=os.environ.get("XDG_RUNTIME_DIR")))
    qsock, asock, fsock = tmp / "q.sock", tmp / "audio.sock", tmp / "fp.sock"
    env = dict(os.environ, RZA1H_DEBUG="ssif", **env_extra)
    cmd = [str(QEMU), "-M", "icom-ic7300", "-display", "none", "-kernel", str(FLASH),
           "-serial", "none", "-monitor", "none",
           "-M", f"eeprom-image={HERE / 'riic2_eeprom_pwrk_test.img'}",
           "-qmp", f"unix:{qsock},server,nowait",
           "-chardev", f"socket,id=fpctl,path={fsock},server=on,wait=off",
           "-chardev", f"socket,id=audio,path={asock},server=on,wait=off",
           "-M", "audio-chardev=audio"]
    if args.icount != "off":
        cmd += ["-icount", args.icount]
    log = open(tmp / "qemu.log", "w")
    proc = subprocess.Popen(cmd, env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=log)
    info = {}
    try:
        time.sleep(0.5)
        q = Qmp(str(qsock))
        t0 = time.time()
        while time.time() - t0 < 30 and q.pc() != 0x20029B18:
            time.sleep(0.05)
        q.cmd("qom-set", path=GPIO_PATH, property="pwrk-pressed", value=True)
        time.sleep(args.wait)
        fp = FrontPanel(str(fsock))
        if args.af is not None:
            fp.raw(f"w 1e {args.af:02x}")
            time.sleep(1)
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.connect(str(asock))
        s.settimeout(0.05)
        buf = bytearray()
        t0 = time.monotonic()
        held, presses = False, 0
        while (now := time.monotonic() - t0) < args.seconds:
            if args.beep and not held and now >= presses + 0.5:
                fp.raw("bit {:x} {} 1".format(*KEYS[args.beep]))
                held, presses = True, presses + 1
            elif held and now >= presses - 0.5 + 0.15:
                fp.raw("bit {:x} {} 0".format(*KEYS[args.beep]))
                held = False
            try:
                buf += s.recv(65536)
            except socket.timeout:
                pass
        wall = time.monotonic() - t0
        info["presses"] = presses
        s.close()
        for prop in ("audio-samples", "audio-dropped", "af-status"):
            info[prop] = q.cmd("qom-get", path="/machine/dsp", property=prop).get("return")
    finally:
        proc.terminate()
        proc.wait(timeout=10)
        log.close()
        shutil.rmtree(tmp, ignore_errors=True)
    n = len(buf) // 2 * 2
    return np.frombuffer(bytes(buf[:n]), "<i2").astype(float) / 32768, wall, info


def analyse(ref: np.ndarray, pcm: np.ndarray, window: float) -> tuple[float, float, list]:
    """Per-window best ncc against the looped reference; returns (worst ncc, slope, rows)."""
    w = int(window * RATE)
    loop = np.concatenate([ref, ref[:w]])          # the file loops, so a window may wrap
    energy = np.sqrt(np.maximum(fftconvolve(loop ** 2, np.ones(w), "valid"), 1e-12))
    rows = []
    for k in range(len(pcm) // w):
        blk = pcm[k * w:(k + 1) * w]
        if np.sqrt(np.mean(blk ** 2)) < 0.005:
            rows.append((k, None, None, None))
            continue
        xc = fftconvolve(loop, blk[::-1], "valid")
        ncc = xc / (energy * np.linalg.norm(blk))
        i = int(np.argmax(ncc))
        rows.append((k, float(ncc[i]), i, float(np.linalg.norm(blk) / energy[i])))
    good = [r for r in rows if r[1] is not None]
    worst = min((r[1] for r in good), default=0.0)
    # offsets, unwrapped across the loop point, against capture position
    offs = np.unwrap(np.array([r[2] for r in good], float) * 2 * np.pi / len(ref))
    offs *= len(ref) / (2 * np.pi)
    pos = np.array([r[0] * w for r in good], float)
    slope = float(np.polyfit(pos, offs, 1)[0]) if len(good) > 2 else float("nan")
    return worst, slope, rows


def beeps(pcm: np.ndarray) -> list[tuple[float, float, float, float]]:
    """The bursts in a capture: (start s, length s, peak frequency Hz, rms)."""
    env = np.sqrt(fftconvolve(pcm ** 2, np.ones(240) / 240, "same").clip(0))   # 5 ms rms
    on = env > 0.01
    edges = np.flatnonzero(np.diff(on.astype(int)))
    if on[0]:
        edges = np.concatenate([[0], edges])
    if on[-1]:
        edges = np.concatenate([edges, [len(pcm) - 1]])
    out = []
    for a, b in zip(edges[::2], edges[1::2]):
        seg = pcm[a:b]
        if len(seg) < 480:
            continue
        spec = np.abs(np.fft.rfft(seg * np.hanning(len(seg)), 1 << 16))
        out.append((a / RATE, len(seg) / RATE, np.argmax(spec) * RATE / (1 << 16),
                    float(np.sqrt(np.mean(seg ** 2)))))
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("file", type=Path, nargs="?")
    ap.add_argument("--beep", choices=sorted(KEYS), metavar="KEY",
                    help="check the key beep: press KEY once a second, no RX audio")
    ap.add_argument("--seconds", type=float, default=10.0)
    ap.add_argument("--wait", type=float, default=40.0, help="wall s after PWRK before listening")
    ap.add_argument("--af", type=lambda v: int(v, 0), help="set the AF pot first (0..255)")
    ap.add_argument("--window", type=float, default=0.5)
    ap.add_argument("--icount", default=DEFAULT_ICOUNT, help="'off' or a -icount spec")
    ap.add_argument("--pcm", type=Path, help="analyse this s16le 48 kHz capture instead")
    ap.add_argument("--wall", type=float, help="with --pcm: wall seconds the capture took")
    args = ap.parse_args()

    if args.beep:
        pcm, wall, info = capture(args, {"RZA1H_AF_TONE": "none"})
        print(f"captured {len(pcm) / RATE:.2f} s of virtual time in {wall:.2f} s wall, "
              f"{info['presses']} presses of {args.beep}")
        found = beeps(pcm)
        for t, n, hz, rms in found:
            print(f"  burst at {t:6.3f} s: {n * 1000:5.0f} ms, {hz:6.1f} Hz, rms {rms:.3f}")
        ok = len(found) >= info["presses"] - 1 and all(abs(b[2] - 1000) < 20 for b in found)
        print(f"RESULT {len(found)} bursts for {info['presses']} presses: {'ok' if ok else 'FAIL'}")
        sys.exit(0 if ok and found else 1)
    if args.file is None:
        ap.error("FILE is required (or --beep KEY)")
    src, rate = load_pcm(args.file)
    g = gcd(rate, RATE)
    ref = resample_poly(src, RATE // g, rate // g)
    if args.pcm:
        pcm = np.frombuffer(args.pcm.read_bytes()[: args.pcm.stat().st_size // 2 * 2],
                            "<i2").astype(float) / 32768
        wall, info = args.wall, {}
    else:
        pcm, wall, info = capture(args, {"RZA1H_AF_FILE": f"{args.file.resolve()},loop"})
    secs = len(pcm) / RATE
    print(f"captured {len(pcm)} samples = {secs:.2f} s of virtual time"
          + (f" in {wall:.2f} s wall: virtual/wall {secs / wall:.3f}" if wall else ""))
    for k, v in info.items():
        print(f"  {k}: {v}")
    worst, slope, rows = analyse(ref, pcm, args.window)
    for k, ncc, i, ratio in rows:
        if ncc is None:
            print(f"  window {k:3d}: quiet")
        else:
            print(f"  window {k:3d}: ncc {ncc:.4f} at {i / RATE:8.3f} s, level {ratio:.3f}")
    ratios = [r[3] for r in rows if r[3] is not None]
    print(f"RESULT worst ncc {worst:.4f}, offset slope {slope:.5f}, "
          f"median level {np.median(ratios) if ratios else 0:.3f}")
    sys.exit(0 if worst >= 0.9 and abs(slope - 1) < 1e-3 else 1)


if __name__ == "__main__":
    main()
