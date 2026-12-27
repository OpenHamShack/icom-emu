#!/usr/bin/env python3
"""IC121's DAC loads and the CI-V transceive broadcasts, phase by phase, on stock firmware.

    dac_civ_trace.py [--dat private/ic7300/versions/7300_142.dat] [--out DIR]
                     [--watch ADDR:LEN[:NAME] ...] [--adjust] [--phases boot,band,...]

Built 27 Dec 2026 for two questions Icom Docs could not close statically (open-questions.md):
when does the firmware write IC121's bias (HFID1V/HFID2V/DIDV), REFV and DRIV channels, and what
does the CI-V transceive fast path (00, 01, 1C 00, 1C 03) actually send, when and on which port.

One headless radio, RZA1H_DEBUG=sr595,dsp, so every DSTB load (sr595.c's "DSTB(IC121) Ao..."
line) and every changed DSP command word lands in the QEMU log; the tool notes the log's length
at each phase boundary, so each load is attributed to the phase that caused it, without a
debugger perturbing the timing. Both CI-V ports are open: [REMOTE] (SCIF0, -serial 0) and the
USB port's CP2102 (SCIF1, -serial 1, unlinked by default since 1.40), and a reader thread keeps
every frame the radio sends on either, so transceive broadcasts (to address 00) are recorded
with the phase and the guest time they arrived in. Changes are made from the *other* port, or
from the front panel, so that a broadcast cannot be mistaken for an answer.

Phases: boot; civcfg (reads the CI-V settings and their RAM); band (7.1, 21.2, 50.1, 14.1 MHz
by CI-V 05 on USB); dial (MAIN DIAL from the panel); mode (CI-V 06 on USB, then back); ptt
(fpctl ptt 1/0, then CI-V 1C 00 01/00 on USB); refadj (1A 05 0058 = 0, 100, 50 %); adjust
(--adjust: 1A E0 with the password restarts into ADJUST MODE, and the tool reads the DAC and
taps through the tabs). --watch adds gdbstub write watchpoints (watch_writes.py's Tracer) for
naming the writers; that run is perturbed by the debugger, so take timings from a run without.

Writes DIR/summary.json (per phase: DAC loads, DSP opcodes seen, frames received, the DAC's
QOM state at the end) and keeps DIR/qemu.log. -icount shift=1,sleep=off by default.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fw_smoke import Radio, bcd_freq, power_up, to_bcd  # noqa: E402
from screenshot import qmp_cmd  # noqa: E402

TOOLS = Path(__file__).resolve().parent
REPO = TOOLS.parents[2]
RADIO, CTRL = 0x94, 0xE0
ADJUST_PASSWORD = os.environb.get(b"ICOM_ADJUST_PASSWORD", b"")
# Factory adjust-mode unlock code is not distributed; supply it via $ICOM_ADJUST_PASSWORD.

DSTB_RE = re.compile(r"DSTB\(IC121\) Ao(\d+) (\w+) = (\d+)")
DSP_RE = re.compile(r"cmd ([0-9a-f]{8})")


class Bus:
    """One CI-V socket; a thread keeps every frame the radio sends, tagged with the phase."""

    def __init__(self, sock: socket.socket, name: str, tracer: "Trace"):
        self.s, self.name, self.t = sock, name, tracer
        self.s.settimeout(0.05)
        self.buf = b""
        self.replies: list[bytes] = []
        self.lock = threading.Lock()
        self.stop = False
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self) -> None:
        while not self.stop:
            try:
                chunk = self.s.recv(4096)
            except socket.timeout:
                continue
            except OSError:
                return
            if not chunk:
                return
            self.buf += chunk
            while b"\xfd" in self.buf:
                raw, self.buf = self.buf.split(b"\xfd", 1)
                i = raw.rfind(b"\xfe\xfe")
                if i < 0:
                    continue
                f = raw[i + 2:]
                if len(f) < 2 or f[1] != RADIO:      # our own echo, or noise
                    continue
                self.t.frame(self.name, f)
                if f[0] == CTRL:
                    with self.lock:
                        self.replies.append(f)

    def cmd(self, *payload: int, timeout: float = 3.0) -> bytes | None:
        """Send one command; the radio's answer to us (cmd byte onward), or None."""
        with self.lock:
            self.replies.clear()
        self.s.sendall(bytes([0xFE, 0xFE, RADIO, CTRL, *payload, 0xFD]))
        t0 = time.time()
        while time.time() - t0 < timeout:
            with self.lock:
                if self.replies:
                    return self.replies.pop(0)[2:]
            time.sleep(0.02)
        return None


class Trace:
    def __init__(self, radio: Radio, log: Path):
        self.radio, self.log = radio, log
        self.phase = "boot"
        self.phases: list[dict] = []
        self.frames: list[dict] = []
        self.mark = 0
        self.t_start = time.time()

    def vms(self) -> float:
        try:
            return self.radio.vclock()
        except Exception:
            return -1.0

    def frame(self, port: str, f: bytes) -> None:
        self.frames.append({"phase": self.phase, "port": port, "wall": round(time.time() -
                            self.t_start, 3), "frame": f.hex(" "),
                            "kind": "broadcast" if f[0] == 0x00 else "answer"})

    def dac(self) -> str:
        return qmp_cmd(self.radio.qmp, "qom-get", path="/machine/sr595", property="dac")["return"]

    def begin(self, name: str) -> None:
        self.end()
        self.phase = name
        self.mark = self.log.stat().st_size
        self.cur = {"phase": name, "start_guest_s": round(self.vms(), 3), "notes": []}
        print(f"--- {name} (guest {self.cur['start_guest_s']} s)", flush=True)

    def note(self, s: str) -> None:
        print(f"    {s}", flush=True)
        if getattr(self, "cur", None):
            self.cur["notes"].append(s)

    def end(self) -> None:
        cur = getattr(self, "cur", None)
        if not cur:
            return
        with open(self.log, "rb") as fh:
            fh.seek(self.mark)
            text = fh.read().decode(errors="replace")
        loads = [f"Ao{m[1]} {m[2]}={m[3]}" for m in DSTB_RE.finditer(text)]
        ops: dict[str, int] = {}
        for m in DSP_RE.finditer(text):
            op = m[1][:2]
            ops[op] = ops.get(op, 0) + 1
        cur.update({"end_guest_s": round(self.vms(), 3), "dac_loads": loads,
                    "dsp_ops": dict(sorted(ops.items())), "dac_after": self.dac(),
                    "frames": [f for f in self.frames if f["phase"] == cur["phase"]]})
        self.phases.append(cur)
        print(f"    DAC loads: {loads or 'none'}", flush=True)
        print(f"    DSP opcodes (changed words): {cur['dsp_ops']}", flush=True)
        for f in cur["frames"]:
            if f["kind"] == "broadcast":
                print(f"    {f['port']} broadcast: {f['frame']}", flush=True)
        self.cur = None


def hmp(radio: Radio, line: str) -> str:
    return qmp_cmd(radio.qmp, "human-monitor-command", **{"command-line": line})["return"]


def ram_bytes(radio: Radio, addr: int, n: int) -> bytes:
    """n bytes of guest physical memory through HMP xp (16 per line)."""
    got = b""
    while len(got) < n:
        k = min(16, n - len(got))
        out = hmp(radio, f"xp /{k}xb {addr + len(got):#x}")
        vals = []
        for line in out.splitlines():
            vals += [int(x, 16) for x in re.findall(r"0x([0-9a-f]{2})(?![0-9a-f])",
                                                     line.split(":", 1)[1])]
        got += bytes(vals[:k])
    return got


def fp(radio: Radio, line: str) -> str:
    return radio.fp.raw(line)


def run(args, work: Path) -> dict:
    flash, eeprom = work / "flash.bin", work / "eeprom.img"
    out = subprocess.run([sys.executable, str(TOOLS / "build_flash.py"), "--dat", str(args.dat),
                          "--out", str(flash), "--json"], capture_output=True, text=True)
    if out.returncode:
        raise SystemExit(f"FAIL build: {out.stdout or out.stderr}")
    version = json.loads(out.stdout).get("version")
    print(f"firmware {version}", flush=True)
    import contextlib
    import io
    from build_riic_eeprom_image import build as build_eeprom
    with contextlib.redirect_stdout(io.StringIO()):
        build_eeprom(eeprom, pwrk_hold=True)
    # --adj OFF=HEX: bytes into the adjustment block (EEPROM 0x3ec0 + OFF) before boot. The
    # image's block leaves the bias, ID APC, DRIVE and REF OSC items at 0, and the DAC is only
    # strobed when a channel's code changes, so with them 0 those channels are never loaded.
    img = bytearray(eeprom.read_bytes())
    for off, data in args.adj:
        img[0x3EC0 + off:0x3EC0 + off + len(data)] = data
    eeprom.write_bytes(bytes(img))

    os.environ["RZA1H_DEBUG"] = "sr595,dsp"
    usb_sock = work / "usb.sock"
    extra = ["-chardev", f"socket,id=usb,path={usb_sock},server=on,wait=off",
             "-serial", "chardev:usb"]
    tracer = None
    if args.watch:
        import gdbrsp
        from qemu_launch import gdb_args
        from watch_writes import IMAGE_BASE, Tracer
        sys.path.insert(0, str(REPO / "tools"))
        from icom_fw import container
        image = container.parse(args.dat.read_bytes()).body.decompressed
        extra += gdb_args() + ["-S"]
    log = work / "qemu.log"
    radio = Radio(flash, eeprom, work, args.icount, log, extra=extra)
    if args.watch:
        wsink = open(work / "watch.jsonl", "w")
        kind = args.watch_kind

        class KindTracer(Tracer):
            """watch_writes' Tracer with the watchpoint kind chosen (2 write, 3 read, 4 any)."""

            def arm(self) -> None:
                for addr, length, _ in self.watches:
                    self.g.set_watchpoint(addr, length, kind=kind)

            def disarm(self) -> None:
                for addr, length, _ in self.watches:
                    self.g.remove_watchpoint(addr, length, kind=kind)

        tracer = KindTracer(gdbrsp.DEFAULT_PORT, args.watch, image, False, wsink, IMAGE_BASE)
        threading.Thread(target=tracer.run, daemon=True).start()
    t = Trace(radio, log)
    remote = Bus(radio.civ.s, "REMOTE", t)
    us = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    us.connect(str(usb_sock))
    usb = Bus(us, "USB", t)
    phases = args.phases.split(",")
    try:
        t.begin("boot")
        on = eeprom.read_bytes()[0x3E00] & 0x80
        # power_up polls 03 on radio.civ; our reader owns that socket, so poll on our own
        if not on:
            power_up(radio, True, 0)
        start = radio.vclock()
        freq = None
        while radio.vclock() - start < args.boot_seconds:
            r = remote.cmd(0x03, timeout=2)
            if r and r[0] == 0x03 and len(r) >= 6:
                freq = bcd_freq(r[1:])
                break
            radio.wait_guest(1.0)
        t.note(f"CI-V up, {freq} Hz, guest {t.vms():.1f} s")
        radio.wait_guest(args.settle)

        for c in args.pre:
            r = usb.cmd(*c)
            t.note(f"USB {bytes(c).hex(' ')} -> {r.hex(' ') if r else None}")
            radio.wait_guest(0.5)

        if "civcfg" in phases:
            t.begin("civcfg")
            for item in (0x69, 0x70, 0x71, 0x72, 0x73, 0x74, 0x75):
                r = remote.cmd(0x1A, 0x05, 0x00, item)
                t.note(f"1A 05 00{item:02x} -> {r.hex(' ') if r else None}")
            cfg = ram_bytes(radio, 0x203DE4CC + 0x58, 10)
            t.note("config 0x203de4cc+0x58..0x61 = " + cfg.hex(" "))
            r = usb.cmd(0x03)
            t.note(f"USB port 03 -> {r.hex(' ') if r else None}")

        if "band" in phases:
            t.begin("band")
            for hz in (7_100_000, 21_200_000, 50_100_000, 14_100_000):
                r = usb.cmd(0x05, *to_bcd(hz))
                t.note(f"USB 05 {hz} -> {r.hex(' ') if r else None}")
                radio.wait_guest(2.0)

        if "dial" in phases:
            t.begin("dial")
            fp(radio, "enc MAIN_DIAL +20")
            radio.wait_guest(2.0)
            fp(radio, "enc MAIN_DIAL -20")
            radio.wait_guest(2.0)

        if "mode" in phases:
            t.begin("mode")
            for m in (0x03, 0x01):          # CW, then back to USB
                r = usb.cmd(0x06, m)
                t.note(f"USB 06 {m:02x} -> {r.hex(' ') if r else None}")
                radio.wait_guest(2.0)

        if "ptt" in phases:
            t.begin("ptt")
            t.note(fp(radio, "ptt 1"))
            radio.wait_guest(2.0)
            t.note("keyed: dac " + t.dac())
            t.note(fp(radio, "ptt 0"))
            radio.wait_guest(4.0)
            t.begin("ptt-civ")
            r = usb.cmd(0x1C, 0x00, 0x01)
            t.note(f"USB 1C 00 01 -> {r.hex(' ') if r else None}")
            radio.wait_guest(2.0)
            t.note("keyed: dac " + t.dac())
            r = usb.cmd(0x1C, 0x00, 0x00)
            t.note(f"USB 1C 00 00 -> {r.hex(' ') if r else None}")
            radio.wait_guest(6.0)

        if "rfpower" in phases:
            t.begin("rfpower")
            for v in ((0x00, 0x13), (0x01, 0x28), (0x02, 0x55)):     # RF POWER 5, 50, 100 %
                r = usb.cmd(0x14, 0x0A, *v)
                t.note(f"USB 14 0A {v[0]:02x}{v[1]:02x} -> {r.hex(' ') if r else None}")
                radio.wait_guest(1.0)
                t.note(fp(radio, "ptt 1"))
                radio.wait_guest(2.0)
                t.note("keyed: dac " + t.dac())
                t.note(fp(radio, "ptt 0"))
                radio.wait_guest(2.0)

        if "refadj" in phases:
            t.begin("refadj")
            r = remote.cmd(0x1A, 0x05, 0x00, 0x58)
            t.note(f"REF Adjust now: {r.hex(' ') if r else None}")
            for v in ((0x00, 0x00), (0x01, 0x00), (0x00, 0x50)):
                r = usb.cmd(0x1A, 0x05, 0x00, 0x58, *v)
                t.note(f"USB 1A 05 0058 {v[0]:02x}{v[1]:02x} -> {r.hex(' ') if r else None}")
                radio.wait_guest(2.0)
                t.note("dac " + t.dac())
            ref = ram_bytes(radio, 0x203DEF00 + 0x2AE, 1)
            t.note(f"0x203def00+0x2ae (REFV source) = {ref.hex()}")

        if args.adjust:
            t.begin("adjust-enter")
            r = remote.cmd(0x1A, 0xE0, *ADJUST_PASSWORD, timeout=4)
            t.note(f"1A E0 <password> -> {r.hex(' ') if r else None} (no answer expected)")
            radio.wait_guest(args.boot_seconds / 3)
            start = radio.vclock()
            while radio.vclock() - start < args.boot_seconds:
                mode = ram_bytes(radio, 0x203902DE, 1)[0]
                if mode == 1:
                    break
                radio.wait_guest(1.0)
            t.note(f"power-on mode byte 0x203902de = {mode}")
            radio.wait_guest(args.settle)
            radio.screen().save(work / "adjust.png")
            t.begin("adjust-tabs")
            for i, (what, name) in enumerate(args.taps):
                if what[0] == "tap":
                    radio.touch(what[1], what[2], settle=2.0)
                elif what[0] == "key":
                    radio.press(what[1], settle=2.0)
                else:                                   # ("enc", NAME, N)
                    fp(radio, f"enc {what[1]} {what[2]:+d}")
                    radio.wait_guest(2.0)
                radio.screen().save(work / f"adjust_{i:02d}_{name}.png")
                t.note(f"{name} {what}; dac {t.dac()}")
            if args.adjust_ptt:
                t.begin("adjust-ptt")
                t.note(fp(radio, "ptt 1"))
                radio.wait_guest(2.0)
                t.note("keyed: dac " + t.dac())
                t.note(fp(radio, "ptt 0"))
                radio.wait_guest(3.0)
        t.end()
    finally:
        remote.stop = usb.stop = True
        if tracer:
            tracer.stop = True
        radio.close()
    return {"version": version, "phases": t.phases,
            "watch_hits": tracer.hits if tracer else None}


def parse_taps(s: str):
    """'name=x,y' taps the LCD, 'name=key:EXIT' presses a key, 'name=enc:MAIN_DIAL:+5' turns."""
    out = []
    for item in s.split(";"):
        if item.strip():
            name, what = item.split("=")
            if what.startswith("key:"):
                out.append((("key", what[4:]), name.strip()))
            elif what.startswith("enc:"):
                _, enc, n = what.split(":")
                out.append((("enc", enc, int(n)), name.strip()))
            else:
                x, y = what.split(",")
                out.append((("tap", int(x), int(y)), name.strip()))
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dat", type=Path, default=REPO / "private/ic7300/versions/7300_142.dat")
    ap.add_argument("--out", type=Path, help="keep the log and summary here")
    ap.add_argument("--phases", default="civcfg,band,dial,mode,ptt,rfpower,refadj")
    ap.add_argument("--adjust", action="store_true", help="end with 1A E0 into ADJUST MODE")
    ap.add_argument("--adjust-ptt", action="store_true", help="key the PTT in ADJUST MODE")
    ap.add_argument("--taps", type=parse_taps, default=[],
                    help="in ADJUST MODE, steps 'name=x,y' (tap), 'name=key:K', 'name=enc:E:N', ';' between")
    ap.add_argument("--watch", action="append", default=[],
                    type=lambda s: __import__("watch_writes").parse_watch(s))
    ap.add_argument("--adj", action="append", default=[],
                    type=lambda s: (int(s.split("=")[0], 0), bytes.fromhex(s.split("=")[1])),
                    help="OFF=HEX: bytes into the adjustment block at EEPROM 0x3ec0+OFF")
    ap.add_argument("--pre", default=[], type=lambda s: [[int(b, 16) for b in c.split()]
                                                       for c in s.split(";") if c.strip()],
                    help="CI-V commands sent on USB after boot, ';' between them")
    ap.add_argument("--watch-kind", type=int, default=2, choices=(2, 3, 4),
                    help="gdb Z kind for --watch: 2 write (default), 3 read, 4 access")
    ap.add_argument("--icount", default="shift=1,sleep=off")
    ap.add_argument("--boot-seconds", type=float, default=90)
    ap.add_argument("--settle", type=float, default=5)
    args = ap.parse_args(argv)
    # the sockets live in a short temporary directory (AF_UNIX paths stop at 108 bytes);
    # the log, screenshots and summary are copied to --out afterwards
    work = Path(tempfile.mkdtemp(prefix="daccivt", dir=os.environ.get("TMPDIR")))
    try:
        res = run(args, work)
        (work / "summary.json").write_text(json.dumps(res, indent=1))
    finally:
        if args.out:
            args.out.mkdir(parents=True, exist_ok=True)
            for f in work.iterdir():
                if f.suffix in (".log", ".json", ".jsonl", ".png"):
                    shutil.copy(f, args.out / f.name)
        shutil.rmtree(work, ignore_errors=True)
    print(f"summary {(args.out or work) / 'summary.json'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
