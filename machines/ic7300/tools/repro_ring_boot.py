#!/usr/bin/env python3
"""Stress SDK-style boots with the SDK's real launch helper, loader and populated card.

Build the SDK inputs first with sdk/tools/test_sdk_emu.sh. Then, from the repo root:

    emu/.venv/bin/python3 machines/ic7300/tools/repro_ring_boot.py -n 120 -j 12

Each boot gets a fresh card copy and a separate process (hence private QMP/fpctl sockets
and QMP reply buffers). PASS requires a running RTOS clock past --guest-seconds and the
loader's completed boot tile scan. The known 1.42 overflow trap is counted separately;
any other timeout or emulator failure also makes the run fail. No firmware is patched
and no transmission is requested. Cards and logs stay in ignored scratch/, never tasks/.

--icount off reproduces the old host-clock launches; the default comes from the SDK
helper, including HB_ICOUNT overrides. --timeout is a wall-clock bound for hangs.
"""

from __future__ import annotations

import argparse
import multiprocessing
import re
import shutil
import subprocess
import sys
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / "sdk/loader"))
import test_emu as lt  # noqa: E402

OVERFLOW_PC = 0x200B93FC             # IC-7300 1.42, fatal job-ring overflow (r0=2)


def positive_int(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be positive")
    return number


def positive_float(value: str) -> float:
    number = float(value)
    if not 0 < number < float("inf"):
        raise argparse.ArgumentTypeError("must be finite and positive")
    return number


def boot(number: int, opts: dict) -> tuple[int, str, float, str]:
    started = time.monotonic()
    work = Path(opts["work"]) / f"boot-{number:04d}"
    work.mkdir()
    card = work / "sdcard.img"
    proc, q = None, None
    regs, tick, scanned = {}, None, None
    try:
        shutil.copyfile(opts["sd"], card)
        with (work / "qemu.log").open("w") as log:
            proc = lt.launch_qemu(Path(opts["flash"]), card, stderr=log,
                                  icount=opts["icount"])
            deadline = started + opts["timeout"]
            # Wait for sockets without letting a dead emulator consume the timeout.
            while not Path(lt.QMP).exists() or not Path(lt.FPS).exists():
                if proc.poll() is not None:
                    raise RuntimeError(f"QEMU exited {proc.returncode}")
                if time.monotonic() >= deadline:
                    raise TimeoutError("QMP/fpctl sockets did not appear")
                time.sleep(0.05)
            q = lt.qmp_open(lt.QMP)
            q.settimeout(10)

            def cmd(command: str, **arguments):
                reply = lt.qmp_cmd(q, command, **arguments)
                if "error" in reply:
                    raise RuntimeError(str(reply["error"]))
                return reply["return"]

            def word(addr: int) -> int:
                text = cmd("human-monitor-command", **{"command-line": f"xp /1wx {addr:#x}"})
                return int(text.split(":", 1)[1].split()[0], 16)

            previous, ticking, pressed = None, False, False
            while time.monotonic() < deadline:
                if proc.poll() is not None:
                    raise RuntimeError(f"QEMU exited {proc.returncode}")
                text = cmd("human-monitor-command", **{"command-line": "info registers"})
                regs = {int(r): int(v, 16) for r, v in
                        re.findall(r"R(\d{2})=([0-9a-fA-F]+)", text)}
                if regs.get(15) == OVERFLOW_PC and regs.get(0) == 2:
                    return number, "FREEZE", time.monotonic() - started, (
                        f"pc={regs[15]:#x} r0=2 lr={regs.get(14, 0):#x}")
                led = cmd("qom-get", path="/machine/frontpanel", property="power-led")
                if not led and not pressed and lt.waiting_for_power(q):
                    cmd("qom-set", path="/machine", property="pwrk-pressed", value=True)
                    pressed = True
                if led and pressed:
                    cmd("qom-set", path="/machine", property="pwrk-pressed", value=False)
                    pressed = False
                tick = word(lt.RTOS_TICK)
                # Early RAM may hold 0xffffxxxx; require a small positive step in
                # the live clock before accepting any elapsed guest time.
                if previous is not None and 0 < tick - previous < 10000:
                    ticking = True
                previous = tick
                scanned = word(opts["scan_addr"]) & 0xff
                if led and ticking and opts["guest_seconds"] * 1000 <= tick < 0x80000000 and scanned == 1:
                    return number, "PASS", time.monotonic() - started, f"guest={tick / 1000:.3f}s tiles=1"
                time.sleep(0.1)
            raise TimeoutError(f"guest={tick}ms tiles={scanned} pc={regs.get(15, 0):#x} "
                               f"r0={regs.get(0, 0):#x} lr={regs.get(14, 0):#x}")
    except Exception as exc:
        return number, "FAIL", time.monotonic() - started, f"{type(exc).__name__}: {exc}"
    finally:
        if q is not None:
            q.close()
        if proc is not None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
        card.unlink(missing_ok=True)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("-n", "--boots", type=positive_int, default=120)
    ap.add_argument("-j", "--jobs", type=positive_int, default=12)
    ap.add_argument("--flash", type=Path, default=lt.SCRATCH / "flash.bin")
    ap.add_argument("--sd", type=Path, default=lt.SCRATCH / "sdcard.img")
    ap.add_argument("--loader-elf", type=Path, default=REPO / "sdk/loader/build/loader.elf")
    ap.add_argument("--guest-seconds", type=positive_float, default=35.0)
    ap.add_argument("--timeout", type=positive_float, default=180.0)
    ap.add_argument("--icount", help="SPEC or off; default: SDK helper / HB_ICOUNT")
    ap.add_argument("--work", type=Path, default=REPO / "scratch/ring-boot")
    args = ap.parse_args()
    for path in (lt.QEMU, args.flash, args.sd, args.loader_elf,
                 REPO / "machines/ic7300/riic2_eeprom.img"):
        if not path.is_file():
            ap.error(f"missing {path}; build SDK inputs first")
    # Refuse an existing run directory rather than overwrite its evidence.
    args.work.mkdir(parents=True, exist_ok=False)
    opts = {key: str(value.resolve()) if isinstance(value, Path) else value
            for key, value in vars(args).items()}
    opts["scan_addr"] = lt.nm(args.loader_elf)["g_tiles_scanned"]
    print(f"SDK boot stress: fw={lt.PROFILE.version} boots={args.boots} jobs={args.jobs} "
          f"icount={lt.icount_args(args.icount) or 'off'} guest>={args.guest_seconds:g}s", flush=True)
    started = time.monotonic()
    counts = dict(PASS=0, FREEZE=0, FAIL=0)
    # spawn avoids inheriting the parent's module-global socket directory/buffer.
    with (args.work / "results.log").open("w") as report, ProcessPoolExecutor(
            max_workers=args.jobs, mp_context=multiprocessing.get_context("spawn")) as pool:
        futures = [pool.submit(boot, n, opts) for n in range(1, args.boots + 1)]
        for future in as_completed(futures):
            number, verdict, elapsed, detail = future.result()
            counts[verdict] += 1
            line = f"boot {number:3d}/{args.boots}: {verdict} {elapsed:.1f}s {detail}"
            print(line, flush=True)
            print(line, file=report, flush=True)
        summary = (f"{counts['PASS']}/{args.boots} passed, {counts['FREEZE']} freezes, "
                   f"{counts['FAIL']} failed; jobs={args.jobs}; wall={time.monotonic() - started:.1f}s")
        print(summary, flush=True)
        print(summary, file=report)
    return 0 if counts["PASS"] == args.boots else 1


if __name__ == "__main__":
    sys.exit(main())
