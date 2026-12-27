#!/usr/bin/env python3
"""Boot the IC-705 headless and play a script of touches, keys and audio against it.

Why: the ICAP apps (notes/apps.md) are reached through four or five screens of touch UI, and
an app like the FT8 decoder needs its audio started on a 15 s boundary of the radio's own
clock. webpanel.py does all of this by hand from a phone; this does it unattended, on the build host (the build-host runner), with every wait measured in the guest's time so the same script
gives the same screens on a loaded or an idle host.

    app_run.py --flash private/ic705/patched/flash-v14.bin --sd card.img \\
               --rtc 2026-11-22T12:00:00 --out DIR SCRIPT

SCRIPT is a file of steps, one per line ('#' comments). Times are guest milliseconds.

    wait MS                 let MS of guest time pass
    until MS                wait until the guest clock reads MS since power-on
    tap X Y [MS]            touch the LCD at X,Y (480x272) for MS (default 400; shorter
                            taps are missed now and then, notes/sdcard.md)
    key NAME [MS]           hold a front-panel key (webpanel.KEYS names, quoted if they have
                            a space: key "MULTI PUSH") for MS (default 300)
    shot NAME               screendump to OUT/NAME.png
    af SPEC                 set the receive-audio source (/machine/audio af)
    af-on-period SPEC P [D] set it when the radio's clock next crosses a multiple of P
                            seconds, plus D ms (default 0); see "Audio on a boundary" below
    qom PATH PROP VALUE     any qom-set
    hmp LINE                a monitor command, the rest of the line verbatim; output printed
    civ HEX [MS]            send one CI-V command (the bytes after FE FE A4 E0, before FD) on the
                            USB CI-V port and print the reply; waits MS of guest time for it
                            (default 500). Any transceive broadcast seen meanwhile is printed
    poke ADDR HEX           write bytes into guest memory (through the gdbstub, which QMP
                            and HMP cannot do): a setting changed without finding its menu
    shots MS N NAME         N screendumps MS apart: NAME-00.png, NAME-01.png, ...

${NAME} anywhere in a line is replaced by --set NAME=VALUE (and ${OUT} by --out), so one
script serves several recordings or positions.

Audio on a boundary. The radio's RTC is the RX8130 model reading QEMU's clock with
"-rtc base=T,clock=vm", so radio UTC = T + guest time, the same clock that paces the audio
model's 48 kHz frames. af-on-period waits (in guest time) until a few ms before the
boundary, sets the source, and prints how far from the boundary it landed. The file then
loops in step with the period if it is exactly P seconds long.

GPS. --gps LAT,LON stands a GPS receiver on SCIF2 (where 705E140 talks to its Sony
CXD5603-style module: "@GSTP", "@GCD", "@BSSL 0x000040EF"... and expects "[GSTP] Done"):
every "@CMD" gets its "[CMD] Done", and once a second of guest time it sends GGA, GSA, RMC and
ZDA for that fixed position, timed by the radio's clock. It lives here, not in the machine,
because it stands for the sky as much as for the chip: a test picks the position.

The -icount default is probe_boot's headless one (shift=3, sleep=off): guest time is
deterministic and skips idle stretches, which is what lets a 15 s FT8 period cost far less
than 15 s of host time when the radio has nothing to do.
"""

from __future__ import annotations

import argparse
import datetime as dt
import shlex
import subprocess
import sys
import socket
import tempfile
import threading
import time
from pathlib import Path

from PIL import Image

import probe_boot
from webpanel import KEYS, LCD_H, LCD_W


class Radio:
    def __init__(self, flash: Path, sd: Path | None, rtc: str, icount: str, extra: str,
                 log: Path, gps: tuple[float, float, float] | None = None, civ: bool = False):
        qemu = next(p for p in probe_boot.QEMU_CANDIDATES if p.exists())
        # Short socket path: a unix socket path stops at 108 bytes.
        self.tmp = Path(tempfile.mkdtemp(prefix="ic705-app-"))
        sock = self.tmp / "q.sock"
        # A build_flash.py --out-dir flash.bin brings its own chip versions (info.json) and
        # FPGA flash: without them a J release stops on "sub CPU firmware is wrong version".
        fpga = flash.parent / "fpga-flash.bin"
        args = probe_boot.board_args(icount, fpga_flash=fpga if fpga.exists() else None,
                                     flash=flash)
        # board_args pins -rtc to 2026-11-21 12:00; QEMU applies -rtc as it parses it, so a
        # second one later on the line wins.
        args += ["-rtc", f"base={rtc},clock=vm"]
        if sd:
            args += ["-drive", f"if=sd,format=raw,file={sd}"]
        serial = ["-serial", "none"]
        if gps:
            # SCIFn takes the n-th -serial (rza1_soc.c "serial-base", 0 on the 705).
            gsock = self.tmp / "g.sock"
            serial = ["-chardev", f"socket,id=gps,path={gsock},server=on,wait=off",
                      "-serial", "none", "-serial", "none", "-serial", "chardev:gps"]
        # A gdbstub for "poke" only; nothing attaches unless a script pokes.
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.gdb_port = s.getsockname()[1]
        self.gdb = None
        # The USB CI-V port on a socket, only for a script with "civ" steps: a civ chardev
        # makes the host stand-in enumerate the radio (VBUS on USB0, the "USB COM" icon),
        # which changes the radio's state for every other script.
        self.civ_sock = self.tmp / "c.sock"
        self.civ = None
        civ_args = (["-chardev", f"socket,id=civ,path={self.civ_sock},server=on,wait=off"]
                    if civ else [])
        cmd = [str(qemu), "-M", "icom-ic705", "-display", "none", "-kernel", str(flash),
               "-gdb", f"tcp:127.0.0.1:{self.gdb_port}", *civ_args, *serial, "-monitor", "none", "-qmp", f"unix:{sock},server,nowait",
               *args, *shlex.split(extra)]
        log.write_text(shlex.join(cmd) + "\n")
        self.proc = subprocess.Popen(
            probe_boot.scoped_command(cmd),
            stdout=open(log, "a"), stderr=subprocess.STDOUT)
        self.qmp = probe_boot.Qmp(sock)
        self.base = dt.datetime.fromisoformat(rtc).replace(tzinfo=dt.timezone.utc)
        self.keys = {0x33: 0, 0x34: 0}
        self.lock = threading.Lock()
        self.closing = False
        if gps:
            self.gps = Gps(self, gsock, *gps)

    def civ_cmd(self, payload: bytes, ms: int = 500) -> None:
        """One CI-V command, replies collected over MS of guest time. Every frame is
        printed, the radio's own transceive broadcasts (to 00) included, since what a TRV
        build sends unasked is part of what is being tested."""
        if self.civ is None:
            self.civ = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            self.civ.connect(str(self.civ_sock))
            self.civ.settimeout(0.05)
        frame = b"\xfe\xfe\xa4\xe0" + payload + b"\xfd"
        print(f"  civ tx {frame.hex(' ')}", flush=True)
        self.civ.sendall(frame)
        end, buf = self.vms() + ms, b""
        while self.vms() < end:
            try:
                buf += self.civ.recv(4096)
            except socket.timeout:
                pass
        for part in buf.split(b"\xfd"):
            if part:
                part += b"\xfd"
                print(f"  civ rx {part.hex(' ')}", flush=True)

    def poke(self, addr: int, data: bytes) -> None:
        """Write guest memory with the VM stopped. QEMU pauses the guest when a debugger
        attaches, so the first poke stops it as well; every poke ends with it running."""
        if self.gdb is None:
            sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "ic7300" / "tools"))
            from gdbrsp import GdbRsp
            self.gdb = GdbRsp(port=self.gdb_port, timeout=30)
            self.gdb.handshake()
        else:
            self.gdb.interrupt()
            self.gdb.wait_stop()
        self.gdb.write_memory(addr, data)
        self.gdb.cont()

    def cmd(self, execute, **arguments):
        with self.lock:
            return self.qmp.cmd(execute, **arguments)

    def set(self, path: str, prop: str, value):
        r = self.cmd("qom-set", path=path, property=prop, value=value)
        if "error" in r:
            raise SystemExit(f"qom-set {path} {prop}: {r['error'].get('desc')}")
        return r

    def vms(self) -> int:
        return int(self.cmd("qom-get", path="/machine", property="vclock-ms")["return"])

    def utc(self, vms: int | None = None) -> dt.datetime:
        return self.base + dt.timedelta(milliseconds=self.vms() if vms is None else vms)

    def until(self, target: int, poll: float = 0.02) -> int:
        # A wall-clock cap so a stalled guest cannot hang the run: generous, since a busy
        # a build host slot still manages several guest seconds per host second.
        deadline = time.time() + max(60.0, (target - self.vms()) / 1000 * 20)
        while (now := self.vms()) < target:
            if time.time() > deadline or self.proc.poll() is not None:
                raise SystemExit(f"guest stuck at {now} ms waiting for {target} ms")
            time.sleep(poll)
        return now

    def wait(self, ms: int) -> int:
        return self.until(self.vms() + ms)

    def tap(self, x: int, y: int, ms: int = 400) -> None:
        self.set("/machine/touch", "x", max(0, min(LCD_W - 1, x)))
        self.set("/machine/touch", "y", max(0, min(LCD_H - 1, y)))
        self.set("/machine/touch", "pressed", True)
        self.wait(ms)
        self.set("/machine/touch", "pressed", False)
        self.wait(200)

    def key(self, name: str, ms: int = 300) -> None:
        off, bit = KEYS[name]
        self.keys[off] |= 1 << bit
        self.set("/machine/subcpu", "status", f"{off:02x}:{self.keys[off]:02x}")
        self.wait(ms)
        self.keys[off] &= ~(1 << bit)
        self.set("/machine/subcpu", "status", f"{off:02x}:{self.keys[off]:02x}")
        self.wait(200)

    def shot(self, path: Path) -> None:
        ppm = self.tmp / "s.ppm"
        self.cmd("screendump", filename=str(ppm))
        Image.open(ppm).save(path)

    def af_on_period(self, spec: str, period_s: int, delay_ms: int) -> None:
        """Set af as the radio clock crosses the next period boundary (+delay_ms)."""
        now = self.vms()
        epoch_ms = int(self.base.timestamp() * 1000)
        p = period_s * 1000
        target = ((epoch_ms + now) // p + 1) * p - epoch_ms + delay_ms
        if target - now < 2000:          # too close to land on reliably: take the next one
            target += p
        # Close in coarsely, then finely: each qom-get is a QMP round trip, and under
        # sleep=off an idle guest can cover a lot of its own time in one.
        self.until(target - 300, poll=0.02)
        self.until(target - 3, poll=0.0)
        self.set("/machine/audio", "af", spec)
        got = self.vms()
        print(f"af {spec} set at guest {got} ms = radio "
              f"{self.utc(got).strftime('%H:%M:%S.%f')[:-3]} UTC "
              f"({got - (target - delay_ms):+d} ms from the {period_s} s boundary"
              f"{f' + {delay_ms} ms' if delay_ms else ''})", flush=True)

    def close(self) -> None:
        self.closing = True              # the GPS threads stop before QMP goes away
        time.sleep(0.2)
        try:
            self.cmd("quit")
        except OSError:
            pass
        time.sleep(0.5)
        if self.proc.poll() is None:
            self.proc.kill()

def nmea(body: str) -> bytes:
    ck = 0
    for c in body.encode():
        ck ^= c
    return f"${body}*{ck:02X}\r\n".encode()


class Gps:
    """A CXD5603-style GPS module on SCIF2, with a fix at one position (see the docstring)."""

    def __init__(self, radio: Radio, path: Path, lat: float, lon: float, alt: float):
        self.radio, self.lat, self.lon, self.alt = radio, lat, lon, alt
        self.running = True                 # until the firmware sends @GSTP
        self.commands: list[str] = []
        for _ in range(100):
            try:
                self.s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                self.s.connect(str(path))
                break
            except OSError:
                time.sleep(0.1)
        threading.Thread(target=self._rx, daemon=True).start()
        threading.Thread(target=self._tx, daemon=True).start()

    def _rx(self) -> None:
        buf = b""
        while True:
            try:
                data = self.s.recv(256)
            except OSError:
                return
            if not data:
                return
            buf += data
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                text = line.strip().decode("ascii", "replace")
                if not text.startswith("@"):
                    continue
                name = text[1:].split()[0] if len(text) > 1 else ""
                if name not in self.commands:
                    self.commands.append(name)
                    print(f"gps: first @{text[1:]}", flush=True)
                # GSTP stops positioning; any of the start commands (GCD cold, GWR warm,
                # GSR/GSP hot) starts it again.
                if name == "GSTP":
                    self.running = False
                elif name in ("GCD", "GWR", "GSR", "GSP", "GS"):
                    self.running = True
                self.s.sendall(f"[{name}] Done\r\n".encode())

    def sentences(self, t: dt.datetime) -> bytes:
        def dm(v: float, deg_digits: int) -> str:
            a = abs(v)
            d = int(a)
            return f"{d:0{deg_digits}d}{(a - d) * 60:07.4f}"
        hms = t.strftime("%H%M%S") + ".00"
        lat = f"{dm(self.lat, 2)},{'N' if self.lat >= 0 else 'S'}"
        lon = f"{dm(self.lon, 3)},{'E' if self.lon >= 0 else 'W'}"
        return b"".join([
            nmea(f"GPGGA,{hms},{lat},{lon},1,08,0.9,{self.alt:.1f},M,50.0,M,,"),
            nmea("GPGSA,A,3,02,05,07,13,15,20,24,30,,,,,1.5,0.9,1.2"),
            nmea(f"GPRMC,{hms},A,{lat},{lon},0.0,0.0,{t.strftime('%d%m%y')},,,A"),
            nmea(f"GPZDA,{hms},{t.day:02d},{t.month:02d},{t.year},00,00"),
        ])

    def _tx(self) -> None:
        last = None
        while not self.radio.closing and self.radio.proc.poll() is None:
            try:
                t = self.radio.utc()
            except (OSError, ValueError):
                return
            sec = t.replace(microsecond=0)
            if sec != last and self.running:
                last = sec
                try:
                    self.s.sendall(self.sentences(sec))
                except OSError:
                    return
            time.sleep(0.05)


def run(radio: Radio, steps: list[str], out: Path) -> None:
    for n, line in enumerate(steps, 1):
        w = shlex.split(line, comments=True)
        if not w:
            continue
        op, a = w[0], w[1:]
        t = radio.vms()
        print(f"[{t / 1000:8.1f} s {radio.utc(t).strftime('%H:%M:%S')}] {line.strip()}",
              flush=True)
        if op == "wait":
            radio.wait(int(a[0]))
        elif op == "until":
            radio.until(int(a[0]))
        elif op == "tap":
            radio.tap(int(a[0]), int(a[1]), *(int(x) for x in a[2:3]))
        elif op == "key":
            radio.key(a[0], *(int(x) for x in a[1:2]))
        elif op == "shot":
            radio.shot(out / f"{a[0]}.png")
        elif op == "shots":
            for i in range(int(a[1])):
                radio.shot(out / f"{a[2]}-{i:02d}.png")
                if i + 1 < int(a[1]):
                    radio.wait(int(a[0]))
        elif op == "af":
            radio.set("/machine/audio", "af", a[0])
        elif op == "af-on-period":
            radio.af_on_period(a[0], int(a[1]), int(a[2]) if len(a) > 2 else 0)
        elif op == "qom":
            value: object = a[2]
            if a[2] in ("true", "false"):
                value = a[2] == "true"
            elif a[2].lstrip("-").isdigit():
                value = int(a[2])
            radio.set(a[0], a[1], value)
        elif op == "hmp":
            # The rest of the line as written: monitor syntax wants its own quotes kept
            # (pmemsave ADDR SIZE "FILE").
            raw = line.strip().split(None, 1)[1]
            print(radio.cmd("human-monitor-command", **{"command-line": raw})
                  .get("return", ""), end="", flush=True)
        elif op == "civ":
            radio.civ_cmd(bytes.fromhex(a[0]), *(int(x) for x in a[1:2]))
        elif op == "poke":
            radio.poke(int(a[0], 0), bytes.fromhex(a[1]))
        else:
            raise SystemExit(f"script line {n}: unknown step {op!r}")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("script", type=Path)
    ap.add_argument("--flash", type=Path, default=probe_boot.PRIVATE / "flash.bin")
    ap.add_argument("--sd", type=Path)
    ap.add_argument("--rtc", default="2026-11-21T12:00:00", help="radio UTC at power-on")
    ap.add_argument("--icount", default=probe_boot.ICOUNT_HEADLESS)
    ap.add_argument("--extra", default="", help="more QEMU arguments")
    ap.add_argument("--gps", metavar="LAT,LON[,ALT]",
                    help="a GPS fix at this position on SCIF2, e.g. 55.95,-3.19,60")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--set", action="append", default=[], metavar="NAME=VALUE",
                    help="script variable, used as ${NAME}")
    a = ap.parse_args()
    gps = None
    if a.gps:
        v = [float(x) for x in a.gps.split(",")]
        gps = (v[0], v[1], v[2] if len(v) > 2 else 0.0)
    a.out.mkdir(parents=True, exist_ok=True)
    civ = any(line.split()[:1] == ["civ"] for line in a.script.read_text().splitlines())
    radio = Radio(a.flash, a.sd, a.rtc, a.icount, a.extra, a.out / "qemu.log", gps, civ)
    try:
        text = a.script.read_text()
        for name, value in [("OUT", str(a.out.resolve()))] + [v.split("=", 1) for v in a.set]:
            text = text.replace("${" + name + "}", value)
        if "${" in text:
            raise SystemExit(f"{a.script}: unset variable in {text[text.index('${'):][:20]!r}")
        run(radio, text.splitlines(), a.out)
    finally:
        radio.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
