"""Shared QEMU launch helper for machines/ic7300/'s tools.

Built 2026-09-09 alongside the job-ring-overflow fix (README-history.md's newest sections):
a real emulation-timing-realism fix paired with `ostm.c`'s real, schematic-confirmed
OSTM_FREQ_HZ. Before this, every tool script had its own copy-pasted `subprocess.Popen([...])`
launch line -- one shared place means a future machine-wide default only needs updating once.
"""

from __future__ import annotations

import socket
import subprocess
from pathlib import Path

import gdbrsp

HERE = Path(__file__).resolve().parent.parent
QEMU = HERE.parents[1] / "qemu" / "qemu-src" / "build" / "qemu-system-arm"
FLASH = HERE / "flash.bin"

# 2026-09-23: switched from shift=auto -- under shift=auto main_idle_loop starves the renderer after the boot splash (see README.md 2026-09-23 Status); shift=1 = 2ns/insn ~ the real 400MHz Cortex-A9.
# See README.md's "Running it" section for why this is the recommended default now.
DEFAULT_ICOUNT = "shift=1"

# 2026-11-21: since riic_v2.c the firmware really reads the RX-8803 RTC, so the main screen's
# clock shows whatever time QEMU's RTC says -- the host's wall clock by default, which makes
# every screenshot differ. The comparison tools (screenshot.py, so regress_boot.sh;
# bench_boot.py) pin it to a fixed date that runs on the virtual clock; with it the stored
# regression hash still matches. Interactive tools (run_gui.py, webpanel.py) keep wall time.
RTC_PINNED = ["-rtc", "base=2026-01-01T00:00:00,clock=vm"]


def free_tcp_port() -> int:
    """A TCP port on 127.0.0.1 that nothing is listening on right now."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def gdb_args() -> list[str]:
    """`-gdb` on a free localhost port, which also becomes GdbRsp()'s default port.

    2026-11-21: was a fixed `-gdb tcp::1234` in every tool, which collides as soon as two
    sessions (or two tools) run QEMU on the same machine. The port is free when chosen; QEMU
    binds it a moment later, a race too narrow to matter in practice.
    """
    port = free_tcp_port()
    gdbrsp.DEFAULT_PORT = port
    return ["-gdb", f"tcp:127.0.0.1:{port}"]


def launch_qemu(
    extra_args: list[str] | None = None,
    *,
    icount: str | None = DEFAULT_ICOUNT,
    stdout=subprocess.DEVNULL,
    stderr=subprocess.DEVNULL,
) -> subprocess.Popen:
    """Launch a fresh `icom-ic7300` QEMU instance stopped at reset (`-S`, GDB on a free port --
    see gdb_args(); `proc.gdb_port` has it and GdbRsp() connects there by default), with this
    machine's own recommended defaults plus whatever `extra_args` the caller needs (e.g.
    `-M eeprom-image=...`).

    Pass `icount=None` to opt out (e.g. for an A/B comparison against the old, unthrottled
    timing model, or for a quick trial that never runs long enough to need it and would
    otherwise just run slower for no benefit).
    """
    args = [
        str(QEMU), "-M", "icom-ic7300", "-nographic", "-kernel", str(FLASH),
        "-serial", "none", "-monitor", "none", "-S", *gdb_args(),
    ]
    if icount:
        args += ["-icount", icount]
    args += RTC_PINNED
    args += extra_args or []
    proc = subprocess.Popen(
        args, stdin=subprocess.DEVNULL, stdout=stdout, stderr=stderr,
    )
    proc.gdb_port = gdbrsp.DEFAULT_PORT
    return proc
