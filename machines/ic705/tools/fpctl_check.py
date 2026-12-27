#!/usr/bin/env python3
"""Check the IC-705's front-panel control socket (hw/fpctl.c) end to end.

Boots the radio with `-chardev socket,id=fpctl`, waits for the main screen in guest time,
then drives it only through the socket. Every command's reply must be "ok", or "err" where
an error is expected (pot, unknown names). It also confirms that commands take effect: the
dial moves the frequency (RAM readback through the machine's "dial" total), and a long
M_SCOPE press changes the screen. Screenshots go to --out (default $RUNNER_OUT, or a
scratch directory) for a human look. Exits 0 when every check passes.

Meant for the build host: machines/ic705/tools/fpctl_check.py
"""

from __future__ import annotations

import argparse
import os
import shlex
import subprocess
import tempfile
import time
from pathlib import Path

from PIL import Image, ImageChops

import probe_boot
from chardev_io import Endpoint


class Fpctl:
    def __init__(self, path: Path):
        self.s = Endpoint(path, timeout=60)
        self.buf = b""

    def send(self, text: str) -> None:
        self.s.sendall(text.encode())

    def readline(self) -> str:
        while b"\n" not in self.buf:
            data = self.s.recv(4096)
            if not data:
                raise RuntimeError("fpctl disconnected")
            self.buf += data
        line, self.buf = self.buf.split(b"\n", 1)
        return line.decode().strip()

    def cmd(self, line: str) -> str:
        self.send(line + "\n")
        return self.readline()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--pipe", action="store_true", help="use FIFOs instead of local sockets")
    ap.add_argument("--out", type=Path, default=Path(os.environ.get("RUNNER_OUT") or
                                                     tempfile.mkdtemp(prefix="fpctl-")))
    ap.add_argument("--boot-vms", type=int, default=15000,
                    help="guest ms to wait for the main screen (about 11 s with shift=3)")
    ap.add_argument("--firmware", type=Path,
                    help="a build_flash.py --out-dir directory (flash.bin, fpga-flash.bin and "
                         "the chip versions from info.json); default the stock 705E140 build")
    ap.add_argument("--flash", type=Path, help="flash image (default private/ic705/flash.bin)")
    ap.add_argument("--fpga", type=Path,
                    help="FPGA configuration flash (default private/ic705/out/dsp.image.bin)")
    a = ap.parse_args()
    if a.pipe:
        os.environ["ICOM_QMP_PIPE"] = "1"
    if a.firmware:
        a.flash = a.flash or a.firmware / "flash.bin"
        a.fpga = a.fpga or a.firmware / "fpga-flash.bin"
    a.flash = a.flash or probe_boot.PRIVATE / "flash.bin"
    a.out.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="fpc-"))
    qmp_path, fp_path = work / "q.sock", work / "fp.sock"
    if a.pipe:
        probe_boot.chardev_backend(fp_path, True)
    fp_backend = (f"pipe,id=fpctl,path={fp_path}" if a.pipe else
                  f"socket,id=fpctl,path={fp_path},server=on,wait=off")
    qemu = next(p for p in probe_boot.QEMU_CANDIDATES if p.exists())
    cmd = [str(qemu), "-M", "icom-ic705", "-display", "none",
           "-kernel", str(a.flash), "-serial", "none",
           "-monitor", "none", "-qmp", probe_boot.qmp_backend(qmp_path),
           "-chardev", fp_backend,
           *probe_boot.board_args(fpga_flash=a.fpga, flash=a.flash)]
    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    fails = []

    def check(what: str, got: str, want: str) -> None:
        ok = got.startswith(want)
        print(f"{'PASS' if ok else 'FAIL'}  {what}: {got!r}", flush=True)
        if not ok:
            fails.append(what)

    try:
        q = probe_boot.Qmp(qmp_path)

        def vms() -> int:
            return int(q.cmd("qom-get", path="/machine", property="vclock-ms")["return"])

        def wait_vms(ms: int) -> None:
            end, deadline = vms() + ms, time.time() + 600
            while vms() < end and time.time() < deadline:
                time.sleep(0.2)

        def shot(name: str) -> Image.Image:
            ppm = work / f"{name}.ppm"
            q.cmd("screendump", filename=str(ppm))
            im = Image.open(ppm).convert("RGB")
            im.save(a.out / f"{name}.png")
            return im

        wait_vms(a.boot_vms)
        fp = Fpctl(fp_path)
        main = shot("1-main")
        check("list", fp.cmd("list"), "ok keys=")
        check("pot is an error on the 705", fp.cmd("pot AF 128"), "err")
        check("unknown key is an error", fp.cmd("key NOSUCH 1"), "err")
        check("alias TWIN_PBT works", fp.cmd("enc TWIN_PBT 0"), "ok")
        check("alias RIT_DELTA_TX works", fp.cmd("key RIT_DELTA_TX 0"), "ok")

        dial0 = int(q.cmd("qom-get", path="/machine", property="dial")["return"])
        check("enc MAIN_DIAL 50", fp.cmd("enc main_dial 50"), "ok")
        dial1 = int(q.cmd("qom-get", path="/machine", property="dial")["return"])
        check("dial total moved by 50", f"{dial1 - dial0}", "50")
        wait_vms(500)
        tuned = shot("2-dial+50")
        check("screen changed after the dial", "changed" if ImageChops.difference(main, tuned).getbbox() else "same", "changed")

        t0 = vms()
        check("hold M.SCOPE (reply after the long press)", fp.cmd("hold M.SCOPE"), "ok")
        check("hold replied only after 1500 guest ms", "yes" if vms() - t0 >= 1500 else f"after {vms() - t0} ms", "yes")
        wait_vms(1000)
        scope = shot("3-mscope-long")
        check("screen changed after M.SCOPE", "changed" if ImageChops.difference(tuned, scope).getbbox() else "same", "changed")

        check("touch 40 38", fp.cmd("touch 40 38"), "ok")
        wait_vms(300)
        check("release", fp.cmd("release"), "ok")
        wait_vms(800)
        shot("4-after-touch")
        check("tap 40 38", fp.cmd("tap 40 38"), "ok")
        # Two commands in one write: the second must wait for the deferred reply.
        fp.send("hold EXIT\nlist\n")
        check("pipelined: hold EXIT answered first", fp.readline(), "ok")
        check("pipelined: then list", fp.readline(), "ok keys=")
        check("key EXIT 1", fp.cmd("key EXIT 1"), "ok")
        wait_vms(300)
        check("key EXIT 0", fp.cmd("key exit 0"), "ok")
        check("ptt 0", fp.cmd("ptt 0"), "ok")
    finally:
        proc.kill()
    print(f"{'PASS' if not fails else 'FAIL'}: fpctl check, {len(fails)} failure(s); screens in {a.out}")
    return 1 if fails else 0


if __name__ == "__main__":
    raise SystemExit(main())
