#!/usr/bin/env python3
"""Boot every IC-705 firmware release in the private manifest and check each one works.

Brian, 22 Nov 2026: "download all the 705 firmware versions and test each to make sure there
are no issues". The releases (Icom's E and J updates, 1.08-1.40) are listed with their
source and hashes in private/ic705/firmware/MANIFEST.json; notes/firmware-matrix.md says
where they came from and what this found.

For each release, in parallel:
  1. build_flash.py --out-dir: flash.bin, fpga-flash.bin, info.json (whose qemu_args make the
     chip models answer the versions the release expects);
  2. boot headless with a blank microSD card and the fpctl socket, to --boot-vms of guest time;
  3. check, all in guest time so host load cannot change the result:
     - boot:    the screen is lit and is the main screen (see "Telling the main screen"
                below), with no error dialog (its red icon, see error_dialog());
     - dial:    enc MAIN_DIAL 50 changes the frequency read-out;
     - ptt:     PTT on changes the screen (TX icon, Po); PTT off restores it;
     - scope:   hold M.SCOPE (a long press) changes most of the lower screen;
     - menu:    MENU changes the screen and EXIT returns to the main screen;
     - power:   a 3 s POWER press switches it off (screen goes black, machine power cut), and
                a 1.5 s press switches it on again, back to the main screen;
     - sd:      the radio mounted the blank card: it creates IC-705/ on a card that lacks it
                (notes/sdcard.md), checked with mtools after QEMU exits.
Results: a table on stdout and results.json; screenshots under --out/<release>/ (they show
Icom's UI, so they stay out of the repo; on the build host --out defaults to $RUNNER_OUT).

Telling the main screen. No reference image of any release's main screen is stored (Icom's
pixels). Instead the run boots 705E140 too, and each release's boot screen is compared with
705E140's from the same run: the fraction of pixels that differ. The main screens of all
releases share their layout, so a working boot differs by a few percent (icons, labels); an
error dialog, a splash or a black screen differs by far more. The negative control
(--control, on by default) boots a 1.10 release *without* its version options, which must
come up on a version error and must be scored as a failure; if it is not, the detector is
broken and the run says so.

Usage (a build host):
    bash -c '"$PY" machines/ic705/tools/fw_matrix.py --jobs 26'
    fw_matrix.py --only E110,J108 --jobs 2
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import shutil
import subprocess
import tempfile
import time
import traceback
from pathlib import Path

from PIL import Image, ImageChops

import build_flash
import probe_boot
from fpctl_check import Fpctl

# Screen regions (480x272 LCD). The frequency read-out sits in the upper half of the main
# screen; the scope, when opened, takes over the lower part.
FREQ_BOX = (0, 40, 480, 140)
LOWER_BOX = (0, 140, 480, 272)
# A pixel "differs" when any channel moves by more than this (anti-aliasing and the blinking
# cursor stay below it).
PIX_THRESH = 40
# Boot screen against 705E140's: above this fraction of differing pixels it is not the main
# screen. First a build host run (22 Nov 2026): working releases 0.0%, a version-error dialog over the
# main screen 13.4-13.9%.
MAIN_MAX_DIFF = 0.03
# The firmware's error dialogs (every "... firmware is wrong version", English or Japanese)
# have a red disc with a white cross at the dialog's top left, inside this box; the main
# screen has nothing red there (the red TX icon is above it, at y < 25).
ERROR_ICON_BOX = (60, 55, 125, 120)
ERROR_ICON_MIN_PIXELS = 300


def error_dialog(im: Image.Image) -> int:
    """Strongly red pixels where an error dialog puts its icon (0 on the main screen)."""
    return sum(1 for r, g, b in im.crop(ERROR_ICON_BOX).convert("RGB").getdata()
               if r > 170 and g < 90 and b < 90)


def diff_frac(a: Image.Image, b: Image.Image, box=None) -> float:
    if box:
        a, b = a.crop(box), b.crop(box)
    d = ImageChops.difference(a.convert("RGB"), b.convert("RGB")).convert("L")
    hist = d.point(lambda v: 255 if v > PIX_THRESH else 0).histogram()
    return hist[255] / (a.width * a.height)


def mean_level(im: Image.Image) -> float:
    g = im.convert("L")
    h = g.histogram()
    return sum(i * n for i, n in enumerate(h)) / max(1, sum(h))


def make_blank_card(path: Path) -> bool:
    here = Path(__file__).resolve().parent
    r = subprocess.run([os.environ.get("PY", "python3"), str(here / "build_sdcard.py"), "-o",
                        str(path), "--blank"],
                       capture_output=True, text=True)
    if r.returncode:
        print(f"no SD card: build_sdcard.py failed: {r.stderr.strip()[-300:]}", flush=True)
    return r.returncode == 0


def card_has_ic705_dir(card: Path) -> str:
    """'yes' / 'no' / 'unknown (why)': did the radio create IC-705/ on the blank card."""
    # Partition 1 starts at sector 8192 (build_sdcard.py).
    r = subprocess.run(["mdir", "-b", "-i", f"{card}@@{8192 * 512}", "::/"],
                       capture_output=True, text=True)
    if r.returncode and "not found" not in (r.stderr + r.stdout).lower():
        return f"unknown ({(r.stderr or r.stdout).strip()[-120:]})"
    return "yes" if any(l.rstrip("/").upper().endswith("IC-705")
                        for l in r.stdout.splitlines()) else "no"


class Run:
    def __init__(self, name: str, zip_path: Path, out: Path, a, version_args: bool = True):
        self.name, self.zip, self.out, self.a = name, zip_path, out, a
        self.version_args = version_args
        self.res: dict = {"release": name, "checks": {}, "notes": [], "screens": []}

    def check(self, what: str, ok: bool, note: str = "") -> bool:
        self.res["checks"][what] = "pass" if ok else "FAIL"
        if note:
            self.res["notes"].append(f"{what}: {note}")
        return ok

    def run(self) -> dict:
        t0 = time.time()
        try:
            self._run()
        except Exception as e:  # one release's crash must not stop the matrix
            self.res["notes"].append(f"exception: {e!r}")
            self.res["traceback"] = traceback.format_exc()
            self.check("run", False)
        self.res["wall_s"] = round(time.time() - t0)
        return self.res

    def _run(self) -> None:
        a, out = self.a, self.out
        out.mkdir(parents=True, exist_ok=True)
        work = Path(tempfile.mkdtemp(prefix="fwm-"))
        flash, fpga = work / "flash.bin", work / "fpga-flash.bin"
        info = build_flash.build(self.zip, flash, fpga)
        if not self.version_args:
            info["qemu_args"] = []
        (work / "info.json").write_text(json.dumps(info, indent=2) + "\n")
        (out / "info.json").write_text(json.dumps(info, indent=2) + "\n")
        self.res.update(version=info["version"], region=info["region"], build=info["build"],
                        qemu_args=info["qemu_args"])
        card = None
        if not a.no_sd and a.card_template:
            card = work / "card.img"
            subprocess.run(["cp", "--sparse=always", str(a.card_template), str(card)], check=True)
        qmp_path, fp_path = work / "q.sock", work / "fp.sock"
        qemu = next(p for p in probe_boot.QEMU_CANDIDATES if p.exists())
        cmd = [str(qemu), "-M", "icom-ic705", "-display", "none", "-kernel", str(flash),
               "-serial", "none", "-monitor", "none", "-qmp", f"unix:{qmp_path},server,nowait",
               "-chardev", f"socket,id=fpctl,path={fp_path},server=on,wait=off",
               *probe_boot.board_args(fpga_flash=fpga, flash=flash)]
        if card:
            cmd += ["-drive", f"if=sd,format=raw,file={card}"]
        (out / "cmd").write_text(" ".join(cmd) + "\n")
        proc = subprocess.Popen(cmd, stdout=open(out / "qemu.log", "w"), stderr=subprocess.STDOUT)
        try:
            self._drive(proc, qmp_path, fp_path)
        finally:
            if proc.poll() is None:
                try:
                    self.q.cmd("quit")
                    proc.wait(timeout=20)
                except Exception:
                    proc.kill()
                    proc.wait()
        if proc.returncode not in (0, None, -9):
            self.res["notes"].append(f"qemu exit {proc.returncode}")
        if card:
            got = card_has_ic705_dir(card)
            self.check("sd", got == "yes", "" if got == "yes" else f"IC-705/ on card: {got}")
        shutil.rmtree(work, ignore_errors=True)

    def _drive(self, proc, qmp_path: Path, fp_path: Path) -> None:
        a, out = self.a, self.out
        q = self.q = probe_boot.Qmp(qmp_path)

        def vms() -> int:
            return int(q.cmd("qom-get", path="/machine", property="vclock-ms")["return"])

        def wait_vms(ms: int, cap_s: int = 900) -> None:
            end, deadline = vms() + ms, time.time() + cap_s
            while vms() < end and time.time() < deadline and proc.poll() is None:
                time.sleep(0.3)

        def shot(tag: str) -> Image.Image:
            ppm = out / f"{tag}.ppm"
            q.cmd("screendump", filename=str(ppm))
            im = Image.open(ppm).convert("RGB")
            im.save(out / f"{tag}.png")
            ppm.unlink()
            self.res["screens"].append(str(out / f"{tag}.png"))
            return im

        wait_vms(a.boot_vms)
        if proc.poll() is not None:
            self.check("boot", False, f"QEMU exited ({proc.returncode}) before the main screen")
            return
        fp = Fpctl(fp_path)
        boot = shot("1-boot")
        self.boot_img = boot
        lit = mean_level(boot) > 8
        self.check("lit", lit, "" if lit else "screen black after boot")
        if not lit:
            return
        red = error_dialog(boot)
        self.check("no-error", red < ERROR_ICON_MIN_PIXELS,
                   "" if red < ERROR_ICON_MIN_PIXELS else f"error dialog ({red} red icon pixels)")

        before = boot
        fp.cmd("enc MAIN_DIAL 50")
        wait_vms(600)
        tuned = shot("2-dial")
        f = diff_frac(before, tuned, FREQ_BOX)
        self.check("dial", f > 0.002, f"frequency area changed {f:.3%}")

        # PTT (P5_5 MICPTT, machine "ptt"; notes/bring-up.md "Transmit"): keyed, the TX icon
        # turns solid and Po shows; released, the screen comes back as it was.
        fp.cmd("ptt 1")
        wait_vms(1000)
        tx = shot("2b-ptt")
        fp.cmd("ptt 0")
        wait_vms(1500)
        rx = shot("2c-ptt-released")
        f_on, f_off = diff_frac(tuned, tx), diff_frac(tuned, rx)
        self.check("ptt", f_on > 0.002 and f_off < 0.005,
                   f"keyed changed {f_on:.2%}, released differs {f_off:.2%}")
        tuned = rx

        fp.cmd("hold M_SCOPE")
        wait_vms(1200)
        scope = shot("3-mscope")
        f = diff_frac(tuned, scope, LOWER_BOX)
        self.check("scope", f > 0.05, f"lower screen changed {f:.1%}")
        fp.cmd("hold M_SCOPE")          # close it again: back to the plain main screen
        wait_vms(1200)

        base = shot("4-before-menu")
        fp.cmd("press MENU")
        wait_vms(1000)
        menu = shot("5-menu")
        f_open = diff_frac(base, menu)
        fp.cmd("press EXIT")
        wait_vms(1000)
        back = shot("6-after-exit")
        f_back = diff_frac(base, back)
        self.check("menu", f_open > 0.10 and f_back < 0.02,
                   f"MENU changed {f_open:.1%}, after EXIT {f_back:.1%} from before")

        # Power: 3 s press (long press shows POWER OFF..., then the off sequence), give it
        # time to cut the power, then a 1.5 s press, as on the radio.
        fp.cmd("press POWER 3000")
        wait_vms(a.off_vms)
        off = shot("7-off")
        dark = mean_level(off) < 3
        self.check("power-off", dark, f"screen level {mean_level(off):.1f} after the off press")
        fp.cmd("press POWER 1500")
        wait_vms(a.boot_vms)
        again = shot("8-on-again")
        f = diff_frac(back, again)
        self.check("power-on", f < 0.05,
                   f"main screen after power-on differs {f:.1%} from before power-off")


def load_manifest(path: Path) -> dict:
    m = json.loads(path.read_text())
    return m["releases"]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--manifest", type=Path,
                    default=probe_boot.PRIVATE / "firmware" / "MANIFEST.json")
    ap.add_argument("--only", default="", help="comma-separated substrings of release names")
    ap.add_argument("--jobs", type=int, default=8, help="emulators at once (buildhost_run --slots)")
    ap.add_argument("--out", type=Path, default=Path(os.environ.get("RUNNER_OUT") or
                                                     tempfile.mkdtemp(prefix="fwmatrix-")))
    ap.add_argument("--boot-vms", type=int, default=25000,
                    help="guest ms from power-on to the main screen check (stock boots in ~11 s)")
    ap.add_argument("--off-vms", type=int, default=8000,
                    help="guest ms after the off press before checking the power is off")
    ap.add_argument("--no-sd", action="store_true", help="boot without a microSD card")
    ap.add_argument("--no-control", action="store_true",
                    help="skip the negative control (1.10 without its version options)")
    a = ap.parse_args()
    a.out.mkdir(parents=True, exist_ok=True)
    fwdir = a.manifest.parent
    rel = load_manifest(a.manifest)
    names = [n for n in rel if not a.only or any(s in n for s in a.only.split(","))]
    a.card_template = None
    if not a.no_sd:
        tmpl = Path(tempfile.mkdtemp(prefix="fwm-card-")) / "blank.img"
        a.card_template = tmpl if make_blank_card(tmpl) else None
    runs = [Run(n, fwdir / rel[n]["zip"]["file"], a.out / n, a) for n in names]
    if "705E140" not in names and "705E140" in rel:
        runs.append(Run("705E140", fwdir / rel["705E140"]["zip"]["file"], a.out / "705E140", a))
    control = None
    if not a.no_control and "705E110" in rel:
        control = Run("control:705E110-no-version-args", fwdir / rel["705E110"]["zip"]["file"],
                      a.out / "control-705E110", a, version_args=False)
        runs.append(control)
    print(f"{len(runs)} runs, {a.jobs} at a time, screens in {a.out}", flush=True)
    with concurrent.futures.ThreadPoolExecutor(a.jobs) as pool:
        futs = {pool.submit(r.run): r for r in runs}
        for f in concurrent.futures.as_completed(futs):
            r = futs[f]
            print(f"done {r.name}: {r.res['checks']} ({r.res.get('wall_s')} s)", flush=True)

    ref = next((r for r in runs if r.name == "705E140" and hasattr(r, "boot_img")), None)
    for r in runs:
        if not hasattr(r, "boot_img"):
            continue
        if ref is None:
            r.res["notes"].append("main: no 705E140 reference in this run")
            continue
        f = diff_frac(ref.boot_img, r.boot_img)
        r.check("main", f < MAIN_MAX_DIFF, f"boot screen differs {f:.1%} from 705E140's")
    for r in runs:
        r.res["result"] = ("PASS" if r.res["checks"] and
                           all(v == "pass" for v in r.res["checks"].values()) else "FAIL")
    control_ok = None
    if control:
        control_ok = (control.res["checks"].get("main") == "FAIL" and
                      control.res["checks"].get("no-error") == "FAIL")
        control.res["result"] = "ok (failed as it must)" if control_ok else "DETECTOR BROKEN"

    cols = ["main", "no-error", "lit", "dial", "ptt", "scope", "menu", "power-off", "power-on", "sd"]
    print("\n| release | version | region | result | " + " | ".join(cols) + " | notes |")
    print("|---|---|---|---|" + "---|" * len(cols) + "---|")
    for r in sorted(runs, key=lambda r: r.name):
        c = r.res["checks"]
        print(f"| {r.name} | {r.res.get('version', '?')} | {r.res.get('region', '?')} | "
              f"{r.res['result']} | " + " | ".join(c.get(k, "-") for k in cols) +
              f" | {'; '.join(r.res['notes'])} |")
    (a.out / "results.json").write_text(json.dumps([r.res for r in runs], indent=2) + "\n")
    print(f"\nresults: {a.out / 'results.json'}")
    real = [r for r in runs if r is not control]
    bad = [r.name for r in real if r.res["result"] != "PASS"]
    if control is not None and not control_ok:
        print("FAIL: the negative control was not detected; the main-screen check is broken")
        return 1
    print(f"{'PASS' if not bad else 'FAIL'}: {len(real) - len(bad)}/{len(real)} releases pass"
          + (f"; failing: {', '.join(bad)}" if bad else ""))
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
