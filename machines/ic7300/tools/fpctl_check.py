#!/usr/bin/env python3
"""Check the IC-7300's front-panel control socket (hw/parts/fpctl.c, ic7300_fpctl.c) end to end.

Boots stock firmware with `-chardev socket,id=fpctl` and CI-V on a TCP port, switches it on
with the socket's own POWER key, then drives it only through the socket. Every verb is used,
and its effect is read back from the radio rather than trusted from the reply: CI-V for
what has a CI-V reading (frequency, RIT, AF and RF gain, TWIN PBT, transmit), the screen
for the rest (MENU, a touch on the MENU screen, M.SCOPE held), status for POWER. The
byte-level verbs that fp.py and webpanel.py speak are checked too, since they share the
socket. Screenshots go to --out (default $RUNNER_OUT, or a scratch directory) for a human
look. Exits 0 when every check passes. About two minutes on the build host.

Meant for the build host:
    bash -c '"$PY" machines/ic7300/tools/fpctl_check.py'

Transmit: ptt keys the emulated radio only; nothing radiates. It is checked both ways, and
"ptt 0" at the end leaves it in receive whatever happened before.
"""

from __future__ import annotations

import argparse
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from PIL import Image, ImageChops

sys.path.insert(0, str(Path(__file__).resolve().parent))
from qemu_launch import FLASH, HERE, QEMU, RTC_PINNED, free_tcp_port  # noqa: E402

PY = sys.executable
TOOLS = Path(__file__).resolve().parent


class Fpctl:
    def __init__(self, path: Path):
        for _ in range(100):
            try:
                self.s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                self.s.connect(str(path))
                break
            except OSError:
                time.sleep(0.1)
        self.f = self.s.makefile("rw")

    def cmd(self, line: str) -> str:
        self.f.write(line + "\n")
        self.f.flush()
        return self.f.readline().strip()

    def status(self) -> dict:
        r = self.cmd("status")
        return dict(kv.split("=", 1) for kv in r.split()[1:] if "=" in kv)


class Qmp:
    def __init__(self, path: Path):
        for _ in range(100):
            try:
                self.s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                self.s.connect(str(path))
                break
            except OSError:
                time.sleep(0.1)
        self.rx = b""
        self._line()
        self.cmd("qmp_capabilities")

    def _line(self) -> dict:
        while b"\n" not in self.rx:
            self.rx += self.s.recv(1 << 20)
        line, self.rx = self.rx.split(b"\n", 1)
        return json.loads(line)

    def cmd(self, execute: str, **arguments) -> dict:
        self.s.sendall(json.dumps({"execute": execute, "arguments": arguments}).encode())
        while True:
            msg = self._line()
            if "return" in msg or "error" in msg:
                return msg


class Civ:
    """CI-V straight to the machine's SCIF0 (one client, so no hub needed)."""

    def __init__(self, port: int):
        for _ in range(100):
            try:
                self.s = socket.create_connection(("127.0.0.1", port), timeout=3)
                break
            except OSError:
                time.sleep(0.1)

    def ask(self, body: bytes, timeout: float = 5.0) -> bytes:
        """Send FE FE 94 E0 <body> FD; return the reply's body after E0 94 (cmd included)."""
        self.s.settimeout(0.2)
        try:
            while self.s.recv(4096):
                pass
        except (socket.timeout, BlockingIOError):
            pass
        self.s.sendall(b"\xfe\xfe\x94\xe0" + body + b"\xfd")
        buf, t0 = b"", time.monotonic()
        while time.monotonic() - t0 < timeout:
            try:
                buf += self.s.recv(256)
            except socket.timeout:
                continue
            i = buf.find(b"\xfe\xfe\xe0\x94")
            j = buf.find(b"\xfd", i) if i >= 0 else -1
            if j > 0:
                return buf[i + 4:j]
        raise RuntimeError(f"no CI-V answer to {body.hex()}")

    def freq(self) -> int:
        r = self.ask(b"\x03")
        return sum(((b >> 4) * 10 + (b & 15)) * 100 ** k for k, b in enumerate(r[1:6]))

    def level(self, sub: int) -> int:
        """14 xx: a 0..255 level as 2 BCD bytes."""
        r = self.ask(bytes([0x14, sub]))
        return int(r[2:4].hex())

    def rit(self) -> int:
        r = self.ask(b"\x21\x00")
        hz = int(r[2:4][::-1].hex())
        return -hz if r[4] else hz

    def tx(self) -> int:
        return self.ask(b"\x1c\x00")[2]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, default=Path(os.environ.get("RUNNER_OUT") or
                                                     tempfile.mkdtemp(prefix="fpctl-")))
    ap.add_argument("--icount", default="shift=1,sleep=off")
    a = ap.parse_args()
    a.out.mkdir(parents=True, exist_ok=True)
    if not FLASH.exists():
        subprocess.run([PY, str(TOOLS / "build_flash.py")], check=True, stdout=subprocess.DEVNULL)
    work = Path(tempfile.mkdtemp(prefix="fpc-"))
    qmp_path, fp_path = work / "q.sock", work / "fp.sock"
    civ_port = free_tcp_port()
    # The image that waits for POWER, so switching on is the socket's job.
    cmd = [str(QEMU), "-M", "icom-ic7300", "-display", "none", "-kernel", str(FLASH),
           "-monitor", "none", "-M", f"eeprom-image={HERE / 'riic2_eeprom_pwrk_test.img'}",
           "-icount", a.icount, *RTC_PINNED,
           "-serial", f"tcp:127.0.0.1:{civ_port},server=on,wait=off",
           "-qmp", f"unix:{qmp_path},server,nowait",
           "-chardev", f"socket,id=fpctl,path={fp_path},server=on,wait=off"]
    proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=open(a.out / "qemu.log", "w"))
    fails = []
    fp = None

    def check(what: str, got, want) -> bool:
        ok = got.startswith(want) if isinstance(want, str) else got == want
        print(f"{'PASS' if ok else 'FAIL'}  {what}: {got!r}", flush=True)
        if not ok:
            fails.append(what)
        return ok

    try:
        q = Qmp(qmp_path)

        def vms() -> int:
            return int(q.cmd("qom-get", path="/machine", property="vclock-ms")["return"])

        def wait_vms(ms: int) -> None:
            end, deadline = vms() + ms, time.time() + 600
            while vms() < end and time.time() < deadline:
                time.sleep(0.1)

        def wait_until(pred, ms: int) -> bool:
            end, deadline = vms() + ms, time.time() + 600
            while vms() < end and time.time() < deadline:
                if pred():
                    return True
                time.sleep(0.2)
            return pred()

        def shot(name: str) -> Image.Image:
            ppm = work / f"{name}.ppm"
            q.cmd("screendump", filename=str(ppm))
            im = Image.open(ppm).convert("RGB")
            im.save(a.out / f"{name}.png")
            return im

        def differs(x: Image.Image, y: Image.Image) -> str:
            return "changed" if ImageChops.difference(x, y).getbbox() else "same"

        fp = Fpctl(fp_path)

        # --- the shared verbs that need no radio ---------------------------------------
        lst = fp.cmd("list")
        print(lst, flush=True)
        check("list", lst, "ok keys=TRANSMIT,")
        check("list has the encoders", "encoders=MAIN_DIAL,MULTI,PBT_IN,PBT_OUT" in lst, True)
        check("list has the pots", lst.endswith("pots=AF,RF_SQL"), True)
        check("unknown key is an error", fp.cmd("key NOSUCH 1"), "err")
        check("unknown pot is an error", fp.cmd("pot SQL 1"), "err")
        check("unknown verb is an error", fp.cmd("frob"), "err")
        check("status", fp.cmd("status"), "ok radio=ic7300 ")
        check("not in transmit while off", fp.status().get("ptt"), "0")

        # --- POWER: the image waits for the key ------------------------------------------
        wait_vms(3000)
        check("radio starts off", fp.status().get("power-led"), "0")
        on = False
        for _ in range(4):
            check("press POWER 1000", fp.cmd("press POWER 1000"), "ok")
            if wait_until(lambda: fp.status().get("power-led") == "1", 15000):
                on = True
                break
        check("POWER switched it on", on, True)
        wait_vms(20000)
        civ = Civ(civ_port)
        main_screen = shot("1-main")

        # --- byte-level verbs (fp.py, webpanel.py) ---------------------------------------
        g = fp.cmd("get")
        check("get", f"{g[:3]}{len(g)}", "ok 67")
        check("bit", fp.cmd("bit 0d 3 0"), "ok")
        check("w", fp.cmd(f"w 1e {g[3 + 0x1e * 2:3 + 0x1f * 2]}"), "ok")
        check("add8", fp.cmd("add8 1b 0"), "ok")
        check("add16", fp.cmd("add16 18 0"), "ok")
        check("byte hold", fp.cmd("hold 0e 4 150"), "ok")   # EXIT, harmless here
        check("bad range is an error", fp.cmd("bit 40 0 1"), "err range")
        wait_vms(500)
        check("byte hold released on the guest clock", fp.status().get("keys"), "-")

        # --- encoders: the dial over CI-V 03, every count (well past the +-255 clamp) ----
        f0 = civ.freq()
        check("enc MAIN_DIAL 50", fp.cmd("enc main_dial 50"), "ok")
        wait_vms(500)
        f1 = civ.freq()
        check("dial +50 counts = +500 Hz", f1 - f0, 500)
        check("enc MAIN_DIAL 1000 exact", fp.cmd("enc MAIN_DIAL 1000 exact"), "ok")
        wait_vms(1500)
        f2 = civ.freq()
        check("dial +1000 counts = +10 kHz", f2 - f1, 10000)
        check("enc dial -1050 (alias)", fp.cmd("enc DIAL -1050"), "ok")
        wait_vms(1500)
        check("dial back where it started", civ.freq(), f0)

        p0 = civ.level(0x07)
        check("enc PBT_IN 5", fp.cmd("enc PBT_IN 5"), "ok")
        wait_vms(500)
        p1 = civ.level(0x07)
        check("TWIN PBT inner moved (CI-V 14 07)", "moved" if p1 != p0 else f"{p0} -> {p1}", "moved")
        o0 = civ.level(0x08)
        check("enc PBT_OUT -5", fp.cmd("enc pbt-out -5"), "ok")
        wait_vms(500)
        o1 = civ.level(0x08)
        check("TWIN PBT outer moved (CI-V 14 08)", "moved" if o1 != o0 else f"{o0} -> {o1}", "moved")
        # PBT CLR clears on a 1 s hold (a short push does nothing here).
        check("hold PBT.CLR", fp.cmd("hold PBT.CLR"), "ok")
        wait_vms(800)
        check("PBT.CLR centred both", (civ.level(0x07), civ.level(0x08)), (128, 128))

        # MULTI is the RIT knob while RIT is on: key RIT, turn, read CI-V 21 00, CLEAR.
        check("press RIT", fp.cmd("press RIT"), "ok")
        wait_vms(800)
        r0 = civ.rit()
        check("enc MULTI 3", fp.cmd("enc MULTI 3"), "ok")
        wait_vms(800)
        r1 = civ.rit()
        check("MULTI moved the RIT offset", "moved" if r1 != r0 else f"{r0} -> {r1}", "moved")
        check("hold CLEAR", fp.cmd("hold CLEAR"), "ok")
        wait_vms(500)
        check("CLEAR zeroed RIT", civ.rit(), 0)
        check("key RIT 1", fp.cmd("key RIT 1"), "ok")
        wait_vms(200)
        check("key RIT 0", fp.cmd("key rit 0"), "ok")
        wait_vms(800)

        # --- pots: AF and RF gain over CI-V 14 01 / 14 02 ----------------------------------
        check("pot AF 0", fp.cmd("pot AF 0"), "ok")
        wait_vms(500)
        af0 = civ.level(0x01)
        check("pot AF 200", fp.cmd("pot af 200"), "ok")
        wait_vms(500)
        af1 = civ.level(0x01)
        check("AF gain followed the pot", "up" if af1 > af0 else f"{af0} -> {af1}", "up")
        check("pot RF_SQL 255", fp.cmd("pot RF/SQL 255"), "ok")
        wait_vms(500)
        rf1 = civ.level(0x02)
        check("pot RF_SQL 100", fp.cmd("pot RF_SQL 100"), "ok")
        wait_vms(500)
        rf2 = civ.level(0x02)
        check("RF gain followed the pot", "down" if rf2 < rf1 else f"{rf1} -> {rf2}", "down")
        fp.cmd("pot AF 128")
        fp.cmd("pot RF_SQL 255")

        # --- keys and touch on screen ------------------------------------------------------
        before = shot("2-before-menu")
        check("press MENU", fp.cmd("press MENU"), "ok")
        wait_vms(1000)
        menu = shot("3-menu")
        check("MENU changed the screen", differs(before, menu), "changed")
        check("touch 146 90 (MENU screen: AUDIO)", fp.cmd("touch 146 90"), "ok")
        check("status shows the touch", fp.status().get("touch"), "146,90")
        wait_vms(300)
        check("release", fp.cmd("release"), "ok")
        wait_vms(1500)
        audio = shot("4-audio-scope")
        check("the touch opened something", differs(menu, audio), "changed")
        check("press EXIT", fp.cmd("press EXIT"), "ok")
        wait_vms(1000)
        back = shot("5-back-to-menu")
        check("EXIT went back", differs(audio, back), "changed")
        check("tap 146 90", fp.cmd("tap 146 90"), "ok")
        wait_vms(1500)
        check("tap opened it again", differs(back, shot("6-tap")), "changed")
        # Two commands in one write: the second must wait for the deferred reply.
        fp.f.write("hold EXIT\nlist\n")
        fp.f.flush()
        check("pipelined: hold EXIT answered first", fp.f.readline().strip(), "ok")
        check("pipelined: then list", fp.f.readline().strip(), "ok keys=")
        check("key EXIT 1", fp.cmd("key EXIT 1"), "ok")
        check("status shows EXIT held", fp.status().get("keys"), "EXIT")
        wait_vms(300)
        check("key EXIT 0", fp.cmd("key exit 0"), "ok")
        wait_vms(1500)
        home = shot("7-home")
        t0 = vms()
        check("hold M.SCOPE (reply after the long press)", fp.cmd("hold M.SCOPE"), "ok")
        check("hold replied after 1500 guest ms", "yes" if vms() - t0 >= 1500 else f"after {vms() - t0} ms", "yes")
        wait_vms(1500)
        scope = shot("8-mscope-long")
        check("M.SCOPE held changed the screen", differs(home, scope), "changed")
        fp.cmd("press EXIT")
        wait_vms(1500)

        # --- PTT: a state, read back over CI-V 1C 00 -----------------------------------------
        check("ptt 0 in receive", fp.cmd("ptt 0"), "ok")
        wait_vms(1500)
        check("ptt 0 didn't key it", civ.tx(), 0)
        check("ptt 1", fp.cmd("ptt 1"), "ok")
        wait_until(lambda: fp.status().get("ptt") == "1", 3000)
        check("status ptt=1", fp.status().get("ptt"), "1")
        check("CI-V says transmitting", civ.tx(), 1)
        shot("9-ptt")
        check("ptt 1 again stays in transmit", fp.cmd("ptt 1"), "ok")
        wait_vms(1500)
        check("still transmitting", civ.tx(), 1)
        check("ptt 0", fp.cmd("ptt 0"), "ok")
        wait_until(lambda: fp.status().get("ptt") == "0", 3000)
        check("CI-V says receive", civ.tx(), 0)
        # Ended elsewhere (CI-V), ptt 0 must not start it again.
        fp.cmd("ptt 1")
        wait_until(lambda: fp.status().get("ptt") == "1", 3000)
        civ.ask(b"\x1c\x00\x00")
        wait_vms(1000)
        check("ptt 0 after CI-V ended it", fp.cmd("ptt 0"), "ok")
        wait_vms(2500)
        check("still receive", civ.tx(), 0)

        # --- POWER off and on with the power verb ---------------------------------------------
        check("power 1", fp.cmd("power 1"), "ok")
        off = wait_until(lambda: fp.status().get("power-led") == "0", 5000)
        check("power 0", fp.cmd("power 0"), "ok")
        check("POWER held switched it off", off, True)
        wait_vms(8000)
        check("hold POWER from standby", fp.cmd("press POWER 1000"), "ok")
        check("and it comes back on",
              wait_until(lambda: fp.status().get("power-led") == "1", 15000), True)
    finally:
        if fp:
            try:
                fp.cmd("ptt 0")
            except OSError:
                pass
        proc.kill()
    print(f"{'PASS' if not fails else 'FAIL'}: fpctl check, {len(fails)} failure(s); screens in {a.out}")
    return 1 if fails else 0


if __name__ == "__main__":
    raise SystemExit(main())
