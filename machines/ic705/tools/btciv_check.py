#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Turn Bluetooth ON through the IC-705 menu, then exercise its SCIF4 CI-V link.

Uses stock 705E140 and its real parser/dispatcher. No firmware patches or RAM writes.
Screens and protocol logs stay in --out (default private/ic705/runs). A socket chardev
is the default; --pipe uses FIFOs when the host disallows Unix sockets.
"""
from __future__ import annotations

import argparse
import os
import shlex
import subprocess
import time
from pathlib import Path

import civ_check
import probe_boot
from chardev_io import Endpoint
from usbb_check import Qtest


def stalled_output(r, q, civ, usb_path, fp_path, test_path, wait, get, key):
    """Transport stress through SCIF4 FTDR, with the real firmware still running.

    Synthetic radio frames avoid thousands of slow CI-V request/reply cycles.
    The regular checks above/below exercise the firmware's actual Bluetooth path.
    No firmware code or RAM is patched. P5_8 is obeyed at frame boundaries.
    """
    mmio = Qtest(test_path)
    usb = civ_check.Civ(usb_path, r.log)
    fp = Endpoint(fp_path)

    def inject(frame):
        q.cmd("stop")
        try:
            mmio.commands(*(f"writeb 0xe800900c {b}" for b in frame))
        finally:
            q.cmd("cont")

    def cts():
        return bool(int(mmio.commands("readw 0xfcfe3214")[0].split()[1], 0) & 0x100)

    def read_exact(endpoint, count):
        data = bytearray()
        while len(data) < count:
            part = endpoint.recv(count - len(data))
            if not part:
                raise RuntimeError("chardev disconnected during drain")
            data.extend(part)
        return bytes(data)

    try:
        # Leave the settings menus so a USB frequency change must redraw the
        # main frequency display while Bluetooth and fpctl readers are stopped.
        for _ in range(4):
            key(0x34, 2)
        # Ensure the normal CI-V helper has no partial frame buffered.
        if civ.buf:
            raise RuntimeError("partial Bluetooth reply before stress")
        expected = bytearray()
        for i in range(8192):       # bounded at 2 MiB, enough for a socket or FIFO
            if not cts():
                break
            frame = (b"\xfe\xfe\xe0\xa4\x7a" +
                     bytes([i & 127, (i >> 7) & 127]) +
                     bytes((i + j) % 250 for j in range(248)) + b"\xfd")
            expected.extend(frame)
            inject(frame)
        r.check("unread Bluetooth applies P5_8 back pressure",
                bool(expected) and get("output-blocked") and not cts(),
                f"{len(expected)} bytes accepted")
        sent = get("civ-tx")
        civ.send(b"\xfe\xfe\xa4\xe0\x19\x00\xfd")
        wait(500)
        r.check("firmware holds its Bluetooth reply while P5_8 is low", get("civ-tx") == sent)

        # list replies are much larger than their commands: one small request
        # burst fills the host backend and fpctl's bounded reply queue.
        fp.sendall(b"list\n")
        first = bytearray()
        while not first.endswith(b"\n"):
            first.extend(fp.recv(1))
        count = 1024
        fp.sendall(b"list\n" * count)
        wait(1000)
        before = r.dir / "blocked-before.ppm"
        after = r.dir / "blocked-after.ppm"
        q.cmd("screendump", filename=str(before))
        rep = usb.cmd(0x19, 0x00, timeout=10)
        r.check("USB CI-V answers with Bluetooth/fpctl readers stopped", rep == b"\x19\x00\xa4")
        usb.cmd(0x05, *civ_check.bcd_freq(7_074_000), timeout=10)
        wait(1000)
        q.cmd("screendump", filename=str(after))
        from PIL import Image, ImageChops
        with Image.open(before) as a, Image.open(after) as b:
            # Only the main frequency readout, excluding clock and supply icons.
            changed = ImageChops.difference(a.crop((70, 70, 420, 145)),
                                           b.crop((70, 70, 420, 145))).getbbox()
        r.check("main frequency display updates while clients are blocked", bool(changed))
        before.unlink()
        after.unlink()
        r.check("USB reads changed frequency while clients are blocked",
                usb.cmd(0x03, timeout=10) == b"\x03" + civ_check.bcd_freq(7_074_000))

        bt = Endpoint.__new__(Endpoint)
        # Borrow the CI-V connection without closing it or parsing test frames.
        bt.pipe, bt.timeout = civ.pipe, 10
        if civ.pipe:
            bt.rx, bt.tx = civ.rx, civ.tx
        else:
            bt.s = civ.s
        got = read_exact(bt, len(expected))
        r.check("Bluetooth resumes with every accepted byte in order", got == expected)
        wait(100)
        r.check("Bluetooth CTS recovers without frame loss",
                cts() and not get("output-blocked") and get("civ-dropped") == 0)
        deadline, reply = time.monotonic() + 10, None
        while time.monotonic() < deadline and reply is None:
            for body in civ._pump():
                if body[:2] == b"\xe0\xa4":
                    reply = body[2:]
        r.check("firmware sends its held Bluetooth reply after drain", reply == b"\x19\x00\xa4")
        got = read_exact(fp, len(first) * count)
        r.check("fpctl resumes with every reply in order", got == bytes(first) * count)
        # Deferred replies and their following commands must remain ordered too.
        fp.sendall(b"tap 40 38\nlist\n")
        got = read_exact(fp, 3 + len(first))
        r.check("deferred fpctl reply stays ahead of pipelined list", got == b"ok\n" + first)
        usb.cmd(0x05, *civ_check.bcd_freq(14_100_000), timeout=10)
        rep = civ.cmd(0x03, timeout=10)
        r.check("firmware Bluetooth CI-V works after drain", rep == b"\x03" + civ_check.bcd_freq(14_100_000))
    finally:
        fp.close()
        usb.close()
        mmio.s.close()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", type=Path, help="directory for logs and screenshots")
    ap.add_argument("--secs", type=int, default=600, help="wall-clock cap per guest wait")
    ap.add_argument("--pipe", action="store_true", help="use local FIFOs for CI-V and QMP")
    ap.add_argument("--stress", action="store_true", help="also stall Bluetooth/fpctl while USB and LCD run")
    a = ap.parse_args()
    if a.pipe:
        os.environ["ICOM_QMP_PIPE"] = "1"
    a.out = (a.out or probe_boot.PRIVATE / "runs") / "btciv"
    r = civ_check.Run(a)
    qsock, csock = r.dir / "qmp", r.dir / "btciv"
    if a.pipe:
        probe_boot.chardev_backend(csock, True)
    backend = (f"pipe,id=btciv,path={csock}" if a.pipe else
               f"socket,id=btciv,path={csock},server=on,wait=off")
    qemu = next(p for p in probe_boot.QEMU_CANDIDATES if p.exists())
    flash = probe_boot.PRIVATE / "flash.bin"
    cmd = [str(qemu), "-M", "icom-ic705", "-display", "none", "-kernel", str(flash),
           "-serial", "none", "-monitor", "none", "-qmp", probe_boot.qmp_backend(qsock),
           "-chardev", backend, *probe_boot.board_args(flash=flash)]
    if a.stress:
        usb_path, fp_path, test_path = (r.dir / name for name in ("usb", "fpctl", "qtest"))
        for path, name in ((usb_path, "civ"), (fp_path, "fpctl")):
            if a.pipe:
                probe_boot.chardev_backend(path, True)
            spec = (f"pipe,id={name},path={path}" if a.pipe else
                    f"socket,id={name},path={path},server=on,wait=off")
            cmd += ["-chardev", spec]
        cmd += ["-qtest", probe_boot.chardev_backend(test_path, a.pipe),
                "-qtest-log", str(r.dir / "qtest.log")]
    (r.dir / "cmd").write_text(shlex.join(cmd) + "\n")
    print(f"run dir: {r.dir}", flush=True)
    proc = subprocess.Popen(cmd, stdout=open(r.dir / "qemu.log", "w"), stderr=subprocess.STDOUT)
    civ = None
    q = None
    try:
        q = probe_boot.Qmp(qsock)

        def vms() -> int:
            return q.cmd("qom-get", path="/machine", property="vclock-ms")["return"]

        def wait(ms: int) -> None:
            target, deadline = vms() + ms, time.monotonic() + a.secs
            while vms() < target:
                if proc.poll() is not None or time.monotonic() >= deadline:
                    raise RuntimeError("QEMU stopped or guest wait timed out")
                time.sleep(0.03)

        def prop(path: str, name: str, value) -> None:
            rep = q.cmd("qom-set", path=path, property=name, value=value)
            if "error" in rep:
                raise RuntimeError(str(rep))

        def get(name: str):
            return q.cmd("qom-get", path="/machine/btmodule", property=name)["return"]

        def memory(addr: int, size: int) -> bytes:
            p = r.dir / "state.bin"
            rep = q.cmd("pmemsave", val=addr, size=size, filename=str(p))
            if "error" in rep:
                raise RuntimeError(str(rep))
            data = p.read_bytes()
            p.unlink()
            return data

        def tap(x: int, y: int) -> None:
            prop("/machine/touch", "x", x)
            prop("/machine/touch", "y", y)
            prop("/machine/touch", "pressed", True)
            wait(180)
            prop("/machine/touch", "pressed", False)
            wait(350)

        def key(off: int, bit: int) -> None:
            prop("/machine/subcpu", "status", f"{off:02x}:{1 << bit:02x}")
            wait(180)
            prop("/machine/subcpu", "status", f"{off:02x}:00")
            wait(350)

        # The check intentionally drives the user setting, rather than adding a machine
        # option that writes it into RAM. Fresh EEPROMs select Bluetooth OFF.
        wait(15000)
        r.check("module answered the boot probe", get("commands") >= 8)
        civ = civ_check.Civ(csock, r.log)
        key(0x33, 3)                       # MENU
        tap(430, 180)                      # SET
        tap(450, 160)                      # page 2
        tap(450, 160)                      # page 3
        tap(200, 115)                      # Bluetooth Set
        tap(200, 55)                       # Bluetooth
        tap(200, 115)                      # ON
        wait(2500)
        civ_check.screen(q, r.dir / "bluetooth-on.ppm")
        state = memory(0x2038006e, 0x12)
        r.check("Bluetooth ON, module ready, manager idle",
                memory(0x203eae8a, 1) == b"\x01" and state[1] == 21 and
                state[0x0b] == 1 and get("ready") and get("enabled"), state.hex(" "))
        r.check("serial link connected in the firmware",
                get("connected") and bool(memory(0x20387448, 1)[0] & 1) and
                memory(0x20387434, 6) == bytes.fromhex("02 00 00 07 05 02"))
        tap(200, 180)                      # Pairing/Connect
        civ_check.screen(q, r.dir / "pairing-connected.ppm")
        key(0x34, 2)                       # EXIT, back to Bluetooth Set

        rep = civ.cmd(0x03, timeout=10)
        r.check("03 Bluetooth frequency read", rep == b"\x03" + civ_check.bcd_freq(14_100_000),
                rep.hex(" "))
        rep = civ.cmd(0x1a, 0x00, 0x01, 0x00, 0x00, 0x00, timeout=10)
        r.check("long Bluetooth reply", rep[:2] == b"\x1a\x00" and len(rep) + 5 > 64,
                f"{len(rep) + 5}-byte frame")

        # Control frames are private to the module/radio UART. A client cannot turn the
        # module off by sending them. Also recover from an overlong client frame.
        civ.send(b"\xfe\xf1\x01\x00\xfd" + b"\xfe\xfe" + b"\x00" * 300 + b"\xfd")
        wait(250)
        r.check("client control/overlong frames rejected", get("enabled") and get("civ-rx") == 2)
        # Split a preamble and command across separate host writes.
        for part in (b"\xfe", b"\xfe\xa4", b"\xe0\x03", b"\xfd"):
            civ.send(part)
            time.sleep(0.02)
        deadline, rep = time.monotonic() + 10, None
        while time.monotonic() < deadline and rep is None:
            for body in civ._pump():
                if body[:2] == bytes([civ_check.CTRL, civ_check.RADIO]):
                    rep = body[2:]
        r.check("fragmented request answered after malformed input",
                rep == b"\x03" + civ_check.bcd_freq(14_100_000))
        r.check("CI-V used the module UART in both directions",
                get("civ-rx") == 3 and get("civ-tx") >= 3 and not civ.bad,
                f"{get('civ-rx')} requests, {get('civ-tx')} replies")

        # OFF must cut power and cancel pending traffic; ON must initialise again.
        tap(200, 55)
        tap(200, 55)                       # OFF
        wait(1500)
        r.check("Bluetooth OFF powers the module down", not get("ready") and not get("connected"))
        tap(200, 55)
        tap(200, 115)                      # ON
        wait(2500)
        rep = civ.cmd(0x03, timeout=10)
        r.check("CI-V works again after OFF/ON", rep == b"\x03" + civ_check.bcd_freq(14_100_000))
        if a.stress:
            stalled_output(r, q, civ, usb_path, fp_path, test_path, wait, get, key)
    except (OSError, RuntimeError, civ_check.CivError) as e:
        r.check("Bluetooth check completed", False, str(e))
        if q:
            r.log("module " + str({name: get(name) for name in
                                  ("ready", "enabled", "connected", "civ-rx", "civ-tx")}))
            r.log("firmware peers " + memory(0x20387420, 0x29).hex(" "))
            civ_check.screen(q, r.dir / "failure.ppm")
    finally:
        if civ:
            civ.close()
        if q and proc.poll() is None:
            q.cmd("quit")
        elif proc.poll() is None:
            proc.terminate()
        proc.wait(timeout=10)
        r.logf.close()
    passed = sum(ok for _, ok, _ in r.results)
    print(f"{passed}/{len(r.results)} passed; log {r.dir / 'civ.log'}")
    return 0 if passed == len(r.results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
