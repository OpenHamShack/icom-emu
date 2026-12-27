#!/usr/bin/env python3
"""Check IC-705 speaker transport and traced control words, entirely in QEMU.

Uses FIFO chardevs and QMP stdio, so no socket binding or systemd is needed.
Turns knob-af on its GPIO pins; CI-V reads the firmware's AF level independently
and sets squelch. Checks traced AF commands, pitch, silence, 48 kHz timing, file/band sources,
TX mute and bounded nonblocking output with a stalled reader. Firmware traces,
PCM and screenshots go under private/ or --out, never into the source tree.

The DSP amplitude law is unresolved. Default invocation exits 2; --transport-only
explicitly limits the check to transport/control behaviour, without amplitude certification.

    emu/.venv/bin/python3 machines/ic705/tools/audio_out_check.py --transport-only [--out DIR]
"""
from __future__ import annotations

import argparse
import csv
import os
import select
import subprocess
import threading
import time
import wave
from pathlib import Path

import numpy as np

import civ_check
import probe_boot
from standby_check import Qmp

RATE = 48000


class Capture:
    """Drain continuously; a measurement starts with fresh samples after settling."""

    def __init__(self, fd):
        self.fd = fd
        self.lock = threading.Condition()
        self.buf = bytearray()
        self.stopped = threading.Event()
        self.paused = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _run(self):
        while not self.stopped.is_set():
            if self.paused.is_set():
                self.stopped.wait(0.01)
                continue
            if not select.select([self.fd], [], [], 0.05)[0]:
                continue
            data = os.read(self.fd, 65536)
            if data:
                with self.lock:
                    self.buf += data
                    # Retain an even number of bytes, including a possible partial sample.
                    if len(self.buf) > RATE * 4:
                        del self.buf[:RATE * 2]
                    self.lock.notify_all()

    def record(self):
        size = RATE // 5 * 2       # 200 ms, 200 cycles at 1 kHz
        deadline = time.monotonic() + 30
        with self.lock:
            # Keep any half sample received at the end of a read.
            self.buf = self.buf[len(self.buf) & ~1:]
            while len(self.buf) < size:
                left = deadline - time.monotonic()
                if left <= 0:
                    raise TimeoutError("speaker stream stalled")
                self.lock.wait(left)
            return np.frombuffer(bytes(self.buf[:size]), dtype="<i2").astype(float)

    def close(self):
        self.stopped.set()
        self.thread.join(timeout=2)
        os.close(self.fd)


def rms(pcm):
    return float(np.sqrt(np.mean(pcm * pcm)))


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", type=Path)
    ap.add_argument("--secs", type=float, default=900, help="total wall-clock timeout")
    ap.add_argument("--transport-only", action="store_true",
                    help="test control words/transport; do not certify the unknown DSP gain law")
    a = ap.parse_args()
    if not a.transport_only:
        print("UNRESOLVED: DSP AF amplitude law; see machines/ic705/notes/af-gain.md. "
              "Use --transport-only for control/transport checks.")
        return 2
    fixture = Path(__file__).resolve().parents[1] / "notes" / "af-gain-705e140.csv"
    with fixture.open() as f:
        # Frozen bus observations, independent of audio.c's amplitude calculation.
        expected_words = {int(r["af"]): int(r["word"], 16) for r in csv.DictReader(f)}
    out = (a.out or probe_boot.PRIVATE / "runs" /
           (time.strftime("%Y%m%d-%H%M%S") + "-audio-out")).resolve()
    out.mkdir(parents=True, exist_ok=True)
    audio, civpath = out / "audio", out / "civ"
    for path in (audio, civpath):
        for suffix in (".in", ".out"):
            os.mkfifo(str(path) + suffix)
    fd = os.open(str(audio) + ".out", os.O_RDONLY | os.O_NONBLOCK)
    qemu = next(p for p in probe_boot.QEMU_CANDIDATES if p.exists())
    cmd = [str(qemu), "-M", "icom-ic705", "-display", "none",
           "-kernel", str(probe_boot.PRIVATE / "flash.bin"), "-serial", "none",
           "-monitor", "none", "-qmp", "stdio", *probe_boot.board_args(),
           "-chardev", f"pipe,id=audio,path={audio}",
           "-chardev", f"pipe,id=civ,path={civpath}"]
    log = open(out / "qemu.log", "w")
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log,
                            env=dict(os.environ, RZA1H_DEBUG="dspfpga"))
    cap, civ = Capture(fd), None
    results = []

    def check(name, ok, detail=""):
        results.append(ok)
        print(f"{'PASS' if ok else 'FAIL'}: {name} {detail}", flush=True)

    try:
        q = Qmp(proc, a.secs)
        civ = civ_check.Civ(civpath, lambda line: None)

        def get(prop):
            return q.cmd("qom-get", path="/machine/audio", property=prop)

        def setprop(path, prop, value):
            q.cmd("qom-set", path=path, property=prop, value=value)

        def wait(ms=400):
            q.until(q.get("vclock-ms") + ms)

        def source(spec):
            setprop("/machine/audio", "af", spec)
            wait()

        def reply(*data):
            return civ.cmd(*data, timeout=10)

        def gain():
            rep = reply(0x14, 0x01)
            assert rep[:2] == b"\x14\x01" and len(rep) == 4, rep.hex()
            return int(rep[2:].hex())   # CI-V BCD, 0..255

        def measure(name):
            pcm = cap.record()
            pcm.astype("<i2").tofile(out / f"{name}.pcm")
            g = gain()
            value = rms(pcm)
            expected_word = expected_words[g]
            check(name + " traced AF index", get("af-gain") == g, f"AF={g}")
            check(name + " traced full AF word", get("af-word") == expected_word,
                  f"expected={expected_word:08x}, RMS={value:.2f} (uncalibrated)")
            if g > 0:
                # Keyed on the firmware's AF, not on the measured level: with no expected
                # amplitude any more, gating on "value > 10" would let a silent stream
                # skip the check and pass. Silence with AF above zero fails here.
                # Fit the requested tone without assuming its starting phase. A repeated,
                # skipped, endian-swapped or wrongly paced stream fails this residual.
                t = np.arange(len(pcm)) * 2 * np.pi * 1000 / RATE
                matrix = np.column_stack((np.sin(t), np.cos(t), np.ones(len(t))))
                coef, *_ = np.linalg.lstsq(matrix, pcm, rcond=None)
                error = rms(pcm - matrix @ coef)
                check(name + " 1 kHz continuity", value > 10 and error < 1,
                      f"RMS={value:.2f}, residual={error:.3f}")
            return value

        q.until(15000)
        q.cmd("screendump", filename=str(out / "boot.ppm"))
        source("tone:1000:0.25")
        check("squelch initially open", reply(0x15, 1) == b"\x15\x01\x01" and get("rx-open"))
        baseline = measure("boot-gain")
        for steps, name in ((3, "gain-up"), (-6, "gain-down"), (30, "gain-max"),
                            (-100, "gain-zero"), (100, "gain-restored")):
            setprop("/machine", "knob-af", steps)
            wait(abs(steps) * 10 + 500)
            value = measure(name)
            if name == "gain-up":
                check("clockwise knob raises level", value > baseline)
            elif name == "gain-down":
                check("counterclockwise knob lowers level", 0 < value < baseline)
            elif name == "gain-zero":
                check("AF zero mutes", gain() == 0 and value == 0)
            elif name == "gain-max":
                check("AF reaches full scale", gain() == 255)
        # Firmware's SQL decision, confirmed by CI-V, must reach the output via RSPI3.
        check("set SQL maximum", reply(0x14, 3, 2, 0x55) == b"\xfb")
        wait()
        check("squelch closes", reply(0x15, 1) == b"\x15\x01\x00" and not get("rx-open"))
        check("closed squelch mutes tone", rms(cap.record()) == 0)
        q.cmd("screendump", filename=str(out / "squelch-closed.ppm"))
        check("set SQL minimum", reply(0x14, 3, 0, 0) == b"\xfb")
        wait()
        check("squelch reopens", reply(0x15, 1) == b"\x15\x01\x01" and get("rx-open"))
        measure("squelch-reopened")
        setprop("/machine", "ptt", True)
        wait(800)
        check("TX mutes receive audio", not get("rx-open") and rms(cap.record()) == 0)
        setprop("/machine", "ptt", False)
        wait(800)
        measure("receive-restored")
        source("off")
        check("off source is silent", rms(cap.record()) == 0)
        wav = out / "tone.wav"
        samples = (np.sin(np.arange(RATE) * 2 * np.pi * 1000 / RATE) * 4096).astype("<i2")
        with wave.open(str(wav), "wb") as f:
            f.setparams((1, 2, RATE, 0, "NONE", "not compressed"))
            f.writeframes(samples.tobytes())
        source(f"file:{wav}")
        measure("file")
        check("tune band carrier", reply(5, *civ_check.bcd_freq(14_104_000)) == b"\xfb")
        source("band")
        measure("band")
        # Count against guest time, independent of host speed or pipe read sizes.
        q.cmd("stop")
        start, count = q.get("vclock-ms"), get("audio-samples")
        q.cmd("cont")
        wait(1000)
        q.cmd("stop")
        elapsed, made = q.get("vclock-ms") - start, get("audio-samples") - count
        q.cmd("cont")
        rate = made * 1000 / elapsed
        check("48 kHz on guest clock", abs(rate - RATE) < RATE * 0.005, f"{rate:.1f} Hz")
        check("reader keeps up without drops", get("audio-dropped") == 0)
        cap.paused.set()
        count = get("audio-dropped")
        wait(1000)
        check("blocked reader does not stall guest", get("audio-dropped") > count)
        cap.paused.clear()
        wait(500)
        measure("after-backpressure")
        check("CI-V still responsive", reply(0x19, 0) == b"\x19\x00\xa4")
        q.cmd("quit")
    finally:
        if civ is not None:
            civ.close()
        if proc.poll() is None:
            proc.terminate()
        proc.wait(timeout=10)
        cap.close()
        log.close()
        for path in (audio, civpath):
            for suffix in (".in", ".out"):
                Path(str(path) + suffix).unlink(missing_ok=True)
    print(f"{sum(results)}/{len(results)} passed; artifacts: {out}")
    print("UNRESOLVED: DSP AF amplitude law; these passes certify control/transport only.")
    return 0 if all(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
