#!/usr/bin/env python3
"""Boot IC-9700 and check SUB off/on through the knob and both CI-V ports.

Usage: python3 machines/ic9700/tools/regress_suboff.py [--flash private/.../flash.bin]
Exit 0 PASS, 1 behaviour failed, 2 prerequisites missing. No transmit commands.
The boot uses QEMU's built-in front unit and fresh blank EEPROMs, never a
user's saved settings. Local pipes avoid display, networking and systemd dependencies.
Firmware output stays in gitignored scratch/ and is removed.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import select
import subprocess
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
QEMU = REPO / "qemu/qemu-src/build/qemu-system-arm"


class Pipe:
    """QEMU pipe chardev: host writes .in and reads .out."""
    def __init__(self, path: Path):
        for suffix in (".in", ".out"):
            os.mkfifo(str(path) + suffix, 0o600)
        self.tx = os.open(str(path) + ".in", os.O_RDWR | os.O_NONBLOCK)
        self.rx = os.open(str(path) + ".out", os.O_RDWR | os.O_NONBLOCK)

    def close(self) -> None:
        os.close(self.tx)
        os.close(self.rx)

    def sendall(self, data: bytes) -> None:
        # All requests fit within PIPE_BUF, so the nonblocking write is atomic.
        if os.write(self.tx, data) != len(data):
            raise RuntimeError("short chardev write")

    def recv(self, size: int, timeout: float) -> bytes:
        if not select.select([self.rx], [], [], max(0, timeout))[0]:
            raise TimeoutError("chardev reply timed out")
        return os.read(self.rx, size)


class Qmp:
    def __init__(self, pipe: Pipe):
        self.pipe = pipe
        self.buf = b""
        self.read()
        self.command("qmp_capabilities")

    def read(self) -> dict:
        while b"\n" not in self.buf:
            self.buf += self.pipe.recv(65536, 10)
        line, self.buf = self.buf.split(b"\n", 1)
        return json.loads(line)

    def command(self, execute: str, **arguments):
        self.pipe.sendall(json.dumps({"execute": execute, "arguments": arguments}).encode() + b"\n")
        while True:
            reply = self.read()
            if "error" in reply:
                raise RuntimeError(f"QMP {execute}: {reply['error']}")
            if "return" in reply:
                return reply["return"]

    def hmp(self, line: str) -> str:
        return self.command("human-monitor-command", **{"command-line": line})


class Civ:
    def __init__(self, pipe: Pipe, single_wire: bool = False):
        self.pipe = pipe
        self.single_wire = single_wire
        self.buf = b""

    def command(self, payload: bytes, timeout: float = 30) -> bytes:
        if self.single_wire:
            # Leave the bus idle before a new request. A band change can queue a
            # broadcast, and the radio can still be checking/retrying its last echo
            # after the host has read FD. Never overlap either with our next frame.
            quiet_end = time.monotonic() + timeout
            self.buf = b""
            while time.monotonic() < quiet_end:
                try:
                    self.pipe.recv(4096, min(0.2, quiet_end - time.monotonic()))
                except TimeoutError:
                    break
            else:
                raise RuntimeError("REMOTE bus did not become idle")
        self.pipe.sendall(b"\xfe\xfe\xa2\xe0" + payload + b"\xfd")
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            while b"\xfd" in self.buf:
                frame, self.buf = self.buf.split(b"\xfd", 1)
                start = frame.rfind(b"\xfe\xfe")
                frame = frame[start:] if start >= 0 else b""
                # Ignore request echoes and unsolicited transceive broadcasts.
                if frame.startswith(b"\xfe\xfe\xe0\xa2"):
                    reply = frame[4:]
                    # A readiness query sent before UART initialisation may reply late.
                    if reply == bytes.fromhex("19 00 A2") and payload != bytes.fromhex("19 00"):
                        continue
                    return reply
            try:
                data = self.pipe.recv(4096, min(1, end - time.monotonic()))
            except TimeoutError:
                continue
            if not data:
                raise RuntimeError("CI-V chardev closed")
            self.buf += data
        raise RuntimeError(f"no CI-V reply to {payload.hex(' ')}")


def panel_request(panel: Pipe, line: str, timeout: float = 60) -> bytes:
    panel.sendall(line.encode() + b"\n")
    end = time.monotonic() + timeout
    reply = b""
    while b"\n" not in reply:
        reply += panel.recv(4096, end - time.monotonic())
    return reply.strip()


def panel_command(panel: Pipe, line: str, timeout: float = 60) -> None:
    reply = panel_request(panel, line, timeout)
    if reply != b"ok":
        raise RuntimeError(f"{line}: {reply!r} (requires confirmed firmware input)")


def expect(civ: Civ, command: str, reply: str) -> None:
    got = civ.command(bytes.fromhex(command))
    want = bytes.fromhex(reply)
    if got != want:
        raise RuntimeError(f"{command}: got {got.hex(' ')}, expected {reply}")


def check_state(ports: dict[str, Civ], on: bool) -> None:
    for name, civ in ports.items():
        try:
            expect(civ, "16 59", f"16 59 {int(on):02x}")
            expect(civ, "07 D0", "FB")
            expect(civ, "07 D2", "07 D2 00")
            expect(civ, "07 D1", "FB" if on else "FA")
            expect(civ, "07 D2", "07 D2 01" if on else "07 D2 00")
            expect(civ, "07 D0", "FB")
        except RuntimeError as exc:
            raise RuntimeError(f"{name}, SUB {'on' if on else 'off'}: {exc}") from exc


def regression(run: Path, flash: Path, boot_timeout: float) -> None:
    pipes = {name: Pipe(run / name) for name in ("usb", "remote", "panel", "qmp")}
    ports = {name: Civ(pipes[name], single_wire=name == "remote")
             for name in ("usb", "remote")}
    argv = [str(QEMU), "-M", "icom-ic9700", "-kernel", str(flash),
            "-display", "none", "-monitor", "none", "-icount", "shift=1,sleep=off",
            "-rtc", "base=utc,clock=vm",
            "-serial", f"pipe:{run / 'usb'}", "-serial", "null",
            "-serial", f"pipe:{run / 'remote'}", "-serial", "null",
            "-chardev", f"pipe,id=fpctl,path={run / 'panel'}",
            "-qmp", f"pipe:{run / 'qmp'}"]
    # Without EEPROM drives, the machine supplies factory-blank (FF) parts in RAM.
    with (run / "qemu.log").open("w") as log:
        process = subprocess.Popen(argv, stdout=log, stderr=subprocess.STDOUT,
                                   env=dict(os.environ, RZA1H_DEBUG="none"))
        try:
            end = time.monotonic() + boot_timeout
            qmp = Qmp(pipes["qmp"])
            # Match panel.py's startup: two samples parked on main's standby WFI.
            seen = 0
            while time.monotonic() < end:
                registers = qmp.hmp("info registers")
                seen = seen + 1 if "R15=20068c1c" in registers else 0
                if seen == 2:
                    break
                time.sleep(0.5)
            else:
                raise RuntimeError("firmware did not reach standby")
            panel_command(pipes["panel"], "power auto")
            print("Boot: power on confirmed", flush=True)
            # Each UART may drop a request while its driver is initialising. Probe
            # both ports before the assertions; never retry a behavioural assertion.
            for name, civ in ports.items():
                while time.monotonic() < end:
                    try:
                        reply = civ.command(bytes.fromhex("19 00"),
                                            timeout=min(2, end - time.monotonic()))
                    except RuntimeError as exc:
                        if not str(exc).startswith("no CI-V reply"):
                            raise
                        continue
                    if reply == bytes.fromhex("19 00 A2"):
                        break
                    time.sleep(0.5)
                else:
                    raise RuntimeError(f"{name}: CI-V did not become ready")
                print(f"Boot: {name} CI-V ready", flush=True)
            # Band selection emits unsolicited frequency/mode broadcasts by default.
            # Disable those in this disposable boot so our controller cannot collide
            # with them on the single-wire REMOTE bus. This does not change SUB state.
            expect(ports["usb"], "1A 05 01 27 00", "FB")
            check_state(ports, True)  # Detect a changed default before writing SUB state.
            print("PASS: default SUB on", flush=True)
            panel_command(pipes["panel"], "hold SUB_PUSH")
            check_state(ports, False)
            print("PASS: knob hold switches SUB off; 07 D1 refused on both ports", flush=True)
            panel_command(pipes["panel"], "hold SUB_PUSH")
            check_state(ports, True)
            print("PASS: knob hold switches SUB on; 07 D1 accepted on both ports", flush=True)
            # The CI-V setter must share the front-panel state, including across ports.
            expect(ports["usb"], "16 59 00", "FB")
            check_state(ports, False)
            expect(ports["remote"], "16 59 01", "FB")
            check_state(ports, True)
        finally:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
            for pipe in pipes.values():
                pipe.close()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    fw = Path(os.environ.get("ICOM_FW_DIR", REPO / "private/ic9700"))
    ap.add_argument("--flash", type=Path, default=fw / "flash.bin")
    ap.add_argument("--boot-timeout", type=float, default=400)
    args = ap.parse_args()
    if not QEMU.is_file() or not os.access(QEMU, os.X_OK):
        print("UNRUN: qemu-system-arm missing; run qemu/setup.sh")
        return 2
    # Refuse to give a reassuring result against a binary built before these sources.
    if any(p.stat().st_mtime > QEMU.stat().st_mtime
           for root in (REPO / "hw", REPO / "machines")
           for p in root.glob("**/hw/*.[ch]" if root.name == "machines" else "**/*.[ch]")):
        print("UNRUN: qemu-system-arm is older than the sources; run qemu/setup.sh")
        return 2
    if not args.flash.is_file():
        print(f"UNRUN: private firmware missing: {args.flash}; set ICOM_FW_DIR or --flash")
        return 2
    scratch = REPO / "scratch"
    scratch.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="suboff-", dir=scratch) as temp:
        run = Path(temp)
        try:
            regression(run, args.flash.resolve(), args.boot_timeout)
        except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
            print(f"FAIL: {exc}")
            print((run / "qemu.log").read_text(errors="replace")[-2000:])
            return 1
    print("PASS: default SUB on; knob and CI-V off/on; 07 D1 FA/FB on USB and [REMOTE]")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
