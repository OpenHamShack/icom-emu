#!/usr/bin/env python3
"""Rehearse an IC-7300 JTAG flash recovery on the emulator, end to end.

Bricks an emulated radio on purpose and brings it back with tools/recovery/jtag_flash.py,
driven exactly as it would be on a real radio. The only differences are --target (QEMU's
gdbstub rather than OpenOCD's :3333) and --reset-cmd/--run-cmd (QEMU's monitor rather than
OpenOCD's). Each step prints PASS or FAIL with its time:

  a  boot stock v1.42 to the main screen (the exact regress_boot.sh hash)
  b  `id` reads the EN25Q64's JEDEC ID, 1C 70 17
  c  `dump` the whole 8 MiB, byte-identical to the image the machine booted
  d  brick it: erase the base loader through the stub; the flash change persists across
     a reset, and the radio no longer reaches the main screen
  e  recover: `write` the dump back, `verify`, reset: the main screen returns, and a power
     cycle (a fresh QEMU from the saved flash) boots to the exact regression hash
  f  the same for a corrupted active slot: bytes damaged in slot A, which the slot marker
     selects, and recovered the same way
  x  the stub never started an SPI-mode transfer outside SPI operating mode (the model logs
     one as a guest error; real hardware would ignore it)

The machine runs as regress_boot.sh's does (-icount shift=1, pinned RTC, the PWRK-test
EEPROM, the power key pressed once the firmware waits for it), plus -gdb on a free port,
QMP for screenshots, and `-global rza1h-spibsc.save-file` so that every erase and program
lands in a file: the emulated flash chip, which is what persists across a reset and is
then booted from in a fresh QEMU to stand for a power cycle.

Screenshots and logs go to --work (default ~/.cache/icom-emu/rehearse-<pid>, removed on
PASS unless --keep). Run it through rehearse.sh, which puts it under a memory limit.
"""

from __future__ import annotations

import argparse
import hashlib
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

from PIL import Image, ImageChops

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
TOOLS = REPO / "machines" / "ic7300" / "tools"
sys.path.insert(0, str(TOOLS))
import screenshot as ss  # noqa: E402
from qemu_launch import QEMU, FLASH, RTC_PINNED, free_tcp_port  # noqa: E402
from vdc5_framebuffer_peek import qmp_open, VDC50_BASE, GPIO_PATH  # noqa: E402

JTAG = HERE / "jtag_flash.py"
EEPROM = REPO / "machines" / "ic7300" / "riic2_eeprom_pwrk_test.img"
FLASH_SIZE = 8 << 20
PWRK_WAIT_PC = 0x20029B18        # power_state_pwrk_wait_and_bringup's loop (screenshot.py)
GR2_BLOCK = 0x300
BOOT_SECONDS = 40.0              # regress_boot.sh's wait
BRICK_SECONDS = 20.0
# Rows 0-109 hold the band/mode bar and the frequency. Only those are compared after a
# warm reset in the same QEMU: the emulator shows a "POWER OFF..." dialog lower down after
# any system_reset (the same happens with no flashing at all), so the full-frame hash is
# checked after a power cycle instead.
TOP_ROWS = 110
SLOT_A, SLOT_MARKER = 0x10000, 0x7F0000
SLOT_B_MARKER = b"SX3765 V1.00-003"   # base.dat boots slot B only when this is at 0x7F0000
MD_ERROR = "SPI-mode transfer started with CMNCR.MD=0"


def regress_hash() -> str:
    """The expected main-screen hash, read from regress_boot.sh so the two cannot drift."""
    text = (TOOLS / "regress_boot.sh").read_text()
    return re.search(r"^EXPECTED=([0-9a-f]{64})$", text, re.M).group(1)


class Radio:
    """One QEMU instance: the emulated IC-7300 with its flash chip persisted to a file."""

    def __init__(self, work: Path, flash: Path, tag: str):
        self.port = free_tcp_port()
        self.sock = work / f"{tag}.qmp"
        self.sock.unlink(missing_ok=True)
        self.log = work / f"{tag}-qemu.log"
        self.proc = subprocess.Popen(
            [str(QEMU), "-M", "icom-ic7300", "-nographic", "-kernel", str(flash),
             "-serial", "none", "-monitor", "none", "-M", f"eeprom-image={EEPROM}",
             "-icount", "shift=1", *RTC_PINNED,
             "-qmp", f"unix:{self.sock},server,nowait", "-gdb", f"tcp:127.0.0.1:{self.port}",
             "-global", f"rza1h-spibsc.save-file={flash}",
             "-d", "guest_errors", "-D", str(self.log)],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(50):
            time.sleep(0.1)
            if self.sock.exists():
                break
        ss._rx = b""                # screenshot.py's QMP reply buffer is a module global
        self.qmp = qmp_open(str(self.sock))

    def press_power_when_ready(self, timeout: float = 15.0) -> bool:
        """Press the power key once the firmware waits for it, as screenshot.py does."""
        t0 = time.time()
        while time.time() - t0 < timeout:
            if ss.pc(self.qmp) == PWRK_WAIT_PC:
                break
            time.sleep(0.1)
        else:
            return False
        ss.qmp_cmd(self.qmp, "qom-set", path=GPIO_PATH, property="pwrk-pressed", value=True)
        return True

    def screen(self, out: Path) -> tuple[str | None, Image.Image | None]:
        """Stop, capture the main graphics plane (GR2), resume. (None, None) if the VDC
        has no plane configured, i.e. the LCD is dark."""
        ss.qmp_cmd(self.qmp, "stop")
        try:
            flm2 = ss.read_u32(self.qmp, VDC50_BASE + GR2_BLOCK + 0x0C)
            if not flm2:
                Image.new("RGB", (480, 272)).save(out)
                return None, None
            ss.grab(self.qmp, out.parent, flm2, 960, 480, 272, "565", out)
            raw = (out.parent / f"surf_{flm2:08x}.bin").read_bytes()
            return hashlib.sha256(raw).hexdigest(), Image.open(out).convert("RGB")
        finally:
            ss.qmp_cmd(self.qmp, "cont")

    def guest_errors(self) -> str:
        return self.log.read_text(errors="replace") if self.log.exists() else ""

    def stop(self):
        try:
            self.qmp.close()
        except OSError:
            pass
        self.proc.terminate()
        try:
            self.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait()


class Rehearsal:
    def __init__(self, work: Path, py: str):
        self.work = work
        self.py = py
        self.flash = work / "flash.bin"          # the emulated chip (save-file)
        self.booted = work / "booted.bin"        # what the machine first booted, for step c
        self.dump = work / "dump.bin"
        self.expected = regress_hash()
        self.results: list[tuple[str, bool, float, str]] = []
        self.radio: Radio | None = None
        self.ref_top: Image.Image | None = None
        self.md_errors = 0

    # -- plumbing -----------------------------------------------------------------------

    def jtag(self, *args: str, run_cmd: bool = False) -> tuple[int, str]:
        cmd = [self.py, str(JTAG), "--target", f"127.0.0.1:{self.radio.port}",
               "--reset-cmd", "system_reset", "--run-cmd", "system_reset", *args]
        p = subprocess.run(cmd, capture_output=True, text=True)
        out = p.stdout + p.stderr
        (self.work / "jtag.log").open("a").write(f"$ {' '.join(cmd[1:])}\n{out}\n")
        return p.returncode, out

    def step(self, name: str, title: str, fn) -> bool:
        t0 = time.time()
        try:
            ok, detail = fn()
        except Exception as e:      # a step that crashes is a FAIL, not a traceback
            ok, detail = False, f"{type(e).__name__}: {e}"
        dt = time.time() - t0
        self.results.append((name, ok, dt, title))
        print(f"[{name}] {title:<58} {'PASS' if ok else 'FAIL'} ({dt:5.1f} s)  {detail}",
              flush=True)
        return ok

    def boot(self, tag: str) -> Radio:
        if self.radio:
            self.md_errors += self.radio.guest_errors().count(MD_ERROR)
            self.radio.stop()
        self.radio = Radio(self.work, self.flash, tag)
        return self.radio

    def warm_boot_screen(self, tag: str, seconds: float) -> tuple[str | None, Image.Image | None]:
        """After `jtag_flash.py reboot`: press power if the firmware gets that far, wait,
        capture."""
        pressed = self.radio.press_power_when_ready(timeout=10)
        time.sleep(seconds if pressed else 0)
        if not pressed:
            time.sleep(max(0.0, seconds - 10))
        return self.radio.screen(self.work / f"{tag}.png")

    def is_main_screen_top(self, img: Image.Image | None) -> bool:
        if img is None or self.ref_top is None:
            return False
        box = (0, 0, 480, TOP_ROWS)
        return ImageChops.difference(img.crop(box), self.ref_top).getbbox() is None

    def rate(self, out: str) -> str:
        m = re.search(r"\(([\d.]+ KiB/s)\)", out)
        return m.group(1) if m else "?"

    # -- the steps ----------------------------------------------------------------------

    def a_boot(self):
        r = self.boot("a-boot")
        if not r.press_power_when_ready():
            return False, "firmware never reached the power-key wait"
        time.sleep(BOOT_SECONDS)
        digest, img = r.screen(self.work / "a-main.png")
        if img is not None:
            self.ref_top = img.crop((0, 0, 480, TOP_ROWS))
        return digest == self.expected, f"main screen hash {str(digest)[:16]}... " + \
            ("= regress_boot.sh" if digest == self.expected else f"!= {self.expected[:16]}...")

    def b_id(self):
        rc, out = self.jtag("id")
        ok = rc == 0 and "JEDEC ID 1C 70 17" in out
        return ok, "JEDEC ID 1C 70 17" if ok else out.strip().splitlines()[-1]

    def c_dump(self):
        rc, out = self.jtag("dump", str(self.dump))
        if rc != 0:
            return False, out.strip().splitlines()[-1]
        same = self.dump.read_bytes() == self.booted.read_bytes()
        return same, f"8 MiB {'identical to' if same else 'DIFFERS from'} the booted image, " \
            f"{self.rate(out)}"

    def d_brick(self):
        rc, out = self.jtag("erase", "--addr", "0", "--len", "0x10000",
                            "--backup", str(self.dump))
        if rc != 0:
            return False, "erase failed: " + out.strip().splitlines()[-1]
        rc, out = self.jtag("reboot")
        if rc != 0:
            return False, "reboot failed: " + out.strip().splitlines()[-1]
        chip = self.flash.read_bytes()
        persisted = chip[:0x10000] == b"\xff" * 0x10000 and chip[0x10000:] == \
            self.dump.read_bytes()[0x10000:]
        digest, img = self.warm_boot_screen("d-bricked", BRICK_SECONDS)
        dead = digest != self.expected and not self.is_main_screen_top(img)
        what = "LCD dark (no display plane)" if img is None else "screen is not the main screen"
        return persisted and dead, f"erase persisted across reset: {persisted}; {what}; " \
            "d-bricked.png"

    def recover(self, tag: str):
        rc, out = self.jtag("write", str(self.dump), "--backup", str(self.dump))
        if rc != 0:
            return False, "write failed: " + out.strip().splitlines()[-1]
        wrote = re.search(r"wrote (\d+) bytes in ([\d.]+) s \(([\d.]+ KiB/s)\)", out)
        rc, vout = self.jtag("verify", str(self.dump))
        if rc != 0:
            return False, "verify failed: " + vout.strip().splitlines()[-1]
        rc, _ = self.jtag("reboot")
        digest, img = self.warm_boot_screen(f"{tag}-reset", BOOT_SECONDS)
        warm = self.is_main_screen_top(img)
        self.boot(f"{tag}-powercycle")
        self.radio.press_power_when_ready()
        time.sleep(BOOT_SECONDS)
        cold, _ = self.radio.screen(self.work / f"{tag}-powercycle.png")
        ok = warm and cold == self.expected and self.flash.read_bytes() == \
            self.dump.read_bytes()
        detail = (f"rewrote {wrote.group(1)} bytes ({wrote.group(3)}), verify ok; "
                  if wrote else "") + \
            f"after reset: main screen {'back' if warm else 'MISSING'}; after power " \
            f"cycle: hash {'= regress_boot.sh' if cold == self.expected else 'DIFFERS'}"
        return ok, detail

    def f_slot(self):
        dump = self.dump.read_bytes()
        if dump[SLOT_MARKER:SLOT_MARKER + 16] == SLOT_B_MARKER:
            return False, "the marker selects slot B; this scenario needs slot A active"
        # Damage 4 KiB of slot A's compressed body, just past its length word: base.dat
        # still finds a length and decompresses, but the image it jumps to is garbage.
        sector = bytearray(dump[SLOT_A:SLOT_A + 0x1000])
        for i in range(16, len(sector)):
            sector[i] ^= 0x5A
        junk = self.work / "slot-a-damage.bin"
        junk.write_bytes(bytes(sector))
        rc, out = self.jtag("write", str(junk), "--addr", hex(SLOT_A),
                            "--backup", str(self.dump))
        if rc != 0:
            return False, "corrupting write failed: " + out.strip().splitlines()[-1]
        self.jtag("reboot")
        digest, img = self.warm_boot_screen("f-bricked", BRICK_SECONDS)
        dead = digest != self.expected and not self.is_main_screen_top(img)
        if not dead:
            return False, "radio still reached the main screen with slot A damaged"
        ok, detail = self.recover("f")
        what = "LCD dark" if img is None else "no main screen"
        return ok, f"slot A damaged -> {what} (f-bricked.png); {detail}"

    def x_md(self):
        n = self.md_errors + (self.radio.guest_errors().count(MD_ERROR) if self.radio else 0)
        return n == 0, f"{n} transfer(s) logged outside SPI operating mode"

    def run(self) -> bool:
        shutil.copyfile(FLASH, self.flash)
        with open(self.flash, "r+b") as fh:
            fh.truncate(FLASH_SIZE)         # the chip is 8 MiB; flash.bin pads to 64
        shutil.copyfile(self.flash, self.booted)
        steps = [
            ("a", "boot stock v1.42 to the main screen", self.a_boot),
            ("b", "jtag_flash.py id", self.b_id),
            ("c", "jtag_flash.py dump (8 MiB)", self.c_dump),
            ("d", "brick: erase the base loader, reset", self.d_brick),
            ("e", "recover: write + verify the dump, reset, power cycle",
             lambda: self.recover("e")),
            ("f", "corrupt active slot A, brick, recover the same way", self.f_slot),
        ]
        try:
            for name, title, fn in steps:
                if not self.step(name, title, fn) and name in "abc":
                    break           # nothing later means anything without these
            self.step("x", "no SPIBSC transfer outside SPI operating mode", self.x_md)
        finally:
            if self.radio:
                self.radio.stop()
        ok = all(r[1] for r in self.results)
        total = sum(r[2] for r in self.results)
        print(f"{'PASS' if ok else 'FAIL'}: {sum(r[1] for r in self.results)}/"
              f"{len(self.results)} steps passed in {total:.0f} s; work dir {self.work}",
              flush=True)
        return ok


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--work", help="directory for images, screenshots and logs")
    ap.add_argument("--keep", action="store_true", help="keep the work directory on PASS")
    args = ap.parse_args()
    if not FLASH.exists():
        print(f"no {FLASH}: run machines/ic7300/tools/build_flash.py first")
        return 2
    work = Path(args.work) if args.work else \
        Path.home() / ".cache" / "icom-emu" / f"rehearse-{__import__('os').getpid()}"
    work.mkdir(parents=True, exist_ok=True)
    ok = Rehearsal(work, sys.executable).run()
    if ok and not args.keep:
        shutil.rmtree(work)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
