#!/usr/bin/env python3
"""Exercise webpanel shutdown with stock IC-7300 firmware, headless and receive-only.

After qemu/setup.sh and build_flash.py, run with a Python that has webpanel's dependencies:
    webpanel_power_check.py

Uses loopback CI-V TCP, no --audio or --rf. All writable EEPROM copies and logs live in
gitignored scratch/. Checks early-boot SIGTERM, frequency/mode across SIGTERM/restart
(aligned clock) and terminal SIGINT/restart (unpaced clock), second-signal cancellation,
and the wall timeout with a paused guest. --webpanel can select a saved base script in
the tools directory, to demonstrate the regression without changing the working tree.
"""

from __future__ import annotations

import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time

from qemu_launch import FLASH, HERE, QEMU, free_tcp_port

TOOLS = Path(__file__).resolve().parent
REPO = TOOLS.parents[2]
POWER_BYTE = 0x3E00


def require(condition, detail):
    if not condition:
        raise RuntimeError(detail)


def eeprom_on(path):
    with path.open("rb") as f:
        f.seek(POWER_BYTE)
        return bool(f.read(1)[0] & 0x80)


class Monitor:
    """A separate QMP connection, with bounded I/O even if the child dies."""

    def __init__(self, path):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(2)
        self.sock.connect(str(path))
        self.lines = self.sock.makefile("rb")
        self.lines.readline()  # greeting
        self.cmd("qmp_capabilities")

    def cmd(self, execute, **arguments):
        self.sock.sendall(json.dumps({"execute": execute, "arguments": arguments}).encode() + b"\n")
        while True:
            line = self.lines.readline()
            require(line, "QMP disconnected")
            message = json.loads(line)
            require("error" not in message, f"QMP {execute}: {message}")
            if "return" in message:
                return message["return"]

    def get(self, prop, path="/machine"):
        return self.cmd("qom-get", path=path, property=prop)

    def close(self):
        self.lines.close()
        self.sock.close()

    def expect_exit(self):
        # QEMU owns this separate connection; a surviving orphan keeps it open.
        # Consume any final SHUTDOWN events, then require EOF within the socket timeout.
        while self.lines.readline():
            pass


class Civ:
    def __init__(self, port):
        self.sock = socket.create_connection(("127.0.0.1", port), timeout=1)
        self.sock.settimeout(0.1)

    def ask(self, body, seconds=2):
        self.sock.sendall(b"\xfe\xfe\x94\xe0" + body + b"\xfd")
        deadline, buf = time.monotonic() + seconds, b""
        while time.monotonic() < deadline:
            try:
                chunk = self.sock.recv(4096)
            except socket.timeout:
                continue
            require(chunk, "CI-V disconnected")
            buf += chunk
            while b"\xfd" in buf:
                raw, buf = buf.split(b"\xfd", 1)
                start = raw.rfind(b"\xfe\xfe\xe0\x94")
                if start >= 0:
                    reply = raw[start + 4:]
                    # Drop echoes, transceive broadcasts and replies to earlier commands.
                    if reply[:1] in (body[:1], b"\xfb", b"\xfa"):
                        return reply
        raise TimeoutError(f"no CI-V reply to {body.hex(' ')}")

    def state(self):
        freq, mode = self.ask(b"\x03"), self.ask(b"\x04")
        require(len(freq) == 6 and len(mode) == 3, "invalid CI-V frequency/mode reply")
        hz = sum(((b >> 4) * 10 + (b & 15)) * 100 ** i for i, b in enumerate(freq[1:]))
        return hz, mode[1], mode[2]

    def set_state(self, state):
        hz, mode, fil = state
        bcd = bytes.fromhex(f"{hz:010d}")[::-1]
        require(self.ask(b"\x05" + bcd) == b"\xfb", "CI-V refused frequency")
        require(self.ask(bytes([0x06, mode, fil])) == b"\xfb", "CI-V refused mode")
        require(self.state() == state, f"CI-V did not apply {state}")

    def close(self):
        self.sock.close()


class Panel:
    def __init__(self, args, work, eeprom, mode, name):
        self.runtime = tempfile.TemporaryDirectory(prefix="wp-", dir="/tmp")  # short socket paths
        self.log_path = work / f"{name}.log"
        self.log = self.log_path.open("w")
        self.civ_port = free_tcp_port()
        self.monitor = self.civ = None
        self.eeprom = eeprom
        env = dict(os.environ, XDG_RUNTIME_DIR=self.runtime.name)
        self.proc = subprocess.Popen(
            [sys.executable, str(args.webpanel), "--bind", "127.0.0.1", "--port",
             str(free_tcp_port()), "--civ-tcp", f"127.0.0.1:{self.civ_port}",
             "--eeprom", str(eeprom), "--icount", mode],
            stdin=subprocess.DEVNULL, stdout=self.log, stderr=subprocess.STDOUT,
            env=env, start_new_session=True)

    def connect_monitor(self):
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            require(self.proc.poll() is None, f"panel exited during startup: {self.output()}")
            paths = list(Path(self.runtime.name).glob("ic7300-web-*/qmp-tools.sock"))
            if paths:
                try:
                    self.monitor = Monitor(paths[0])
                    return self.monitor
                except (ConnectionRefusedError, FileNotFoundError):
                    pass
            time.sleep(0.02)
        raise RuntimeError(f"QEMU socket not ready: {self.output()}")

    def ready(self):
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            require(self.proc.poll() is None, f"panel died during boot: {self.output()}")
            try:
                if self.civ is None:
                    self.civ = Civ(self.civ_port)
                state = self.civ.state()
                if self.monitor.get("pwrk-hold-ms") == 0:
                    require(eeprom_on(self.eeprom), "running radio has no EEPROM power bit")
                    return state
            except (ConnectionRefusedError, TimeoutError):
                pass
            time.sleep(0.2)
        raise RuntimeError("radio did not become ready over CI-V")

    def output(self):
        return self.log_path.read_text()

    def send(self, signum, group=False):
        if group:
            os.killpg(self.proc.pid, signum)  # terminal Ctrl-C also reaches unisolated children
        else:
            self.proc.send_signal(signum)  # systemd KillMode=mixed signals only the main PID

    def exited(self, timeout, completed=None):
        self.proc.wait(timeout=timeout)
        require(self.proc.returncode == 0, f"panel exit {self.proc.returncode}: {self.output()}")
        self.monitor.expect_exit()
        lines = [line for line in self.output().splitlines() if line.startswith("power-off:")]
        require(len(lines) == 1, f"expected one power-off result: {self.output()}")
        if completed is not None:
            require(("power-off: completed" in lines[0]) == completed, lines[0])
        return lines[0]

    def close(self):
        # Also stop an orphan from the base regression through its own private monitor.
        if self.monitor:
            try:
                self.monitor.cmd("quit")
            except (OSError, RuntimeError, ValueError):
                pass
        if self.proc.poll() is None:
            os.killpg(self.proc.pid, signal.SIGKILL)
            self.proc.wait(timeout=5)
        if self.monitor:
            self.monitor.close()
        if self.civ:
            self.civ.close()
        self.log.close()
        self.runtime.cleanup()


@contextmanager
def panel(args, work, eeprom, mode, name):
    instance = Panel(args, work, eeprom, mode, name)
    try:
        yield instance
    finally:
        instance.close()


def boot_signal(args, work):
    eeprom = work / "boot.img"
    shutil.copyfile(HERE / "riic2_eeprom_pwrk_test.img", eeprom)
    with panel(args, work, eeprom, "shift=1,sleep=off,align=on", "boot") as p:
        q = p.connect_monitor()
        require(not q.get("power-led", "/machine/frontpanel"), "missed the pre-power-on boot window")
        start = time.monotonic()
        p.send(signal.SIGTERM)
        p.exited(5)
        require(not eeprom_on(eeprom), "boot SIGTERM switched the radio on")
        print(f"PASS boot: SIGTERM before POWER on; panel and QEMU exited in "
              f"{time.monotonic() - start:.2f}s", flush=True)


def persistence(args, work, mode, signum, pause_case):
    name = "aligned" if "align=on" in mode else "unpaced"
    eeprom = work / f"{name}.img"
    shutil.copyfile(HERE / "riic2_eeprom_pwrk_test.img", eeprom)
    wanted = (14_123_450, 2, 2)  # AM, filter 2; neither the factory frequency nor mode
    with panel(args, work, eeprom, mode, name) as p:
        p.connect_monitor()
        before = p.ready()
        require(before[0] != wanted[0] and before[1] != wanted[1], "test state equals defaults")
        p.civ.set_state(wanted)
        start = time.monotonic()
        p.send(signum, group=signum == signal.SIGINT)
        result = p.exited(50, completed=True)
        require(not eeprom_on(eeprom), "power-off left EEPROM 'was on' bit set")
        print(f"PASS {name}: {signal.Signals(signum).name} saved state in "
              f"{time.monotonic() - start:.2f}s; {result}", flush=True)

    with panel(args, work, eeprom, mode, f"{name}-restart") as p:
        q = p.connect_monitor()
        actual = p.ready()
        require(actual == wanted, f"VFO lost across restart: {actual}, wanted {wanted}")
        print(f"PASS {name}: restart read {actual[0]} Hz, mode {actual[1]}, "
              f"filter {actual[2]} over CI-V TCP", flush=True)
        # A paused guest cannot advance a POWER hold or write EEPROM. This executes both
        # the cancellation and wall limit paths, without faking an emulator method.
        q.cmd("stop")
        start = time.monotonic()
        p.send(signal.SIGTERM)
        if pause_case == "second":
            time.sleep(1)
            require(p.proc.poll() is None, "shutdown did not wait for the paused guest")
            start = time.monotonic()
            p.send(signal.SIGINT)
            result = p.exited(5, completed=False)
            require("second signal" in result, result)
        else:
            result = p.exited(50, completed=False)
            require(time.monotonic() - start >= 35, "shutdown gave up before its wall budget")
            require("wall timeout" in result, result)
        require(eeprom_on(eeprom), "paused guest unexpectedly saved EEPROM")
        print(f"PASS {name}: {pause_case} stopped paused guest in "
              f"{time.monotonic() - start:.2f}s; {result}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--webpanel", type=Path, default=TOOLS / "webpanel.py")
    args = parser.parse_args()
    for path in (QEMU, FLASH, HERE / "riic2_eeprom_pwrk_test.img", args.webpanel):
        if not path.is_file():
            parser.error(f"missing {path}; build QEMU, flash and EEPROM images first")
    scratch = REPO / "scratch" / "webpanel-power"
    scratch.mkdir(parents=True, exist_ok=True)
    # Keep logs for failure diagnosis, and keep every writable EEPROM out of git.
    work = Path(tempfile.mkdtemp(prefix="check-", dir=scratch))
    print(f"logs and scratch EEPROMs: {work}", flush=True)
    try:
        boot_signal(args, work)
        persistence(args, work, "shift=1,sleep=off,align=on", signal.SIGTERM, "second")
        persistence(args, work, "shift=1,sleep=off", signal.SIGINT, "timeout")
    except (OSError, RuntimeError, subprocess.TimeoutExpired) as error:
        print(f"FAIL: {error}", file=sys.stderr, flush=True)
        return 1
    print("PASS: webpanel power-off persistence and shutdown bounds", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
