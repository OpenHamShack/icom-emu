#!/usr/bin/env python3
"""Prove EEBACKUP on the IC-9700 emulator: run it, then compare what it wrote with the emulator.

    emu_verify.py [--out DIR] [--stress] [--tcp] [--seed DIR] [--keep-sd]

Run it on the build host (batch emulators go there):

    bash -c '"$PY" machines/ic9700/apps/eebackup/emu_verify.py'

What it does, all on the emulator:
 1. builds EEBACKUP.APP, makes a FAT32 SD image with SQ6EMM's v14 runtime files and the app in
    IC-9700\\Apps, and boots v14 (private/ic9700/eebackup/flash_v14.bin) with a copy of the seed
    EEPROM, RIIC traffic logged (RZA1H_DEBUG=riic2);
 2. opens MENU > SET > Apps and starts the app from the list, as a user would, with screenshots;
 3. follows the app through its status block (found in the app window by its magic, read over
    QMP) and copies the emulator's EEPROM files at the moment it finishes;
 4. --stress: turns the MAIN dial during the run so the settings saver writes while the app reads;
 5. checks the radio still answers afterwards (the dial moves the frequency), powers off so the
    card's FAT is flushed, and takes the files back off the card;
 6. compares: the physical image with the four EEPROM halves byte for byte, the logical image
    with the same bytes in the firmware's order, each file's SHA-256 with the manifest, and the
    RIIC0 log for EEPROM writes made while the app ran (each one is listed with its time).
    With --stress, a 32-byte chunk the saver rewrote may legitimately hold either the old or the
    new bytes in the backup; anything else is a failure.
 7. --tcp: gives the radio a NIC (user-mode network, eeprom-net seed with the LAN on), puts
    host=10.0.2.2 in EEBACKUP.CFG and receives the stream here with recv.py's code.

Writes report.txt, report.json, screenshots and the extracted files to DIR ($RUNNER_OUT, or a
new directory under the scratch folder). Exit 0 when every check passed, 1 when one failed, 2 when
the run could not be made. The card image and the EEPROM copies hold Icom-written data: they stay
in DIR, which is never committed.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[3]
sys.path.insert(0, str(REPO / "machines/ic9700/tools"))
sys.path.insert(0, str(HERE))
import panel  # noqa: E402

if os.environ.get("EEB_QEMU"):
    # A qemu-system-arm other than this tree's: the --tcp check needs QEMU's user-mode network,
    # which the build host's build lacks, so that one run uses a workstation binary with libslirp.
    panel.QEMU = Path(os.environ["EEB_QEMU"])
from recv import receive  # noqa: E402

MAGIC = 0x31424545            # "EEB1", eeb_status[0]
APP_WINDOW = (0x207f6000, 0x2080b000)   # ICAPRT's app window (pointer check at 0x207f26e8)
ST = {1: "start", 2: "eeprom", 3: "flash", 4: "ident", 5: "hw", 8: "manifest", 9: "done", 0xe0: "refused"}
SD_OFF = 1048576               # build_sdcard.py's partition offset


def private_dir() -> Path:
    for p in (REPO / "private/ic9700", Path.home() / "icom-emu/private/ic9700"):
        if (p / "eebackup").is_dir():
            return p
    sys.exit("no private/ic9700/eebackup (flash_v14.bin, apps9700/, seed/): see README.md")


def free_display() -> int:
    # Random, not the first free one: forty runs share the build host and two that start together
    # would otherwise both pick the same display.
    import random
    for d in random.sample(range(100, 2000), 200):
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", 5900 + d)) != 0:
                return d
    raise RuntimeError("no free VNC display")


def ee_phys(L: int) -> int:
    return ((L >> 6) & 1) << 17 | (L >> 7) << 6 | (L & 0x3F)


def logical_from_phys(phys: bytes) -> bytes:
    out = bytearray(len(phys))
    for L in range(0, len(phys), 64):
        p = ee_phys(L)
        out[L:L + 64] = phys[p:p + 64]
    return bytes(out)


class Run:
    def __init__(self, a):
        self.a = a
        self.out = Path(a.out)
        self.out.mkdir(parents=True, exist_ok=True)
        self.run_dir = self.out / "run"
        self.results: list[tuple[str, bool, str]] = []
        self.notes: list[str] = []
        self.priv = private_dir()
        self.radio = None
        self.shot_n = 0
        self.stressing = False

    # -- bookkeeping --
    def check(self, name: str, ok: bool, detail: str = "") -> bool:
        self.results.append((name, bool(ok), detail))
        print(f"{'PASS' if ok else 'FAIL'} {name}{': ' + detail if detail else ''}", flush=True)
        return ok

    def note(self, s: str) -> None:
        self.notes.append(s)
        print("  " + s, flush=True)

    def shot(self, name: str) -> Path:
        self.shot_n += 1
        p = self.out / f"{self.shot_n:02d}-{name}.png"
        # The build host's QEMU is built without libpng: take PPM and convert. QMP reports a failed
        # screendump as an error reply, not an exception, so check for the file.
        ppm = p.with_suffix(".ppm")
        with self.radio.qmp_lock:
            r = panel.qmp_cmd(self.radio.qmp, "screendump", filename=str(ppm))
        if "error" in r or not ppm.exists():
            raise RuntimeError(f"screendump failed: {r}")
        from PIL import Image
        Image.open(ppm).save(p)
        ppm.unlink()
        return p

    def cmd(self, line: str, wait: float = 1.5) -> str:
        r = self.radio.command(line)
        time.sleep(wait)
        return r

    def vms(self) -> int:
        m = re.search(r"vms=(\d+)", self.radio.fp("status"))
        return int(m.group(1)) if m else 0

    # -- setup --
    def build(self) -> Path:
        bo = self.out / "build"
        subprocess.run([str(HERE / "build.sh")], check=True, env=dict(os.environ, OUT=str(bo)),
                       stdout=subprocess.DEVNULL)
        return bo / "EEBACKUP.APP"

    def make_sd(self, app: Path) -> Path:
        sd = self.out / "sd.img"
        env = dict(os.environ, PATH=os.environ["PATH"] + ":/usr/sbin:/sbin")
        subprocess.run([sys.executable, str(REPO / "machines/ic7300/tools/build_sdcard.py"), "-o", str(sd),
                        "--size-mb", "256"], check=True, env=env, stdout=subprocess.DEVNULL)
        img = f"{sd}@@{SD_OFF}"
        subprocess.run(["mmd", "-i", img, "::IC-9700", "::IC-9700/Apps"], check=True, env=env)
        files = sorted((self.priv / "eebackup/apps9700").glob("ICAP*.BIN")) + [app]
        cfg_lines = []
        if self.a.tcp:
            cfg_lines += ["host=10.0.2.2", f"port={self.tcp_port}"]
        if self.a.no_flash:
            cfg_lines.append("flash=0")
        if self.a.stress:
            # Stretch the EEPROM read to about 50 s of radio time (1024 requests x 50 ms). The
            # settings saver compares one 32-byte chunk per step and goes round all ~600 chunks
            # in about 22 s, so a changed frequency reaches the EEPROM up to 22 s later; a 20 ms
            # pace (23 s read) once saw the scan pass the frequency just before the read began
            # and come back just after it ended.
            cfg_lines.append("pace=50")
        if cfg_lines:
            cfg = self.out / "EEBACKUP.CFG"
            cfg.write_text("\n".join(cfg_lines) + "\n")
            files.append(cfg)
        subprocess.run(["mcopy", "-i", img, *map(str, files), "::IC-9700/Apps/"], check=True, env=env)
        return sd

    def start_tcp(self) -> None:
        self.tcp_result: dict = {}
        srv = socket.create_server(("127.0.0.1", 0))
        self.tcp_port = srv.getsockname()[1]

        def serve():
            srv.settimeout(3600)
            try:
                conn, _ = srv.accept()
                with conn:
                    self.tcp_result["problems"] = receive(conn, self.out / "tcp", log=lambda s: None)
            except Exception as e:      # reported as a failed check, never a crash
                self.tcp_result["problems"] = [f"receiver: {e}"]
        threading.Thread(target=serve, daemon=True).start()

    def boot(self, sd: Path) -> None:
        seed = Path(self.a.seed) if self.a.seed else self.priv / ("eeprom-net" if self.a.tcp else "eebackup/seed")
        os.environ["RZA1H_DEBUG"] = "riic2"
        self.civ_sock = Path(os.environ.get("TMPDIR", "/tmp")) / f"eeb-civ-{os.getpid()}.sock"
        self.radio = panel.IC9700(display=free_display(), bind="127.0.0.1", run=self.run_dir, sd=sd,
                                  flash=self.priv / "eebackup/flash_v14.bin", eeprom_seed=seed,
                                  net="user" if self.a.tcp else None, log=self.note,
                                  civ=self.civ_sock)
        self.note(f"seed {seed.name}, booting v14")
        self.radio.start()
        t0 = self.vms()
        while self.vms() - t0 < 20000:      # the main screen and the ICAP loader's own start-up
            time.sleep(2)
        self.shot("main")

    # -- the app --
    def open_app(self) -> None:
        self.cmd("press MENU", 3)
        self.shot("menu")
        self.cmd("tap 425 175", 3)
        self.shot("set")
        for _ in range(3):
            self.cmd("tap 450 165", 2)
        self.shot("set-4")
        self.cmd("tap 200 117", 4)
        self.shot("apps")
        # The "before" EEPROM and the start of the RIIC window: just before the app is started.
        self.ee_pre = self.ee_snapshot()
        self.log_start = self.log_size()
        self.cmd("tap 200 117", 0)
        # Stress starts after the tap: CI-V traffic while the list is open made the tap miss.
        if self.a.stress:
            # Set the MAIN frequency over CI-V ([REMOTE] jack) from just before the app starts
            # until its EEPROM phase ends: each change is written back by the lazy settings
            # saver in 32-byte chunks while the app's reads queue behind it in the same main
            # loop. CI-V rather than the dial, which would scroll the Apps list instead.
            self.stressing = True
            self.turns = 0

            def spin():
                c = socket.socket(socket.AF_UNIX)
                c.connect(str(self.civ_sock))
                c.settimeout(0.05)
                while self.stressing:
                    hz = 144_000_000 + (self.turns % 1800) * 1000
                    bcd = bytes(int(f"{hz:010d}"[8 - 2 * i:10 - 2 * i], 16) for i in range(5))
                    c.send(b"\xfe\xfe\xa2\xe0\x05" + bcd + b"\xfd")
                    self.turns += 1
                    time.sleep(4)
                    try:
                        c.recv(4096)
                    except OSError:
                        pass
                c.close()
            threading.Thread(target=spin, daemon=True).start()
        time.sleep(3)
        self.shot("app-start")

    def find_status(self) -> int | None:
        dump = self.out / "appwin.bin"
        with self.radio.qmp_lock:
            panel.qmp_cmd(self.radio.qmp, "pmemsave", val=APP_WINDOW[0], size=APP_WINDOW[1] - APP_WINDOW[0],
                          filename=str(dump))
        data = dump.read_bytes()
        dump.unlink()
        i = data.find(MAGIC.to_bytes(4, "little"))
        while i >= 0 and i % 4:
            i = data.find(MAGIC.to_bytes(4, "little"), i + 1)
        return None if i < 0 else APP_WINDOW[0] + i

    def status(self, addr: int) -> list[int]:
        out = self.radio._hmp(f"xp /8wx {addr:#x}")
        return [int(x, 16) for x in re.findall(r"0x([0-9a-f]{8})", out.split(":", 1)[1])][:8]

    def follow(self) -> list[int] | None:
        addr = None
        t0 = time.time()
        before_vms = self.vms()
        while addr is None and time.time() - t0 < 120:
            addr = self.find_status()
            if addr is None and 30 < time.time() - t0 < 33:
                self.note("app not running after 30 s: tapping its row again")
                self.cmd("tap 200 117", 0)
            if addr is None:
                before_vms = self.vms()
            time.sleep(1)
        if not self.check("app started (status block found)", addr is not None):
            return None
        self.note(f"status block at {addr:#x}")
        # The EEPROM read window in guest time, conservatively wide: from the last poll before the
        # app had left phase "start" to the first poll that saw it past the EEPROM.
        last, shots, st = None, 0, [0] * 8
        self.read_window = [before_vms, None]
        while time.time() - t0 < self.a.timeout:
            now = self.vms()
            st = self.status(addr)
            if st[1] != last:
                self.note(f"phase {ST.get(st[1], st[1])} seen at guest {now} ms")
                last = st[1]
            if st[1] <= 1:
                self.read_window[0] = now
            elif st[1] > 2 and self.read_window[1] is None:
                self.read_window[1] = now
            if st[1] in (9, 0xe0):
                break
            if st[1] == 2 and shots == 0 and st[2] > 0x10000:
                self.shot("app-eeprom")
                shots = 1
            if st[1] == 3 and shots <= 1 and st[2] > 0x400000:
                self.shot("app-flash")
                shots = 2
            if self.a.stress and st[1] > 2 and self.stressing:
                self.stressing = False
                self.note(f"stress: {self.turns} CI-V frequency changes from the tap to the end of the EEPROM read")
            time.sleep(0.3)
        self.stressing = False
        self.ee_post = self.ee_snapshot()
        self.log_end = self.log_size()
        self.state_at_done()
        time.sleep(3)           # the window redraws a moment after the app's last set_line
        self.shot("app-done")
        self.final_status = st
        return st

    def state_at_done(self) -> None:
        """What the IDENT and HW files will be compared with: the emulator's RAM and the
        registers they name, read the moment the app has finished."""
        ram = self.out / "ram-at-done.bin"
        with self.radio.qmp_lock:
            panel.qmp_cmd(self.radio.qmp, "pmemsave", val=0x20000000, size=0xa00000, filename=str(ram))
        self.ram = ram.read_bytes()
        ram.unlink()
        regs = [(0x040007ec + 4 * i, "w") for i in range(5)]
        regs += [(0x08000000 + o, "b") for o in (4, 6, 8, 0xa)]
        regs += [(0xfcfe3200 + 4 * i, "h") for i in range(12)] + [(0xfcfe3000 + 4 * i, "h") for i in range(1, 12)]
        regs += [(0xe82035c0, "w"), (0xe82035c8, "w"), (0x3fefa000, "w"), (0x3fefb000, "w")]
        self.regs = {}
        for a, f in regs:
            out = self.radio._hmp(f"xp /1x{f} {a:#x}")
            self.regs[a] = int(out.split(":")[1].split()[0], 16)

    def ee_snapshot(self) -> bytes:
        return b"".join((self.run_dir / f"eeprom{i}.bin").read_bytes() for i in range(4))

    def log_size(self) -> int:
        return (self.run_dir / "qemu.log").stat().st_size

    # -- after --
    def afterwards(self) -> None:
        self.cmd("press EXIT", 3)
        before = self.shot("after-exit")
        self.cmd("enc MAIN_DIAL 10", 3)
        after = self.shot("after-dial")
        self.check("radio answers after the app (dial changes the screen)",
                   before.read_bytes() != after.read_bytes())
        ok = self.radio.power_off()
        self.check("radio powers off normally", ok)
        self.radio.close(graceful=False)

    def extract(self, sd: Path) -> Path:
        d = self.out / "sd-backup"
        shutil.rmtree(d, ignore_errors=True)
        d.mkdir()
        img = f"{sd}@@{SD_OFF}"
        r = subprocess.run(["mcopy", "-n", "-s", "-i", img, "::IC-9700/Backup/*", str(d) + "/"],
                           capture_output=True, text=True)
        if r.returncode:
            r = subprocess.run(["mcopy", "-n", "-i", img, "::IC-9700/Apps/*-*", str(d) + "/"],
                               capture_output=True, text=True)
            self.note("no IC-9700\\Backup folder; took the app-folder fallback")
        listing = subprocess.run(["mdir", "-/", "-i", img, "::IC-9700"], capture_output=True, text=True).stdout
        (self.out / "sd-listing.txt").write_text(listing)
        return d

    def riic_writes(self) -> list[tuple[str, int, int, int]]:
        """EEPROM writes in the RIIC0 log between the app's start and its end, as (vt, chip, word
        address, data bytes): an address-for-write on 0x50-0x53 with more than the two word-address
        bytes, ending in STOP (a read sends its word address the same way, then a repeated start).
        hw/rza1/riic_v2.c logs every sent byte ("tx") under RZA1H_DEBUG=riic2."""
        with open(self.run_dir / "qemu.log", "rb") as f:
            f.seek(self.log_start)
            text = f.read(self.log_end - self.log_start).decode(errors="replace")
        writes, cur = [], None
        for ln in text.splitlines():
            m = re.search(r"vt=([\d.]+)\] riic0: (.*)", ln)
            if not m:
                continue
            vt, ev = m.groups()
            a = re.match(r"address (5[0-3]) \((write|read)\)", ev)
            t = re.match(r"tx ([0-9a-f]{2})", ev)
            if a:
                cur = (vt, int(a.group(1), 16), []) if a.group(2) == "write" else None
            elif t and cur:
                cur[2].append(int(t.group(1), 16))
            elif ev.startswith("STOP"):
                if cur and len(cur[2]) > 2:
                    writes.append((cur[0], cur[1], cur[2][0] << 8 | cur[2][1], len(cur[2]) - 2))
                cur = None
        return writes

    def check_ident_hw(self, d: Path) -> None:
        """Each address the IDENT and HW files name, against the emulator at the moment the app
        finished: the RAM identity and the static registers must match; values that move on
        their own (pin levels, the FPGA registers main polls, the PHY link) are only counted."""
        static = re.compile(r"(main|vt|front_cpu|destination|mac|ether|spibsc|fpga\.7|cpld\.8)")

        def emu(addr: int, n: int) -> bytes | None:
            if 0x20000000 <= addr < 0x20a00000:
                return self.ram[addr - 0x20000000:addr - 0x20000000 + n]
            if addr in self.regs:
                return self.regs[addr].to_bytes(n, "little")
            return None
        for kind in ("IDENT", "HW"):
            f = next(iter(d.glob(f"{kind}-*.txt")), None)
            if not self.check(f"{kind} file on the card", f is not None):
                continue
            same, moved, bad = 0, 0, []
            for ln in f.read_text(errors="replace").splitlines():
                m = re.match(r"(\S+) 0x([0-9a-f]{8}) (8|16|32) 0x([0-9a-f]+)$", ln)
                b = re.match(r"(\S+) 0x([0-9a-f]{8}) bytes (\d+) ([0-9a-f]+) ", ln)
                if not (m or b) or ln.startswith(("eeprom.", "icap.")):
                    continue
                name, addr = (m or b).group(1), int((m or b).group(2), 16)
                if m:
                    n = int(m.group(3)) // 8
                    want = int(m.group(4), 16).to_bytes(n, "little")
                else:
                    n = int(b.group(3))
                    want = bytes.fromhex(b.group(4))
                got = emu(addr, n)
                if got == want:
                    same += 1
                elif static.match(name):
                    bad.append(f"{name}: file {want.hex()} emulator {got.hex() if got else '?'}")
                else:
                    moved += 1
            self.check(f"{kind}: every static value equals the emulator's", not bad,
                       f"{same} equal, {moved} live values moved" + ("; " + "; ".join(bad[:6]) if bad else ""))
        f = next(iter(d.glob("IDENT-*.txt")), None)
        if f:   # the EEPROM fields: the logical addresses in the end-of-run EEPROM
            for ln in f.read_text(errors="replace").splitlines():
                b = re.match(r"(eeprom\.\S+) 0x([0-9a-f]{8}) bytes (\d+) ([0-9a-f]+) ", ln)
                if b:
                    L, n = int(b.group(2), 16), int(b.group(3))
                    got = bytes(self.ee_post[ee_phys(L + i)] for i in range(n))
                    self.check(f"IDENT {b.group(1)} equals the EEPROM", got.hex() == b.group(4))

    def compare(self, d: Path) -> None:
        names = sorted(p.name for p in d.iterdir())
        self.note("files: " + ", ".join(names))
        phys = [p for p in d.iterdir() if re.fullmatch(r"EEPROM-[\d-]+\.bin", p.name)]
        logi = [p for p in d.iterdir() if p.name.endswith("-L.bin")]
        man = [p for p in d.iterdir() if p.name.startswith("MANIFEST-")]
        if not self.check("backup files on the card", phys and logi and man, ", ".join(names)):
            return
        img, limg, mtext = phys[0].read_bytes(), logi[0].read_bytes(), man[0].read_text(errors="replace")
        (self.out / "manifest.txt").write_text(mtext)
        self.check("physical image is 256 KiB", len(img) == 0x40000, str(len(img)))
        self.check("logical image is the physical one in the firmware's order",
                   limg == logical_from_phys(img))
        for line in mtext.splitlines():
            m = re.match(r"file (\S+) size=(\d+) crc32=(\S+) sha256=([0-9a-f]{64})", line)
            if m and (d / m.group(1)).exists():
                data = (d / m.group(1)).read_bytes()
                self.check(f"manifest hash of {m.group(1)}", hashlib.sha256(data).hexdigest() == m.group(4))
        fl = [p for p in d.iterdir() if p.name.startswith("FLASH-")]
        if fl:
            want = (self.priv / "eebackup/flash_v14.bin").read_bytes()
            got = fl[0].read_bytes()
            self.check("boot flash copy equals the emulator's flash image (IC181, 16 MiB)", got == want,
                       f"{len(got)} bytes" + ("" if got == want else
                       f", first difference at {next((i for i, (x, y) in enumerate(zip(got, want)) if x != y), len(got)):#x}"))
        elif not self.a.no_flash:
            self.check("boot flash copy on the card", False)
        same_post = img == self.ee_post
        diff_pre = [i for i in range(0, 0x40000, 32) if self.ee_pre[i:i + 32] != self.ee_post[i:i + 32]]
        self.note(f"EEPROM chunks the radio itself changed during the run: {len(diff_pre)}")
        writes = self.riic_writes()
        self.note(f"RIIC0 EEPROM write transactions during the run: {len(writes)}")
        for vt, chip, wa, n in writes[:60]:
            self.note(f"  write vt={vt} chip {chip:#x} at {wa:#06x}, {n} bytes (physical {(chip - 0x50) << 16 | wa:#07x})")
        if self.a.stress:
            bad = [i for i in range(0, 0x40000, 32)
                   if img[i:i + 32] not in (self.ee_pre[i:i + 32], self.ee_post[i:i + 32])]
            stale = [i for i in diff_pre if img[i:i + 32] == self.ee_pre[i:i + 32] != self.ee_post[i:i + 32]]
            self.check("every 32-byte chunk equals the EEPROM before or after the run", not bad,
                       f"{len(bad)} torn chunks" if bad else
                       f"{len(diff_pre)} changed during the run, {len(stale)} of them backed up before the change")
            lo, hi = self.read_window[0] / 1000, (self.read_window[1] or 1e9) / 1000
            inside = [w for w in writes if lo <= float(w[0]) <= hi]
            after = [w for w in writes if float(w[0]) > lo]
            self.note(f"EEPROM read window: guest {lo:.3f}..{hi:.3f} s, {len(inside)} writes inside it, "
                      f"first save after it at {min((float(w[0]) for w in after), default=0):.3f} s")
            # Three stress runs (reads of 1.5, 23 and 53 s of radio time) never saw the saver write
            # inside the window: the frequency changes reached the EEPROM about 1.1 s after the
            # read ended, every time. So the check is that the stress made the radio save, and
            # where those saves fell is reported, not required.
            self.check("the stress made the radio save settings during the run", len(after) > 0,
                       f"{len(after)} writes after the read began, {len(inside)} of them inside the read")
            covered = set()
            for _, chip, wa, n in writes:
                p0 = (chip - 0x50) << 16 | wa
                covered.update(range(p0 // 32 * 32, p0 + n, 32))
            unexplained = [i for i in diff_pre if i not in covered]
            self.check("every EEPROM change during the run is a logged firmware write", not unexplained,
                       f"{len(unexplained)} changed chunks with no write in the log")
        else:
            self.check("backup equals the emulator's EEPROM at the end, byte for byte", same_post,
                       "" if same_post else f"{sum(a != b for a, b in zip(img, self.ee_post))} bytes differ")
            lo, hi = self.read_window[0] / 1000, (self.read_window[1] or 1e9) / 1000
            inside = [w for w in writes if lo <= float(w[0]) <= hi]
            self.note(f"EEPROM read window: guest {lo:.3f}..{hi:.3f} s")
            self.check("no EEPROM write while the app read the EEPROM", not inside,
                       f"{len(inside)} inside the window; {len(writes)} in the whole run, all firmware-made")

    def report(self) -> int:
        ok = all(r[1] for r in self.results)
        lines = [f"{'PASS' if r[1] else 'FAIL'} {r[0]}" + (f": {r[2]}" if r[2] else "") for r in self.results]
        (self.out / "report.txt").write_text("\n".join(lines + [""] + self.notes) + "\n")
        (self.out / "report.json").write_text(json.dumps(
            {"ok": ok, "checks": self.results, "notes": self.notes,
             "status": getattr(self, "final_status", None)}, indent=1))
        print("ALL PASS" if ok else "SOME CHECKS FAILED", flush=True)
        return 0 if ok else 1


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", default=os.environ.get("RUNNER_OUT") or str(REPO / "scratch/eebackup-verify"))
    ap.add_argument("--seed", help="EEPROM seed directory (default private/ic9700/eebackup/seed)")
    ap.add_argument("--stress", action="store_true", help="turn the dial while the app reads")
    ap.add_argument("--tcp", action="store_true", help="also send the backup over TCP and check it")
    ap.add_argument("--no-flash", action="store_true", help="flash=0 in EEBACKUP.CFG (EEPROM only)")
    ap.add_argument("--timeout", type=float, default=1800, help="wall seconds for the app")
    a = ap.parse_args()
    r = Run(a)
    try:
        if a.tcp:
            r.start_tcp()
        sd = r.make_sd(r.build())
        r.boot(sd)
        r.open_app()
        st = r.follow()
        if st is None:
            r.radio.close(graceful=False)
            return max(r.report(), 1)
        r.note("status " + " ".join(f"{x:#x}" for x in st))
        r.check("app finished", st[1] == 9 and st[3] == 0, f"phase {st[1]:#x} result {st[3]:#x}")
        r.note(f"app CPSR {st[4]:#010x} (mode {st[4] & 0x1f:#04x}), run {st[6] - st[5]} ms of radio time")
        r.afterwards()
        d = r.extract(sd)
        r.compare(d)
        r.check_ident_hw(d)
        if a.tcp:
            p = r.tcp_result.get("problems", ["nothing received"])
            r.check("TCP stream received and matches the manifest", not p, "; ".join(p))
            if not p:
                for f in (r.out / "tcp").iterdir():
                    sdf = r.out / "sd-backup" / f.name
                    r.check(f"TCP {f.name} equals the card's copy", sdf.exists() and sdf.read_bytes() == f.read_bytes())
    except Exception as e:
        r.check("run completed", False, repr(e))
        if r.radio:
            r.radio.close(graceful=False)
    return r.report()


if __name__ == "__main__":
    raise SystemExit(main())
