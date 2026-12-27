#!/usr/bin/env python3
"""Check 705E140 scope windows and sweep rates through fpctl, with no RAM writes.

CENTER/SCROLL-C: all eight spans. FIX/SCROLL-F: all four EDGE sets, including
editing No.4 through SCOPE SET. Check the strongest known RF carrier against
both the CPU's published points and the waterfall's pixel columns (3 px).
Also exercise tuning, HOLD, REF, sweep SPEED and Waterfall Speed. Firmware,
screens and traces stay under --out (default private/ic705/runs).

Use python3 scope_check.py --stdio in a sandbox
that forbids Unix sockets. This substitutes stdio QMP and a pipe fpctl chardev;
the firmware and front-panel commands are identical. No USB or network is used.
SPDX-License-Identifier: GPL-2.0-or-later
"""
from __future__ import annotations

import argparse
import json
import os
import struct
import subprocess
import tempfile
import time
from pathlib import Path

from PIL import Image

import probe_boot
from fpctl_check import Fpctl

POINTS = 475
PUBLISHED = 0x203E1BB8
RX = 0x20498EC4
WORDS = 0x20498EEC
SEQ = 0x204994CE
SPANS = (5000, 10000, 20000, 50000, 100000, 200000, 500000, 1000000)
# No.4 is changed using the radio's numeric edge editor, not poked into RAM.
EDGES = ((14000000, 14350000), (14000000, 14100000),
         (14100000, 14350000), (14100000, 14150000))


class Duplex:
    def __init__(self, reader, writer):
        self.reader, self.writer = reader, writer

    def readline(self):
        return self.reader.readline()

    def write(self, data):
        return self.writer.write(data)

    def flush(self):
        return self.writer.flush()


class StdioQmp(probe_boot.Qmp):
    def __init__(self, proc):
        self.f = Duplex(proc.stdout, proc.stdin)
        self._read()
        self.cmd('qmp_capabilities')


class PipeFpctl(Fpctl):
    def __init__(self, reader, writer):
        self.f = Duplex(reader, writer)


class Check:
    def __init__(self, q, fp, out, work):
        self.q, self.fp, self.out, self.work = q, fp, out, work
        self.results = []

    def check(self, name, ok, detail=''):
        print(f"{'PASS' if ok else 'FAIL'}: {name}: {detail}", flush=True)
        self.results.append(dict(name=name, ok=bool(ok), detail=detail))
        if not ok:
            raise AssertionError(name)

    def vms(self):
        return self.q.cmd('qom-get', path='/machine', property='vclock-ms')['return']

    def wait(self, ms):
        target, deadline = self.vms() + ms, time.monotonic() + 600
        while self.vms() < target:
            if time.monotonic() > deadline:
                raise TimeoutError(f'guest did not advance {ms} ms')
            time.sleep(.025)

    def command(self, line, settle=350):
        reply = self.fp.cmd(line)
        if not reply.startswith('ok'):
            raise RuntimeError(f'{line}: {reply}')
        self.wait(settle)

    def tap(self, x, y=253):
        self.command(f'tap {x} {y}')

    def long(self, x, y=253):
        self.command(f'touch {x} {y}', settle=1400)
        self.command('release')

    def key(self, name):
        self.command(f'press {name}', settle=500)

    def mem(self, addr, size):
        path = self.work / 'ram.bin'
        reply = self.q.cmd('pmemsave', val=addr, size=size, filename=str(path))
        if 'error' in reply:
            raise RuntimeError(reply)
        return path.read_bytes()

    def rx(self):
        return int.from_bytes(self.mem(RX, 4), 'little')

    def tune(self, target):
        for _ in range(100):
            delta = target - self.rx()
            if not delta:
                return
            self.command(f'enc MAIN_DIAL {max(-100, min(100, delta // 10))}', settle=500)
        raise RuntimeError(f'dial did not reach {target} Hz')

    def window(self):
        # UI-published midpoint and half-width, before the DSP command builder.
        centre, half = struct.unpack('<II', self.mem(0x203E1BAC, 8))
        return centre - half, centre + half

    def words(self):
        return struct.unpack('<III', self.mem(WORDS, 12))

    def image(self, name):
        path = self.work / 'screen.ppm'
        reply = self.q.cmd('screendump', filename=str(path))
        if 'error' in reply:
            raise RuntimeError(reply)
        im = Image.open(path).convert('RGB')
        im.save(self.out / f'{name}.png')
        return im

    def carrier(self, name, lo, hi, hz=14105000):
        self.wait(900)  # past the settings toast and several complete sweeps
        self.q.cmd('stop')
        try:
            pts = self.mem(PUBLISHED, POINTS)
            words = self.words()
            rx = self.rx()
            im = self.image(name)
        finally:
            self.q.cmd('cont')
        width = hi - lo
        offset = (words[0] & 0xffffff) - (0x1000000 if words[0] & 0x800000 else 0)
        self.check(name + ' CPU window', ((words[1] >> 8) & 0x3ff) * 1000 == width
                   and rx + offset == (lo + hi) // 2,
                   f'{lo}..{hi} Hz, RX {rx}, words ' + ' '.join(f'{w:08x}' for w in words))
        want = 3 + (hz - lo) * (POINTS - 1) / width
        ram_x = 3 + pts.index(max(pts))
        self.check(name + ' published column', abs(ram_x - want) <= 3,
                   f'{hz} Hz: expected {want:.2f}, got {ram_x}, level {max(pts)}')
        # Higher levels progress blue -> cyan -> green -> yellow. Inspect the newest
        # waterfall rows, not the old history left behind by the previous span.
        scores = []
        rx_x = 3 + (rx - lo) * (POINTS - 1) / width
        for x in range(3, 478):
            # RX's green dashed marker is an overlay, not an RF carrier. Only
            # mask it when it is separate from the expected peak. The blue
            # floor has no red/green; ignoring blue also avoids ranking dim
            # noise above a weak cyan carrier.
            if abs(rx_x - want) > 6 and abs(x - rx_x) <= 3:
                scores.append(-1)
            else:
                scores.append(max(2 * r + g for r, g, b in
                                  (im.getpixel((x, y)) for y in range(199, 202))))
        peak = max(scores)
        xs = [x + 3 for x, score in enumerate(scores) if score == peak]
        pixel_x = (min(xs) + max(xs)) / 2
        self.check(name + ' waterfall column', peak > 0 and abs(pixel_x - want) <= 3,
                   f'expected {want:.2f}, got {pixel_x:.2f}')

    def spans(self, mode, centre):
        self.long(145)  # SPAN long selects the smallest span
        for i, width in enumerate(SPANS):
            if i:
                self.tap(145)
            self.carrier(f'{mode}-{width // 1000}k', centre - width // 2,
                         centre + width // 2)

    def rate(self):
        # The CPU advances the upper nibble when a spectrum is converted/published.
        # Sample often enough that fewer than 16 advances can occur between reads.
        previous = self.mem(SEQ, 1)[0] >> 4
        start, count = self.vms(), 0
        while self.vms() - start < 1800:
            self.wait(100)
            current = self.mem(SEQ, 1)[0] >> 4
            count += (current - previous) & 15
            previous = current
        return count * 1000 / (self.vms() - start)

    def type_edge(self, value):
        xy = {'1': (69, 89), '2': (205, 89), '3': (340, 89),
              '4': (69, 141), '5': (205, 141), '6': (340, 141),
              '7': (69, 194), '8': (205, 194), '9': (340, 194),
              '.': (69, 243), '0': (205, 243)}
        for digit in value:
            self.tap(*xy[digit])
        self.tap(443, 194)  # ENT accepts lower, then upper

    def run(self):
        self.wait(15000)
        self.command('hold M.SCOPE', settle=800)
        # 705E140's dial consumer clamps a single sample to 255 counts. Keep each
        # burst smaller, and tune on a 100 Hz boundary (the 0x13 word's resolution).
        self.tune(14102500)
        self.check('initial tuning', self.rx() == 14102500, str(self.rx()))
        self.spans('CENTER', 14104000)

        # REF is a CPU-side raw-to-display offset. The dial may accelerate, so
        # use the CPU's accepted level to calculate the expected sample delta.
        self.tap(50)  # soft-key page 2
        before, words = max(self.mem(PUBLISHED, POINTS)), self.words()
        self.tap(145)  # REF popup; main dial now changes reference level
        self.command('enc MAIN_DIAL 200', settle=800)
        ref = int.from_bytes(self.mem(0x203E1BB6, 2), 'little')
        self.check('REF raises displayed level', ref > 200 and max(self.mem(PUBLISHED, POINTS))
                   == min(160, before + ref // 5 - 40)
                   and self.words() == words and self.rx() == 14102500,
                   f'CPU REF {ref}, peak {before} -> {max(self.mem(PUBLISHED, POINTS))}')
        self.image('ref-raised')
        # A short DEF tap does not reset this firmware's popup. Turn the dial
        # back using small bursts, avoiding acceleration and color saturation.
        for _ in range(40):
            ref = int.from_bytes(self.mem(0x203E1BB6, 2), 'little')
            if ref == 200:
                break
            self.command(f'enc MAIN_DIAL {max(-10, min(10, 2 * (200 - ref)))}', settle=400)
        self.check('REF restored', int.from_bytes(self.mem(0x203E1BB6, 2), 'little') == 200)
        self.tap(145)  # close REF

        rates = []
        rates.append(self.rate())
        for speed in (1, 2):
            self.tap(240)  # SPEED
            self.wait(500)
            self.check(f'sweep SPEED {speed}', (self.words()[1] >> 3) & 3 == speed,
                       f'{self.words()[1]:08x}')
            rates.append(self.rate())
        self.check('sweep SPEED cadence', 1.7 < rates[0] / rates[1] < 2.3
                   and 1.7 < rates[1] / rates[2] < 2.3, str(rates))
        self.tap(240)  # FAST again
        self.tap(50)   # page 1

        # Waterfall Speed lives in SCOPE SET page 3, separate from sweep SPEED.
        self.long(433)
        self.tap(449, 164)
        self.tap(449, 164)
        words, labels = self.words(), []
        for name, y in (('Slow', 55), ('Mid', 117), ('Fast', 180), ('Mid-restored', 117)):
            self.tap(160, 237)
            self.tap(160, y)
            im = self.image('waterfall-' + name)
            labels.append(im.crop((300, 226, 410, 267)).tobytes())
            self.check('Waterfall Speed ' + name, self.words() == words,
                       'no DSP setting change')
        self.check('Waterfall Speed labels differ', len(set(labels[:3])) == 3)

        # Page 4 > Fixed Edges > page 2 > 11..15 MHz > No.4.
        self.tap(449, 164)
        self.tap(160, 237)
        self.tap(449, 164)
        self.tap(160, 117)
        self.tap(160, 237)
        self.type_edge('14.100')
        self.type_edge('14.150')
        self.image('fixed-edge4-editor')
        for _ in range(3):
            self.key('EXIT')
        self.tap(335)  # CENTER -> FIX
        for i, (lo, hi) in enumerate(EDGES):
            if i:
                self.tap(145)
            self.carrier(f'FIX-edge{i + 1}', lo, hi,
                         14088000 if i == 1 else 14105000)
        self.command('enc MAIN_DIAL 100', settle=700)
        self.carrier('FIX-tuned', *EDGES[3])
        self.command('enc MAIN_DIAL -100', settle=700)

        self.long(335)  # FIX -> SCROLL-F, initially the same edited No.4 window
        self.carrier('SCROLL-F-edge4', *EDGES[3])
        for i, (lo, hi) in enumerate(EDGES[:3]):
            self.tap(145)
            if i == 1:  # RX is above No.2's upper edge: scroll by one whole width
                lo, hi = 14100000, 14200000
            self.carrier(f'SCROLL-F-edge{i + 1}', lo, hi)
        self.tap(145)  # back to No.4 (50 kHz)
        self.command('enc MULTI -6', settle=1200)
        self.check('SCROLL-F crossed lower edge', self.rx() < 14100000, str(self.rx()))
        self.carrier('SCROLL-F-scrolled', 14050000, 14100000, 14088000)
        self.command('enc MULTI 10', settle=1200)
        self.carrier('SCROLL-F-returned', *EDGES[3])

        self.long(335)  # SCROLL-F -> FIX
        self.tap(335)   # FIX -> CENTER
        self.long(335)  # CENTER -> SCROLL-C
        # Changing SPAN in SCROLL-C recentres on the receive carrier.
        # Restore the test frequency through the dial before entering SCROLL-C.
        self.long(335)  # SCROLL-C -> CENTER
        self.tune(14103500)
        self.long(335)  # CENTER -> SCROLL-C
        self.spans('SCROLL-C', 14103500)
        self.long(145)
        old_window = self.window()
        self.tune(14092500)
        lo, hi = self.window()
        self.check('SCROLL-C crossed lower edge', (lo, hi) != old_window
                   and lo <= self.rx() <= hi and hi - lo == 5000, str((lo, hi)))
        self.carrier('SCROLL-C-scrolled', lo, hi, 14093500)

        self.tap(240)  # HOLD
        self.wait(500)
        held = self.image('hold').crop((3, 197, 60, 219)).tobytes()
        self.wait(1000)
        self.check('HOLD freezes waterfall',
                   self.image('hold-later').crop((3, 197, 60, 219)).tobytes() == held)
        self.tap(240)
        self.wait(1000)
        self.check('HOLD release resumes waterfall',
                   self.image('hold-released').crop((3, 197, 60, 219)).tobytes() != held)

        self.image('finished')


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--out', type=Path)
    ap.add_argument('--stdio', action='store_true', help='use stdio QMP and pipe fpctl')
    a = ap.parse_args()
    out = (a.out or probe_boot.PRIVATE / 'runs' / time.strftime('scope-%Y%m%d-%H%M%S')).resolve()
    out.mkdir(parents=True, exist_ok=True)
    proc = checker = None
    files = []
    try:
        with tempfile.TemporaryDirectory(prefix='705scope-') as scratch:
            work = Path(scratch)
            args = [str(next(p for p in probe_boot.QEMU_CANDIDATES if p.exists())),
                    '-M', 'icom-ic705', '-display', 'none', '-serial', 'none', '-monitor', 'none',
                    '-kernel', str(probe_boot.PRIVATE / 'flash.bin'), *probe_boot.board_args()]
            if a.stdio:
                for suffix in ('in', 'out'):
                    os.mkfifo(work / f'fp.{suffix}')
                reader = os.fdopen(os.open(work / 'fp.out', os.O_RDWR), 'r')
                writer = os.fdopen(os.open(work / 'fp.in', os.O_RDWR), 'w')
                files.extend((reader, writer))
                args += ['-qmp', 'stdio', '-chardev', f'pipe,id=fpctl,path={work}/fp']
            else:
                args += ['-qmp', f'unix:{work}/q,server,nowait', '-chardev',
                         f'socket,id=fpctl,path={work}/fp,server=on,wait=off']
            with open(out / 'dsp.log', 'w') as log:
                proc = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        stderr=log, env=dict(os.environ, RZA1H_DEBUG='dspfpga'))
                q = StdioQmp(proc) if a.stdio else probe_boot.Qmp(work / 'q')
                fp = PipeFpctl(reader, writer) if a.stdio else Fpctl(work / 'fp')
                checker = Check(q, fp, out, work)
                checker.run()
    except (AssertionError, OSError, RuntimeError, TimeoutError) as exc:
        print(f'FAIL: {exc}', flush=True)
        return 1
    finally:
        if proc is not None:
            proc.kill()
            proc.wait()
        for f in files:
            f.close()
        if checker is not None:
            (out / 'results.json').write_text(json.dumps(checker.results, indent=2) + '\n')
        print(f'Artifacts: {out}', flush=True)
    print(f'PASS: {len(checker.results)} scope checks')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
