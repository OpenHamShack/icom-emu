"""`fwmod verify`: boot a build in the emulator and check each feature it carries.

    bash -c '"$PY" tools/fwmod/fwmod verify OUT.dat \\
        --stock private/ic7300/7300_142.dat --manifest OUT.json [--sd-update]'

Which checks run follows the manifest's recipes. Each boots the build headless next to a stock
reference (one emulator each, in parallel) and drives it as an operator would, through the
front-panel socket and CI-V:

  logo     the held splash: the wordmark's box shows the recipe's mask (white = min(R,G,B),
           mean error under 12 of 255), where ICOM was is dark if the logo moved, and the
           frame differs from stock's
  labels   MENU > SET > SD Card, both pages, on the build and on stock: rows whose text was
           renamed differ, every other row is pixel-identical, and the firmware's own table
           pointer reads back the new text from RAM
  region   TX and RX at a set of probe frequencies, against stock firmware on a board fitted
           as that market version (-M region=): the same answer at every probe, and the
           diode word the firmware stored is that version's. With gc-tx, the reference board
           also has D422 removed (-M diodes=), the hardware mod the recipe stands in for.
           The build runs on a board of a different version, so the override is what shows.
  gc-tx    alone: as region, against the build's own board with D422 removed
  loader   MENU page 2: APPS labelled (when apps_tile), the other tiles blank, a tap opens the
           picker; the SD CARD registry holds 9 rows (when sd_row) or stock's 8
--sd-update also installs the build with the radio's own SD-card updater
(machines/ic7300/tools/sd_update.py 142 OUT.dat, about ten minutes) and needs it to pass.

Screens are Icom's pixels: they go to --out (default $RUNNER_OUT) and never into git.
Transmit is the emulated radio only, keyed into the PA model for under a second and
unkeyed after every probe; nothing radiates.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from PIL import Image, ImageChops

REPO = Path(__file__).resolve().parents[2]
TOOLS = REPO / "machines" / "ic7300" / "tools"
sys.path.insert(0, str(TOOLS))
from fp import FrontPanel  # noqa: E402
from fpctl_check import Civ, Qmp  # noqa: E402
from qemu_launch import QEMU, RTC_PINNED, free_tcp_port  # noqa: E402

from .gen_region import REGIONS, diode, region_diodes  # noqa: E402

PY = sys.executable
EEPROM = REPO / "machines" / "ic7300" / "riic2_eeprom.img"
SCAN_RESULT = 0x20390214            # 1.42: the global diode_matrix_scan stores to
CURRENT_SCREEN = 0x203de17f
MENU_PAGE, MENU_DRAWN = 0x203de193, 0x20408db0
REGISTRY_SD_CARD = 0x20199500
CATALOG = 0x2018ed48
TILE_X = ((7, 96), (101, 190), (195, 284), (289, 378), (383, 472))
TILE_Y = ((33, 122), (132, 221))
ROW_Y = (55, 117, 180, 240)
LOGO_BAND = (100, 56, 380, 160)
D422 = diode(422)

# (Hz, what it tells apart). RX: 0.03 and 74.8 MHz are every version's edges. TX: band
# edges where the versions differ (notes/band-plans.md), plus out-of-band points only
# general coverage transmits on.
TX_PROBES = (500_000, 1_805_000, 1_840_000, 3_900_000, 5_300_000, 7_250_000, 10_000_000,
             10_120_000, 14_100_000, 50_050_000, 50_115_000, 53_000_000, 70_100_000,
             70_200_000, 74_500_000)
RX_PROBES = (30_000, 29_000_000, 74_800_000, 74_810_000)


def bcd(hz: int) -> bytes:
    return bytes.fromhex(f"{hz:010d}")[::-1]


def kv(text: str) -> dict:
    return dict(w.split("=", 1) for w in text.split() if "=" in w)


class Radio:
    """One headless IC-7300: flash, EEPROM, optional SD card and board, QMP, fpctl, CI-V."""

    def __init__(self, flash: Path, out: Path, tag: str, region: str | None = None,
                 diodes: int | None = None, sd: Path | None = None,
                 icount: str = "shift=1,sleep=off", layout: dict | None = None,
                 marker_range: tuple[int, int, int] | None = None):
        self.tag, self.out = tag, out
        self.layout = layout or {}
        if self.layout.get('power_on'):
            # sleep=off can warp minutes ahead while the downgraded firmware
            # sits in WFI. Keep the virtual clock paced through the POWER wait.
            icount = icount.replace('sleep=off', 'sleep=on')
        self.work = Path(tempfile.mkdtemp(prefix="fw-", dir=os.environ.get("TMPDIR")))
        self.pipes = []
        use_pipe = os.environ.get('ICOM_QMP_PIPE') == '1'
        if use_pipe:
            from .emu_transport import Endpoint
            serial_pipe, qmp_pipe, fp_pipe = [Endpoint(self.work/n) for n in ('c','q','f')]
            self.pipes = [serial_pipe,qmp_pipe,fp_pipe]
            transport = ['-serial',f'pipe:{serial_pipe.path}', '-qmp',f'pipe:{qmp_pipe.path}',
                         '-chardev',f'pipe,id=fpctl,path={fp_pipe.path}']
        else:
            self.civ_port = free_tcp_port()
            transport = ['-serial',f'tcp:127.0.0.1:{self.civ_port},server=on,wait=off',
                         '-qmp',f'unix:{self.work / "q"},server,nowait',
                         '-chardev',f'socket,id=fpctl,path={self.work / "f"},server=on,wait=off']
        cmd = [str(QEMU), "-M", "icom-ic7300", "-display", "none", "-kernel", str(flash),
               "-monitor", "none", "-M", f"eeprom-image={EEPROM}", "-icount", icount,
               *RTC_PINNED, *transport]
        self.markers = {}
        if marker_range:
            from ram_marker_sweep import marker_words
            start, end, control = marker_range
            for name, lo, hi in (('free-ram', start, end), ('control', control, control+4096)):
                pattern = marker_words(lo, hi)
                path = self.work / f'{name}.bin'
                path.write_bytes(pattern)
                self.markers[name] = (lo, pattern)
                cmd += ['-device', f'loader,file={path},addr={lo:#x},force-raw=on']
        if region:
            cmd += ["-M", f"region={region}"]
        if diodes is not None:
            cmd += ["-M", f"diodes={diodes:#x}"]
        if sd:
            card = self.work / "sd.img"
            shutil.copy(sd, card)
            cmd += ["-drive", f"if=sd,format=raw,file={card}"]
        self.log = open(out / f"qemu-{tag}.log", "w")
        self.proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=self.log,
                                     stderr=self.log, env=dict(os.environ, RZA1H_AF_TONE="none"))
        if use_pipe:
            from .emu_transport import Qmp as PipeQmp
            self.qmp = PipeQmp(qmp_pipe)
            self.fp = FrontPanel.__new__(FrontPanel)
            self.fp.sock, self.fp._buf = fp_pipe, b''
        else:
            self.qmp = Qmp(self.work / "q")
            self.fp = FrontPanel(str(self.work / "f"))
        self.civ: Civ | None = None
        self.boot_start = 0
        if self.layout.get('power_on'):
            # Old stock converts the 1.42-format EEPROM and clears its power
            # bit. Use the real POWER path, as fw_smoke.py does on downgrade.
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline:
                regs = self.qmp.cmd('human-monitor-command', **{'command-line': 'info registers'})['return']
                pc = re.search(r'R15=([0-9a-fA-F]+)', regs)
                if pc and self.word(int(pc[1],16)-4) == 0xe320f003:
                    break
                time.sleep(0.05)
            else:
                self.stop()
                raise RuntimeError('stock did not reach the POWER wait')
            self.boot_start = self.vms()
            self.qmp.cmd('qom-set', path='/machine', property='pwrk-hold-ms', value=1000)

    def vms(self) -> int:
        return int(self.qmp.cmd("qom-get", path="/machine", property="vclock-ms")["return"])

    def wait_vms(self, ms: int, limit: float = 600) -> None:
        end, deadline = self.vms() + ms, time.time() + limit
        while self.vms() < end and time.time() < deadline:
            time.sleep(0.05)
        if self.vms() < end:
            raise TimeoutError('guest clock stopped advancing')

    def up(self) -> None:
        """Wait out the boot (28 s of the radio's time, as band_check.py) and open CI-V."""
        self.wait_until(self.boot_start + 28000)
        if self.pipes:
            self.civ = Civ.__new__(Civ)
            self.civ.s = self.pipes[0]
        else:
            self.civ = Civ(self.civ_port)

    def wait_until(self, ms: int) -> None:
        deadline = time.time() + 600
        while self.vms() < ms and time.time() < deadline:
            time.sleep(0.1)
        if self.vms() < ms:
            raise TimeoutError('boot did not reach its guest-time deadline')

    def marker_state(self) -> dict[str, bool]:
        result = {}
        for name, (addr, pattern) in self.markers.items():
            path = self.work / f'{name}-read.bin'
            self.qmp.cmd('pmemsave', val=addr, size=len(pattern), filename=str(path))
            result[name] = path.read_bytes() == pattern
        return result

    def screen(self) -> Image.Image:
        ppm = self.work / "s.ppm"
        self.qmp.cmd("screendump", filename=str(ppm))
        return Image.open(ppm).convert("RGB")

    def shot(self, name: str) -> Image.Image:
        img = self.screen()
        img.save(self.out / f"{self.tag}-{name}.png")
        return img

    def read(self, addr: int, n: int) -> bytes:
        r = self.qmp.cmd("human-monitor-command", **{"command-line": f"xp /{n}xb {addr:#x}"})
        return bytes(int(b, 16) for b in re.findall(r"0x([0-9a-f]{2})\b", r["return"]))

    def word(self, addr: int) -> int:
        return struct.unpack("<I", self.read(addr, 4))[0]

    def cstr(self, addr: int, n: int = 40) -> bytes:
        return self.read(addr, n).split(b"\0")[0]

    def touch(self, x: int, y: int, settle_ms: int = 1500) -> None:
        self.fp.touch(x, y, 0.15)
        self.wait_vms(settle_ms)

    def press(self, key: str, settle_ms: int = 1500) -> None:
        self.fp.press(key)
        self.wait_vms(settle_ms)

    def stop(self) -> None:
        try:
            if self.civ:
                self.civ.ask(b"\x1c\x00\x00")
        except (OSError, RuntimeError):
            pass
        self.proc.kill()
        self.proc.wait()
        for endpoint in self.pipes: endpoint.close()
        self.log.close()
        shutil.rmtree(self.work, ignore_errors=True)


class Report:
    def __init__(self, name: str):
        self.name, self.lines, self.fails = name, [], 0

    def check(self, what: str, ok: bool, detail="") -> bool:
        self.lines.append(f"{'PASS' if ok else 'FAIL'}  [{self.name}] {what}"
                          f"{': ' + str(detail) if detail != '' else ''}")
        self.fails += not ok
        return ok


# --- logo ------------------------------------------------------------------------------------

def white(img: Image.Image) -> list[int]:
    r, g, b = img.split()
    return list(ImageChops.darker(ImageChops.darker(r, g), b).getdata())


def capture_splash(radio: Radio, until_ms: int = 20000,
                   target: tuple | None = None) -> Image.Image:
    """Find the fully faded mask, then prefer the completed subtitle/version.

    Brightness alone can select the main frequency display over the smaller
    stock wordmark. Compare with the actual uploaded mask for each radio.
    """
    best, score = None, (float('-inf'), -1)
    while radio.vms() < radio.boot_start + until_ms:
        img = radio.screen()
        if target:
            x,y,w,h,mask = target
            error = sum(abs(a-b) for a,b in zip(white(img.crop((x,y,x+w,y+h))),mask))
            primary = -error
        else:
            primary = sum(white(img.crop(LOGO_BAND)))
        s = (primary, sum(white(img.crop((0,165,480,272)))))
        if s > score:
            best, score = img, s
        time.sleep(0.1)
    if best is None:
        raise RuntimeError('no frame before splash capture deadline')
    return best


def check_logo(rep: Report, frame: Image.Image, stock_frame: Image.Image | None,
               params: dict, mask: bytes, stock_target: tuple | None = None) -> None:
    x, y, w, h = params["x"], params["y"], params["width"], params["height"]
    got = white(frame.crop((x, y, x + w, y + h)))
    gain = 255
    if stock_frame is not None and stock_target is not None:
        sx,sy,sw,sh,stock_mask = stock_target
        reference = white(stock_frame.crop((sx,sy,sx+sw,sy+sh)))
        gain = max(reference)
        expected = [(v*gain+127)//255 for v in stock_mask]
        ref_error = sum(abs(a-b) for a,b in zip(reference,expected))/len(expected)
        rep.check('stock reference shows its own mask at the measured splash intensity',
                  gain >= 128 and ref_error < 12, f'intensity {gain}/255, mean error {ref_error:.1f}/255')
    expected = [(v*gain+127)//255 for v in mask]
    err = sum(abs(a - b) for a, b in zip(got, expected)) / len(mask)
    rep.check("the held splash shows the recipe's mask in its box", err < 12,
              f"mean error {err:.1f}/255 over {w}x{h} at ({x},{y})")
    if (x, y, w, h) != (163, 99, 154, 44):
        old = white(frame.crop((163, 99, 317, 143)))
        new_box = [(i % 154 + 163, i // 154 + 99) for i in range(154 * 44)]
        stray = sum(v for v, (px, py) in zip(old, new_box)
                    if not (x <= px < x + w and y <= py < y + h) and v > 64)
        rep.check("nothing is left where ICOM was", stray == 0, f"{stray} bright pixels")
    if stock_frame is not None:
        rep.check("and it is not the stock splash",
                  ImageChops.difference(frame.crop(LOGO_BAND),
                                        stock_frame.crop(LOGO_BAND)).getbbox() is not None)
        # The subtitle/MY CALL/version area is outside the edited logo band.
        box = (0, 165, 480, 272)
        rep.check('splash below the logo is unchanged',
                  ImageChops.difference(frame.crop(box), stock_frame.crop(box)).getbbox() is None)


# --- labels ----------------------------------------------------------------------------------

def sd_card_pages(radio: Radio, extra: dict | None = None) -> list[Image.Image]:
    """MENU > SET > (page 2) SD Card: both pages of its list (rehearse_logo_update.py's path)."""
    radio.press("MENU", 2000)
    radio.touch(430, 180, 2000)         # MENU page 1: SET
    if extra is not None:
        radio.touch(200, 117, 2000)     # SET > Function, first page (Beep Level)
        extra['function'] = radio.shot('function')
        radio.press('EXIT', 1500)
    radio.touch(450, 160, 1500)         # SET: page down to 2/2
    if extra is not None:
        extra['set-page2'] = radio.shot('set-page2')
    radio.touch(200, 117, 2000)         # SET 2/2: SD Card
    pages = [radio.shot("sdcard-1")]
    radio.touch(450, 160, 2000)         # SD CARD: page down
    pages.append(radio.shot("sdcard-2"))
    return pages


SD_CATALOG = {"Save Setting": 8, "Load Setting": 9, "Firmware Update": 18,
              "Screen Capture View": 20, "Format": 22, "Unmount": 23}
SD_ROWS = (("Load Setting", "Save Setting", "Save Form", "SD Card Info"),
           ("Screen Capture View", "Firmware Update", "Format", "Unmount"))


def row_band(img: Image.Image, k: int) -> Image.Image:
    """A row's text, left of the scrollbar: with the loader's ninth row SD CARD has three
    pages and a shorter scrollbar thumb, which is not a label change (a build host 1123-182922)."""
    return img.crop((0, ROW_Y[k] - 26, 405, ROW_Y[k] + 26))


def check_labels(rep: Report, pages: list[Image.Image], stock: list[Image.Image],
                 renamed: set[str], rows: list[str] | None = None) -> None:
    page_rows = [rows[i:i+4] for i in range(0,len(rows),4)] if rows is not None else SD_ROWS
    for p, rows in enumerate(page_rows):
        for k, text in enumerate(rows):
            differs = ImageChops.difference(row_band(pages[p], k),
                                            row_band(stock[p], k)).getbbox() is not None
            want = text in renamed
            rep.check(f"SD Card page {p + 1} row \"{text}\" "
                      f"{'shows its new label' if want else 'is unchanged'}", differs == want)


# --- frequency coverage ----------------------------------------------------------------------

def probe(radio: Radio) -> dict:
    """{'diodes', 'rx': {hz: accepted}, 'tx': {hz: keyed}} as an operator would find them."""
    civ = radio.civ
    out = {"diodes": radio.word(int(radio.layout.get("scan_result", hex(SCAN_RESULT)),16)), "rx": {}, "tx": {}}
    civ.ask(b"\x06\x04")                                       # RTTY: a carrier
    for hz in RX_PROBES:
        out["rx"][hz] = civ.ask(b"\x05" + bcd(hz)) == b"\xfb"
        radio.wait_vms(200)
    for hz in TX_PROBES:
        if civ.ask(b"\x05" + bcd(hz)) != b"\xfb":
            out["tx"][hz] = None
            continue
        radio.wait_vms(400)
        civ.ask(b"\x1c\x00\x01")
        try:
            radio.wait_vms(600)
            pa = kv(radio.qmp.cmd("qom-get", path="/machine/dsp", property="tx-meters")["return"])
        finally:
            civ.ask(b"\x1c\x00\x00")
            radio.wait_vms(400)
        out["tx"][hz] = pa.get("tx") == "1"
    return out


def tx_summary(p: dict) -> str:
    return " ".join(f"{hz / 1e6:g}{'+' if on else '-' if on is not None else '?'}"
                    for hz, on in p["tx"].items())


def check_coverage(rep: Report, build: dict, ref: dict, want_diodes: int) -> None:
    rep.check("the firmware stored the chosen diodes", build["diodes"] == want_diodes,
              f"{build['diodes']:#08x}, want {want_diodes:#08x}")
    rep.check("receive matches the reference board at every probe", build["rx"] == ref["rx"],
              f"build {build['rx']}, reference {ref['rx']}")
    rep.check("transmit matches the reference board at every probe", build["tx"] == ref["tx"],
              f"build {tx_summary(build)} | reference {tx_summary(ref)}")


# --- loader ----------------------------------------------------------------------------------

def tile_ink(img: Image.Image, tile: int) -> int:
    (x0, x1), (y0, y1) = TILE_X[tile % 5], TILE_Y[tile // 5]
    box = img.crop((x0 + 8, y0 + 12, x1 - 8, y1 - 12))
    return sum(1 for v in white(box) if v > 200)


def check_loader(rep: Report, radio: Radio, params: dict) -> None:
    count = radio.word(REGISTRY_SD_CARD)
    rep.check(f"SD CARD lists {9 if params['sd_row'] else 8} rows",
              count == (9 if params["sd_row"] else 8), f"registry count {count}")
    radio.press("MENU", 2000)
    if radio.read(MENU_PAGE, 1)[0] != 1:
        radio.touch(275, 242, 2000)
    t0 = time.time()
    while radio.read(MENU_DRAWN + 1, 1)[0] != 2 and time.time() - t0 < 20:
        time.sleep(0.25)
    radio.wait_vms(500)
    img = radio.shot("menu-page2")
    ink = [tile_ink(img, t) for t in range(8)]
    if params["apps_tile"]:
        rep.check("MENU page 2: APPS labelled, the other empty tiles blank",
                  ink[0] > 40 and not any(ink[1:]), f"label pixels {ink}")
        radio.touch(51, 77, 3000)
        radio.shot("apps-picker")
        rep.check("APPS opens the app picker", radio.read(CURRENT_SCREEN, 1)[0] == 0x63)
        radio.press("EXIT", 2000)
    else:
        rep.check("MENU page 2: no APPS tile", not any(ink), f"label pixels {ink}")


# --- running a build -------------------------------------------------------------------------

def build_flash(dat: Path, dest: Path) -> Path:
    subprocess.run([PY, str(TOOLS / "build_flash.py"), str(dat), str(dest)], check=True,
                   stdout=subprocess.DEVNULL)
    return dest


def ensure_eeprom() -> None:
    if not EEPROM.exists():
        subprocess.run([PY, str(TOOLS / "build_riic_eeprom_image.py")], check=True,
                       stdout=subprocess.DEVNULL)


def blank_card(dest: Path) -> Path:
    os.environ["PATH"] += os.pathsep + "/usr/sbin:/sbin"
    subprocess.run([PY, str(TOOLS / "build_sdcard.py"), "-o", str(dest), "--size-mb", "128"],
                   check=True, stdout=subprocess.DEVNULL)
    return dest


def recipe_params(manifest: dict) -> dict[str, dict]:
    """{generator name: its parameters} for the manifest's recipes (region, gc-tx, logo,
    labels, loader); a recipe from elsewhere, with no generator, has no emulator check."""
    return {r["generator"]["name"]: {"id": r["id"], **r["generator"]["params"]}
            for r in manifest["recipes"] if r.get("generator")}


def board_for(region: str | None, board: str) -> str:
    """A board of another version than the recipe's, so only the override can explain it."""
    if region and region == board:
        return "usa" if board != "usa" else "eur"
    return board


def private_menu_rows(body: bytes, profile) -> dict:
    """Read row names from private stock at check time; tables store offsets/counts."""
    ui = profile.facts.get('ui', {})
    if not ui:
        return {}
    feature = profile.features['labels']
    base = int(feature['body_base'],16)
    tables = {d['name']:d for d in feature['tables']}
    def word(addr):
        return struct.unpack_from('<I',body,addr-base)[0]
    def text(pointer):
        off = pointer-base
        end = body.index(b'\0',off)
        return body[off:end]
    def rows(addr, count):
        result = []
        for i in range(count):
            value = word(addr+4*i)
            name = {1:'screen-label',2:'setting',3:'catalog'}[value&0xffff]
            desc = tables[name]
            index = (value>>16)-desc['index_base']
            assert 0 <= index < desc['count']
            raw = text(word(int(desc['base'],16)+index*desc['record']+desc['field']))
            if desc['icon'] and raw and raw[0]<feature['icon_below']:
                raw = raw[1:]
            result.append(raw.decode('ascii'))
        return result
    return {'sd_rows':rows(int(ui['sd_list'],16),ui['sd_row_count']),
            'function_rows':rows(int(ui['function_list'],16),4)}


def run_checks(name: str, flash: Path, stock_flash: Path, manifest: dict, out: Path,
               board: str = "eur", logo_mask: bytes | None = None,
               card: Path | None = None, stock_body: bytes | None = None) -> Report:
    """Every check the manifest's recipes call for, on this build. Boots it and the stock
    references it needs at once."""
    rep = Report(name)
    rec = recipe_params(manifest)
    region = rec.get("region", {}).get("region")
    if 'gc-tx' in rec:
        from .errors import RecipeError
        raise RecipeError('restricted general-coverage builds are only allowed in byte tests', 'E_RESTRICTED')
    gc = False
    b = board_for(region, board)
    jobs = {"build": dict(flash=flash, region=b, sd=card)}
    if "labels" in rec or "logo" in rec:
        jobs["stock"] = dict(flash=stock_flash, region=b, sd=card)
    if region or gc:
        diodes = region_diodes(region) if region else region_diodes(b)
        if gc:
            diodes &= ~D422
        jobs["ref"] = dict(flash=stock_flash, diodes=diodes)
    from .tables import table_for
    # Manifest stock also carries size; identity fields are selected explicitly.
    identity = {k:manifest['stock'][k] for k in ('model','version','container_md5')}
    layout = dict(table_for(identity).facts.get('emulator', {}))
    if 'labels' in rec and stock_body is not None:
        layout.update(private_menu_rows(stock_body,table_for(identity)))
    logo_targets = {}
    logo_header = None
    if 'logo' in rec:
        feature = table_for(identity).features['logo']
        header = feature['headers'][1]
        logo_header = int(header['addr'],16)
        sw,sh = header['width'],header['height']
        start = int(header['pointer'],16)+feature['pointer_bias']-int(feature['pointer_base'],16)
        raw = stock_flash.read_bytes()
        stride = (sw+3)&~3
        stock_mask = b''.join(raw[start+y*stride:start+y*stride+sw] for y in range(sh))
        logo_targets['stock'] = (163,99,sw,sh,stock_mask)
        p = rec['logo']
        logo_targets['build'] = (p['x'],p['y'],p['width'],p['height'],logo_mask)
    label_fields = []
    if 'labels' in rec and stock_body is not None:
        from .gen_labels import fields
        renames = dict(rec['labels']['renames'])
        for table, index, field, pointer, icon, text in fields(stock_body, table_for(identity).features['labels']):
            if text.decode('ascii',errors='replace') in renames:
                new = renames[text.decode('ascii')].encode('ascii')
                label_fields.append((table, index, field, icon+new))
    for job in jobs.values(): job['layout'] = layout
    if 'stock' in jobs and 'labels' in rec:
        profile = table_for(identity)
        ram_region = profile.regions['fwmod-ram']
        jobs['stock']['marker_range'] = (ram_region.start, ram_region.end,
                                        int(profile.facts['stack_top'],16)-4096)
    results: dict[str, dict] = {}

    def run(tag: str) -> None:
        r = Radio(out=out, tag=f"{name}-{tag}", **jobs[tag])
        res: dict = {}
        try:
            if tag in ("build", "stock") and "logo" in rec:
                res["splash"] = capture_splash(r, target=logo_targets[tag])
                res["splash"].save(out / f"{r.tag}-splash.png")
                if tag == 'build':
                    width,height,pointer = r.word(logo_header+4),r.word(logo_header+8),r.word(logo_header+16)
                    res['logo-size'] = (width,height)
                    if (width,height) == (rec['logo']['width'],rec['logo']['height']):
                        stride = (width+3)&~3
                        raw = r.read(pointer+4,stride*height)
                        res['uploaded-mask'] = b''.join(raw[y*stride:y*stride+width] for y in range(height)) == logo_mask
            r.up()
            res['main'] = r.shot("main")
            res["alive"] = len(r.civ.ask(b"\x03")) >= 6
            if r.markers:
                res['markers-boot'] = r.marker_state()
            if tag in ("build", "stock") and "labels" in rec:
                res['extra'] = {}
                res["pages"] = sd_card_pages(r, res['extra'] if label_fields else None)
                if r.markers:
                    res['markers-menus'] = r.marker_state()
                r.press("EXIT", 1500)
                r.press("EXIT", 1500)
            if tag == "build" and "labels" in rec:
                res["catalog"] = {i: r.cstr(r.word(int(r.layout.get("catalog", hex(CATALOG)),16) + 20 * i + 12))
                                  for i in SD_CATALOG.values()}
                res['label-fields'] = [(table, index, r.cstr(r.word(field)), expected)
                                       for table,index,field,expected in label_fields]
            if tag in ("build", "ref") and (region or gc):
                res["probe"] = probe(r)
            if tag == "build" and "loader" in rec:
                sub = Report(name)
                check_loader(sub, r, rec["loader"])
                res["loader"] = sub
        except Exception as e:  # noqa: BLE001 -- reported as a failed check, with its type
            res["error"] = f"{type(e).__name__}: {e}"
        finally:
            r.stop()
        results[tag] = res

    with ThreadPoolExecutor(len(jobs)) as pool:
        list(pool.map(run, jobs))
    for tag, res in results.items():
        rep.check(f"{tag} boots and answers CI-V", res.get("alive", False) and "error" not in res,
                  res.get("error", ""))
    bld, stk, ref = results.get("build", {}), results.get("stock", {}), results.get("ref", {})
    if 'main' in bld and 'main' in stk and not (region or gc):
        box = (0, 30, 480, 128)  # frequency, mode and meter; excludes the running clock/scope
        rep.check('main receive display matches stock after boot',
                  ImageChops.difference(bld['main'].crop(box), stk['main'].crop(box)).getbbox() is None)
    for checkpoint in ('markers-boot','markers-menus'):
        if checkpoint in stk:
            rep.check(f'fwmod-ram marker untouched at {checkpoint}', stk[checkpoint]['free-ram'])
            rep.check(f'startup/stack positive control changed at {checkpoint}', not stk[checkpoint]['control'])
    if "logo" in rec and "splash" in bld:
        rep.check('live wordmark header has the requested dimensions',
                  bld.get('logo-size') == (rec['logo']['width'],rec['logo']['height']))
        rep.check('live XIP pointer supplies the requested mask', bld.get('uploaded-mask',False))
        check_logo(rep, bld["splash"], stk.get("splash"), rec["logo"], logo_mask,
                   logo_targets['stock'])
    if "labels" in rec and "pages" in bld and "pages" in stk:
        renamed = {frm for frm, _ in rec["labels"]["renames"]}
        check_labels(rep, bld["pages"], stk["pages"], renamed, layout.get('sd_rows'))
        for table,index,actual,expected in bld.get('label-fields',[]):
            rep.check(f'{table} {index} follows its pointer to renamed text, preserving any icon',
                      actual == expected)
        if label_fields:
            rep.check('SD CARD title changes exactly when renamed',
                      bool(ImageChops.difference(bld['pages'][0].crop((0,0,405,27)),
                                                stk['pages'][0].crop((0,0,405,27))).getbbox()) == ('SD CARD' in renamed))
            for key,rows in (('function', layout.get('function_rows', [])),
                             ('set-page2', ['Time Set','SD Card','Others'])):
                for k,text in enumerate(rows):
                    differs = ImageChops.difference(row_band(bld['extra'][key],k),
                                                    row_band(stk['extra'][key],k)).getbbox() is not None
                    rep.check(f'{key} row {text} changes exactly when renamed', differs == (text in renamed))
        for frm, to in rec["labels"]["renames"]:
            if frm in SD_CATALOG:
                got = bld["catalog"][SD_CATALOG[frm]]
                rep.check(f"catalog item {SD_CATALOG[frm]} reads \"{to}\" in RAM",
                          got == to.encode(), got)
    if (region or gc) and "probe" in bld and "probe" in ref:
        want = (region_diodes(region) if region else None)
        if want is not None:
            check_coverage(rep, bld["probe"], ref["probe"], want)
        else:
            rep.check("the firmware still stores the board's own diodes",
                      bld["probe"]["diodes"] == region_diodes(b))
            rep.check("transmit matches the board with D422 removed",
                      bld["probe"]["tx"] == ref["probe"]["tx"],
                      f"build {tx_summary(bld['probe'])} | reference {tx_summary(ref['probe'])}")
            rep.check("receive matches", bld["probe"]["rx"] == ref["probe"]["rx"])
        (out / f"{name}-coverage.json").write_text(json.dumps(
            {k: {"diodes": f"{v['diodes']:#08x}", "rx": v["rx"], "tx": v["tx"]}
             for k, v in (("build", bld["probe"]), ("reference", ref["probe"]))}, indent=1))
    if "loader" in bld:
        rep.lines += bld["loader"].lines
        rep.fails += bld["loader"].fails
    return rep


def mask_from_manifest_logo(dat: bytes, manifest: dict) -> bytes | None:
    """The wordmark mask the build carries, read back from the .dat by its recipe's placement
    (stride rows trimmed to the width)."""
    from .radios.ic7300.codec import CHECKSUM_REGION_START
    for c in manifest["changes"]:
        if c["recipe"].startswith("logo-") and c["kind"] == "write_into_padding":
            p = recipe_params(manifest)["logo"]
            w, h = p["width"], p["height"]
            stride = (w + 3) & ~3
            off = int(c["start"], 16) + CHECKSUM_REGION_START
            raw = dat[off:off + stride * h]
            return b"".join(raw[y * stride:y * stride + w] for y in range(h))
    return None


def sd_update(dat: Path, out: Path) -> tuple[bool, str]:
    p = subprocess.run([PY, str(TOOLS / "sd_update.py"), "142", str(dat), "--out",
                        str(out / "sd-update")], capture_output=True, text=True)
    (out / "sd-update.log").write_text(p.stdout + p.stderr)
    last = [ln for ln in p.stdout.splitlines() if ln.strip()][-3:]
    return p.returncode == 0, " | ".join(last)


def main(args) -> int:
    from icom_fw.container import parse
    out = Path(args.out or os.environ.get("RUNNER_OUT") or tempfile.mkdtemp(prefix="fwmod-"))
    out.mkdir(parents=True, exist_ok=True)
    manifest = json.loads((args.manifest or args.dat.with_suffix(".json")).read_text())
    ensure_eeprom()
    work = Path(tempfile.mkdtemp(prefix="fwv-", dir=os.environ.get("TMPDIR")))
    flash = build_flash(args.dat, work / "build.bin")
    stock_flash = build_flash(args.stock, work / "stock.bin")
    card = blank_card(work / "sd.img")
    rep = run_checks(args.dat.stem, flash, stock_flash, manifest, out, args.board,
                     mask_from_manifest_logo(args.dat.read_bytes(), manifest), card,
                     parse(args.stock.read_bytes()).body.decompressed)
    if args.sd_update:
        ok, detail = sd_update(args.dat, out)
        rep.check("installs with the radio's own SD-card update (sd_update.py)", ok, detail)
    print("\n".join(rep.lines))
    print(f"{'PASS' if not rep.fails else 'FAIL'}: {args.dat.name}, {rep.fails} failure(s); "
          f"screens in {out}")
    shutil.rmtree(work, ignore_errors=True)
    return 1 if rep.fails else 0
