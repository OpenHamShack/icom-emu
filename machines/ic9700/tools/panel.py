#!/usr/bin/env python3
"""Drive the IC-9700 emulator's front panel: a running radio you can poke at.

`panel.py serve` boots icom-ic9700 (LCD on VNC, a private network only, as run_vnc.py), presses power
once the firmware is in standby, and then takes commands, one per line, on a unix socket
(default scratch/panel/ctl.sock):

    touch X Y         finger down at LCD pixel X,Y      release     finger up
    tap X Y           down until main has seen it, 100 ms, up until main has seen that
    key ID down|up    a named key (KEYS below, or POWER)    press ID   a short press
    hold ID           hold until the firmware has taken it as a long press (about 2.5 s here)
    enc ID DELTA [fast]  MAIN_DIAL or MULTI, detents (+ = clockwise); each detent one step,
                      MULTI paced past main's acceleration unless "fast"
    pot ID VALUE      AF_MAIN, RF_SQL_MAIN, AF_SUB, RF_SQL_SUB, 0.0..1.0
    bit N down|up     front key bit N (0..39, registers 0x0d..0x11)
    reg HH HEX        raw front register write, e.g. "reg 18 0005"
    shot PATH         screendump of the LCD to PATH (PNG)
    save-eeprom       power off, then make this radio's settings the seed later boots use
    power-off         hold POWER until standby (settings saved, SD files closed)
    quit              power off, then stop QEMU
    hmp CMD           a QEMU monitor command, output on one line (e.g. "hmp xp /8xb 0x2047a03c")
    quit

CI-V: `--civ PATH` puts the [REMOTE] jack (SCIF2) on a unix socket at PATH, `--civ-usb PATH`
the USB (A) port (SCIF0); connect and send CI-V frames (FE FE A2 E0 ... FD). [REMOTE] is one
wire, so QEMU loops each byte the radio sends back into it, as the jack does; nothing comes
back of the controller's own bytes. Baud is not modelled from the host side: any speed works.

LAN: `--net user` gives the radio's ETHER a NIC on QEMU's user-mode network (the radio is
10.0.2.15 by DHCP, the host is 10.0.2.2 from inside), and `--net-fwd BASE` does that and also
forwards host UDP BASE, BASE+1, BASE+2 (on --net-bind, default 127.0.0.1) to the radio's
remote-control ports 50001-50003 (control, serial, audio). Clients learn the serial and audio
ports from the radio, so BASE=50001 is the one that works with wfview / RS-BA1 unchanged;
another base suits tools that take all three ports (tools/lan_probe.py needs only the
control port). No host tap or bridge, no root. The radio's own settings must have the LAN on:
notes/bring-up.md gate 27.

USB: `--usb` makes the radio's USB socket as ham software sees it (notes/usb.md): the USB (A)
CI-V on a hub (--usb-civ-tcp, default 127.0.0.1:50097), a serial port at
$XDG_RUNTIME_DIR/icom-emu/ic9700-cat for hamlib's IC-9700 (rigctl -m 3081), and the codec's
audio (receive out as stereo, MAIN left and SUB right; modulation in) joined to the sound card
IC9700, or with --usb-stand-in DIR to two named pipes in its place. `--usb-audio` alone gives
just the codec's raw sockets (RUN/usb-af.sock, RUN/usb-mod.sock).

Real time: `--icount off` runs the emulated clock at the host's, which a sound card and
network audio need. The machine then holds the clock at most 250 us ahead of a vCPU the host
is not running (rt-hold-us, notes/bring-up.md gate 29), without which a loaded host crashed
the firmware within minutes. It needs a host core to spare: the firmware's 4 kHz tick then
runs at 35-85% of its rate (more on an idle host), so its own timing (key holds, the audio
pump) is slower than a real radio's. `--machine-opt rt-hold-us=N` changes the hold (0: off).

Anything else (status, get, list, ptt 1|0, power 1|0, press ID MS ...) goes to the front
unit's control socket unchanged. Every reply is one line, "ok ..." or "err ...".
`panel.py send CMD...` sends one command and prints the reply, so mapping keys is a shell
loop.

The front unit itself, and every wait that makes input reliable (main's busy window, its key
snapshot, the touch and hold flags, re-sending frames that did not land), is in QEMU since
22 Nov: machines/ic9700/hw/ic9700_front.c, worked through `-chardev socket,id=fpctl` with the
same verbs as the other radios (key NAME 1|0, hold, enc NAME N [exact], pot NAME 0..255,
touch/release/tap, power, ptt). This file starts QEMU, translates this socket's older
spellings, and keeps the QMP-side commands (shot, hmp, save-eeprom). front_cpu.py is now
only the protocol reference.

IC9700 below is the same thing as a panel-protocol adapter (~/icom-emu-mac/PROTOCOL.md):
the bridge can import it, or talk to a running `serve` through the socket.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
WT = HERE.parents[2]
sys.path.insert(0, str(WT / "machines/ic7300/tools"))
sys.path.insert(0, str(HERE))
from screenshot import qmp_cmd, hmp  # noqa: E402
from vdc5_framebuffer_peek import qmp_open  # noqa: E402

QEMU = WT / "qemu/qemu-src/build/qemu-system-arm"
FLASH = Path.home() / "icom-emu/private/ic9700/flash.bin"
# Settings EEPROM seed: four 64 KiB halves (0x50..0x53). Written by the firmware itself,
# so private like the rest of its output. Each instance boots from its own copy.
EEPROM_SEED = Path.home() / "icom-emu/private/ic9700/eeprom"
EEPROM_HALF = 0x10000
RUN = WT / "scratch/panel"
STANDBY_WFI = "20068c1c"    # notes/bring-up.md gate 4

# Front key ids, as the front unit (hw/ic9700_front.c) names them; the bits and how each was
# found are there and in notes/front-panel.md. Kept here for CONTROLS' labels.
KEYS = {
    "TRANSMIT": (0, "TRANSMIT"), "CALL_DR": (1, "CALL/DR"), "VOX_BK_IN": (2, "VOX/BK-IN"),
    "MENU": (3, "MENU"), "FUNCTION": (4, "FUNCTION"), "M_SCOPE": (5, "M.SCOPE"),
    "QUICK": (6, "QUICK"), "XFC": (7, "XFC"), "P_AMP_ATT": (8, "P.AMP/ATT"),
    "NOTCH": (9, "NOTCH"), "NB": (10, "NB"), "NR": (11, "NR"),
    "EXIT": (12, "EXIT"), "SPEECH_LOCK": (13, "SPEECH/LOCK"), "AFC_AUTO_TUNE": (14, "AFC/AUTO TUNE"),
    "MEMO_PAD": (15, "MEMO PAD"), "SCAN": (16, "SCAN"), "TONE": (17, "TONE"),
    "A_B": (18, "A/B"), "VFO_MEMORY": (19, "VFO/MEMORY"), "SPLIT": (20, "SPLIT"),
    "RIT": (21, "RIT"), "KHZ_M_CH": (22, "kHz/M-CH"), "PBT": (23, "PBT"),
    "MULTI_PUSH": (26, "MULTI (push)"), "MAIN_PUSH": (27, "MAIN AF/RF (push)"),
    "SUB_PUSH": (28, "SUB AF/RF (push)"),
    "MIC_DOWN": (38, "MIC DOWN"), "MIC_UP": (39, "MIC UP"),
}
# Knobs and pots: how counts and values reach main is in ic9700_front.c. 50 detents a turn.
ENCODERS = ("MAIN_DIAL", "MULTI")
POTS = ("AF_MAIN", "RF_SQL_MAIN", "AF_SUB", "RF_SQL_SUB")

CONTROLS = (
    [{"id": "POWER", "kind": "key", "label": "POWER"}]
    + [{"id": k, "kind": "key", "label": v[1]} for k, v in KEYS.items()]
    + [{"id": "MAIN_DIAL", "kind": "encoder", "label": "MAIN DIAL", "detents_per_rev": 50},
       {"id": "MULTI", "kind": "encoder", "label": "MULTI", "push": "MULTI_PUSH"},
       {"id": "AF_MAIN", "kind": "pot", "label": "AF (MAIN)", "range_deg": 270},
       {"id": "RF_SQL_MAIN", "kind": "pot", "label": "RF/SQL (MAIN)", "range_deg": 270},
       {"id": "AF_SUB", "kind": "pot", "label": "AF (SUB)", "range_deg": 270},
       {"id": "RF_SQL_SUB", "kind": "pot", "label": "RF/SQL (SUB)", "range_deg": 270}]
)


class Fpctl:
    """A client for the front unit's control socket: one line out, one line back.

    Replies can take seconds (a hold is ~2.5 s of wall time here, an exact MULTI turn ~1.4 s
    a detent), so there is no read timeout; the lock keeps callers on several threads from
    reading each other's replies."""

    def __init__(self, path: Path, timeout: float = 20):
        t0 = time.time()
        while True:
            try:
                self.sock = socket.socket(socket.AF_UNIX)
                self.sock.connect(str(path))
                break
            except OSError:
                if time.time() - t0 > timeout:
                    raise
                time.sleep(0.1)
        self.f = self.sock.makefile("rw")
        self.lock = threading.Lock()

    def __call__(self, line: str) -> str:
        with self.lock:
            self.f.write(line + "\n")
            self.f.flush()
            reply = self.f.readline().strip()
        if not reply:
            raise ConnectionError("front unit control socket closed")
        return reply

    def ok(self, line: str) -> str:
        reply = self(line)
        if not reply.startswith("ok"):
            raise RuntimeError(f"{line}: {reply}")
        return reply




def unit_versions(exp: dict) -> tuple[list[str], str]:
    """QEMU arguments that make the emulated units report a firmware's expected versions
    (build_flash.py's expected.json; bring-up.md gate 24)."""
    args = []
    if exp.get("fpga"):
        args += ["-global", f"ic9700-fpga.fpga-version={exp['fpga']}"]
    if exp.get("region"):
        args += ["-global", f"ic9700-scif3-unit.version-a={exp['region']}"]
    # The file header's "sub_cpu" is the DV DSP's version (gate 24); ic9700_dvdsp.c
    # puts it in its status frame. -M subcpu-script= still works for a raw script.
    if exp.get("sub_cpu"):
        args += ["-global", f"ic9700-dvdsp.version={exp['sub_cpu']}"]
    return args, ""


class IC9700:
    """The emulated radio. Panel-protocol adapter methods plus raw access for mapping."""

    radio = "ic9700"
    screen_size = (480, 272)
    controls = CONTROLS
    caps = ["touch"]

    def __init__(self, display: int = 9, bind: str = "127.0.0.1", run: Path = RUN,
                 log=print, sd: Path | None = None, flash: Path | None = None,
                 eeprom_seed: Path | None = None, firmware_dir: Path | None = None,
                 civ: Path | None = None, civ_usb: Path | None = None,
                 net: str | None = None, net_fwd: int | None = None,
                 net_bind: str = "127.0.0.1", usb_audio: bool = False,
                 icount: str = "shift=1", machine_opts: list[str] | None = None):
        self.display, self.bind, self.run, self.log = display, bind, run, log
        # The USB codec's two streams (usb_audio_args) and QEMU's -icount: "off" runs the
        # emulated clock at the host's, which live audio needs (README "USB").
        self.usb_audio, self.icount = usb_audio, icount
        self.net, self.net_fwd, self.net_bind = net, net_fwd, net_bind
        self.sd = sd
        self.civ, self.civ_usb = civ, civ_usb
        # Which firmware and which settings this radio boots: a flash image from
        # build_flash.py and a directory of seed0..3.bin. Defaults are the shared private
        # ones; the Mac app's firmware panel passes its own per-version paths. An empty
        # seed directory means factory-blank settings (Japanese menus until set).
        self.flash = Path(flash) if flash else FLASH
        self.eeprom_seed = Path(eeprom_seed) if eeprom_seed else EEPROM_SEED
        # A firmware directory (build_flash.py's output): flash.bin, expected.json with the
        # unit versions that firmware wants, and optionally eeprom-seed/. Explicit flash /
        # eeprom_seed arguments still win.
        self.unit_args, self.machine_opts = [], ""
        if firmware_dir:
            fw = Path(firmware_dir)
            if not flash:
                self.flash = fw / "flash.bin"
            if not eeprom_seed and (fw / "eeprom-seed").is_dir():
                self.eeprom_seed = fw / "eeprom-seed"
            exp = fw / "expected.json"
            if exp.exists():
                self.unit_args, self.machine_opts = unit_versions(json.loads(exp.read_text()))
        # Extra -M properties (--machine-opt), e.g. rt-hold-us=0 to measure without the hold.
        self.machine_opts += "".join(f",{o}" for o in machine_opts or [])
        self.proc: subprocess.Popen | None = None
        self.fp: Fpctl | None = None
        self.qmp = None
        self.qmp_lock = threading.Lock()

    def start(self) -> None:
        self.run.mkdir(parents=True, exist_ok=True)
        qsock, fsock = self.run / "qmp.sock", self.run / "fpctl.sock"
        for p in (qsock, fsock, self.civ, self.civ_usb, *self.usb_audio_socks()):
            if p:
                Path(p).unlink(missing_ok=True)
        # The SD card goes in SDHI0 (the only slot the firmware drives). Power-of-two
        # size; machines/ic7300/tools/build_sdcard.py makes a suitable MBR+FAT32 image.
        drives = ["-drive", f"if=sd,format=raw,file={self.sd}"] if self.sd else []
        for i in range(4):
            seed, mine = self.eeprom_seed / f"seed{i}.bin", self.run / f"eeprom{i}.bin"
            mine.write_bytes(seed.read_bytes() if seed.exists() else b"\xff" * EEPROM_HALF)
            drives += ["-drive", f"if=none,id=eeprom{i},format=raw,file={mine}"]
        env = dict(os.environ, RZA1H_DEBUG=os.environ.get("RZA1H_DEBUG", "none"))
        argv = ["systemd-run", "--user", "--scope", "-q", "-p", "MemoryMax=8G",
                str(QEMU), "-M", "icom-ic9700" + self.machine_opts, "-kernel", str(self.flash),
                *self.unit_args,
                "-display", "none", "-vnc", f"{self.bind}:{self.display}",
                # rtc clock=vm: the RX-8803 (and its 1 Hz /INT) keep emulated time, the
                # time the audio streams run in; ICAP's period decoders need the two to agree.
                *(["-icount", self.icount] if self.icount != "off" else []),
                "-rtc", "base=utc,clock=vm", *drives,
                *self.serial_args(), *self.net_args(), *self.usb_audio_args(),
                "-chardev", f"socket,id=fpctl,path={fsock},server=on,wait=off",
                "-qmp", f"unix:{qsock},server,nowait"]
        self.proc = subprocess.Popen(argv, env=env, stdout=open(self.run / "qemu.log", "w"),
                                     stderr=subprocess.STDOUT)
        time.sleep(1.0)
        self.qmp = qmp_open(str(qsock))
        self.fp = Fpctl(fsock)
        # Power-off standby: the PC parked on a WFI for two samples running. E1.50's is at
        # STANDBY_WFI, other builds' elsewhere, so look at the instruction, not the address.
        seen, last = 0, None
        while self.proc.poll() is None:
            time.sleep(1)
            m = re.search(r"R15=([0-9a-f]+)", self._hmp("info registers"))
            pc = m.group(1) if m else None
            parked = pc is not None and pc == last and self._is_wfi(int(pc, 16) - 4)
            seen = seen + 1 if parked else 0
            last = pc
            if seen == 2:
                break
        # Power on (bring-up.md gate 5): "power auto" holds the key until main's power
        # state leaves standby and presses again if it falls back (ic9700_front.c).
        reply = self.fp("power auto")
        self.log(f"power key pressed; the radio is on ({reply})")

    def serial_args(self) -> list[str]:
        """-serial for SCIF0..3, in order. CI-V is USB (A) on SCIF0 and [REMOTE] on SCIF2
        (notes/bring-up.md gate 26); SCIF1 and SCIF3 stay null (SCIF3's unit is built in)."""
        def port(path):
            return f"unix:{path},server=on,wait=off" if path else "null"
        return [a for p in (self.civ_usb, None, self.civ, None) for a in ("-serial", port(p))]

    def usb_audio_socks(self) -> tuple[Path, ...]:
        """The USB codec's sockets (with usb_audio): receive audio out, modulation in."""
        return (self.run / "usb-af.sock", self.run / "usb-mod.sock") if self.usb_audio else ()

    def usb_audio_args(self) -> list[str]:
        """The USB codec (hw/ic9700_audio.c): usb-af carries the receivers out (s16le stereo
        48 kHz, L MAIN, R SUB), usb-mod takes the modulation in (s16le mono 48 kHz)."""
        args = []
        for sock, prop in zip(self.usb_audio_socks(), ("usb-af", "usb-mod")):
            cid = prop.replace("-", "")
            args += ["-chardev", f"socket,id={cid},path={sock},server=on,wait=off",
                     "-global", f"ic9700-audio.{prop}={cid}"]
        return args

    def net_args(self) -> list[str]:
        """The LAN jack: a NIC on ETHER (model=rza1h-ether; a NIC without a model is not
        taken, so a run without these options keeps the cable unplugged) on QEMU's user-mode
        network, optionally with the remote-control ports forwarded (bring-up.md gate 27)."""
        if not self.net and not self.net_fwd:
            return []
        opts = "user,model=rza1h-ether"
        if self.net_fwd:
            for i in range(3):
                opts += f",hostfwd=udp:{self.net_bind}:{self.net_fwd + i}-:{50001 + i}"
        return ["-nic", opts]

    def _is_wfi(self, addr: int) -> bool:
        """Is the ARM instruction at addr a WFI (any condition)? The parked PC is the next one."""
        m = re.search(r":\s*0x([0-9a-f]+)", self._hmp(f"xp /1xw {addr:#x}"))
        return bool(m) and (int(m.group(1), 16) & 0x0fffffff) == 0x0320f003

    def _hmp(self, cmd: str) -> str:
        with self.qmp_lock:
            return hmp(self.qmp, cmd)

    def power(self, down: bool) -> None:
        self.fp.ok(f"power {int(down)}")

    def shot(self, path: str) -> None:
        with self.qmp_lock:
            qmp_cmd(self.qmp, "screendump", filename=str(path), format="png")

    def screen(self):
        from PIL import Image
        p = self.run / "screen.png"
        self.shot(str(p))
        return Image.open(p).convert("RGB")

    # The adapter methods: each is one front-unit command, which returns once the firmware
    # has seen the input (or gave up waiting; the reply is then "ok unconfirmed").
    def touch(self, x: int, y: int, down: bool) -> None:
        self.fp.ok(f"touch {x} {y}" if down else "release")

    def tap(self, x: int, y: int) -> None:
        self.fp.ok(f"tap {x} {y}")

    def key(self, id: str, down: bool) -> None:
        self.fp.ok(f"key {id} {int(down)}")

    def hold(self, id: str) -> bool:
        """Hold until the firmware has run the long press; False if it never did."""
        return self.fp.ok(f"hold {id}") == "ok"

    def encoder(self, id: str, delta: int, exact: bool = False) -> None:
        """Turn a knob delta detents. The default turns like a hand (MULTI accelerates on
        value screens), which is what the Mac bridge wants for a hand on a knob; exact gives
        one step per detent everywhere, at ~1.4 s a MULTI detent."""
        self.fp.ok(f"enc {id} {delta:+d}" + (" exact" if exact else ""))

    def pot(self, id: str, value: float) -> None:
        self.fp.ok(f"pot {id} {max(0, min(255, round(value * 255)))}")

    def in_standby(self) -> bool:
        """Power-off standby: the PC parked on a WFI (any firmware build)."""
        pcs = []
        for _ in range(2):
            m = re.search(r"R15=([0-9a-f]+)", self._hmp("info registers"))
            pcs.append(m.group(1) if m else None)
            time.sleep(0.5)
        return pcs[0] is not None and pcs[0] == pcs[1] and self._is_wfi(int(pcs[0], 16) - 4)

    def power_off(self, timeout: float = 90) -> bool:
        """Switch the radio off as a user would: hold POWER until it reaches standby.

        The firmware saves its settings to the EEPROMs and closes the SD card's files on
        the way down (bring-up.md gates 20-22), so this, not killing QEMU, is how a run
        should end. Returns False if standby never came."""
        if self.in_standby():
            return True
        # Hold POWER until the radio puts its power LED out (the front unit reports it in
        # `status`: power-led=0 once main has begun shutting down), then let go. Holding
        # on keeps IRQ5 pending, and a pending IRQ cancels software standby, so the CPU
        # never parks on its WFI until the key is released.
        #
        # Main acts on a press it has seen begin: a key already down when its power-key
        # check starts, a few guest seconds into bring-up, is ignored for as long as it
        # stays down (seen 22 Nov: a power-off sent just after "power auto" held POWER for
        # the full 90 s with the radio still on; releasing and pressing again took at
        # once). A taken press puts the LED out about 1.5 guest s in, so a hold that has
        # not done so in PRESS_MS is let go for RELEASE_MS (main debounces 10 ms) and
        # pressed again. Counted in guest ms, from `status`: under -icount a busy boot
        # runs several times slower than the wall clock.
        PRESS_MS, RELEASE_MS = 4000, 500

        def status() -> tuple[bool, int]:
            st = self.fp("status")
            m = re.search(r"vms=(\d+)", st)
            return "power-led=1" in st, int(m.group(1)) if m else 0

        t0 = time.time()
        down = False
        try:
            while time.time() - t0 < timeout:
                self.fp("key POWER 1")
                down = True
                lit, start = status()
                while lit and time.time() - t0 < timeout:
                    time.sleep(0.5)
                    lit, now = status()
                    if now - start >= PRESS_MS:
                        break
                if not lit:
                    break
                self.fp("key POWER 0")
                down = False
                _, start = status()
                while time.time() - t0 < timeout and status()[1] - start < RELEASE_MS:
                    time.sleep(0.2)
        finally:
            if down:
                self.fp("key POWER 0")
        while time.time() - t0 < timeout:
            if self.in_standby():
                return True
        return False

    def save_eeprom(self) -> None:
        """Make this instance's settings the seed every later instance boots from.

        Powers the radio off first if it is on: settings changed in the menus reach the
        EEPROMs lazily and some only at power-off, and a copy taken from a running radio
        once gave a seed that never booted."""
        if not self.power_off():
            raise RuntimeError("radio did not reach standby; seed not saved")
        self.eeprom_seed.mkdir(parents=True, exist_ok=True)
        for i in range(4):
            (self.eeprom_seed / f"seed{i}.bin").write_bytes((self.run / f"eeprom{i}.bin").read_bytes())

    def close(self, graceful: bool = True) -> None:
        if self.proc and self.proc.poll() is None:
            if graceful:
                try:
                    if not self.power_off(timeout=60):
                        self.log("power-off did not finish; stopping QEMU anyway")
                except Exception as e:     # never let a stuck radio keep QEMU alive
                    self.log(f"power-off failed ({e}); stopping QEMU anyway")
            self.proc.terminate()
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.proc.kill()

    def command(self, line: str) -> str:
        """One line of this socket's protocol. The QMP-side commands run here; the rest go
        to the front unit, with this socket's older spellings translated: key/bit take
        down|up, pot takes 0.0..1.0, and enc is exact unless "fast"."""
        a = line.split()
        if not a:
            return "err empty"
        try:
            if a[0] == "shot" and len(a) == 2:
                self.shot(a[1])
                return "ok"
            if a[0] == "save-eeprom":
                self.save_eeprom()
                return "ok"
            if a[0] == "power-off":
                return "ok" if self.power_off() else "err no standby"
            if a[0] == "hmp" and len(a) > 1:
                return "ok " + self._hmp(line.strip()[4:]).strip().replace("\r", "").replace("\n", " | ")
            if a[0] in ("key", "bit") and len(a) == 3 and a[2] in ("down", "up"):
                a[2] = "1" if a[2] == "down" else "0"
            elif a[0] == "pot" and len(a) == 3:
                a[2] = str(max(0, min(255, round(float(a[2]) * 255))))
            elif a[0] == "enc" and len(a) in (3, 4):
                a = a[:3] + ([] if a[3:] == ["fast"] else ["exact"])
            return self.fp(" ".join(a))
        except Exception as e:      # one bad command must not take the panel down
            return f"err {e}"


def start_usb(a, radio: IC9700) -> subprocess.Popen:
    """The USB side (--usb): a CI-V hub on USB (A) and usb_link.py as a child process.

    The hub lets several programs share the port the way the radio's USB CI-V is shared
    in practice (a logger beside WSJT-X, or rigctld); usb_link.py is one of its clients and
    makes the serial port and the sound card, as for the IC-7300 (its README, "USB")."""
    from civ_hub import CivHub, parse_hostport
    CivHub(str(radio.civ_usb), *parse_hostport(a.usb_civ_tcp), radio=0xA2).start()
    af, mod = radio.usb_audio_socks()
    argv = [sys.executable, str(WT / "machines/ic7300/tools/usb_link.py"), "--radio", "ic9700",
            "--civ", a.usb_civ_tcp, "--audio-rx", str(af), "--audio-tx", str(mod)]
    if a.usb_stand_in:
        argv += ["--stand-in", a.usb_stand_in]
    if a.usb_link:
        argv += ["--link", a.usb_link]
    return subprocess.Popen(argv)


def serve(a) -> int:
    if a.usb and not a.civ_usb:
        a.civ_usb = str(Path(a.run) / "civ-usb.sock")
    radio = IC9700(display=a.display, bind=a.bind, run=Path(a.run),
                   sd=Path(a.sd) if a.sd else None, flash=a.flash, eeprom_seed=a.eeprom_seed,
                   firmware_dir=a.firmware_dir, civ=a.civ, civ_usb=a.civ_usb,
                   net=a.net, net_fwd=a.net_fwd, net_bind=a.net_bind,
                   usb_audio=a.usb_audio or a.usb, icount=a.icount,
                   machine_opts=a.machine_opt)
    sock_path = Path(a.socket)
    sock_path.parent.mkdir(parents=True, exist_ok=True)
    sock_path.unlink(missing_ok=True)
    stop = []

    def on_term(*_):
        stop.append(1)
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, on_term)
    usb = None
    try:
        radio.start()
        if a.usb:
            usb = start_usb(a, radio)
        srv = socket.socket(socket.AF_UNIX)
        srv.bind(str(sock_path))
        srv.listen(4)
        srv.settimeout(1.0)
        print(f"VNC on {a.bind}:{5900 + a.display}; commands on {sock_path}", flush=True)
        while not stop and radio.proc.poll() is None:
            try:
                c, _ = srv.accept()
            except socket.timeout:
                continue
            with c:
                f = c.makefile("rw")
                for line in f:
                    if line.strip() == "quit":
                        stop.append(1)
                        f.write("ok\n")
                        f.flush()
                        break
                    f.write(radio.command(line) + "\n")
                    f.flush()
    except KeyboardInterrupt:
        pass
    finally:
        if usb:
            usb.terminate()
            usb.wait()
        radio.close()
        sock_path.unlink(missing_ok=True)
    return 0


def send(a) -> int:
    s = socket.socket(socket.AF_UNIX)
    s.connect(a.socket)
    f = s.makefile("rw")
    f.write(" ".join(a.cmd) + "\n")
    f.flush()
    reply = f.readline().strip()
    print(reply)
    return 0 if reply.startswith("ok") else 1


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--socket", default=str(RUN / "ctl.sock"))
    sub = ap.add_subparsers(dest="mode", required=True)
    s = sub.add_parser("serve")
    s.add_argument("--display", type=int, default=9)
    s.add_argument("--bind", default="127.0.0.1")
    s.add_argument("--run", default=str(RUN), help="run directory (sockets, logs, EEPROM copies)")
    s.add_argument("--sd", help="SD card image (raw, power-of-two size); none = empty slot")
    s.add_argument("--flash", help="flash image from build_flash.py (default: private flash.bin)")
    s.add_argument("--eeprom-seed", help="directory with seed0..3.bin (default: private eeprom/)")
    s.add_argument("--firmware-dir", help="build_flash.py output dir: flash.bin, expected.json, "
                   "optional eeprom-seed/")
    s.add_argument("--civ", help="unix socket for CI-V on the [REMOTE] jack (SCIF2)")
    s.add_argument("--civ-usb", help="unix socket for CI-V on the USB (A) port (SCIF0)")
    s.add_argument("--net", choices=["user"],
                   help="give the LAN jack a NIC on QEMU's user-mode network (DHCP 10.0.2.15)")
    s.add_argument("--net-fwd", type=int, metavar="BASE",
                   help="--net user, plus host UDP BASE..BASE+2 to the radio's 50001-50003")
    s.add_argument("--net-bind", default="127.0.0.1",
                   help="host address the --net-fwd ports listen on (default 127.0.0.1)")
    s.add_argument("--icount", default="shift=1",
                   help="QEMU -icount (default shift=1); 'off' is real time: emulated time is the "
                   "host's, which live audio through --usb needs (bring-up.md gate 29)")
    s.add_argument("--machine-opt", action="append", metavar="KEY=VAL",
                   help="an icom-ic9700 machine property, e.g. rt-hold-us=0 (repeatable)")
    s.add_argument("--usb-audio", action="store_true",
                   help="the USB codec's streams on RUN/usb-af.sock (out: s16le stereo 48 kHz, "
                   "L MAIN, R SUB) and RUN/usb-mod.sock (in: s16le mono 48 kHz)")
    s.add_argument("--usb", action="store_true",
                   help="the radio as ham software sees it on USB: --usb-audio, the USB (A) CI-V "
                   "shared by a hub on --usb-civ-tcp, and machines/ic7300/tools/usb_link.py "
                   "--radio ic9700 making the serial port $XDG_RUNTIME_DIR/icom-emu/ic9700-cat "
                   "and joining the sound card IC9700 (or --usb-stand-in's pipes)")
    s.add_argument("--usb-civ-tcp", default="127.0.0.1:50097", metavar="HOST:PORT",
                   help="where --usb's CI-V hub listens (default 127.0.0.1:50097)")
    s.add_argument("--usb-stand-in", metavar="DIR",
                   help="--usb without the IC9700 sound card: named pipes DIR/capture and "
                   "DIR/playback in its place")
    s.add_argument("--usb-link", metavar="PATH", help="--usb's serial port name")
    c = sub.add_parser("send")
    c.add_argument("cmd", nargs="+")
    a = ap.parse_args()
    return serve(a) if a.mode == "serve" else send(a)


if __name__ == "__main__":
    raise SystemExit(main())
