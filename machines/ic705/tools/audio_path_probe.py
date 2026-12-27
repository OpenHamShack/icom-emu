#!/usr/bin/env python3
"""What the main CPU does with receive audio, per mode: inject tones, read them back.

Why: SQ6EMM issue #6 asks for a flat FM data path. On the IC-705 the FM demodulator,
de-emphasis and audio filters run in the IF DSP (ADSP-21478), which this emulator does not
run: the machine's "af" source stands in for what the DSP puts on DCX_REC (SSIF0 left). So
the question the emulator can answer is the main CPU's share: does it filter, scale or
gate that audio differently in FM, FM-D or SSB, and does it send anything back to the DSP
on SSIF while receiving. This boots the radio, selects each mode by touch, plays tones at
fixed levels, and for each one freezes the VM and reads the CPU's receive ring
(0x204014A2: 8 blocks of 36 int16, write index +0x240, read index +0x241; the writer is
0x200ff8b8) plus the audio model's "tx-peak". It also records the IF-DSP command words the
mode change sent (RZA1H_DEBUG=dspfpga), which is where FM vs FM-D would differ if at all.

    audio_path_probe.py [--flash PATH] [--boot-ms 45000] [--modes SSB,FM,FM-D]
                        [--tones 300,1000,3000,6000] [--level 0.25]

Results and screenshots go to private/ic705/runs/<stamp>/ (they show firmware screens).
A tap still misses now and then; a mode whose "DSP words" line lacks its 0x22 word, or whose
mode-*.png shows the wrong mode, did not change.
"""

from __future__ import annotations

import argparse
import math
import os
import re
import subprocess
import time
from pathlib import Path

import probe_boot

RING = 0x204014A2
RING_BLOCKS, BLOCK_SAMPLES = 8, 36
# Touch targets on the 480x272 screen (stock and SQ6EMM v14 draw the same MODE menu).
MODE_ICON = (40, 38)
MENU = {"SSB": (52, 190), "AM": (330, 190), "FM": (52, 226), "DATA": (330, 226)}


class Run:
    def __init__(self, flash: Path, run: Path):
        qemu = next(p for p in probe_boot.QEMU_CANDIDATES if p.exists())
        self.run = run
        sock = run / "qmp.sock"
        cmd = [str(qemu), "-M", "icom-ic705", "-display", "none", "-kernel", str(flash),
               "-serial", "none", "-monitor", "none", "-qmp", f"unix:{sock},server,nowait",
               *probe_boot.board_args()]
        env = dict(os.environ, RZA1H_DEBUG="dspfpga")
        self.log = run / "qemu.log"
        self.proc = subprocess.Popen(
            ["systemd-run", "--user", "--scope", "-q", "-p", "MemoryMax=8G", *cmd],
            stdout=open(self.log, "w"), stderr=subprocess.STDOUT, env=env)
        self.q = probe_boot.Qmp(sock)

    def set(self, path, prop, value):
        return self.q.cmd("qom-set", path=path, property=prop, value=value)

    def vclock_ms(self) -> int:
        return int(self.q.cmd("qom-get", path="/machine", property="vclock-ms")["return"])

    def wait(self, ms: int, cap_s: float = 600) -> None:
        """Wait for ms of guest time. Every delay here is in emulated time: under -icount and
        a busy host, wall-clock waits made taps miss and boots look unfinished."""
        end, deadline = self.vclock_ms() + ms, time.time() + cap_s
        while self.vclock_ms() < end and time.time() < deadline:
            time.sleep(0.05)

    def tap(self, xy, settle_ms=1500):
        self.set("/machine/touch", "x", xy[0])
        self.set("/machine/touch", "y", xy[1])
        self.set("/machine/touch", "pressed", True)
        self.wait(150)
        self.set("/machine/touch", "pressed", False)
        self.wait(settle_ms)

    def shot(self, name):
        ppm = self.run / f"{name}.ppm"
        self.q.cmd("screendump", filename=str(ppm))
        subprocess.run(["convert", str(ppm), str(ppm.with_suffix(".png"))], check=False)
        ppm.unlink(missing_ok=True)

    def dsp_words(self) -> list[str]:
        """Command words logged since the last call, without the idle polls."""
        lines = self.log.read_text(errors="replace").splitlines()
        new, self._seen = lines[getattr(self, "_seen", 0):], len(lines)
        return [l.split()[-1] for l in new if "dspfpga" in l and not l.endswith("80000000")]

    def ring(self) -> list[int]:
        """The ring oldest-first, read with the VM stopped so it is one consistent snapshot."""
        self.q.cmd("stop")
        try:
            raw = self.q.hmp(f"xp /{RING_BLOCKS * BLOCK_SAMPLES}hx {RING:#x}")
            idx = self.q.hmp(f"xp /2bx {RING + 0x240:#x}")
        finally:
            self.q.cmd("cont")
        vals = [int(v, 16) for v in re.findall(r"0x([0-9a-f]{4})\b", raw.split(":", 1)[1]
                                                 if ":" in raw else raw)]
        vals = [v - 0x10000 if v & 0x8000 else v for v in vals][:RING_BLOCKS * BLOCK_SAMPLES]
        w = int(re.findall(r"0x([0-9a-f]{2})", idx.split(":", 1)[1])[0], 16) % RING_BLOCKS
        order = [(w + k) % RING_BLOCKS for k in range(RING_BLOCKS)]
        return [s for b in order for s in vals[b * BLOCK_SAMPLES:(b + 1) * BLOCK_SAMPLES]]

    def close(self):
        try:
            self.q.cmd("quit")
        except OSError:
            pass
        time.sleep(0.5)
        if self.proc.poll() is None:
            self.proc.kill()


def sine_fit(block: list[int], hz: float) -> tuple[float, float]:
    """Least-squares a*sin + b*cos + c at a known frequency over one block: (amplitude,
    residual RMS). Per block, because consecutive ring blocks need not be contiguous in
    time, and a fit works on less than one cycle, where counting zero crossings cannot."""
    w = 2 * math.pi * hz / 48000
    rows = [(math.sin(w * i), math.cos(w * i), 1.0) for i in range(len(block))]
    # Normal equations, 3x3, solved by Cramer's rule.
    m = [[sum(r[i] * r[j] for r in rows) for j in range(3)] for i in range(3)]
    v = [sum(r[i] * y for r, y in zip(rows, block)) for i in range(3)]

    def det(a):
        return (a[0][0] * (a[1][1] * a[2][2] - a[1][2] * a[2][1])
                - a[0][1] * (a[1][0] * a[2][2] - a[1][2] * a[2][0])
                + a[0][2] * (a[1][0] * a[2][1] - a[1][1] * a[2][0]))
    d = det(m)
    if abs(d) < 1e-9:
        return 0.0, 0.0
    coef = []
    for k in range(3):
        mk = [row[:] for row in m]
        for i in range(3):
            mk[i][k] = v[i]
        coef.append(det(mk) / d)
    res = [y - sum(c * x for c, x in zip(coef, r)) for r, y in zip(rows, block)]
    return math.hypot(coef[0], coef[1]), math.sqrt(sum(e * e for e in res) / len(res))


def describe(samples: list[int], hz: float | None = None) -> str:
    """Peak and RMS of a ring snapshot; with hz, the per-block sine-fit amplitude (median)
    and the worst block's residual, i.e. how much of the audio is not that tone."""
    if not samples:
        return "no data"
    peak = max(abs(s) for s in samples)
    rms = math.sqrt(sum(s * s for s in samples) / len(samples))
    text = f"peak {peak:6d} rms {rms:8.1f}"
    if hz:
        fits = [sine_fit(samples[k:k + BLOCK_SAMPLES], hz)
                for k in range(0, len(samples), BLOCK_SAMPLES)]
        amps = sorted(f[0] for f in fits)
        text += (f" fit@{hz:.0f}Hz amp {amps[len(amps) // 2]:7.0f}"
                 f" worst residual {max(f[1] for f in fits):6.0f}")
    return text


def select_mode(r: Run, mode: str) -> None:
    """SSB/AM/FM by the MODE menu; "-D" toggles DATA afterwards (each tap re-opens the menu).
    The SSB tile toggles USB and LSB, so which sideband results depends on the last one."""
    base, data = mode.removesuffix("-D"), mode.endswith("-D")
    r.tap(MODE_ICON)
    r.tap(MENU[base])
    if data:
        r.tap(MODE_ICON)
        r.tap(MENU["DATA"])


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--flash", type=Path, default=probe_boot.PRIVATE / "flash.bin")
    ap.add_argument("--boot-ms", type=int, default=45000,
                    help="emulated ms before driving the UI (v14 shows splash screens until ~35 s)")
    ap.add_argument("--modes", default="SSB,FM,FM-D")
    ap.add_argument("--tones", default="300,1000,3000,6000")
    ap.add_argument("--level", type=float, default=0.25)
    a = ap.parse_args()
    run = probe_boot.PRIVATE / "runs" / time.strftime("%Y%m%d-%H%M%S")
    run.mkdir(parents=True)
    r = Run(a.flash, run)
    out = []
    try:
        # Let go of POWER after 3 s, as a person would. The machine holds it from power-on,
        # and SQ6EMM's loader reads a held key as "boot the other slot": a 3 s PMCCNTR poll
        # and a 10 s wait for release, very slow under -icount. Stock boots either way.
        r.wait(1000)
        r.set("/machine", "pwrk-pressed", False)
        r.wait(a.boot_ms)
        r.shot("boot")
        r.dsp_words()
        for mode in a.modes.split(","):
            r.set("/machine/audio", "af", "off")
            select_mode(r, mode)
            r.shot(f"mode-{mode}")
            out.append(f"== {mode}: DSP words {' '.join(r.dsp_words()) or '(none)'}")
            r.q.cmd("qom-get", path="/machine/audio", property="tx-peak")
            for hz in [int(t) for t in a.tones.split(",")]:
                r.set("/machine/audio", "af", f"tone:{hz}:{a.level}")
                r.wait(300)
                tx = r.q.cmd("qom-get", path="/machine/audio", property="tx-peak")
                out.append(f"  tone {hz:5d} Hz x{a.level}: ring {describe(r.ring(), hz)}"
                           f"  (full-scale tone = {int(a.level * 32767)});"
                           f" SSIF tx-peak {tx.get('return')}")
            r.set("/machine/audio", "af", "off")
            r.wait(300)
            r.q.cmd("qom-get", path="/machine/audio", property="tx-peak")
            out.append(f"  silence: ring {describe(r.ring())}")
    finally:
        r.close()
    text = "\n".join(out)
    (run / "audio_path.txt").write_text(text + "\n")
    print(text)
    print(f"run dir: {run}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
