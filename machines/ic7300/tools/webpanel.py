#!/usr/bin/env python3
"""Run the IC-7300 emulator headless and serve its screen and front panel as a web page.

Why: Brian drives these sessions from his phone, so a GTK window on the workstation (run_gui.py) is
out of reach. This boots the same machine with `-display none`, takes the LCD through QMP
`screendump`, and passes touches, keys and the dial to the virtual front panel over the
same fpctl socket that fp.py uses.

    webpanel.py [--bind 127.0.0.1] [--port 8799] [--sd IMG] [--civ SOCK] [--civ-tcp HOST:PORT]
                [--icount off] [--audio] [--af-file SPEC] [--af-tone HZ:LEVEL] [--eeprom FILE]

Then open http://<bind>:<port>/. Touch or click the screen to touch the LCD, use the mouse
wheel (or the buttons) to turn MAIN DIAL, and press the keys below the screen.

--audio adds the radio's speaker (2026-11-21): the machine's audio-chardev on a private socket
(s16le mono 48 kHz, see README.md "Hearing the radio"), served as GET /audio.pcm, and a Sound
button that plays it. The emulator's only "received" audio is what the fake DSP feeds the radio:
a 1 kHz tone by default, a stimulus file with --af-file (gen_samples.py makes some), or nothing
with --af-tone none. Key beeps and the AF knob (the slider) work as on the radio.
The page's Receive list switches that live: silence, the tone, or any .au/.wav in scratch/samples/.

--audio also brings the transmitter's ends (2026-11-22, dsp.c "The transmitter"): POST /mic.pcm
takes a microphone (a request body of s16le mono 48 kHz, chunked for as long as it's on; one
at a time), GET /txaudio.pcm plays what the radio would transmit (the same format; silence in
receive), POST /ptt {"on": bool} keys it over CI-V 1C 00, GET /tx reads the PA's meters
(po, swr, alc, comp, id, vd, temp, and the internal tuner's state) and POST /swr {"swr": X}
sets the antenna it sees; {"load": "R+Xj"} (or "60, 7=30-25j, ...", per band) sets it as an
impedance instead, which the internal tuner can match.
--speech-file DSP_DATA (extract_dsp_data.py) makes the SPEECH key's announcer audible.

--eeprom FILE keeps the radio's settings in FILE (2026-11-22), copied from the default image
the first time, so what is changed in SET survives a restart. Quitting then switches the radio
off with POWER first, as you would before unplugging it, because the radio writes its
operating state (frequency, mode) to the EEPROM only as it switches off; menu settings it
writes as they change. GET /power says whether it is on and which file it uses; POST /power
{"on": bool} switches it on or off, and {"down": bool} presses or lets go of POWER.
--rf SOURCE (2026-11-22) puts a real receiver behind the radio, followed to wherever it is
tuned (rf_bridge.py: a KiwiSDR by default, or the SDRplay through SDRconnect): its audio
becomes what the radio hears, its spectrum the band scope, its level the S-meter. GET /rf
is the source's status and the presets; POST /rf {"source": ...} switches it ("off" too).

The page (2026-11-22) is the radio's whole front panel, in webpanel/ beside this file: every
key (held as long as the finger is down), AF and RF/SQL, TWIN PBT, MULTI and MAIN DIAL as
knobs to drag (POST /knob, GET /knobs for where the pots point), POWER, a held PTT (a lease the
page renews, so a vanished page stops transmitting: PttLease), the microphone (short POSTs to
/mic.pcm, since a browser can't stream an upload), the RF source picker, and a status bar with
the radio's own clock speed (GET /speed). Browsers give a page the microphone only over HTTPS
or on localhost: --tls-cert/--tls-key serve HTTPS (a `self-provisioned cert` pair, say).

No authentication: bind it to a private network address (the default) or to localhost, never to
the LAN. Every run puts its sockets in a private temporary directory, so several emulators
(this one, another session's, run_gui.py) can run side by side. jeskko's tools used fixed
/tmp paths and GDB port 1234, which collide.
"""

from __future__ import annotations

import argparse
import io
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import queue
import socket
import ssl
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent))
from civ_hub import CivHub, parse_hostport  # noqa: E402
from fp import KEYS, FrontPanel  # noqa: E402
from qemu_launch import QEMU, FLASH, HERE, DEFAULT_ICOUNT, free_tcp_port  # noqa: E402
from rf_bridge import BridgeProcess  # noqa: E402
from screenshot import waiting_for_power  # noqa: E402
from vdc5_framebuffer_peek import GPIO_PATH, qmp_open  # noqa: E402

# Pressing PWRK before the guest is waiting for it is lost: screenshot.waiting_for_power,
# the PC just past the image's one WFI (0x20029B18 on 1.42; any release, since 22 Nov 2026).

# Longest a key pressed on the page stays down if its release never arrives, in guest ms.
KEY_DOWN_MAX_MS = 10000

# The power key (2026-11-22). Every hold is timed on the guest's clock by the machine's
# pwrk-hold-ms (ic7300.c says why). Switching on wants a press of at least 90 ms
# (pwrk_irq7_isr); a second is a comfortable "push". Switching off wants POWER held for 2 s
# "until POWER OFF... is displayed" (basic manual, Turning power ON or OFF), counted by the
# firmware's key scan, which runs slow when the host is loaded and -icount is off; so the off
# hold lasts until the POWER LED goes out, up to PWRK_OFF_MAX_MS.
PWRK_ON_MS = 1000
PWRK_OFF_MAX_MS = 10000
# Wall time, independent of -icount or a stalled guest. At roughly real time, 40 s
# allows retries of the 10 s guest hold plus EEPROM writes; 20 s of the unit's
# TimeoutStopSec=60 remain for bounded QEMU/RF/USB cleanup (at most 5 s each).
SHUTDOWN_TIMEOUT_S = 40.0
# EEPROM byte 0x3e00 bit 7: set while the radio is on, cleared by a proper power-off. At the
# next power-up it chooses the branch: set, the radio comes straight back on (as a real one
# does when its supply returns after being lost while on); clear, it waits in standby for
# POWER. The two tracked images differ only in this bit (build_riic_eeprom_image.py).
EEPROM_POWER_STATE = 0x3E00


def stop_process(proc):
    """Reap a child even if it stops answering SIGTERM, within five wall seconds."""
    if proc is not None and proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=2)


class AudioHub:
    """Fan the machine's speaker socket out to any number of HTTP listeners.

    QEMU's socket chardev takes one client, and the machine computes the mix only while one is
    connected, so the hub connects when the first listener arrives and lets go when the last
    leaves: an idle panel costs the emulator nothing. A listener that falls behind loses its
    oldest audio rather than holding the others (or QEMU) back.
    """

    CHUNK = 1920            # bytes read per recv: 20 ms of s16le at 48 kHz
    BACKLOG = 25            # chunks a slow listener may fall behind (0.5 s) before dropping

    def __init__(self, path: Path):
        self.path = path
        self.lock = threading.Lock()
        self.listeners: list[queue.Queue] = []
        self.thread: threading.Thread | None = None

    def listen(self) -> queue.Queue:
        q: queue.Queue = queue.Queue(self.BACKLOG)
        with self.lock:
            self.listeners.append(q)
            if self.thread is None:
                self.thread = threading.Thread(target=self._run, daemon=True, name="audio-hub")
                self.thread.start()
        return q

    def leave(self, q: queue.Queue) -> None:
        with self.lock:
            if q in self.listeners:
                self.listeners.remove(q)

    def _run(self) -> None:
        up = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            up.connect(str(self.path))
            up.settimeout(1.0)
            while True:
                with self.lock:
                    if not self.listeners:
                        # decided under the lock, so a listener arriving now starts a new thread
                        self.thread = None
                        return
                    targets = list(self.listeners)
                try:
                    data = up.recv(self.CHUNK)
                except socket.timeout:
                    continue        # paused guest: keep the connection, check for listeners
                if not data:
                    break
                for q in targets:
                    self._offer(q, data)
        except OSError:
            pass
        finally:
            up.close()
        # QEMU went away (or never listened): end every stream; a page will retry
        with self.lock:
            self.thread = None
            for q in self.listeners:
                self._offer(q, None)
            self.listeners.clear()

    @staticmethod
    def _offer(q: queue.Queue, item) -> None:
        while True:
            try:
                q.put_nowait(item)
                return
            except queue.Full:
                try:
                    q.get_nowait()
                except queue.Empty:
                    pass


class Emulator:
    """One headless QEMU plus its QMP and front-panel sockets, serialised by a lock."""

    def __init__(self):
        self.dir = Path(tempfile.mkdtemp(prefix="ic7300-web-", dir=os.environ.get("XDG_RUNTIME_DIR")))
        self.qmp_path = self.dir / "qmp.sock"
        self.fp_path = self.dir / "fp.sock"
        self.lock = threading.Lock()
        # Keep the owner available to main's finally even when a signal interrupts start().
        self.proc = self.qmp = self.log = self.rf = self.eeprom = None
        self.skip_power_off = threading.Event()

    def start(self, args):
        self.touch_since = None        # monotonic time of the current touch's first contact
        self.key_since = {}            # key name -> monotonic time the page put it down
        image = HERE / ("riic2_eeprom.img" if args.no_pwrk else "riic2_eeprom_pwrk_test.img")
        self.eeprom = Path(args.eeprom).resolve() if args.eeprom else None
        if self.eeprom:
            # Settings that survive a restart: the EEPROM lives in this file, and at24c writes
            # every change the firmware makes straight back to it (ic7300.c,
            # ic7300_attach_i2c). Seeded from the tracked image on first use; the tracked
            # images themselves are never written, since regress_boot.sh compares against them.
            if self.eeprom.exists() and self.eeprom.samefile(image):
                raise SystemExit(f"--eeprom: {image.name} is a tracked image; give a copy")
            if not self.eeprom.exists():
                shutil.copyfile(image, self.eeprom)
            # Which way the radio will come up: off (wait for POWER) or straight back on.
            with open(self.eeprom, "rb") as f:
                f.seek(EEPROM_POWER_STATE)
                wait_for_power = not (f.read(1)[0] & 0x80)
            eeprom_args = ["-drive", f"if=none,id=eeprom,format=raw,file={self.eeprom}",
                           "-M", "eeprom-drive=eeprom"]
        else:
            wait_for_power = not args.no_pwrk
            eeprom_args = ["-M", f"eeprom-image={image}"]
        cmd = [
            str(QEMU), "-M", "icom-ic7300", "-display", "none", "-kernel", str(args.flash or FLASH),
            "-monitor", "none",
            *eeprom_args,
            "-qmp", f"unix:{self.qmp_path},server,nowait",
            # a second monitor for tools (rf checks, memory peeks) while the panel holds the first
            "-qmp", f"unix:{self.dir / 'qmp-tools.sock'},server,nowait",
            "-chardev", f"socket,id=fpctl,path={self.fp_path},server=on,wait=off",
        ]
        if args.icount != "off":
            cmd += ["-icount", args.icount]
        self.audio = None
        if args.audio:
            audio_path = self.dir / "audio.sock"
            cmd += ["-chardev", f"socket,id=audio,path={audio_path},server=on,wait=off",
                    "-M", "audio-chardev=audio"]
            self.audio = AudioHub(audio_path)
            # The transmitter's ends (dsp.c, "The transmitter"): a microphone in (POST
            # /mic.pcm) and what the radio would put on the air (GET /txaudio.pcm), both
            # s16le mono 48 kHz, on the DSP device's own chardevs.
            self.mic_path = self.dir / "mic.sock"
            txaudio_path = self.dir / "txaudio.sock"
            cmd += ["-chardev", f"socket,id=mic,path={self.mic_path},server=on,wait=off",
                    "-global", "ic7300-dsp.mic=mic",
                    "-chardev", f"socket,id=txaudio,path={txaudio_path},server=on,wait=off",
                    "-global", "ic7300-dsp.txaudio=txaudio"]
            self.txaudio = AudioHub(txaudio_path)
            self.mic = MicSink(self.mic_path)
        # The USB codec's receive audio, before AF gain (dsp.c, usbaf_frame): GET /usbaf.pcm,
        # which usb_link.py plays into the sound card in place of the speaker.
        self.usbaf = None
        if args.audio and args.usb:
            usbaf_path = self.dir / "usbaf.sock"
            cmd += ["-chardev", f"socket,id=usbaf,path={usbaf_path},server=on,wait=off",
                    "-global", "ic7300-dsp.usbaf=usbaf"]
            self.usbaf = AudioHub(usbaf_path)
        if args.speech_file:
            # the voice announcer's clips, from the user's own firmware (extract_dsp_data.py)
            cmd += ["-global", f"ic7300-dsp.speech-file={Path(args.speech_file).resolve()}"]
        env = dict(os.environ)
        if args.af_file:
            env["RZA1H_AF_FILE"] = args.af_file
        if args.af_tone:
            env["RZA1H_AF_TONE"] = args.af_tone
        if args.sd:
            cmd += ["-drive", f"if=sd,format=raw,file={args.sd}"]
        # The live receiver input (rf.c) is always wired, so a source can be picked at run
        # time (POST /rf); nothing streams into it until one is.
        rf_path = self.dir / "rf.sock"
        cmd += ["-chardev", f"socket,id=rf,path={rf_path},server=on,wait=off",
                "-M", "rf-chardev=rf"]
        # --civ-tcp needs the CI-V UNIX socket too; without --civ it lives in the private dir.
        # So does --rf (rf_bridge.py follows the radio over CI-V).
        # --audio too: the page's PTT is CI-V 1C 00 (see ptt()).
        self.civ_path = args.civ or (str(self.dir / "civ.sock")
                                     if args.civ_tcp or args.rf or args.audio else None)
        if self.civ_path:
            Path(self.civ_path).unlink(missing_ok=True)
            cmd += ["-chardev", f"socket,id=civ,path={self.civ_path},server=on,wait=off",
                    "-serial", "chardev:civ"]
        else:
            cmd += ["-serial", "none"]
        # The USB port's own CI-V UART (2026-11-23): SCIF1 is the CP2102's, `-serial` number 1
        # (ic7300.c, ic7300_usb_attach). usb_link.py joins its serial port to this socket.
        self.usb_path = None
        if args.usb and not args.usb_tap:
            self.usb_path = str(self.dir / "usb.sock")
            cmd += ["-chardev", f"socket,id=usb,path={self.usb_path},server=on,wait=off",
                    "-serial", "chardev:usb"]
        self.log = open(self.dir / "qemu.log", "w")
        self.proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=self.log, stderr=self.log,
                                     env=env, start_new_session=True)
        time.sleep(1.0)
        self.qmp = qmp_open(str(self.qmp_path))
        if wait_for_power:
            # Switch it on, as you would after plugging a radio in that was switched off. A
            # press, not the key held down for good as it once was: the running radio only
            # sees a press to switch off after it has seen the key let go.
            t0 = time.time()
            while time.time() - t0 < 15 and not waiting_for_power(self.qmp):
                time.sleep(0.1)
            self._qmp("qom-set", path=GPIO_PATH, property="pwrk-hold-ms", value=PWRK_ON_MS)
        self.fp = FrontPanel(str(self.fp_path))
        if args.civ_tcp:
            host, port = parse_hostport(args.civ_tcp)
            CivHub(self.civ_path, host, port).start()
        # rf_bridge.py follows the radio over CI-V, so --rf brings a private hub when there
        # is no --civ-tcp (no -serial civ either: give it one only if CI-V is otherwise off)
        civ_for_rf = args.civ_tcp
        if not civ_for_rf and self.civ_path:
            civ_for_rf = f"127.0.0.1:{free_tcp_port()}"
            CivHub(self.civ_path, *parse_hostport(civ_for_rf)).start()
        self.civ_addr = civ_for_rf
        self.ptt_lease = PttLease(self.ptt) if civ_for_rf else None
        self.rf = BridgeProcess(str(rf_path), civ_for_rf, self.dir) if civ_for_rf else None
        if self.rf:
            self.rf.start(args.rf or "off")

    def _qmp(self, execute, *, deadline=None, **arguments):
        # Asynchronous events can arrive ahead of the reply; skip them.
        if deadline is not None:
            self._check_shutdown(deadline)
            self.qmp.settimeout(min(1.0, deadline - time.monotonic()))
        self.qmp.send(json.dumps({"execute": execute, "arguments": arguments}).encode())
        buf = b""
        while True:
            if deadline is not None:
                self._check_shutdown(deadline)
                self.qmp.settimeout(min(1.0, deadline - time.monotonic()))
            chunk = self.qmp.recv(65536)
            if not chunk:
                raise OSError("QMP disconnected")
            buf += chunk
            for line in buf.split(b"\r\n"):
                if not line.strip():
                    continue
                try:
                    msg = json.loads(line)
                except ValueError:
                    break
                if "return" in msg or "error" in msg:
                    return msg

    def set_rx(self, path: str | None, tone: str | None) -> None:
        # What the radio receives, changed live through the fake DSP's QOM properties.
        # fmt (the decoders' feed) follows af unless set on its own, so RTTY and SSTV decode
        # whatever is picked here.
        with self.lock:
            self._qmp("qom-set", path="/machine/dsp", property="af-file",
                      value=f"{path},loop" if path else "none")
            self._qmp("qom-set", path="/machine/dsp", property="af-tone",
                      value=tone or "none")

    def screen_png(self) -> bytes:
        ppm = self.dir / "screen.ppm"
        with self.lock:
            self._qmp("screendump", filename=str(ppm))
        out = io.BytesIO()
        Image.open(ppm).save(out, "PNG")
        return out.getvalue()

    def fp_raw(self, line: str) -> str:
        with self.lock:
            return self.fp.raw(line)

    def fp_get(self) -> bytes:
        with self.lock:
            return self.fp.get()

    def press(self, name: str, hold_s: float) -> None:
        # Timed on the guest's clock (FrontPanel.start_hold says why); the lock is taken per
        # command, not for the whole hold, so the screen keeps updating meanwhile.
        off, bit = KEYS[name]
        with self.lock:
            guest_timed = self.fp.start_hold(off, bit, hold_s)
        time.sleep(hold_s)
        if not guest_timed:
            self.fp_raw(f"bit {off:x} {bit} 0")
            return
        deadline = time.monotonic() + 30 + 20 * hold_s
        while time.monotonic() < deadline:
            with self.lock:
                if not self.fp.is_down(off, bit):
                    return
            time.sleep(0.02)

    def key(self, name: str, down: bool) -> None:
        # The page's press-and-hold: down when the finger lands, up when it lifts, so a long
        # press is as long as the user makes it. A down is a guest-timed hold of KEY_DOWN_MAX_MS,
        # which releases the key by itself if the up never arrives (a phone that drops off
        # Wi-Fi mid-press must not leave TRANSMIT or anything else held).
        # A quick tap's up arrives a few ms after its down, which the firmware's periodic
        # key scan can miss entirely (as with touches, see /release); so an up that comes
        # sooner than MIN_TOUCH_S instead lets QEMU release the key MIN_TOUCH_S of guest
        # time from now.
        off, bit = KEYS[name]
        if down:
            self.key_since[name] = time.monotonic()
            self.fp_raw(f"hold {off:x} {bit} {KEY_DOWN_MAX_MS}")
        elif time.monotonic() - self.key_since.pop(name, 0) < MIN_TOUCH_S:
            self.fp_raw(f"hold {off:x} {bit} {round(MIN_TOUCH_S * 1000)}")
        else:
            self.fp_raw(f"bit {off:x} {bit} 0")

    def power_on(self) -> bool:
        """Is the radio on? Its POWER LED, as the main CPU last set it."""
        with self.lock:
            return self._qmp("qom-get", path="/machine/frontpanel", property="power-led")["return"]

    def usb_linked(self) -> bool:
        """Is SET > Connectors > CI-V > CI-V USB Port "Link to [REMOTE]"? The switch between
        the USB bridge and the [REMOTE] line, as the CPU drives it (UCLKS)."""
        with self.lock:
            return self._qmp("qom-get", path="/machine", property="usb-linked")["return"]

    def pwrk(self, down: bool) -> None:
        # The page's own press-and-hold of POWER, like key(): a down is a guest-timed hold
        # that ends by itself if the up never arrives.
        with self.lock:
            self._pwrk(down)

    def _pwrk(self, down: bool, *, deadline=None) -> None:
        # Caller owns the QMP lock. Both the page and shutdown use the same guest-timed key.
        if down:
            reply = self._qmp("qom-set", path=GPIO_PATH, property="pwrk-hold-ms",
                              value=PWRK_OFF_MAX_MS, deadline=deadline)
        else:
            reply = self._qmp("qom-set", path=GPIO_PATH, property="pwrk-pressed",
                              value=False, deadline=deadline)
        if "error" in reply:
            raise RuntimeError(f"POWER: {reply['error']}")

    def set_power(self, on: bool, timeout: float = 60.0) -> bool:
        """Switch the radio on or off by holding POWER as a person would; returns the new state.

        Off holds until the LED goes out and lets go, so the hold is as long as this firmware
        needs on this host, then waits for the CPU to reach standby (the WFI just before
        waiting_for_power): the LED goes out first and the shutdown runs on for a few seconds, and a
        press in that time is lost, as on the radio. The radio saves its settings on the way
        down (basic manual: "When you turn OFF the transceiver, it memorizes the current
        settings"). On presses, and presses again if the LED has not come on within 15 s.
        """
        deadline = time.monotonic() + timeout
        if on:
            while not self.power_on() and time.monotonic() < deadline:
                with self.lock:
                    self._qmp("qom-set", path=GPIO_PATH, property="pwrk-hold-ms", value=PWRK_ON_MS)
                retry = min(time.monotonic() + 15, deadline)
                while not self.power_on() and time.monotonic() < retry:
                    time.sleep(0.2)
            return self.power_on()
        # A radio still starting up ignores the key until its key scan has seen it up, so a
        # hold that ends with the LED still on is let go and tried again.
        while self.power_on() and time.monotonic() < deadline:
            with self.lock:
                self._qmp("qom-set", path=GPIO_PATH, property="pwrk-hold-ms", value=PWRK_OFF_MAX_MS)
            while self.power_on() and time.monotonic() < deadline:
                with self.lock:
                    if not self._qmp("qom-get", path=GPIO_PATH, property="pwrk-hold-ms")["return"]:
                        break
                time.sleep(0.1)
            with self.lock:
                self._qmp("qom-set", path=GPIO_PATH, property="pwrk-pressed", value=False)
            time.sleep(0.5)
        if self.power_on():
            return True
        while time.monotonic() < deadline:
            with self.lock:
                if waiting_for_power(self.qmp):
                    break
            time.sleep(0.1)
        return self.power_on()

    def speed(self) -> float:
        """How fast the firmware's clock runs against the wall's, 1.0 = the radio's own pace."""
        def tick():
            with self.lock:
                out = self._qmp("human-monitor-command", **{"command-line": f"xp /1xb 0x{UI_TICK:x}"})
            return int(out["return"].split()[1], 16), time.monotonic()
        a, t0 = tick()
        time.sleep(SPEED_WINDOW_S)
        b, t1 = tick()
        return ((b - a) % 256) / (t1 - t0) / UI_TICK_HZ

    def ptt(self, on: bool) -> bytes:
        # PTT as CI-V 1C 00 01/00 through the hub, the same way a logging program keys the
        # radio: it is a state, not a toggle like the TRANSMIT key, so a page that loses its
        # connection can always send "off". Returns the radio's reply (FB = done, FA = refused).
        if not self.civ_addr:
            raise RuntimeError("no CI-V: start webpanel.py with --audio, --civ-tcp or --rf")
        with socket.create_connection(parse_hostport(self.civ_addr), timeout=3) as c:
            c.sendall(bytes([0xFE, 0xFE, 0x94, 0xE0, 0x1C, 0x00, 1 if on else 0, 0xFD]))
            buf, t0 = b"", time.monotonic()
            c.settimeout(0.2)
            while time.monotonic() - t0 < 3:
                try:
                    buf += c.recv(256)
                except socket.timeout:
                    continue
                # skip our own frame's echo; the radio answers E0 94 FB/FA
                i = buf.find(bytes([0xFE, 0xFE, 0xE0, 0x94]))
                if i >= 0 and buf.find(b"\xfd", i) > 0:
                    return buf[i + 4:buf.find(b"\xfd", i)]
        raise RuntimeError("the radio didn't answer the PTT command")

    def _check_shutdown(self, deadline):
        if self.skip_power_off.is_set():
            raise InterruptedError("second signal")
        if time.monotonic() >= deadline:
            raise TimeoutError(f"{SHUTDOWN_TIMEOUT_S:g} s wall timeout")

    def _eeprom_on(self):
        # Reopen on each poll: do not mistake a buffered read or the POWER LED for a
        # completed save. The raw drive's at24c writes are visible in this file.
        with self.eeprom.open("rb") as f:
            f.seek(EEPROM_POWER_STATE)
            state = f.read(1)
        if not state:
            raise ValueError("EEPROM power-state byte missing")
        return bool(state[0] & 0x80)

    def _power_off_before_exit(self, deadline):
        """Caller owns QMP. Return a journal-ready result after the EEPROM save."""
        def get(path, prop):
            return self._qmp("qom-get", path=path, property=prop, deadline=deadline)["return"]

        if not get("/machine/frontpanel", "power-led"):
            # In particular, do not wait for boot or inject POWER into a radio still off.
            return ("not completed (radio not on)" if self._eeprom_on()
                    else "completed (already off)")
        self._pwrk(True, deadline=deadline)
        held, release_until = True, None
        while True:
            self._check_shutdown(deadline)
            led = get("/machine/frontpanel", "power-led")
            if not led:
                if held:
                    self._pwrk(False, deadline=deadline)
                    held = False
                if not self._eeprom_on():
                    return "completed (EEPROM power bit cleared)"
            elif held:
                if not get(GPIO_PATH, "pwrk-hold-ms"):
                    self._pwrk(False, deadline=deadline)
                    held = False
                    release_until = get(GPIO_PATH, "vclock-ms") + 500
            elif release_until is not None and get(GPIO_PATH, "vclock-ms") >= release_until:
                # Boot may have ignored the first hold. Leave POWER up for 500 guest ms
                # before retrying, even when the guest runs much slower/faster than wall.
                self._pwrk(True, deadline=deadline)
                held, release_until = True, None
            self.skip_power_off.wait(0.1)

    def close(self):
        deadline = time.monotonic() + SHUTDOWN_TIMEOUT_S
        locked = False
        try:
            if self.eeprom:
                result = "not completed (QEMU unavailable during startup or already exited)"
                try:
                    if self.proc is not None and self.proc.poll() is None and self.qmp is not None:
                        while not locked:
                            self._check_shutdown(deadline)
                            locked = self.lock.acquire(timeout=0.1)
                        result = self._power_off_before_exit(deadline)
                except (OSError, KeyError, ValueError, RuntimeError) as e:
                    result = f"not completed ({e})"
                print(f"power-off: {result}", flush=True)
        finally:
            try:
                stop_process(self.proc)
            finally:
                if locked:
                    self.lock.release()
                if self.qmp is not None:
                    self.qmp.close()
                if self.log is not None:
                    self.log.close()
                if self.rf:
                    self.rf.stop()
                shutil.rmtree(self.dir, ignore_errors=True)


# The page (2026-11-22) lives beside this file as plain HTML, CSS and JavaScript: it outgrew
# a Python string once it became a whole front panel, and as separate files it can be read,
# edited and syntax-checked as what it is. Only files directly in that folder are served, by
# name, so a request can never walk out of it. Nothing is fetched from anywhere else (fonts,
# scripts): a host may have no route out.
WEB = Path(__file__).resolve().parent / "webpanel"
WEB_TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
             ".css": "text/css; charset=utf-8", ".svg": "image/svg+xml"}


def static_file(path: str) -> tuple[bytes, str] | None:
    name = "index.html" if path in ("/", "/index.html") else path.lstrip("/")
    if "/" in name or name.startswith(".") or Path(name).suffix not in WEB_TYPES:
        return None
    f = WEB / name
    if not f.is_file():
        return None
    return f.read_bytes(), WEB_TYPES[f.suffix]


# The knobs, as the front panel reports them (fp.py's report layout). AF and RF/SQL are pots,
# so the page sets where they point (0-255); the others are encoders, so the page sends how
# far they turned. An encoder's counter is a byte (MAIN DIAL's two), and the firmware takes the
# difference between two reads, so one turn must stay well inside half the counter or it
# reads as a turn the other way.
KNOBS = {"af": (0x1E, "pot"), "rfsql": (0x1F, "pot"),
         "pbt-in": (0x1B, "add8"), "pbt-out": (0x1C, "add8"), "multi": (0x1D, "add8"),
         "dial": (0x18, "add16")}
KNOB_MAX_TURN = {"add8": 100, "add16": 2000}

# The firmware's UI tick (notes/ui-menu.md): a byte at 0x203fc60f that counts 250 a second
# when the radio keeps time. How fast it really counts is the honest "how fast is the radio"
# for anyone at the panel, since long presses and timeouts are counted in it, and it runs
# slow whenever the host is loaded (README open issue 6). Read twice, SPEED_WINDOW_S apart:
# short enough that the byte cannot wrap (at most 100 counts).
UI_TICK = 0x203FC60F
UI_TICK_HZ = 250
SPEED_WINDOW_S = 0.4


class PttLease:
    """The page's PTT: transmit only for as long as someone is visibly holding the button.

    A held PTT is a lease, not a state: "on" keys the radio for lease_s seconds, and the page
    renews it every second while the finger stays down. If the renewals stop (the phone
    sleeps, Wi-Fi drops, the browser is killed mid-press) the watchdog sends "off" itself,
    because the page that would have sent it may never run again. "Off" is always obeyed at
    once; an "on" older than one already seen from the same page is ignored, so a request
    that overtook its successor on the network cannot key the radio after the release.
    """

    def __init__(self, key):
        self.key = key              # key(on) -> the radio's reply (FB done, FA refused)
        self.lock = threading.Lock()
        self.on = False
        self.until = 0.0
        self.seen: dict[str, int] = {}
        threading.Thread(target=self._watch, daemon=True, name="ptt-watchdog").start()

    def set(self, on: bool, lease_s: float, client: str = "", seq: int | None = None) -> bytes:
        with self.lock:
            if on and seq is not None:
                if seq <= self.seen.get(client, -1):
                    return b""          # stale: a newer request from this page came first
            if seq is not None:
                self.seen[client] = max(seq, self.seen.get(client, -1))
            if on:
                self.until = time.monotonic() + lease_s
                if self.on:
                    return b"\xfb"      # a renewal: already keyed
            reply = self.key(on)
            self.on = on and reply[-1:] == b"\xfb"
            return reply

    def _watch(self) -> None:
        while True:
            time.sleep(0.25)
            with self.lock:
                if self.on and time.monotonic() > self.until:
                    print("PTT lease ran out: back to receive", flush=True)
                    try:
                        self.key(False)
                        self.on = False
                    except (OSError, RuntimeError) as e:
                        print(f"PTT off failed, retrying: {e}", flush=True)


class MicBusy(Exception):
    pass


class MicSink:
    """The DSP's microphone socket, shared out to uploads one owner at a time.

    A browser cannot stream a request body over HTTP/1.1 (Chrome wants HTTP/2 for that and
    Safari can't at all), so the page sends its microphone as a run of short POSTs. Opening
    QEMU's socket for each would reset the DSP's mic every 100 ms, so the connection stays up
    while its owner keeps sending, and passes to another only after IDLE_S of silence. A
    chunked stream (a script's) owns it for the length of the request.
    """

    IDLE_S = 1.5
    WAIT_S = 0.05     # what the emulator won't take this soon is dropped, never queued

    def __init__(self, path: Path):
        self.path = path
        self.lock = threading.Lock()
        self.owner = None
        self.sock = None
        self.last = 0.0

    def feed(self, owner: str, data: bytes) -> int:
        """Send s16le samples (an even number of bytes); returns the bytes dropped."""
        with self.lock:
            now = time.monotonic()
            if self.owner not in (None, owner) and now - self.last < self.IDLE_S:
                raise MicBusy
            if self.owner != owner:
                self._close()
                self.owner = owner
            self.last = now
            if self.sock is None:
                self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                self.sock.connect(str(self.path))
            sent, deadline = 0, now + self.WAIT_S
            try:
                while sent < len(data):
                    self.sock.settimeout(max(deadline - time.monotonic(), 0.001))
                    try:
                        sent += self.sock.send(data[sent:])
                    except socket.timeout:
                        break
                if sent & 1:
                    # never leave half a sample behind: the rest of the stream would be
                    # read a byte out of step, as full-scale noise
                    self.sock.settimeout(1.0)
                    sent += self.sock.send(data[sent:sent + 1])
            except OSError:
                self._close()
                raise
            return len(data) - sent

    def release(self, owner: str) -> None:
        with self.lock:
            if self.owner == owner:
                self._close()

    def _close(self) -> None:
        if self.sock:
            self.sock.close()
        self.sock = None
        self.owner = None


MIN_TOUCH_S = 0.15                  # see /release
SAMPLES = HERE.parents[1] / "scratch" / "samples"   # gen_samples.py writes these
rx_state = {"current": "1 kHz tone"}


def rx_files() -> dict:
    # Any recording dropped in the samples folder shows up in the page's Receive list.
    return {p.name: p for p in sorted(SAMPLES.glob("*")) if p.suffix in (".au", ".wav")}


def rx_sources() -> list:
    return ["Silence", "1 kHz tone"] + list(rx_files())


def make_handler(emu: Emulator):
    class Handler(BaseHTTPRequestHandler):
        # 1.1 for the chunked audio stream; every other reply carries a Content-Length.
        protocol_version = "HTTP/1.1"

        def log_message(self, *a):
            pass

        def _send(self, code, body=b"", ctype="text/plain"):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            # Relative URLs throughout, so the page works behind any path prefix.
            path = self.path.split("?")[0]
            if path == "/screen.png":
                self._send(200, emu.screen_png(), "image/png")
            elif path == "/rx":
                body = json.dumps({"sources": rx_sources(), "current": rx_state["current"]})
                self._send(200, body.encode(), "application/json")
            elif path == "/af":
                self._send(200, json.dumps({"af": emu.fp_get()[0x1E]}).encode(), "application/json")
            elif path == "/knobs":
                # where the pots point, so the page's knobs start where the radio's are
                rep = emu.fp_get()
                body = {k: rep[off] for k, (off, how) in KNOBS.items() if how == "pot"}
                self._send(200, json.dumps(body).encode(), "application/json")
            elif path == "/speed":
                # the firmware's clock against the wall's; 0 in standby, where it stops
                body = {"speed": round(emu.speed(), 3)}
                self._send(200, json.dumps(body).encode(), "application/json")
            elif path == "/usb":
                # where the USB port's CI-V goes: its own UART, or joined to [REMOTE]
                body = {"linked": emu.usb_linked(), "uart": emu.usb_path}
                self._send(200, json.dumps(body).encode(), "application/json")
            elif path == "/power":
                body = {"on": emu.power_on(), "eeprom": str(emu.eeprom) if emu.eeprom else None}
                self._send(200, json.dumps(body).encode(), "application/json")
            elif path == "/audio.pcm":
                self._stream_audio()
            elif path == "/txaudio.pcm":
                self._stream_audio(emu.txaudio if emu.audio else None)
            elif path == "/usbaf.pcm":
                if emu.usbaf is None:
                    return self._send(404, b"start webpanel.py with --audio --usb")
                self._stream_audio(emu.usbaf)
            elif path == "/tx":
                if emu.audio is None:
                    return self._send(404, b"start webpanel.py with --audio")
                with emu.lock:
                    r = emu._qmp("qom-get", path="/machine/dsp", property="tx-meters")
                    t = emu._qmp("qom-get", path="/machine/tuner", property="status")
                meters = dict(kv.split("=") for kv in r.get("return", "").split())
                # the internal tuner: its relays, network and detectors (tuner.c "status")
                meters["tuner"] = dict(kv.split("=", 1) for kv in t.get("return", "").split())
                self._send(200, json.dumps(meters).encode(), "application/json")
            elif path == "/rf":
                if emu.rf is None:
                    return self._send(404, b"no CI-V: start webpanel.py with --rf or --civ-tcp")
                self._send(200, json.dumps(emu.rf.status()).encode(), "application/json")
            elif (f := static_file(path)) is not None:
                self._send(200, *f)
            else:
                self._send(404)
            if emu.rf:
                emu.rf.touch()   # someone is looking: the live receiver stays connected

        def _stream_audio(self, hub=None):
            hub = hub or emu.audio
            if hub is None:
                return self._send(404, b"start webpanel.py with --audio")
            q = hub.listen()
            self.close_connection = True
            try:
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("X-Audio-Format", "s16le; rate=48000; channels=1")
                self.send_header("Transfer-Encoding", "chunked")
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                while (data := q.get()) is not None:
                    self.wfile.write(b"%x\r\n%b\r\n" % (len(data), data))
                self.wfile.write(b"0\r\n\r\n")
            except OSError:
                pass        # the listener went away
            finally:
                hub.leave(q)

        def _mic_upload(self):
            # The microphone: a request body of s16le mono 48 kHz, forwarded to the DSP's mic
            # chardev through emu.mic (MicSink says why it is shared that way). Either one
            # chunked request for as long as the mic is on (a script), or a run of short
            # POSTs carrying ?id=<page> (a browser, which can't stream an upload); ?end=1
            # gives the mic up at once instead of after MicSink.IDLE_S.
            if emu.audio is None:
                return self._send(404, b"start webpanel.py with --audio")
            q = dict(kv.partition("=")[::2] for kv in self.path.partition("?")[2].split("&") if kv)
            owner = "page:" + q["id"] if q.get("id") else f"stream:{id(self)}"
            dropped = 0
            try:
                odd = b""
                for chunk in self._body_chunks():
                    chunk = odd + chunk
                    odd = chunk[len(chunk) & ~1:]
                    if len(chunk) > 1:
                        dropped += emu.mic.feed(owner, chunk[:len(chunk) & ~1])
                if q.get("end") or not q.get("id"):
                    emu.mic.release(owner)
                self._send(200, json.dumps({"dropped_bytes": dropped}).encode(),
                           "application/json")
            except MicBusy:
                self._send(409, b"the microphone is already in use")
            except OSError as e:
                self._send(503, str(e).encode())

        def _body_chunks(self):
            if "chunked" in (self.headers.get("Transfer-Encoding") or "").lower():
                while True:
                    size = int(self.rfile.readline().split(b";")[0].strip() or b"0", 16)
                    if size == 0:
                        self.rfile.readline()
                        return
                    yield self.rfile.read(size)
                    self.rfile.readline()
            n = int(self.headers.get("Content-Length") or 0)
            while n > 0:
                data = self.rfile.read(min(n, 9600))
                if not data:
                    return
                n -= len(data)
                yield data

        def do_POST(self):
            if self.path.split("?")[0] == "/mic.pcm":
                return self._mic_upload()
            n = int(self.headers.get("Content-Length") or 0)
            try:
                body = json.loads(self.rfile.read(n) or b"{}")
                path = self.path.split("?")[0]
                if path == "/touch":
                    x = min(max(int(body["x"]), 0), 479)
                    y = min(max(int(body["y"]), 0), 271)
                    if emu.touch_since is None:
                        emu.touch_since = time.monotonic()
                    emu.fp_raw(f"touch {x} {y}")
                elif path == "/release":
                    # A phone tap sends down and up a few ms apart. The firmware samples the
                    # front panel's touch report periodically, so a release that quick can
                    # fall between samples and the tap never registers (the IC-9700 session
                    # hit the same with key clicks). Hold every touch at least as long as
                    # fp.py's own taps do.
                    if emu.touch_since is not None:
                        wait = MIN_TOUCH_S - (time.monotonic() - emu.touch_since)
                        if wait > 0:
                            time.sleep(wait)
                    emu.touch_since = None
                    emu.fp_raw("release")
                elif path == "/press":
                    if body["key"] not in KEYS:
                        return self._send(400, b"unknown key")
                    # "hold" (seconds, on the radio's clock) lets a script long-press, e.g.
                    # M.SCOPE for 1 s or more opens the SPECTRUM SCOPE screen; a short press
                    # only turns the mini scope on or off (Icom basic manual p. 5-3).
                    emu.press(body["key"], min(max(float(body.get("hold", 0.15)), 0.05), 5.0))
                elif path == "/key":
                    if body["key"] not in KEYS:
                        return self._send(400, b"unknown key")
                    emu.key(body["key"], bool(body["down"]))
                elif path == "/dial":
                    emu.fp_raw(f"add16 18 {int(body['n'])}")
                elif path == "/knob":
                    # {"knob": "af"|"rfsql", "v": 0-255} or {"knob": "pbt-in"|"pbt-out"|
                    # "multi"|"dial", "n": steps, + clockwise}
                    off, how = KNOBS[body["knob"]]
                    if how == "pot":
                        emu.fp_raw(f"w {off:x} {min(max(int(body['v']), 0), 255):02x}")
                    else:
                        lim = KNOB_MAX_TURN[how]
                        emu.fp_raw(f"{how} {off:x} {min(max(int(body['n']), -lim), lim)}")
                elif path == "/multi":
                    emu.fp_raw(f"add8 1d {int(body['n'])}")
                elif path == "/rx":
                    name = body["source"]
                    files = rx_files()
                    if name == "Silence":
                        emu.set_rx(None, None)
                    elif name == "1 kHz tone":
                        emu.set_rx(None, "1000:0.25")
                    elif name in files:
                        emu.set_rx(str(files[name]), None)
                    else:
                        return self._send(400, b"unknown source")
                    rx_state["current"] = name
                elif path == "/af":
                    emu.fp_raw(f"w 1e {min(max(int(body['v']), 0), 255):02x}")
                elif path == "/power":
                    # {"on": bool} switches on or off, holding POWER as long as that takes;
                    # {"down": bool} is the page's own press-and-hold of the key.
                    if "down" in body:
                        emu.pwrk(bool(body["down"]))
                    else:
                        on = emu.set_power(bool(body["on"]))
                        return self._send(200, json.dumps({"on": on}).encode(), "application/json")
                elif path == "/ptt":
                    # {"on": bool, "lease": s, "client": id, "seq": n}: transmit for lease
                    # seconds unless renewed, or receive now (CI-V 1C 00; see PttLease)
                    if emu.ptt_lease is None:
                        raise RuntimeError("no CI-V: start webpanel.py with --audio, --civ-tcp or --rf")
                    seq = body.get("seq")
                    reply = emu.ptt_lease.set(bool(body["on"]),
                                              min(max(float(body.get("lease", 5)), 1.0), 30.0),
                                              str(body.get("client", "")),
                                              None if seq is None else int(seq))
                    return self._send(200, json.dumps({"reply": reply.hex()}).encode(),
                                      "application/json")
                elif path == "/swr":
                    # {"swr": 1.0..50}: a resistive antenna of that SWR on every band (dsp.c
                    # "antenna-swr"); or {"load": "R+Xj"} / {"load": "60, 7=30-25j, ..."},
                    # the antenna's impedance per band, which the internal tuner can match
                    # (tuner.c "antenna-load")
                    with emu.lock:
                        if "load" in body:
                            r = emu._qmp("qom-set", path="/machine/tuner",
                                         property="antenna-load", value=str(body["load"]))
                        else:
                            swr = min(max(float(body["swr"]), 1.0), 50.0)
                            r = emu._qmp("qom-set", path="/machine/dsp",
                                         property="antenna-swr", value=f"{swr:g}")
                    if "error" in r:
                        return self._send(400, r["error"].get("desc", "").encode())
                elif path == "/rf":
                    # {"source": "off" | "kiwi:HOST[:PORT]" | "sdrconnect" | "file:IQ.wav"}
                    if emu.rf is None:
                        return self._send(404, b"no CI-V: start webpanel.py with --rf or --civ-tcp")
                    src = str(body["source"])
                    if src.split(":")[0] not in ("off", "kiwi", "sdrconnect", "file"):
                        return self._send(400, b"unknown source")
                    emu.rf.start(src)
                else:
                    return self._send(404)
                self._send(200, b"ok")
            except (KeyError, ValueError, OSError, RuntimeError) as e:
                self._send(400, str(e).encode())

    return Handler


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--bind", default="127.0.0.1", help="address to listen on (localhost by default)")
    ap.add_argument("--port", type=int, default=8799)
    ap.add_argument("--flash", help="flash image (default machines/ic7300/flash.bin)")
    ap.add_argument("--sd", help="SD card image (raw, power-of-two size)")
    ap.add_argument("--civ", help="also expose CI-V (SCIF0) on this UNIX socket")
    ap.add_argument("--civ-tcp", help="also share CI-V over TCP at HOST:PORT (see civ_hub.py); "
                                      "hamlib: rigctl -m 3073 -r HOST:PORT")
    ap.add_argument("--icount", default=DEFAULT_ICOUNT, help="'off' or a -icount spec")
    ap.add_argument("--no-pwrk", action="store_true", help="boot without the power-key dance")
    ap.add_argument("--eeprom", help="keep the radio's settings in this file (created from the "
                                     "default image on first use), so they survive a restart")
    ap.add_argument("--audio", action="store_true",
                    help="serve the radio's speaker as GET /audio.pcm (s16le mono 48 kHz) "
                         "and add a Sound button")
    ap.add_argument("--af-file", help="RX audio stimulus: PATH[,gain=G][,delay=S][,loop] "
                                      "(the fake DSP's af-file; see gen_samples.py)")
    ap.add_argument("--af-tone", help="RX audio tone HZ:LEVEL, or 'none' (default 1000:0.25)")
    ap.add_argument("--speech-file", help="the IF-DSP's DSP Data image (extract_dsp_data.py) "
                                          "so the SPEECH key's announcer is heard")
    ap.add_argument("--rf", help="live receiver followed to the radio's tuning (rf_bridge.py): "
                                 "kiwi:HOST[:PORT], sdrconnect, file:IQ.wav, or off to start "
                                 "with none; GET/POST /rf (also there with --civ-tcp)")
    ap.add_argument("--tls-cert", help="serve HTTPS with this certificate (PEM), e.g. from "
                                       "`self-provisioned cert`: browsers give a page the microphone "
                                       "only over HTTPS or on localhost")
    ap.add_argument("--tls-key", help="the --tls-cert's private key (PEM)")
    ap.add_argument("--usb", action="store_true",
                    help="with --audio: also look like a real IC-7300 on USB to ham software "
                         "(usb_link.py): a serial port at $XDG_RUNTIME_DIR/icom-emu/ic7300-cat "
                         "and the snd-aloop card IC7300")
    ap.add_argument("--usb-port", metavar="PATH", help="with --usb: the serial port's name "
                    "(usb_link.py --link; default $XDG_RUNTIME_DIR/icom-emu/ic7300-cat)")
    ap.add_argument("--usb-stand-in", metavar="DIR", help="with --usb: named pipes in DIR "
                    "instead of the sound card (usb_link.py --stand-in), for checks beside "
                    "a panel that already has the card")
    ap.add_argument("--usb-tap", action="store_true",
                    help="with --usb: the old serial port, a filtered tap on the [REMOTE] bus, "
                         "instead of the radio's own USB UART (kept for one release)")
    args = ap.parse_args()
    if args.usb and not args.audio:
        ap.error("--usb needs --audio")

    emu = Emulator()
    stopping = False

    def interrupt(*_):
        nonlocal stopping
        if stopping:
            emu.skip_power_off.set()
        else:
            stopping = True
            raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, interrupt)
    signal.signal(signal.SIGINT, interrupt)
    try:
        emu.start(args)
        serve(args, emu)
    except KeyboardInterrupt:
        pass
    finally:
        stopping = True
        emu.close()


def serve(args, emu):
    if args.af_file:
        rx_state["current"] = Path(args.af_file.split(",")[0]).name
    elif args.af_tone == "none":
        rx_state["current"] = "Silence"
    srv = ThreadingHTTPServer((args.bind, args.port), make_handler(emu))
    scheme = "http"
    if args.tls_cert:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(args.tls_cert, args.tls_key)
        # the handshake happens on the handler's thread at its first read, so a client that
        # connects and says nothing can't hold up accept() for everyone else
        srv.socket = ctx.wrap_socket(srv.socket, server_side=True, do_handshake_on_connect=False)
        scheme = "https"
    print(f"IC-7300 emulator: {scheme}://{args.bind}:{args.port}/  (QEMU log {emu.dir}/qemu.log)", flush=True)
    usb = None
    if args.usb:
        # The radio's USB side (usb_link.py) as a child process, a client of this panel like
        # any other, so it stops with the panel and its log lines land in the same journal.
        host = "127.0.0.1" if args.bind in ("0.0.0.0", "::", "") else args.bind
        usb_args = ["--uart", emu.usb_path] if emu.usb_path else []
        if args.usb_port:
            usb_args += ["--link", args.usb_port]
        if args.usb_stand_in:
            usb_args += ["--stand-in", args.usb_stand_in]
        usb = subprocess.Popen([sys.executable, str(Path(__file__).resolve().parent / "usb_link.py"),
                                "--panel", f"{scheme}://{host}:{args.port}", "--civ", emu.civ_addr,
                                *usb_args],
                               stdin=subprocess.DEVNULL)
    try:
        srv.serve_forever()
    finally:
        srv.server_close()
        stop_process(usb)


if __name__ == "__main__":
    main()
