#!/usr/bin/env python3
r"""Rehearse the probe day on the emulator: install the loader on a stock 1.42 radio through
its own SD-card firmware update, run the probe, then put stock 1.42 back the same way.

    bash -c '"$PY" sdk/examples/probe/rehearse.py'
    rehearse.py [--probe-seconds 45] [--update-seconds 480] [--out DIR]

This is docs/PROBE-IC7300.md's procedure, step for step, on the emulator:

  a  stock 1.42 (build_flash.py), factory EEPROM; the card holds the loader container as
     IC-7300\7300_901.dat and \homebrew\PROBE.BIN. Boot.
  b  SET > SD Card > Firmware Update with that file (the touches of sd_update.py), hold YES,
     watch it restart (POWER pressed whenever the boot code waits for it).
  c  power cycle: the loader runs (slot B, its patch in RAM, the Homebrew Apps row), and
     flash_update_summary.py says what the update did to the chip.
  d  start CTRL then PROBE, with test_emu.py's read-only checks (probe_emu.run_control and
     run_probe); keep the CI-V output and \homebrew\probe.log; EXIT to the frequency screen
     and switch off with POWER.
  e  with the emulator off, swap the card's container for stock 7300_142.dat; boot; update
     again; watch it restart.
  f  power cycle: stock 1.42 runs (slot A, stock bytes at the patch sites, no extra row), and
     the chip is compared with the stock chip from (a), region by region.

About 30 minutes on a loaded workstation, most of it the two updates. --keep --work DIR keeps the chip, EEPROM and card, and --from-uninstall then
reruns (e) and (f) alone from them.

Everything lands in --out ($RUNNER_OUT under the build-host runner): results.txt, the two update
summaries, the CI-V capture and the SD log, and screenshots. Screenshots of the radio's own
screen are Icom's pixels: keep them out of git.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import probe_emu as pe  # noqa: E402

sys.path.insert(0, str(pe.REPO / "sdk" / "loader"))
import build as lb  # noqa: E402  (the loader's patch sites and their stock bytes)
from sd_update import MAX_HOLD, UPDATE_TOUCHES, VERSION_RE, YES, confirm_screen  # noqa: E402

SUMMARY = pe.TOOLS / "flash_update_summary.py"
LIST_CURSOR = 0x20390222                # u16, absolute row across pages (hb/firmware.h)
MARKER, SLOT_B, FLASH = 0x7F0000, 0x400000, 8 << 20
REGIONS = [("bootstrap", 0, 0x10000), ("slot A", 0x10000, SLOT_B), ("slot B", SLOT_B, MARKER),
           ("marker sector", MARKER, FLASH)]


class Rehearsal:
    def __init__(self, a):
        self.a = a
        self.out = Path(a.out)
        self.out.mkdir(parents=True, exist_ok=True)
        self.work = (Path(a.work) if a.work else
                     Path(tempfile.mkdtemp(prefix="reh-", dir=os.environ.get("TMPDIR"))))
        self.work.mkdir(parents=True, exist_ok=True)
        self.chip, self.eeprom, self.card = (self.work / n for n in ("chip.bin", "eeprom.img", "sd.img"))
        self.r: pe.Radio | None = None
        self.lines: list[str] = []
        self.failed = 0

    def say(self, s: str) -> None:
        print(s, flush=True)
        self.lines.append(s)

    def check(self, cond: bool, what: str) -> None:
        self.say(("PASS " if cond else "FAIL ") + what)
        if not cond:
            self.failed += 1
            raise SystemExit(1)

    # ---- the radio --------------------------------------------------------------------------
    def boot(self, tag: str) -> pe.Radio:
        self.stop()
        self.r = pe.Radio(self.work, self.chip, self.eeprom, self.card, tag, self.out)
        pressed = self.r.power_on()
        self.say(f"     [{tag}] " + ("waited for POWER: pressed" if pressed else
                                     "started by itself (EEPROM: it was on)"))
        time.sleep(self.a.boot_wait)
        return self.r

    def stop(self) -> None:
        if self.r:
            self.r.stop()
            shutil.copy(self.r.log_path, self.out / self.r.log_path.name)
            self.r = None

    def version(self) -> str:
        ram = self.work / "ram.bin"
        pe.ss.qmp_cmd(self.r.qmp, "pmemsave", val=0x20005000, size=0x400000, filename=str(ram))
        m = VERSION_RE.search(ram.read_bytes())
        ram.unlink()
        return m.group(1).decode() if m else "none"

    def loader_state(self) -> dict:
        r = self.r
        return {
            "idle_site_stock": r.read(lb.IDLE_CALL_SITE, 4) == lb.IDLE_CALL_ORIG,
            "input_site_stock": r.read(lb.INPUT_CALL_SITE, 4) == lb.INPUT_CALL_ORIG,
            "audio_site_stock": r.read(lb.AUDIO_CALL_SITE, 4) == lb.AUDIO_CALL_ORIG,
            "sd_card_rows": r.word(lb.REGISTRY_SD_CARD),
        }

    def screen(self):
        from PIL import Image
        ppm = self.work / "s.ppm"
        pe.ss.qmp_cmd(self.r.qmp, "screendump", filename=str(ppm))
        return Image.open(ppm).convert("RGB")

    def update(self, tag: str) -> None:
        """SET > SD Card > Firmware Update, the first file, hold YES; then let it run, pressing
        POWER whenever the boot code waits for it (the restart after "completed")."""
        r = self.r
        r.to_main_screen()
        self.screen().save(self.out / f"{tag}-nav-0-start.png")
        # MENU > SET > SD Card > Firmware Update. The lists reopen on the page last used (the
        # firmware saves each list's cursor), so after the probe run SET opens on 2/2 and SD
        # CARD on 3/3, and sd_update.py's fixed touches, made for a fresh radio, miss. Page
        # by the list cursor instead: SD Card is SET's row 5 and Firmware Update SD CARD's.
        r.press("MENU", 1.5)
        r.fp.touch(430, 180, 0.2)
        time.sleep(1.5)
        for what in ("SD Card", "Firmware Update"):
            self.goto_row(5, what, tag)
        for n, (x, y, hold, wait, _what) in enumerate(UPDATE_TOUCHES[5:], 1):
            r.fp.touch(x, y, hold)
            time.sleep(wait)
            self.screen().save(self.out / f"{tag}-nav-{n}.png")
        t0 = time.time()
        while time.time() - t0 < 30 and not confirm_screen(now := self.screen()):
            time.sleep(0.5)
        now.save(self.out / f"{tag}-confirm.png")
        self.check(confirm_screen(now), f"[{tag}] the file passes the header check: "
                   "'Do you wish to start the firmware update?'")
        r.fp.raw(f"touch {YES[0]} {YES[1]}")
        t0 = time.time()
        while time.time() - t0 < MAX_HOLD and confirm_screen(now := self.screen()):
            time.sleep(0.5)
        r.fp.raw("release")
        self.check(not confirm_screen(now), f"[{tag}] YES held {time.time() - t0:.1f} s: update started")
        # Done at the marker: the update's last flash step (notes/firmware-update.md). Going
        # to slot B it erases the marker sector and programs the 16-byte tag; going back to
        # slot A it only erases it (seen 23 Nov 2026: the uninstall programs nothing there, so
        # the erased sector is slot A's marker). The restart follows by itself; on the emulator
        # it sometimes stops at the boot code's POWER wait (sd_update.py presses it), so press
        # whenever it waits.
        presses, t0, i, done = 0, time.time(), 0, None
        while time.time() - t0 < self.a.update_seconds:
            if pe.ss.waiting_for_power(r.qmp):
                pe.ss.qmp_cmd(r.qmp, "qom-set", path=pe.GPIO_PATH, property="pwrk-pressed", value=True)
                time.sleep(2)
                pe.ss.qmp_cmd(r.qmp, "qom-set", path=pe.GPIO_PATH, property="pwrk-pressed", value=False)
                presses += 1
            if done is None and "at 0x7f0000" in r.log_path.read_text(errors="replace"):
                done = time.time()
                self.say(f"     [{tag}] reached the slot marker {done - t0:.0f} s after YES")
            if i % 15 == 0:
                self.screen().save(self.out / f"{tag}-update-{i:03d}.png")
            i += 1
            if done is not None and time.time() - done > self.a.boot_wait:
                break
            time.sleep(2)
        self.screen().save(self.out / f"{tag}-after-update.png")
        self.check(done is not None, f"[{tag}] the update ran to the slot marker "
                   f"(POWER pressed {presses} time(s) on the way)")

    def goto_row(self, index: int, what: str, tag: str) -> None:
        """Page the current list (4 rows a page) until row `index` shows, then touch it."""
        r = self.r
        cursor = lambda: int.from_bytes(r.read(LIST_CURSOR, 2), "little")
        c = cursor()
        page = c // 4
        for _ in range(6):
            if page == index // 4:
                break
            step = -1 if page > index // 4 else 1
            r.fp.touch(450, 70 if step < 0 else 160, 0.2)               # the list's up/down
            time.sleep(1.5)
            c2 = cursor()
            page = c2 // 4 if c2 != c else page + step  # paging may or may not move it
            c = c2
        # A touch that lands while the page is still being redrawn can be lost (seen on the
        # a build host, 23 Nov 2026: the list stayed put), so touch again until the screen changes.
        before = r.read(pe.CURRENT_SCREEN, 1)
        for _ in range(3):
            r.fp.touch(200, pe.ROW_Y[index % 4], 0.2)
            time.sleep(2.0)
            if r.read(pe.CURRENT_SCREEN, 1) != before:
                break
        self.screen().save(self.out / f"{tag}-nav-{what.replace(' ', '-')}.png")

    def summary(self, before: Path, after: Path, expect: Path, name: str) -> None:
        p = subprocess.run([sys.executable, str(SUMMARY), "--log", str(self.r_log),
                            "--before", str(before), "--after", str(after), "--expect", str(expect)],
                           capture_output=True, text=True)
        (self.out / name).write_text(p.stdout + p.stderr)
        self.say(f"--- {name}\n{p.stdout}{p.stderr}".rstrip())

    def compare(self, a: bytes, b: bytes, what: str) -> dict[str, bool]:
        same = {n: a[s:e] == b[s:e] for n, s, e in REGIONS}
        self.say(f"     {what}: " + ", ".join(f"{n} {'same' if v else 'DIFFERS'}" for n, v in same.items()))
        return same

    # ---- the day ----------------------------------------------------------------------------
    def run(self) -> int:
        if self.a.from_uninstall:
            return self.uninstall()
        a = self.a
        w = self.work
        self.say("-- a: stock 1.42 radio; card with the loader container and PROBE.BIN")
        loader_dat, loader = pe.build_loader(w)
        pe.build_chip(pe.STOCK_DAT, self.chip, self.eeprom)
        stock_chip = self.chip.read_bytes()
        (w / "stock.bin").write_bytes(stock_chip)
        pe.build_chip(loader_dat, w / "loader-image.bin")
        app_bin, app = pe.build_probe(w)
        ctrl_bin, _ = pe.build_control(w)
        pe.build_card(self.card, {"IC-7300/7300_901.dat": loader_dat, "homebrew/PROBE.BIN": app_bin,
                                  "homebrew/CTRL.BIN": ctrl_bin})
        self.say(f"     loader container md5 {hashlib.md5(loader_dat.read_bytes()).hexdigest()}")

        self.boot("a")
        self.check(self.version() == "1.42", "[a] running 1.42")
        st = self.loader_state()
        self.check(all(st[k] for k in st if k.endswith("_stock")) and st["sd_card_rows"] == 8,
                   f"[a] stock: patch sites hold their stock calls, SD CARD has 8 rows {st}")

        self.say("-- b: install the loader through SET > SD Card > Firmware Update")
        self.update("b")
        self.r_log = self.r.log_path
        self.stop()
        installed = self.chip.read_bytes()
        (w / "installed.bin").write_bytes(installed)
        self.summary(w / "stock.bin", w / "installed.bin", w / "loader-image.bin", "install-summary.txt")

        self.say("-- c: power cycle into the loader")
        self.boot("c")
        self.check(self.version() == "1.42", "[c] running 1.42 (the loader keeps the version)")
        st = self.loader_state()
        self.check(not st["idle_site_stock"] and not st["audio_site_stock"] and st["sd_card_rows"] == 9,
                   f"[c] loader in: patch sites changed, SD CARD has 9 rows {st}")
        self.check(installed[MARKER:MARKER + 16] != stock_chip[MARKER:MARKER + 16],
                   "[c] the slot marker changed (slot B now boots)")
        img = (w / "loader-image.bin").read_bytes()
        self.check(installed[SLOT_B:MARKER] == img[0x10000:0x10000 + MARKER - SLOT_B],
                   "[c] slot B holds the loader image's body")

        self.say("-- d: run the probe")
        self.check(self.r.open_picker(), "[d] Homebrew Apps opens the picker")
        time.sleep(2)
        pe.run_control(self.r, loader, 0, self.say, self.check)
        found = pe.run_probe(self.r, loader, app, 1, a.probe_seconds, self.say, self.check)
        self.r.to_main_screen()         # as the procedure says: leave the menus, then switch off
        self.r.shot("d-before-power-off")
        self.say("     [d] switched off with POWER" if self.r.power_off() else
                 "     [d] POWER did not switch it off (killing the emulator instead)")
        self.stop()
        (self.out / "civ.bin").write_bytes(found["civ"])
        (self.out / "civ-lines.txt").write_text("\n".join(found["lines"]) + "\n")
        log = w / "probe.log"
        self.check(pe.card_get(self.card, "homebrew/probe.log", log), r"[d] \homebrew\probe.log on the card")
        shutil.copy(log, self.out / "probe.log")
        sd_lines = log.read_bytes().decode("ascii").split("\r\n")[:-1]
        self.check(found["lines"] == sd_lines,
                   f"[d] CI-V and the SD log hold the same {len(sd_lines)} lines")
        slots = {ln.fields["slot"] for ln in map(pe.read_probe.parse_line, sd_lines)
                 if ln and ln.tag == "id" and "slot" in ln.fields}
        self.check(slots == {"B"}, f"[d] the probe says slot B booted ({slots})")

        return self.uninstall()

    def uninstall(self) -> int:
        w = self.work
        stock_chip = (w / "stock.bin").read_bytes()
        self.say("-- e: uninstall: stock 7300_142.dat through the same update")
        pe.card_del(self.card, "IC-7300/7300_901.dat")
        pe.build_card_add(self.card, {"IC-7300/7300_142.dat": pe.STOCK_DAT})
        self.boot("e")
        self.update("e")
        self.r_log = self.r.log_path
        self.stop()
        final = self.chip.read_bytes()
        (w / "final.bin").write_bytes(final)
        self.summary(w / "installed.bin", w / "final.bin", w / "stock.bin", "uninstall-summary.txt")

        self.say("-- f: power cycle into stock")
        self.boot("f")
        self.check(self.version() == "1.42", "[f] running 1.42")
        st = self.loader_state()
        self.check(all(st[k] for k in st if k.endswith("_stock")) and st["sd_card_rows"] == 8,
                   f"[f] stock again: patch sites stock, SD CARD has 8 rows {st}")
        same = self.compare(final, stock_chip, "final chip against the stock chip from (a)")
        self.check(same["bootstrap"] and same["slot A"], "[f] bootstrap and slot A are stock")
        self.check(same["marker sector"],
                   "[f] the marker sector is as stock (slot A boots, as on a radio never updated)")
        self.say("     slot B " + ("is as stock" if same["slot B"] else
                 "still holds the loader image, dormant: the updater only writes the slot it "
                 "switches to, and the next update overwrites it"))
        self.stop()
        self.say("ALL PASS")
        return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--probe-seconds", type=float, default=45.0)
    ap.add_argument("--update-seconds", type=float, default=480.0)
    ap.add_argument("--boot-wait", type=float, default=40.0)
    ap.add_argument("--out", default=os.environ.get("RUNNER_OUT", str(Path.cwd() / "rehearse-out")))
    ap.add_argument("--keep", action="store_true", help="keep the work directory")
    ap.add_argument("--work", help="work directory (default: a new one in $TMPDIR)")
    ap.add_argument("--from-uninstall", action="store_true",
                    help="start at (e), from a --keep'd --work directory of an earlier run")
    a = ap.parse_args()
    reh = Rehearsal(a)
    try:
        return reh.run()
    except SystemExit as e:
        return int(e.code or 0)
    finally:
        reh.stop()
        (reh.out / "results.txt").write_text("\n".join(reh.lines) + "\n")
        if not a.keep:
            shutil.rmtree(reh.work, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
