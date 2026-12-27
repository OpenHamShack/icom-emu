#!/usr/bin/env python3
r"""End-to-end emulator test for the loader's app picker, with sdk/examples/hello-gui,
sdk/examples/about-box, sdk/examples/cube and sdk/examples/minesweeper as the apps. Boots the loader firmware in qemu-machine, taps through
MENU > SET > SD Card > Homebrew Apps like a user would, and checks guest memory plus a
screenshot at each step.

Build the inputs first (see README.md "Build and test"), then:
    python3 sdk/loader/test_emu.py                     # card with \homebrew\{ABOUT,CUBE,HELLO,MINES}.BIN
    python3 sdk/loader/test_emu.py --sd EMPTY.img --expect-no-apps

Exits non-zero on the first failed check. Screenshots land in --shots
(default scratch/homebrew/shots).
"""

from __future__ import annotations

import argparse
import atexit
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
EXAMPLES = HERE.parent / "examples"
sys.path.insert(0, str(REPO / 'machines' / 'ic7300' / "tools"))
from fp import FrontPanel, resolve_key  # noqa: E402
from screenshot import qmp_cmd, waiting_for_power  # noqa: E402
from vdc5_framebuffer_peek import qmp_open  # noqa: E402

QEMU = REPO / "qemu" / "qemu-src" / "build" / "qemu-system-arm"
SCRATCH = REPO / "scratch" / "homebrew"
# Exact virtual time keeps the 250 us MTU2 tick on schedule even when the host
# deschedules QEMU. Host-clock boots can overflow the firmware's job ring.
DEFAULT_ICOUNT = "shift=1,sleep=off"
# A private socket directory per run: several sessions run emulators on one host, and the
# fixed /tmp/hb_test_*.sock paths this used to have let one test's QMP talk to another's QEMU.
# sdk/examples/sstv-rx/test_emu.py reuses QMP and FPS from here.
_SOCKDIR = Path(tempfile.mkdtemp(prefix="hb-test-", dir=os.environ.get("XDG_RUNTIME_DIR")))
atexit.register(shutil.rmtree, _SOCKDIR, ignore_errors=True)
QMP, FPS = str(_SOCKDIR / "qmp.sock"), str(_SOCKDIR / "fp.sock")

from fw_release import Profile
PROFILE = Profile()
DIALOG_STATE = PROFILE.addr("fw_dialog_state")
OK_ITEM = PROFILE.value("FW_DIALOG_ITEM_OK")
OK_RECORD = PROFILE.addr("fw_message_records") + PROFILE.value("FW_DIALOG_RECORD_OK") * 0x4c
OK_RECORD_STOCK_LINE0 = PROFILE.addr("test_ok_line0")      # "The USB SEND/Keying settings were"
CATALOG = PROFILE.addr("fw_settings_catalog")
PICKER_REGISTRY = PROFILE.addr("fw_settings_registry") + 0x40 * 12
PICKER_REGISTRY_STOCK = (1, PROFILE.addr("test_picker_list"))
PICKER_TITLE = PROFILE.addr("fw_screen_descriptors") + (0x63 - 0x13) * 24 + 8
PICKER_TITLE_STOCK = PROFILE.addr("test_picker_title")          # "PLAYER SET"
CURRENT_SCREEN = PROFILE.addr("fw_current_screen")
SAVED_CURSOR = PROFILE.addr("fw_saved_cursor") + 0x288 + 0x40 * 4    # the borrowed category's saved cursor
ROW_Y = (55, 117, 180, 240)
GR3 = 0xfcff7780
FB = (0x20710000, 0x20750000)           # HB_FB0/1 (hb/abi.h, v3)
CUBE_BG = 0x0863                        # HB_RGB(10, 12, 24)
OK_BUTTON = (357, 192)
RTOS_TICK = PROFILE.addr("fw_tick_ms")                  # g_rtos_tick_count, 1 kHz (hb_millis())
# 5 while MENU is up, 6 while FUNCTION is, else 0. MENU and FUNCTION are not screen ids
# (CURRENT_SCREEN stays 0 under them, notes/ui-menu.md), so this is what says MENU took the
# press. Found by diffing RAM across main / MENU / FUNCTION / main (2026-11-23); not yet traced
# to the code that writes it.
MENU_MODE = PROFILE.addr("fw_menu_mode")
# The graphics task's render request (0x2039064c: set to post a frame, cleared by
# ui_graphics_lifecycle_task once drawn; hw/rza1/openvg.c) and the UI's redraw flags (bit 0 =
# redraw the whole screen, notes/ui-menu.md). Both clear means the panel shows what the state
# says; see panel_idle().
RENDER_REQUEST, REDRAW_FLAGS = PROFILE.addr("test_render_request"), PROFILE.addr("fw_ui_redraw_all")
LIST_PAGE = PROFILE.addr("fw_list_cursor") + 2            # list-state struct: first row of the page shown (u16)
NEXT_PAGE = (448, 170)                  # a list screen's page arrow; wraps after the last page
SCREEN_SET, SCREEN_SD_CARD, SCREEN_PICKER = 0x13, 0x2f, 0x63


def nm(elf: Path) -> dict[str, int]:
    out = subprocess.run(["arm-none-eabi-nm", str(elf)], check=True, capture_output=True,
                         text=True).stdout
    return {m.group(2): int(m.group(1), 16)
            for m in (re.match(r"^([0-9a-fA-F]+)\s+\S+\s+(\S+)$", l) for l in out.splitlines()) if m}


# The firmware's input state (notes/front-panel-report.md): its key scanner's shadow of the
# front panel's report (fw_fp_latched, the bytes it has seen; keys at +0x0d..+0x11) and its
# touch state machine (first byte 0 while no touch is in progress).
FP_LATCHED, TOUCH_STATE = PROFILE.addr("fw_fp_latched"), PROFILE.addr("test_touch_state")
INPUT_SEEN_S = 5.0                      # guest s to wait for either to see an edge
_API: int | None = None                 # the loader's g_api, read from loader.elf once

# How much wall time a wait on the guest's clock may take, per guest second, before it gives up
# on the emulator altogether. The RTOS tick ran at ~490/s with workstation at load 90; 20x leaves room
# for far worse, and still ends a test whose emulator has hung.
WALL_PER_GUEST_S = 20


class GuestClock:
    """Waits and input on the firmware's own clock, for anything with read(), word() and an
    fpctl FrontPanel at .fp: Emu below, and sdk/examples/probe/probe_emu.Radio.

    Exact timing decouples the guest's clock from host load, so a fixed wall-clock sleep
    cannot say how far the firmware has run. Before exact timing became the default,
    a fixed sleep that was ample on an idle
    machine was too short on the build host with forty emulators running: about three runs in ten
    failed somewhere, a tap landing before the screen it was meant for, or a screendump taken
    before the redraw. The RTOS tick (g_rtos_tick_count, 1 kHz, hb_millis()) advances only as
    the firmware runs, so a wait counted in it means the same at any emulation speed. Better
    still is waiting for the state a step should reach (wait_for/expect), with a guest-time
    timeout only as the bound."""

    def u8(self, addr: int) -> int:
        return self.read(addr, 1)[0]

    def screen_id(self) -> int:
        return self.u8(CURRENT_SCREEN)

    def list_page(self) -> int:
        return struct.unpack("<H", self.read(LIST_PAGE, 2))[0]

    # -- the firmware's clock -----------------------------------------------------------------

    def gnow(self) -> float:
        """The firmware's time in seconds: its RTOS tick. Junk until the RTOS starts (boot())."""
        return self.word(RTOS_TICK) / 1000.0

    def wait_for(self, cond, timeout: float, poll: float = 0.05) -> bool:
        """Poll cond() until it is true or `timeout` seconds of the firmware's time have passed;
        returns whether it came true. Bounded in wall time too, so a hung emulator (whose tick
        stops) ends the wait rather than the test hanging."""
        end = self.gnow() + timeout
        wall_end = time.monotonic() + 30 + WALL_PER_GUEST_S * timeout
        while not cond():
            if self.gnow() >= end or time.monotonic() > wall_end:
                return bool(cond())
            time.sleep(poll)
        return True

    def expect(self, cond, what: str, timeout: float = 10.0) -> None:
        """check() that cond() comes true within `timeout` guest seconds; the failure says what
        was awaited and for how long."""
        ok = self.wait_for(cond, timeout)
        if not ok and hasattr(self, "shot"):
            try:
                self.shot("FAILED")             # what the panel showed instead
            except Exception:
                pass
        check(ok, what if ok else f"{what} (still not, {timeout:g} s of guest time later)")

    def gsleep(self, seconds: float) -> None:
        """Let the firmware run for `seconds` of its own time."""
        if seconds > 0:
            self.wait_for(lambda: False, seconds, poll=0.02)

    def boot(self, seconds: float) -> None:
        """Let the radio boot: `seconds` of its time since the RTOS started.

        The tick's word holds whatever early boot left in it until the RTOS starts counting:
        under -icount it read 0xffffxxxx for a while, which is "past" any boot wait, and a
        test then pressed MENU into a radio that was still starting. So a reading counts only
        once the tick is seen running: up by a little between two polls."""
        prev, now = None, None
        wall_end = time.monotonic() + 30 + WALL_PER_GUEST_S * seconds
        while time.monotonic() < wall_end:
            prev, now = now, self.gnow()
            if prev is not None and 0 < now - prev < 1.0 and now >= seconds:
                break
            time.sleep(0.1)
        ok = prev is not None and 0 < now - prev < 1.0 and now >= seconds
        check(ok, f"booted: {seconds:g} s of guest time" if ok else
              f"booted: guest clock at {now:.1f} s (from {prev}), not running past {seconds:g}")

    # -- input, as the firmware sees it ------------------------------------------------------

    def touch(self, x: int, y: int, settle: float = 1.5, hold: float | None = None) -> None:
        """Tap: down until the firmware's touch scan has seen it, up until it has seen that,
        then let the firmware run `settle` guest seconds more. `hold` keeps it down that
        much longer (guest seconds); by default none, or 0.15 s while an app has the input,
        since the app polls the report itself and there is no scan to watch.

        Why no hold by default: a list row acts on release, and only if the release comes
        before its long-press threshold (key_longpress_arm(..., 200), notes/ui-menu.md),
        while the scan looks only once per UI-loop pass. With passes slowed by rendering, a
        fixed 150 ms hold plus a slow pass to see the lift left SET's "SD Card" row
        highlighted (the touch seen) but SD CARD never opened, on the workstation and on the build host
        (run 1123-210431-cdb26f). Lifting as soon as the touch is seen, there was no such
        miss in 60 picker walks on the build host (1123-213859-9691f0), eight emulators at once:
        the likeliest reading is that the old taps crossed the threshold."""
        self._ready()
        grabbed = self._input_grabbed()
        self.fp.raw(f"touch {x} {y}")
        if not grabbed:
            self.wait_for(lambda: self.u8(TOUCH_STATE) != 0, INPUT_SEEN_S, poll=0.01)
        self.gsleep(hold if hold is not None else 0.15 if grabbed else 0)
        self.fp.raw("release")
        if not grabbed:
            self.wait_for(lambda: self.u8(TOUCH_STATE) == 0, INPUT_SEEN_S, poll=0.01)
        self.gsleep(settle)

    def long_touch(self, x: int, y: int, guest_ms: int, settle: float = 1.0) -> None:
        """Hold a touch for guest_ms of the firmware's own clock, which is what an app's
        hb_millis() long-press timer counts. A wall-clock hold isn't enough: with --icount off
        on a loaded host the guest falls behind (the 1 kHz RTOS tick was measured at ~490/s
        with the host at load 90), and minesweeper's 450 ms hold then failed after a 1 s one."""
        self.touch(x, y, settle, guest_ms / 1000.0)

    def press(self, key: str, settle: float = 1.2, hold: float = 0.0) -> None:
        """Press a key: down until the firmware's key scan has latched it, `hold` guest
        seconds more, up until the scan has latched that, then `settle` more.

        Why wait for the scan rather than time the press: ui_input_poll_tick runs once per
        pass of main_idle_loop and scans one key byte per pass, rotating through five
        (notes/front-panel-report.md), so a key counts only if it is still down when its
        byte's turn comes. A pass that draws through the emulated OpenVG costs host time, and
        on the build host passes ran far slower than the RTOS tick: a press timed at 150 ms could
        start and end between two scans of its byte, and EXIT or MENU did nothing about one
        time in twenty-five (loader-empty's 'EXIT: SET', run 1123-193541-2ba301). The
        scanner's shadow of the report (fw_fp_latched) says what it has seen; the loader
        keeps that shadow equal to the live report while an app has grabbed input, so this
        holds then too. No hold by default for the same reason as touch(): a key held past
        its long-press threshold does something else."""
        off, bit = resolve_key(key)
        self._ready()
        latched = lambda: self.u8(FP_LATCHED + off) >> bit & 1
        self.fp.raw(f"bit {off:02x} {bit} 1")
        self.wait_for(lambda: latched() == 1, INPUT_SEEN_S, poll=0.01)
        self.gsleep(hold)
        self.fp.raw(f"bit {off:02x} {bit} 0")
        self.wait_for(lambda: latched() == 0, INPUT_SEEN_S, poll=0.01)
        self.gsleep(settle)

    def _ready(self) -> None:
        """Before any input, let the panel finish drawing (panel_idle), for up to 10 guest
        seconds, as a person waits to see the screen before touching it; then go ahead
        whatever it shows. Taps on MENU before its first frame is drawn are lost to the panel
        (panel_idle says how), and nothing a test does needs to beat the display."""
        self.wait_for(lambda: panel_idle(self), 10)

    def _input_grabbed(self) -> bool:
        """An app has the input (hb_loader_api.input_grab): the firmware's touch scan doesn't
        run, so there is nothing of it to wait for."""
        global _API
        if _API is None:
            elf = HERE / "build" / "loader.elf"
            _API = nm(elf)["g_api"] if elf.exists() else 0
        return bool(_API) and self.word(_API + 12) == 1


class Emu(GuestClock):
    """The emulator as the loader tests drive it: memory over QMP (a connection per call,
    so other code may open its own), input over fpctl."""

    def __init__(self, shots: Path):
        self.shots = shots
        self.fp = FrontPanel(FPS)

    @classmethod
    def connect(cls, shots: Path, proc: subprocess.Popen, wall_s: float = 60.0) -> "Emu":
        """Once QEMU has made its sockets (it does that before running the guest)."""
        end = time.monotonic() + wall_s
        while True:
            try:
                emu = cls(shots)
                emu.gnow()
                return emu
            except OSError:
                if proc.poll() is not None or time.monotonic() > end:
                    raise
                time.sleep(0.2)

    def boot(self, seconds: float) -> None:
        # A fresh factory EEPROM starts switched off. Wait for the stock WFI
        # (release-independent instruction anchor), then hold POWER until the
        # firmware lights its LED. An EEPROM saved while on needs no press.
        def qmp(command, **args):
            sock = qmp_open(QMP)
            try:
                return qmp_cmd(sock, command, **args)["return"]
            finally:
                sock.close()

        def power_led():
            return qmp("qom-get", path="/machine/frontpanel", property="power-led")

        deadline = time.monotonic() + 60
        while not power_led() and time.monotonic() < deadline:
            sock = qmp_open(QMP)
            try:
                waiting = waiting_for_power(sock)
            finally:
                sock.close()
            if waiting:
                qmp("qom-set", path="/machine", property="pwrk-pressed", value=True)
                try:
                    while not power_led() and time.monotonic() < deadline:
                        time.sleep(0.02)  # poll guest state, no fixed-duration press
                finally:
                    qmp("qom-set", path="/machine", property="pwrk-pressed", value=False)
                break
            time.sleep(0.02)
        check(power_led(), "POWER LED is on")
        super().boot(seconds)

    def read(self, addr: int, n: int) -> bytes:
        s = qmp_open(QMP)
        r = qmp_cmd(s, "human-monitor-command", **{"command-line": f"xp /{n}xb {addr:#x}"})
        s.close()
        return bytes(int(b, 16) for b in re.findall(r"0x([0-9a-f]{2})\b", r["return"]))

    def word(self, addr: int) -> int:
        return struct.unpack("<I", self.read(addr, 4))[0]

    def cstr(self, addr: int) -> bytes:
        return self.read(addr, 40).split(b"\0")[0]

    def shot(self, name: str) -> None:
        ppm = self.shots / f"{name}.ppm"
        s = qmp_open(QMP)
        qmp_cmd(s, "screendump", filename=str(ppm))
        s.close()
        ppm_to_png(ppm)


def ppm_to_png(ppm: Path) -> None:
    """A screendump as PNG, beside it, and the PPM removed. With Pillow rather than ImageMagick:
    on the build host `magick` is a container per call, a suite makes hundreds of screenshots, and
    with five suites running the user's kernel keyring quota ran out mid-run ("crun: create
    keyring: Disk quota exceeded", exit 126), failing tests that had nothing wrong with them."""
    from PIL import Image
    Image.open(ppm).save(ppm.with_suffix(".png"))
    ppm.unlink()


def check(cond: bool, what: str) -> None:
    print(("PASS " if cond else "FAIL ") + what, flush=True)
    if not cond:
        sys.exit(1)


def panel_idle(emu: GuestClock) -> bool:
    """No frame waiting to be rendered, and no whole-screen redraw pending.

    Why a test needs it before tapping MENU: the emulated OpenVG renders on the host's CPU,
    and on the build host MENU's first whole-screen frame took 0.3 to several guest seconds (0.17 on
    workstation). A page-dot tap that lands in that window changes the page byte, and
    menu_screen_draw records page 2 as drawn, but the panel keeps showing page 1 for good:
    on the build host, 28 of 64 taps made with a frame pending were never drawn, against 0 of 25
    made with the panel idle (2026-11-23). A person taps what they see, so the tests wait for
    the panel too."""
    return emu.word(RENDER_REQUEST) == 0 and emu.u8(REDRAW_FLAGS) & 1 == 0


def to_page(emu: Emu, start: int, what: str) -> None:
    """Page a list screen with its arrow until the page beginning at row `start` is shown,
    waiting for each turn. Pages by state, not by a count of taps: a list reopens on its
    remembered page (SET does, after a visit to SD Card), and the arrow wraps."""
    for _ in range(4):
        if emu.list_page() == start:
            break
        before = emu.list_page()
        emu.touch(*NEXT_PAGE, 0)
        emu.expect(lambda: emu.list_page() != before, f"{what}: the page turns")
    check(emu.list_page() == start, f"{what}: the page from row {start} is shown")


def open_picker(emu: Emu) -> None:
    """MENU > SET > SD Card > Homebrew Apps from the main screen, as a user taps it, waiting at
    each step for the firmware to get there before the next tap. A tap that lands on a screen
    still being opened goes to the old one or nowhere, and the run then fails steps later with
    a message about something else. Already on the picker (an app's popup closed over it),
    there is nothing to do."""
    if emu.screen_id() == SCREEN_PICKER:
        return
    emu.press("MENU", 0)
    emu.expect(lambda: emu.u8(MENU_MODE) == 5, "MENU is up")
    emu.expect(lambda: panel_idle(emu), "  ...and drawn", 20)
    emu.touch(430, 180, 0)                      # SET
    emu.expect(lambda: emu.screen_id() == SCREEN_SET, "SET is up")
    to_page(emu, 4, "SET page 2/2")
    emu.touch(150, ROW_Y[1], 0)                 # SD Card
    emu.expect(lambda: emu.screen_id() == SCREEN_SD_CARD, "SD CARD is up")
    to_page(emu, 8, "SD CARD page 3/3")
    emu.touch(150, ROW_Y[0], 0)                 # Homebrew Apps
    emu.expect(lambda: emu.screen_id() == SCREEN_PICKER, "picker screen is up")


def picker_labels(emu: Emu) -> list[bytes]:
    count, lst = struct.unpack("<2I", emu.read(PICKER_REGISTRY, 8))
    labels = []
    for i in range(count):
        val = emu.word(lst + 4 * i) >> 16
        labels.append(emu.cstr(emu.word(CATALOG + val * 20 + 12)))
    return labels


def dismiss_dialog(emu: Emu, runtime: dict[str, int], text: bytes, name: str) -> None:
    emu.expect(lambda: emu.u8(DIALOG_STATE) == OK_ITEM and emu.cstr(emu.word(OK_RECORD + 4)) == text,
               f"dialog up: {text.decode()!r}")
    emu.gsleep(0.5)                             # drawn, for the screenshot
    emu.shot(name)
    check(emu.word(DIALOG_STATE + 8) == runtime["on_ok"], "  ...with the app's OK callback")
    emu.touch(*OK_BUTTON, 0)
    emu.expect(lambda: emu.u8(DIALOG_STATE) != OK_ITEM or emu.cstr(emu.word(OK_RECORD + 4)) != text,
               "  ...OK closes it")


def launch(emu: Emu, api: int, row: int, app: str, texts: list[bytes]) -> None:
    runtime = nm(EXAMPLES / app / "build" / "app.elf")
    print(f"-- launch {app} (row {row})")
    emu.touch(150, ROW_Y[row], 0)
    emu.expect(lambda: emu.word(api + 8) == runtime["hb_idle"],
               "app resident, suspended in hb_wait_until", 30)
    for i, text in enumerate(texts):
        dismiss_dialog(emu, runtime, text, f"{app}-dialog-{i + 1}")
    emu.expect(lambda: emu.word(api + 8) == 0, "idle hook cleared -- app gone")
    emu.gsleep(0.5)
    emu.shot(f"{app}-after")
    check(emu.u8(DIALOG_STATE) == 0, "dialog closed")
    check(emu.u8(runtime["g_app_done"]) == 1, "main() returned")
    check(emu.word(OK_RECORD + 4) == OK_RECORD_STOCK_LINE0, "stock dialog text restored")
    check(emu.screen_id() == SCREEN_PICKER, "still on the picker")


def center_bg_pixels(emu: Emu) -> int:
    """How many of a 5x5 grid of pixels around the screen centre show the cube's background
    colour, read from the framebuffer GR3 is currently displaying."""
    base = emu.word(GR3 + 0x0c)
    n = 0
    for dy in range(-20, 21, 10):
        row = emu.read(base + (136 + dy) * 960 + (240 - 20) * 2, 82)
        for dx in range(0, 41, 10):
            n += struct.unpack_from("<H", row, dx * 2)[0] == CUBE_BG
    return n


def overlay_up(emu: Emu, api: int) -> bool:
    """An app's GR3 canvas is shown and it has the input."""
    return (emu.word(GR3 + 0x04) & 1 == 1 and emu.word(GR3 + 0x20) & 3 == 2 and
            emu.word(api + 12) == 1)


def overlay_gone(emu: Emu, api: int) -> bool:
    """GR3 back to read-off / LOWER, the grab released and the app unloaded."""
    return (emu.word(GR3 + 0x04) & 1 == 0 and emu.word(GR3 + 0x20) & 3 == 1 and
            emu.word(api + 12) == 0 and emu.word(api + 8) == 0)


def run_cube(emu: Emu, api: int, row: int) -> None:
    runtime = nm(EXAMPLES / "cube" / "build" / "app.elf")
    print(f"-- launch cube (row {row})")
    emu.touch(150, ROW_Y[row], 0)
    emu.expect(lambda: overlay_up(emu, api), "GR3 overlay shown, input grabbed", 30)
    emu.shot("cube-1")
    check(emu.word(GR3 + 0x0c) in FB, "GR3 shows one of the SDK framebuffers")
    # Frames per second of the firmware's clock: per wall second it measured how busy the host
    # was as much as the app.
    f0, t0 = emu.word(runtime["g_frames"]), emu.gnow()
    emu.gsleep(2.0)
    f1, t1 = emu.word(runtime["g_frames"]), emu.gnow()
    fps = (f1 - f0) / (t1 - t0)
    print(f"     {fps:.1f} frames/s (guest clock)")
    check(fps > 10, "animating")
    emu.expect(lambda: center_bg_pixels(emu) >= 20, "wireframe: centre mostly background")

    cursor = emu.read(PROFILE.addr("fw_list_cursor"), 2)
    emu.touch(30, ROW_Y[row + 1], 1.5)         # a picker row underneath, clear of the cube
    check(emu.read(PROFILE.addr("fw_list_cursor"), 2) == cursor and emu.word(api + 8) == runtime["hb_idle"],
          "tap outside the cube: picker underneath didn't react")

    emu.touch(240, 136, 0)                      # the cube
    emu.expect(lambda: center_bg_pixels(emu) == 0, "tap on the cube: filled faces")
    emu.shot("cube-2-filled")
    emu.touch(240, 136, 0)
    emu.expect(lambda: center_bg_pixels(emu) >= 20, "tap again: back to wireframe")

    emu.touch(456, 24, 0)                       # the X
    emu.expect(lambda: overlay_gone(emu, api),
               "exit: GR3 back to read-off / LOWER, grab released, app gone")
    emu.gsleep(0.5)
    emu.shot("cube-3-exit")
    check(emu.u8(runtime["g_app_done"]) == 1, "main() returned")
    check(emu.screen_id() == SCREEN_PICKER, "back on the picker")


MINES_N, MINES_CELL, MINES_GRID = 10, 26, 6
READY, PLAYING, WON, LOST = range(4)
HIDDEN, DUG, FLAGGED = range(3)
MINES_MODE, MINES_NEW = (329, 190), (429, 190)


def mines_xy(i: int) -> tuple[int, int]:
    return (MINES_GRID + i % MINES_N * MINES_CELL + 13, MINES_GRID + i // MINES_N * MINES_CELL + 13)


def run_mines(emu: Emu, api: int, row: int) -> None:
    rt = nm(EXAMPLES / "minesweeper" / "build" / "app.elf")
    state = lambda: emu.u8(rt["g_state"])
    cells = lambda: emu.read(rt["g_cell"], 100)
    flag_mode = lambda: emu.u8(rt["g_flag_mode"])
    print(f"-- launch minesweeper (row {row})")
    emu.touch(150, ROW_Y[row], 0)
    emu.expect(lambda: overlay_up(emu, api), "GR3 overlay shown, input grabbed", 30)
    cursor = emu.read(PROFILE.addr("fw_list_cursor"), 2)            # the launch tap itself moves it
    emu.shot("mines-1-new")
    check(emu.word(GR3 + 0x0c) in FB, "GR3 shows one of the SDK framebuffers")
    check(state() == READY and cells() == bytes(100), "new board: all hidden, no mines laid")

    first = 44
    emu.touch(*mines_xy(first), 0)
    emu.expect(lambda: state() == PLAYING, "first dig: playing")
    mine = emu.read(rt["g_mine"], 100)
    c = cells()
    near = [i for i in range(100) if abs(i % 10 - first % 10) <= 1 and abs(i // 10 - first // 10) <= 1]
    print(f"     mines at {[i for i in range(100) if mine[i]]}, {c.count(DUG)} cells dug")
    check(sum(mine) == 12, "  ...12 mines laid")
    check(not any(mine[i] for i in near) and all(c[i] == DUG for i in near),
          "  ...none on or next to the first cell, which opened an area")
    emu.shot("mines-2-first-dig")

    hidden = [i for i in range(100) if c[i] == HIDDEN]
    m, safe = next(i for i in hidden if mine[i]), next(i for i in hidden if not mine[i])
    emu.long_touch(*mines_xy(m), 700, 0)
    emu.expect(lambda: cells()[m] == FLAGGED, "hold: flag planted")
    emu.long_touch(*mines_xy(m), 700, 0)
    emu.expect(lambda: cells()[m] == HIDDEN, "hold again: flag pulled")
    emu.touch(*MINES_MODE, 0)
    emu.expect(lambda: flag_mode() == 1, "DIG/FLAG button: flag mode")
    emu.touch(*mines_xy(m), 0)
    emu.expect(lambda: cells()[m] == FLAGGED, "  ...a tap flags")
    emu.long_touch(*mines_xy(safe), 700, 0)
    emu.expect(lambda: cells()[safe] == DUG, "  ...a hold digs")
    check(state() == PLAYING, "  ...and play goes on")
    emu.touch(*MINES_MODE, 0)
    emu.expect(lambda: flag_mode() == 0, "back to dig mode")
    emu.shot("mines-3-flag")

    taps = 0
    while state() == PLAYING and taps <= 100:
        c = cells()
        todo = [i for i in range(100) if c[i] == HIDDEN and not mine[i]]
        if not todo:
            break
        emu.touch(*mines_xy(todo[0]), 0)
        taps += 1
        emu.wait_for(lambda: cells()[todo[0]] != HIDDEN or state() != PLAYING, 5)
    emu.expect(lambda: state() == WON, f"digging every safe cell ({taps} taps) wins")
    emu.gsleep(0.5)
    emu.shot("mines-4-won")
    c = cells()
    check(all(c[i] == (FLAGGED if mine[i] else DUG) for i in range(100)),
          "  ...every mine flagged, every other cell dug")

    emu.touch(*MINES_NEW, 0)
    emu.expect(lambda: state() == READY and cells() == bytes(100), "NEW: fresh board")
    emu.touch(*mines_xy(0), 0)
    emu.expect(lambda: state() == PLAYING, "  ...first dig")
    mine = emu.read(rt["g_mine"], 100)
    c = cells()
    m = next(i for i in range(100) if mine[i] and c[i] == HIDDEN)
    emu.touch(*mines_xy(m), 0)
    emu.expect(lambda: state() == LOST, "digging a mine loses")
    emu.gsleep(0.5)
    emu.shot("mines-5-lost")
    check(emu.u8(rt["g_boom"]) == m, "  ...that mine")
    before = cells()
    emu.touch(*mines_xy(next(i for i in range(100) if before[i] == HIDDEN)), 1.0)
    check(cells() == before, "  ...and the board is frozen")

    check(emu.read(PROFILE.addr("fw_list_cursor"), 2) == cursor and emu.screen_id() == SCREEN_PICKER,
          "picker underneath never reacted")
    emu.press("EXIT", 0)
    emu.expect(lambda: overlay_gone(emu, api),
               "EXIT key: GR3 back to read-off / LOWER, grab released, app gone")
    emu.gsleep(0.5)
    emu.shot("mines-6-exit")
    check(emu.u8(rt["g_app_done"]) == 1, "main() returned")
    emu.gsleep(1.0)
    check(emu.screen_id() == SCREEN_PICKER, "still on the picker: EXIT didn't reach it")


def icount_args(icount: str | None = None) -> list[str]:
    """Shared by every SDK launcher, including probe's persistent flash/EEPROM harness.

    HB_ICOUNT overrides the whole suite for timing comparisons; an explicit argument
    takes precedence. 'off' omits -icount. Any test needing that must document why.
    """
    spec = icount if icount is not None else os.environ.get("HB_ICOUNT", DEFAULT_ICOUNT)
    return [] if spec == "off" else ["-icount", spec]


def launch_qemu(flash: Path, sd: str | Path | None, env: dict | None = None,
                stderr=subprocess.DEVNULL, extra: list[str] = (), *,
                icount: str | None = None) -> subprocess.Popen:
    """The loader firmware in the IC-7300 machine, with QMP and fpctl on this run's sockets.
    Exact time by default; override with icount=SPEC (or 'off') or HB_ICOUNT.
    A legacy -icount in extra also replaces the default, without adding it twice.
    """
    timing = [] if any(a == "-icount" or a.startswith("-icount=") for a in extra) else icount_args(icount)
    for p in (QMP, FPS):
        Path(p).unlink(missing_ok=True)
    return subprocess.Popen([
        str(QEMU), "-M", "icom-ic7300", "-display", "none", "-monitor", "none", "-serial", "none",
        "-kernel", str(flash),
        "-M", f"eeprom-image={REPO / 'machines' / 'ic7300' / 'riic2_eeprom.img'}",
        "-qmp", f"unix:{QMP},server,nowait",
        "-chardev", f"socket,id=fpctl,path={FPS},server=on,wait=off",
    ] + timing + ([] if sd is None else ["-drive", f"if=sd,format=raw,file={sd}"]) + list(extra),
        env=env, stdin=subprocess.DEVNULL, stderr=stderr)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--shots", type=Path, default=SCRATCH / "shots")
    ap.add_argument("--boot-wait", type=float, default=30.0, help="guest seconds")
    ap.add_argument("--flash", type=Path, default=SCRATCH / "flash.bin")
    ap.add_argument("--sd", default=str(SCRATCH / "sdcard.img"), help="card image, or 'none'")
    ap.add_argument("--expect-no-apps", action="store_true",
                    help=r"the card has no \homebrew\*.BIN: expect the placeholder row")
    ap.add_argument("--expect-rows", help="comma-separated labels the picker must show; "
                    "then only checks back/restore")
    ap.add_argument("--big", action="store_true",
                    help=r"the card has \homebrew\BIG.BIN (sdk/loader/test_apps/big: a ~770 KB "
                         r"image and a heap workout) and TOOBIG.BIN (0x100001 bytes): expect "
                         "only BIG listed, and its 'BIG OK' dialog")
    ap.add_argument("--paging", action="store_true",
                    help=r"the card has \homebrew\A01..A16.BIN, A06 = about-box, the rest "
                         "hello-gui: expect A01..A14, and page 2 row 2 to launch about-box")
    args = ap.parse_args()
    args.shots.mkdir(parents=True, exist_ok=True)

    loader = nm(HERE / "build" / "loader.elf")
    api = loader["g_api"]

    proc = launch_qemu(args.flash, None if args.sd == "none" else args.sd)
    try:
        emu = Emu.connect(args.shots, proc)
        emu.boot(args.boot_wait)
        emu.shot("0-main")
        stock_cursor = emu.word(SAVED_CURSOR)
        check(struct.unpack("<2I", emu.read(PICKER_REGISTRY, 8)) == PICKER_REGISTRY_STOCK,
              "borrowed screen is stock before the picker opens")

        open_picker(emu)
        emu.gsleep(0.5)
        emu.shot("2-picker")
        check(emu.cstr(emu.word(PICKER_TITLE)) == b"HOMEBREW APPS", "titled HOMEBREW APPS")
        labels = picker_labels(emu)
        print(f"     rows: {labels}")

        if args.expect_no_apps:
            check(labels == [b"No apps in \\homebrew"], "only the placeholder row")
            emu.touch(150, ROW_Y[0], 2.0)
            check(emu.u8(DIALOG_STATE) == 0 and emu.word(api + 8) == 0,
                  "tapping the placeholder does nothing")
        elif args.expect_rows:
            want = [r.encode() for r in args.expect_rows.split(",")]
            check(labels == want, f"lists {want}")
        elif args.big:
            check(labels == [b"BIG"], "lists BIG, not TOOBIG (1 MB + 1 byte, over the region)")
            rt = nm(HERE / "test_apps" / "big" / "build" / "app.elf")
            t0 = emu.gnow()
            emu.touch(150, ROW_Y[0], 0)
            emu.expect(lambda: emu.u8(DIALOG_STATE) == OK_ITEM, "the app's dialog is up", 60)
            print(f"     dialog up {emu.gnow() - t0:.1f} guest s after the tap (load + test)")
            emu.gsleep(0.5)
            emu.shot("big-dialog")
            step = struct.unpack("<i", emu.read(rt["g_fail_step"], 4))[0]
            check(step == 0, f"image and heap checks passed (g_fail_step = {step})")
            check(emu.cstr(emu.word(OK_RECORD + 4)) == b"BIG OK", "  ...and it says BIG OK")
            emu.touch(*OK_BUTTON, 0)
            emu.expect(lambda: emu.u8(rt["g_app_done"]) == 1 and emu.word(api + 8) == 0,
                       "main() returned, app gone")
        elif args.paging:
            want = [b"A%02d" % i for i in range(1, 15)]
            check(labels == want, "lists the alphabetically-first 14 of 16 apps")
            to_page(emu, 4, "picker page 2/4")
            emu.shot("2-picker-page2")
            launch(emu, api, 1, "about-box",
                   [b"Homebrew SDK for the IC-7300", b"Apps live in \\homebrew"])
            to_page(emu, 8, "picker page 3/4")
            launch(emu, api, 2, "hello-gui", [b"Hello, world!"])
        else:
            check(labels == [b"ABOUT", b"CUBE", b"HELLO", b"MINES"],
                  "lists ABOUT, CUBE, HELLO, MINES (sorted)")
            launch(emu, api, 2, "hello-gui", [b"Hello, world!"])
            launch(emu, api, 0, "about-box",
                   [b"Homebrew SDK for the IC-7300", b"Apps live in \\homebrew"])
            run_cube(emu, api, 1)
            run_mines(emu, api, 3)
            launch(emu, api, 2, "hello-gui", [b"Hello, world!"])     # relaunch after the cube

        emu.press("EXIT", 0)                    # back out of the picker
        emu.expect(lambda: emu.screen_id() == SCREEN_SD_CARD, "back returns to SD CARD")
        # The loader restores the borrowed screen from its idle hook, once it sees the picker gone.
        emu.expect(lambda: struct.unpack("<2I", emu.read(PICKER_REGISTRY, 8)) ==
                   PICKER_REGISTRY_STOCK, "borrowed screen's rows restored")
        emu.gsleep(0.5)
        emu.shot("3-back")
        check(emu.word(PICKER_TITLE) == PICKER_TITLE_STOCK, "borrowed screen's title restored")
        check(emu.word(SAVED_CURSOR) == stock_cursor,
              "borrowed screen's saved cursor restored")

        emu.touch(150, ROW_Y[0], 0)             # Homebrew Apps again: picker reopens
        emu.expect(lambda: emu.screen_id() == SCREEN_PICKER, "picker reopens")
        emu.press("EXIT", 0)
        emu.expect(lambda: emu.screen_id() == SCREEN_SD_CARD, "EXIT: SD CARD")
        emu.press("EXIT", 0)
        emu.expect(lambda: emu.screen_id() == SCREEN_SET, "EXIT: SET")
        emu.press("EXIT", 0)
        emu.expect(lambda: emu.screen_id() < SCREEN_SET, "EXIT: back at the main screen")
        emu.gsleep(0.5)
        emu.shot("4-main")
        check(proc.poll() is None, "emulator still running")
        print(f"all checks passed; screenshots in {args.shots}")
    finally:
        proc.terminate()
        proc.wait()


if __name__ == "__main__":
    main()
