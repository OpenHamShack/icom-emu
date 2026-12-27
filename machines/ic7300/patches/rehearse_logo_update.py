#!/usr/bin/env python3
"""Rehearse installing a patched logo the way a real radio gets it: dump, SD update, check, restore.

    systemd-run --user --scope -q -p MemoryMax=8G emu/.venv/bin/python3 \\
        machines/ic7300/patches/rehearse_logo_update.py PATCHED.dat \\
        --patched-ref FRAME.png --stock-ref FRAME.png [--work DIR] [--shots DIR]

The steps, each PASS or FAIL, are the real-radio procedure of docs/PATCH-LOGO-IC7300.md run
against the emulator, with QEMU's gdbstub standing in for the JTAG probe:
  a  boot stock v1.42 from an 8 MiB flash chip persisted to a file, filming the stock splash
  b  `jtag_flash.py dump` the whole chip, byte-identical to what was booted; reboot
  c  SET > SD Card > Firmware Update from a card holding PATCHED.dat as IC-7300/7300_142.dat,
     driven by touches on the front-panel socket as a user would; the stock updater checks
     the MD5, writes the inactive slot and restarts the radio by watchdog
  d  the restart shows the patched splash, then the main screen
  e  the chip holds exactly the container's flashed blob in slot B with the slot marker
     set, slot A and the base loader untouched (the base loader is the one-copy region)
  f  a power cycle (a fresh QEMU from the saved chip) shows the patched splash again
  g  `jtag_flash.py write` the dump back, verify, reboot: the stock splash returns and the
     chip equals the dump byte for byte
--patched-ref and --stock-ref are held-splash frames from capture_splash.py (the fast path):
a step passes when some frame's logo band matches the reference exactly. They are Icom's
pixels, so they live outside the repo, like every screenshot here.

No -icount: SD-card work stalls under it (machines/ic7300/README.md). Frames are saved to
--shots (one a second, per step) and the chip, the dump and logs to --work (default
build/icom-emu-logo-rehearsal-<pid>).
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import time
from pathlib import Path

from PIL import Image, ImageChops

HERE = Path(__file__).resolve().parent
MACHINE = HERE.parent
REPO = MACHINE.parents[1]
TOOLS = MACHINE / "tools"
sys.path.insert(0, str(TOOLS))
sys.path.insert(0, str(REPO / "tools"))
import screenshot as ss  # noqa: E402
from build_sdcard import build as build_sdcard  # noqa: E402
from fp import FrontPanel  # noqa: E402
from qemu_launch import QEMU, RTC_PINNED, free_tcp_port  # noqa: E402
from vdc5_framebuffer_peek import GPIO_PATH, qmp_open  # noqa: E402

PY = sys.executable
JTAG = REPO / "tools" / "recovery" / "jtag_flash.py"
BUILD_FLASH = TOOLS / "build_flash.py"
EEPROM = MACHINE / "riic2_eeprom_pwrk_test.img"
STOCK_DAT = Path(os.environ.get("ICOM_FW_DIR", REPO / "private" / "ic7300")) / "7300_142.dat"
FLASH_SIZE = 8 << 20
PWRK_WAIT_PC = 0x20029B18
SLOT_A, SLOT_B, SLOT_MARKER = 0x10000, 0x400000, 0x7F0000
SLOT_B_MARKER = b"SX3765 V1.00-003"
CONTAINER_HEADER = 0x2C
# Where the ring and wordmark can be: the band compared against the reference frames.
LOGO_BAND = (100, 56, 380, 150)

# The menu path, as touches on the 480x272 LCD (found by hand on the emulator, 2026-11-22).
# Each is (x, y, hold seconds, wait after, what it is).
UPDATE_TOUCHES = [
    (430, 180, 0.2, 1.5, "MENU page 1: SET"),
    (450, 160, 0.2, 1.5, "SET: page down to 2/2"),
    (200, 117, 0.2, 1.5, "SET 2/2: SD Card"),
    (450, 160, 0.2, 1.5, "SD CARD: page down to 2/2"),
    (200, 117, 0.2, 2.0, "SD CARD 2/2: Firmware Update"),
    (450, 160, 0.2, 1.5, "warning: page down to 2/2"),
    (212, 242, 0.2, 1.5, "Do you agree: YES"),
    (357, 192, 0.2, 3.0, "Make a backup first: NO"),
    (200, 55, 0.2, 2.0, "file list: 7300_142"),
]
# Then YES (212, 242) is held until the update starts. How long that takes varies: jeskko
# held 1.5 s, a fresh webpanel needed 3 s, a busier run 5 s (the hold seems to be counted
# in UI frames, which slow down under load). So hold until the screen moves on from the
# greyed button, up to MAX_HOLD, as a user would watch it.
YES = (212, 242)
MAX_HOLD = 15.0


class Radio:
    """One QEMU: the IC-7300 with its flash chip in a file, an SD card, QMP, the front-panel
    socket and a gdbstub (the JTAG stand-in)."""

    def __init__(self, work: Path, chip: Path, sd: Path, tag: str):
        self.port = free_tcp_port()
        self.qmp_path = work / f"{tag}.qmp"
        self.fp_path = work / f"{tag}.fp"
        for p in (self.qmp_path, self.fp_path):
            p.unlink(missing_ok=True)
        self.log = open(work / f"{tag}-qemu.log", "w")
        self.proc = subprocess.Popen(
            [str(QEMU), "-M", "icom-ic7300", "-display", "none", "-kernel", str(chip),
             "-serial", "none", "-monitor", "none", "-M", f"eeprom-image={EEPROM}", *RTC_PINNED,
             "-qmp", f"unix:{self.qmp_path},server,nowait",
             "-chardev", f"socket,id=fpctl,path={self.fp_path},server=on,wait=off",
             "-gdb", f"tcp:127.0.0.1:{self.port}",
             "-global", f"rza1h-spibsc.save-file={chip}",
             "-drive", f"if=sd,format=raw,file={sd}"],
            stdin=subprocess.DEVNULL, stdout=self.log, stderr=self.log,
            # spibsc logs every erase, which is how step e tells "base loader skipped" from
            # "base loader rewritten with the same bytes" -- the chip contents cannot.
            env=dict(os.environ, RZA1H_DEBUG="spibsc"))
        for _ in range(50):
            time.sleep(0.1)
            if self.qmp_path.exists() and self.fp_path.exists():
                break
        ss._rx = b""                # screenshot.py's QMP reply buffer is a module global
        self.qmp = qmp_open(str(self.qmp_path))
        self.fp = FrontPanel(str(self.fp_path))
        self.ppm = work / f"{tag}.ppm"

    def press_power_when_ready(self, timeout: float = 20.0) -> bool:
        t0 = time.time()
        while time.time() - t0 < timeout:
            if ss.pc(self.qmp) == PWRK_WAIT_PC:
                ss.qmp_cmd(self.qmp, "qom-set", path=GPIO_PATH, property="pwrk-pressed",
                           value=True)
                return True
            time.sleep(0.1)
        return False

    def screen(self) -> Image.Image:
        ss.qmp_cmd(self.qmp, "screendump", filename=str(self.ppm))
        return Image.open(self.ppm).convert("RGB")

    def film(self, out: Path, seconds: int, power: bool = False) -> list[Image.Image]:
        """One frame a second for `seconds`, saved as out/fNNN.png. With `power`, also press
        the power key whenever the boot code waits for it (after any reset)."""
        out.mkdir(parents=True, exist_ok=True)
        frames, t0 = [], time.time()
        for i in range(seconds):
            if power and ss.pc(self.qmp) == PWRK_WAIT_PC:
                ss.qmp_cmd(self.qmp, "qom-set", path=GPIO_PATH, property="pwrk-pressed",
                           value=True)
            img = self.screen()
            img.save(out / f"f{i:03d}.png")
            frames.append(img)
            time.sleep(max(0.0, t0 + i + 1 - time.time()))
        return frames

    def stop(self):
        for c in (self.qmp, self.fp.sock):
            try:
                c.close()
            except OSError:
                pass
        self.proc.terminate()
        try:
            self.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait()


def band(img: Image.Image) -> Image.Image:
    return img.crop(LOGO_BAND)


def shows(frames: list[Image.Image], ref: Image.Image) -> int | None:
    """Index of the first frame whose logo band equals the reference's, else None."""
    want = band(ref)
    for i, f in enumerate(frames):
        if ImageChops.difference(band(f), want).getbbox() is None:
            return i
    return None


def is_main(img: Image.Image, ref: Image.Image) -> bool:
    """The main screen's frequency block (rows 30-110, below the clock) as in `ref`."""
    box = (0, 30, 480, 110)
    return ImageChops.difference(img.crop(box), ref.crop(box)).getbbox() is None


class Rehearsal:
    def __init__(self, args):
        self.args = args
        self.work = Path(args.work)
        self.shots = Path(args.shots) if args.shots else self.work / "shots"
        self.chip = self.work / "chip.bin"
        self.dump = self.work / "dump.bin"
        self.sd = self.work / "sd.img"
        self.dat = Path(args.patched).read_bytes()
        self.patched_ref = Image.open(args.patched_ref).convert("RGB")
        self.stock_ref = Image.open(args.stock_ref).convert("RGB")
        self.radio: Radio | None = None
        self.main_ref: Image.Image | None = None
        self.results: list[tuple[str, bool]] = []

    def boot(self, tag: str) -> Radio:
        if self.radio:
            self.radio.stop()
        self.radio = Radio(self.work, self.chip, self.sd, tag)
        return self.radio

    def jtag(self, *args: str) -> tuple[int, str]:
        cmd = [PY, str(JTAG), "--target", f"127.0.0.1:{self.radio.port}",
               "--reset-cmd", "system_reset", "--run-cmd", "system_reset", *args]
        p = subprocess.run(cmd, capture_output=True, text=True)
        out = p.stdout + p.stderr
        with open(self.work / "jtag.log", "a") as log:
            log.write(f"$ {' '.join(cmd[1:])}\n{out}\n")
        return p.returncode, out

    def step(self, name: str, title: str, fn) -> bool:
        t0 = time.time()
        try:
            ok, detail = fn()
        except Exception as e:
            ok, detail = False, f"{type(e).__name__}: {e}"
        self.results.append((name, ok))
        print(f"[{name}] {title:<52} {'PASS' if ok else 'FAIL'} ({time.time() - t0:5.0f} s)  "
              f"{detail}", flush=True)
        return ok

    # -- steps ------------------------------------------------------------------------

    def a_boot(self):
        r = self.boot("a")
        if not r.press_power_when_ready():
            return False, "never reached the power-key wait"
        frames = r.film(self.shots / "a-stock-boot", 25)
        self.main_ref = frames[-1]
        i = shows(frames, self.stock_ref)
        return i is not None, f"stock splash at frame {i} ({self.shots / 'a-stock-boot'})"

    def b_dump(self):
        booted = self.chip.read_bytes()
        rc, out = self.jtag("dump", str(self.dump))
        if rc != 0:
            return False, out.strip().splitlines()[-1]
        same = self.dump.read_bytes() == booted
        rc, out = self.jtag("reboot")
        # Release the power key first: it is still "pressed" from the first boot, and a
        # reset must see a fresh press, as a cold boot does.
        self.release_power()
        at = self.wait_main(self.shots / "b-reboot", 120)
        # The SD card mounts some seconds after the main screen; touches before that, or
        # during the splash, are lost.
        time.sleep(15)
        return same and rc == 0 and at is not None, \
            f"8 MiB dump {'identical to' if same else 'DIFFERS from'} the booted chip; " \
            f"rebooted, main screen {'after %d s' % at if at is not None else 'NEVER came back'}"

    def wait_main(self, out: Path, seconds: int) -> int | None:
        """Film until the main screen is up (pressing power whenever the boot code waits
        for it); the seconds it took, or None."""
        out.mkdir(parents=True, exist_ok=True)
        t0 = time.time()
        for i in range(seconds):
            if ss.pc(self.radio.qmp) == PWRK_WAIT_PC:
                ss.qmp_cmd(self.radio.qmp, "qom-set", path=GPIO_PATH,
                           property="pwrk-pressed", value=True)
            img = self.radio.screen()
            img.save(out / f"f{i:03d}.png")
            if is_main(img, self.main_ref):
                return i
            time.sleep(max(0.0, t0 + i + 1 - time.time()))
        return None

    def c_update(self):
        r = self.radio
        r.fp.press("MENU")
        time.sleep(1.5)
        for x, y, hold, wait, what in UPDATE_TOUCHES:
            r.fp.touch(x, y, hold)
            time.sleep(wait)
        r.fp.raw(f"touch {YES[0]} {YES[1]}")
        t0 = time.time()
        time.sleep(0.5)
        greyed = r.screen()
        while time.time() - t0 < MAX_HOLD:
            time.sleep(0.5)
            now = r.screen()
            if ImageChops.difference(now, greyed).getbbox():
                break
        held = time.time() - t0
        r.fp.raw("release")
        greyed.save(self.shots / "c-yes-held.png")
        now.save(self.shots / "c-update-started.png")
        started = held < MAX_HOLD
        return started, f"YES held {held:.1f} s; " + \
            ("the update started (c-update-started.png)" if started else "nothing happened")

    def release_power(self):
        ss.qmp_cmd(self.radio.qmp, "qom-set", path=GPIO_PATH, property="pwrk-pressed",
                   value=False)

    def d_restart(self):
        self.release_power()    # so the watchdog restart sees a fresh press (see b_dump)
        frames = self.radio.film(self.shots / "d-update-and-restart", self.args.update_seconds,
                                 power=True)
        i = shows(frames, self.patched_ref)
        return i is not None, f"patched splash at frame {i} " \
            f"({self.shots / 'd-update-and-restart'})"

    def e_chip(self):
        chip, dump = self.chip.read_bytes(), self.dump.read_bytes()
        size1 = int.from_bytes(self.dat[0x10:0x14], "little")
        blob = self.dat[CONTAINER_HEADER + SLOT_A: CONTAINER_HEADER + size1]
        checks = {
            "slot B = the container's blob": chip[SLOT_B: SLOT_B + len(blob)] == blob,
            "marker selects slot B": chip[SLOT_MARKER: SLOT_MARKER + 16] == SLOT_B_MARKER,
            "base loader untouched": chip[:SLOT_A] == dump[:SLOT_A],
            "slot A untouched": chip[SLOT_A:SLOT_B] == dump[SLOT_A:SLOT_B],
        }
        erases = re.findall(r"erase (\d+)K at 0x([0-9a-f]+)", (self.work / "a-qemu.log").read_text())
        spans = [(int(a, 16), int(a, 16) + int(k) * 1024) for k, a in erases]
        checks["base loader never erased"] = not any(lo < SLOT_A for lo, _ in spans)
        bad = [k for k, v in checks.items() if not v]
        erased = sum(hi - lo for lo, hi in spans)
        lo = min((lo for lo, _ in spans), default=0)
        hi = max((hi for _, hi in spans), default=0)
        listed = "; ".join(f"{k}: {'yes' if v else 'NO'}" for k, v in checks.items())
        return not bad, f"{len(spans)} erases ({erased // 1024} KiB) in 0x{lo:06x}-0x{hi:06x}; " \
            f"{listed}"

    def f_power_cycle(self):
        r = self.boot("f")
        if not r.press_power_when_ready():
            return False, "never reached the power-key wait"
        frames = r.film(self.shots / "f-power-cycle", 25)
        i = shows(frames, self.patched_ref)
        return i is not None, f"patched splash at frame {i} ({self.shots / 'f-power-cycle'})"

    def g_restore(self):
        rc, out = self.jtag("write", str(self.dump), "--backup", str(self.dump))
        if rc != 0:
            return False, "write failed: " + out.strip().splitlines()[-1]
        wrote = [ln for ln in out.splitlines() if "wrote" in ln or "skipp" in ln]
        rc, vout = self.jtag("verify", str(self.dump))
        if rc != 0:
            return False, "verify failed: " + vout.strip().splitlines()[-1]
        self.jtag("reboot")
        self.release_power()
        frames = self.radio.film(self.shots / "g-restored", 25, power=True)
        i = shows(frames, self.stock_ref)
        same = self.chip.read_bytes() == self.dump.read_bytes()
        return i is not None and same, f"{wrote[-1].strip() if wrote else ''}; stock splash " \
            f"at frame {i}; chip {'=' if same else '!='} dump ({self.shots / 'g-restored'})"

    def run(self) -> bool:
        self.work.mkdir(parents=True, exist_ok=True)
        self.shots.mkdir(parents=True, exist_ok=True)
        subprocess.run([PY, str(BUILD_FLASH), str(STOCK_DAT), str(self.chip)], check=True,
                       stdout=subprocess.DEVNULL)
        with open(self.chip, "r+b") as fh:
            fh.truncate(FLASH_SIZE)          # the chip is 8 MiB; build_flash pads to 64
        os.environ["PATH"] += ":/usr/sbin:/sbin"   # sfdisk/mkfs.vfat for build_sdcard
        build_sdcard(self.sd, 128, Path(self.args.patched), "7300_142.dat")
        steps = [
            ("a", "boot stock, film the splash", self.a_boot),
            ("b", "jtag_flash.py dump, reboot", self.b_dump),
            ("c", "SET > SD Card > Firmware Update > YES", self.c_update),
            ("d", "update, restart: patched splash", self.d_restart),
            ("e", "chip: slot B written, base loader untouched", self.e_chip),
            ("f", "power cycle: patched splash again", self.f_power_cycle),
            ("g", "jtag_flash.py write the dump back: stock splash", self.g_restore),
        ]
        try:
            for name, title, fn in steps:
                if not self.step(name, title, fn) and name in "abcd":
                    break
        finally:
            if self.radio:
                self.radio.stop()
        ok = len(self.results) == len(steps) and all(r[1] for r in self.results)
        print(f"{'PASS' if ok else 'FAIL'}: work {self.work}, frames {self.shots}", flush=True)
        return ok


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("patched", help="the patched container (make_logo_patch.py output)")
    ap.add_argument("--patched-ref", required=True, help="held-splash frame of the patch")
    ap.add_argument("--stock-ref", required=True, help="held-splash frame of stock v1.42")
    ap.add_argument("--work", default=str(Path.home() / "build" / f"icom-emu-logo-rehearsal-{os.getpid()}"))
    ap.add_argument("--shots", help="where frames go (default WORK/shots)")
    # The emulator writes about 8 KiB/s here: some 300 s for the 2.3 MiB slot, then the restart.
    ap.add_argument("--update-seconds", type=int, default=480,
                    help="how long to film the update and restart")
    args = ap.parse_args()
    return 0 if Rehearsal(args).run() else 1


if __name__ == "__main__":
    raise SystemExit(main())
