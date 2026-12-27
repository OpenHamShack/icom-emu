#!/usr/bin/env python3
"""Trace stock 705E140 REF Adjust through the running IC-705 QEMU machine.

The menu is bypassed: change its u16 RAM setting and request the normal output
rebuild. GDB write watchpoints catch the actual PWM stores before execution;
single-step each store, then verify the firmware's status and output cache.
No firmware instructions or EEPROM files are patched. Numeric evidence and
QEMU logs stay under private/. Requires the pinned locally built QEMU.
"""

from __future__ import annotations

import argparse
import json
import socket
import subprocess
import sys
import tempfile
from pathlib import Path

import probe_boot
from standby_check import Qmp

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "ic7300" / "tools"))
from gdbrsp import GdbRsp  # noqa: E402

USER = 0x203EAAB9
FACTORY = 0x203EBEAF
SERVICE = 0x20380707
DIRTY = 0x203E1B78
STATUS = 0x203E1E8E
CACHE = 0x20380B3E
PWM = 0xFCFF50EE


def run(a, out: Path) -> list[dict]:
    qemu = probe_boot.QEMU_CANDIDATES[0]
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    cmd = [str(qemu), "-M", "icom-ic705", "-display", "none",
           "-kernel", str(a.flash), "-serial", "none", "-monitor", "none",
           "-qmp", "stdio", "-gdb", f"tcp:127.0.0.1:{port}", "-S",
           *probe_boot.board_args(flash=a.flash)]
    rows = []
    with (out / "qemu.log").open("w") as log:
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log)
        g = None
        try:
            q = Qmp(proc, a.secs)
            g = GdbRsp(port=port, timeout=a.secs)

            def u16(addr):
                return int.from_bytes(g.read_memory(addr, 2), "little")

            def put16(addr, value):
                g.write_memory(addr, value.to_bytes(2, "little"))

            def store(phase, expected, pc, value_register):
                g.set_watchpoint(PWM, 2)
                g.cont()
                reply = g.wait_stop()
                regs = g.read_registers()
                assert "watch:" in reply and regs["r15"] == pc, (phase, reply, regs)
                assert regs[value_register] == expected, (phase, regs[value_register], expected)
                assert regs["r1"] + 0xEE == PWM, (phase, regs)
                # QEMU stops before a watched store. Execute it with the
                # watchpoint lifted; reading PWM itself is not an assertion,
                # since the present board has no motor-PWM peripheral model.
                g.remove_watchpoint(PWM, 2)
                g.step()
                assert g.read_registers()["r15"] == pc + 4, "store did not execute"
                if phase != "initial":
                    assert u16(CACHE) == expected, (phase, "wrong output cache")
                    assert u16(STATUS) == expected, (phase, "wrong rebuilt status")
                row = dict(phase=phase, pc=hex(pc), address=hex(PWM), size=2,
                           value=expected, user=u16(USER), factory=u16(FACTORY),
                           service=g.read_memory(SERVICE, 1)[0], vms=q.get("vclock-ms"))
                rows.append(row)
                print(f"{phase}: [{PWM:#010x}] <- {expected:#05x} at {pc:#010x}", flush=True)

            store("initial", 255, 0x2011B42C, "r4")
            g.cont()
            q.until(20000)
            g.interrupt()
            g.wait_stop()
            original = (u16(USER), u16(FACTORY), g.read_memory(SERVICE, 1)[0])
            assert original == (255, 255, 0), ("unexpected blank-EEPROM defaults", original)
            assert u16(CACHE) == 255 and u16(STATUS) == 255, "initial REF did not settle"

            def change(phase, user, factory, service, expected):
                put16(USER, user)
                put16(FACTORY, factory)
                g.write_memory(SERVICE, bytes([service]))
                g.write_memory(DIRTY, b"\x01")
                store(phase, expected, 0x2011B480, "r0")

            for value in (0, 256, 511, 255):
                change(f"user-{value}", value, 255, 0, value)
            change("factory-selected", 301, 77, 1, 77)
            change("user-selected", 301, 77, 0, 301)
            change("restored", *original, original[0])
        finally:
            if g is not None:
                g.close()
            if proc.poll() is None:
                proc.terminate()
            proc.wait(timeout=10)
            (out / "trace.json").write_text(json.dumps(rows, indent=2) + "\n")
    return rows


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--flash", type=Path, default=probe_boot.PRIVATE / "flash.bin")
    ap.add_argument("--out", type=Path, default=probe_boot.REPO / "private" / "out")
    ap.add_argument("--secs", type=int, default=900)
    a = ap.parse_args()
    if not probe_boot.QEMU_CANDIDATES[0].is_file() or not a.flash.is_file():
        ap.error("build pinned QEMU and the private 705E140 flash image first")
    a.out = a.out.resolve()
    if a.out.is_relative_to(probe_boot.REPO) and not a.out.is_relative_to(probe_boot.REPO / "private"):
        ap.error("in-checkout evidence must stay under private/")
    a.out.mkdir(parents=True, exist_ok=True)
    out = Path(tempfile.mkdtemp(prefix="cal-ref-", dir=a.out))
    print(f"run dir: {out}", flush=True)
    try:
        rows = run(a, out)
        assert len(rows) == 8, "incomplete REF trace"
    except (AssertionError, OSError, RuntimeError, TimeoutError) as error:
        print(f"FAIL: REF Adjust: {error}", flush=True)
        return 1
    print("PASS: REF endpoints, midpoint, factory/user selection and restoration")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
