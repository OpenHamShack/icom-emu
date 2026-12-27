#!/usr/bin/env python3
"""Trace each AF detent of stock 705E140, using fpctl and independent CI-V reads.

All raw bus writes, builder memory accesses, and per-detent observations stay
under private/. This records firmware facts; it does NOT measure DSP amplitude.

Build af_trace_plugin.c against qemu/qemu-src/include/plugins with:
  cc -shared -fPIC -O2 $(pkg-config --cflags glib-2.0) \
     -I qemu/qemu-src/include/plugins machines/ic705/tools/af_trace_plugin.c \
     -o /tmp/emu-705-af.so
Run with emu/.venv/bin/python3 .../af_gain_trace.py --plugin /tmp/emu-705-af.so

From the workstation, run it on the build host. The runner host has no glib
headers, so compile the plugin with the build image's cc, reached through the runner's
container wrapper (any wrapped tool's .wrap runs the command named by its own link),
and pass --out so the raw logs stay off the shared private/ copy:
  bash -c '
     ln -s "$(dirname "$(command -v convert)")/.wrap" "$TMPDIR/cc" &&
     "$TMPDIR/cc" -shared -fPIC -O2 -I/usr/include/glib-2.0 \
       -I/usr/lib/x86_64-linux-gnu/glib-2.0/include -I qemu/qemu-src/include/plugins \
       machines/ic705/tools/af_trace_plugin.c -o "$TMPDIR/af.so" &&
     "$PY" machines/ic705/tools/af_gain_trace.py --plugin "$TMPDIR/af.so" \
       --out "$TMPDIR/af-gain"'
Inside an isolated container (already on the build host) run the two commands directly.
"""
from __future__ import annotations

import argparse
import csv
import gzip
import hashlib
import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

import probe_boot
from civ_check import Civ
from fpctl_check import Fpctl
from standby_check import Qmp


def summarize(raw, out):
    """Diff all command classes and retain every frame per detent, not just 0x50."""
    rows, row, last_words = [], None, {}
    with raw.open() as stream:
        for line in stream:
            if line.startswith("AFSTEP "):
                row = json.loads(line[7:])
                row.update(words=[], changed={}, builder=[], i2c=[], ssif={})
                rows.append(row)
            elif row is not None:
                word = re.search(r"dspfpga .*cmd ([0-9a-f]{8})", line)
                if word:
                    w = word[1]
                    row["words"].append(w)   # including polls/reply clocks
                    if last_words.get(w[:2]) != w:
                        row["changed"].setdefault(w[:2], []).append(w)
                    last_words[w[:2]] = w
                elif line.startswith("AFMEM "):
                    row["builder"].append(line.strip())
                elif "riic2 " in line:
                    row["i2c"].append(line.strip())
                elif "ssif-reg " in line:
                    access = line.split("] ", 1)[1].strip()
                    row["ssif"][access] = row["ssif"].get(access, 0) + 1
    (out / "steps.json").write_text(json.dumps(rows, indent=2) + "\n")
    return rows


def verify(rows, observations, fixture):
    """Compare the actual bus/memory trace with frozen observations, never PCM math."""
    with fixture.open() as f:
        expected = {int(r["detent"]): r for r in csv.DictReader(f)}
    assert set(expected) == set(range(101)), "fixture must cover every detent"
    observed = {(o["phase"], o["step"]): o for o in observations}
    sweep = [r for r in rows if r["phase"] == "sweep"]
    assert len(sweep) == 100, f"expected 100 upward detents, got {len(sweep)}"
    minimum = [r for r in rows if r["phase"] == "minimum" and
               observed[r["phase"], r["step"]]["after"] == 0]
    assert len(minimum) == 1, "missing observed minimum"
    for detent, row in enumerate(minimum + sweep):
        o = observed[row["phase"], row["step"]]
        fact = expected[detent]
        af, word = int(fact["af"]), fact["word"]
        assert o["after"] == af, (detent, o, fact)
        assert o["model_word"] == int(word, 16), (detent, o["model_word"], word)
        frames = [w for w in row["words"] if w.startswith("50")]
        assert frames == [word], (detent, frames, word)
        for pc, kind, value in (("2011a80c", "R", af), ("2011a830", "W", int(word, 16)),
                                ("20060a6c", "R", af), ("20060a74", "W", af)):
            assert any(f"pc={pc} {kind} " in l and l.endswith(f"value={value:08x}")
                       for l in row["builder"]), (detent, pc, "missing setting/word access")
        if af >= 97:
            address = 0x202d8030 + 2 * (af - 97)
            reads = [int(l.split("value=")[1], 16) for l in row["builder"]
                     if f"pc=2000e934 R addr={address:08x} size=2 " in l]
            assert reads, (detent, "missing compensation-table read")
            # The ARM MUL and UBFX at e938/e93c, applied to the observed default
            # input 128, explain the middle fields; this is NOT a speaker gain law.
            assert all(((v * 128) >> 8) == ((int(word, 16) >> 8) & 255)
                       for v in reads), (detent, reads, word)
    print("PASS: 101 traced AF words and setting copies; compensation-table reads verified")


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--plugin", type=Path, required=True)
    ap.add_argument("--out", type=Path)
    ap.add_argument("--settle-ms", type=int, default=500,
                    help="delay per single detent, in guest time; avoids acceleration")
    ap.add_argument("--secs", type=int, default=1800)
    a = ap.parse_args()
    out = (a.out or probe_boot.PRIVATE / "runs" /
           (time.strftime("%Y%m%d-%H%M%S") + "-af-gain")).resolve()
    repo = Path(__file__).resolve().parents[3]
    if out.is_relative_to(repo) and not out.is_relative_to(repo / "private"):
        ap.error("firmware traces inside the checkout must stay under private/")
    out.mkdir(parents=True, exist_ok=False)
    fp_path, civ_path = out / "fp.sock", out / "civ.sock"
    qemu = next(p for p in probe_boot.QEMU_CANDIDATES if p.exists())
    flash = probe_boot.PRIVATE / "flash.bin"
    cmd = [str(qemu), "-M", "icom-ic705", "-display", "none", "-kernel", str(flash),
           "-serial", "none", "-monitor", "none", "-qmp", "stdio",
           "-plugin", str(a.plugin.resolve()), "-d", "unimp,guest_errors",
           "-D", str(out / "unimplemented.log"), *probe_boot.board_args(),
           "-chardev", f"socket,id=fpctl,path={fp_path},server=on,wait=off",
           "-chardev", f"socket,id=civ,path={civ_path},server=on,wait=off"]
    (out / "command.json").write_text(json.dumps(cmd) + "\n")
    (out / "firmware.sha256").write_text(hashlib.sha256(flash.read_bytes()).hexdigest()+"\n")
    raw = out / "writes.log"
    log = raw.open("ab", buffering=0)
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log,
                            env=dict(os.environ, RZA1H_DEBUG="dspfpga,riic2,ssif-reg"))
    civ = fp = None
    observations = []
    try:
        q = Qmp(proc, a.secs)
        q.until(15000)
        fp, civ = Fpctl(fp_path), Civ(civ_path, lambda line: None)
        listing = fp.cmd("list")
        (out / "fpctl-list.txt").write_text(listing + "\n")
        assert "AF_RF_SQL" in listing, listing

        def gain():
            rep = civ.cmd(0x14, 1, timeout=10)
            assert rep[:2] == b"\x14\x01" and len(rep) == 4, rep.hex()
            return int(rep[2:].hex())

        def step(direction, phase, index):
            before = gain()
            q.cmd("stop")
            marker = dict(phase=phase, step=index, direction=direction, before=before,
                          start_ms=q.get("vclock-ms"))
            log.write(("AFSTEP " + json.dumps(marker) + "\n").encode())
            reply = fp.cmd(f"enc AF_RF_SQL {direction}")
            assert reply == "ok", reply
            q.cmd("cont")
            q.until(marker["start_ms"] + a.settle_ms)
            after = gain()
            model_word = q.cmd("qom-get", path="/machine/audio", property="af-word")
            marker.update(after=after, model_word=model_word, end_ms=q.get("vclock-ms"))
            observations.append(marker)
            with (out / "observations.jsonl").open("a") as f:
                f.write(json.dumps(marker) + "\n")
            print(f"{phase} {index}: AF {before} -> {after}", flush=True)
            return after

        for i in range(256):
            if step(-1, "minimum", i) == 0:
                break
        else:
            raise AssertionError("AF minimum not reached")
        assert step(-1, "minimum-clamp", 0) == 0
        for i in range(256):
            if step(1, "sweep", i) == 255:
                break
        else:
            raise AssertionError("AF maximum not reached")
        assert step(1, "maximum-clamp", 0) == 255
        q.cmd("stop")
        log.write(b"AFSTEP {\"phase\":\"end\"}\n")
        q.cmd("quit")
    finally:
        if civ:
            civ.close()
        if fp:
            fp.s.close()
        if proc.poll() is None:
            proc.terminate()
        proc.wait(timeout=10)
        log.close()
    rows = summarize(raw, out)
    with raw.open("rb") as src, gzip.open(str(raw) + ".gz", "wb") as dst:
        shutil.copyfileobj(src, dst)
    raw.unlink()
    verify(rows, observations, Path(__file__).resolve().parents[1] /
           "notes" / "af-gain-705e140.csv")
    print(f"Recorded {len(observations)} single detents; artifacts: {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
