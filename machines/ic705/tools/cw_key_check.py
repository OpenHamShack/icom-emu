#!/usr/bin/env python3
"""Key a short CW sequence through the IC-705's KEY jack and check TX/Po.

Stock 705E140, blank settings EEPROM. Selects CW and Straight through the front
panel, then checks BK-IN off, manual PTT, semi and full break-in, and SSB after CW.
Screens and a JSON record go under --out (default private/ic705/runs/cw-key).
QMP uses stdio and fpctl uses local FIFOs, so no network/socket binding is needed.
No firmware writes or RAM pokes: HMP reads only observe the E140 TX/meter state.

SPDX-License-Identifier: GPL-2.0-or-later
"""
from __future__ import annotations

import argparse
import json
import os
import re
import select
import subprocess
import tempfile
import time
from pathlib import Path

from PIL import Image

import probe_boot


class StdioQmp(probe_boot.Qmp):
    def __init__(self, proc):
        class Duplex:
            def write(self, data):
                return proc.stdin.write(data)

            def flush(self):
                proc.stdin.flush()

            def readline(self):
                if not select.select([proc.stdout], [], [], 60)[0]:
                    raise TimeoutError("QMP stalled")
                return proc.stdout.readline()

        self.f = Duplex()
        self._read()
        self.cmd("qmp_capabilities")


class PipeFpctl:
    def __init__(self, path):
        self.tx = open(str(path) + ".in", "w", buffering=1)
        self.rx = open(str(path) + ".out", "r")

    def cmd(self, line):
        self.tx.write(line + "\n")
        if not select.select([self.rx], [], [], 60)[0]:
            raise TimeoutError(f"fpctl stalled: {line}")
        reply = self.rx.readline().strip()
        if not reply.startswith("ok"):
            raise AssertionError(f"{line}: {reply}")
        return reply

    def close(self):
        self.tx.close()
        self.rx.close()


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", type=Path, default=probe_boot.PRIVATE / "runs" / "cw-key")
    a = ap.parse_args()
    a.out.mkdir(parents=True, exist_ok=True)
    records = []
    with tempfile.TemporaryDirectory(prefix="ic705-cw-") as tmp:
        pipe = Path(tmp) / "fpctl"
        for suffix in (".in", ".out"):
            os.mkfifo(str(pipe) + suffix)
        qemu = next(p for p in probe_boot.QEMU_CANDIDATES if p.exists())
        cmd = [str(qemu), "-M", "icom-ic705", "-display", "none",
               "-kernel", str(probe_boot.PRIVATE / "flash.bin"),
               "-serial", "none", "-monitor", "none", "-qmp", "stdio",
               "-chardev", f"pipe,id=fpctl,path={pipe}", *probe_boot.board_args()]
        env = {**os.environ, "RZA1H_DEBUG": "dspfpga"}
        with open(a.out / "dspfpga.log", "w") as log:
            proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                    stderr=log, env=env, bufsize=0)
            fp = None
            try:
                q = StdioQmp(proc)

                def vms():
                    return q.cmd("qom-get", path="/machine", property="vclock-ms")["return"]

                def hold(ms):
                    end, deadline = vms() + ms, time.monotonic() + 120
                    while vms() < end:
                        if time.monotonic() >= deadline:
                            raise TimeoutError("guest clock stalled")
                        time.sleep(0.01)

                def set_key(down):
                    result = q.cmd("qom-set", path="/machine", property="key", value=down)
                    assert "error" not in result, result
                    assert q.cmd("qom-get", path="/machine", property="key")["return"] == down
                    # The KEY tip really reaches the analog input; EKEY stays idle high.
                    assert q.cmd("qom-get", path="/machine/soc/adc", property="ch4")["return"] == (0 if down else 960)

                def memory(addr, size):
                    raw = q.hmp(f"xp /{size}bx 0x{addr:x}")
                    return bytes(int(n, 16) for n in re.findall(r"0x([0-9a-fA-F]{2})\b", raw))

                def state(name, tx, power, shot=True, within=0):
                    # Allow the firmware's break-in switching and RF tail, bounded
                    # in guest time. Observe the sampled/debounced contact as well
                    # as RF: a lost DSP write must not look like a missed ADC edge.
                    start = vms()
                    end = start + within
                    down = q.cmd("qom-get", path="/machine", property="key")["return"]
                    while True:
                        actual_tx = bool(memory(0x203806f4, 1)[0] & 0x80)
                        forl = q.cmd("qom-get", path="/machine/soc/adc", property="ch2")["return"]
                        meter = int.from_bytes(memory(0x203e1e76, 2), "little")
                        sample = int.from_bytes(memory(0x203e1e80, 2), "little")
                        contact = memory(0x20380490, 1)[0]
                        input_ok = sample == (0 if down else 960) and contact == int(down)
                        ok = (input_ok and actual_tx == tx and
                              ((forl > 250 and meter > 250) if power else
                               (forl == 0 and meter == 0)))
                        if ok or vms() >= end:
                            break
                        time.sleep(0.005)
                    row = dict(name=name, vms=vms(), elapsed_ms=vms() - start,
                               tx=actual_tx, forl=forl, meter=meter, key=down,
                               sample=sample, contact=contact,
                               command=memory(0x204987c0, 4).hex(),
                               sent=memory(0x2049882c, 4).hex())
                    records.append(row)
                    print(json.dumps(row), flush=True)
                    assert input_ok, row
                    assert actual_tx == tx, row
                    assert (forl > 250) if power else (forl == 0), row
                    assert (meter > 250) if power else (meter == 0), row
                    if shot:
                        ppm = a.out / f"{name}.ppm"
                        q.cmd("screendump", filename=str(ppm.resolve()))
                        with Image.open(ppm) as im:
                            im.save(a.out / f"{name}.png")
                        ppm.unlink()

                hold(15000)
                fp = PipeFpctl(pipe)
                assert "KEY" in fp.cmd("list").split("keys=", 1)[1].split(" encoders=", 1)[0].split(",")

                def tap(x, y):
                    fp.cmd(f"tap {x} {y}")
                    hold(400)

                def press(key):
                    fp.cmd(f"press {key}")
                    hold(600)

                # MODE -> CW. MENU -> KEYER -> EDIT/SET -> CW-KEY SET -> page 2 -> Straight.
                tap(40, 38)
                tap(145, 190)
                press("MENU")
                tap(235, 80)
                tap(425, 192)
                tap(155, 175)
                for _ in range(4):
                    tap(449, 160)
                tap(220, 170)
                tap(125, 55)
                for _ in range(4):
                    press("EXIT")
                assert memory(0x203eb0fe, 1) == b"\x00", "KEY TYPE is not Straight"
                state("cw-idle", False, False)
                set_key(True)
                hold(400)
                state("bkin-off-key-down", False, False)
                set_key(False)
                hold(300)

                fp.cmd("ptt 1")
                hold(500)
                state("ptt-key-up", True, False)
                set_key(True)
                state("ptt-key-down", True, True, within=400)
                set_key(False)
                state("ptt-key-released", True, False, within=200)
                fp.cmd("ptt 0")
                hold(1000)
                state("ptt-released", False, False)

                press("VOX_BK_IN")
                assert memory(0x203e84c6, 1) == b"\x01", "semi BK-IN not selected"
                # Short CW sequence: E T E, all timings on the guest clock.
                for i, duration in enumerate((180, 540, 180), 1):
                    fp.cmd("key KEY 1")
                    t0 = vms()
                    state(f"semi-{i}-down", True, True, within=duration - 20)
                    hold(max(0, duration - (vms() - t0)))
                    fp.cmd("key KEY 0")
                    # The carrier stops during the firmware's semi break-in hang.
                    state(f"semi-{i}-gap", True, False, within=250)
                hold(1200)
                state("semi-rx", False, False)

                press("VOX_BK_IN")
                assert memory(0x203e84c6, 1) == b"\x02", "full BK-IN not selected"
                set_key(True)
                state("full-down", True, True, within=300)
                set_key(False)
                hold(300)
                state("full-rx", False, False)

                # Leaving CW must restore the existing voice PA behavior.
                tap(40, 38)
                tap(50, 190)
                fp.cmd("ptt 1")
                hold(600)
                state("ssb-ptt", True, True)
                fp.cmd("ptt 0")
                hold(1000)
                state("ssb-rx", False, False)
                print(f"PASS: CW KEY, PTT and break-in; screens/trace in {a.out}", flush=True)
            finally:
                # Always release before shutting down, including failed assertions.
                if proc.poll() is None:
                    try:
                        q.cmd("qom-set", path="/machine", property="key", value=False)
                        q.cmd("qom-set", path="/machine", property="ptt", value=False)
                        q.cmd("quit")
                    except (OSError, TimeoutError):
                        pass
                    finally:
                        if proc.poll() is None:
                            proc.kill()
                proc.wait()
                if fp:
                    fp.close()
                (a.out / "states.json").write_text(json.dumps(records, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
