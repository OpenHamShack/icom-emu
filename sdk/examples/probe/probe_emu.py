"""The probe's emulator harness, shared by test_emu.py (the read-only test) and rehearse.py (the
install / run / uninstall rehearsal).

One `Radio` is one QEMU of the IC-7300 set up to catch any write the probe might make:
  - the flash is a file (`rza1h-spibsc.save-file`), saved after every erase or program;
  - the EEPROM is a drive (`eeprom-drive`), written back after every transaction that changed
    it, so the file is the EEPROM;
  - RZA1H_DEBUG=spibsc,riic2 logs every flash command and every I2C address phase;
  - CI-V (SCIF0) is a unix socket whose bytes a thread keeps, which is what a program on the
    radio's USB port would read;
  - the DSP model says whether the radio is transmitting (`tx-meters`, "tx=0/1").

Uses the SDK launch helper's exact timing, including during SD appends. HB_ICOUNT can
override it for a timing comparison; no SD timing exception is needed.
"""

from __future__ import annotations

import os
import re
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
TOOLS = REPO / "machines" / "ic7300" / "tools"
sys.path.insert(0, str(TOOLS))
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(REPO / "sdk" / "loader"))
import screenshot as ss  # noqa: E402
from fp import FrontPanel  # noqa: E402
from qemu_launch import QEMU, RTC_PINNED  # noqa: E402
from vdc5_framebuffer_peek import GPIO_PATH, qmp_open  # noqa: E402
import read_probe  # noqa: E402
import test_emu as lt  # noqa: E402  (GuestClock, open_picker)

PY = sys.executable
FW_DIR = Path(os.environ.get("ICOM_FW_DIR", REPO / "private" / "ic7300"))
STOCK_DAT = lt.PROFILE.stock

ROW_Y = (55, 117, 180, 240)
CURRENT_SCREEN = 0x203de17f
PICKER_SCREEN = 0x63
# The loader's hb_loader_api: +8 idle_hook, +16 audio_hook (hb/abi.h).
API_IDLE, API_AUDIO = 8, 16


def sh(*cmd, **kw):
    return subprocess.run([str(c) for c in cmd], check=True, **kw)


def nm(elf: Path) -> dict[str, int]:
    out = subprocess.run(["arm-none-eabi-nm", str(elf)], check=True, capture_output=True,
                         text=True).stdout
    return {m.group(2): int(m.group(1), 16)
            for m in (re.match(r"^([0-9a-fA-F]+)\s+\S+\s+(\S+)$", l) for l in out.splitlines()) if m}


def build_probe(work: Path) -> tuple[Path, dict[str, int]]:
    """PROBE.BIN and its symbols."""
    keep = work / "probe-build"
    app = work / "PROBE.BIN"
    sh(PY, REPO / "sdk/tools/build_app.py", "--keep", keep, "-o", app,
       *sorted(HERE.glob("*.c")), stdout=subprocess.DEVNULL)
    return app, nm(keep / "app.elf")


def build_loader(work: Path) -> tuple[Path, dict[str, int]]:
    """The loader firmware container (selected stock + loader) and the loader's symbols."""
    dat = work / lt.PROFILE.output.name
    sh(PY, REPO / "sdk/loader/build.py", STOCK_DAT, dat, stdout=subprocess.DEVNULL)
    return dat, nm(REPO / "sdk/loader/build/loader.elf")


def build_chip(dat: Path, chip: Path, eeprom: Path | None = None) -> None:
    """The flat 8 MiB flash image a radio running `dat` would hold (and its factory EEPROM)."""
    args = ["--dat", dat, "--out", chip] + (["--eeprom-out", eeprom] if eeprom else [])
    sh(PY, TOOLS / "build_flash.py", *args, stdout=subprocess.DEVNULL)
    with open(chip, "r+b") as f:
        f.truncate(8 << 20)             # the chip is 8 MiB; build_flash pads further


def build_card(card: Path, files: dict[str, Path]) -> None:
    """A 128 MiB card holding \\homebrew\\ and each `files` entry ("dir/NAME": source)."""
    env = dict(os.environ, PATH=os.environ["PATH"] + ":/usr/sbin:/sbin")
    sh(PY, TOOLS / "build_sdcard.py", "-o", card, "--size-mb", "128", stdout=subprocess.DEVNULL,
       env=env)
    img = f"{card}@@1M"
    for d in {"homebrew"} | {dest.rpartition("/")[0] for dest in files if "/" in dest}:
        subprocess.run(["mmd", "-i", img, f"::{d}"], capture_output=True)     # may exist
    for dest, src in files.items():
        sh("mcopy", "-o", "-i", img, src, f"::{dest}")


def build_card_add(card: Path, files: dict[str, Path]) -> None:
    """Copy more files onto an existing card (with the emulator off)."""
    for dest, src in files.items():
        sh("mcopy", "-o", "-i", f"{card}@@1M", src, f"::{dest}")


def card_get(card: Path, path: str, dst: Path) -> bool:
    dst.unlink(missing_ok=True)
    return subprocess.run(["mcopy", "-n", "-i", f"{card}@@1M", f"::{path}", str(dst)],
                          capture_output=True).returncode == 0


def card_del(card: Path, path: str) -> None:
    subprocess.run(["mdel", "-i", f"{card}@@1M", f"::{path}"], capture_output=True)


class CivTap(threading.Thread):
    """Everything the radio sends on CI-V, kept as bytes."""

    def __init__(self, path: Path):
        super().__init__(daemon=True)
        self.path, self.data, self.stop = path, bytearray(), False
        self.lock = threading.Lock()

    def run(self):
        s = None
        for _ in range(100):
            try:
                s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                s.connect(str(self.path))
                break
            except OSError:
                s.close()
                s = None
                time.sleep(0.1)
        if not s:
            return
        s.settimeout(0.5)
        while not self.stop:
            try:
                d = s.recv(4096)
            except socket.timeout:
                continue
            except OSError:
                break
            if not d:
                break
            with self.lock:
                self.data += d
        s.close()

    def snapshot(self) -> bytes:
        with self.lock:
            return bytes(self.data)


class Radio(lt.GuestClock):
    def __init__(self, work: Path, chip: Path, eeprom: Path, card: Path, tag: str, out: Path):
        self.work, self.out, self.tag = work, out, tag
        self.chip, self.eeprom, self.card = chip, eeprom, card
        # unix socket paths stop at 108 bytes: keep them in a short private directory
        self.sockdir = Path(tempfile.mkdtemp(prefix="pr-", dir=os.environ.get("XDG_RUNTIME_DIR")))
        self.qmp_path = self.sockdir / "q"
        self.fp_path = self.sockdir / "f"
        self.civ_path = self.sockdir / "c"
        self.log_path = work / f"{tag}-qemu.log"
        self.log = open(self.log_path, "w")
        self.proc = subprocess.Popen(
            [str(QEMU), "-M", "icom-ic7300", "-display", "none", "-kernel", str(chip),
             "-monitor", "none", *RTC_PINNED, *lt.icount_args(),
             "-drive", f"if=none,id=ee,format=raw,file={eeprom}", "-M", "eeprom-drive=ee",
             "-chardev", f"socket,id=civ,path={self.civ_path},server=on,wait=off",
             "-serial", "chardev:civ",
             "-qmp", f"unix:{self.qmp_path},server,nowait",
             "-chardev", f"socket,id=fpctl,path={self.fp_path},server=on,wait=off",
             "-global", f"rza1h-spibsc.save-file={chip}",
             "-drive", f"if=sd,format=raw,file={card}"],
            stdin=subprocess.DEVNULL, stdout=self.log, stderr=self.log,
            env=dict(os.environ, RZA1H_DEBUG="spibsc,riic2"))
        for _ in range(100):
            time.sleep(0.1)
            if self.qmp_path.exists() and self.fp_path.exists():
                break
        ss._rx = b""                    # screenshot.py keeps its QMP reply buffer globally
        self.qmp = qmp_open(str(self.qmp_path))
        self.fp = FrontPanel(str(self.fp_path))
        self.civ = CivTap(self.civ_path)
        self.civ.start()

    # ---- QMP ------------------------------------------------------------------------------
    def hmp(self, cmd: str) -> str:
        return ss.qmp_cmd(self.qmp, "human-monitor-command", **{"command-line": cmd})["return"]

    def read(self, addr: int, n: int) -> bytes:
        r = self.hmp(f"xp /{n}xb {addr:#x}")
        return bytes(int(b, 16) for b in re.findall(r"0x([0-9a-f]{2})\b", r))

    def word(self, addr: int) -> int:
        return struct.unpack("<I", self.read(addr, 4))[0]

    def qom(self, path: str, prop: str):
        return ss.qmp_cmd(self.qmp, "qom-get", path=path, property=prop).get("return")

    def transmitting(self) -> bool:
        m = re.search(r"\btx=(\d)", str(self.qom("/machine/dsp", "tx-meters")))
        return bool(m and m.group(1) != "0")

    def shot(self, name: str) -> Path:
        from PIL import Image
        ppm = self.work / f"{name}.ppm"
        ss.qmp_cmd(self.qmp, "screendump", filename=str(ppm))
        png = self.out / f"{name}.png"
        Image.open(ppm).convert("RGB").save(png)
        ppm.unlink()
        return png

    # ---- the radio ------------------------------------------------------------------------
    def power_on(self, timeout: float = 30.0) -> bool:
        """Press POWER if the boot code waits for it; False if it never did. A radio whose
        EEPROM says it was on when it lost power starts by itself (the factory EEPROM has the
        power bit clear, and the firmware sets it once on), so after the first boot from an
        eeprom-drive there is nothing to press."""
        t0 = time.time()
        while time.time() - t0 < timeout:
            if ss.waiting_for_power(self.qmp):
                # Standby WFI can advance millions of guest seconds during a wall
                # sleep under sleep=off. Bound the press on the virtual clock and
                # wait for the POWER LED, as the main SDK harness does.
                ss.qmp_cmd(self.qmp, "qom-set", path=GPIO_PATH,
                           property="pwrk-hold-ms", value=1000)
                try:
                    while time.time() - t0 < timeout:
                        if self.qom("/machine/frontpanel", "power-led"):
                            return True
                        time.sleep(0.02)
                    return False
                finally:
                    ss.qmp_cmd(self.qmp, "qom-set", path=GPIO_PATH,
                               property="pwrk-pressed", value=False)
            time.sleep(0.2)
        return False

    def power_off(self, timeout: float = 60.0) -> bool:
        """Switch off with POWER as a person would, the way webpanel.py's set_power does: hold
        it (a guest-timed hold, pwrk-hold-ms) until the POWER LED goes out, let go, and wait
        for the CPU to reach its standby WFI. The radio saves its state on the way down. Killing
        QEMU instead is a power cut: that save never runs, and the next start comes back on
        whatever screen and settings it last saved."""
        led = lambda: ss.qmp_cmd(self.qmp, "qom-get", path="/machine/frontpanel",
                                 property="power-led").get("return")
        t0 = time.time()
        ss.qmp_cmd(self.qmp, "qom-set", path=GPIO_PATH, property="pwrk-hold-ms", value=10000)
        while led() and time.time() - t0 < timeout:
            time.sleep(0.2)
        ss.qmp_cmd(self.qmp, "qom-set", path=GPIO_PATH, property="pwrk-pressed", value=False)
        while time.time() - t0 < timeout:
            if ss.waiting_for_power(self.qmp):
                return True
            time.sleep(0.5)
        return False

    def to_main_screen(self) -> None:
        """EXIT out of whatever menu is up. The firmware saves the screen it is on and comes
        back to it at the next power-on (seen 23 Nov 2026: switched off on the picker, the
        radio started on the picker), so leave the menus before switching off, and before
        driving a menu path that starts from the frequency screen."""
        for _ in range(4):
            self.press("EXIT", 1.0)

    def eeprom_quiet(self, quiet_s: float = 5.0, timeout: float = 60.0) -> bool:
        """Wait until the EEPROM file has not changed for `quiet_s` guest seconds (QEMU writes
        it back after every transaction that changes it). The firmware saves list cursors
        and the like some time after the screens that changed them, through a queue its I2C
        task drains; a fixed pause before a window opened let those land inside it on the build host (0x16cb, 0x16d6 and 0x16de written during the control app's run, 1123-193756)."""
        last, since = self.eeprom.read_bytes(), self.gnow()

        def settled() -> bool:
            nonlocal last, since
            now = self.eeprom.read_bytes()
            if now != last:
                last, since = now, self.gnow()
            return self.gnow() - since >= quiet_s

        return self.wait_for(settled, timeout, poll=0.25)

    def open_picker(self) -> bool:
        """MENU > SET > SD Card > Homebrew Apps, waiting for each screen (lt.open_picker;
        it fails the run itself, saying which screen never came)."""
        lt.open_picker(self)
        return self.read(CURRENT_SCREEN, 1)[0] == PICKER_SCREEN

    def log_size(self) -> int:
        self.log.flush()
        return self.log_path.stat().st_size

    def stop(self):
        self.civ.stop = True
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
        self.civ.join(timeout=2)
        shutil.rmtree(self.sockdir, ignore_errors=True)


# ---- what a stretch of the QEMU log says was written -------------------------------------

SPIBSC = re.compile(r"\[rza1h:spibsc [^\]]*\] (.*)")
RIIC = re.compile(r"\[rza1h:riic2 [^\]]*\] riic(\d): (.*)")


def writes_in_log(text: str) -> tuple[list[str], list[str]]:
    """(flash commands, I2C write transactions) in a stretch of a RZA1H_DEBUG=spibsc,riic2 log.

    Every spibsc line is a command that changes the chip (erase, page program, status-register
    write): reads aren't logged. An I2C transaction is START..STOP; a read addresses the device
    for write (to set the pointer) and then again for read after a repeated start, so a
    transaction whose address phases are all "write" is a write."""
    flash = [m.group(1) for m in map(SPIBSC.search, text.splitlines()) if m]
    i2c, open_tx = [], {}
    for line in text.splitlines():
        m = RIIC.search(line)
        if not m:
            continue
        ch, what = m.group(1), m.group(2)
        if what.startswith("address"):
            open_tx.setdefault(ch, []).append(what)
        elif what == "STOP":
            phases = open_tx.pop(ch, [])
            if phases and all("(write)" in p for p in phases):
                i2c.append(f"riic{ch}: " + "; ".join(phases))
    return flash, i2c


def probe_lines(civ_bytes: bytes) -> tuple[list[str], read_probe.FrameReader]:
    fr = read_probe.FrameReader()
    return fr.feed(civ_bytes), fr


# What a launch from the picker writes by itself, both in EEPROM region 2 (RAM 0x203de4cc,
# EEPROM 0x1a20; notes/ui-menu.md), both before the app's first instruction:
#  - the tapped row's list entry (type 3 | catalog index << 16; the picker's rows are catalog
#    0x882 + row) at region 2 +0x538 = EEPROM 0x1f58;
#  - the list cursor the firmware saves for the screen the picker borrows (PLAYER SET,
#    category 0x40: region 2 +0x288 + 4 * 0x40 = EEPROM 0x1da8), i.e. the row. The loader
#    README's "Picker limits" foresaw this one.
# Seen on the first runs of this test (23 Nov 2026); the control app's launch reproduces them.
ROW_RECORD_EEPROM = 0x1f58
SAVED_CURSOR_EEPROM = 0x1da8


def launch_writes(row: int) -> dict[int, bytes]:
    return {ROW_RECORD_EEPROM: struct.pack("<I", 3 | (lt.PROFILE.data["catalog_index"] + 1 + row) << 16),
            SAVED_CURSOR_EEPROM: struct.pack("<I", row)}


def build_control(work: Path) -> tuple[Path, dict[str, int]]:
    keep = work / "control-build"
    app = work / "CTRL.BIN"
    sh(PY, REPO / "sdk/tools/build_app.py", "--keep", keep, "-o", app, HERE / "control/main.c",
       stdout=subprocess.DEVNULL)
    return app, nm(keep / "app.elf")


class Window:
    """The flash file, the EEPROM file, the QEMU log and the CI-V capture, from `open()` to
    `close()`: what changed in between."""

    def __init__(self, r: Radio):
        self.r = r
        self.chip0, self.ee0 = r.chip.read_bytes(), r.eeprom.read_bytes()
        self.log0, self.civ0 = r.log_size(), len(r.civ.snapshot())

    def close(self) -> None:
        r = self.r
        r.eeprom_quiet()
        self.chip1, self.ee1 = r.chip.read_bytes(), r.eeprom.read_bytes()
        log1 = r.log_size()
        with open(r.log_path, "r", errors="replace") as f:
            f.seek(self.log0)
            self.log = f.read(log1 - self.log0)
        self.flash_cmds, self.i2c_writes = writes_in_log(self.log)
        self.ee_diff = [i for i in range(len(self.ee0)) if self.ee0[i] != self.ee1[i]]
        self.civ = r.civ.snapshot()[self.civ0:]

    def ee_expected(self, row: int) -> bytes:
        """The EEPROM as it was, plus what the launch itself writes (launch_writes)."""
        e = bytearray(self.ee0)
        for off, val in launch_writes(row).items():
            e[off:off + len(val)] = val
        return bytes(e)


def launch(r: Radio, api: int, row: int, check, what: str) -> float:
    """Tap the app's row; returns the guest time (s) of the tap."""
    t0 = r.gnow()
    r.touch(150, ROW_Y[row], 0)
    r.expect(lambda: r.word(api + API_IDLE) != 0, f"{what} resident", 60)
    return t0


def exit_app(r: Radio, api: int, check, what: str) -> None:
    r.press("EXIT", 0, hold=1.0)        # a firm press: the app may be slow to see it
    r.expect(lambda: r.word(api + API_IDLE) == 0, f"EXIT unloads {what}", 60)
    check(r.word(api + API_AUDIO) == 0, "...and the audio hook is clear")


def run_control(r: Radio, loader: dict[str, int], row: int, say, check) -> None:
    """Launch the do-nothing app at `row`, EXIT it: its writes are the launch's own."""
    api = loader["g_api"]
    w = Window(r)
    launch(r, api, row, check, "CTRL")
    r.gsleep(8)
    exit_app(r, api, check, "CTRL")
    w.close()
    say(f"     control: EEPROM bytes changed {[hex(i) for i in w.ee_diff]}, "
        f"I2C writes {len(w.i2c_writes)}, flash commands {len(w.flash_cmds)}")
    check(w.chip1 == w.chip0 and not w.flash_cmds, "control: no flash write")
    check(w.ee1 == w.ee_expected(row),
          "control: the launch's only EEPROM writes are its row record and saved cursor")


def run_probe(r: Radio, loader: dict[str, int], app: dict[str, int], row: int, seconds: float,
              say, check) -> dict:
    """Start PROBE from picker row `row`, let it run, EXIT it, and check it stayed read-only:
    from just before the tap to just after EXIT, no flash command and an unchanged flash file;
    an EEPROM file changed only by the launch's own row record (see run_control) and no other
    I2C write; never transmitting. Returns what it sent, for the caller's own checks."""
    api = loader["g_api"]
    w = Window(r)
    t0 = launch(r, api, row, check, "PROBE")
    r.expect(lambda: r.word(api + API_AUDIO) == app["tick_sample"],
             "its tick sampler is on the audio hook")

    tx_polls, tx_seen = 0, 0
    flushes0 = r.word(app["g_flushes"])
    while r.gnow() - t0 < seconds:
        tx_polls += 1
        tx_seen += r.transmitting()
        if tx_polls == 18:                  # late enough for a window or two
            r.shot("2-status-page")
        r.gsleep(2)
    flushes = r.word(app["g_flushes"]) - flushes0
    say(f"     {flushes} windows written in {seconds:.0f} guest s")
    exit_app(r, api, check, "PROBE")
    tx_seen += r.transmitting()
    w.close()
    say(f"     probe: EEPROM bytes changed {[hex(i) for i in w.ee_diff]}, "
        f"I2C writes {len(w.i2c_writes)}, flash commands {len(w.flash_cmds)}")
    if w.ee1 != w.ee_expected(row) or w.flash_cmds:
        (r.out / "window-qemu.log").write_text(w.log)

    check(tx_seen == 0, f"never transmitting ({tx_polls + 1} looks at the DSP's tx state)")
    check(w.chip1 == w.chip0, "flash file byte-identical from before the tap to after EXIT")
    check(not w.flash_cmds, f"no flash command in the spibsc log meanwhile {w.flash_cmds[:3]}")
    check(w.ee1 == w.ee_expected(row),
          "EEPROM file identical but for the launch's own row record and saved cursor")
    check(len(w.i2c_writes) <= len(launch_writes(row)),
          f"no I2C write but those two: {w.i2c_writes}")
    check(r.read(CURRENT_SCREEN, 1)[0] == PICKER_SCREEN, "back on the picker")

    lines, fr = probe_lines(w.civ)
    return {"civ": w.civ, "lines": lines, "reader": fr, "flushes": flushes}
