#!/usr/bin/env python3
"""Boot one IC-7300 firmware image headless and check that the radio works: PASS/FAIL per check.

Built 22 Nov 2026 to answer "does every release still boot and run?" (1.11 to 1.42), and
to keep answering it nightly. It drives the radio the way a person and a logging program
would: the front panel through the machine's control socket (fp.py), CI-V on SCIF0
(civ.py), and judges the result from the LCD and the radio's own CI-V replies, never from
firmware RAM, so the same checks hold on every release.

    fw_smoke.py --dat private/ic7300/versions/7300_130.dat [--no-pwrk] [--shots DIR] [--json]
    fw_smoke.py --flash FLASH.bin ...

Checks, in order (a later one needs the earlier ones):
  first power-on   (--no-pwrk only) switch on once and pull the plug, see main()
  boot        the main screen is up: CI-V answers and the LCD stops being the splash
  main        the main screen draws its frequency, mode and meter areas
  civ         CI-V 03 (read frequency), 05 (set it) and 04 (read mode) answer, and 03 reads
              back what 05 set
  dial        turning the MAIN DIAL moves the frequency (CI-V 03) and redraws its digits
  menu        MENU opens a screen, EXIT brings the main screen back
  scope       M.SCOPE shows the mini scope; held, the full SPECTRUM SCOPE with its soft keys
  function    FUNCTION opens its screen
  version     SET > Others > Information > Version opens (saved as version.png with --shots)

"Changed" and "came back" are measured on the LCD as the share of pixels that differ,
outside the clock (which ticks). The thresholds were chosen on 1.42 and the older releases
together: opening a screen changes 10-60 % of the LCD, coming back leaves under 1 %.

Timing is on the guest's clock (the machine's vclock-ms, key holds are guest-timed), so a
loaded host makes a run slower, not different. -icount shift=1,sleep=off by default: the
same instruction timing as the panel, without waiting out the guest's idle time.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from PIL import Image, ImageChops

sys.path.insert(0, str(Path(__file__).resolve().parent))
from civ import Civ  # noqa: E402
from fp import FrontPanel, resolve_key  # noqa: E402
from qemu_launch import QEMU, RTC_PINNED  # noqa: E402
from screenshot import qmp_cmd, waiting_for_power  # noqa: E402
from vdc5_framebuffer_peek import GPIO_PATH, qmp_open  # noqa: E402

TOOLS = Path(__file__).resolve().parent

# LCD regions (x0, y0, x1, y1) on the 480x272 main screen; the layout is the same from
# 1.11 to 1.42.
CLOCK = (360, 0, 420, 22)
MODE = (55, 0, 150, 32)
FREQ = (40, 34, 370, 100)
METER = (0, 108, 330, 150)

OPENED = 0.08      # a new screen changes at least this share of the LCD
SAME = 0.01        # back on the main screen: at most this share differs


class Radio:
    """One headless QEMU with its QMP, front-panel and CI-V sockets."""

    def __init__(self, flash: Path, eeprom: Path, workdir: Path, icount: str, log: Path,
                 extra: list[str] = ()):
        self.dir = workdir
        self.shots = None
        qmp, fp, civ = workdir / "q.sock", workdir / "fp.sock", workdir / "civ.sock"
        cmd = [str(QEMU), "-M", "icom-ic7300", "-display", "none", "-kernel", str(flash),
               "-monitor", "none",
               # a drive, not an image: the firmware's writes land in the file (see main)
               "-drive", f"if=none,id=ee,format=raw,file={eeprom}", "-M", "eeprom-drive=ee",
               "-qmp", f"unix:{qmp},server,nowait",
               "-chardev", f"socket,id=fpctl,path={fp},server=on,wait=off",
               "-chardev", f"socket,id=civ,path={civ},server=on,wait=off",
               "-serial", "chardev:civ", *RTC_PINNED, *extra]
        if icount != "off":     # "off": no -icount at all, host-timed
            cmd += ["-icount", icount]
        self.log = open(log, "w")
        self.proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=self.log,
                                     stderr=self.log)
        t0 = time.time()
        while not qmp.exists() and time.time() - t0 < 10:
            time.sleep(0.05)
        time.sleep(0.2)
        self.qmp = qmp_open(str(qmp))
        self.fp = FrontPanel(str(fp))
        self.civ = Civ(str(civ))

    def vclock(self) -> float:
        return qmp_cmd(self.qmp, "qom-get", path="/machine", property="vclock-ms")["return"] / 1000

    def wait_guest(self, seconds: float, wall_cap: float = 120) -> None:
        start, t0 = self.vclock(), time.time()
        while self.vclock() - start < seconds and time.time() - t0 < wall_cap:
            time.sleep(0.05)

    def screen(self) -> Image.Image:
        ppm = self.dir / "screen.ppm"
        qmp_cmd(self.qmp, "screendump", filename=str(ppm))
        return Image.open(ppm).convert("RGB")

    def press(self, key: str, hold_s: float = 0.15, settle: float = 1.5) -> None:
        off, bit = resolve_key(key)
        self.fp.raw(f"hold {off:x} {bit} {round(hold_s * 1000)}")
        self.wait_guest(hold_s + settle)

    def touch(self, x: int, y: int, settle: float = 1.5) -> None:
        self.fp.raw(f"touch {x} {y}")
        self.wait_guest(0.15)
        self.fp.raw("release")
        self.wait_guest(settle)

    def close(self) -> None:
        self.proc.terminate()
        try:
            self.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.proc.kill()
        self.log.close()


def diff(a: Image.Image, b: Image.Image, box=None) -> float:
    """Share of pixels that differ, inside box or over the LCD less the clock."""
    d = ImageChops.difference(a, b).convert("L").point(lambda v: 255 if v > 24 else 0)
    if box:
        d = d.crop(box)
        return sum(d.histogram()[255:]) / (d.width * d.height)
    total = sum(d.histogram()[255:]) - sum(d.crop(CLOCK).histogram()[255:])
    area = d.width * d.height - (CLOCK[2] - CLOCK[0]) * (CLOCK[3] - CLOCK[1])
    return total / area


def lit(img: Image.Image, box) -> float:
    """Share of the box's pixels that are drawn (not the black background)."""
    g = img.crop(box).convert("L").point(lambda v: 255 if v > 48 else 0)
    return g.histogram()[255] / (g.width * g.height)


def bcd_freq(payload: bytes) -> int:
    """CI-V's 5-byte little-endian BCD frequency."""
    return sum(((b >> 4) * 10 + (b & 15)) * 100 ** i for i, b in enumerate(payload[:5]))


def to_bcd(hz: int) -> list[int]:
    out = []
    for _ in range(5):
        two, hz = hz % 100, hz // 100
        out.append((two // 10) << 4 | two % 10)
    return out


def civ_reply(radio: Radio, *payload: int) -> bytes | None:
    """The radio's answer to one command (cmd byte onward), or None."""
    for _ in range(3):
        for f in radio.civ.cmd(*payload, timeout=2.0):
            if len(f) >= 3 and f[1] == 0x94:
                return f[2:]
        radio.wait_guest(0.5)
    return None


class Run:
    def __init__(self, shots: Path | None):
        self.results: list[tuple[str, bool, str]] = []
        self.shots = shots

    def check(self, name: str, ok: bool, detail: str) -> bool:
        self.results.append((name, bool(ok), detail))
        print(f"{'PASS' if ok else 'FAIL'} {name}: {detail}", flush=True)
        return bool(ok)

    def save(self, img: Image.Image, name: str) -> None:
        if self.shots:
            img.save(self.shots / f"{name}.png")


def settled(radio: Radio, limit: float = 6.0) -> Image.Image:
    """The LCD once it stops changing (outside the clock), or after `limit` guest seconds.

    1.11 redraws the band's settings (P.AMP, AGC) a second or two after the frequency, so a
    reference taken straight after tuning differs from the same screen a moment later.
    """
    prev = radio.screen()
    start = radio.vclock()
    while radio.vclock() - start < limit:
        radio.wait_guest(0.5)
        cur = radio.screen()
        if diff(cur, prev) == 0:
            return cur
        prev = cur
    return prev


def back_to_main(radio: Radio, main: Image.Image) -> float:
    """EXIT until the main screen is back (at most six times); returns the last diff."""
    d = 1.0
    for _ in range(6):
        radio.press("EXIT")
        back = settled(radio)
        d = diff(back, main)
        if d <= SAME:
            break
    if d > SAME and radio.shots:
        n = time.monotonic_ns()
        back.save(radio.shots / f"back_{n}.png")
        main.save(radio.shots / f"back_{n}_want.png")
    return d


def power_up(radio: Radio, press: bool, boot_seconds: float) -> tuple[int | None, float]:
    """Press POWER (or not), then wait for CI-V; the frequency it reports and the guest time."""
    if press:
        t0 = time.time()
        while time.time() - t0 < 30 and not waiting_for_power(radio.qmp):
            time.sleep(0.1)
        qmp_cmd(radio.qmp, "qom-set", path=GPIO_PATH, property="pwrk-hold-ms", value=1000)
    start = radio.vclock()
    while radio.vclock() - start < boot_seconds:
        r = civ_reply(radio, 0x03)
        if r and r[0] == 0x03 and len(r) >= 6:
            return bcd_freq(r[1:]), radio.vclock() - start
        radio.wait_guest(1.0)
    return None, radio.vclock() - start


def smoke(radio: Radio, run: Run, args) -> None:
    # --- boot: power on (unless the EEPROM brings it straight up), then wait for CI-V
    freq, booted = power_up(radio, not args.no_pwrk, args.boot_seconds)
    # CI-V answers a little before the main screen has finished its first draw
    radio.wait_guest(3.0)
    main = radio.screen()
    run.save(main, "main")
    if not run.check("boot", freq is not None,
                     f"CI-V up after {booted:.1f} s guest" if freq else
                     f"no CI-V reply in {args.boot_seconds:.0f} s guest"):
        return

    # --- main screen: something drawn in each of the areas the main screen always has
    areas = {"freq": lit(main, FREQ), "mode": lit(main, MODE), "meter": lit(main, METER)}
    run.check("main", all(v > 0.02 for v in areas.values()),
              " ".join(f"{k} {v:.0%}" for k, v in areas.items()))

    # --- CI-V: 05 sets, 03 reads it back, 04 reads the mode
    want = 7_074_000
    r05 = civ_reply(radio, 0x05, *to_bcd(want))
    radio.wait_guest(0.5)
    r03 = civ_reply(radio, 0x03)
    got = bcd_freq(r03[1:]) if r03 and len(r03) >= 6 else None
    r04 = civ_reply(radio, 0x04)
    run.check("civ", r05 == b"\xfb" and got == want and r04 is not None and r04[0] == 0x04,
              f"05 -> {r05.hex() if r05 else None}, 03 -> {got}, "
              f"04 -> {r04.hex() if r04 else None}")
    main = settled(radio)

    # --- dial
    radio.fp.raw("add16 18 40")
    radio.wait_guest(1.5)
    r03 = civ_reply(radio, 0x03)
    after = bcd_freq(r03[1:]) if r03 and len(r03) >= 6 else None
    turned = settled(radio)
    run.check("dial", after is not None and after != want and diff(turned, main, FREQ) > 0.01,
              f"{want} -> {after}, digits {diff(turned, main, FREQ):.1%} redrawn")
    # Keep the screen straight after tuning as the return reference. The former
    # MENU/EXIT workaround for 1.11's grey digits masked an OpenVG image-mode bug
    # (see machines/ic7300/notes/firmware-versions-diff.md, section 7).
    main = turned

    # --- MENU / EXIT
    radio.press("MENU")
    menu = radio.screen()
    run.save(menu, "menu")
    opened = diff(menu, main)
    closed = back_to_main(radio, main)
    run.check("menu", opened > OPENED and closed <= SAME,
              f"MENU changed {opened:.0%}, EXIT left {closed:.1%}")

    # --- M.SCOPE: a press shows the mini scope (and another hides it), held 1 s the full one
    radio.press("M.SCOPE")
    mini = radio.screen()
    run.save(mini, "scope_mini")
    d_mini = diff(mini, main)
    radio.press("M.SCOPE")
    radio.press("M.SCOPE", hold_s=1.5, settle=2.0)
    full = radio.screen()
    run.save(full, "scope_full")
    d_full = diff(full, main)
    softkeys = lit(full, (0, 236, 480, 272))
    closed = back_to_main(radio, main)
    run.check("scope", d_mini > 0.02 and d_full > OPENED and softkeys > 0.05 and closed <= SAME,
              f"mini {d_mini:.0%}, full {d_full:.0%} (soft keys {softkeys:.0%}), "
              f"EXIT left {closed:.1%}")

    # --- FUNCTION
    radio.press("FUNCTION")
    fn = radio.screen()
    run.save(fn, "function")
    opened = diff(fn, main)
    closed = back_to_main(radio, main)
    run.check("function", opened > OPENED and closed <= SAME,
              f"FUNCTION changed {opened:.0%}, EXIT left {closed:.1%}")

    # --- VERSION: MENU > SET > Others > Information > Version
    steps = []
    radio.press("MENU")
    for (x, y) in args.version_path:
        radio.touch(x, y)
        steps.append(radio.screen())
    if steps:
        run.save(steps[-1], "version")
        for i, img in enumerate(steps[:-1]):
            run.save(img, f"version_step{i + 1}")
        changed = [diff(b, a) for a, b in zip([menu] + steps[:-1], steps)]
        closed = back_to_main(radio, main)
        run.check("version", all(c > 0.02 for c in changed),
                  "screens changed " + ", ".join(f"{c:.0%}" for c in changed)
                  + f"; EXIT left {closed:.1%}")


def parse_xy(s: str) -> list[tuple[int, int]]:
    return [tuple(int(v) for v in p.split(",")) for p in s.split()] if s else []


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--dat", type=Path, help="Icom update file (.dat or .zip): built first")
    src.add_argument("--flash", type=Path, help="flash image from build_flash.py")
    ap.add_argument("--no-pwrk", action="store_true",
                    help="boot straight on (EEPROM power bit set) instead of pressing POWER")
    ap.add_argument("--shots", type=Path, help="save the screens here")
    ap.add_argument("--json", action="store_true", help="also print the results as one JSON line")
    ap.add_argument("--boot-seconds", type=float, default=60, help="guest seconds to wait for CI-V")
    ap.add_argument("--icount", default="shift=1,sleep=off")
    # MENU's SET tile, SET's page-down arrow, Others, Information, Version (x,y LCD pixels)
    ap.add_argument("--version-path", type=parse_xy,
                    default=parse_xy(os.environ.get("FW_SMOKE_VERSION_PATH",
                                                    "430,180 450,165 200,180 200,52 200,52")))
    args = ap.parse_args(argv)

    work = Path(tempfile.mkdtemp(prefix="fwsmoke", dir=os.environ.get("TMPDIR")))
    run = Run(args.shots)
    if args.shots:
        args.shots.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    version = "?"
    radio = None
    try:
        flash = args.flash
        if args.dat:
            flash = work / "flash.bin"
            out = subprocess.run([sys.executable, str(TOOLS / "build_flash.py"), "--dat", str(args.dat),
                                  "--out", str(flash), "--json"], capture_output=True, text=True)
            info = json.loads(out.stdout or "{}")
            version = info.get("version", "?")
            if not run.check("build", out.returncode == 0, info.get("error") or f"version {version}"):
                return report(run, version, t0, args)
        eeprom = work / "eeprom.img"
        from build_riic_eeprom_image import build as build_eeprom
        import contextlib
        import io
        with contextlib.redirect_stdout(io.StringIO()):
            build_eeprom(eeprom, pwrk_hold=True)
        log = (args.shots or work) / "qemu.log"
        if args.no_pwrk:
            # "Straight on" is what a radio does when its supply returns after being lost while
            # it was on (EEPROM 0x3e00 bit 7, set by the firmware at power-on). So switch it on
            # once, let it run, and pull the plug: the EEPROM is then as this release left it.
            # Setting the bit in the tracked image instead only works on 1.41/1.42: the image is
            # in their EEPROM format (signature "SX3765 V4.81-000" at 0x3e80), and an older
            # release that finds another format at power-up clears the bit and stays off
            # waiting for POWER; pressing it, the release rewrites the EEPROM in its own format
            # (its defaults; the 0x3ec0 adjustment block survives). Forcing the old signature
            # onto 1.42-format contents was tried, and garbles the main screen (22 Nov 2026).
            first = Radio(flash, eeprom, work, args.icount, log.with_name("qemu-first.log"))
            try:
                ok, _ = power_up(first, True, args.boot_seconds)
                if ok is not None:
                    first.wait_guest(5.0)   # let the EEPROM writes finish
            finally:
                first.close()
            if not run.check("first power-on", ok is not None and eeprom.read_bytes()[0x3E00] & 0x80,
                             f"EEPROM power bit {eeprom.read_bytes()[0x3E00]:#04x}"):
                return report(run, version, t0, args)
        radio = Radio(flash, eeprom, work, args.icount, log)
        radio.shots = args.shots
        smoke(radio, run, args)
    finally:
        if radio:
            radio.close()
        shutil.rmtree(work, ignore_errors=True)
    return report(run, version, t0, args)


def report(run: Run, version: str, t0: float, args) -> int:
    ok = all(r[1] for r in run.results)
    wall = time.time() - t0
    print(f"{'PASS' if ok else 'FAIL'} {version}{' --no-pwrk' if args.no_pwrk else ''}: "
          f"{sum(r[1] for r in run.results)}/{len(run.results)} checks in {wall:.0f} s")
    if args.json:
        print(json.dumps({"version": version, "no_pwrk": args.no_pwrk, "ok": ok, "wall_s": round(wall),
                          "checks": {n: {"ok": o, "detail": d} for n, o, d in run.results}}))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
