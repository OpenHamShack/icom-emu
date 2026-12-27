#!/usr/bin/env python3
"""An emulated SD-card firmware update on the stock IC-7300, with every flash command logged.

    bash -c '"$PY" machines/ic7300/tools/sd_update.py 141 142'
    sd_update.py FROM TO [--tamper KIND] [--marker-test] [--update-seconds N] [--out DIR]

FROM and TO are releases (`141` means private/ic7300/7300_141.dat, or a path to a .dat).
FROM's flash is built into a scratch directory (private/ is never written); TO's .dat, after
any --tamper, goes on a card as IC-7300/7300_142.dat. The radio boots FROM, and the stock
menus are driven by touches, as rehearse_logo_update.py does: MENU > SET > SD Card >
Firmware Update > YES > no backup > the file > hold YES. Then:

  update   frames every 2 s for --update-seconds, pressing POWER whenever the boot code waits
           for it (the watchdog restart after a successful update)
  version  which release is running: the "IC-7300 Ver" literal in RAM
  summary  flash_update_summary.py over the spibsc log and the chip before/after
  cycle    a power cycle (a fresh QEMU from the saved chip) and the version again
  marker   with --marker-test: dump the chip over the gdbstub with tools/recovery/jtag_flash.py
           (the JTAG stand-in), erase only the 4 KiB holding the slot marker at 0x7F0000,
           reboot, version; then write the 16 bytes the marker held back, reboot, version

--tamper changes TO's container in a scratch copy, so that each of the updater's checks can
be offered one fault at a time (notes/firmware-update.md, "The file check"):
  trailer        last byte of the 2-byte end marker "7e"
  magic          first byte of "3wfU"
  version-digit  header byte 0x0f, another digit (the file's component version no longer
                 matches what the radio reports)
  version-char   header byte 0x0f, a letter (not in the [0-9.] set the check allows)
  md5            one byte of the stored MD5 of the bootstrap+body (no data changed)
  boot-md5       as md5, and also one erased padding byte in the bootstrap (0xFF -> 0xFE at
                 bootstrap offset 0x8000), so the bootstrap block differs from the radio's
  boot-resealed  that bootstrap byte with the MD5 re-sealed: a valid file whose bootstrap
                 differs, the path where the marker is written before the MD5 compare
None of these touch the payload MD5s except md5/boot-md5, which break them on purpose
(boot-resealed fixes it again): the
header and trailer lie outside every MD5, so the first four need no re-sealing.

What comes home in --out ($RUNNER_OUT under the build-host runner): frames (Icom's screen, so never
commit them), qemu logs, summary.txt and results.txt. No firmware bytes.

No -icount: SD-card work stalls under it (machines/ic7300/README.md).
"""

from __future__ import annotations

import argparse
import hashlib
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

from PIL import Image, ImageChops

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
sys.path.insert(0, str(HERE))
import screenshot as ss  # noqa: E402
from build_sdcard import build as build_sdcard  # noqa: E402
from fp import FrontPanel  # noqa: E402
from qemu_launch import QEMU, RTC_PINNED, free_tcp_port  # noqa: E402
from vdc5_framebuffer_peek import GPIO_PATH, qmp_open  # noqa: E402


PY = sys.executable
JTAG = REPO / "tools" / "recovery" / "jtag_flash.py"
BUILD_FLASH = HERE / "build_flash.py"
SUMMARY = HERE / "flash_update_summary.py"
EEPROM = HERE.parent / "riic2_eeprom_pwrk_test.img"
FW_DIR = Path(os.environ.get("ICOM_FW_DIR", REPO / "private" / "ic7300"))
FLASH_SIZE = 8 << 20
MARKER = 0x7F0000
BODY_RAM, BODY_SPAN = 0x20005000, 0x400000
VERSION_RE = re.compile(rb"IC-7300 Ver\x00(\d\.\d\d)")

# The same touches as rehearse_logo_update.py (found by hand on 1.42, 2026-11-22); 1.41's
# menus are laid out the same.
UPDATE_TOUCHES = [
    (430, 180, 0.2, 1.5, "MENU page 1: SET"),
    (450, 160, 0.2, 1.5, "SET: page down to 2/2"),
    (200, 117, 0.2, 1.5, "SET 2/2: SD Card"),
    (450, 160, 0.2, 1.5, "SD CARD: page down to 2/2"),
    (200, 117, 0.2, 2.0, "SD CARD 2/2: Firmware Update"),
    (450, 160, 0.2, 1.5, "warning: page down to 2/2"),
    (212, 242, 0.2, 1.5, "Do you agree: YES"),
    (357, 192, 0.2, 3.0, "Make a backup first: NO"),
    (200, 55, 0.2, 2.0, "file list: the first file"),
]
YES = (212, 242)
MAX_HOLD = 15.0


def confirm_screen(img: Image.Image) -> bool:
    """The update's last confirmation: a yellow page (sampled left of the YES/NO buttons)."""
    r, g, b = img.getpixel((40, 200))
    return r > 200 and g > 200 and b < 80


def dat_path(name: str) -> Path:
    p = Path(name)
    return p if p.exists() else FW_DIR / f"7300_{name}.dat"


def tamper(dat: bytearray, kind: str) -> str:
    """Apply one fault to a container; say what was changed (offsets only, no bytes)."""
    size1 = int.from_bytes(dat[0x10:0x14], "little")
    md5_at = 0x2C + size1           # the bootstrap+body MD5 (notes/firmware-update.md)
    if kind == "trailer":
        dat[-1] ^= 0x01
        return f"trailer byte at 0x{len(dat) - 1:x} changed"
    if kind == "magic":
        dat[0] ^= 0x01
        return "magic byte 0 changed"
    if kind == "version-digit":
        dat[0x0F] = ord("7") if dat[0x0F] != ord("7") else ord("8")
        return "header byte 0x0f set to another digit"
    if kind == "version-char":
        dat[0x0F] = ord("X")
        return "header byte 0x0f set to a letter"
    if kind in ("md5", "boot-md5"):
        dat[md5_at] ^= 0x01
        what = f"stored MD5 byte at 0x{md5_at:x} changed"
        if kind == "boot-md5":
            pad = 0x2C + 0x8000
            if dat[pad] != 0xFF:
                raise SystemExit("bootstrap offset 0x8000 is not erased padding in this release")
            dat[pad] = 0xFE
            what += "; bootstrap padding byte at file 0x802c 0xff -> 0xfe"
        return what
    if kind == "boot-resealed":
        # A bootstrap that differs from the radio's but a file that is otherwise valid: the
        # one path where the updater writes the slot marker straight after the body, before
        # its own MD5 compare and before any DSP/FPGA phase (firmware-update.md).
        pad = 0x2C + 0x8000
        if dat[pad] != 0xFF:
            raise SystemExit("bootstrap offset 0x8000 is not erased padding in this release")
        dat[pad] = 0xFE
        dat[md5_at:md5_at + 16] = hashlib.md5(dat[0x2C:md5_at]).digest()
        return "bootstrap padding byte at file 0x802c 0xff -> 0xfe, MD5 re-sealed"
    raise SystemExit(f"unknown --tamper {kind}")


class Radio:
    """One QEMU: the chip in a file (saved after every erase/program), the card, QMP, the
    front-panel socket and a gdbstub (the JTAG stand-in), spibsc logging on."""

    def __init__(self, work: Path, chip: Path, sd: Path, eeprom: Path, tag: str):
        self.port = free_tcp_port()
        self.qmp_path, self.fp_path = work / f"{tag}.qmp", work / f"{tag}.fp"
        for p in (self.qmp_path, self.fp_path):
            p.unlink(missing_ok=True)
        self.log_path = work / f"{tag}-qemu.log"
        self.log = open(self.log_path, "w")
        self.proc = subprocess.Popen(
            [str(QEMU), "-M", "icom-ic7300", "-display", "none", "-kernel", str(chip),
             "-serial", "none", "-monitor", "none", "-M", f"eeprom-image={eeprom}", *RTC_PINNED,
             "-qmp", f"unix:{self.qmp_path},server,nowait",
             "-chardev", f"socket,id=fpctl,path={self.fp_path},server=on,wait=off",
             "-gdb", f"tcp:127.0.0.1:{self.port}",
             "-global", f"rza1h-spibsc.save-file={chip}",
             "-drive", f"if=sd,format=raw,file={sd}"],
            stdin=subprocess.DEVNULL, stdout=self.log, stderr=self.log,
            env=dict(os.environ, RZA1H_DEBUG="spibsc"))
        for _ in range(100):
            time.sleep(0.1)
            if self.qmp_path.exists() and self.fp_path.exists():
                break
        ss._rx = b""                # screenshot.py's QMP reply buffer is a module global
        self.qmp = qmp_open(str(self.qmp_path))
        self.fp = FrontPanel(str(self.fp_path))
        self.ppm = work / f"{tag}.ppm"
        self.ram = work / f"{tag}-ram.bin"

    def power(self, pressed: bool = True):
        ss.qmp_cmd(self.qmp, "qom-set", path=GPIO_PATH, property="pwrk-pressed", value=pressed)

    def press_power_when_ready(self, timeout: float = 30.0) -> bool:
        t0 = time.time()
        while time.time() - t0 < timeout:
            if ss.waiting_for_power(self.qmp):
                self.power()
                return True
            time.sleep(0.1)
        return False

    def screen(self) -> Image.Image:
        ss.qmp_cmd(self.qmp, "screendump", filename=str(self.ppm))
        return Image.open(self.ppm).convert("RGB")

    def film(self, out: Path, seconds: int, every: float = 2.0, power: bool = False):
        """A frame every `every` s for `seconds`, as out/fNNN.png; with `power`, press POWER
        whenever the boot code waits for it. Returns how many times it pressed."""
        out.mkdir(parents=True, exist_ok=True)
        presses, t0, i = 0, time.time(), 0
        while time.time() - t0 < seconds:
            if power and ss.waiting_for_power(self.qmp):
                self.power()
                presses += 1
            self.screen().save(out / f"f{i:03d}.png")
            i += 1
            time.sleep(max(0.0, t0 + i * every - time.time()))
        return presses

    def version(self) -> str:
        """The release whose body is in RAM: its own "IC-7300 Ver" literal."""
        self.ram.unlink(missing_ok=True)
        ss.qmp_cmd(self.qmp, "pmemsave", val=BODY_RAM, size=BODY_SPAN, filename=str(self.ram))
        m = VERSION_RE.search(self.ram.read_bytes())
        self.ram.unlink(missing_ok=True)
        return m.group(1).decode() if m else "none found"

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
        self.log.close()


class Run:
    def __init__(self, a):
        self.a = a
        self.out = Path(a.out)
        self.work = Path(a.work)
        self.chip, self.before = self.work / "chip.bin", self.work / "before.bin"
        self.sd, self.eeprom = self.work / "sd.img", self.work / "eeprom.img"
        self.radio: Radio | None = None
        self.lines: list[str] = []

    def say(self, s: str):
        print(s, flush=True)
        self.lines.append(s)

    def boot(self, tag: str, wait: int) -> Radio:
        if self.radio:
            self.radio.stop()
        r = self.radio = Radio(self.work, self.chip, self.sd, self.eeprom, tag)
        if not r.press_power_when_ready():
            self.say(f"[{tag}] never reached the power-key wait")
        r.film(self.out / f"{tag}-boot", wait, every=5.0)
        r.power(False)      # so a later reset sees a fresh press, as a cold boot does
        return r

    def jtag(self, *args: str) -> tuple[int, str]:
        cmd = [PY, str(JTAG), "--target", f"127.0.0.1:{self.radio.port}",
               "--reset-cmd", "system_reset", "--run-cmd", "system_reset", *args]
        p = subprocess.run(cmd, capture_output=True, text=True)
        out = p.stdout + p.stderr
        with open(self.out / "jtag.log", "a") as log:
            log.write(f"$ jtag_flash.py {' '.join(args)}\n{out}\n")
        return p.returncode, out

    def drive_update(self) -> None:
        r = self.radio
        r.fp.press("MENU")
        time.sleep(1.5)
        for x, y, hold, wait, _what in UPDATE_TOUCHES:
            r.fp.touch(x, y, hold)
            time.sleep(wait)
        r.screen().save(self.out / "c-file-list.png")
        # Touching the file either puts up the yellow "Do you wish to start the firmware
        # update?" screen (after the file's header check passes) or a refusal dialog. Under load
        # the confirm screen can take seconds to draw, and holding YES on the list before it
        # exists only repaints the list, which looks like progress (two runs of 23 Nov 2026
        # released YES on that repaint and never started), so wait for the yellow first.
        t0 = time.time()
        while time.time() - t0 < 20 and not confirm_screen(now := r.screen()):
            time.sleep(0.5)
        now.save(self.out / "c-after-file.png")
        if not confirm_screen(now):
            self.say("[c] no confirm screen after touching the file (a refusal dialog, or the "
                     "touches went astray: see c-after-file.png)")
            return
        # Hold YES until the confirm screen goes, as a user would watch it (the hold is counted
        # in UI frames, which slow under load: rehearse_logo_update.py).
        r.fp.raw(f"touch {YES[0]} {YES[1]}")
        t0 = time.time()
        while time.time() - t0 < MAX_HOLD and confirm_screen(now := r.screen()):
            time.sleep(0.5)
        r.fp.raw("release")
        now.save(self.out / "c-after-yes.png")
        self.say(f"[c] YES held {time.time() - t0:.1f} s; the update "
                 f"{'started' if not confirm_screen(now) else 'did NOT start'}")

    def summary(self, log: Path, after: Path, name: str):
        p = subprocess.run([PY, str(SUMMARY), "--log", str(log), "--before", str(self.before),
                            "--after", str(after), "--expect", str(self.work / "to.bin")],
                           capture_output=True, text=True)
        (self.out / name).write_text(p.stdout + p.stderr)
        self.say(f"--- {name}\n{p.stdout}{p.stderr}".rstrip())

    def run(self) -> int:
        a = self.a
        self.out.mkdir(parents=True, exist_ok=True)
        self.work.mkdir(parents=True, exist_ok=True)
        shutil.copy(EEPROM, self.eeprom)        # a private copy: QEMU may write it back
        subprocess.run([PY, str(BUILD_FLASH), str(dat_path(a.frm)), str(self.chip)], check=True,
                       stdout=subprocess.DEVNULL)
        subprocess.run([PY, str(BUILD_FLASH), str(dat_path(a.to)), str(self.work / "to.bin")],
                       check=True, stdout=subprocess.DEVNULL)
        for f in (self.chip, self.work / "to.bin"):
            with open(f, "r+b") as fh:
                fh.truncate(FLASH_SIZE)          # the chip is 8 MiB; build_flash pads to 64
        shutil.copy(self.chip, self.before)
        dat = bytearray(dat_path(a.to).read_bytes())
        what = "; ".join(tamper(dat, k) for k in a.tamper) or "none"
        card_dat = self.work / "7300_142.dat"
        card_dat.write_bytes(dat)
        os.environ["PATH"] += ":/usr/sbin:/sbin"   # sfdisk/mkfs.vfat for build_sdcard
        build_sdcard(self.sd, 128, card_dat, "7300_142.dat")
        self.say(f"from {a.frm}, card holds {a.to}; tamper: {what}")

        try:
            r = self.boot("a", a.boot_seconds)
            self.say(f"[a] booted, running {r.version()}")
            self.drive_update()
            presses = r.film(self.out / "d-update", a.update_seconds, power=True)
            self.say(f"[d] filmed {a.update_seconds} s; POWER pressed {presses} time(s) "
                     f"(a press means the radio restarted)")
            self.say(f"[d] running {r.version()}")
            r.stop()
            self.radio = None
            shutil.copy(self.chip, self.work / "after.bin")
            self.summary(r.log_path, self.work / "after.bin", "summary.txt")

            r = self.boot("e", a.boot_seconds)
            self.say(f"[e] power cycle: running {r.version()}")

            if a.marker_test:
                # jtag_flash.py writes whole 4 KiB sectors, so the tag goes back as the sector
                # the updater left: 16 bytes, then erased flash.
                sector = self.chip.read_bytes()[MARKER:MARKER + 0x1000]
                (self.work / "marker.bin").write_bytes(sector)
                dump = self.work / "dump.bin"
                rc, out = self.jtag("dump", str(dump))
                self.say(f"[f] jtag dump: rc {rc}, "
                         f"{'identical to' if dump.read_bytes() == self.chip.read_bytes() else 'DIFFERS from'}"
                         " the chip")
                rc, out = self.jtag("erase", "--addr", hex(MARKER), "--len", "0x1000",
                                    "--backup", str(dump))
                self.say(f"[f] jtag erase 0x7f0000+0x1000: rc {rc}: "
                         f"{out.strip().splitlines()[-1] if out.strip() else ''}")
                changed = [s for s in range(0, FLASH_SIZE, 0x1000)
                           if self.chip.read_bytes()[s:s + 0x1000] != dump.read_bytes()[s:s + 0x1000]]
                self.say(f"[f] 4K sectors now differing from the dump: "
                         f"{', '.join(hex(s) for s in changed)}")
                self.radio.stop()
                self.radio = None
                r = self.boot("f", a.boot_seconds)
                self.say(f"[f] marker erased, boots: {r.version()}")
                rc, out = self.jtag("write", str(self.work / "marker.bin"), "--addr", hex(MARKER),
                                    "--backup", str(dump))
                self.say(f"[g] jtag write the marker sector (16-byte tag) back at 0x7f0000: rc {rc}: "
                         f"{out.strip().splitlines()[-1] if out.strip() else ''}")
                same = self.chip.read_bytes() == dump.read_bytes()
                self.say(f"[g] chip {'==' if same else '!='} the dump taken before the erase")
                self.radio.stop()
                self.radio = None
                r = self.boot("g", a.boot_seconds)
                self.say(f"[g] tag restored, boots: {r.version()}")
        finally:
            if self.radio:
                self.radio.stop()
            (self.out / "results.txt").write_text("\n".join(self.lines) + "\n")
            if not a.keep:
                shutil.rmtree(self.work, ignore_errors=True)
        return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("frm", metavar="FROM", help="release the radio runs (141) or a .dat")
    ap.add_argument("to", metavar="TO", help="release on the card (142) or a .dat")
    ap.add_argument("--tamper", action="append", default=[],
                    choices=["trailer", "magic", "version-digit", "version-char", "md5",
                             "boot-md5", "boot-resealed"],
                    help="may be given more than once; applied in order")
    ap.add_argument("--marker-test", action="store_true",
                    help="afterwards, erase the slot marker over the gdbstub and write it back")
    # About 8 KiB/s here: some 300 s for 1.41 -> 1.42's 2.3 MiB slot, then the restart.
    ap.add_argument("--update-seconds", type=int, default=480)
    ap.add_argument("--boot-seconds", type=int, default=60,
                    help="from POWER to touching the menus (the card mounts after the main "
                         "screen; touches before that are lost)")
    tmp = Path(os.environ.get("TMPDIR", "/tmp"))
    ap.add_argument("--out", default=os.environ.get("RUNNER_OUT", str(Path.cwd() / "sd-update-out")))
    ap.add_argument("--work", default=str(tmp / f"sdu{os.getpid()}"),
                    help="scratch: chips, card, sockets (kept short: unix socket paths)")
    ap.add_argument("--keep", action="store_true", help="keep --work afterwards")
    return Run(ap.parse_args()).run()


if __name__ == "__main__":
    raise SystemExit(main())
